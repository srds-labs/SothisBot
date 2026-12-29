"""官方 QQ 聊天用量。一个 API 组织共用一个本地账本，不保存消息和 QQ 身份。"""
from contextlib import closing, contextmanager
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time


_DAY = 86_400
_CROSSOVER = 120  # 覆盖单次请求超时，临近 UTC 零点时同时预留次日额度。
_LIMITS = {'large': 250_000, 'small': 2_500_000}
_MINI = 'gpt-5.4-mini-2026-03-17'
SEARCH_MODEL = _MINI
SEARCH_OUTPUT = 768
_SEARCH_INPUT = 128 * 1024  # Responses 联网搜索的上下文上限，含搜索内容。
_SEARCH_FEE = 10_000_000  # 每次工具费 0.01 美元，每笔请求只允许一次搜索。
_MAX_GRANT_CENTS = 2_000  # 本期允许麦麦使用的订阅赠额上限。配置只能再降低。
# 每个 Token 的标准折算价，单位为十亿分之一美元，依次为普通输入、缓存输入和输出。
_MODELS = {
    'gpt-6.1-sol': ('large', 2_000, 100, 10_000),
    'gpt-6-astra': ('large', 10_000, 1_000, 50_000),
    _MINI: ('small', 750, 75, 4_500),
}


class ChatBudget:
    def __init__(self, path: Path, project: str, *, large_limit: int, small_limit: int,
                 clock=time.time, grant_path: Path | None = None):
        self.path = Path(path)
        self.grant_path = grant_path
        if not isinstance(project, str) or not project.strip() or project.strip().startswith('sk-'):
            raise ValueError('需要 API 项目标识')
        self.project = project
        self.clock = clock
        self.limits = {'large': large_limit, 'small': small_limit}
        for group, limit in self.limits.items():
            if type(limit) is not int or not 0 <= limit <= _LIMITS[group]:
                raise ValueError('聊天额度超出允许范围')

    @contextmanager
    def _transaction(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=3)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS chat_calls (
                id INTEGER PRIMARY KEY, project TEXT NOT NULL, model TEXT NOT NULL,
                bucket TEXT NOT NULL, start_day INTEGER NOT NULL, end_day INTEGER NOT NULL,
                reserved INTEGER NOT NULL, input_tokens INTEGER, output_tokens INTEGER,
                cached_tokens INTEGER, standard_nano_usd INTEGER
            )''')
            db.execute('CREATE INDEX IF NOT EXISTS chat_days ON chat_calls(end_day, start_day)')
            yield db

    @staticmethod
    def _used(db, day):
        # 仅在正常结算时释放预留差额。重启、超时或缺少 usage 均不自动退回。
        used = dict(db.execute('''
            SELECT bucket, SUM(COALESCE(input_tokens + output_tokens, reserved))
            FROM chat_calls WHERE start_day <= ? AND end_day >= ? GROUP BY bucket
        ''', (day, day)))
        # 平台可能仍有每日赠额，使用订阅预算的请求也计入 Mini 当日累计。
        used['small'] = used.get('small', 0) + used.pop('subscription', 0)
        return used

    def _subscription_allows(self, db, now: float, cost: int) -> bool:
        """只接受已核实的单期赠额。按项目绑定，撤掉配置立即停止新增预留。"""
        path = self.grant_path
        if path is None:
            return False
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_size > 2048:
                return False
            if os.name == 'posix' and path.stat().st_mode & 0o077:
                return False
            grant = json.loads(path.read_bytes())
            if (not isinstance(grant, dict)
                    or set(grant) != {'project_sha256', 'start_utc', 'expires_at', 'limit_cents'}
                    or grant['project_sha256'] != hashlib.sha256(self.project.encode()).hexdigest()):
                return False
            first = (date.fromisoformat(grant['start_utc']) - date(1970, 1, 1)).days
            until = datetime.fromisoformat(grant['expires_at'])
            cents = grant['limit_cents']
            if (until.tzinfo is None or type(cents) is not int or not 0 < cents <= _MAX_GRANT_CENTS
                    or first * _DAY > now or not now + _CROSSOVER < until.timestamp() <= (first + 32) * _DAY):
                return False
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            return False
        # 聊天预留按最高单价，搜索预留含工具费。只有可靠结算才退差额。
        ceiling = max(_MODELS[_MINI][1:])
        used, = db.execute('''
            SELECT COALESCE(SUM(COALESCE(standard_nano_usd,
                CASE WHEN bucket='web_search' THEN ? ELSE reserved * ? END)), 0)
            FROM chat_calls WHERE bucket IN ('subscription','web_search') AND end_day >= ?
        ''', (self._search_cost(), ceiling, first)).fetchone()
        return used + cost <= cents * 10_000_000

    @staticmethod
    def _search_cost():
        _, regular, _, output = _MODELS[SEARCH_MODEL]
        return _SEARCH_FEE + _SEARCH_INPUT * regular + SEARCH_OUTPUT * output

    def reserve_search(self) -> int | None:
        # 工具调用不能走每日免费池。与聊天在同一个写事务内核对本期总额。
        with self._transaction() as db:
            now = self.clock()
            if not self._subscription_allows(db, now, self._search_cost()):
                return None
            return db.execute('''
                INSERT INTO chat_calls(project, model, bucket, start_day, end_day, reserved)
                VALUES (?, ?, 'web_search', ?, ?, ?)
            ''', (self.project, SEARCH_MODEL, int(now // _DAY), int((now + _CROSSOVER) // _DAY),
                  _SEARCH_INPUT + SEARCH_OUTPUT)).lastrowid

    def reject_search(self, reservation_id: int):
        # 仅用于上游明确拒绝的请求，超时或缺失 usage 不能释放。
        with self._transaction() as db:
            db.execute('''UPDATE chat_calls SET input_tokens=0, output_tokens=0, cached_tokens=0,
                          standard_nano_usd=0 WHERE id=? AND project=? AND bucket='web_search'
                          AND input_tokens IS NULL''', (reservation_id, self.project))

    def reserve(self, model: str, input_bound: int, output_bound: int) -> int | None:
        if model not in _MODELS or any(type(n) is not int or n <= 0 for n in (input_bound, output_bound)):
            raise ValueError('无效的聊天模型或预留量')
        group = _MODELS[model][0]
        amount = input_bound + output_bound
        with self._transaction() as db:
            now = self.clock()
            first, last = int(now // _DAY), int((now + _CROSSOVER) // _DAY)
            for day in range(first, last + 1):
                if self._used(db, day).get(group, 0) + amount > self.limits[group]:
                    if model != _MINI or not self._subscription_allows(db, now, amount * max(_MODELS[_MINI][1:])):
                        return None
                    group = 'subscription'
                    break
            return db.execute('''
                INSERT INTO chat_calls(project, model, bucket, start_day, end_day, reserved)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (self.project, model, group, first, last, amount)).lastrowid

    def settle(self, reservation_id: int, input_tokens: int, output_tokens: int, cached_tokens: int = 0):
        if (any(type(n) is not int or n < 0 for n in (reservation_id, input_tokens, output_tokens, cached_tokens))
                or input_tokens == 0 or cached_tokens > input_tokens):
            raise ValueError('无效的聊天用量')
        with self._transaction() as db:
            row = db.execute('''
                SELECT model, start_day, bucket FROM chat_calls
                WHERE id = ? AND project = ? AND input_tokens IS NULL
            ''', (reservation_id, self.project)).fetchone()
            if row is None:
                raise ValueError('未找到待结算的聊天调用')
            model, first, bucket = row
            _, regular, cached, output = _MODELS[model]
            cost = (input_tokens - cached_tokens) * regular + cached_tokens * cached + output_tokens * output
            if bucket == 'web_search':
                cost += _SEARCH_FEE
            # 跨日返回时无法判定平台计入哪一天，两天各扣一次，账单仍只记一笔。
            last = max(first, int(self.clock() // _DAY))
            db.execute('''
                UPDATE chat_calls SET end_day = ?, input_tokens = ?, output_tokens = ?,
                    cached_tokens = ?, standard_nano_usd = ? WHERE id = ?
            ''', (last, input_tokens, output_tokens, cached_tokens, cost, reservation_id))

    def summary(self) -> str:
        with self._transaction() as db:
            today = int(self.clock() // _DAY)
            used = self._used(db, today)
        lines = ['今日聊天额度（本机估算，含预留）']
        for group, name in (('large', 'Sol / Astra'), ('small', 'Mini')):
            remaining = max(0, self.limits[group] - used.get(group, 0))
            lines.append(f'{name} 剩余 {remaining:,} / {self.limits[group]:,} Token')
        return '\n'.join(lines)

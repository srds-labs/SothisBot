"""官方 QQ 聊天用量。一个 API 组织共用一个本地账本，不保存消息和 QQ 身份。"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
import time


_DAY = 86_400
_CROSSOVER = 120  # 覆盖单次请求超时，临近 UTC 零点时同时预留次日额度。
_LIMITS = {'large': 250_000, 'small': 2_500_000}
# 每个 Token 的标准折算价，单位为十亿分之一美元，依次为普通输入、缓存输入和输出。
_MODELS = {
    'gpt-6.1-sol': ('large', 2_000, 100, 10_000),
    'gpt-6-astra': ('large', 10_000, 1_000, 50_000),
    'gpt-5.4-mini-2026-03-17': ('small', 750, 75, 4_500),
}


class ChatBudget:
    def __init__(self, path: Path, project: str, *, large_limit: int, small_limit: int, clock=time.time):
        self.path = Path(path)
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
        return dict(db.execute('''
            SELECT bucket, SUM(COALESCE(input_tokens + output_tokens, reserved))
            FROM chat_calls WHERE start_day <= ? AND end_day >= ? GROUP BY bucket
        ''', (day, day)))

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
                    return None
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
                SELECT model, start_day FROM chat_calls
                WHERE id = ? AND project = ? AND input_tokens IS NULL
            ''', (reservation_id, self.project)).fetchone()
            if row is None:
                raise ValueError('未找到待结算的聊天调用')
            model, first = row
            _, regular, cached, output = _MODELS[model]
            cost = (input_tokens - cached_tokens) * regular + cached_tokens * cached + output_tokens * output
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

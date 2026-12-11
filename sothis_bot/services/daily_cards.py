"""固定日期候选链：缺图继续下一张，记住当天第一次可用的结果。"""
import asyncio
from collections import OrderedDict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from .card_media import image_trace
from .platform import Identity


def shared_actor_key(actor):
    if actor.platform == 'qq_official' and actor.kind in {'member', 'user'}:
        return Identity(actor.platform, actor.app, 'user', actor.opaque_id).key
    return actor.key


class DailyCards:
    LIMIT = 5

    def __init__(self, catalog, image_loader, *, path=None, card_timeout=18, total_timeout=90,
                 actor_key=shared_actor_key):
        self.catalog, self.image_loader = catalog, image_loader
        self.path = Path(path) if path is not None else None
        self.card_timeout, self.total_timeout = card_timeout, total_timeout
        self.memory = OrderedDict()
        self.actor_key = actor_key

    def _read(self, day, actor):
        if self.path is None:
            return self.memory.get((day, actor))
        if not self.path.exists():
            return None
        with sqlite3.connect(self.path, timeout=2) as db:
            return db.execute('SELECT position,code FROM daily_cards WHERE day=? AND actor=?',
                              (day, actor)).fetchone()

    def _save(self, day, actor, position, code):
        if self.path is None:
            saved = self.memory.setdefault((day, actor), (position, code))
            while len(self.memory) > 4096:
                self.memory.popitem(last=False)
            return saved
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.path, timeout=2) as db:
            db.execute('CREATE TABLE IF NOT EXISTS daily_cards ('
                       'day TEXT, actor TEXT, position INTEGER, code INTEGER, PRIMARY KEY(day,actor))')
            db.execute('INSERT INTO daily_cards VALUES (?,?,?,?) '
                       'ON CONFLICT(day,actor) DO NOTHING',
                       (day, actor, position, code))
            return db.execute('SELECT position,code FROM daily_cards WHERE day=? AND actor=?',
                              (day, actor)).fetchone()

    async def draw(self, request, *, day=None):
        day = day or datetime.now(ZoneInfo('Asia/Tokyo')).strftime('%Y-%m-%d')
        identity = await asyncio.to_thread(self.actor_key, request.actor)
        seed_key = f'{identity}_{day}'
        actor = hashlib.sha256(identity.encode()).hexdigest()
        trace = hashlib.sha256((seed_key + request.event_id).encode()).hexdigest()[:16]

        def report(stage, **fields):
            print('SOTHIS_QQ_DAILY_CARD ' + json.dumps(
                {'trace': trace, 'day': day, 'stage': stage, **fields}, sort_keys=True), flush=True)

        saved = None
        try:
            saved = await asyncio.to_thread(self._read, day, actor)
            if saved is None and identity != request.actor.key:
                # 旧分群记录不改写；首次访问时将该处已抽结果登记为当天共用结果。
                legacy = hashlib.sha256(request.actor.key.encode()).hexdigest()
                saved = await asyncio.to_thread(self._read, day, legacy)
                if saved:
                    saved = await asyncio.to_thread(self._save, day, actor, *saved)
        except (OSError, sqlite3.Error) as error:
            report('cache_read_failed', error=type(error).__name__)
            return None
        deadline = time.monotonic() + self.total_timeout
        seen = set()
        token = image_trace.set(trace)
        try:
            # 当天已选定的卡暂时不可用时返回失败，不能因会话或网络情况重新抽卡。
            positions = [saved[0]] if saved else range(self.LIMIT)
            for position in positions:
                if saved and position == saved[0]:
                    code = saved[1]
                else:
                    # 同一用户跨群/私聊使用同一个种子；缺图沿固定候选链查找。
                    key = seed_key if position == 0 else f'{seed_key}#fallback:{position}'
                    seed = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], 'big')
                    code = await asyncio.to_thread(self.catalog.random_id, seed)
                if code in seen:
                    report('duplicate', position=position + 1, code=code)
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                seen.add(code)
                report('attempt', position=position + 1, code=code)
                try:
                    data = await asyncio.wait_for(self.image_loader(code), min(self.card_timeout, remaining))
                except TimeoutError:
                    report('timeout', position=position + 1, code=code)
                    continue
                except Exception as error:
                    # 不输出可能含 URL、鉴权或正文的异常文本。
                    report('image_error', position=position + 1, code=code, error=type(error).__name__)
                    continue
                if not data:
                    report('missing', position=position + 1, code=code)
                    continue
                try:
                    winner = await asyncio.to_thread(self._save, day, actor, position, code)
                except (OSError, sqlite3.Error) as error:
                    report('cache_write_failed', error=type(error).__name__)
                    return None
                if winner[1] != code:
                    # 跨群并发或不同进程同时抽取时，以数据库首次登记的结果为准。
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None
                    try:
                        data = await asyncio.wait_for(self.image_loader(winner[1]),
                                                      min(self.card_timeout, remaining))
                    except Exception:
                        return None
                    if not data:
                        return None
                    position, code = winner
                report('selected', position=position + 1, code=code, bytes=len(data))
                return data
            report('exhausted', tried=len(seen))
            return None
        finally:
            image_trace.reset(token)

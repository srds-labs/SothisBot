"""仅读取已添加群的麦麦画像，手动修改限于 A_memorix 的单人覆盖表。"""
from contextlib import closing, contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from .mai_scope import MaiScope


class MemoryConflict(ValueError):
    pass


def _uri(path, writable):
    if not path.is_file() or path.resolve() != path.absolute():
        raise OSError('记忆库不可用')
    return path.as_uri() + ('?mode=rw' if writable else '?mode=ro')


# 以 QQ 桥接实际投递过的群及发言人确定归属，不按昵称或浏览器提供的人物标识查找。
_MEMBERS = """
    SELECT p.id, p.person_id, p.user_id, p.person_name, p.user_nickname
    FROM bot.person_info AS p
    WHERE p.platform='sothis' AND length(p.user_id)=64 AND p.user_id IN (
        SELECT m.user_id FROM bot.mai_messages AS m
        WHERE m.platform='sothis' AND m.account_id='sothis'
          AND m.group_id=? AND m.user_id<>m.account_id
    )
"""


def _name(row):
    for value in (row['person_name'], row['user_nickname']):
        if value and value.strip() and value not in (row['person_id'], row['user_id']):
            return value.strip()
    return f"群友 {row['id']}"


class MaiMemory:
    def __init__(self, home: Path):
        data = home / 'sothis-mai/instance/data'
        self.scope = MaiScope(home).path
        self.bot = data / 'MaiBot.db'
        self.memory = data / 'a-memorix/metadata/metadata.db'

    @contextmanager
    def _open(self, group, *, detail=False, write=False):
        # 先锁定授权及覆盖库，再核对归属和版本。麦麦消息库只读，不创建不存在的库。
        with closing(sqlite3.connect(_uri(self.scope, write), uri=True, timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('ATTACH DATABASE ? AS bot', (_uri(self.bot, False),))
            if detail:
                db.execute('ATTACH DATABASE ? AS mem', (_uri(self.memory, write),))
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            row = db.execute('SELECT digest FROM main.groups WHERE id=?', (group,)).fetchone()
            if not row:
                raise MemoryConflict('这个群已移除，请刷新群列表')
            yield db, row['digest']

    def members(self, group):
        with self._open(group) as (db, digest):
            rows = db.execute(_MEMBERS + ' ORDER BY p.id', (digest,))
            return {'members': [dict(id=row['id'], name=_name(row)) for row in rows]}

    @staticmethod
    def _profile(db, group, digest, member):
        row = db.execute(_MEMBERS + ' AND p.id=?', (digest, member)).fetchone()
        if not row or not row['person_id']:
            raise MemoryConflict('这个群里没有该成员的记录，请刷新群友列表')
        person = row['person_id']
        snapshot = db.execute(
            'SELECT profile_version, profile_text FROM mem.person_profile_snapshots '
            'WHERE person_id=? ORDER BY profile_version DESC LIMIT 1', (person,),
        ).fetchone()
        override = db.execute(
            'SELECT updated_at, override_text FROM mem.person_profile_overrides WHERE person_id=?',
            (person,),
        ).fetchone()
        signature = [group, digest, list(row), list(snapshot or ()), list(override or ())]
        revision = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
        return person, dict(name=_name(row), revision=revision,
                            automatic=snapshot['profile_text'] if snapshot else '',
                            manual=override['override_text'] if override else '')

    def get(self, group, member):
        with self._open(group, detail=True) as (db, digest):
            return self._profile(db, group, digest, member)[1]

    def save(self, *, group, member, revision, manual):
        if manual and not manual.strip():
            raise MemoryConflict('手动记忆不能只有空白')
        text = manual.strip()
        with self._open(group, detail=True, write=True) as (db, digest):
            person, current = self._profile(db, group, digest, member)
            if current['revision'] != revision:
                raise MemoryConflict('群友记忆已更新，请刷新后再编辑')
            if text == current['manual']:
                return current
            # 与麦麦 1.5 的 set_person_profile_override 一致，不刷新自动画像、不消耗模型额度。
            if text:
                db.execute("""
                    INSERT INTO mem.person_profile_overrides
                        (person_id, override_text, updated_at, updated_by, source)
                    VALUES (?, ?, ?, 'admin', 'sothis-editor')
                    ON CONFLICT(person_id) DO UPDATE SET
                        override_text=excluded.override_text, updated_at=excluded.updated_at,
                        updated_by=excluded.updated_by, source=excluded.source
                """, (person, text, time.time()))
            else:
                db.execute('DELETE FROM mem.person_profile_overrides WHERE person_id=?', (person,))
            saved = self._profile(db, group, digest, member)[1]
            if saved['manual'] != text:
                raise OSError('手动记忆未保存')
            return saved

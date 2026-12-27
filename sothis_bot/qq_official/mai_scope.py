"""麦麦群授权。QQ 签发短码，管理后台消费短码，两端只交换群摘要。"""
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time


class ScopeError(ValueError):
    """可以直接展示的操作提示。"""


class MaiScope:
    def __init__(self, home: Path, *, clock=time.time):
        self.path = Path(home) / '.local/share/sothis-qq/maimai-scope.sqlite3'
        self.clock = clock

    @contextmanager
    def _write(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.resolve() != self.path.absolute():
            raise OSError('授权目录无效')
        # QQ 进程和管理进程可能同时首次打开，创建时就限制文件权限。
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.path, timeout=2)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT, digest TEXT UNIQUE NOT NULL,
                label TEXT NOT NULL, enabled INTEGER NOT NULL, epoch TEXT NOT NULL,
                revision INTEGER NOT NULL DEFAULT 0)''')
            db.execute('''CREATE TABLE IF NOT EXISTS codes (
                hash TEXT PRIMARY KEY, digest TEXT NOT NULL, issued REAL NOT NULL)''')
            db.execute('CREATE TABLE IF NOT EXISTS failures (attempt REAL NOT NULL)')
            now = self.clock()
            db.execute('DELETE FROM codes WHERE issued <= ? OR issued > ?', (now - 600, now))
            db.execute('DELETE FROM failures WHERE attempt <= ?', (now - 60,))
            yield db, now

    def _read(self, query):
        if not self.path.is_file():
            return []
        if self.path.resolve() != self.path.absolute():
            raise OSError('授权目录无效')
        with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True, timeout=1)) as db:
            return db.execute(query).fetchall()

    def active(self) -> dict[str, str]:
        """已启用的各群及其独立授权代次。关闭或重新授权后，旧请求不再有效。"""
        return dict(self._read('SELECT digest,epoch FROM groups WHERE enabled=1'))

    def issue(self, group: str) -> str:
        if not re.fullmatch('[a-f0-9]{64}', group):
            raise ValueError('群标识无效')
        with self._write() as (db, now):
            if db.execute('SELECT 1 FROM codes WHERE digest=? AND issued>?', (group, now - 30)).fetchone():
                return ''
            if db.execute('SELECT COUNT(*) FROM codes').fetchone()[0] >= 512:
                return ''
            # 有效期内再次索取不让上一个群码提前失效。成功授权后整组群码同时失效。
            for _ in range(5):
                code = f'{secrets.randbelow(100_000_000):08d}'
                hashed = hashlib.sha256(code.encode()).hexdigest()
                if db.execute('INSERT OR IGNORE INTO codes VALUES (?,?,?)', (hashed, group, now)).rowcount:
                    return code
        return ''

    def _heartbeat(self):
        path = self.path.with_name('maimai-ready.json')
        try:
            if path.is_symlink() or path.stat().st_size > 65536:
                return {}
            data = json.loads(path.read_bytes())
            if (isinstance(data, dict) and type(data.get('time')) in (int, float)
                    and 0 <= self.clock() - data['time'] < 60 and isinstance(data.get('epochs', {}), dict)):
                return data
        except (OSError, ValueError, RecursionError):
            pass
        return {}

    def listing(self):
        """只展示后台记录编号、备注及状态，隐藏群摘要、授权代次与群码。"""
        pulse = self._heartbeat()
        items = []
        for key, label, enabled, epoch, revision in self._read(
                'SELECT id,label,enabled,epoch,revision FROM groups ORDER BY id'):
            status = pulse.get('epochs', {}).get(epoch, pulse.get('status'))
            if status not in ('ready', 'offline', 'unconfigured', 'expired', 'unavailable'):
                status = 'waiting'
            items.append(dict(id=key, label=label, enabled=bool(enabled), revision=revision,
                              status=status if enabled else 'paused'))
        return {'groups': items}

    def add(self, code: str, label: str = ''):
        if not re.fullmatch('[0-9]{8}', code):
            raise ScopeError('请输入 8 位群码')
        label = self._label(label)
        with self._write() as (db, now):
            if db.execute('SELECT COUNT(*) FROM failures').fetchone()[0] >= 6:
                raise ScopeError('尝试过多，请 1 分钟后重试')
            row = db.execute('SELECT digest FROM codes WHERE hash=?',
                             (hashlib.sha256(code.encode()).hexdigest(),)).fetchone()
            if row is None:
                db.execute('INSERT INTO failures VALUES (?)', (now,))
            else:
                db.execute('DELETE FROM codes WHERE digest=?', row)
                result = db.execute('''INSERT OR IGNORE INTO groups(digest,label,enabled,epoch)
                                       VALUES (?,?,1,?)''', (row[0], label, secrets.token_hex(16)))
                if result.rowcount:
                    return
        # 在事务提交后报告失败，确保限流记录与群码消耗不会被回滚。
        if row:
            raise ScopeError('这个群已添加，请在群列表中管理')
        raise ScopeError('群码无效、已使用或已过期，请在目标群重新获取')

    @staticmethod
    def _label(label):
        label = label.strip()
        if len(label) > 32 or not label.isprintable():
            raise ScopeError('备注请使用 32 字以内的普通文字')
        return label

    def change(self, operation: str, key: int, revision: int, label: str = ''):
        with self._write() as (db, _):
            row = db.execute('SELECT digest,enabled FROM groups WHERE id=? AND revision=?',
                             (key, revision)).fetchone()
            if not row:
                raise ScopeError('这个群的设置已变化，请刷新后重试')
            if operation == 'rename':
                db.execute('UPDATE groups SET label=?, revision=revision+1 WHERE id=?', (self._label(label), key))
                return
            if operation == 'remove':
                db.execute('DELETE FROM groups WHERE id=?', (key,))
            elif operation == ('pause' if row[1] else 'resume'):
                db.execute('UPDATE groups SET enabled=?,epoch=?,revision=revision+1 WHERE id=?',
                           (not row[1], secrets.token_hex(16), key))
            else:
                raise ScopeError('操作无效，请刷新后重试')
            db.execute('DELETE FROM codes WHERE digest=?', (row[0],))

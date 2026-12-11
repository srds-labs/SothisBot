"""只读契约：比较逻辑内容，并记录查询期间所有连接的写入尝试。"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3
from urllib.parse import unquote, urlsplit


def snapshot(path):
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return (tuple(db.iterdump()), db.execute("PRAGMA user_version").fetchone(),
                db.execute("PRAGMA application_id").fetchone())


@contextmanager
def unchanged_database(path, monkeypatch):
    """不阻止被测代码写入；即使写后回滚/还原或吞掉异常，也会检测到尝试。"""
    path = Path(path).resolve()
    before = snapshot(path)
    connect = sqlite3.connect
    writes = []
    mutations = {getattr(sqlite3, "SQLITE_" + name) for name in (
        "INSERT", "UPDATE", "DELETE", "CREATE_INDEX", "CREATE_TABLE", "CREATE_TRIGGER",
        "CREATE_VIEW", "DROP_INDEX", "DROP_TABLE", "DROP_TRIGGER", "DROP_VIEW", "ALTER_TABLE",
        "CREATE_VTABLE", "DROP_VTABLE", "REINDEX", "ANALYZE")}

    def audit(action, first, second, database, trigger):
        if action in mutations:
            writes.append((action, first, second))
        if action == sqlite3.SQLITE_PRAGMA and second is not None and first.lower() in {
            "user_version", "application_id", "schema_version"}:
            writes.append((action, first, second))
        return sqlite3.SQLITE_OK

    def watched(database, *args, **kwargs):
        db = connect(database, *args, **kwargs)
        name = str(database)
        if name.startswith("file:"):
            name = unquote(urlsplit(name).path)
            if len(name) > 2 and name[0] == "/" and name[2] == ":":
                name = name[1:]  # Windows file URI
        if Path(name).resolve() == path:
            db.set_authorizer(audit)
        return db

    with monkeypatch.context() as scoped:
        scoped.setattr(sqlite3, "connect", watched)
        yield
    assert not writes, f"查询期间发生 SQLite 写入尝试: {writes}"
    assert snapshot(path) == before, "查询改变了 SQLite schema、数据或持久化版本元信息"

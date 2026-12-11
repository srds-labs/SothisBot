"""测试辅助设施的负向验证，防止只读断言或共享模板弱化隔离。"""
import asyncio
from contextlib import closing
import sqlite3

import pytest

from support.sqlite import snapshot, unchanged_database


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "sample.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE sample (value TEXT)")
        db.execute("INSERT INTO sample VALUES ('original')")
    return path


def test_checkpoint_is_not_business_write(database, monkeypatch):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("INSERT INTO sample VALUES ('committed in WAL')")
        writer.commit()
        before = database.read_bytes()
        with unchanged_database(database, monkeypatch):
            with closing(sqlite3.connect(database)) as db:
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                assert db.execute("SELECT value FROM sample").fetchall() == [
                    ('original',), ('committed in WAL',)]
        assert database.read_bytes() != before


@pytest.mark.parametrize("sql", ["UPDATE sample SET value='original'",
                                 "DELETE FROM sample", "CREATE TABLE extra (id)",
                                 "PRAGMA user_version=1"])
def test_guard_detects_even_rolled_back_or_noop_writes(database, monkeypatch, sql):
    with pytest.raises(AssertionError, match="写入尝试"):
        with unchanged_database(database, monkeypatch):
            with closing(sqlite3.connect(database)) as db:
                db.execute("BEGIN")
                db.execute(sql)
                db.rollback()


def test_guard_detects_threaded_write(database, monkeypatch):
    def write():
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("UPDATE sample SET value='changed'")
    with pytest.raises(AssertionError, match="写入尝试"):
        with unchanged_database(database, monkeypatch):
            asyncio.run(asyncio.to_thread(write))


@pytest.mark.parametrize("alias", ["第一轮昵称", "第二轮昵称"])
def test_catalog_template_is_not_shared_mutable_state(catalog, catalog_seed, alias):
    before = snapshot(catalog_seed)
    assert catalog.aliases_for(1) == []
    catalog.add_alias('1234', alias)
    assert alias in catalog.aliases_for(1)
    assert snapshot(catalog_seed) == before

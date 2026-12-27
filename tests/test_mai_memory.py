"""麦麦管理页与原生画像表的隔离验证。只使用临时模拟数据库。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

import pytest

from sothis_bot.qq_official.mai_memory import MaiMemory, MemoryConflict
from sothis_bot.qq_official.mai_scope import MaiScope


@pytest.fixture
def records(tmp_path):
    memory = MaiMemory(tmp_path)
    scope = MaiScope(tmp_path)
    for group in ('a', 'b'):
        scope.add(scope.issue(group * 64), group)
    memory.memory.parent.mkdir(parents=True)
    with closing(sqlite3.connect(memory.bot)) as db, db:
        db.executescript("""
            CREATE TABLE person_info (id INTEGER PRIMARY KEY, person_id TEXT, user_id TEXT,
                platform TEXT, person_name TEXT, user_nickname TEXT);
            CREATE TABLE mai_messages (group_id TEXT, user_id TEXT, platform TEXT, account_id TEXT);
        """)
        for i, (group, account) in enumerate([('a', 'sothis'), ('b', 'sothis'), ('a', 'other')], 1):
            db.execute('INSERT INTO person_info VALUES (?,?,?,?,?,?)',
                       (i, f'person-{i}', str(i)*64, 'sothis', None, '球球'))
            for _ in range(2):
                db.execute('INSERT INTO mai_messages VALUES (?,?,?,?)',
                           (group*64, str(i)*64, 'sothis', account))
        db.execute("INSERT INTO person_info VALUES (4,'self','sothis','sothis',NULL,'Sothis')")
        db.execute("INSERT INTO mai_messages VALUES (?,'sothis','sothis','sothis')", ('a'*64,))
    with closing(sqlite3.connect(memory.memory)) as db, db:
        db.executescript("""
            CREATE TABLE person_profile_snapshots (person_id TEXT, profile_version INTEGER, profile_text TEXT);
            CREATE TABLE person_profile_overrides (person_id TEXT PRIMARY KEY, override_text TEXT,
                updated_at REAL, updated_by TEXT, source TEXT);
            INSERT INTO person_profile_snapshots VALUES ('person-1',2,'最近喜欢打牌'), ('person-1',1,'旧印象');
            INSERT INTO person_profile_overrides VALUES ('person-2','另一群的记忆',1,'a','test');
        """)
    return memory, scope


def test_only_added_group_members_and_latest_snapshot(records):
    memory, scope = records
    assert memory.members(1) == {'members': [{'id': 1, 'name': '球球'}]}
    assert memory.members(2) == {'members': [{'id': 2, 'name': '球球'}]}
    assert memory.get(1, 1)['automatic'] == '最近喜欢打牌'
    assert memory.get(2, 2)['automatic'] == ''
    assert memory.get(2, 2)['manual'] == '另一群的记忆'
    with pytest.raises(MemoryConflict):
        memory.get(1, 2)
    with pytest.raises(MemoryConflict):
        memory.save(group=1, member=2, manual='越界', revision=memory.get(2, 2)['revision'])
    scope.change('pause', 1, 0)
    assert memory.get(1, 1)['manual'] == ''
    revision = memory.get(1, 1)['revision']
    scope.change('remove', 1, 1)
    with pytest.raises(MemoryConflict):
        memory.save(group=1, member=1, revision=revision, manual='已移除')
    with pytest.raises(MemoryConflict):
        memory.members(1)


def test_save_conflict_restore_and_no_other_writes(records):
    memory, _ = records
    before = memory.get(1, 1)
    def save(value):
        try:
            return memory.save(group=1, member=1, revision=before['revision'], manual=value)
        except MemoryConflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, ['偏爱先攻', '偏爱后攻']))
    assert results.count(None) == 1
    changed = memory.get(1, 1)
    assert changed in results and changed['manual'] in {'偏爱先攻', '偏爱后攻'}
    assert changed['automatic'] == before['automatic']
    with pytest.raises(MemoryConflict):
        memory.save(group=1, member=1, revision=changed['revision'], manual='   ')
    restored = memory.save(group=1, member=1, revision=changed['revision'], manual='')
    assert restored['automatic'] == before['automatic'] and restored['manual'] == ''
    assert memory.get(2, 2)['manual'] == '另一群的记忆'
    with closing(sqlite3.connect(memory.memory)) as db:
        assert db.execute('select count(*) from person_profile_snapshots').fetchone() == (2,)
        assert db.execute('select person_id from person_profile_overrides').fetchall() == [('person-2',)]


def test_native_update_blocks_stale_browser_and_missing_database_is_not_created(records, tmp_path):
    memory, _ = records
    old = memory.get(2, 2)
    with closing(sqlite3.connect(memory.memory)) as db, db:
        db.execute("UPDATE person_profile_overrides SET override_text='来自麦麦'")
    with pytest.raises(MemoryConflict):
        memory.save(group=2, member=2, revision=old['revision'], manual='')
    assert memory.get(2, 2)['manual'] == '来自麦麦'
    memory.memory = tmp_path / 'missing.db'
    with pytest.raises(OSError):
        memory.get(1, 1)
    assert not memory.memory.exists()

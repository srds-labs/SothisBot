"""只用临时称呼文件和合成的群内成员摘要。"""
import asyncio
import json
import os
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sothis_bot.qq_official import mai_names


A, B, C, D = (letter * 64 for letter in 'abcd')
PATH = '.local/share/sothis-qq/maimai-names.json'


def test_only_exact_placeholders_in_the_same_group_are_repaired(tmp_path):
    path = tmp_path / 'sothis-mai/instance/data/MaiBot.db'
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE individuals(individual_id TEXT PRIMARY KEY, display_name TEXT);
        CREATE TABLE person_info(id INTEGER PRIMARY KEY, platform TEXT, user_id TEXT, individual_id TEXT,
                                 person_name TEXT, user_nickname TEXT);
        CREATE TABLE mai_messages(platform TEXT, account_id TEXT, group_id TEXT, user_id TEXT);
    """)
    for i, user in enumerate((A, B, C, D)):
        old = '群友' + user[:6]
        db.execute('INSERT INTO individuals VALUES (?,?)', (user, '手动设置' if user == B else old))
        db.execute('INSERT INTO person_info VALUES (?, "sothis", ?, ?, ?, ?)', (i, user, user, old, old))
        db.execute('INSERT INTO mai_messages VALUES ("sothis","sothis",?,?)', (D if user == C else A, user))
    db.execute('INSERT INTO person_info VALUES (9,"other","other",?,"合并","合并")', (D,))
    db.commit()
    names = mai_names.MaiNames(tmp_path, [])
    for u in (A, B, C, D):
        names.sync_profile(A, u, '新昵称')
    names.sync_profile(A, A, '后来改名')
    assert db.execute('SELECT display_name FROM individuals ORDER BY individual_id').fetchall() == [
        ('新昵称',), ('手动设置',), ('群友cccccc',), ('群友dddddd',)]
    assert db.execute('SELECT person_name,user_nickname FROM person_info ORDER BY id').fetchall()[:2] == [
        ('新昵称', '新昵称'), ('群友bbbbbb', '群友bbbbbb')]
    assert db.execute('SELECT count(*) FROM mai_messages').fetchone()[0] == 4
    db.close()


def test_lookup_fails_closed_for_wrong_member_bot_or_error(tmp_path):
    async def run():
        names = mai_names.MaiNames(tmp_path, ['小林'])
        lookup = AsyncMock(side_effect=[SimpleNamespace(member_openid='other', bot=False, username='小王'),
                                       SimpleNamespace(member_openid='u', bot=True, username='小王'),
                                       TimeoutError(), SimpleNamespace(member_openid='u', bot=False, username='小林')])
        for u in (A, B, C, D, C):
            assert await names.resolve(u, '你好', member='u', lookup=lookup) is None
        assert lookup.await_count == 4
    asyncio.run(run())


def test_previous_qq_card_survives_restart_only_for_the_same_group(tmp_path):
    path = tmp_path / 'sothis-mai/instance/data/MaiBot.db'
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute('CREATE TABLE mai_messages(id INTEGER PRIMARY KEY, platform, account_id, group_id, user_id, '
               'user_cardname, user_nickname)')
    for group, name in ((B, '小 明🌟'), (C, '另一个群'), (B, None)):
        db.execute('INSERT INTO mai_messages VALUES (NULL,"sothis","sothis",?,?,?,?)', (group, A, name, name))
    db.commit()
    db.close()
    lookup = AsyncMock()
    names = mai_names.MaiNames(tmp_path, [])
    assert asyncio.run(names.resolve(A, '在吗', group=B, member='u', lookup=lookup)) == '小 明🌟'
    lookup.assert_not_awaited()


@pytest.mark.parametrize('message', ['以后叫我小明', '叫我 小明 就行。', '我叫小明！',
                                     '大家可以叫我小明', '我的昵称是小明', '请叫我「小明」吧'])
def test_self_introduction_survives_restart_and_can_be_corrected(tmp_path, message):
    async def run():
        names = mai_names.MaiNames(tmp_path, ['小林'])
        assert await names.resolve(A, message, username='QQ名') == '小明'
        path = tmp_path / PATH
        assert json.loads(path.read_text(encoding='utf-8')) == {A: '小明'}
        if os.name != 'nt':
            assert path.stat().st_mode & 0o777 == 0o600
        again = mai_names.MaiNames(tmp_path, ['小林'])
        assert await again.resolve(A, '你好', username='新昵称') == '小明'
        assert await again.resolve(B, '你好') is None
        assert await again.resolve(A, '以后叫我星野就好') == '星野'
    asyncio.run(run())


def test_no_claims_from_questions_roles_commands_or_quoted_speech(tmp_path):
    async def run():
        names = mai_names.MaiNames(tmp_path, ['小林'])
        for message in ('我是小明', '我叫你来帮忙', '不要叫我小明', '叫我干嘛', '叫我一下',
                        '他刚说我叫小明', '我叫小明吗', '叫我小明？', '你叫我小明', '我叫小明他叫小刚',
                        '叫我小林', '叫我主人', '叫我12345678', '叫我<@all>', '叫我小王\n叫我小李'):
            assert await names.resolve(A, message, username=' 阿青 ') == '阿青', message
        for invalid in ('小林', 'Ｓｏｔｈｉｓ', '管理员', '机器人', '123456', '<@someone>', '群友abcdef',
                        '小明\u200b', 'x' * 40, '甲\n乙', 'a' * 32, None):
            assert await names.resolve(A, '普通消息', username=invalid) is None
        assert await names.resolve('not-a-digest', '我叫小明') is None
        assert not (tmp_path / PATH).exists()
    asyncio.run(run())


def test_two_distinct_speakers_must_address_the_same_target(tmp_path):
    async def run():
        names = mai_names.MaiNames(tmp_path, [])
        for speaker, target in [(A, C), (A, C), (B, D), (C, C), (D, '')]:
            assert await names.resolve(speaker, '小明，你来吗', target=target) is None
        assert not (tmp_path / PATH).exists()
        await names.resolve(B, '小明，今晚打牌吗', target=C)
        assert json.loads((tmp_path / PATH).read_text(encoding='utf-8')) == {C: '小明'}
        assert await names.resolve(C, '你好', username='QQ名') == '小明'
        assert await names.resolve(C, '叫我明明就行') == '明明'
        for speaker in (A, B):
            await names.resolve(speaker, '阿杰，你来吗', target=C)
            for phrase in ('哈哈，你来吗', '大家，你来吗', '怎么，你来吗', '今天，天气很好',
                           '好的，今晚打牌吗', '小明，我刚回来', '主人，你来吗'):
                await names.resolve(speaker, phrase, target=D)
        assert await names.resolve(C, '嗯') == '明明'
        assert await names.resolve(D, '嗯') is None
    asyncio.run(run())


def test_expired_or_unconfirmed_addresses_are_not_saved(tmp_path, monkeypatch):
    now = 1.0
    monkeypatch.setattr(mai_names, 'monotonic', lambda: now)

    async def run():
        nonlocal now
        names = mai_names.MaiNames(tmp_path, [])
        await names.resolve(A, '小明，你来吗', target=C)
        now += 8 * 86400
        await names.resolve(B, '小明，你来吗', target=C)
        assert await names.resolve(C, '嗯') is None
        assert not (tmp_path / PATH).exists()
    asyncio.run(run())


def test_corrupt_file_does_not_break_chat_or_get_overwritten(tmp_path):
    path = tmp_path / PATH
    path.parent.mkdir(parents=True)
    path.write_bytes(b'{broken')
    names = mai_names.MaiNames(tmp_path, [])
    assert asyncio.run(names.resolve(A, '叫我小明', username='阿青')) == '阿青'
    assert path.read_bytes() == b'{broken'


def test_names_remain_available_in_large_groups(tmp_path):
    path = tmp_path / PATH
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({f'{i:064x}': '小明' for i in range(14000)}), encoding='utf-8')
    names = mai_names.MaiNames(tmp_path, [])
    for i in range(513):
        names._vote(f'{i+14000:064x}', '阿青', A)
    names._resolve(B, '阿青，你来吗', '', f'{14000:064x}')
    again = mai_names.MaiNames(tmp_path, [])
    assert again._resolve(f'{14000:064x}', '来了', '', '') == '阿青'
    assert again._resolve(f'{0:064x}', '嗯', '', '') == '小明'


def test_simultaneous_introductions_and_reserved_names(tmp_path):
    async def run():
        names = mai_names.MaiNames(tmp_path, ['小林'])
        people = {A: '小青', B: '小明', C: '小华', D: '小黄'}
        await asyncio.gather(*(names.resolve(k, '我叫' + v) for k, v in people.items()))
        assert json.loads((tmp_path / PATH).read_text(encoding='utf-8')) == people
        again = mai_names.MaiNames(tmp_path, ['小青'])
        assert await again.resolve(A, '你好', username='小林') == '小林'
        assert await again.resolve(A, '你好', username='小青') is None
    asyncio.run(run())

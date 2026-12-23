"""保留旧版简中分区测试，官方 QQ 只提供 Cardrush 日元报价。"""
import asyncio
from decimal import Decimal
from unittest.mock import AsyncMock, Mock

import pytest

from sothis_bot.features.card_prices.client import JhsClient, JhsUnavailable
from sothis_bot.features.card_prices.models import CardVersion, JhsPrice
from sothis_bot.features.card_prices.service import ComparisonService, group_rarities
from sothis_bot.features.card_prices.simplified import SimplifiedVersions
from sothis_bot.qq_official.prices import PriceQueries
from sothis_bot.features.cardrush.models import PriceSnapshot
from sothis_bot.qq_official.commands import is_group_request

NAME = '灰流うらら'
JP = CardVersion(500828, 'LPST-JP009', 'PSER', NAME, '灰流丽', 8072)


def payload(rows=None):
    if rows is None:
        rows = [dict(id=143689, number='SD48-SC017', rarity='N'),
                dict(id=140802, number='TTP1-SC080', rarity='SER')]
    return dict(complete=True, card_id=8072, name_jp=NAME, game_sub_key='sc', versions=[
        dict(**row, card_id=8072, name_jp=NAME, name_cn='灰流丽', game_sub_key='sc',
             object_type='card', packs=[dict(id=4842, name='主题卡组')]) for row in rows])


def client(data=None):
    return Mock(versions=AsyncMock(return_value=[JP]),
                complete_versions=AsyncMock(return_value=payload() if data is None else data),
                prices=AsyncMock(side_effect=lambda ids, **kw: {
                    i: JhsPrice(i, Decimal('4'), Decimal('4.50'), '2026-11-18') for i in ids}))


def test_query_combines_partitions_and_caches_complete_sc_list_without_writing_jp_cache():
    async def run():
        jhs = client()
        cache = Mock(get=AsyncMock(return_value=[JP]))
        service = ComparisonService(jhs, None, cache)
        for _ in range(2):
            result = await service.versions(NAME, names_cn=('灰流丽',), catalog_id=1, include_simplified=True)
            groups = group_rarities(result)
            assert list(groups) == ['PSER', '简中']
            assert [v.number for v in groups['简中']] == ['SD48-SC017', 'TTP1-SC080']
            assert groups['简中'][1].rarity == 'SER'
        jhs.complete_versions.assert_awaited_once_with(8072, game_sub_key='sc')
        assert cache.get.await_count == 2
        only_sc = await service.versions(NAME, '简中', names_cn=('灰流丽',), catalog_id=1, include_simplified=True)
        assert all(v.game_sub_key == 'sc' for v in only_sc)
        assert await service.versions(NAME, catalog_id=1) == [JP]
    asyncio.run(run())


@pytest.mark.parametrize('problem', ['wrong-name', 'wrong-partition', 'wrong-owner', 'row-partition', 'duplicate', 'missing-complete'])
def test_invalid_sc_identity_is_not_cached_or_silently_hidden(problem):
    async def run():
        data = payload()
        if problem == 'wrong-name': data['name_jp'] = '別のカード'
        if problem == 'wrong-partition': data['game_sub_key'] = 'ocg'
        if problem == 'wrong-owner': data['versions'][0]['card_id'] = 999
        if problem == 'row-partition': data['versions'][0]['game_sub_key'] = 'ocg'
        if problem == 'duplicate': data['versions'].append(data['versions'][0])
        if problem == 'missing-complete': data['complete'] = False
        source = SimplifiedVersions(client(data))
        with pytest.raises(JhsUnavailable):
            await source.get(NAME, ('灰流丽',), [JP])
        assert not source.cache
    asyncio.run(run())


def test_empty_sc_result_is_valid_and_cache_expires():
    async def run():
        now = [0]
        jhs = client(payload([]))
        source = SimplifiedVersions(jhs, ttl=10, clock=lambda: now[0])
        assert await source.get(NAME, (), [JP]) == []
        jhs.complete_versions.return_value = payload()
        assert await source.get(NAME, (), [JP]) == []
        now[0] = 11
        assert len(await source.get(NAME, (), [JP])) == 2
    asyncio.run(run())


def test_sc_without_jp_versions_discovers_and_verifies_same_identity():
    async def run():
        jhs = client()
        jhs.versions.return_value = [CardVersion.from_dict(payload()['versions'][0])]
        result = await SimplifiedVersions(jhs).get(NAME, ('灰流丽',), [])
        assert len(result) == 2
        jhs.versions.assert_awaited_once_with(NAME, game_sub_key='sc')
    asyncio.run(run())


def test_official_prices_never_offer_simplified_or_accept_removed_commands():
    from sothis_bot.qq_official.alias_choices import COMMANDS
    from sothis_bot.qq_official.callbacks import supported_command
    for command in ('日版价格查询', '日版卡价查询'):
        assert not is_group_request(command + ' 灰流丽')
        assert command not in COMMANDS
        assert not supported_command(command + ' 14558127')
    assert not is_group_request('简中', price_active=True)
    assert not is_group_request('简中')
    assert not is_group_request('12345678', price_active=True)
    for rarity in ('20SER', '10000ser', 'PSER-OF', 'SER-SRV'):
        assert is_group_request(rarity, price_active=True)
    for command in ('卡价', '价格查询', '卡价查询'):
        assert is_group_request(command + ' 灰流丽')
        assert COMMANDS[command] == '卡价'


def test_sc_price_requests_keep_partition_across_batches_and_validate_id_set():
    async def run():
        jhs = JhsClient('http://unused', 'test-only')
        jhs._post = AsyncMock(side_effect=lambda path, data: {'prices': [
            dict(id=i, min_price='4', market_price='4.5') for i in data['version_ids']]})
        result = await jhs.prices(list(range(1, 24)), game_sub_key='sc')
        assert len(result) == 23
        assert [c.args[1]['game_sub_key'] for c in jhs._post.await_args_list] == ['sc', 'sc']
        jhs._post.return_value = {'prices': [{'id': 99}]}
        jhs._post.side_effect = None
        with pytest.raises(JhsUnavailable):
            await jhs.prices([1], game_sub_key='sc')
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['c2c', 'group', 'group-no-at'])
@pytest.mark.parametrize('manual', [False, True])
def test_only_cardrush_button_or_manual_choice_sends_all_versions_in_one_reply(kind, manual):
    from sothis_bot.qq_official.card_actions import CardActions
    from sothis_bot.qq_official.callbacks import CallbackController
    from sothis_bot.qq_official.commands import parse_command
    from sothis_bot.qq_official.delivery import ReplyPager
    from sothis_bot.qq_official.media import NamedFileBot
    from test_qq_alias_choices import CONFIG, source, messages, click
    from test_qq_preview import NOW
    from test_history_markdown import transport

    async def run():
        products = [PriceSnapshot(i, NAME, 'ウルトラ', f'BOX-JP00{i}', 100*i, '2026-12-23') for i in (1, 2)]
        backend = PriceQueries(Mock(card_products=AsyncMock(return_value=products)))
        action = CardActions(Mock(search=Mock(return_value={'jp_name': NAME, 'cn_name': '灰流丽'})), price_backend=backend)
        pager = ReplyPager(now=lambda: NOW)
        client_bot = transport(); client_bot.put_interaction = AsyncMock()
        async def process(bot, incoming):
            command, argument = parse_command(incoming.get_plaintext())
            await action.handle(command, argument, CONFIG, bot, incoming, pager)
        ctl = CallbackController(CONFIG, process)
        event = source(kind)
        await action.handle('卡价', '灰流丽', CONFIG, ctl.wrap(NamedFileBot(client_bot), event), event, pager)
        buttons = [b for row in messages(client_bot)[-1].json['keyboard']['content']['rows'] for b in row['buttons']]
        assert [b['render_data']['label'] for b in buttons] == ['UR']
        button = buttons[0]
        if manual:
            event = source(kind); event.id = 'manual-sc'
            assert not await action.handle('简中', '', CONFIG, NamedFileBot(client_bot), event, pager)
            assert await action.handle('UR', '', CONFIG, NamedFileBot(client_bot), event, pager)
        else:
            await ctl.handle(NamedFileBot(client_bot), click(button, kind))
            await asyncio.gather(*ctl.tasks)
        sent = messages(client_bot)
        assert len(sent) == 2
        result = sent[-1].json
        assert result['msg_type'] == 2
        assert 'BOX-JP001' in result['markdown']['content'] and 'BOX-JP002' in result['markdown']['content']
        assert result['markdown']['content'].count('Cardrush 买取价') == 2 and 'keyboard' not in result
        assert '集换' not in result['markdown']['content'] and ' 元' not in result['markdown']['content']
        assert not pager.pending
    asyncio.run(run())


@pytest.mark.parametrize('legacy_profile', [False, True])
def test_official_price_runtime_needs_only_cardrush(tmp_path, monkeypatch, legacy_profile):
    import json
    import sqlite3
    from support.sqlite import unchanged_database
    from sothis_bot.qq_official.runtime_services import build_services
    from sothis_bot.features.cardrush.errors import CardrushRepositoryError

    path = tmp_path / 'history.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE card_price_history(id INTEGER PRIMARY KEY,product_id INTEGER,name TEXT,rarity TEXT,model_number TEXT,price INTEGER,changed_at TEXT)')
        db.executemany('INSERT INTO card_price_history VALUES(?,?,?,?,?,?,?)', [
            (1, 10, NAME+'(立ち)', 'プリズマティックシークレット', 'PAC1-JP016', 9999, '2026-12-21'),
            (2, 10, NAME+'(立ち)', 'プリズマティックシークレット', 'PAC1-JP016', 500, '2026-12-22'),
            (3, 11, '[新]'+NAME+'(座り)', 'プリズマティックシークレット', 'PAC1-JP016', 700, '2026-12-22'),
            (4, 12, NAME, 'OFプリズマティックシークレット', 'PAC1-JP016', 900, '2026-12-22'),
            (5, 13, NAME, 'プリズマティックシークレット', 'PAC10-JP016', 150, '2026-12-22'),
            (6, 14, NAME+'ガール', 'ウルトラ', 'PAC1-JP016', 9999, '2026-12-22'),
            (7, 15, NAME, 'スーパー', 'RD/TEST-JP001', 9999, '2026-12-22'),
            (8, 16, NAME, 'ノーマル', 'XYZ-JP001', 0, '2026-12-22'),
            (9, 17, '増殖するG', '20thシークレット', 'TEST-JP001', 300, '2026-12-22'),
            (10, 18, '増殖するＧ', 'ゴールド', 'TEST-JP002', 400, '2026-12-22'),
            (11, 19, NAME, 'スーパー', 'TEST-SC001', 200, '2026-12-22'),
            (12, 20, NAME+'(英語表記)', 'スーパー', 'GBI-001', 200, '2026-12-22'),
            (13, 21, NAME, 'スーパー', 'TEST-EN001', 200, '2026-12-22'),
            (14, 22, NAME, 'スーパー', 'TEST-JP002', 200, '2026-12-21'),
            (15, 22, '別のカード', 'スーパー', 'TEST-JP002', 300, '2026-12-22'),
        ])
    db.close()
    config = tmp_path / '.config/sothis-qq/services.json'
    config.parent.mkdir(parents=True)
    profile = dict(images=False, prices=True, cardrush_database=str(path))
    if legacy_profile:
        profile['bridge_url'] = 'unused'
    config.write_text(json.dumps(profile))

    async def run():
        backend = build_services(tmp_path, tmp_path / 'absent', Mock())['price_backend']
        info = {'jp_name': NAME, 'catalog_id': 123}
        await backend.start(info, 'u')
        assert backend.selection_options('u')[1] == ('PSER', 'PSER-OF')
        await backend.start(info, 'u', rarity='PSER', prefix='PAC1')
        assert backend.selection_options('u')[1] == ('PSER',)
        quote = await backend.choose('PSER', 'u')
        assert [(p.product_id, p.price) for p in quote.products] == [(11, 700), (10, 500)]
        assert '立ち' in quote and '座り' in quote and quote.count('PAC1-JP016') == 2
        assert '9999' not in quote and '集换' not in quote and ' 元' not in quote
        await backend.start({'jp_name': '増殖するＧ'}, 'u')
        assert set(backend.selection_options('u')[1]) == {'20SER', 'ゴールド'}
        assert '300 円' in await backend.choose('20ser', 'u')
        assert '暂无匹配版本' in await backend.start({'jp_name': '★'}, 'u')
        assert not backend.active('u')
        backend.cardrush.card_products = AsyncMock(side_effect=CardrushRepositoryError('unavailable'))
        error = await backend.start(info, 'u')
        assert 'Cardrush' in error and '集换' not in error and not backend.active('u')
        assert not (tmp_path / '.local/share/sothis-qq/versions.sqlite3').exists()

    with unchanged_database(path, monkeypatch):
        asyncio.run(run())

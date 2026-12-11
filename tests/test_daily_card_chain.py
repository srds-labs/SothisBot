"""每日一卡沿固定候选链恢复，未绑定用户也适用。"""
import asyncio
import hashlib
import sqlite3
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

import pytest

from sothis_bot.services.daily_cards import DailyCards, shared_actor_key
from test_qq_migration import request
from sothis_bot.services.platform import Identity
from sothis_bot.services.platform_state import PlatformState


@pytest.mark.parametrize('first', ['c2c', 'group', 'group_at'])
def test_same_user_same_card_across_groups_private_and_restart(tmp_path, first):
    catalog = Mock(random_id=Mock(side_effect=lambda seed: seed % 100000))
    image = AsyncMock(side_effect=lambda code: str(code).encode())
    path = tmp_path / 'daily.sqlite3'
    draw = DailyCards(catalog, image, path=path)
    expected = asyncio.run(draw.draw(request(kind=first), day='2026-12-12'))
    for source in [request(), request(kind='group', group='a'), request(kind='group_at', group='b')]:
        draw = DailyCards(catalog, image, path=path)
        assert asyncio.run(draw.draw(source, day='2026-12-12')) == expected
    assert catalog.random_id.call_count == 1
    asyncio.run(draw.draw(request(user='other'), day='2026-12-12'))
    other_app = replace(request(), actor=Identity('qq_official', 'other-app', 'user', 'u'))
    asyncio.run(draw.draw(other_app, day='2026-12-12'))
    asyncio.run(draw.draw(request(), day='2026-12-13'))
    assert catalog.random_id.call_count == 4


def test_verified_identity_links_share_draw_without_mycard_binding(tmp_path):
    state = PlatformState(tmp_path)
    member, private = request(kind='group', user='member'), request(user='private')
    state.link_member(member.actor, private.actor, evidence='synthetic verified pair')
    draw = DailyCards(Mock(random_id=Mock(return_value=123)), AsyncMock(return_value=b'image'),
                      actor_key=state.daily_card_key)
    for source in [member, request(kind='group', user='member', group='other'), private]:
        assert asyncio.run(draw.draw(source)) == b'image'
    assert draw.catalog.random_id.call_count == 1
    assert state.binding(private.actor) is None


def test_old_scoped_draw_is_preserved_and_becomes_shared(tmp_path):
    source = request(kind='group', group='old-group')
    draw = DailyCards(Mock(), AsyncMock(return_value=b'old-image'), path=tmp_path / 'daily.sqlite3')
    old_key = hashlib.sha256(source.actor.key.encode()).hexdigest()
    draw._save('2026-12-12', old_key, 2, 123)
    assert asyncio.run(draw.draw(source, day='2026-12-12')) == b'old-image'
    assert asyncio.run(draw.draw(request(), day='2026-12-12')) == b'old-image'
    draw.catalog.random_id.assert_not_called()
    assert draw._read('2026-12-12', old_key) == (2, 123)
    with sqlite3.connect(draw.path) as db:
        assert db.execute('SELECT COUNT(*) FROM daily_cards').fetchone()[0] == 2


def test_saved_card_missing_does_not_redraw():
    catalog = Mock(random_id=Mock(return_value=123))
    image = AsyncMock(side_effect=[b'image', None])
    draw = DailyCards(catalog, image)
    assert asyncio.run(draw.draw(request())) == b'image'
    assert asyncio.run(draw.draw(request(kind='group'))) is None
    catalog.random_id.assert_called_once()


def test_concurrent_draws_with_different_image_availability_use_first_saved_card(tmp_path):
    async def run():
        waiting, release = asyncio.Event(), asyncio.Event()
        async def slow_image(code):
            if code == 11:
                waiting.set()
                await release.wait()
            return str(code).encode()
        path = tmp_path / 'daily.sqlite3'
        slow = DailyCards(Mock(random_id=Mock(return_value=11)), slow_image, path=path)
        fast = DailyCards(Mock(random_id=Mock(side_effect=[11, 22])),
                          AsyncMock(side_effect=[None, b'22']), path=path)
        task = asyncio.create_task(slow.draw(request(), day='2026-12-12'))
        await waiting.wait()
        result = await fast.draw(request(kind='group'), day='2026-12-12')
        release.set()
        assert await task == result == b'22'
    asyncio.run(run())


def test_unbound_command_uses_chain_and_reuses_result():
    from sothis_bot.qq_official.business import Queries
    catalog = Mock(random_id=Mock(side_effect=[11, 22]))
    image = AsyncMock(side_effect=[None, b'image', b'image'])
    state = Mock()
    state.binding.side_effect = AssertionError('每日一卡不能要求绑定')
    queries = Queries(catalog, image_loader=image, state=state)
    req = request(kind='group')
    result = asyncio.run(queries.handle(req, '每日一卡', 'ccb'))
    assert result.images == (b'image',) and not result.text
    result = asyncio.run(queries.handle(req, '每日一卡', ''))
    assert result.images == (b'image',)
    assert [c.args[0] for c in image.call_args_list] == [11, 22, 22]
    state.binding.assert_not_called()


def test_chain_retries_deterministically_and_remembers_success(tmp_path):
    req = request(kind='group', user='unbound-private-user', id='private-event')
    calls = []
    catalog = Mock(random_id=Mock(side_effect=[11, 22]))
    async def image(code):
        calls.append(code)
        return b'image' if code == 22 else None
    path = tmp_path / 'daily.sqlite3'
    draw = DailyCards(catalog, image, path=path)
    assert asyncio.run(draw.draw(req, day='2026-11-22')) == b'image'
    assert calls == [11, 22]
    first_seed = int.from_bytes(hashlib.sha256((shared_actor_key(req.actor)+'_2026-11-22').encode()).digest()[:8], 'big')
    assert catalog.random_id.call_args_list[0].args == (first_seed,)
    calls.clear()
    # 模拟进程重启后，仍先返回同一张成功卡，不重新尝试第一张。
    draw = DailyCards(catalog, image, path=path)
    assert asyncio.run(draw.draw(req, day='2026-11-22')) == b'image'
    assert calls == [22]
    assert catalog.random_id.call_count == 2
    assert b'unbound-private-user' not in path.read_bytes()


def test_failed_chain_is_bounded_unique_and_repeatable(capsys):
    catalog = Mock(random_id=Mock(side_effect=lambda seed: seed))
    image = AsyncMock(return_value=None)
    req = request(kind='group', user='private-member', id='private-event')
    draw = DailyCards(catalog, image)
    assert asyncio.run(draw.draw(req, day='2026-11-22')) is None
    codes = [c.args[0] for c in image.call_args_list]
    assert len(codes) == len(set(codes)) == 5
    image.reset_mock()
    assert asyncio.run(draw.draw(req, day='2026-11-22')) is None
    assert [c.args[0] for c in image.call_args_list] == codes
    output = capsys.readouterr().out
    assert 'private-member' not in output and 'private-event' not in output
    assert 'exhausted' in output


def test_timeout_moves_to_next_candidate():
    catalog = Mock(random_id=Mock(side_effect=[11, 22]))
    async def image(code):
        if code == 11:
            await asyncio.sleep(1)
        return b'image'
    draw = DailyCards(catalog, image, card_timeout=.01)
    assert asyncio.run(draw.draw(request(), day='2026-11-22')) == b'image'
    assert catalog.random_id.call_count == 2


def test_duplicates_do_not_repeat_downloads_and_new_day_starts_fresh():
    image = AsyncMock(return_value=None)
    draw = DailyCards(Mock(random_id=Mock(return_value=11)), image)
    assert asyncio.run(draw.draw(request(), day='2026-11-22')) is None
    image.assert_awaited_once_with(11)
    image.reset_mock()
    image.return_value = b'image'
    assert asyncio.run(draw.draw(request(), day='2026-11-23')) == b'image'
    image.assert_awaited_once_with(11)


def test_total_deadline_and_cancellation_do_not_pin_a_failed_card(tmp_path):
    catalog = Mock(random_id=Mock(side_effect=lambda seed: seed))
    async def slow(code):
        await asyncio.sleep(10)
    path = tmp_path / 'daily.sqlite3'
    draw = DailyCards(catalog, slow, path=path, card_timeout=1, total_timeout=.01)
    assert asyncio.run(draw.draw(request(), day='2026-11-22')) is None
    assert not path.exists()

    async def cancel():
        task = asyncio.create_task(DailyCards(catalog, slow, path=path).draw(request()))
        await asyncio.sleep(.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            return
        raise AssertionError('外层取消必须向上传播')
    asyncio.run(cancel())
    assert not path.exists()

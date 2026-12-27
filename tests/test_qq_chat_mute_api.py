"""使用合成的 QQ 群、成员和 SDK 回包，不连接 QQ。"""
import asyncio
from datetime import datetime, timezone
from functools import partial
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.qq.bot import Bot
from nonebot.adapters.qq.exception import ActionFailed
from nonebot.drivers import Response, URL

from sothis_bot.qq_official.mai_mute_api import check_mute, set_mute


def bot(*muted):
    return SimpleNamespace(
        get_group_bot_state=AsyncMock(return_value=SimpleNamespace(member_role='admin', member_openid='self')),
        get_group_mute_setting=AsyncMock(return_value=SimpleNamespace(
            members=[SimpleNamespace(member_openid=m) for m in muted])),
        get_group_member=AsyncMock(return_value=SimpleNamespace(member_openid='target', bot=False, member_role='member')),
        set_group_members_mute=AsyncMock(return_value={}),
    )


def test_sdk_calls_group_endpoint_and_only_changes_target():
    client = SimpleNamespace(adapter=SimpleNamespace(get_api_base=lambda: URL('https://example.invalid')))
    for name in ('get_group_bot_state', 'get_group_mute_setting', 'get_group_member', 'set_group_members_mute'):
        setattr(client, name, partial(getattr(Bot, name), client))
    client._request = AsyncMock(side_effect=[
        dict(member_role='admin', member_openid='self', joined_at='2026-01-01T00:00:00Z',
             recv_msg_setting='all', allow_proactive_msg=False),
        dict(global_rule=dict(mode='none', schedule_rules=[], recurring_rules=[]),
             members=[dict(member_openid='other', username='群友', mute_expire_at='2099-01-01T00:00:00Z')]),
        dict(member_openid='target', member_role='member', bot=False),
        {},
    ])
    start = datetime.now(timezone.utc).timestamp()
    assert asyncio.run(set_mute(client, 'group', 'target', 600, automatic=True)) == 'muted'
    state, muted, details, write = [call.args[0] for call in client._request.await_args_list]
    assert [req.method for req in (state, muted, details, write)] == ['GET', 'GET', 'GET', 'POST']
    assert state.url.path == '/v2/groups/group/bot_state'
    assert details.url.path == '/v2/groups/group/members/target'
    assert muted.url.path == write.url.path == '/v2/groups/group/restrict_chat_setting'
    item, = write.json['members']
    assert item['member_openid'] == 'target' and item['op'] == 'add'
    expiry = datetime.fromisoformat(item['mute_expire_at'])
    assert expiry.tzinfo is not None
    assert start + 599 <= expiry.timestamp() <= datetime.now(timezone.utc).timestamp() + 600


def test_check_mute_is_read_only_and_admin_required():
    client = bot()
    assert asyncio.run(check_mute(client, 'group')) == 'ready'
    client.get_group_mute_setting.assert_awaited_once_with(group_id='group')
    client.get_group_member.assert_not_called()
    client.get_group_bot_state.return_value.member_role = 'member'
    assert asyncio.run(check_mute(client, 'group')) == 'not_admin'
    assert asyncio.run(set_mute(client, 'group', 'target', 60)) == 'not_admin'
    client.get_group_mute_setting.assert_awaited_once()
    client.set_group_members_mute.assert_not_called()


def test_invitation_only_apis_are_optional_but_mute_list_permission_is_required():
    client = bot()
    error = ActionFailed(Response(400, content='{"code":11253}'))
    client.get_group_bot_state.side_effect = error
    client.get_group_member.side_effect = error
    assert asyncio.run(check_mute(client, 'group')) == 'ready'
    assert asyncio.run(set_mute(client, 'group', 'target', 60)) == 'muted'
    client.get_group_mute_setting.side_effect = error
    assert asyncio.run(check_mute(client, 'group')) == 'denied'
    assert asyncio.run(set_mute(client, 'group', 'target', 0)) == 'denied'
    client.set_group_members_mute.assert_awaited_once()


def test_authentication_failure_on_member_request_cannot_authorize_write():
    client = bot()
    client.get_group_member.side_effect = ActionFailed(Response(401))
    assert asyncio.run(set_mute(client, 'g', 'target', 60)) == 'denied'
    client.set_group_members_mute.assert_not_called()


@pytest.mark.parametrize('role,robot', [('admin', False), ('owner', False), ('member', True), (None, False)])
def test_cannot_target_robots_or_privileged_members(role, robot):
    client = bot()
    client.get_group_member.return_value = SimpleNamespace(member_openid='target', member_role=role, bot=robot)
    assert asyncio.run(set_mute(client, 'g', 'target', 300)) == 'protected'
    assert asyncio.run(set_mute(client, 'g', 'self', 300)) == 'protected'
    client.get_group_member.assert_awaited_once()
    client.set_group_members_mute.assert_not_called()


def test_unreliable_target_or_list_never_writes():
    client = bot()
    client.get_group_member.return_value.member_openid = 'different'
    assert asyncio.run(set_mute(client, 'g', 'target', 300)) == 'unavailable'
    client.get_group_mute_setting.return_value.members = None
    assert asyncio.run(set_mute(client, 'g', 'target', 300)) == 'unavailable'
    client.get_group_mute_setting.side_effect = TimeoutError()
    assert asyncio.run(set_mute(client, 'g', 'target', 300)) == 'unavailable'
    client.get_group_member.assert_awaited_once()
    client.set_group_members_mute.assert_not_called()


def test_existing_mute_unchanged_unless_owner_requests_update_or_release():
    client = bot('target')
    assert asyncio.run(set_mute(client, 'g', 'target', 300, automatic=True)) == 'already_muted'
    client.set_group_members_mute.assert_not_called()
    assert asyncio.run(set_mute(client, 'g', 'target', 30 * 86400)) == 'muted'
    assert asyncio.run(set_mute(client, 'g', 'target', 0)) == 'unmuted'
    client.get_group_mute_setting.return_value.members = []
    assert asyncio.run(set_mute(client, 'g', 'target', 0)) == 'not_muted'
    update, release = [call.kwargs['members'][0] for call in client.set_group_members_mute.await_args_list]
    assert update.op == 'update' and update.mute_expire_at
    assert release.op == 'del' and release.mute_expire_at == ''


def test_duration_and_target_limits_are_enforced_before_read_or_write():
    client = bot()
    for seconds in (True, -1, 30 * 86400 + 1, 3.5, '60'):
        assert asyncio.run(set_mute(client, 'g', 'target', seconds)) == 'invalid'
    for seconds in (0, 60, 301, 1799, 1801):
        assert asyncio.run(set_mute(client, 'g', 'target', seconds, automatic=True)) == 'invalid'
    for group, member in (('../g', 'm'), ('g', ''), ('g', 'all members')):
        assert asyncio.run(set_mute(client, group, member, 60)) == 'invalid'
    client.get_group_bot_state.assert_not_called()
    client.set_group_members_mute.assert_not_called()
    for seconds in (300, 600, 1800):
        assert asyncio.run(set_mute(client, 'g', 'target', seconds, automatic=True)) == 'muted'


def test_guard_runs_after_read_and_before_one_write():
    client = bot()
    decisions = iter((False, None, True))

    async def grant():
        assert client.get_group_member.await_count == guard.await_count
        assert not client.set_group_members_mute.called
        allowed = next(decisions)
        if allowed is None:
            raise RuntimeError()
        return allowed

    guard = AsyncMock(side_effect=grant)
    for expected in ('cancelled', 'cancelled', 'muted'):
        assert asyncio.run(set_mute(client, 'g', 'target', 300, guard=guard)) == expected
        assert client.set_group_members_mute.await_count == int(expected == 'muted')
    assert guard.await_count == 3


@pytest.mark.parametrize('failure,status', [
    (TimeoutError(), 'uncertain'), (ActionFailed(Response(500)), 'uncertain'),
    (ActionFailed(Response(403)), 'denied'), (ActionFailed(Response(429)), 'unavailable'),
    ({'code': 11253}, 'uncertain'),
])
def test_failed_or_unknown_results_do_not_retry_or_report_success(failure, status):
    client = bot()
    client.set_group_members_mute.side_effect = [failure]
    assert asyncio.run(set_mute(client, 'g', 'target', 300)) == status
    client.set_group_members_mute.assert_awaited_once()

"""用真实 QQ 事件模型串起解析、群授权、提醒、复核和禁言接口，禁止生产连接。"""
import asyncio
from datetime import datetime, timezone
import itertools
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sothis_bot.qq_official import chat, mai_mute
from test_qq_chat_mai import make, enroll, sdk_handle
from test_qq_migration import event
from test_official_shared_video import shared_event


def owner(root, account='u'):
    path = root / '.config/sothis-qq/maimai-owner.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(dict(name='水桥', admin_digest=chat._digest('maimai-owner', account))), encoding='utf8')


async def setup(home, monkeypatch, *, bound=True, admins=frozenset({'u'})):
    if bound:
        owner(home)
    mai, handle, client = make(home, admins=admins)
    await enroll(mai, handle, client, 'g')
    client.send_to_group.reset_mock()
    client.send_to_group.return_value = SimpleNamespace(id='receipt')
    client.get_group_bot_state = AsyncMock(return_value=SimpleNamespace(member_role='admin'))
    client.get_group_mute_setting = AsyncMock(return_value=SimpleNamespace(members=[]))
    client.set_group_members_mute = AsyncMock(return_value={})
    clock = [datetime.now(timezone.utc).timestamp() - 50]
    monkeypatch.setattr(mai_mute, '_now', lambda: clock[0])
    seq = itertools.count(1)

    async def send(text, *, actor='guest', group='g', target='', quote='', role='member', robot=False,
                   idx=None, mid=None, at=False, when=None):
        idx = idx or str(next(seq))
        ext = ['msg_idx=' + idx]
        fields = {}
        if quote:
            ext.append('ref_msg_idx=' + quote)
            fields['msg_elements'] = [dict(msg_idx=quote, message_type=0, content='旧的禁言 30 天')]
        mentions = []
        if target:
            text += ' <@target>'
            mentions.append(dict(scope='single', id='target', member_openid=target, username='水桥',
                                 bot=False, is_you=False))
        incoming = shared_event('group_at' if at else 'group', id=mid or 'evt-' + idx, content=text,
                                group_openid=group, group_id=group, message_type=103 if quote else 0,
                                timestamp=datetime.fromtimestamp(when or clock[0], timezone.utc).isoformat(),
                                author=dict(id=actor, member_openid=actor, member_role=role, bot=robot),
                                message_scene=dict(source='default', ext=ext),
                                ark_data=None, mentions=mentions, **fields)
        await sdk_handle(handle, client, incoming)

    return mai, handle, client, clock, send


def test_owner_only_controls_are_local_protect_users_and_do_not_repeat(tmp_path, monkeypatch):
    async def run():
        mai, _, bot, _, send = await setup(tmp_path, monkeypatch, admins=frozenset({'u', 'guest'}))
        await send('禁言 10 分钟', actor='guest', target='other')
        await send('禁言 10 分钟', actor='u', target='other', group='unused')
        await send('禁言 10 分钟', actor='u', target='guest')
        await send('禁言 10 分钟', actor='u', target='other', robot=True, at=True)
        bot.set_group_members_mute.assert_not_called()
        await send('禁言状态', actor='u')
        assert '自主禁言已开启' in str(bot.send_to_group.await_args.kwargs['message'])
        await send('禁言 10 分钟', actor='u', target='other', mid='op1', at=True)
        await send('禁言 10 分钟', actor='u', target='other', mid='op1')
        bot.set_group_members_mute.assert_awaited_once()
        first = bot.set_group_members_mute.await_args.kwargs
        member, = first['members']
        assert first['group_id'] == 'g' and member.member_openid == 'other' and member.op == 'add'
        assert '已禁言 10 分钟' in str(bot.send_to_group.await_args.kwargs['message'])
        bot.get_group_mute_setting.return_value.members = [SimpleNamespace(member_openid='other')]
        await send('解禁', actor='u', target='other')
        assert bot.set_group_members_mute.await_args.kwargs['members'][0].op == 'del'
        mai.transport.submit.assert_not_awaited()
    asyncio.run(run())


def test_no_bound_owner_no_manual_action(tmp_path, monkeypatch):
    async def run():
        _, _, bot, _, send = await setup(tmp_path, monkeypatch, bound=False)
        await send('禁言', actor='u', target='guest')
        bot.set_group_members_mute.assert_not_called()
    asyncio.run(run())


def test_no_reliable_warning_target_never_calls_review_or_qq(tmp_path, monkeypatch):
    async def run():
        mai, handle, bot, _, _ = await setup(tmp_path, monkeypatch)
        review = AsyncMock(return_value=-1)
        monkeypatch.setattr(mai_mute, 'judge', review)
        await handle(bot, event('group', user='guest', id='noindex', text='你个傻逼'))
        review.assert_not_called()
        bot.send_to_group.assert_not_called()
        bot.set_group_members_mute.assert_not_called()
        mai.transport.submit.assert_awaited_once()
    asyncio.run(run())


def test_quote_fallback_is_group_and_authorization_scoped(tmp_path, monkeypatch):
    async def run():
        mai, handle, bot, _, send = await setup(tmp_path, monkeypatch)
        await enroll(mai, handle, bot, 'other')
        await send('刚才的发言', idx='known')
        await send('把他禁言十分钟', actor='u', quote='known', group='other')
        await send('把他禁言十分钟', actor='u', quote='known', target='another')
        bot.set_group_members_mute.assert_not_called()
        await send('把他禁言十分钟', actor='u', quote='known')
        bot.set_group_members_mute.assert_awaited_once()
        assert bot.set_group_members_mute.await_args.kwargs['members'][0].member_openid == 'guest'
        mai.scope.change('pause', 1, 0)
        mai.scope.change('resume', 1, 1)
        await send('禁言 10 分钟', actor='u', quote='known')
        assert bot.set_group_members_mute.await_count == 1
    asyncio.run(run())


def test_spam_warning_is_acknowledged_and_only_new_messages_can_mute(tmp_path, monkeypatch):
    async def run():
        mai, handle, bot, clock, send = await setup(tmp_path, monkeypatch)
        await enroll(mai, handle, bot, 'second')
        bot.send_to_group.reset_mock()
        for i in range(4):
            await send('反复刷屏', idx=f'a{i}')
            await send('反复刷屏', idx=f'a{i}', mid=f'duplicate-{i}')
        bot.send_to_group.assert_not_awaited()
        await send('反复刷屏')
        assert bot.send_to_group.await_count == 1
        assert '别刷屏' in str(bot.send_to_group.await_args.kwargs['message'])
        assert bot.send_to_group.await_args.kwargs['message']['reference']
        for _ in range(5):
            await send('反复刷屏')
        clock[0] += 3
        for _ in range(5):
            await send('反复刷屏', group='second')
            await send('反复刷屏', actor='someone')
        for _ in range(4):
            await send('反复刷屏')
        bot.set_group_members_mute.assert_not_called()
        await send('反复刷屏')
        bot.set_group_members_mute.assert_awaited_once()
        assert bot.set_group_members_mute.await_args.kwargs['group_id'] == 'g'
        assert bot.set_group_members_mute.await_args.kwargs['members'][0].member_openid == 'guest'
        assert '已禁言 5 分钟' in str(bot.send_to_group.await_args.kwargs['message'])
    asyncio.run(run())


@pytest.mark.parametrize(('line', 'seconds'), [('你就是傻逼', 600), ('政治立场站哪边', 1800)])
def test_content_decision_uses_post_warning_evidence_only(tmp_path, monkeypatch, line, seconds):
    async def run():
        _, _, bot, clock, send = await setup(tmp_path, monkeypatch)
        review = AsyncMock(side_effect=[-1, seconds])
        monkeypatch.setattr(mai_mute, 'judge', review)
        await send(line, actor='u')
        await send(line, role='admin')
        await send(line, role='owner')
        await send(line, robot=True)
        await send(line, group='not-enabled')
        review.assert_not_called()
        await send(line, target='friend')
        assert review.await_args.kwargs['targeted']
        assert not review.await_args.kwargs['warned']
        bot.set_group_members_mute.assert_not_called()
        clock[0] += 3
        await send(line + '又一次')
        assert review.await_args.args[1] == [line + '又一次']
        assert review.await_args.kwargs['warned']
        assert bot.set_group_members_mute.await_args.kwargs['members'][0].member_openid == 'guest'
        assert f'已禁言 {seconds // 60} 分钟' in str(bot.send_to_group.await_args.kwargs['message'])
    asyncio.run(run())


@pytest.mark.parametrize('reason', ['no_receipt', 'send_failed', 'not_admin', 'expired', 'resume', 'owner_unmute'])
def test_no_punishment_without_live_warning(tmp_path, monkeypatch, reason):
    async def run():
        mai, _, bot, clock, send = await setup(tmp_path, monkeypatch)
        if reason == 'no_receipt':
            bot.send_to_group.return_value = {}
        elif reason == 'send_failed':
            bot.send_to_group.side_effect = RuntimeError()
        elif reason == 'not_admin':
            bot.get_group_bot_state.return_value.member_role = 'member'
        review = AsyncMock(side_effect=lambda *a, **kw: 300 if kw['warned'] else -1)
        monkeypatch.setattr(mai_mute, 'judge', review)
        await send('你是个傻逼')
        if reason == 'resume':
            mai.scope.change('pause', 1, 0)
            mai.scope.change('resume', 1, 1)
        if reason == 'owner_unmute':
            await send('解禁', actor='u', target='guest')
        clock[0] += 601 if reason == 'expired' else 4
        await send('你是个傻逼')
        bot.set_group_members_mute.assert_not_called()
    asyncio.run(run())


def test_pause_while_qq_checks_permission_cancels_the_write(tmp_path, monkeypatch):
    async def run():
        mai, _, bot, clock, send = await setup(tmp_path, monkeypatch)
        monkeypatch.setattr(mai_mute, 'judge', AsyncMock(side_effect=[-1, 300]))
        await send('你是个傻逼')
        clock[0] += 3

        async def pause(**kwargs):
            mai.scope.change('pause', 1, 0)
            return SimpleNamespace(members=[])

        bot.get_group_mute_setting.side_effect = pause
        await send('你是个傻逼')
        bot.set_group_members_mute.assert_not_called()
    asyncio.run(run())


def test_owner_can_pause_autonomy_per_group_and_manual_still_works(tmp_path, monkeypatch):
    async def run():
        mai, handle, bot, _, send = await setup(tmp_path, monkeypatch)
        await send('关闭自主禁言', actor='u')
        assert '已关闭' in str(bot.send_to_group.await_args.kwargs['message'])
        await enroll(mai, handle, bot, 'other')
        await send('禁言状态', actor='u', group='other')
        assert '已开启' in str(bot.send_to_group.await_args.kwargs['message'])
        decision = AsyncMock(return_value=-1)
        monkeypatch.setattr(mai_mute, 'judge', decision)
        await send('你个傻逼')
        decision.assert_not_called()
        await send('禁言', actor='u', target='guest')
        bot.set_group_members_mute.assert_awaited_once()
        await send('开启自主禁言', actor='u')
        await send('你个傻逼')
        decision.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize('action', ['解禁', '关闭自主禁言', '超时'])
def test_owner_or_expiry_cancels_in_flight_review_before_post(tmp_path, monkeypatch, action):
    async def run():
        _, _, bot, clock, send = await setup(tmp_path, monkeypatch)
        monkeypatch.setattr(mai_mute, 'judge', AsyncMock(side_effect=[-1, 600]))
        await send('你是个傻逼')
        clock[0] += 599 if action == '超时' else 4
        started, resume = asyncio.Event(), asyncio.Event()

        async def wait(**kwargs):
            started.set()
            await resume.wait()
            return SimpleNamespace(members=[])

        bot.get_group_mute_setting.side_effect = wait
        pending = asyncio.create_task(send('你就是个傻逼'))
        await asyncio.wait_for(started.wait(), 2)
        if action == '超时':
            clock[0] += 2
        else:
            cancel = asyncio.create_task(send(action, actor='u', target='guest' if action == '解禁' else ''))
            await asyncio.sleep(.04)
        resume.set()
        await asyncio.wait_for(pending, 2)
        if action != '超时':
            await asyncio.wait_for(cancel, 2)
        bot.set_group_members_mute.assert_not_called()
    asyncio.run(run())


@pytest.mark.parametrize(('extra', 'minutes'), [(3, 10), (7, 30)])
def test_faster_repeat_spam_can_reach_both_higher_tiers(tmp_path, monkeypatch, extra, minutes):
    async def run():
        _, _, bot, clock, send = await setup(tmp_path, monkeypatch)
        for _ in range(5):
            await send('重复发言')
        clock[0] += 4
        for _ in range(4):
            await send('重复发言')
        pending = asyncio.create_task(send('重复发言'))
        await asyncio.sleep(.05)
        for _ in range(extra):
            await send('重复发言')
        await pending
        bot.set_group_members_mute.assert_awaited_once()
        assert f'已禁言 {minutes} 分钟' in str(bot.send_to_group.await_args.kwargs['message'])
    asyncio.run(run())

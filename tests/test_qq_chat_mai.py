"""官方 QQ 麦麦接入。全程使用临时授权、模拟服务及合成群事件。"""
import asyncio
from datetime import timedelta
import json
import re
from unittest.mock import AsyncMock, patch

from scripts import setup_qq_chat
from sothis_bot.qq_official import chat, plugin
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.mai_chat import MaiChat
from test_qq_chat import make_service
from test_qq_migration import bot, event


def make(home, *, wired=True):
    service = make_service(home, pair_digest='0' * 64, pair_expires=0) if wired else None
    assert not wired or service.maimai
    mai = MaiChat(home, 'app', service, dict(bot_id='a'*32, token='b'*64, model_token='c'*64))
    mai.transport = AsyncMock()
    mai.transport.connected = True
    mai.transport.submit.return_value = '回答'
    mai._listening = True
    config = PilotConfig('app', 'synthetic', users=frozenset({'u'}), accept_joined_groups=True)
    return mai, plugin.register(config, mai=mai).handlers[0].call, bot()


async def enroll(mai, handle, client, room):
    await handle(client, event('group_at', group=room, text='群码', id='pair-' + room))
    code, = re.findall('[0-9]{8}', str(client.send_to_group.await_args.kwargs['message']))
    mai.scope.add(code, room)


def test_explicit_multiple_rooms_only_and_no_original_command_or_bot_loop(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        for room in ('one', 'two'):
            await enroll(mai, handle, client, room)
        for kind, msg in [('group', '别人聊天'), ('group_at', '有人吗'), ('c2c', '你好')]:
            await handle(client, event(kind, group='other', text=msg, id=kind))
        mai.transport.submit.assert_not_awaited()
        for room in ('one', 'two'):
            incoming = event('group', group=room, text='今天八强')
            await handle(client, incoming)
            await handle(client, incoming)
            await handle(client, event('group_at', group=room, id='ask', text='今天打得如何'))
            await handle(client, event('group', group=room, id='link', text='https://example.com'))
            await handle(client, event('group_at', group=room, id='ping', text='ping'))
            await handle(client, event('group_at', group=room, id='price', text='卡价 青眼白龙'))
            robot = event('group_at', group=room, user='robot', id='loop', text='你好')
            robot.author.bot = True
            await handle(client, robot)
        calls = mai.transport.submit.await_args_list
        assert [c.kwargs['mention'] for c in calls] == [False, True, False, True]
        assert calls[0].args[:2] == calls[1].args[:2]
        assert calls[0].args[0] != calls[2].args[0] and calls[0].args[1] != calls[2].args[1]
        assert all(re.fullmatch('[a-f0-9]{64}', x) for c in calls for x in c.args[:3])
        replies = client.send_to_group.await_args_list
        assert [c.kwargs['group_openid'] for c in replies if c.kwargs['msg_id'] == 'ask'] == ['one', 'two']
        assert not any(c.kwargs['msg_id'] == 'loop' for c in replies)
        with patch('sothis_bot.qq_official.help.send_help', new_callable=AsyncMock) as help:
            for room in ('one', 'other'):
                await handle(client, event('group_at', group=room, id='help', text='帮助'))
            assert [c.kwargs for c in help.await_args_list] == [{'chat': 'maimai'}, {}]
    asyncio.run(run())


def test_pause_disarms_inflight_but_does_not_block_normal_commands(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'target')
        started, release = asyncio.Event(), asyncio.Event()

        async def reply(*args, **kwargs):
            started.set()
            await release.wait()
            return '迟到的回复'

        mai.transport.submit.side_effect = reply
        pending = asyncio.create_task(handle(client, event('group_at', group='target', text='你好')))
        await asyncio.wait_for(started.wait(), 3)
        await handle(client, event('group_at', group='target', text='ping', id='ping'))
        assert 'pong' in str(client.send_to_group.await_args.kwargs['message']).lower()
        key = mai.scope.listing()['groups'][0]['id']
        mai.scope.change('pause', key, 0)
        await handle(client, event('group', group='target', text='不应转发', id='later'))
        mai.scope.change('resume', key, 1)
        release.set()
        await pending
        mai.transport.submit.assert_awaited_once()
        assert client.send_to_group.await_count == 2
    asyncio.run(run())


def test_missing_key_never_observes_and_status_visible(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path, wired=False)
        await enroll(mai, handle, client, 'g')
        for n, kind in enumerate(['group', 'group_at']):
            await handle(client, event(kind, text='你好', id=str(n)))
        mai.transport.submit.assert_not_awaited()
        assert '没有接通模型' in str(client.send_to_group.await_args.kwargs['message'])
        mai._pulse(mai._status())
        assert mai.scope.listing()['groups'][0]['status'] == 'unconfigured'
    asyncio.run(run())


def test_mai_setup_has_no_legacy_pair_prompt_or_visible_key(monkeypatch, capsys):
    key = 'sk-' + 'synthetic' * 3
    public = iter(['proj_test', (chat._today() + timedelta(days=1)).isoformat()])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    calls = []
    monkeypatch.setattr(setup_qq_chat.subprocess, 'run', lambda *a, **kw: calls.append(kw))
    with patch.object(setup_qq_chat.getpass, 'getpass', return_value=key) as hidden:
        assert setup_qq_chat.main(['--maimai']) == 0
        hidden.assert_called_once()
    assert json.loads(calls[0]['input'])['pair_digest'] == '0' * 64
    assert key not in capsys.readouterr().out

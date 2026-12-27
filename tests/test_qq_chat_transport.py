"""使用本机临时 WebSocket 服务和合成会话，不连接 QQ 或模型。"""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from sothis_bot.qq_official import mai_transport as mai


GROUP, OTHER, USER, EVENT, SECOND = (c * 64 for c in 'abcde')
BOT = 'f' * 32
TOKEN = 'synthetic-test'


@asynccontextmanager
async def connected(monkeypatch):
    connections = asyncio.Queue()
    incoming = asyncio.Queue()

    async def receive(request):
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        await connections.put((ws, request.headers))
        async for frame in ws:
            await incoming.put(json.loads(frame.data))
        return ws

    app = web.Application()
    app.router.add_get(f'/maim/{BOT}/ws', receive)
    async with TestServer(app) as server:
        monkeypatch.setattr(mai, '_BASE', f'ws://127.0.0.1:{server.port}/maim')
        monkeypatch.setattr(mai, '_RECONNECT', 0.01)
        transport = mai.MaiTransport(BOT, TOKEN)
        assert not transport.connected
        assert await transport.submit(GROUP, USER, EVENT, '离线不排队', mention=True) is None
        try:
            async with asyncio.timeout(4):
                await transport.start()
                await transport.start()
                ws, headers = await connections.get()
                while not transport.connected:
                    await asyncio.sleep(0)
                assert headers['authorization'] == TOKEN and headers['platform'] == 'sothis'
                yield transport, ws, incoming, connections
        finally:
            await transport.close()
            await transport.close()
            assert not transport.connected


def reply(group, target, answer):
    return {
        'message_info': {
            'platform': 'sothis', 'message_id': 'outbound', 'user_info': {'user_id': 'sothis'},
            'group_info': {'group_id': group}, 'additional_config': {'sothis_reply_to': target},
        },
        'message_segment': {'type': 'seglist', 'data': [{'type': 'text', 'data': answer}]},
    }


def test_passive_context_and_two_independent_groups(monkeypatch):
    async def check():
        async with connected(monkeypatch) as (transport, ws, incoming, _):
            assert await transport.submit(GROUP, USER, SECOND, '我今天八强', mention=False) is None
            passive = await incoming.get()
            assert passive['message_info']['additional_config'] == {'at_bot': False}
            assert passive['message_segment']['data'] == [{'type': 'text', 'data': '我今天八强'}]
            first = asyncio.create_task(transport.submit(GROUP, USER, EVENT, '刚才说什么', mention=True))
            active = await incoming.get()
            info = active['message_info']
            assert active['account_id'] == info['platform'] == 'sothis'
            assert info['group_info']['group_id'] == GROUP and info['message_id'] == EVENT
            assert info['user_info'] == {'user_id': USER, 'user_nickname': '群友cccccc'}
            assert info['additional_config'] == {'at_bot': True}
            assert active['message_segment']['data'] == [
                {'type': 'at', 'data': 'sothis'}, {'type': 'text', 'data': '刚才说什么'},
            ]
            assert await transport.submit(GROUP, USER, EVENT, '重复消息', mention=True) is None
            other = asyncio.create_task(transport.submit(OTHER, USER, EVENT, '另一个群', mention=True))
            assert (await incoming.get())['message_info']['group_info']['group_id'] == OTHER
            await ws.send_json(reply(OTHER, EVENT, '其他群的回答'))
            assert await other == '其他群的回答' and not first.done()
            await ws.send_json(reply(GROUP, EVENT, '进八强了！'))
            assert await first == '进八强了！'
            assert incoming.empty()
    asyncio.run(check())


def test_no_unrelated_or_untrusted_output(monkeypatch):
    async def check():
        async with connected(monkeypatch) as (transport, ws, incoming, _):
            result = asyncio.create_task(transport.submit(GROUP, USER, EVENT, '问', mention=True))
            await incoming.get()
            await ws.send_str('malformed')
            await ws.send_json([])
            for key, value in [('group_info', {'group_id': OTHER}), ('platform', 'other'),
                               ('user_info', {'user_id': USER}), ('additional_config', {}),
                               ('additional_config', {'sothis_reply_to': []})]:
                frame = reply(GROUP, EVENT, '不可信')
                frame['message_info'][key] = value
                await ws.send_json(frame)
            unrelated = reply(GROUP, SECOND, '显示引用不能作为回复依据')
            unrelated['message_segment']['data'].insert(0, {'type': 'reply', 'data': EVENT})
            await ws.send_json(unrelated)
            media = reply(GROUP, EVENT, '混合内容')
            media['message_segment']['data'].append({'type': 'image', 'data': 'synthetic'})
            await ws.send_json(media)
            good = reply(GROUP, EVENT, '  这次')
            good['message_segment']['data'].extend([
                {'type': 'reply', 'data': EVENT}, {'type': 'text', 'data': '八强！ '},
            ])
            await ws.send_json(good)
            assert await result == '这次八强！'
    asyncio.run(check())


def test_timeout_disconnect_and_cancel_never_replay(monkeypatch):
    async def check():
        async with connected(monkeypatch) as (transport, ws, incoming, connections):
            monkeypatch.setattr(mai, '_REPLY_TIMEOUT', 0.05)
            assert await transport.submit(GROUP, USER, EVENT, '超时', mention=True) is None
            await incoming.get()
            monkeypatch.setattr(mai, '_REPLY_TIMEOUT', 55)
            next_request = asyncio.create_task(transport.submit(GROUP, USER, SECOND, '新问题', mention=True))
            await incoming.get()
            await ws.send_json(reply(GROUP, EVENT, '晚到的回答'))
            await ws.close()
            assert await next_request is None
            again, _ = await connections.get()
            while not transport.connected:
                await asyncio.sleep(0)
            cancelled = asyncio.create_task(transport.submit(GROUP, USER, '1' * 64, '取消', mention=True))
            assert (await incoming.get())['message_info']['message_id'] == '1' * 64
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            assert not transport._pending
            answered = asyncio.create_task(transport.submit(GROUP, USER, '2' * 64, '继续', mention=True))
            await incoming.get()
            await again.send_json(reply(GROUP, '1' * 64, '已取消'))
            await again.send_json(reply(GROUP, '2' * 64, '正常'))
            assert await answered == '正常'
    asyncio.run(check())


def test_hook_copies_only_the_real_reply_target(monkeypatch):
    hooks = []

    def register(hook, **options):
        hooks.append(hook)
        return lambda method: method

    monkeypatch.setitem(sys.modules, 'maibot_sdk', SimpleNamespace(MaiBotPlugin=object, HookHandler=register))
    folder = Path(__file__).resolve().parents[1] / 'deploy/maibot/sothis_reply'
    plugin = runpy.run_path(str(folder / 'plugin.py'))['create_plugin']()
    assert hooks == ['send_service.after_build_message']
    message = {'platform': 'sothis', 'message_info': {'additional_config': {'x': 1}}, 'reply_to': EVENT}
    result = asyncio.run(plugin.tag_reply(message, typing=False))
    assert result['modified_kwargs']['typing'] is False
    extra = result['modified_kwargs']['message']['message_info']['additional_config']
    assert extra == {'x': 1, 'sothis_reply_to': EVENT}
    assert message['message_info']['additional_config'] == {'x': 1}
    message['platform'] = 'webui'
    assert asyncio.run(plugin.tag_reply(message)) == {'action': 'continue'}


def test_credentials_and_url_cannot_be_repurposed():
    for bot_id, token in [('invalid/path', TOKEN), (BOT, 'invalid header'), (BOT, '')]:
        with pytest.raises(ValueError) as exc:
            mai.MaiTransport(bot_id, token)
        assert 'invalid' not in str(exc.value) and TOKEN not in str(exc.value)

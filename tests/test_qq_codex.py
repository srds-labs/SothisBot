"""合成 QQ 事件、私有 Unix socket 与本地 Codex 协议替身。"""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from scripts.qq_codex import Client, Manager, Notice, TOOL, clean
from sothis_bot.qq_official.chat import _digest
from sothis_bot.qq_official.codex_bridge import CodexBridge
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.events import request_from_event
from test_qq_migration import event


def bridge(home):
    return CodexBridge(PilotConfig('app', 'fake', admins=frozenset(['u', 'other'])), home)


def test_scope_and_rich_text(tmp_path):
    async def check():
        server = bridge(tmp_path)
        server.owner = 'u'
        server.connection = SimpleNamespace(write=lambda _: pytest.fail('forwarded'))
        bot = SimpleNamespace(self_id='app', send=AsyncMock())

        async def handle(e):
            return await server.handle(bot, e, request_from_event(bot, e))

        assert not await handle(event(kind='group', text='Codex'))
        assert not await handle(event(user='other', text='Codex'))
        assert not await handle(event(text='项目'))
        bot.interaction = object()
        assert not await handle(event(text='Codex'))
        bot.interaction = None
        assert await handle(event(text='Codex').model_copy(update={'reply': True}))
        assert await handle(event(text='Codex').model_copy(update={'message_type': 103}))
        server.connection = None
        assert await handle(event(text='Codex'))
        assert '未连接' in str(bot.send.call_args.args[-1])
        assert not await handle(event(text='ping'))

    asyncio.run(check())


@pytest.mark.skipif(os.name != 'posix', reason='生产 QQ 使用 Unix socket')
def test_ssh_session_and_exit():
    async def check(home):
        server = bridge(home)
        config = home / '.config/sothis-qq'
        config.mkdir(parents=True)
        pin = config / 'codex-owner'
        pin.write_text(_digest('codex-owner', 'outsider'))
        pin.chmod(0o600)
        base = home / '.local/share/sothis-qq'
        base.mkdir(mode=0o700, parents=True)
        await server.start()
        assert not server.server
        pin.write_text(_digest('codex-owner', 'u'))
        await server.start()
        reader, writer = await asyncio.open_unix_connection(base / 'codex.sock')
        writer.write(b'sothis-codex-1\n')
        assert json.loads(await reader.readline()) == {'ping': True}
        writer.write(b'{"pong":true}\n')
        for _ in range(10):
            if server.connection:
                break
            await asyncio.sleep(.01)
        bot = SimpleNamespace(self_id='app', send=AsyncMock())

        async def send(text):
            e = event(text=text)
            return await server.handle(bot, e, request_from_event(bot, e))

        assert await send('Codex')
        first = json.loads(await reader.readline())
        assert first['text'] == ''
        writer.write(json.dumps(dict(id=first['id'], text='ready')).encode() + b'\n')
        await asyncio.gather(*server.deliveries)
        assert str(bot.send.call_args.args[-1]) == 'ready'
        assert await send('新建 abc 测试')
        second = json.loads(await reader.readline())
        assert second['session'] == first['session'] and second['text'] == '新建 abc 测试'
        assert await send('退出')
        assert not await send('ping')
        writer.close()
        await asyncio.gather(*server.deliveries)
        assert bot.send.await_count == 2
        await server.close()

    with tempfile.TemporaryDirectory(dir='/tmp') as tmp:
        asyncio.run(asyncio.wait_for(check(Path(tmp)), 5))


class Fake:
    def __init__(self, root):
        self.jobs, self.calls, self.root = {}, [], str(root)
        self.status = 'completed'
        self.allowance = AsyncMock(return_value='ok')

    async def call(self, method, **params):
        self.calls.append((method, params))
        thread = dict(id='thread-12345678', name='任务', updatedAt=1700000000,
                      status={'type': 'notLoaded'}, cwd=self.root)
        if method == 'thread/list':
            return dict(data=[thread, dict(thread, id='hidden', cwd='/outside')])
        if method == 'thread/turns/list':
            return dict(data=[dict(status=self.status, items=[dict(type='agentMessage', text='回复')])])
        if method == 'turn/start':
            return dict(turn=dict(id='turn'))
        return dict(thread=thread, cwd=self.root, modelProvider='openai',
                    sandbox=dict(type='readOnly' if params.get('ephemeral') else 'workspaceWrite'))


def test_manager_resume_and_unknown_state(tmp_path):
    async def check():
        client = Fake(tmp_path)
        m = Manager(client, {'SothisBot': str(tmp_path)})
        assert '12345678' in await m.handle('s', '任务')
        assert 'hidden' not in m.known
        assert '不存在' in await m.handle('s', '新建 ../other test')
        client.status = 'interrupted'
        assert '无法确认' in await m.handle('s', '继续 12345678 做完')
        assert not any(name == 'turn/start' for name, _ in client.calls)
        client.status = 'completed'
        work = asyncio.create_task(m.handle('s', '继续 12345678 做完'))
        await asyncio.sleep(0)
        job = client.jobs['thread-12345678']
        assert '正在执行' in await m.handle('s', '进度')
        assert '12345678' in await m.handle('s', '运行中')
        assert '还在运行' in await m.handle('s', '做完')
        assert dict(client.calls)['thread/resume']['sandbox'] == 'workspace-write'
        assert dict(client.calls)['turn/start']['input'][0]['text'] == '做完'
        job.update('turn/completed', dict(turn=dict(id='other', status='completed')))
        assert not job.done.is_set()
        job.update('item/completed', dict(turnId='turn', item=dict(type='agentMessage', text='完成')))
        job.update('turn/completed', dict(turn=dict(id='turn', status='completed')))
        assert '完成' in await work
        assert not client.jobs
        assert '回复' in await m.handle('s', '结果')

    asyncio.run(check())


def test_manager_proposal_is_bound_to_turn_and_session(tmp_path):
    async def check():
        client = Fake(tmp_path)
        m = Manager(client, {'Demo': str(tmp_path)})
        work = asyncio.create_task(m.handle('s', '帮我在 Demo 项目新建检查任务'))
        await asyncio.sleep(0)
        job = client.jobs[m.chat]
        p = dict(threadId=m.chat, turnId='turn', tool=TOOL['name'], arguments={'command': '新建 Demo 检查'})
        with pytest.raises(ValueError):
            await m.tool(dict(p, turnId='different'))
        assert '等待' in await m.tool(p)
        job.update('turn/completed', dict(turn=dict(id='turn', status='completed')))
        assert '确认' in await work
        assert '没有待确认' in await m.handle('new', '确认')
        assert len([k for k, _ in client.calls if k == 'turn/start']) == 1

    asyncio.run(check())


def test_confirm_only_once_and_check_provider(tmp_path):
    async def check():
        client = Fake(tmp_path)
        m = Manager(client, {'Demo': str(tmp_path)})
        m.session = 's'
        m.proposal = '新建 Demo 检查'
        m.proposed_at = asyncio.get_running_loop().time()
        work = asyncio.create_task(m.handle('s', '确认'))
        await asyncio.sleep(0)
        assert '没有待确认' in await m.handle('s', '确认')
        job = client.jobs['thread-12345678']
        job.update('turn/completed', dict(turn=dict(id='turn', status='completed')))
        assert 'Demo' in await work
        assert dict(client.calls)['thread/start']['cwd'] == str(tmp_path)
        assert sum(k == 'turn/start' for k, _ in client.calls) == 1
        client.call = AsyncMock(return_value=dict(thread=dict(id='bad'), cwd=str(tmp_path),
                                                sandbox=dict(type='workspaceWrite'), modelProvider='other'))
        assert '未执行' in await m.handle('s', '新建 Demo 检查')
        assert client.call.await_count == 1

    asyncio.run(check())


def test_account_and_credit_guards():
    async def check():
        c = Client(None)
        for account, limit in [('apiKey', 20), ('chatgpt', 100), ('chatgpt', None)]:
            c.call = AsyncMock(side_effect=[dict(account=dict(type=account)), dict(rateLimits=dict(
                primary=dict(usedPercent=limit) if limit else None))])
            with pytest.raises(Notice):
                await c.allowance()
        assert 'fakevalue' not in clean('password=fakevalue')
    asyncio.run(check())

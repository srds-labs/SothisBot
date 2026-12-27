"""只向临时回环站点兑换合成票据，绝不启动真实宿主进程。"""
import asyncio
from http.cookies import SimpleCookie
import json
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiohttp import web
from aiohttp.test_utils import TestServer
import pytest

from sothis_bot.qq_official import mai_session as mai


NAME = 'maibot_host_session_' + 'a'*12
SELECT = 'maibot_host_selection_' + 'a'*12
APP = 'synthetic-editor'


def test_ticket_is_server_only_and_logout_reaches_native(tmp_path, monkeypatch):
    root = tmp_path / 'sothis-mai'
    attempts, deleted = [], []
    ticket = 'T'*43

    def run_cli(args, **kwargs):
        assert args == [root / '.venv/bin/maibot', 'host', 'open-webui', '-d', root / 'instance']
        assert kwargs['cwd'] == root and kwargs['timeout'] <= 10
        assert kwargs['stderr'] == subprocess.DEVNULL and kwargs['stdin'] == subprocess.DEVNULL
        assert not kwargs.get('shell') and kwargs['check']
        attempts.append(1)
        return SimpleNamespace(stdout=json.dumps({'url': mai.BASE + '/bots#ticket=' + ticket}).encode())

    async def exchange(request):
        assert request.headers['X-MaiBot-Host'] == '1'
        assert not request.cookies and 'Authorization' not in request.headers
        assert await request.json() == {'ticket': ticket}
        response = web.json_response({'authenticated': True})
        response.set_cookie(NAME, 'B'*43, httponly=True)
        response.set_cookie('other', 'not-for-editor')
        return response

    async def logout(request):
        assert request.headers['X-MaiBot-Host'] == '1'
        deleted.append(dict(request.cookies))
        return web.json_response({'authenticated': False})

    async def run():
        app = web.Application()
        app.router.add_post('/api/host/session', exchange)
        app.router.add_delete('/api/host/session', logout)
        async with TestServer(app) as server:
            monkeypatch.setattr(mai, '_ENDPOINT', str(server.make_url('/api/host/session')))
            monkeypatch.setattr(subprocess, 'run', run_cli)
            sessions = mai.MaiSessions(tmp_path)
            received = await asyncio.gather(*(sessions.cookies(APP) for _ in range(5)))
            assert all(item == {NAME: 'B'*43} for item in received)
            assert len(attempts) == 1
            received[0].clear()
            assert await sessions.cookies(APP) == {NAME: 'B'*43}
            await sessions.revoke(APP)
            await sessions.revoke('')
            sessions.discard('x' * 129)
            assert deleted == [{NAME: 'B'*43}]
            with pytest.raises(OSError):
                await sessions.refresh(APP, received[1])
            assert not sessions._entries

    asyncio.run(run())


def test_login_isolation_safe_selection_and_coalesced_refresh(tmp_path, monkeypatch):
    async def run():
        exchange = AsyncMock(side_effect=[(NAME, c*43) for c in 'abc'])
        monkeypatch.setattr(mai, '_exchange', exchange)
        sessions = mai.MaiSessions(tmp_path)
        old = await sessions.cookies(APP)
        other = await sessions.cookies('synthetic-second')
        assert old != other
        assert all(isinstance(k, bytes) and len(k) == 32 for k in sessions._entries)
        sessions.select(APP, SimpleCookie({SELECT: '9'*32, NAME: 'wrong'}))
        sessions.select(APP, SimpleCookie({SELECT: 'not-a-bot', SELECT[:-1]+'b': '0'*32}))
        assert await sessions.cookies(APP) == {NAME: 'a'*43, SELECT: '9'*32}
        assert await sessions.cookies('synthetic-second') == other
        updates = await asyncio.gather(*(sessions.refresh(APP, old) for _ in range(8)))
        assert all(item == {NAME: 'c'*43, SELECT: '9'*32} for item in updates)
        assert exchange.await_count == 3
        sessions.select(APP, SimpleCookie({SELECT: ''}))
        assert (await sessions.cookies(APP))[SELECT] == ''
        sessions.discard(APP)
        with pytest.raises(OSError):
            await sessions.refresh(APP, old)
    asyncio.run(run())


def test_logout_during_ticket_exchange_does_not_restore_session(tmp_path, monkeypatch):
    async def run():
        started = asyncio.Event()
        finish = asyncio.Event()

        async def exchange(root):
            started.set()
            await finish.wait()
            return NAME, 'c'*43

        logout = AsyncMock()
        monkeypatch.setattr(mai, '_exchange', exchange)
        monkeypatch.setattr(mai, '_logout', logout)
        sessions = mai.MaiSessions(tmp_path)
        task = asyncio.create_task(sessions.cookies(APP))
        await asyncio.wait_for(started.wait(), 1)
        await sessions.revoke(APP)
        finish.set()
        with pytest.raises(OSError):
            await task
        assert not sessions._entries
        logout.assert_awaited_once_with(NAME, 'c'*43)
    asyncio.run(run())


def test_idle_limit_capacity_and_rate_limit(tmp_path, monkeypatch):
    async def run():
        now = 0
        monkeypatch.setattr(mai, 'time', SimpleNamespace(monotonic=lambda: now))
        monkeypatch.setattr(mai, '_MAX_SESSIONS', 2)
        monkeypatch.setattr(mai, '_MAX_EXCHANGES', 3)
        exchange = AsyncMock(side_effect=[(NAME, c*43) for c in 'abcd'])
        monkeypatch.setattr(mai, '_exchange', exchange)
        sessions = mai.MaiSessions(tmp_path)
        await sessions.cookies(APP)
        await sessions.cookies('second')
        last = await sessions.cookies('third')
        assert len(sessions._entries) == 2
        with pytest.raises(OSError):
            await sessions.cookies(APP)
        assert await sessions.cookies('third') == last
        now = mai._IDLE + 1
        assert await sessions.cookies('third') != last
        assert len(sessions._entries) == 1
    asyncio.run(run())


def test_untrusted_cli_result_rejected_and_throttled(tmp_path, monkeypatch, capsys):
    async def run():
        attempts = []

        def fake(*args, **kwargs):
            attempts.append(True)
            return SimpleNamespace(stdout=b'{"url":"http://wrong.invalid/bots#ticket=private-fixture"}')

        monkeypatch.setattr(subprocess, 'run', fake)
        monkeypatch.setattr(mai, '_client', lambda: pytest.fail('未验证票据不能请求宿主'))
        sessions = mai.MaiSessions(tmp_path)
        for _ in range(4):
            with pytest.raises(OSError) as caught:
                await sessions.cookies(APP)
            assert 'private-fixture' not in str(caught.value)
        assert len(attempts) == 1

    asyncio.run(run())
    assert 'private-fixture' not in str(capsys.readouterr())


@pytest.mark.parametrize('mode', ['redirect', 'bad-cookie', 'unauthenticated'])
def test_exchange_fails_closed(tmp_path, monkeypatch, mode):
    async def run():
        calls = []

        async def serve(request):
            calls.append(request.path)
            if mode == 'redirect' and request.path == '/session':
                raise web.HTTPTemporaryRedirect('/unexpected')
            response = web.json_response({'authenticated': mode != 'unauthenticated'})
            response.set_cookie(NAME, 'wrong' if mode == 'bad-cookie' else 'a'*43)
            return response

        app = web.Application()
        app.router.add_route('*', '/{path:.*}', serve)
        async with TestServer(app) as server:
            monkeypatch.setattr(mai, '_ENDPOINT', str(server.make_url('/session')))
            monkeypatch.setattr(mai, '_ticket', lambda _: 't'*43)
            with pytest.raises(OSError):
                await mai.MaiSessions(tmp_path).cookies(APP)
            assert calls == ['/session']
    asyncio.run(run())

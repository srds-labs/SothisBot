"""原版管理页只复用既有登录，通过回环测试服务验证 HTTP 和 WebSocket。"""
import asyncio
from contextlib import contextmanager
import json
from threading import Thread
from unittest.mock import AsyncMock

from aiohttp import web
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from sothis_bot.qq_official import mai_dashboard as dashboard
from sothis_bot.qq_official.editor_web import create_app
from sothis_bot.qq_official.output_templates import Store
from sothis_bot.services.mycard_archive.admin_auth import AdminAuth, password_record


ORIGIN = 'https://editor.example'
BROWSER = {'origin': ORIGIN}
BOT = '/api/host/bots/' + 'a' * 32 + '/proxy/api/webui'
PAGE = '/config/bot?tab=bot'
BODY = '<script>const theme = 1;</script><script type="module" src="/assets/test.js"></script>'
PASSWORD = 'synthetic-admin-example'


@contextmanager
def upstream(handler):
    loop = asyncio.new_event_loop()
    thread = Thread(target=loop.run_forever, daemon=True)
    thread.start()
    async def start():
        app = web.Application()
        app.router.add_route('*', '/{path:.*}', handler)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, '127.0.0.1', 0).start()
        return runner, runner.addresses[0][1]
    runner, port = asyncio.run_coroutine_threadsafe(start(), loop).result(5)
    try:
        yield f'http://127.0.0.1:{port}'
    finally:
        asyncio.run_coroutine_threadsafe(runner.cleanup(), loop).result(5)
        loop.call_soon_threadsafe(loop.stop)
        thread.join(5)
        loop.close()


@pytest.fixture
def portal(tmp_path, monkeypatch):
    sent = []
    async def handler(request):
        sent.append((request.method, request.path, dict(request.cookies), request.headers.get('authorization')))
        if request.path == '/':
            response = web.Response(text=BODY, content_type='text/html')
        elif request.path == '/assets/test.js':
            response = web.Response(text='const x = 1', content_type='text/javascript')
        elif request.path == BOT+'/ws':
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            async for msg in ws:
                await ws.send_str(msg.data)
            return ws
        elif request.path == '/api/host/mode':
            response = web.json_response({'authenticated': request.cookies.get('native') == 'ok',
                                          'selected_bot_id': 'a' * 32})
        elif request.path == BOT + '/version-compatibility':
            response = web.json_response({'version': request.query['webui_version']})
        elif request.path == BOT+'/config/bot':
            if request.method == 'POST':
                sent.append(await request.json())
            response = web.json_response({'success': True, 'config': {'maim_message': {'auth_token': ['hidden']}}})
        elif request.path == '/api/host/selection':
            response = web.json_response({'authenticated': True})
        elif request.path == '/api/host/settings':
            response = web.json_response({'webui': {'port': 10000}})
        elif request.path == '/api/host/bots':
            response = web.Response(status=409, text='never reflect this')
        else:
            response = web.HTTPFound('/private')
        response.set_cookie('native-private', 'never-forward')
        return response

    passwords = AdminAuth(tmp_path)
    passwords.password_path = tmp_path / 'auth.json'
    passwords.password_path.write_text(json.dumps(password_record(PASSWORD)))
    tickets = AsyncMock(return_value={'native': 'ok'})
    monkeypatch.setattr(dashboard.MaiSessions, 'cookies', tickets)
    monkeypatch.setattr(dashboard.MaiSessions, 'refresh', AsyncMock(return_value={'native': 'ok'}))
    app = create_app(store=Store(tmp_path), auth=passwords, origin=ORIGIN)
    with upstream(handler) as url, TestClient(app, base_url=ORIGIN) as client:
        monkeypatch.setattr(dashboard, 'BASE', url)
        yield client, tickets, sent


def login(client):
    assert client.post('/api/login', json={'password': PASSWORD}, headers=BROWSER).status_code == 200


def test_direct_link_auth_and_isolation(portal):
    client, tickets, sent = portal
    assert 'id="login-form"' in client.get(PAGE).text
    assert client.get('/api/host/mode').status_code == 401
    assert client.get('/assets/test.js').status_code == 401
    assert client.get(BOT+'/config/bot').status_code == 401
    assert not sent
    login(client)
    assert '麦麦原版后台' in client.get('/').text
    html = client.get(PAGE)
    assert html.text == BODY and 'sha256-' in html.headers['content-security-policy']
    assert client.get('/assets/test.js').text == 'const x = 1'
    assert 'createMaiPanel' in client.get('/assets/maimai.js').text
    tickets.assert_not_awaited()
    r = client.get('/api/host/mode', headers={'authorization': 'do-not-forward'})
    assert r.json() == {'authenticated': True, 'selected_bot_id': 'a' * 32}
    assert 'set-cookie' not in r.headers and 'no-store' in r.headers['cache-control']
    assert sent[-1][2:] == ({'native': 'ok'}, None)
    error = client.get('/api/host/bots')
    assert error.status_code == 409 and 'never reflect' not in error.text
    assert client.get('/api/host/redirect', follow_redirects=False).status_code == 502
    assert 'hidden' not in client.get(BOT+'/config/bot').text
    assert client.post(BOT+'/config/bot', headers=BROWSER, json={
        'personality': {'reply_style': '自然说话'}, 'maim_message': {'auth_token': ['other']},
    }).status_code == 200
    assert sent[-1] == {'personality': {'reply_style': '自然说话'}}
    assert client.delete('/api/host/session', headers=BROWSER).status_code == 200
    assert client.get('/api/session').status_code == 401
    assert client.get(BOT+'/config/bot').status_code == 401


def test_version_uses_selected_bot_and_native_secrets_stay_local(portal):
    client, _, sent = portal
    login(client)
    for route in ('/api/host/desktop-pet/session', BOT + '/auth/check', BOT + '/setup/status',
                  BOT + '/data-transfer/export/job/download', BOT + '/plugins/config/alpha',
                  BOT + '/plugins/config/alpha/raw', BOT + '/plugins/config/alpha/bundle',
                  BOT + '/models/list', BOT + '/config/bot%3Fother'):
        assert client.get(route).status_code == 403
    for route in ('/data-transfer/export', '/data-transfer/import', '/models/list-by-url',
                  '/mcp/test', '/bot-accounts/change'):
        assert client.post(BOT + route, headers=BROWSER).status_code == 403
    assert not sent
    assert client.get('/api/webui/version-compatibility?webui_version=1.5').json() == {'version': '1.5'}
    assert sent[-1][1] == BOT + '/version-compatibility'


def test_reject_foreign_origin_credential_operations_and_network_change(portal):
    client, _, sent = portal
    login(client)
    for route in ('/api/host/session', '/api/webui/auth/verify', '/api/webui/auth/regenerate',
                  '/api/webui/setup/reset', '/api/webui/auth/update'):
        assert client.post(route, headers=BROWSER, json={}).status_code == 403
    assert client.post('/api/host/selection', json={}).status_code == 403
    assert client.get('/api/host/mode', headers={'origin': 'https://else.example'}).status_code == 403
    assert client.get('/maim/unknown/ws').status_code == 404
    assert not sent
    assert client.put('/api/host/settings', headers=BROWSER, json={'webui':{'port':42}}).status_code == 403
    assert [entry[0] for entry in sent] == ['GET']
    assert client.post('/api/host/selection', headers=BROWSER, json={}).status_code == 200


def test_safe_read_renews_session_but_not_write(portal):
    client, tickets, _ = portal
    login(client)
    tickets.return_value = {'native': 'expired'}
    assert client.get('/api/host/mode').json()['authenticated'] is True
    dashboard.MaiSessions.refresh.assert_awaited_once()


def test_ws_requires_login_and_exact_origin(portal):
    client, _, sent = portal
    with pytest.raises(WebSocketDisconnect), client.websocket_connect('wss://editor.example'+BOT+'/ws', headers=BROWSER):
        pass
    login(client)
    url = 'wss://editor.example'+BOT+'/ws'
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(url, headers={'origin': 'https://other.example'}):
        pass
    assert not sent
    with client.websocket_connect(url, headers=BROWSER) as ws:
        ws.send_text('echo')
        assert ws.receive_text() == 'echo'
        assert sent[-1][2:] == ({'native': 'ok'}, None)

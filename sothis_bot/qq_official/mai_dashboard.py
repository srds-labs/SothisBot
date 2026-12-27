"""在 Sothis 会话内打开本机麦麦原生后台。原生页面与资源使用绝对根路径。"""
import asyncio
import base64
import hashlib
import json
import re
from urllib.parse import quote

import aiohttp
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from starlette.websockets import WebSocketDisconnect

from .mai_native_config import is_config, protect_request, protect_response
from .mai_session import BASE, MaiSessions


_PAGES = frozenset("""
    auth setup extensions help-history statistics config/bot desktop-pet config/model config/prompts
    resource/emoji resource/learning resource/expression resource/person resource/jargon
    resource/knowledge-graph resource/knowledge-base logs reasoning-process files agent manage
    chat chat-management chat/embed plugins/embed plugins model-presets plugin-config
    adapter-management plugin-config/embed plugin-mirrors/embed plugin-mirrors mcp-settings
    data-transfer bots settings/components settings config/pack-market survey/webui-feedback survey/maibot-feedback
""".split())
_ASSET = re.compile(r'/(?:assets/[A-Za-z0-9_.+-]+\.(?:js|css|svg|ttf|woff2?)|fonts/[A-Za-z0-9_.+-]+\.(?:ttf|woff2?)|maimai\.ico)')
_EDITOR = {'/assets/editor.css', '/assets/editor.js', '/assets/source.js', '/assets/maimai.js'}
_SOCKET = re.compile(r'/api/host/bots/[a-f0-9]{32}/proxy/api/webui/ws')
_PROXY = re.compile(r'/api/host/bots/[a-f0-9]{32}/proxy/api/(webui|chat)/(.+)')
_VERSION = '/api/webui/version-compatibility'
_TRANSFER = re.compile(r'/api/files/bots/[a-f0-9]{32}/transfers/[a-zA-Z0-9_-]+')
_LOGOUT = {('DELETE', '/api/host/session'), ('POST', '/api/webui/auth/logout')}
_CHECK = {'/api/host/mode', '/api/webui/auth/check'}
_NETWORK = ('hosts', 'port', 'enabled', 'secure_cookie', 'anti_crawler_mode', 'allowed_ips', 'enforce_public_outbound_url',
            'trusted_proxies', 'trust_xff', 'public_base_url', 'ssl_certfile', 'ssl_keyfile')
_MAX_JSON = 8 * 1024 * 1024
_MAX_UPLOAD = 100 * 1024 * 1024
_HEADERS = {'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Cross-Origin-Resource-Policy': 'same-origin', 'X-Robots-Tag': 'noindex',
            'Content-Security-Policy': "default-src 'none'; base-uri 'none'; frame-ancestors 'none'"}


def _page(path):
    return (path.rstrip('/')[1:] in _PAGES or
            bool(re.fullmatch(r'/(?:extensions/[\w.-]+/[\w.-]+|config/pack-market/[\w.-]+)', path)))


def handles(path):
    return (path not in _EDITOR and (_page(path) or path == _VERSION or bool(_ASSET.fullmatch(path))
            or path.startswith(('/api/host/', '/api/webui/auth/', '/api/webui/setup/'))
            or bool(_TRANSFER.fullmatch(path))))


def _error(status, detail):
    return JSONResponse({'detail': detail}, status_code=status, headers=_HEADERS)


def _page_headers(body):
    # 原生主题初始化是内联脚本，仅放行随安装包返回的确切内容。
    scripts = re.findall(rb'<script>(.*?)</script>', body, flags=re.S)
    hashes = ' '.join("'sha256-" + base64.b64encode(hashlib.sha256(s).digest()).decode() + "'" for s in scripts)
    csp = (f"default-src 'self'; script-src 'self' {hashes}; style-src 'self' 'unsafe-inline'; "
           "img-src 'self' data: blob: https:; font-src 'self' data:; connect-src 'self'; "
           "media-src 'self' blob:; worker-src 'self' blob:; frame-ancestors 'none'; "
           "object-src 'none'; base-uri 'none'; form-action 'self'")
    return {**_HEADERS, 'Content-Security-Policy': csp}


async def _no_redirect(*args):
    raise OSError('不允许重定向')


def _client():
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(_no_redirect)
    return aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), trust_env=False,
                                 timeout=aiohttp.ClientTimeout(total=180, connect=5),
                                 trace_configs=[trace])


async def _read(stream, limit):
    result = bytearray()
    async for chunk in stream:
        if len(chunk) + len(result) > limit:
            raise ValueError
        result.extend(chunk)
    return bytes(result)


def _business_route(method, path):
    proxy = _PROXY.fullmatch(path.rstrip('/'))
    if not proxy:
        return False
    if proxy[1] == 'chat':
        return True
    route = proxy[2]
    group = route.partition('/')[0]
    if group in {'auth', 'setup'} or route == 'mcp/test':
        return False
    if group == 'models':
        return method == 'GET' and route == 'models/client-types'
    if group == 'bot-accounts':
        return method == 'GET'
    if group == 'data-transfer':
        # 原版整包包含正在使用的认证信息，不能通过网页导入或下载。
        return method == 'GET' and (route == 'data-transfer/exports' or route.startswith('data-transfer/jobs/'))
    if route.startswith('plugins/config/'):
        return bool(re.fullmatch(r'plugins/config/[^/]+/(?:schema|toggle)', route))
    return True


def _allowed(method, path):
    if (any(char in path for char in ('\\', '%', '?', '#', '//')) or any(part in ('.', '..') for part in path.split('/'))
            or not path.isprintable()):
        return False
    if _page(path) or _ASSET.fullmatch(path):
        return method in {'GET', 'HEAD'}
    if (method, path) in _LOGOUT:
        return True
    if path.startswith('/api/webui/'):
        return method == 'GET' and path in {'/api/webui/auth/check', '/api/webui/setup/status', _VERSION}
    if path.startswith('/api/host/session'):
        return method == 'GET' and path == '/api/host/session'
    if path.startswith('/api/host/desktop-pet/') or ('/proxy/' in path and not _business_route(method, path)):
        return False
    return method in {'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'}


class MaiDashboard:
    def __init__(self, home, auth, cookie, origin, login_html):
        self.sessions = MaiSessions(home)
        self.auth = auth
        self.cookie = cookie
        self.origin = origin
        self.login_html = login_html

    async def _valid(self, token):
        try:
            return bool(token) and await asyncio.to_thread(self.auth.valid, token)
        except (OSError, ValueError, KeyError):
            return False

    async def http(self, request):
        path = request.scope['path']
        method = request.method
        if (request.headers.get('origin', self.origin if method in {'GET', 'HEAD'} else '') != self.origin
                or request.headers.get('sec-fetch-site') in {'cross-site', 'same-site'}
                and request.headers.get('sec-fetch-mode') != 'navigate'):
            return _error(403, '请求来源无效')
        if not _allowed(method, path):
            return _error(403, '该项由 Sothis 管理')
        token = request.cookies.get(self.cookie)
        if not await self._valid(token):
            if _page(path):
                return FileResponse(self.login_html, headers=_page_headers(b''))
            return _error(401, '请先登录')
        if (method, path) in _LOGOUT:
            await asyncio.to_thread(self.auth.logout, token)
            await self.sessions.revoke(token)
            response = JSONResponse({'success': True, 'authenticated': False}, headers=_HEADERS)
            response.delete_cookie(self.cookie, secure=True, httponly=True, samesite='strict', path='/')
            return response
        try:
            return await self._relay(request, token, path)
        except (ValueError, KeyError, TypeError, AttributeError):
            return _error(400, '该操作涉及受保护的连接设置或请求格式无效')
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
            return _error(502, '麦麦原版后台暂时无法连接')

    async def _relay(self, request, token, path):
        method = request.method
        page = _page(path)
        static = bool(_ASSET.fullmatch(path))
        target = BASE + ('/' if page else quote(path, safe='/._-~'))
        headers = {k: request.headers[k] for k in
                   ('accept', 'content-type', 'range', 'x-maibot-host', 'accept-language') if k in request.headers}
        headers['accept-encoding'] = 'identity'
        cookies = {} if page or static else await self.sessions.cookies(token)
        config = is_config(path)
        settings = path == '/api/host/settings' and method == 'PUT'
        limit = _MAX_JSON if settings or config else _MAX_UPLOAD
        if request.headers.get('content-encoding') or int(request.headers.get('content-length', '0')) > limit:
            return _error(413, '请求过大或编码不支持')
        payload = None
        if method not in {'GET', 'HEAD'}:
            payload = await _read(request.stream(), limit)
        client = _client()
        streaming = False
        try:
            current = None
            if path == _VERSION:
                # 原版首次加载时这条请求早于前端确定当前 Bot，宿主本身没有版本接口。
                async with client.get(BASE + '/api/host/mode', cookies=cookies, allow_redirects=False) as mode:
                    selected = (await mode.json()).get('selected_bot_id') if mode.status == 200 else None
                if not isinstance(selected, str) or not re.fullmatch(r'[0-9a-f]{32}', selected):
                    return _error(409, '请先选择麦麦实例')
                target = BASE + '/api/host/bots/' + selected + '/proxy' + path
            if settings or (config and path.endswith('/config/model') and method == 'POST'):
                async with client.get(target, cookies=cookies, allow_redirects=False) as existing:
                    if existing.status != 200:
                        return _error(409, '请刷新当前配置后重试')
                    current = await _read(existing.content.iter_any(), _MAX_JSON)
            if settings:
                old, new = json.loads(current)['webui'], json.loads(payload)['webui']
                if any(old.get(key) != new.get(key) for key in _NETWORK):
                    return _error(403, '麦麦网络连接由 Sothis 管理')
            if config:
                data = protect_request(path, payload or b'', current=current, method=method)
                if payload is not None:
                    payload = data
            for attempt in range(2):
                upstream = await client.request(method, target, headers=headers, cookies=cookies, data=payload,
                                                params=list(request.query_params.multi_items()), allow_redirects=False)
                status = upstream.status
                body = None
                if path in _CHECK and status == 200:
                    body = await upstream.read()
                # 只在未登录的只读请求上换票重试。任何写操作都不重放。
                if (not attempt and cookies and method == 'GET'
                        and (status == 401 or body and json.loads(body).get('authenticated') is False)):
                    upstream.release()
                    if not await self._valid(token):
                        return _error(401, '请先登录')
                    cookies = await self.sessions.refresh(token, cookies)
                    continue
                break
            if not 200 <= status < 300:
                code = status if 400 <= status < 500 else 502
                return _error(code, '配置已变化，请刷新后重试' if code == 409 else '麦麦未能完成此操作')
            if path == '/api/host/selection':
                self.sessions.select(token, upstream.cookies)
            extra = {k: upstream.headers[k] for k in
                     ('Content-Type', 'Content-Disposition', 'Content-Range', 'Accept-Ranges') if k in upstream.headers}
            if page:
                body = await _read(upstream.content.iter_any(), _MAX_JSON)
                if b'<script type="module"' not in body:
                    return _error(502, '麦麦原版页面暂不可用')
                return Response(body, media_type='text/html', headers=_page_headers(body))
            if config:
                body = protect_response(path, await _read(upstream.content.iter_any(), _MAX_JSON))
            if body is not None:
                return Response(body, status_code=status, headers={**_HEADERS, **extra})
            async def send():
                try:
                    async for chunk in upstream.content.iter_chunked(65536):
                        yield chunk
                finally:
                    upstream.close()
                    await client.close()
            response = StreamingResponse(send(), status_code=status, headers={**_HEADERS, **extra})
            streaming = True
            return response
        finally:
            if not streaming:
                await client.close()

    async def websocket(self, socket):
        path = socket.scope['path']
        token = socket.cookies.get(self.cookie)
        if (not _SOCKET.fullmatch(path) or socket.headers.get('origin') != self.origin
                or not await self._valid(token)):
            await socket.close(code=1008)
            return
        try:
            cookies = await self.sessions.cookies(token)
            async with _client() as client, client.ws_connect(
                    BASE + path, params=list(socket.query_params.multi_items()),
                    headers={'Cookie': '; '.join(f'{k}={v}' for k, v in cookies.items())},
                    max_msg_size=16*1024*1024, heartbeat=25) as upstream:
                await socket.accept()

                async def receive():
                    while True:
                        msg = await socket.receive()
                        if msg['type'] == 'websocket.disconnect':
                            return
                        if not await self._valid(token):
                            return
                        if msg.get('text') is not None:
                            await upstream.send_str(msg['text'])
                        elif msg.get('bytes') is not None:
                            await upstream.send_bytes(msg['bytes'])

                async def send():
                    async for msg in upstream:
                        if msg.type == aiohttp.WSMsgType.TEXT:
                            await socket.send_text(msg.data)
                        elif msg.type == aiohttp.WSMsgType.BINARY:
                            await socket.send_bytes(msg.data)
                        else:
                            return

                async def check():
                    while await self._valid(token):
                        await asyncio.sleep(5)

                tasks = [asyncio.create_task(fn()) for fn in (receive, send, check)]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, WebSocketDisconnect):
            pass
        finally:
            try:
                await socket.close()
            except (RuntimeError, OSError, WebSocketDisconnect):
                pass

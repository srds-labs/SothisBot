"""在已通过 Sothis 鉴权的请求间复用麦麦宿主会话。原生票据及 Cookie 仅留在服务端。"""
import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
import hashlib
from http.cookies import SimpleCookie
import json
from pathlib import Path
import re
import subprocess
import time

import aiohttp


BASE = 'http://127.0.0.1:18811'
_ENDPOINT = BASE + '/api/host/session'
_HEADERS = {'X-MaiBot-Host': '1'}
_SESSION = 'maibot_host_session_'
_SELECTION = 'maibot_host_selection_'
_MAX_SESSIONS = 32
_IDLE = 1800
_MAX_EXCHANGES = 16  # 每分钟全局上限，避免失联时每个页面请求都启动 CLI。
_ERROR = '麦麦后台连接暂不可用'


def _key(token):
    if not isinstance(token, str) or not token or len(token) > 128 or not token.isascii():
        raise OSError(_ERROR)
    return hashlib.sha256(token.encode()).digest()


def _ticket(root):
    result = subprocess.run(
        [root / '.venv/bin/maibot', 'host', 'open-webui', '-d', root / 'instance'],
        cwd=root, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={'HOME': str(root.parent), 'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8'},
        timeout=8, check=True,
    )
    if len(result.stdout) > 4096:
        raise ValueError
    url = json.loads(result.stdout)['url']
    match = re.fullmatch(re.escape(BASE) + r'/bots#ticket=([A-Za-z0-9_-]{32,80})', url)
    if not match:
        raise ValueError
    return match[1]


def _client():
    return aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4),
                                 trust_env=False, cookie_jar=aiohttp.DummyCookieJar())


async def _exchange(root):
    ticket = await asyncio.to_thread(_ticket, root)
    async with _client() as client:
        async with client.post(_ENDPOINT, headers=_HEADERS, json={'ticket': ticket},
                               allow_redirects=False) as response:
            if response.status != 200 or (await response.json()).get('authenticated') is not True:
                raise ValueError
            pairs = [(name, item.value) for name, item in response.cookies.items()
                     if re.fullmatch(_SESSION + '[0-9a-f]{12}', name)]
            if len(pairs) != 1 or not re.fullmatch('[A-Za-z0-9_-]{32,80}', pairs[0][1]):
                raise ValueError
            return pairs[0]


async def _logout(name, value):
    # 本地已移除，宿主暂时不可用也不能阻断管理端登出。
    try:
        async with _client() as client:
            async with client.delete(_ENDPOINT, headers=_HEADERS, cookies={name: value},
                                     allow_redirects=False):
                pass
    except (aiohttp.ClientError, OSError, asyncio.TimeoutError):
        pass


@dataclass(repr=False)
class _Session:
    seen: float
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    name: str = ''
    value: str = ''
    selection: str | None = None
    retry_after: float = 0

    @property
    def selector(self):
        return _SELECTION + self.name.removeprefix(_SESSION)

    def copy(self):
        result = {self.name: self.value}
        if self.selection is not None:
            result[self.selector] = self.selection
        return result


class MaiSessions:
    def __init__(self, home: Path):
        self._root = Path(home).absolute() / 'sothis-mai'
        self._entries = OrderedDict()
        self._attempts = deque()

    async def cookies(self, token: str) -> dict[str, str]:
        return await self._get(_key(token), None)

    async def refresh(self, token: str, previous: dict) -> dict[str, str]:
        return await self._get(_key(token), previous)

    async def _get(self, key, previous):
        now = time.monotonic()
        for old_key, old in list(self._entries.items()):
            if now - old.seen >= _IDLE:
                del self._entries[old_key]
        entry = self._entries.get(key)
        if entry is None:
            # 已登出的并发请求不能凭过期响应再开一次宿主会话。
            if previous is not None:
                raise OSError(_ERROR)
            if len(self._entries) >= _MAX_SESSIONS:
                self._entries.popitem(last=False)
            entry = self._entries[key] = _Session(now)
        self._entries.move_to_end(key)
        entry.seen = now

        async with entry.lock:
            if self._entries.get(key) is not entry:
                raise OSError(_ERROR)
            now = time.monotonic()
            if now < entry.retry_after:
                raise OSError(_ERROR)
            # 并发 401 只换票一次，保留此间用户在页面切换的 Bot。
            if entry.value and (previous is None or previous.get(entry.name) != entry.value):
                return entry.copy()
            while self._attempts and now - self._attempts[0] >= 60:
                self._attempts.popleft()
            if len(self._attempts) >= _MAX_EXCHANGES:
                raise OSError(_ERROR)
            self._attempts.append(now)
            try:
                name, value = await _exchange(self._root)
            except Exception:
                entry.retry_after = time.monotonic() + 3
                raise OSError(_ERROR) from None
            if self._entries.get(key) is not entry:
                await _logout(name, value)
                raise OSError(_ERROR)
            if name != entry.name:
                entry.selection = None
            entry.name, entry.value = name, value
            return entry.copy()

    def select(self, token: str, cookies: SimpleCookie):
        entry = self._entries.get(_key(token))
        if entry and entry.name and entry.selector in cookies:
            value = cookies[entry.selector].value
            if not value or re.fullmatch('[a-f0-9]{32}', value):
                entry.selection = value

    async def revoke(self, token: str) -> None:
        entry = self._remove(token)
        if entry and entry.value:
            await _logout(entry.name, entry.value)

    def discard(self, token: str) -> None:
        self._remove(token)

    def _remove(self, token):
        # Sothis 允许无登录记录时退出，过期或损坏的 Cookie 不阻断登出。
        try:
            return self._entries.pop(_key(token), None)
        except OSError:
            return None

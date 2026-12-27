"""仅在回环接口与独立的麦麦实例交换纯文本；此模块没有 QQ 发送权限。"""
import asyncio
import json
import re
import time

import aiohttp


_BASE = 'ws://127.0.0.1:18811/maim'
_REPLY_TIMEOUT = 55
_RECONNECT = 3
_DIGEST = re.compile('[0-9a-f]{64}')


async def _reject_redirect(*_):
    raise aiohttp.ClientError


def _message(group, user, event_id, text, mention, nickname=None, display_name=None):
    name = nickname or display_name
    sender = {'user_id': user, 'user_nickname': name or '群友' + user[:6]}
    extra = {'at_bot': mention}
    if name:
        sender['user_cardname'] = name
    # nickname 只来自 MaiChat 已核对的主人绑定。群友自报、QQ 昵称一律走 display_name。
    if nickname and mention:
        extra['sothis_owner_name'] = nickname
    segments = [{'type': 'text', 'data': text}]
    if mention:
        segments.insert(0, {'type': 'at', 'data': 'sothis'})
    return {
        'account_id': 'sothis',
        'message_info': {
            'platform': 'sothis', 'message_id': event_id, 'time': time.time(),
            'group_info': {'group_id': group, 'group_name': '测试群'},
            'user_info': sender,
            'additional_config': extra,
        },
        'message_segment': {'type': 'seglist', 'data': segments},
    }


class MaiTransport:
    def __init__(self, bot_id: str, token: str):
        if (not re.fullmatch('[0-9a-f]{32}', bot_id) or not token or not token.isascii()
                or not token.isprintable() or ' ' in token):
            raise ValueError('麦麦连接配置无效')
        self._url = f'{_BASE}/{bot_id}/ws'
        self._headers = {'platform': 'sothis', 'authorization': token}
        self._runner = None
        self._socket = None
        self.connection_epoch = 0
        self._writing = asyncio.Lock()
        self._pending: dict[tuple[str, str], asyncio.Future] = {}

    @property
    def connected(self) -> bool:
        return self._socket is not None and not self._socket.closed

    async def start(self):
        if self._runner is None:
            self._runner = asyncio.create_task(self._listen())

    async def close(self):
        if self._runner is not None:
            self._runner.cancel()
            await asyncio.gather(self._runner, return_exceptions=True)
            self._runner = None

    async def _listen(self):
        trace = aiohttp.TraceConfig()
        trace.on_request_redirect.append(_reject_redirect)
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=4), cookie_jar=aiohttp.DummyCookieJar(),
            trace_configs=[trace], trust_env=False,
        ) as session:
            while True:
                try:
                    async with session.ws_connect(
                        self._url, headers=self._headers, heartbeat=20, max_msg_size=65536,
                    ) as ws:
                        self.connection_epoch += 1
                        self._socket = ws
                        try:
                            async for frame in ws:
                                if frame.type == aiohttp.WSMsgType.TEXT:
                                    self._receive(frame.data)
                        finally:
                            self._socket = None
                            # 断线不重投，也不让旧会话的回答流入下一次连接。
                            for future in self._pending.values():
                                if not future.done():
                                    future.set_result(None)
                            self._pending.clear()
                except (aiohttp.ClientError, OSError, TimeoutError):
                    pass
                await asyncio.sleep(_RECONNECT)

    def _receive(self, data):
        try:
            item = json.loads(data)
            info = item['message_info']
            group = info['group_info']['group_id']
            # 只信任麦麦发送钩子保留的原始回复对象。模型选择的显示引用不作路由依据。
            target = info['additional_config']['sothis_reply_to']
            if (info['platform'] != 'sothis' or info['user_info']['user_id'] != 'sothis'
                    or not isinstance(group, str) or not isinstance(target, str)):
                return
            future = self._pending.get((group, target))
            if future is None or future.done():
                return
            segments = item['message_segment']
            if segments['type'] != 'seglist' or not isinstance(segments['data'], list):
                return
            parts = []
            for part in segments['data']:
                if part['type'] == 'reply':
                    continue
                if part['type'] != 'text' or not isinstance(part['data'], str):
                    return
                parts.append(part['data'])
            text = ''.join(parts).strip()
            if text:
                future.set_result(text)
        except (ValueError, TypeError, KeyError, RecursionError):
            return

    async def submit(self, group: str, user: str, event_id: str, text: str, *, mention: bool,
                     nickname: str | None = None, display_name: str | None = None) -> str | None:
        key = group, event_id
        if (not self.connected or not all(_DIGEST.fullmatch(v) for v in (group, user, event_id))
                or key in self._pending or not text.strip() or len(text) > 2000):
            return None
        socket = self._socket
        future = None
        if mention:
            future = asyncio.get_running_loop().create_future()
            self._pending[key] = future
        try:
            async with asyncio.timeout(_REPLY_TIMEOUT):
                async with asyncio.timeout(0.5), self._writing:
                    if socket is not self._socket:
                        return None
                    await socket.send_json(_message(group, user, event_id, text, mention, nickname, display_name))
                if future is not None:
                    return await future
        except (aiohttp.ClientError, OSError, TimeoutError):
            return None
        finally:
            if future is not None and self._pending.get(key) is future:
                del self._pending[key]
        return None

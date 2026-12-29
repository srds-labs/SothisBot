"""仅在回环接口与独立的麦麦实例交换纯文本；此模块没有 QQ 发送权限。"""
import asyncio
from collections.abc import Awaitable, Callable
import contextvars
import json
import re
import time

import aiohttp

from .mai_replies import REPLY_LIFETIME
from .preview import report


_BASE = 'ws://127.0.0.1:18811/maim'
_Reply = Callable[[str], Awaitable[None]]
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
        self._observed: dict[tuple[str, str], tuple[_Reply, asyncio.TimerHandle]] = {}
        self._deliveries: set[asyncio.Task] = set()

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
                        self._url, headers=self._headers, heartbeat=20,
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
                            for _, timer in self._observed.values():
                                timer.cancel()
                            self._observed.clear()
                            for task in self._deliveries:
                                task.cancel()
                            await asyncio.gather(*self._deliveries, return_exceptions=True)
                except (aiohttp.ClientError, OSError, TimeoutError):
                    pass
                await asyncio.sleep(_RECONNECT)

    async def _deliver(self, callback, text, sticker):
        try:
            if isinstance(sticker, str) and 0 < len(sticker) <= 80:
                await callback(text, sticker=sticker)
            else:
                await callback(text)
        except Exception as exc:
            report('mai_auto_reply_failed', exc)

    def _receive(self, data):
        try:
            item = json.loads(data)
            info = item['message_info']
            group = info['group_info']['group_id']
            # 只信任麦麦发送钩子保留的原始回复对象。模型选择的显示引用不作路由依据。
            target = info['additional_config']['sothis_reply_to']
            if (item.get('is_command') or info.get('is_command') or info['additional_config'].get('is_command')
                    or info['platform'] != 'sothis' or info['user_info']['user_id'] != 'sothis'
                    or not isinstance(group, str) or not isinstance(target, str)):
                return
            key = group, target
            future = self._pending.get(key)
            if (future is None or future.done()) and key not in self._observed:
                return
            segments = item['message_segment']
            if segments['type'] != 'seglist' or not isinstance(segments['data'], list):
                return
            parts = []
            for part in segments['data']:
                # 引用、@ 和媒体没有发送权限。仅提取纯文字，纯媒体不消耗回复机会。
                if part['type'] in {'reply', 'at', 'image', 'emoji', 'voice', 'video', 'file', 'face'}:
                    continue
                if part['type'] != 'text' or not isinstance(part['data'], str):
                    return
                parts.append(part['data'])
            # 麦麦有时用空行分段，QQ 气泡里只保留正常换行。
            lines = ''.join(parts).strip().splitlines()
            text = '\n'.join(line for line in lines if line.strip())
            if not text:
                return
            if future is not None:
                future.set_result(text)
            else:
                # 只在麦麦明确选中时消耗一次机会，慢速 QQ 请求不阻塞收包。
                callback, timer = self._observed.pop(key)
                timer.cancel()
                sticker = info['additional_config'].get('sothis_sticker')
                task = asyncio.create_task(self._deliver(callback, text, sticker))
                self._deliveries.add(task)
                task.add_done_callback(self._deliveries.discard)
        except (ValueError, TypeError, KeyError, RecursionError):
            return

    async def submit(self, group: str, user: str, event_id: str, text: str, *, mention: bool,
                     nickname: str | None = None, display_name: str | None = None,
                     on_reply: _Reply | None = None) -> str | None:
        key = group, event_id
        if (not self.connected or not all(_DIGEST.fullmatch(v) for v in (group, user, event_id))
                or key in self._pending or key in self._observed or not text.strip()):
            return None
        socket = self._socket
        future = None
        if mention and on_reply is None:
            future = asyncio.get_running_loop().create_future()
            self._pending[key] = future
        try:
            async with asyncio.timeout(REPLY_LIFETIME):
                async with self._writing:
                    if socket is not self._socket or key in self._observed or self._pending.get(key) is not future:
                        return None
                    timer = None
                    if on_reply is not None:
                        timer = asyncio.get_running_loop().call_later(
                            REPLY_LIFETIME, self._observed.pop, key, None, context=contextvars.Context())
                        self._observed[key] = (on_reply, timer)
                    try:
                        await socket.send_json(_message(group, user, event_id, text, mention, nickname, display_name))
                    except BaseException:
                        if timer is not None:
                            timer.cancel()
                            self._observed.pop(key, None)
                        raise
                if future is not None:
                    return await future
        except (aiohttp.ClientError, OSError, TimeoutError):
            return None
        finally:
            if future is not None and self._pending.get(key) is future:
                del self._pending[key]
        return None

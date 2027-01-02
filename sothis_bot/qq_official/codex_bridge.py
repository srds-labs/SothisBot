"""本人私聊入口。只接受本机用户私有目录里的 SSH 会话，不存消息正文。"""
import asyncio
import json
import os
from pathlib import Path
import re
import secrets
import time

from nonebot.adapters.qq import Message, MessageSegment
from nonebot.adapters.qq.event import C2CMessageCreateEvent

from .chat import _digest
from .preview import report


class CodexBridge:
    def __init__(self, config, home=None):
        self.config = config
        self.home = home or Path.home()
        self.owner = None
        self.connection = self.server = None
        self.pending = {}
        self.deliveries = set()
        self.session = ''
        self.expiry = 0

    async def start(self):
        pin = self.home / '.config/sothis-qq/codex-owner'
        if os.name != 'posix' or not pin.is_file():
            return
        try:
            if pin.is_symlink() or pin.stat().st_mode & 0o077 or pin.stat().st_uid != os.getuid():
                raise ValueError
            value = pin.read_text().strip()
            owner, = [u for u in self.config.admins if _digest('codex-owner', u) == value]
            base = self.home / '.local/share/sothis-qq'
            if base.resolve() != base or base.stat().st_mode & 0o077 or base.stat().st_uid != os.getuid():
                raise ValueError
            self.server = await asyncio.start_unix_server(self.connect, base / 'codex.sock', limit=131072)
            self.owner = owner
            report('codex_listening')
        except (OSError, ValueError):
            report('codex_unavailable')

    async def close(self):
        if self.server:
            self.server.close()
            await self.server.wait_closed()
        if self.connection:
            self.connection.close()

    async def connect(self, reader, writer):
        try:
            if await asyncio.wait_for(reader.readline(), 8) != b'sothis-codex-1\n':
                return
            writer.write(b'{"ping":true}\n')
            await writer.drain()
            if await asyncio.wait_for(reader.readline(), 8) != b'{"pong":true}\n' or self.connection:
                return
            self.connection = writer
            report('codex_connected')
            while line := await reader.readline():
                reply = json.loads(line)
                key = reply['id']
                if key in self.pending and isinstance(reply['text'], str):
                    future = self.pending.pop(key)
                    if not future.done():
                        future.set_result(reply['text'])
        except (OSError, TimeoutError, TypeError, ValueError, KeyError):
            pass
        finally:
            if self.connection is writer:
                self.connection = None
                for result in self.pending.values():
                    if not result.done():
                        result.set_result('电脑连接已断开。任务可能还在执行，重连后请先查进度。')
                self.pending.clear()
                report('codex_disconnected')
            writer.close()

    async def handle(self, bot, event, request):
        if (not self.owner or not isinstance(event, C2CMessageCreateEvent)
                or str(bot.self_id) != self.config.app_id or event.get_user_id() != self.owner
                or self.owner not in self.config.admins or getattr(bot, 'interaction', None) is not None):
            return False
        text = request.text.strip()
        prefix = re.match(r'^[/／]?codex(?=$|\s|[：:])[\s：:]*', text, re.I)
        now = time.monotonic()
        if not prefix and now >= self.expiry:
            return False

        async def send(message):
            # 纯文字，不把任务输出再解析为 QQ 指令或卡片。
            if not message:
                return
            try:
                await bot.send(event, Message(MessageSegment.text(message[:1450])))
            except Exception:
                report('codex_reply_failed')

        if (request.attachments or request.shared_video or getattr(event.author, 'bot', False)
                or any(getattr(event, key, None) for key in
                       ('reply', 'message_reference', 'msg_elements', 'ark_data', 'mentions'))
                or getattr(event, 'message_type', None) not in (None, 0)
                or not text or len(text) > 4000 or any(part.type != 'text' for part in event.get_message())):
            await send('请单独发一条不超过 4000 字的纯文本。')
            return True
        if prefix:
            text = text[prefix.end():]
        if text in ('退出', '退出Codex', '退出 Codex'):
            self.session, self.expiry = '', 0
            await send('已退出 Codex，运行中的任务会继续。')
            return True
        if not self.connection:
            await send('电脑上的 Codex 未连接，消息未提交。')
            return True
        if len(self.pending) >= 12:
            await send('等待回复的消息太多，请稍后再试。')
            return True
        if now >= self.expiry:
            self.session = secrets.token_hex(12)
        self.expiry = now + 1800
        key = secrets.token_hex(12)
        packet = dict(id=key, session=self.session, text=text)
        result = asyncio.get_running_loop().create_future()
        self.pending[key] = result
        try:
            self.connection.write(json.dumps(packet, ensure_ascii=False).encode() + b'\n')
            await asyncio.wait_for(self.connection.drain(), 4)
        except (OSError, TimeoutError, RuntimeError):
            self.pending.pop(key, None)
            await send('未能确认提交，请先查进度。')
            return True
        # 不占住私聊的 inflight，长任务期间仍然可以查进度、切换项目。
        task = asyncio.create_task(self.deliver(key, self.session, result, send))
        self.deliveries.add(task)
        task.add_done_callback(self.deliveries.discard)
        return True

    async def deliver(self, key, session, result, send):
        try:
            done, _ = await asyncio.wait([result], timeout=8)
            if not done and session == self.session:
                await send('正在处理，可以随时发「任务」查看进度。')
            message = await asyncio.wait_for(result, 3300)
            if session == self.session:
                await send(message)
        except TimeoutError:
            if session == self.session:
                await send('任务回复超时，请发「任务」查看最新状态。')
        finally:
            self.pending.pop(key, None)

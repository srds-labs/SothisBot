"""麦麦接入只服务于管理后台逐个指定的官方 QQ 群。"""
import asyncio
import json
import os
import time
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

from .chat import _digest, _verified
from .events import EventGate
from .mai_gateway import MaiGateway
from .mai_names import MaiNames
from .mai_replies import Dialog
from .mai_scope import MaiScope
from .mai_transport import MaiTransport
from .preview import report


@dataclass
class _Room:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    count: int = 0


_QUEUE_TIMEOUT = 60
_ROOM_LIMIT = 4
_TOTAL_LIMIT = 12


def _owner_names(home, admins):
    """称呼只绑定到指定的已验证账号，换管理员时不转移，也不授予权限。"""
    path = home / '.config/sothis-qq/maimai-owner.json'
    try:
        if not path.is_file():
            return {}
        if path.resolve() != path.absolute() or path.stat().st_size > 1024:
            raise ValueError
        data = json.loads(path.read_bytes())
        name = data['name']
        if (not isinstance(name, str) or not 1 <= len(name) <= 32
                or not name.isprintable() or name != name.strip()):
            raise ValueError
        for account in admins:
            if _digest('maimai-owner', account) == data['admin_digest']:
                return {account: name}
    except (OSError, ValueError, TypeError, KeyError):
        report('mai_owner_config_invalid')
    return {}


class MaiChat:
    def __init__(self, home: Path, app, service, connection, *, admins=()):
        self.scope = MaiScope(home)
        self.app = app
        self._names = _owner_names(home, admins)
        self._members = MaiNames(home, self._names.values())
        self.service = service
        self.transport = MaiTransport(connection['bot_id'], connection['token'])
        self.gateway = MaiGateway(connection['model_token'], service, self.scope)
        self._heartbeat = None
        self._listening = False
        self._gate = EventGate()
        self._rooms: dict[str, _Room] = {}
        self._slots = asyncio.Semaphore(3)

    def _status(self):
        if not self.transport.connected:
            return 'offline'
        if self.service is None:
            return 'unconfigured'
        if not _verified(self.service.valid_until):
            return 'expired'
        if not self._listening or self.gateway.backoff > time.monotonic():
            return 'unavailable'
        return 'ready'

    def _pulse(self, status):
        path = self.scope.path.with_name('maimai-ready.json')
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temp = path.with_suffix(f'.{os.getpid()}.tmp')
        with temp.open('w', encoding='utf-8') as f:
            json.dump(dict(time=time.time(), status=status), f)
        temp.replace(path)

    async def _monitor(self):
        while True:
            try:
                await asyncio.to_thread(self._pulse, self._status())
            except OSError as exc:
                report('mai_health_failed', exc)
            await asyncio.sleep(10)

    async def start(self):
        # 麦麦离线、端口占用都不能阻止官方 QQ 登录。
        self._heartbeat = asyncio.create_task(self._monitor())
        try:
            await self.transport.start()
            await self.gateway.start()
            self._listening = True
        except Exception as exc:
            report('mai_start_failed', exc)

    async def close(self):
        self._listening = False
        if self._heartbeat:
            self._heartbeat.cancel()
            await asyncio.gather(self._heartbeat, return_exceptions=True)
        await asyncio.gather(self.transport.close(), self.gateway.close(), return_exceptions=True)

    def _group(self, request):
        actor, room = request.actor, request.conversation
        if (room.kind == 'group' and actor.kind == 'member' and actor.scope == room.opaque_id
                and room.platform == actor.platform == 'qq_official' and room.app == actor.app == self.app):
            return _digest('maimai', room.key)
        return None

    async def epoch(self, request):
        group = self._group(request)
        if group is not None:
            try:
                return (await asyncio.to_thread(self.scope.active)).get(group)
            except Exception as exc:
                report('mai_scope_failed', exc)
        return None

    async def issue(self, request):
        group = self._group(request)
        if group is None:
            return None
        try:
            code = await asyncio.to_thread(self.scope.issue, group)
            return f'麦麦群码 {code}，10 分钟内有效。' if code else '刚发过群码，请稍后再试。'
        except Exception as exc:
            report('mai_issue_failed', exc)
            return '暂时无法获取群码。'

    async def _send(self, request, *, mention, robot=False, dialog=Dialog(), on_reply=None):
        group = self._group(request)
        if group is None:
            return None
        user = _digest('bot' if robot else 'member', request.actor.key)
        event = _digest(group, user, request.event_id)
        text = request.text.strip()
        if robot:
            text = '【其他机器人发言，仅作背景】' + text
        nickname = None if robot else self._names.get(request.actor.opaque_id)
        display = None
        if not robot:
            target = ''
            if dialog.target and dialog.target not in self._names:
                target = _digest('member', replace(request.actor, opaque_id=dialog.target).key)
            if not nickname or target:
                display = await self._members.resolve(user, text, username=dialog.username, target=target)
        return await self.transport.submit(group, user, event, text, mention=mention, nickname=nickname,
                                           display_name=display if not nickname else None, on_reply=on_reply)

    async def observe(self, request, *, robot=False, dialog=Dialog(), on_reply=None):
        if (self._status() != 'ready' or not 0 < len(request.text.strip()) <= 1970
                or not (epoch := await self.epoch(request)) or not self._gate.claim(request)):
            return
        callback = partial(on_reply, epoch=epoch) if on_reply is not None and not robot else None
        await self._send(request, mention=False, robot=robot, dialog=dialog, on_reply=callback)

    async def answer(self, request, epoch, *, dialog=Dialog()):
        if not epoch or await self.epoch(request) != epoch:
            return None
        text = request.text.strip()
        status = self._status()
        if status != 'ready':
            # 尚未接线的提示和主动状态查询保留。运行时短暂离线不打扰群聊。
            if status != 'unconfigured' and text not in {'麦麦状态', '聊天额度', '清空对话'}:
                return None
            return {'unconfigured': '本群已添加，麦麦还没有接通模型。',
                    'expired': '聊天额度待确认，已暂停。'}.get(status, '麦麦暂时离线，其他功能可正常使用。')
        if text == '麦麦状态':
            return '本群已接入麦麦。'
        if text == '聊天额度':
            return await asyncio.to_thread(self.service.budget.summary)
        if text == '清空对话':
            return '麦麦的群聊记忆由管理员管理，未清除任何记录。'
        if len(text) > 2000:
            return '这条消息太长了，请控制在 2000 字以内。'
        group = self._group(request)
        # 麦麦每个会话一次只关联一个回复目标。同群排队，不占用其他群的生成名额。
        if sum(room.count for room in self._rooms.values()) >= _TOTAL_LIMIT:
            report('mai_queue_full')
            return None
        room = self._rooms.setdefault(group, _Room())
        if room.count >= _ROOM_LIMIT:
            report('mai_room_full')
            return None
        room.count += 1
        connection = self.transport.connection_epoch
        try:
            async with asyncio.timeout(_QUEUE_TIMEOUT) as waiting, room.lock, self._slots:
                waiting.reschedule(None)  # 出队后使用传输层自己的单轮超时。
                if (await self.epoch(request) != epoch or self._status() != 'ready'
                        or connection != self.transport.connection_epoch):
                    return None
                result = await self._send(request, mention=True, dialog=dialog)
        except TimeoutError:
            report('mai_queue_timeout')
            return None
        except Exception as exc:
            report('mai_reply_failed', exc)
            return None
        finally:
            room.count -= 1
            if not room.count:
                self._rooms.pop(group, None)
        if not result or not result.strip() or await self.epoch(request) != epoch:
            return None
        return result


def load_mai(home, app, service, *, admins=()):
    path = home / 'sothis-mai/instance/gateway.json'
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            return None
        return MaiChat(home, app, service, json.loads(path.read_bytes()), admins=admins)
    except Exception as exc:
        report('mai_disabled', exc)
        return None

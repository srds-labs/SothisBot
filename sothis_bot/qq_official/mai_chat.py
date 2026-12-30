"""麦麦接入只服务于管理后台逐个指定的官方 QQ 群。"""
import asyncio
import json
import os
import time
from dataclasses import replace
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

    def _status(self):
        if not self.transport.connected:
            return 'offline'
        if self.service is None:
            return 'unconfigured'
        if not _verified(self.service.valid_until):
            return 'expired'
        if not self._listening:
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

    async def _audience(self, request, dialog, mention, group):
        """用同群称呼还原点名关系。只给麦麦看名字，不转发 QQ 标识或引用原文。"""
        async def label(member, username):
            if member in self._names:
                return self._names[member]
            if member:
                user = _digest('member', replace(request.actor, opaque_id=member).key)
                name = await self._members.resolve(user, '', username=username, member=member, group=group)
                return name or '其他群友'
            return self._members.qq_name(username) or '其他群友'

        if request.mentioned_members:
            names = dict(dialog.mention_names)
            recipients = [await label(m.opaque_id, names.get(m.opaque_id, '')) for m in request.mentioned_members]
            return ('同时点名' if mention else '只点名') + '、'.join(recipients)
        if dialog.quoted_other:
            return '引用回复' + await label(dialog.target, dialog.quoted_name)
        return ''

    async def _send(self, request, *, epoch, mention, robot=False, dialog=Dialog(), on_reply=None):
        group = self._group(request)
        if group is None:
            return None
        connection = self.transport.connection_epoch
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
                display = await self._members.resolve(
                    user, text, username=dialog.username, target=target,
                    lookup=dialog.lookup if not nickname else None, member=request.actor.opaque_id, group=group,
                )
            # 先用原话学习称呼，再加对话关系。背景消息不登记 QQ 回调，模型误选也发不出去。
            if audience := await self._audience(request, dialog, mention, group):
                if not mention:
                    on_reply = None
                    audience += '，仅作背景'
                text = f'【{audience}】{text}'
        if (await self.epoch(request) != epoch or self._status() != 'ready'
                or connection != self.transport.connection_epoch):
            return None
        if display and not nickname:
            await self._members.fill_missing(group, user, display)
            if connection != self.transport.connection_epoch or await self.epoch(request) != epoch:
                return None
        callback = partial(on_reply, epoch=epoch) if on_reply is not None and not robot else None
        return await self.transport.submit(group, user, event, text, mention=mention, nickname=nickname,
                                           display_name=display if not nickname else None, on_reply=callback)

    async def observe(self, request, *, robot=False, dialog=Dialog(), on_reply=None):
        if (self._status() != 'ready' or not request.text.strip()
                or not (epoch := await self.epoch(request)) or not self._gate.claim(request)):
            return
        await self._send(request, epoch=epoch, mention=False, robot=robot, dialog=dialog, on_reply=on_reply)

    async def answer(self, request, epoch, *, dialog=Dialog(), on_reply=None):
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
        try:
            # 只等写入麦麦。@ 消息和普通发言都按各自的原消息 ID 回传，不锁住整个群。
            result = await self._send(request, epoch=epoch, mention=True, dialog=dialog, on_reply=on_reply)
        except Exception as exc:
            report('mai_reply_failed', exc)
            return None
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

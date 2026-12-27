"""Sothis 群禁言。模型只能判断当前发言，身份、范围、提醒和时长由本地核对。"""
import asyncio
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import os
import re
import tempfile
import time
from weakref import WeakValueDictionary

from nonebot.adapters.qq import Message, MessageSegment

from .commands import is_group_request
from .mai_mute_api import check_mute, set_mute
from .mai_mute_command import parse_mute
from .mai_mute_judge import judge, possible_abuse, possible_politics
from .preview import report

_WARNING_TTL = 600
_AUTO_SECONDS = (300, 600, 1800)
_STATUS = {
    'ready': '可以查询禁言，执行时由 QQ 再核对权限。',
    'not_admin': '请先把我设为本群管理员。',
    'denied': 'QQ 未授权，请检查本群管理员身份和机器人的禁言权限。',
    'unavailable': '暂时无法核实 QQ 群权限或成员状态，未执行。',
    'uncertain': '没收到明确的执行结果，请在 QQ 里查看，别重复操作。',
    'protected': '不能操作这个账号。',
    'not_muted': '这位群友目前没有被禁言。',
    'unmuted': '已解除禁言。',
    'invalid': '请回复一位群友的消息或在 QQ 里 @ 一个人，发送「禁言 10 分钟」或「解禁」。',
}


def _duration(seconds):
    for unit, name in ((86400, '天'), (3600, '小时'), (60, '分钟'), (1, '秒')):
        if seconds % unit == 0:
            return f'{seconds // unit} {name}'


def _index(event):
    # 仅从本条消息的官方索引建立映射，不能用被引用消息的正文推断目标。
    indices = [v[8:] for v in getattr(event.message_scene, 'ext', ()) if v.startswith('msg_idx=')]
    if len(indices) > 1:
        return ''
    index = indices[0] if indices else event.msg_idx
    return index if index and len(index) <= 256 else ''


def _timestamp(event):
    stamp = event.timestamp
    if isinstance(stamp, str):
        stamp = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
    return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()


def _now():
    return time.time()


@dataclass
class _Member:
    recent: deque = field(default_factory=lambda: deque(maxlen=14), repr=False)
    warned: float = 0
    busy: bool = False
    retry: float = 0
    touched: float = 0

    def record(self, stamp, text):
        self.touched = stamp
        if self.warned and stamp - self.warned > _WARNING_TTL:
            self.warned = 0
            self.recent.clear()
        # 排除旧消息重投、提醒尚未送达以及提醒后几乎同时发出的消息。
        if (self.warned and stamp < self.warned + 2) or (self.recent and stamp < self.recent[-1][0]):
            return None
        self.recent.append((stamp, text))
        if self.busy or stamp < self.retry:
            return None
        fast = [line for t, line in self.recent if stamp - t <= 15]
        repeats = len(fast) >= 5 and all(line == text for line in fast[-5:])
        flood = repeats or sum(stamp - t <= 10 for t, _ in self.recent) >= 10
        if not flood and not (possible_abuse(text) or possible_politics(text)):
            return None
        return (fast if flood else [s for t, s in self.recent if stamp - t <= 60][-10:]), flood


class MaiMute:
    """仅管理启用了麦麦的群。保存主动关闭的群摘要，绝不保存审核正文或成员列表。"""

    def __init__(self, mai, admins, state):
        self.mai, self.admins, self.state = mai, admins, state
        self.path = mai.scope.path.with_name('maimai-mute-paused.json')
        self.paused = set()
        try:
            if self.path.resolve() != self.path.absolute():
                raise ValueError
            if self.path.exists():
                found = json.loads(self.path.read_bytes())
                if not isinstance(found, list) or not all(re.fullmatch('[a-f0-9]{64}', x) for x in found):
                    raise ValueError
                self.paused.update(found)
        except (ValueError, OSError, TypeError):
            self.paused = None
            report('mai_mute_settings_invalid')
        self.members = OrderedDict()
        self.index = OrderedDict()
        self.seen = OrderedDict()
        self.locks = WeakValueDictionary()
        self.lookups = WeakValueDictionary()
        self.reviewing = 0
        self.settings_lock = asyncio.Lock()

    def _store(self, paused):
        with tempfile.NamedTemporaryFile(mode='w', dir=self.path.parent, delete=False) as f:
            tmp = f.name
            json.dump(sorted(paused), f)
        try:
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def _auto(self, group):
        return self.paused is not None and group not in self.paused

    def _remember(self, group, epoch, event, now):
        for items in (self.seen, self.index):
            while items and (len(items) >= 8192 or next(iter(items.values()))[0] <= now):
                items.popitem(last=False)
        marker = (group, event.id)
        if marker in self.seen:
            return False
        self.seen[marker] = (now + 300,)
        index = _index(event)
        if index:
            key = (group, epoch, index)
            author = event.author
            member = author.member_openid if author.member_role == 'member' else ''
            if key in self.index:
                # 同一索引的重投不累计次数，冲突时禁止按该索引执行指令。
                old = self.index[key]
                if old[1:] == (member, hash(event.content)):
                    return False
                self.index[key] = (old[0], '', None)
                return None
            self.index[key] = (now + 3600, member, hash(event.content))
        return True

    async def _claim(self, request):
        return self.state is None or await asyncio.to_thread(self.state.claim_event, request)

    async def handle(self, bot, event, request, dialog):
        command = parse_mute(event, bot)
        member = request.actor.opaque_id
        if command and not (member in self.admins and member in self.mai._names):
            return True
        if (not command and not _index(event)):
            # QQ 没给可引用的索引时不能准确提醒，也不为这条消息花费复核额度。
            return False
        if (not event.id or event.author.bot or event.author.member_openid != member
                or not -2 <= _now() - _timestamp(event) <= 60):
            return bool(command)
        # 在原有聊天队列之前查群授权，也要保证同一人连发的消息按到达顺序进入。
        async with self.lookups.setdefault(request.session, asyncio.Lock()):
            epoch = await self.mai.epoch(request)
        if not epoch:
            return bool(command)
        group = self.mai._group(request)
        now = _now()
        remembered = self._remember(group, epoch, event, now)
        if remembered is False:
            return True
        if remembered is None:
            return bool(command)
        if command:
            if await self._claim(request):
                await self._manual(bot, event, request, group, epoch, command)
            return True
        if (not self._auto(group) or event.author.member_role != 'member' or member in self.admins
                or event.message_type not in (None, 0, 103) or event.msg_elements
                or request.shared_video is not None or request.attachments or getattr(event, 'ark_data', None)
                or event.message_type == 103 and not getattr(getattr(event, '_sothis_quote', None), 'index', '')
                or not 0 < len(request.text.strip()) <= 1970 or request.text.lstrip().startswith(('/', '／', '!', '#'))
                or is_group_request(request.text) or request.text.strip() in {'群码', '聊天额度', '麦麦状态', '清空对话'}):
            return False

        while self.members and next(iter(self.members.values())).touched < now - _WARNING_TTL:
            self.members.popitem(last=False)
        key = group, epoch, member
        history = self.members.setdefault(key, _Member())
        self.members.move_to_end(key)
        if len(self.members) > 1024:
            self.members.popitem(last=False)
        sample = history.record(_timestamp(event), request.text.strip())
        if not sample or self.reviewing >= 3:
            return False
        history.busy = True
        self.reviewing += 1
        try:
            lines, flood = sample
            warned = bool(history.warned)
            if warned and flood and len(lines) >= 5 and len(set(lines[-5:])) == 1:
                # 合并同一次连刷。第 5 条一到就处罚会让更高两档永远无法触发。
                await asyncio.sleep(2)
                if self.members.get(key) is not history or not self._auto(group) or await self.mai.epoch(request) != epoch:
                    return False
                extra = [s for t, s in history.recent if _now() - t <= 15]
                if len(extra) > len(lines) and len(set(extra[len(lines):] + lines[-1:])) == 1:
                    lines = extra
            decision = await judge(self.mai.service, lines, warned=warned, flood=flood,
                                   targeted=bool(request.mentioned_members or dialog.target))
            if not decision:
                history.retry = _now() + 2
                return False
            async with self.locks.setdefault(group, asyncio.Lock()):
                return await self._automatic(bot, event, request, key, history, decision, flood)
        finally:
            self.reviewing -= 1
            history.busy = False

    async def _manual(self, bot, event, request, group, epoch, cmd):
        async def valid():
            if not (request.actor.opaque_id in self.mai._names and request.actor.opaque_id in self.admins
                    and _now() - _timestamp(event) <= 60 and await self.mai.epoch(request) == epoch):
                return False
            if cmd.ref_idx:
                expires, cached, _ = self.index.get((group, epoch, cmd.ref_idx), (0, '', None))
                return expires > _now() and target == cached
            return True

        room = event.group_openid
        target = cmd.member
        if cmd.ref_idx:
            expires, cached, _ = self.index.get((group, epoch, cmd.ref_idx), (0, '', None))
            if not cached or expires <= _now() or (target and target != cached):
                await bot.send(event, '没法确认原消息是谁发的，请用 QQ 的 @ 列表选一位群友。')
                return
            target = cached
        # 主人的解禁或停用先撤销待执行的自动判断，再等待同群已提交的 QQ 操作。
        if cmd.action == 'auto_off':
            for key in list(self.members):
                if key[0] == group:
                    self.members.pop(key)
        elif target:
            self.members.pop((group, epoch, target), None)
        async with self.locks.setdefault(group, asyncio.Lock()):
            if not await valid():
                return
            status = 'invalid'
            if cmd.action == 'status':
                state = await check_mute(bot, room)
                mode = '已开启' if self._auto(group) else '已关闭'
                if await valid():
                    await bot.send(event, f'本群自主禁言{mode}。' + _STATUS[state])
                return
            if cmd.action in ('auto_on', 'auto_off'):
                async with self.settings_lock:
                    if self.paused is None:
                        await bot.send(event, '设置文件不可用，自主禁言已暂停。')
                        return
                    enabled = cmd.action == 'auto_on'
                    updated = self.paused - {group} if enabled else self.paused | {group}
                    if updated != self.paused:
                        await asyncio.to_thread(self._store, updated)
                        self.paused = updated
                        for key in list(self.members):
                            if key[0] == group:
                                self.members.pop(key)
                await bot.send(event, '本群已开启自主禁言。' if enabled else '本群已关闭自主禁言，手动指令仍可用。')
                return
            if cmd.action in ('mute', 'unmute'):
                if target in self.admins or target in self.mai._names:
                    status = 'protected'
                elif target:
                    self.members.pop((group, epoch, target), None)
                    status = await set_mute(bot, room, target, cmd.seconds, guard=valid)
                    report('mai_mute_manual_' + status)
            if status != 'cancelled' and await valid():
                text = f'已禁言 {_duration(cmd.seconds)}。' if status == 'muted' else _STATUS[status]
                await bot.send(event, text)

    async def _automatic(self, bot, event, request, key, history, decision, flood):
        group, epoch, member = key
        room = event.group_openid
        warned_at = history.warned

        async def valid():
            return (await self.mai.epoch(request) == epoch and self._auto(group)
                    and self.members.get(key) is history and _now() - _timestamp(event) < 35
                    and history.warned == warned_at
                    and (not warned_at or _now() - warned_at <= _WARNING_TTL))

        if not await valid():
            return False
        # 只引用本次 QQ 事件。通知文字固定，不把用户内容或模型回复当成管理指令。
        pointer = MessageSegment.reference(_index(event))
        if not history.warned:
            if decision != -1:
                return False
            history.retry = _now() + 30
            status = await check_mute(bot, room)
            if status != 'ready':
                report('mai_mute_check_' + status)
                return False
            if not await valid() or not await self._claim(request) or not await valid():
                return True
            warning = ('别刷屏啦' if flood else '群里不聊键政，换个话题吧'
                       if possible_politics(request.text) else '有意见说事，别骂人')
            try:
                receipt = await bot.send(event, Message(pointer) + warning + '，再继续就要禁言了。')
                mid = receipt.get('id') if isinstance(receipt, dict) else getattr(receipt, 'id', None)
                if isinstance(mid, str) and mid and await valid():
                    history.warned = _now()
                    history.retry = 0
                    history.recent.clear()
                    report('mai_mute_warned')
                else:
                    report('mai_mute_warning_unconfirmed')
            except Exception as exc:
                report('mai_mute_warning_failed', exc)
            return True

        if (decision not in _AUTO_SECONDS or _now() - history.warned > _WARNING_TTL
                or _timestamp(event) < history.warned + 2):
            return False
        if not await self._claim(request):
            return True
        status = await set_mute(bot, room, member, decision, automatic=True, guard=valid)
        report('mai_mute_auto_' + status)
        if self.members.get(key) is history:
            self.members.pop(key)
        if status == 'muted' and await self.mai.epoch(request) == epoch:
            await bot.send(event, Message(pointer) + f'已禁言 {_duration(decision)}。')
        return True

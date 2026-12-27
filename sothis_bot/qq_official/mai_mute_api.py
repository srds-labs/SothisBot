"""官方 QQ 群成员禁言。调用方按群串行处理，只传本群事件确认的成员。"""
import asyncio
from datetime import datetime, timedelta, timezone
import re

from nonebot.adapters.qq.exception import ActionFailed, ApiNotAvailable
from nonebot.adapters.qq.models import SetMemberMuteState


_OPENID = re.compile(r'[A-Za-z0-9_-]{1,256}')
_MAX_SECONDS = 30 * 24 * 60 * 60
_AUTO_SECONDS = {300, 600, 1800}


def _valid(value):
    return isinstance(value, str) and _OPENID.fullmatch(value) is not None


def _denied(exc):
    return exc.status_code in (401, 403) or (isinstance(exc.body, dict) and exc.code == 11253)


async def _access(bot, group, member=None):
    # bot_state 并非所有应用都能读取。禁言列表本身也要求机器人有群管理员权限。
    try:
        state = await asyncio.wait_for(bot.get_group_bot_state(group_id=group), timeout=2)
    except Exception:
        state = None
    if state is not None:
        if getattr(state, 'member_role', None) == 'member':
            return 'not_admin', None
        if member and member == getattr(state, 'member_openid', None):
            return 'protected', None

    try:
        setting = await asyncio.wait_for(bot.get_group_mute_setting(group_id=group), timeout=5)
        if not isinstance(setting.members, list) or not all(_valid(m.member_openid) for m in setting.members):
            return 'unavailable', None
        return 'ready', {m.member_openid for m in setting.members}
    except ActionFailed as exc:
        return ('denied' if _denied(exc) else 'unavailable'), None
    except Exception:
        return 'unavailable', None


async def check_mute(bot, group: str) -> str:
    """只读检查指定群的禁言查询能力，不返回成员标识或禁言名单。"""
    if not _valid(group):
        return 'unavailable'
    status, _ = await _access(bot, group)
    return status


async def _member_status(bot, group, member):
    # 成员详情仍处于内邀阶段。未开通时使用事件身份，由 QQ 写接口最终校验普通成员资格。
    get_member = getattr(bot, 'get_group_member', None)
    if get_member is None:
        return 'ready'
    try:
        info = await asyncio.wait_for(get_member(group_openid=group, member_openid=member), timeout=3)
        if info.member_openid != member:
            return 'unavailable'
        if info.bot is not False or info.member_role != 'member':
            return 'protected'
    except ApiNotAvailable:
        return 'ready'
    except ActionFailed as exc:
        if exc.status_code == 401:
            return 'denied'
        return 'ready' if _denied(exc) else 'unavailable'
    except Exception:
        return 'unavailable'
    return 'ready'


async def set_mute(bot, group: str, member: str, seconds: int, *, automatic: bool = False, guard=None) -> str:
    """0 秒手动解禁。写前再次核对群授权，提交后即使超时也不补发。"""
    if (not _valid(group) or not _valid(member) or type(seconds) is not int or type(automatic) is not bool
            or not 0 <= seconds <= _MAX_SECONDS or (automatic and seconds not in _AUTO_SECONDS)):
        return 'invalid'
    status, muted = await _access(bot, group, member)
    if status != 'ready':
        return status
    active = member in muted
    if automatic and active:
        return 'already_muted'
    if not seconds and not active:
        return 'not_muted'
    status = await _member_status(bot, group, member)
    if status != 'ready':
        return status
    if guard is not None:
        try:
            if await asyncio.wait_for(guard(), timeout=3) is not True:
                return 'cancelled'
        except Exception:
            return 'cancelled'

    op = 'del' if not seconds else 'update' if active else 'add'
    expiry = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    item = SetMemberMuteState(op=op, member_openid=member,
                              mute_expire_at=expiry.isoformat(timespec='seconds') if seconds else '')
    try:
        result = await asyncio.wait_for(bot.set_group_members_mute(group_id=group, members=[item]), timeout=6)
    except ActionFailed as exc:
        if _denied(exc):
            return 'denied'
        return 'unavailable' if 400 <= exc.status_code < 500 else 'uncertain'
    except ApiNotAvailable:
        return 'unavailable'
    except Exception:
        return 'uncertain'
    # QQ 成功时无响应体或仅返回空对象，不能把业务错误体当作成功。
    if result not in (None, {}, b'', ''):
        return 'uncertain'
    return 'muted' if seconds else 'unmuted'

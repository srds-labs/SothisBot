"""群内禁言指令。只解析本条消息，身份、群授权和投递去重由入口核对。"""
from dataclasses import dataclass, field
import re

from nonebot.adapters.qq.event import GroupMessageCreateEvent

from .mai_replies import Quote


@dataclass(frozen=True)
class MuteCommand:
    action: str
    member: str = field(default='', repr=False)
    seconds: int = 0
    ref_idx: str = field(default='', repr=False)


_CONTROLS = {'禁言状态': 'status', '开启自主禁言': 'auto_on', '关闭自主禁言': 'auto_off'}
_INVALID = MuteCommand('invalid')
_AT = re.compile(r'<@!?([\w-]+)>|<qqbot-at-user id="([\w-]+)"\s*/>')
_OPENID = re.compile(r'[a-zA-Z0-9_-]{1,256}')
_ACTION = re.compile(
    r'(?:请|帮我|麻烦你)?\s*(?:[把给]\s*[他她它]?\s*)?'
    r'(禁言|解禁|解除\s*禁言)\s*[他她它]?\s*(.*)'
)
_DURATION = re.compile(
    r'([0-9]{1,7}|[一二三四五六七八九]?十[一二三四五六七八九]?|[一二两三四五六七八九])\s*(秒钟?|分钟?|小时|天)'
)
_DIGITS = '零一二三四五六七八九'


def _seconds(value):
    if not value:
        return 300
    match = _DURATION.fullmatch(value)
    if not match:
        return 0
    number, unit = match.groups()
    number = number.replace('两', '二')
    if number.isascii():
        amount = int(number)
    elif '十' in number:
        tens, ones = number.split('十')
        amount = 10 * _DIGITS.index(tens or '一') + _DIGITS.index(ones or '零')
    else:
        amount = _DIGITS.index(number)
    return amount * {'秒': 1, '秒钟': 1, '分': 60, '分钟': 60, '小时': 3600, '天': 86400}[unit]


def _target(event, bot):
    # SDK 会删除首尾的 @自己，也可能把正文里的任意 <@id> 变成消息段。
    # 只用平台 mentions 和已按 ref_msg_idx 提取的原作者确定目标。
    own = {str(bot.self_id), getattr(getattr(bot, 'self_info', None), 'id', None)}
    known = set(own)
    member = ref_idx = ''
    for mention in event.mentions or ():
        if mention.scope != 'single':
            return None
        ids = {mention.id, mention.member_openid}
        if mention.is_you and mention.bot:
            own.update(ids)
        elif (mention.bot or mention.is_you or member or ids & own
              or not _OPENID.fullmatch(mention.member_openid)):
            return None
        else:
            member = mention.member_openid
        known.update(ids)

    if event.message_type == 103:
        quote = getattr(event, '_sothis_quote', None)
        if not isinstance(quote, Quote) or not quote.index or quote.bot is True:
            return None
        ext = event.message_scene.ext if event.message_scene else ()
        refs = [k for k in ext or () if k.startswith('ref_msg_idx=')]
        if refs != ['ref_msg_idx=' + quote.index] or 'msg_idx=' + quote.index in (ext or ()):
            return None
        known.add(quote.author)
        if quote.member:
            if not _OPENID.fullmatch(quote.member) or (member and quote.member != member):
                return None
            member = quote.member
            known.add(quote.member)
        # 未知作者一律要求外层以本群近期消息核对；有 @ 时两者必须一致。
        if not quote.member or quote.bot is None:
            ref_idx = quote.index
    elif event.reply or getattr(event, 'message_reference', None):
        return None

    if member in own or member == event.author.member_openid:
        return None
    for token in _AT.finditer(event.content):
        if (token[1] or token[2]) not in known or token[1] == 'all':
            return None
    return member, ref_idx


def parse_mute(event, bot) -> MuteCommand | None:
    if (not isinstance(event, GroupMessageCreateEvent) or event.author.bot or not event.group_openid
            or getattr(bot, 'interaction', None) is not None or event.message_type not in (None, 0, 103)
            or event.attachments or event.msg_elements or getattr(event, 'ark_data', None)
            or getattr(event, '_sothis_shared_video', None) is not None
            or not 0 < len(event.content) <= 512 or '禁' not in event.content):
        return None
    text = _AT.sub(' ', event.content).strip()
    if text.startswith(('/', '／')):
        text = text[1:].lstrip()
    if text in _CONTROLS:
        return MuteCommand(_CONTROLS[text]) if _target(event, bot) == ('', '') else _INVALID
    match = _ACTION.fullmatch(text)
    if not match:
        return None
    verb, duration = match.groups()
    if duration and (duration.endswith(('吗', '呢', '么', '?', '？'))
                     or not re.match(r'[0-9一二两三四五六七八九十零半+\-@<]', duration)):
        return None
    seconds = _seconds(duration) if verb == '禁言' else 0
    if (verb == '禁言' and not 1 <= seconds <= 30 * 86400) or (verb != '禁言' and duration):
        return _INVALID
    target = _target(event, bot)
    if not target or not any(target):
        return _INVALID
    return MuteCommand('mute' if seconds else 'unmute', target[0], seconds, target[1])

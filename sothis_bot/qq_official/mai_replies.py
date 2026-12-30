"""QQ 群引用关系。只保留定位发言人的字段，引用正文不进入指令或称呼学习。"""
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
import time

REPLY_LIFETIME = 3600


def _id(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else ''


@dataclass(frozen=True, repr=False)
class Quote:
    index: str = ''
    author: str = ''
    member: str = ''
    bot: bool | None = None
    image: str = field(default='', repr=False)
    username: str = field(default='', repr=False)


def quoted_author(data):
    if data.get('message_type') != 103:
        return None
    scene = data.get('message_scene')
    ext = scene.get('ext') if isinstance(scene, dict) else None
    if not isinstance(ext, list):
        return Quote()
    refs = [v.removeprefix('ref_msg_idx=') for v in ext if isinstance(v, str) and v.startswith('ref_msg_idx=')]
    if len(refs) != 1 or not _id(refs[0]):
        return Quote()
    index = refs[0]
    elements = data.get('msg_elements')
    if not isinstance(elements, list):
        return Quote(index)
    matches = [e for e in elements if isinstance(e, dict) and e.get('msg_idx') == index]
    if len(matches) > 1 or (matches and matches[0].get('group_openid')
                            and matches[0]['group_openid'] != data.get('group_openid')):
        # 有冲突的引用不能再回退到本群缓存，尤其不能用于群管理。
        return Quote()
    if not matches:
        return Quote(index)
    from .mai_images import attachment
    image = attachment(matches[0].get('attachments'))
    author = matches[0].get('author')
    if not isinstance(author, dict):
        return Quote(index, image=image)
    bot = author.get('bot')
    return Quote(index, _id(author.get('id')), _id(author.get('member_openid')),
                 bot if isinstance(bot, bool) else None, image, _id(author.get('username')))


@dataclass(frozen=True)
class Dialog:
    reply_to_me: bool = False
    username: str = field(default='', repr=False)
    target: str = field(default='', repr=False)
    lookup: Callable[[], Awaitable] | None = field(default=None, repr=False, compare=False)
    quoted_other: bool = False
    quoted_name: str = field(default='', repr=False)
    mention_names: tuple[tuple[str, str], ...] = field(default=(), repr=False)


class ReplyIndex:
    """有些 103 事件没有原作者，按同群近期 QQ 发送回执核对。"""

    def __init__(self):
        self.sent = OrderedDict()

    def record(self, group, receipt):
        def get(obj, key):
            return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)

        now = time.monotonic()
        while self.sent and next(iter(self.sent.values())) <= now:
            self.sent.popitem(last=False)
        for kind, value in (('index', get(get(receipt, 'ext_info'), 'ref_idx')), ('id', get(receipt, 'id'))):
            if _id(value):
                key = (group, kind, value)
                self.sent[key] = now + REPLY_LIFETIME
                self.sent.move_to_end(key)

    def dialog(self, bot, event):
        quote = getattr(event, '_sothis_quote', None) or Quote()
        if event.reply and quote.bot is None and event.reply.author:
            author = event.reply.author
            quote = Quote(quote.index, _id(author.id), _id(author.member_openid), author.bot,
                          username=_id(getattr(author, 'username', None)))
        me = {_id(bot.self_id), _id(getattr(getattr(bot, 'self_info', None), 'id', None))} - {''}
        direct = quote.bot is True and bool(me.intersection((quote.author, quote.member)))
        if quote.bot is None or (quote.bot and not quote.author and not quote.member):
            ref = getattr(event, 'message_reference', None)
            message_id = ref.get('message_id') if isinstance(ref, dict) else getattr(ref, 'message_id', None)
            direct = any(self.sent.get((event.group_openid, kind, value), 0) > time.monotonic()
                         for kind, value in (('index', quote.index), ('id', _id(message_id))) if value)
        target = quote.member if quote.bot is False else ''
        mentions = event.mentions or ()
        if mentions:
            m = mentions[0]
            member = m.member_openid if len(mentions) == 1 and m.scope == 'single' and not m.bot and not m.is_you else ''
            target = member if not target or member == target else ''
        # 只把查询绑定到本次发言人。实际请求留到麦麦核对群授权、确认缺名后。
        get_member = getattr(bot, 'get_group_member', None)
        lookup = None
        if get_member and not event.author.bot:
            lookup = partial(get_member, group_openid=event.group_openid, member_openid=event.get_user_id())
        others = tuple((m.member_openid, m.username or '') for m in mentions
                       if m.scope == 'single' and not m.bot and not m.is_you)
        quoted_other = not direct and bool(quote.bot is not None or quote.member or quote.author)
        return Dialog(direct, event.author.username or '', '' if direct else target, lookup,
                      quoted_other, quote.username, others)

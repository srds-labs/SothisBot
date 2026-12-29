"""麦麦配图。群图只缓存本群消息索引和临时地址，不把媒体或地址交给模型。"""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
from io import BytesIO
from ipaddress import ip_address
import re
import socket
import time

import aiohttp
from aiohttp.resolver import ThreadedResolver
from PIL import Image
from yarl import URL

from . import mai_search
from .chat import _verified
from .mai_replies import REPLY_LIFETIME
from .preview import report


_MAX = 5_000_000
_QQ = ('qpic.cn', 'qq.com', 'nt.qq.com.cn', 'ugcimg.cn', 'qlogo.cn', 'qqbot.cn')
_RESEND = re.compile(r'(?:麻烦|帮我|请|把|帮忙|给我|你|能不能|能|可以|这张图[片]?|这个图|原图|这张|\s)*'
                     r'(?:再发|重发|重新发|转发|发[给我]*原图|发一遍|再来)(?:一遍|一张|一次|一下|给我|这张|图片?|原图|出来|看看|吧|吗|呗|\s)*[！!。？?]*')
_FIND = re.compile(r'(?:(?:麻烦|帮我|请|给我|你|能不能|能|可以|联网|网上|在网上|上网|\s)*'
                   r'(?:搜图|找图|图片搜索|搜一下图片|搜一下图)[：:\s]*(.+)|'
                   r'(?:麻烦|帮我|请|给我|你|能不能|能|可以|联网|网上|在网上|上网|\s)*'
                   r'(?:发|来|找|搜索|搜)(.+?)(?:的)?(?:图片|照片|壁纸|图)(?:看看|吧|吗|呗)?[！!。？?]*)')
_STICKER = re.compile(r'(?:麻烦|帮我|请|给我|你|能不能|能|可以|\s)*(?:发|来)(?:给我|一下|张|一张|个|一个|\s)*'
                      r'(.{0,12}?)表情包(?:看看|吧|吗|呗)?[！!。？?]*')


@dataclass(frozen=True)
class Picture:
    kind: str
    value: str = field(repr=False)


def intent(text, quoted):
    text = text.strip()
    if not text or len(text) > 240:
        return None
    if quoted and _RESEND.fullmatch(text):
        return Picture('repeat', '')
    if match := _STICKER.fullmatch(text):
        return Picture('sticker', match[1])
    if match := _FIND.fullmatch(text):
        query = (match[1] or match[2]).strip()
        if not match[1]:
            query = re.sub(r'^(?:一下|一张|一幅|张|个|给我|\s)+', '', query)
        if query and '[链接]' not in query and query not in {'原', '这张', '那张', '刚才', '这个', '一', '截'}:
            return Picture('web', query)
    return None


def _url(value, *, qq=False):
    if not isinstance(value, str) or not 1 <= len(value) <= 8192 or re.search(r'[\s\\#]', value) or not value.isprintable():
        raise ValueError
    if qq and '://' not in value:
        value = 'https://' + value.removeprefix('//')
    url = URL(value, encoded=True)
    host = url.raw_host or ''
    if (url.scheme != 'https' or url.port != 443 or url.raw_user is not None or url.raw_password is not None
            or not re.fullmatch(r'(?:[a-z0-9-]{1,63}\.)+[a-z]{2,63}', host, re.ASCII | re.I)
            or qq and not any(host.lower().endswith('.' + suffix) for suffix in _QQ)):
        raise ValueError
    return url


def attachment(parts):
    if not isinstance(parts, (list, tuple)):
        return ''
    for part in parts:
        if isinstance(part, dict):
            mime, value = part.get('content_type'), part.get('url')
        else:
            mime, value = getattr(part, 'content_type', None), getattr(part, 'url', None)
        if isinstance(mime, str) and mime.startswith('image/'):
            try:
                return str(_url(value, qq=True))
            except (TypeError, ValueError):
                continue
    return ''


class GroupImages:
    def __init__(self):
        self._items = OrderedDict()

    def _expire(self):
        now = time.monotonic()
        while self._items and next(iter(self._items.values()))[0] <= now:
            self._items.popitem(last=False)

    def remember(self, event, epoch, url):
        self._expire()
        indices = [v[8:] for v in getattr(event.message_scene, 'ext', ()) if v.startswith('msg_idx=')]
        if len(indices) > 1:
            return
        index = indices[0] if indices else event.msg_idx
        if index and len(index) <= 256 and url:
            key = event.group_openid, epoch, index
            self._items[key] = time.monotonic() + REPLY_LIFETIME, url
            self._items.move_to_end(key)
            while len(self._items) > 2048:
                self._items.popitem(last=False)

    def quoted(self, event, epoch):
        quote = getattr(event, '_sothis_quote', None)
        if not quote or not quote.index:
            return ''
        self._expire()
        return quote.image or self._items.get((event.group_openid, epoch, quote.index), (0, ''))[1]


class _PublicResolver(ThreadedResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        addresses = await super().resolve(host, port, family)
        for address in addresses:
            ip = ip_address(address['host'])
            if ip.version != 4 or not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise OSError('非公网图片地址')
        return addresses


def checked(data):
    if not 0 < len(data) <= _MAX:
        raise ValueError
    with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'WEBP', 'GIF']) as image:
        if image.width * image.height > 16_000_000 or max(image.size) > 8192:
            raise ValueError
        image.verify()
    with Image.open(BytesIO(data), formats=['PNG', 'JPEG', 'WEBP', 'GIF']) as image:
        image.load()
    return data


async def download(value, *, qq=False):
    url = _url(value, qq=qq)
    connector = aiohttp.TCPConnector(resolver=_PublicResolver(), family=socket.AF_INET)
    async with aiohttp.ClientSession(connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                                     timeout=aiohttp.ClientTimeout(total=6), auto_decompress=False,
                                     headers={'Accept-Encoding': 'identity'}) as client:
        async with client.get(url, allow_redirects=False) as res:
            if (res.status != 200 or (res.content_length or 0) > _MAX
                    or res.headers.get('Content-Encoding', 'identity') != 'identity'):
                raise ValueError
            data = bytearray()
            async for block in res.content.iter_chunked(65536):
                if len(data) + len(block) > _MAX:
                    raise ValueError
                data.extend(block)
    return await asyncio.to_thread(checked, bytes(data))


async def web_picture(service, query):
    if not service or not _verified(service.valid_until):
        return None
    try:
        items = await mai_search.image_results(service, query)
    except mai_search.NoBudget:
        report('mai_image_budget_unavailable')
        return None
    except mai_search.RequestRejected as exc:
        report(f'mai_image_rejected_{exc.status}')
        return None
    for item in items:
        try:
            source = str(_url(item.get('source_website_url')))
            if len(source) > 500:
                continue
        except (TypeError, ValueError):
            continue
        for key in ('image_url', 'thumbnail_url'):
            if not item.get(key):
                continue
            try:
                return await download(item[key]), source
            except (aiohttp.ClientError, OSError, ValueError, Image.DecompressionBombError):
                continue
    report('mai_image_unavailable')
    return None

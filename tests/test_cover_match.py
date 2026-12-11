"""封面唯一性、图片处理、网络边界和官方原始事件到工作进程的传递。"""
import asyncio
from io import BytesIO
import json
from pathlib import Path
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
from PIL import Image, ImageDraw
import pytest

from sothis_bot.services import cover_match

PREVIEW = 'https://gchat.qpic.cn/preview'
COVER_A = 'https://i0.hdslb.com/a.jpg'
COVER_B = 'https://i1.hdslb.com/b.jpg'
ROWS = [{'bvid': 'BV1Cu4x6jEdA', 'cover': COVER_A}, {'bvid': 'BV1xx411c7mD', 'cover': COVER_B}]


def picture(seed=1):
    image = Image.new('RGB', (640, 360), 'white')
    draw = ImageDraw.Draw(image)
    rng = random.Random(seed)
    for _ in range(40):
        x, y = rng.randrange(500), rng.randrange(270)
        draw.rectangle((x, y, x+100, y+70), fill=tuple(rng.randrange(256) for _ in range(3)))
    return image


def encode(image, quality=90):
    buffer = BytesIO()
    image.save(buffer, format='JPEG', quality=quality)
    return buffer.getvalue()


def choose(preview, first, second):
    data = {PREVIEW: preview, COVER_A: first, COVER_B: second}
    async def fetch(url):
        value = data[url]
        if isinstance(value, Exception): raise value
        return value
    return asyncio.run(cover_match.select_cover(PREVIEW, ROWS, fetch=fetch))


def test_resized_recompressed_cover_selects_only_matching_candidate():
    source = picture()
    preview = source.resize((240, 135), Image.Resampling.LANCZOS)
    assert choose(encode(preview, 55), encode(source), encode(picture(2))) == ROWS[0]


@pytest.mark.parametrize('case', ['same', 'near', 'different', 'missing', 'broken', 'blank', 'cropped', 'cropped_candidate'])
def test_ambiguous_unavailable_or_uninformative_covers_never_choose(case):
    source = picture()
    preview, first, second = encode(source), encode(source), encode(picture(2))
    if case == 'same': second = encode(source, 70)
    if case == 'near':
        similar = source.copy()
        ImageDraw.Draw(similar).rectangle((600, 330, 639, 359), fill='red')
        second = encode(similar)
    if case == 'different': preview = encode(picture(3))
    if case == 'missing': second = TimeoutError()
    if case == 'broken': second = b'not an image'
    if case == 'blank': preview = encode(Image.new('RGB', (640, 360), 'white'))
    if case == 'cropped': preview = encode(source.crop((0, 0, 360, 360)))
    if case == 'cropped_candidate': second = encode(source.crop((0, 0, 360, 360)))
    assert choose(preview, first, second) is None


@pytest.mark.parametrize('url', ['http://127.0.0.1/a', 'file:///tmp/a', 'https://hdslb.com.evil.invalid/a',
                               'https://x@i0.hdslb.com/a', 'https://i0.hdslb.com:123/a', '', None])
def test_untrusted_addresses_are_not_fetched(url):
    fetch = AsyncMock()
    assert asyncio.run(cover_match.select_cover(url, ROWS, fetch=fetch)) is None
    fetch.assert_not_awaited()


def test_redirect_to_private_host_is_rejected(monkeypatch):
    requested = []
    def respond(request):
        requested.append(str(request.url))
        return httpx.Response(302, headers={'location': 'http://127.0.0.1/private'})
    factory = httpx.AsyncClient
    monkeypatch.setattr(cover_match.httpx, 'AsyncClient', lambda **kw: factory(transport=httpx.MockTransport(respond), **kw))
    assert asyncio.run(cover_match.select_cover(PREVIEW, ROWS)) is None
    assert requested == [PREVIEW]


def test_timeout_and_stream_size_limit_are_silent(monkeypatch):
    async def slow(url):
        await asyncio.sleep(5)
    monkeypatch.setattr(cover_match, 'COVER_TIMEOUT', .01)
    assert asyncio.run(cover_match.select_cover(PREVIEW, ROWS, fetch=slow)) is None
    monkeypatch.setattr(cover_match, 'COVER_TIMEOUT', 30)
    monkeypatch.setattr(cover_match, 'MAX_IMAGE_BYTES', 20)
    factory = httpx.AsyncClient
    monkeypatch.setattr(cover_match.httpx, 'AsyncClient', lambda **kw: factory(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b'x'*21)), **kw))
    assert asyncio.run(cover_match.select_cover(PREVIEW, ROWS)) is None


def test_search_preserves_cover_and_deduplicates_bv():
    from sothis_bot.services.bilibili_search import exact_videos
    rows = [dict(bvid=ROWS[0]['bvid'], title='标题', pic='//i0.hdslb.com/a.jpg')] * 2
    assert exact_videos('标题', rows) == [dict(bvid=ROWS[0]['bvid'], title='标题', cover='//i0.hdslb.com/a.jpg')]


def test_title_and_preview_are_taken_from_same_card_only():
    from sothis_bot.qq_official.shared_video import shared_card_metadata
    first = dict(message_type=3, ark_data={'fields': {'source': '哔哩哔哩', 'title': '一', 'source_logo': COVER_B}})
    second = dict(message_type=3, ark_data={'fields': {'source': '哔哩哔哩', 'title': '二', 'preview': PREVIEW}})
    assert shared_card_metadata(dict(message_type=102, msg_elements=[first, second])) == ('一', '')
    assert shared_card_metadata(dict(message_type=103, msg_elements=[second])) == ('', '')
    assert shared_card_metadata(dict(message_type=101, msg_elements=[second])) == ('', '')


@pytest.mark.parametrize('kind', ['group', 'group_at', 'c2c'])
def test_gateway_preserves_forwarded_preview_and_overwrites_forged_extra(kind):
    from nonebot.adapters.qq.models import Dispatch
    from sothis_bot.qq_official.gateway import SothisQQAdapter
    from sothis_bot.qq_official.events import request_from_event
    from sothis_bot.qq_official.business import Queries
    from sothis_bot.services.platform import Result
    from test_official_shared_video import shared_event
    raw = shared_event(kind).model_dump(mode='json')
    raw.update(message_type=102, ark_data=None, _sothis_shared_video_cover=COVER_B,
               msg_elements=[dict(message_type=3, ark_data={'fields':
                   {'source': '哔哩哔哩', 'title': '完整标题', 'preview': PREVIEW, 'source_logo': COVER_B}})])
    event_type = {'group': 'GROUP_MESSAGE_CREATE', 'group_at': 'GROUP_AT_MESSAGE_CREATE', 'c2c': 'C2C_MESSAGE_CREATE'}[kind]
    event = SothisQQAdapter.payload_to_event(Dispatch(op=0, s=1, t=event_type, d=raw))
    request = request_from_event(SimpleNamespace(self_id='app'), event)
    assert request.shared_video_title == '完整标题' and request.shared_video_cover == PREVIEW
    assert PREVIEW not in repr(request)
    links = SimpleNamespace(parse=AsyncMock(return_value=Result()))
    asyncio.run(Queries(None, links=links).download(request, '', ''))
    links.parse.assert_awaited_once_with('完整标题', search_title=True, cover_url=PREVIEW)


def test_parser_passes_cover_in_temporary_worker_request(monkeypatch):
    from sothis_bot.services.link_parser import LinkParser
    from sothis_bot.services.platform import Result
    captured = []
    async def spawn(*args, **kwargs):
        directory = Path(args[-1])
        captured.append(json.loads((directory/'request.json').read_text()))
        (directory/'result.json').write_text('[]')
        return SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    assert asyncio.run(LinkParser().parse('标题', search_title=True, cover_url=PREVIEW)) == Result()
    assert captured == [dict(text='标题', search_title=True, cover_url=PREVIEW)]

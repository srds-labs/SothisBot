"""B 站分享卡片保留标题符号，并优先使用原视频身份。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sothis_bot.services.bilibili_search import exact_videos
from sothis_bot.services.platform import Result
from sothis_bot.qq_official.events import request_from_event
from sothis_bot.qq_official.business import Queries
from test_official_shared_video import shared_event

BV = 'BV1xx411c7mD'
URL = 'https://www.bilibili.com/video/' + BV


@pytest.mark.parametrize('title,result', [
    ('A &amp; B', 'A &amp; B'), ('这首 <Live> 好听', '这首 <Live> 好听'),
    ('Ａ＆Ｂ　现场', '<em class="keyword">A&amp;B</em> 现场'),
    ('“现场”好听', '&quot;现场&quot;好听'),
])
def test_special_characters_do_not_hide_same_title(title, result):
    assert exact_videos(title, [dict(bvid=BV,title=result,author='UP')])[0]['bvid'] == BV


@pytest.mark.parametrize('extra', [
    {'bvid': BV}, {'extra': {'bvid': BV}},
    {'url': 'https%3A%2F%2Fwww.bilibili.com%2Fvideo%2F' + BV},
    {'path': 'pages/video/video?bvid=' + BV},
    {'raw': '{"meta":{"detail_1":{"bvid":"' + BV + '"}}}'},
])
def test_card_bv_and_encoded_links_have_priority_over_search(extra):
    event = shared_event(ark_data={'fields': {'source':'哔哩哔哩','title':'同名视频',**extra}})
    request = request_from_event(SimpleNamespace(self_id='app'), event)
    assert request.shared_video == URL
    links = SimpleNamespace(parse=AsyncMock(return_value=Result()))
    asyncio.run(Queries(None,links=links).handle(request,'',''))
    links.parse.assert_awaited_once_with(URL)


@pytest.mark.parametrize('kind', ['group', 'group_at', 'c2c'])
def test_card_author_is_ignored_for_title_search(kind):
    event = shared_event(kind, ark_data={'fields': {'source':'哔哩哔哩','title':'视频',
                        'author': {'name':'实际UP'}}}, author={'id':'u','user_openid':'u',
                        'member_openid':'u','bot':False,'member_role':'member','username':'发送者'})
    request = request_from_event(SimpleNamespace(self_id='app'), event)
    links = SimpleNamespace(parse=AsyncMock(return_value=Result()))
    asyncio.run(Queries(None,links=links).handle(request,'',''))
    links.parse.assert_awaited_once_with('视频',search_title=True)


@pytest.mark.parametrize('field', ['preview', 'title', 'desc'])
def test_bv_is_not_guessed_from_cover_or_caption(field):
    event = shared_event(ark_data={'fields': {'source':'哔哩哔哩', field:URL}})
    req = request_from_event(SimpleNamespace(self_id='app'), event)
    assert req.shared_video == ''

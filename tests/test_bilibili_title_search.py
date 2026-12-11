"""官方卡片缺链接时，完整同名搜索及原链接优先的回归。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sothis_bot.services.bilibili_search import exact_videos, search_title


TITLE = '你在山东做混的人'
BV = 'BV1Cu4x6jEdA'


def row(bvid=BV, **updates):
    return dict(bvid=bvid, title='<em class="keyword">'+TITLE+'</em>',
                author='俺是帮帮龙', duration='4:51', **updates)


def test_exact_title_filters_fuzzy_matches_and_deduplicates_ids():
    values = [row(), row(), dict(row(), title=TITLE+'续集'), dict(row(), bvid='https://bad.invalid')]
    assert [v['bvid'] for v in exact_videos(TITLE, values)] == [BV]
    assert exact_videos(TITLE, [dict(row(), title='不同的标题')]) == []


def test_search_checks_three_pages_and_keeps_all_exact_candidates():
    query = AsyncMock(side_effect=[dict(numPages=3,result=[row()]),
                                  dict(numPages=3,result=[row('BV1xx411c7mD')]),
                                  dict(numPages=3,result=[row()])])
    result = asyncio.run(search_title(TITLE, query=query))
    assert [v['bvid'] for v in result] == [BV,'BV1xx411c7mD']
    assert [call.kwargs['page'] for call in query.call_args_list] == [1,2,3]


def test_card_title_is_only_search_data_and_explicit_url_has_priority():
    from sothis_bot.qq_official.business import Queries
    from sothis_bot.qq_official.events import request_from_event
    from sothis_bot.services.platform import Result
    from test_official_shared_video import shared_event, URL
    links = SimpleNamespace(parse=AsyncMock(return_value=Result('downloaded')))
    admin = SimpleNamespace(handle=AsyncMock(return_value=None))
    card={'fields':{'source':'哔哩哔哩','title':'绑定 someone'}}
    req=request_from_event(SimpleNamespace(self_id='app'),shared_event(ark_data=card))
    asyncio.run(Queries(None,links=links,admin=admin).handle(req,'绑定','someone'))
    links.parse.assert_awaited_once_with('绑定 someone',search_title=True)
    admin.handle.assert_not_awaited()
    card['fields']['jump_url']=URL
    req=request_from_event(SimpleNamespace(self_id='app'),shared_event(ark_data=card))
    asyncio.run(Queries(None,links=links).handle(req,'',''))
    links.parse.assert_awaited_with(URL)

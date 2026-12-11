"""音视频下载：完整入口失败静默、成功单发，以及搜索唯一性。"""
import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sothis_bot.services.link_parser import LinkParser, load_result
from sothis_bot.services.platform import Result
from sothis_bot.services.bilibili_search import search_title


def media_transport():
    from test_history_markdown import transport
    client = transport()
    client.post_group_files = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-video'))
    client.post_c2c_files = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-video'))
    return client


@pytest.mark.parametrize('rows', [
    [{'kind':'text','text':'error'}], [{'kind':'image','path':'media'}],
    [{'kind':'video','path':'media'}, {'kind':'audio','path':'media'}],
    [{'kind':'video_choices','candidates':[]}],
])
def test_manifest_rejects_nonmedia_or_multiple_results(tmp_path, rows):
    (tmp_path/'media').write_bytes(b'valid')
    (tmp_path/'result.json').write_text(json.dumps(rows))
    with pytest.raises(ValueError):
        load_result(tmp_path)


def test_search_only_uses_title_and_does_not_retry_with_author_or_fuzzy_words():
    query = AsyncMock(return_value={'numPages':1,'result':[
        {'bvid':'BV1xx411c7mD','title':'A+B','author':'甲'},
        {'bvid':'BV1Cu4x6jEdA','title':'A+B','author':'乙'},
        {'bvid':'BV1xx411c7mD','title':'A+B','author':'甲'},
        {'bvid':'BV0000000000','title':'AB','author':'甲'}]})
    result = asyncio.run(search_title('A+B',query=query))
    assert len(result)==2
    assert query.await_count==1 and query.call_args.kwargs['keyword']=='A+B'
    query=AsyncMock(return_value={'numPages':1,'result':[]})
    assert asyncio.run(search_title('A+B',query=query))==[]
    assert query.await_count==1


def test_parser_busy_spawn_error_and_timeout_are_silent(monkeypatch):
    async def run():
        parser=LinkParser(timeout=.01)
        spawn=AsyncMock(side_effect=OSError('failed'))
        monkeypatch.setattr(asyncio,'create_subprocess_exec',spawn)
        async with parser.lock:
            assert await parser.parse('BV1xx411c7mD')==Result()
        spawn.assert_not_awaited()
        assert await parser.parse('BV1xx411c7mD')==Result()
        class Process:
            returncode=None
            pid=123456
            waits=0
            async def wait(self):
                self.waits+=1
                if self.waits==1: await asyncio.sleep(10)
                self.returncode=-9
        process=Process()
        monkeypatch.setattr(asyncio,'create_subprocess_exec',AsyncMock(return_value=process))
        import os
        if hasattr(os,'killpg'):
            monkeypatch.setattr(os,'killpg',lambda *args: None)
        assert await parser.parse('BV1xx411c7mD')==Result()
        assert process.returncode==-9 and not parser.lock.locked()
    asyncio.run(run())


def test_actual_matcher_only_sends_one_media_and_all_download_failures_are_silent():
    script=r'''
import asyncio,sys
sys.path.insert(0,'tests')
import nonebot
nonebot.logger.remove(); nonebot.init(driver='~aiohttp',_env_file=[],log_level='ERROR')
from types import SimpleNamespace
from unittest.mock import AsyncMock
from sothis_bot.qq_official.plugin import register
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.business import Queries
from sothis_bot.services.platform import Media,Result
from test_qq_migration import bot,event
from sothis_bot.qq_official.results import ResultDelivery
from sothis_bot.qq_official.delivery import ReplyPager

async def run():
    links=SimpleNamespace(parse=AsyncMock())
    config=PilotConfig('app','fake',users=frozenset({'u'}),groups=frozenset({'g'}))
    handler=register(config,queries=Queries(None,links=links)).handlers[0].call
    serial=0
    for kind in ('c2c','group','group_at'):
        for command in ('bm invalid','bm BV1xx411c7mD','BV1xx411c7mD','ym anything','blogin'):
            for failure in (Result(),Result('失败',images=(b'cover',)),RuntimeError('failed'),TimeoutError()):
                serial+=1
                links.parse.side_effect=failure if isinstance(failure,Exception) else None
                links.parse.return_value=failure
                client=bot()
                await handler(client,event(kind,id=str(serial),text=command))
                client.send_to_group.assert_not_awaited();client.send_to_c2c.assert_not_awaited()
        for media in ('video','audio'):
            serial+=1
            links.parse.side_effect=None
            links.parse.return_value=Result('不应输出',images=(b'cover',),file=b'file',media=(
                '介绍',Media('image',b'image'),Media(media,b'media','file'),Media('video',b'other')))
            client=bot()
            await handler(client,event(kind,id=str(serial),text='bm BV1xx411c7mD' if media=='audio' else 'BV1xx411c7mD'))
            sender=client.send_to_c2c if kind=='c2c' else client.send_to_group
            sender.assert_awaited_once()
            message=sender.await_args.kwargs['message']
            assert len(message)==1 and message[0].type=='file_'+media
        serial+=1
        client=bot();client.send_to_group.side_effect=RuntimeError('upload');client.send_to_c2c.side_effect=RuntimeError('upload')
        await handler(client,event(kind,id=str(serial),text='BV1xx411c7mD'))
        assert client.send_to_group.await_count+client.send_to_c2c.await_count==1
    # 同会话处理中再次请求下载，不发送忙碌提示。
    entered,release=asyncio.Event(),asyncio.Event()
    async def pending(*args,**kwargs):
        entered.set();await release.wait();return Result()
    links.parse.side_effect=pending
    client=bot()
    task=asyncio.create_task(handler(client,event(id='busy-first',text='BV1xx411c7mD')))
    await entered.wait()
    await handler(client,event(id='busy-second',text='bm BV1xx411c7mD'))
    release.set();await task
    client.send_to_c2c.assert_not_awaited()
    # 下载没有续页缓存；普通命令回复照常。
    delivery=ResultDelivery(ReplyPager())
    client=bot()
    await delivery.send_download(client,event(),Result(media=(Media('audio',b'a'),Media('video',b'v'))))
    assert not delivery.pending and not delivery.pager.pending
    await handler(client,event(id='ping',text='ping'))
    assert client.send_to_c2c.await_count==2
asyncio.run(run())
'''
    result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,timeout=40)
    assert result.returncode==0,result.stderr[-5000:]+result.stdout[-1000:]


@pytest.mark.parametrize('matches,cover_match', [(0, False), (1, False), (2, False), (2, True)])
def test_worker_downloads_only_unique_title_and_omits_cover_and_text(matches, cover_match):
    script=r'''
import asyncio,sys,tempfile,re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
import nonebot
from sothis_bot.services import link_worker,bilibili_search,video_media
original=nonebot.load_plugin
parsed=AsyncMock()
def load(name):
    plugin=original(name)
    if name != "nonebot_plugin_parser": return plugin
    from nonebot_plugin_parser.parsers import BaseParser,VideoContent,AudioContent,ImageContent
    from nonebot_plugin_parser.renders.base import ImageRenderer
    async def fail_render(*args,**kwargs): raise AssertionError('不可渲染介绍/封面')
    ImageRenderer.render_messages=fail_render
    class Parser:
        _key_patterns=[('bilibili',re.compile('bilibili'))]
        async def parse(self,*args):
            await parsed(*args)
            return SimpleNamespace(contents=[ImageContent(None),
                VideoContent(SimpleNamespace(safe_get=AsyncMock(return_value=media))),
                AudioContent(SimpleNamespace(safe_get=AsyncMock(side_effect=AssertionError('不可返回第二份媒体'))))],repost=None)
    BaseParser.get_all_subclass=lambda:[Parser]
    return plugin
nonebot.load_plugin=load
count=int(sys.argv[1])
use_cover=sys.argv[2]=='True'
from sothis_bot.services import cover_match
cover_match.select_cover=AsyncMock(return_value={'bvid':'BV0000000001'} if use_cover else None)
bilibili_search.search_title=AsyncMock(return_value=[{'bvid':f'BV{i:010d}'} for i in range(count)])
with tempfile.TemporaryDirectory() as tmp:
    root=Path(tmp);media=root/'video.mp4';media.write_bytes(b'video')
    video_media.prepare_video=AsyncMock(return_value=media)
    result=asyncio.run(link_worker.download(root,'完整标题',search_title=True,cover_url='https://gchat.qpic.cn/preview'))
    assert len(result)==int(count==1 or use_cover),result
    assert parsed.await_count==int(count==1 or use_cover)
    assert cover_match.select_cover.await_count==int(count>1)
    if count>1: assert cover_match.select_cover.call_args.args[0]=='https://gchat.qpic.cn/preview'
    if result: assert result[0]['kind']=='video' and result[0]['path']=='video.mp4'
'''
    result=subprocess.run([sys.executable,'-c',script,str(matches),str(cover_match)],capture_output=True,text=True,timeout=30)
    assert result.returncode==0,result.stderr[-5000:]+result.stdout[-1000:]


@pytest.mark.parametrize('text,expected', [
    ('翻译 https://www.bilibili.com/video/BV1Cu4x6jEdA',False),
    ('中译英 https://www.bilibili.com/video/BV1Cu4x6jEdA',False),
    ('看看 https://www.bilibili.com/video/BV1Cu4x6jEdA',True),
    ('BV1Cu4x6jEdA',True), ('bm invalid',True),
])
def test_download_routing_preserves_explicit_business_commands(text, expected):
    from sothis_bot.qq_official.commands import is_download_request
    from test_qq_migration import request
    assert is_download_request(request(text)) is expected

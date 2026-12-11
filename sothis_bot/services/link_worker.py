"""单次隔离下载：最多返回一个视频或音频，其余结果及失败均静默。"""
import asyncio
from itertools import chain
import json
import re
from pathlib import Path
import sys


def save_media(directory, kind, path):
    path = Path(path).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise ValueError('工作目录之外的媒体')
    from sothis_bot.services.video_media import MAX_VIDEO_BYTES
    from sothis_bot.services.voice_audio import MAX_VOICE_BYTES
    maximum = MAX_VIDEO_BYTES if kind == 'video' else MAX_VOICE_BYTES
    if not 0 < path.stat().st_size <= maximum:
        raise ValueError('媒体大小无效')
    return [{'kind': kind, 'path': str(path.relative_to(directory)), 'name': path.name}]


async def download(directory, text, *, search_title=False, cover_url=''):
    import nonebot
    from sothis_bot.services.video_media import MAX_SOURCE_SECONDS, install_download_budget, prepare_video
    from sothis_bot.services.voice_audio import MAX_SOURCE_BYTES
    nonebot.logger.remove()
    nonebot.init(_env_file=[directory / 'absent.env'], driver='~aiohttp', log_level='ERROR',
                 localstore_cache_dir=directory / 'cache', localstore_config_dir=directory / 'config',
                 localstore_data_dir=directory / 'data', parser_need_forward_contents=False,
                 parser_max_size=MAX_SOURCE_BYTES // (1024 * 1024), parser_duration_maximum=MAX_SOURCE_SECONDS)
    if nonebot.load_plugin('nonebot_plugin_parser') is None:
        return []
    from nonebot_plugin_parser.parsers import BaseParser, VideoContent, AudioContent, BilibiliParser
    from nonebot_plugin_parser.download import StreamDownloader
    from nonebot_plugin_parser.renders.base import ImageRenderer
    from sothis_bot.services.parser_compat import install_compat
    install_compat(StreamDownloader, ImageRenderer, VideoContent)
    install_download_budget(StreamDownloader)
    if search_title:
        from sothis_bot.services.bilibili_search import search_title as find_title
        candidates = await asyncio.wait_for(find_title(text), timeout=30)
        if len(candidates) > 1 and cover_url:
            from sothis_bot.services.cover_match import select_cover
            selected = await select_cover(cover_url, candidates)
            candidates = [selected] if selected else []
        if len(candidates) != 1:
            return []
        text = 'https://www.bilibili.com/video/' + candidates[0]['bvid']

    if text.strip().removeprefix('/').split(maxsplit=1)[:1] == ['bm']:
        match = re.fullmatch(r'/?bm\s+(BV[A-Za-z0-9]{10})(?:\s+([1-9]\d{0,2}))?\s*', text.strip())
        if not match:
            return []
        parser = BilibiliParser()
        index = int(match[2] or '1') - 1
        _, url = await parser.extract_download_urls(bvid=match[1], page_index=index)
        if not url:
            return []
        from sothis_bot.services.voice_audio import download_source, prepare_voice
        source = await download_source(url, directory / 'source.audio', headers=parser.headers)
        path = await prepare_voice(source, directory / f'{match[1]}-{index + 1}.mp3')
        return save_media(directory, 'audio', path)

    for parser_type in BaseParser.get_all_subclass():
        for keyword, pattern in parser_type._key_patterns:
            if keyword in text and (match := pattern.search(text)):
                result = await parser_type().parse(keyword, match)
                # 直接消费下载结果，不渲染介绍、封面、图文或失败提示。
                for content in chain(result.contents, result.repost.contents if result.repost else ()):
                    if isinstance(content, (VideoContent, AudioContent)):
                        path = await content.path_task.safe_get()
                        if path:
                            if isinstance(content, AudioContent):
                                from sothis_bot.services.voice_audio import prepare_voice
                                path = await prepare_voice(path, directory / 'voice.mp3')
                            else:
                                path = await prepare_video(path, directory / 'video.mp4')
                            return save_media(directory, 'video' if isinstance(content, VideoContent) else 'audio', path)
                return []
    return []


async def run(directory):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    try:
        request = json.loads((directory / 'request.json').read_text(encoding='utf-8'))
        rows = await download(directory, request['text'], search_title=request.get('search_title') is True,
                              cover_url=request.get('cover_url', ''))
    except Exception:
        rows = []
    (directory / 'result.json').write_text(json.dumps(rows), encoding='utf-8')


if __name__ == '__main__':
    asyncio.run(run(Path(sys.argv[1]).resolve()))

"""隔离下载视频／音频；忙碌、失败和无结果均静默，不继承旧插件配置。"""
import asyncio
import json
import os
from pathlib import Path
import signal
import sys
from tempfile import TemporaryDirectory

from .platform import Media, Result
from .link_targets import link_target

WORKER = Path(__file__).with_name('link_worker.py')


def load_result(directory):
    """只接受工作目录内的单个视频／音频文件。"""
    directory = Path(directory).resolve()
    manifest = directory / 'result.json'
    if manifest.stat().st_size > 128 * 1024:
        raise ValueError('解析结果过大')
    rows = json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('解析结果过多')
    if not rows:
        return Result()
    row = rows[0]
    if row['kind'] not in {'video', 'audio'}:
        raise ValueError('非音视频结果')
    path = (directory / row['path']).resolve()
    if not path.is_relative_to(directory) or not path.is_file():
        raise ValueError('解析媒体路径无效')
    from .video_media import MAX_VIDEO_BYTES
    from .voice_audio import MAX_VOICE_BYTES
    maximum = MAX_VIDEO_BYTES if row['kind'] == 'video' else MAX_VOICE_BYTES
    if not 0 < path.stat().st_size <= maximum:
        raise ValueError('解析媒体大小无效')
    return Result(media=(Media(row['kind'], path.read_bytes(), Path(row.get('name') or path.name).name),))


class LinkParser:
    def __init__(self, *, timeout=None):
        self.timeout = timeout
        self.lock = asyncio.Lock()

    async def parse(self, text, *, search_title=False, cover_url=''):
        try:
            return await self._parse(text, search_title=search_title, cover_url=cover_url)
        except Exception:
            return Result()

    async def _parse(self, text, *, search_title, cover_url=''):
        if not search_title and text.strip().removeprefix('/').split(maxsplit=1)[:1] != ['bm']:
            text = link_target(text)
            if text is None:
                return Result()
        if len(text) > 16000 or not isinstance(cover_url, str) or len(cover_url) > 4096 or self.lock.locked():
            return Result()
        async with self.lock:
            with TemporaryDirectory(prefix='sothis-parser-') as directory:
                root = Path(directory)
                (root / 'request.json').write_text(json.dumps({'text': text, 'search_title': search_title, 'cover_url': cover_url if search_title else ''}), encoding='utf-8')
                env = {key: value for key, value in os.environ.items()
                       if key.upper() in {'PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC'}}
                env.update(HOME=directory, USERPROFILE=directory, TEMP=directory, TMP=directory,
                           XDG_CACHE_HOME=directory, XDG_CONFIG_HOME=directory, XDG_DATA_HOME=directory)
                process = await asyncio.create_subprocess_exec(
                    sys.executable, '-I', '-B', str(WORKER), directory,
                    cwd=directory, env=env, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=os.name != 'nt')
                try:
                    from .voice_audio import AUDIO_TIMEOUT
                    from .video_media import VIDEO_TIMEOUT
                    audio = text.strip().removeprefix('/').split(maxsplit=1)[:1] == ['bm']
                    timeout = self.timeout if self.timeout is not None else AUDIO_TIMEOUT if audio else VIDEO_TIMEOUT
                    await asyncio.wait_for(process.wait(), timeout)
                    if process.returncode != 0:
                        return Result()
                    return await asyncio.to_thread(load_result, root)
                finally:
                    if process.returncode is None:
                        if os.name == 'nt':
                            killer = await asyncio.create_subprocess_exec(
                                'taskkill', '/PID', str(process.pid), '/T', '/F',
                                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                            await killer.wait()
                        else:
                            try:
                                os.killpg(process.pid, signal.SIGKILL)
                            except ProcessLookupError:
                                pass
                        await process.wait()

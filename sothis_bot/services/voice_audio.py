"""官方语音完整转码与有界下载；不截断、不变速、不降级为文件。"""
import asyncio
import json
import math
from pathlib import Path

import httpx

from .parser_compat import media_headers

# 低于 QQ 20 MB 语音软限制，避免服务端降级成普通文件。
MAX_VOICE_BYTES = 19_000_000
TARGET_BYTES = 18_000_000
MAX_SOURCE_BYTES = 512 * 1024 * 1024
AUDIO_TIMEOUT = 300
VOICE_SEND_TIMEOUT = 300
BITRATES = (128, 96, 64, 48, 32, 24, 16)


def bitrate_for(duration):
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('音频时长无效')
    for bitrate in BITRATES:
        if duration * bitrate * 1000 / 8 + 65536 <= TARGET_BYTES:
            return bitrate
    raise ValueError('完整音频无法在最低码率下满足大小限制')


async def run_tool(*args, timeout=600):
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout)
        if process.returncode:
            raise ValueError('音频处理失败')
        return output
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def duration_of(path):
    data = await run_tool('ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                          '-show_entries', 'format=duration', '-of', 'json', str(path), timeout=30)
    duration = float(json.loads(data)['format']['duration'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('音频时长无效')
    return duration


async def prepare_voice(source, target):
    source, target = Path(source), Path(target)
    if not 0 < source.stat().st_size <= MAX_SOURCE_BYTES:
        raise ValueError('原音轨大小无效')
    duration = await duration_of(source)
    bitrate = bitrate_for(duration)
    channels, rate = (2, 44100) if bitrate >= 64 else (1, 22050 if bitrate >= 32 else 16000)
    await run_tool('ffmpeg', '-nostdin', '-v', 'error', '-y',
                   '-protocol_whitelist', 'file,pipe', '-i', str(source),
                   '-map', '0:a:0', '-vn', '-sn', '-dn', '-map_metadata', '-1',
                   '-map_chapters', '-1', '-c:a', 'libmp3lame', '-b:a', f'{bitrate}k',
                   '-ac', str(channels), '-ar', str(rate), '-threads', '1', str(target))
    if not 0 < target.stat().st_size <= MAX_VOICE_BYTES:
        raise ValueError('语音文件超限')
    if abs(await duration_of(target) - duration) > 2:
        raise ValueError('转码后时长不完整')
    return target


async def download_source(url, target, *, headers=None, transport=None):
    """只落盘音轨；逐块限制实际大小，不依赖 Content-Length 的正确性。"""
    target = Path(target)
    async with httpx.AsyncClient(follow_redirects=True, timeout=60, transport=transport) as client:
        async with client.stream('GET', url, headers=media_headers(url, headers)) as response:
            response.raise_for_status()
            length = response.headers.get('Content-Length')
            if length and int(length) > MAX_SOURCE_BYTES:
                raise ValueError('原音轨过大')
            size = 0
            with target.open('wb') as output:
                async for chunk in response.aiter_bytes(256 * 1024):
                    size += len(chunk)
                    if size > MAX_SOURCE_BYTES:
                        raise ValueError('原音轨过大')
                    output.write(chunk)
            if not size:
                raise ValueError('原音轨为空')
    return target

"""官方视频完整压缩为 MP4；不截断、不变速、不降级为文件。"""
from contextlib import contextmanager
from fractions import Fraction
import json
import math
from pathlib import Path

from .voice_audio import MAX_SOURCE_BYTES, run_tool

MAX_VIDEO_BYTES = 29_000_000
TARGET_VIDEO_BYTES = 28_000_000
VIDEO_TIMEOUT = 300
VIDEO_SEND_TIMEOUT = 300
MIN_VIDEO_BPS = 48_000
# 按最低画面码率推导源时长上界；有声音时还需预留音轨空间。
MAX_SOURCE_SECONDS = TARGET_VIDEO_BYTES * 8 // MIN_VIDEO_BPS


def encoding_plan(duration, has_audio):
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('视频时长无效')
    budget = int((TARGET_VIDEO_BYTES - 131072) * 8 * .95 / duration)
    audio = (64000 if budget >= 400000 else 32000 if budget >= 180000 else 16000) if has_audio else 0
    video = min(4_000_000, budget - audio)
    if video < MIN_VIDEO_BPS:
        raise ValueError('完整视频无法在最低画质下满足大小限制')
    for threshold, width, height, fps in (
        (2_000_000, 1920, 1080, 30), (900000, 1280, 720, 30),
        (450000, 854, 480, 25), (200000, 640, 360, 20),
        (100000, 426, 240, 15), (0, 256, 144, 10),
    ):
        if video >= threshold:
            return video, audio, width, height, fps


async def probe_video(path):
    raw = await run_tool('ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
        '-show_entries', 'format=duration,format_name:stream=codec_type,codec_name,pix_fmt,width,height,avg_frame_rate',
        '-of', 'json', str(path), timeout=30)
    data = json.loads(raw)
    videos = [s for s in data.get('streams', []) if s.get('codec_type') == 'video']
    if not videos:
        raise ValueError('没有画面流')
    duration = float(data['format']['duration'])
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('视频时长无效')
    audio = next((s for s in data['streams'] if s.get('codec_type') == 'audio'), None)
    return duration, videos[0], audio, data['format'].get('format_name', '')


async def prepare_video(source, target):
    source, target = Path(source), Path(target)
    if not 0 < source.stat().st_size <= MAX_SOURCE_BYTES:
        raise ValueError('源视频大小无效')
    duration, video, audio, container = await probe_video(source)
    compatible = (source.stat().st_size <= MAX_VIDEO_BYTES and 'mp4' in container
                  and video.get('codec_name') == 'h264' and video.get('pix_fmt') == 'yuv420p'
                  and (audio is None or audio.get('codec_name') == 'aac'))
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-protocol_whitelist', 'file,pipe',
            '-i', str(source), '-map', '0:v:0', '-map', '0:a:0?', '-sn', '-dn',
            '-map_metadata', '-1', '-map_chapters', '-1']
    if compatible:
        args += ['-c', 'copy']
    else:
        bitrate, audio_rate, width, height, fps = encoding_plan(duration, audio is not None)
        try:
            source_fps = float(Fraction(video.get('avg_frame_rate', '0/0')))
            if math.isfinite(source_fps) and source_fps > 0:
                fps = min(fps, source_fps)
        except (ValueError, ZeroDivisionError):
            pass
        # 横竖屏都保留比例，不放大低分辨率来源。
        scale = (f"scale='min(iw,if(gte(iw,ih),{width},{height}))':"
                 f"'min(ih,if(gte(iw,ih),{height},{width}))':"
                 'force_original_aspect_ratio=decrease:force_divisible_by=2')
        args += ['-vf', f'{scale},fps={fps}', '-c:v', 'libx264', '-preset', 'veryfast',
                 '-pix_fmt', 'yuv420p', '-b:v', str(bitrate), '-maxrate', str(bitrate),
                 '-bufsize', str(bitrate * 2), '-threads', '2']
        if audio is not None:
            args += ['-c:a', 'aac', '-b:a', str(audio_rate),
                     '-ac', '2' if audio_rate >= 64000 else '1',
                     '-ar', '44100' if audio_rate >= 64000 else '22050']
    await run_tool(*args, '-movflags', '+faststart', str(target), timeout=VIDEO_TIMEOUT)
    if not 0 < target.stat().st_size <= MAX_VIDEO_BYTES:
        raise ValueError('视频文件超限')
    output_duration, output_video, output_audio, _ = await probe_video(target)
    if abs(output_duration - duration) > 2 or output_video.get('codec_name') != 'h264':
        raise ValueError('视频转码不完整')
    if audio is not None and (output_audio is None or output_audio.get('codec_name') != 'aac'):
        raise ValueError('视频音轨丢失')
    return target


def install_download_budget(downloader_type):
    """隔离进程内限制各路流累计实际下载量，含重试；兼容原 HTTP/curl 下载。"""
    consumed = 0

    @contextmanager
    def progress(desc, total=None):
        def update(*, advance):
            nonlocal consumed
            consumed += advance
            if consumed > MAX_SOURCE_BYTES:
                raise ValueError('源媒体下载总量超限')
        yield update

    downloader_type.rich_progress = staticmethod(progress)

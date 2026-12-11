"""视频保留完整画面和声音，在大小预算内只发送一个视频结果。"""
import asyncio
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sothis_bot.services import video_media
from sothis_bot.services.platform import Media, Result
from sothis_bot.qq_official.delivery import ReplyPager
from sothis_bot.qq_official.results import ResultDelivery
from sothis_bot.qq_official.media import NamedFileBot
from test_download_silent import media_transport
from test_qq_alias_choices import messages
from test_qq_preview import event


@pytest.mark.parametrize('duration', [0, -1, float('nan'), float('inf'), 7200])
def test_unfit_video_fails_instead_of_cutting_off_the_tail(duration):
    with pytest.raises(ValueError):
        video_media.encoding_plan(duration, True)


def test_longer_video_reduces_picture_and_audio_bitrates():
    short = video_media.encoding_plan(60, True)
    medium = video_media.encoding_plan(600, True)
    long = video_media.encoding_plan(1800, True)
    assert short[0] > medium[0] > long[0]
    assert short[1] >= medium[1] >= long[1] > 0
    assert short[2] > medium[2] > long[2]
    assert short[4] > medium[4] > long[4]


def source_video(path, *, size='320x180', audio=True, seconds=6, codec='mpeg4'):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('需要部署环境已有的 FFmpeg')
    args = ['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
            f'testsrc2=size={size}:rate=10:duration={seconds}']
    if audio:
        args += ['-f', 'lavfi', '-i', f'sine=frequency=440:duration={seconds}']
    args += ['-c:v', codec, '-pix_fmt', 'yuv420p', '-threads', '2', '-c:a', 'aac', str(path)]
    subprocess.run(args, check=True, timeout=60)


@pytest.mark.parametrize('portrait,audio', [(False, True), (True, True), (False, False)])
def test_video_compression_preserves_duration_aspect_and_audio(tmp_path, monkeypatch, portrait, audio):
    source, target = tmp_path/'source.mp4', tmp_path/'video.mp4'
    source_video(source, size='480x854' if portrait else '854x480', audio=audio)
    monkeypatch.setattr(video_media, 'TARGET_VIDEO_BYTES', 300_000)
    monkeypatch.setattr(video_media, 'MAX_VIDEO_BYTES', 500_000)
    asyncio.run(video_media.prepare_video(source, target))
    duration, stream, sound, _ = asyncio.run(video_media.probe_video(target))
    assert abs(duration - 6) < .2
    assert stream['codec_name'] == 'h264' and stream['pix_fmt'] == 'yuv420p'
    assert (sound is not None) == audio
    if sound: assert sound['codec_name'] == 'aac'
    assert (stream['height'] > stream['width']) == portrait
    assert max(stream['width'], stream['height']) <= 640
    assert abs(stream['width'] / stream['height'] - (480/854 if portrait else 854/480)) < .02
    assert target.stat().st_size <= 500_000
    data = target.read_bytes()
    assert data.index(b'moov') < data.index(b'mdat')


def test_compatible_small_video_is_remuxed_without_reencoding(tmp_path, monkeypatch):
    source, target = tmp_path/'source.mp4', tmp_path/'video.mp4'
    source_video(source, codec='libx264')
    original = video_media.run_tool
    commands = []
    async def traced(*args, **kwargs):
        commands.append(args)
        return await original(*args, **kwargs)
    monkeypatch.setattr(video_media, 'run_tool', traced)
    asyncio.run(video_media.prepare_video(source, target))
    encode = next(c for c in commands if c[0] == 'ffmpeg')
    assert encode[encode.index('-c')+1] == 'copy'
    before = asyncio.run(video_media.probe_video(source))
    after = asyncio.run(video_media.probe_video(target))
    assert abs(before[0] - after[0]) < .1 and before[1] == after[1]


def test_video_download_budget_counts_all_streams_and_retries(monkeypatch):
    monkeypatch.setattr(video_media, 'MAX_SOURCE_BYTES', 10)
    class Downloader: pass
    video_media.install_download_budget(Downloader)
    with Downloader.rich_progress('video', 6) as update:
        update(advance=6)
    with pytest.raises(ValueError), Downloader.rich_progress('audio', 5) as update:
        update(advance=5)


@pytest.mark.parametrize('kind', ['group', 'c2c'])
def test_video_upload_stays_video_and_oversize_is_silent(kind):
    async def run():
        client = media_transport()
        upload = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-video'))
        client.post_group_upload = client.post_c2c_upload = upload
        delivery = ResultDelivery(ReplyPager())
        result = Result(media=(Media('video', b'v' * 6_000_000, 'video.mp4'),))
        await delivery.send_download(NamedFileBot(client), event(kind), result)
        upload.assert_awaited_once()
        assert upload.call_args.kwargs['file_type'] == 2
        assert len(messages(client)) == 1
        result = Result(media=(Media('video', b'v' * (video_media.MAX_VIDEO_BYTES + 1), 'large.mp4'),))
        await delivery.send_download(NamedFileBot(client), event(kind), result)
        assert upload.await_count == 1 and len(messages(client)) == 1
    asyncio.run(run())

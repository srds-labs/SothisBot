"""长音频保留完整内容、只按语音上传，失败绝不降级文件或拆条。"""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from sothis_bot.services import voice_audio
from sothis_bot.services.platform import Media, Result
from sothis_bot.qq_official.delivery import ReplyPager
from sothis_bot.qq_official.media import NamedFileBot
from sothis_bot.qq_official.results import ResultDelivery
from test_download_silent import media_transport
from test_qq_preview import event
from test_qq_alias_choices import messages


@pytest.mark.parametrize('minutes,bitrate', [(5, 128), (30, 64), (60, 32), (120, 16)])
def test_bitrate_adapts_to_long_audio(minutes, bitrate):
    assert voice_audio.bitrate_for(minutes * 60) == bitrate


@pytest.mark.parametrize('duration', [0, -1, float('nan'), float('inf'), 3 * 3600])
def test_invalid_or_unfit_audio_is_rejected_without_truncation(duration):
    with pytest.raises(ValueError):
        voice_audio.bitrate_for(duration)


def test_aac_is_really_converted_to_complete_mp3(tmp_path):
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        pytest.skip('需要部署环境已有的 FFmpeg')
    # 模拟旧插件将 AAC 内容错误命名为 MP3。
    source, target = tmp_path/'source.mp3', tmp_path/'voice.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6',
                    '-c:a', 'aac', '-f', 'mp4', str(source)], check=True)
    asyncio.run(voice_audio.prepare_voice(source, target))
    data = json.loads(subprocess.check_output(['ffprobe', '-v', 'error', '-show_entries',
        'format=duration:stream=codec_name', '-of', 'json', str(target)]))
    assert data['streams'][0]['codec_name'] == 'mp3'
    assert abs(float(data['format']['duration']) - 6) < .2
    assert target.stat().st_size < voice_audio.MAX_VOICE_BYTES


@pytest.mark.parametrize('claimed', [None, '1', '100'])
def test_source_size_is_bounded_even_without_valid_length(tmp_path, monkeypatch, claimed):
    monkeypatch.setattr(voice_audio, 'MAX_SOURCE_BYTES', 10)
    transport = httpx.MockTransport(lambda request: httpx.Response(200,
        headers={'Content-Length': claimed} if claimed else {}, content=b'a' * 20))
    with pytest.raises(ValueError):
        asyncio.run(voice_audio.download_source('https://example.invalid/audio', tmp_path/'source',
                                               transport=transport))


def test_source_download_keeps_cdn_range_header(tmp_path):
    def respond(request):
        assert request.headers['Range'] == 'bytes=0-'
        return httpx.Response(200, content=b'audio')
    target = asyncio.run(voice_audio.download_source('https://cdn.bilivideo.com/audio', tmp_path/'source',
                        transport=httpx.MockTransport(respond)))
    assert target.read_bytes() == b'audio'


@pytest.mark.parametrize('kind', ['c2c', 'group'])
@pytest.mark.parametrize('failure', [False, True])
def test_long_voice_uses_chunk_upload_but_never_file_message(kind, failure):
    async def run():
        client = media_transport()
        upload = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-audio'),
                           side_effect=RuntimeError('duration rejected') if failure else None)
        client.post_c2c_upload = client.post_group_upload = upload
        source = event(kind)
        source.timestamp = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        result = Result(media=(Media('audio', b'a' * 6_000_000, 'long.mp3'),))
        delivery = ResultDelivery(ReplyPager())
        await delivery.send_download(NamedFileBot(client), source, result)
        upload.assert_awaited_once()
        assert upload.call_args.kwargs['file_type'] == 3
        assert upload.call_args.kwargs['file_name'] == 'long.mp3'
        client.post_c2c_files.assert_not_awaited()
        client.post_group_files.assert_not_awaited()
        sent = messages(client)
        assert len(sent) == int(not failure)
        if sent:
            assert sent[0].json['msg_type'] == 7
            assert sent[0].json['media']['file_info'] == 'synthetic-audio'
            assert not sent[0].json.get('content')
        assert not delivery.pending
    asyncio.run(run())


def test_oversize_voice_is_silent_without_server_file_downgrade():
    async def run():
        client = SimpleNamespace(self_id='synthetic-app', send=AsyncMock())
        result = Result(media=(Media('audio', b'a' * (voice_audio.MAX_VOICE_BYTES + 1), 'large.mp3'),))
        await ResultDelivery(ReplyPager()).send_download(client, event(), result)
        client.send.assert_not_awaited()
    asyncio.run(run())


def test_expired_download_is_not_sent_and_normal_reply_window_stays_unchanged():
    async def run():
        client = SimpleNamespace(self_id='synthetic-app', send=AsyncMock())
        source = event('group')
        source.timestamp = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        pager = ReplyPager()
        assert pager.capacity(source, 'group') == 0
        assert pager.capacity(source, 'group', lifetime=3600) > 0
        source.timestamp = (datetime.now(timezone.utc) - timedelta(minutes=61)).isoformat()
        await ResultDelivery(pager).send_download(client, source, Result(media=(Media('audio', b'a', 'a.mp3'),)))
        client.send.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('text,expected_timeout', [('bm BV1Cu4x6jEdA', 300), ('BV1Cu4x6jEdA', 300)])
def test_worker_timeout_is_five_minutes_for_audio_and_video(text, expected_timeout, monkeypatch):
    from sothis_bot.services.link_parser import LinkParser
    calls = []
    async def spawn(*args, **kwargs):
        from pathlib import Path
        root = Path(args[-1])
        (root/'result.json').write_text('[]')
        return SimpleNamespace(returncode=0, wait=AsyncMock(return_value=0))
    async def wait_for(awaitable, timeout):
        calls.append(timeout)
        return await awaitable
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', spawn)
    monkeypatch.setattr(asyncio, 'wait_for', wait_for)
    assert asyncio.run(LinkParser().parse(text)) == Result()
    assert calls == [expected_timeout]


def test_transcode_timeout_stops_child_process(monkeypatch):
    process = SimpleNamespace(returncode=None, communicate=AsyncMock(side_effect=TimeoutError),
                              kill=lambda: setattr(process, 'returncode', -9), wait=AsyncMock())
    monkeypatch.setattr(asyncio, 'create_subprocess_exec', AsyncMock(return_value=process))
    with pytest.raises(TimeoutError):
        asyncio.run(voice_audio.run_tool('ffmpeg', timeout=.01))
    assert process.returncode == -9
    process.wait.assert_awaited_once()

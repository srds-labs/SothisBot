"""官方 QQ 群录像入口与下载、渲染边界，仅用合成事件和模拟传输。"""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import struct
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import nonebot
from nonebot.adapters.qq.models import Dispatch
import pytest

from sothis_bot.qq_official import replay_file, replay_render, replay_video
from sothis_bot.qq_official.business import Queries
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.delivery import ReplyPager
from sothis_bot.qq_official.gateway import SothisQQAdapter
from sothis_bot.qq_official.plugin import register
from sothis_bot.qq_official.results import ResultDelivery
from sothis_bot.services.platform_state import PlatformState
from test_download_silent import media_transport
from test_qq_alias_choices import messages


URL = 'https://grouptalk.c2c.qq.com/asn.com/qqdownloadftnv5?key=synthetic%2Bexample'
YRP = struct.pack('<4s5I8x', b'yrp1', 0x1362, 16, 5, 112, 0) + bytes(112)
FILE = dict(filename='对战.YrP', content_type='file', url=URL, size=len(YRP))
MP4 = b'\x00\x00\x00\x18ftypisom'


def event(kind='GROUP_MESSAGE_CREATE', **updates):
    data = dict(id='message', group_openid='g', content='', attachments=[FILE],
                author=dict(id='m', member_openid='m', user_openid='m', bot=False, member_role='member'),
                timestamp=datetime.now(timezone.utc).isoformat(), message_type=0)
    data.update(updates)
    return SothisQQAdapter.payload_to_event(Dispatch.model_validate(dict(op=0, s=1, t=kind, d=data)))


def test_gateway_and_real_matcher_reply_to_original_group_once(tmp_path, monkeypatch):
    nonebot.logger.remove()
    nonebot.init(driver='~aiohttp', _env_file=[], log_level='ERROR')
    monkeypatch.setenv('SOTHIS_QQ_REPLAY_RENDERER', '/opt/synthetic')
    config = PilotConfig('synthetic-app', 'fake', users=frozenset({'m'}), accept_joined_groups=True)
    queries = Queries(None, state=PlatformState(tmp_path))
    queries.handle = AsyncMock()
    handler = register(config, queries=queries).handlers[0].call
    fetch = AsyncMock(return_value=YRP)
    render = AsyncMock(return_value=MP4)
    monkeypatch.setattr(replay_video, 'download_replay', fetch)
    monkeypatch.setattr(replay_video, 'render_video', render)

    async def run():
        for i, kind in enumerate(('GROUP_MESSAGE_CREATE', 'GROUP_AT_MESSAGE_CREATE')):
            group = f'joined-{i}'
            client = media_transport()
            incoming = event(kind, group_openid=group, content='' if not i else ' <@synthetic-app> 绑定 username')
            assert incoming._sothis_replay == replay_file.ReplayFile(URL, len(YRP))
            await asyncio.gather(handler(client, incoming), handler(client, event(kind, group_openid=group)))
            # 重建 matcher 后仍由独立状态库排重。
            await register(config, queries=queries).handlers[0].call(client, event(kind, group_openid=group))
            sent, = messages(client)
            assert sent.url.path.endswith(f'/groups/{group}/messages')
            assert sent.json['msg_id'] == 'message' and sent.json['msg_seq'] == 1
            assert sent.json['msg_type'] == 7 and not sent.json.get('content')
            uploaded = client.post_group_files.await_args.kwargs
            assert uploaded['file_type'] == 2 and not uploaded['srv_send_msg']
            assert uploaded['group_openid'] == group
            client.post_c2c_files.assert_not_awaited()
        assert fetch.await_count == render.await_count == 2
        render.assert_awaited_with('/opt/synthetic', YRP)
        queries.handle.assert_not_awaited()
        client = media_transport()
        for ignored in (event('C2C_MESSAGE_CREATE'), event(attachments=[dict(FILE, filename='test.txt')]),
                        event(author=dict(id='b', member_openid='b', bot=True, member_role='member')),
                        event(message_type=103, msg_elements=[{'content': '', 'attachments': [FILE]}]),
                        event(timestamp=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat())):
            await handler(client, ignored)
        client.self_id = 'other-app'
        await handler(client, event())
        client.self_id = config.app_id
        private = PilotConfig('synthetic-app', 'fake', groups=frozenset({'private'}))
        await register(private).handlers[0].call(client, event())
        assert not messages(client) and fetch.await_count == 2
    asyncio.run(run())


@pytest.mark.parametrize('changes', [
    dict(attachments=[]), dict(attachments=[FILE, FILE]), dict(attachments=[dict(FILE, group_openid='other')]),
    dict(message_type=101), dict(message_type=102), dict(message_type=103), dict(message_type=3),
    dict(message_scene={'source': 'default', 'ext': ['ref_msg_idx=old']}),
    dict(ark_data={'fields': {'title': 'match.yrp'}}), dict(msg_elements=[{'content': ''}]),
    dict(reply={'content': ''}), dict(message_reference={'message_id': 'old'}),
    dict(attachments=[dict(FILE, content_type='image/jpeg')]),
    dict(attachments=[dict(FILE, file_name='unrelated.pdf')]),
    *[dict(attachments=[dict(FILE, filename=name)]) for name in (
        'input.yrp.exe', 'x.syrp', 'x.yrp\n', '.yrp', '../x.yrp', r'..\x.yrp', 'a:x.yrp', 'a\x00.yrp')],
])
def test_direct_single_file_only(changes):
    assert event(**changes, _sothis_replay=FILE)._sothis_replay is None


@pytest.mark.parametrize('url', [
    'http://grouptalk.c2c.qq.com/file', 'https://grouptalk.c2c.qq.com.evil.invalid/file',
    'https://127.0.0.1/input.yrp', 'https://[::1]/file', 'file:///tmp/test.yrp', 'https://example.invalid/file',
    'https://grouptalk.c2c.qq.com@evil.invalid/file', 'https://a@grouptalk.c2c.qq.com/file',
    'https://grouptalk.c2c.qq.com:444/file', 'https://grouptalk.c2c.qq.com\\@localhost/file',
    URL + '#fragment', URL + '\r\n', URL + ('a' * 8200), None,
])
def test_untrusted_urls_rejected_before_network(url):
    with pytest.raises(ValueError):
        replay_file.download_url(url)
    assert str(replay_file.download_url(URL)) == URL
    assert str(replay_file.download_url('multimedia.nt.qq.com.cn/download?a=1')) == 'https://multimedia.nt.qq.com.cn/download?a=1'


@pytest.mark.parametrize('prefix', ['https://', '//', ''])
def test_group_file_cdn_keeps_signed_path_and_query(prefix):
    path = '/a%2fb/对战 01 G1.yrp?name=对战 01&k=ab+%2B%2F%3D&link=https://example.invalid/x'
    raw = prefix + 'gzc-download.ftn.qq.com' + path
    incoming = event(attachments=[dict(FILE, filename='对战 01 G1.yrp', url=raw)])
    url = replay_file.download_url(incoming._sothis_replay.url)
    assert url.raw_host == 'gzc-download.ftn.qq.com' and url.scheme == 'https' and url.port == 443
    assert url.raw_path_qs == path.replace('对战', '%E5%AF%B9%E6%88%98').replace(' ', '%20')


@pytest.mark.parametrize('authority', [
    'ftn.qq.com', '.ftn.qq.com', 'a.b-download.ftn.qq.com', 'a-download.ftn.qq.com.',
    'a-download.ftn.qq.com.evil.invalid', 'fakeftn.qq.com', 'a-download.ftn.qq.com@localhost',
    'a-download.ftn.qq.com:80', 'a-download.ftn.qq.com:443@evil.invalid', 'a-download.ftn.qq.com:443:',
    'a-download.ftn.qq.com:', 'a-download.ftn.qq.com:0443', 'a-download.ftn.qq.com?x',
    ' a-download.ftn.qq.com', 'a -download.ftn.qq.com', 'a-download.ftn.qq.com%2f', '伪-download.ftn.qq.com',
    'a.ftn.qq.com', '-download.ftn.qq.com', 'a_b-download.ftn.qq.com', 'a'*55 + '-download.ftn.qq.com',
])
def test_group_file_cdn_strict_authority(authority):
    with pytest.raises(replay_file.RejectedFile, match='address'):
        replay_file.download_url('//' + authority + '/file')


def test_group_file_cdn_checks_resolved_addresses():
    async def run():
        resolver = replay_file.QQResolver()
        lookup = AsyncMock(return_value=[{'host': '1.1.1.1'}])
        with patch.object(replay_file.ThreadedResolver, 'resolve', lookup):
            assert await resolver.resolve('njc-download.ftn.qq.com', 443) == lookup.return_value
            for host, port in [('njc-download.ftn.qq.com', 80), ('a-download.ftn.qq.com.evil.invalid', 443)]:
                with pytest.raises(OSError):
                    await resolver.resolve(host, port)
            lookup.assert_awaited_once()
            lookup.return_value.append({'host': '127.0.0.1'})
            with pytest.raises(OSError):
                await resolver.resolve('njc-download.ftn.qq.com', 443)
    asyncio.run(run())


def test_rejected_address_reports_categories_only(capsys):
    bot = SimpleNamespace(send=AsyncMock())
    jobs = replay_video.ReplayVideos(ResultDelivery(ReplyPager()))
    raw = 'https://privatezone-download.ftn.qq.com:8443/秘密 01.yrp?key=synthetic-signature'
    with patch.object(replay_file.aiohttp, 'ClientSession') as client:
        asyncio.run(jobs.reply(bot, event(attachments=[dict(FILE, url=raw)])))
        client.assert_not_called()
    output = capsys.readouterr().out
    assert 'replay_rejected_address_port_https_ftn_other_space_utf8' in output
    assert all(marker not in output for marker in ('privatezone', 'qq.com', '8443', '01.yrp', 'synthetic'))
    assert '下载失败' in bot.send.await_args.args[1]


@pytest.mark.parametrize('blocked', ['10.0.0.1', '127.0.0.1', '169.254.169.254', '224.0.0.1', '::1'])
def test_checked_dns_is_used_by_connector(blocked):
    async def run():
        resolver = replay_file.QQResolver()
        values = [{'host': '1.1.1.1'}, {'host': blocked}]
        with patch.object(replay_file.ThreadedResolver, 'resolve', AsyncMock(return_value=values)) as lookup:
            with pytest.raises(OSError):
                await resolver.resolve('grouptalk.c2c.qq.com', 443)
            lookup.assert_awaited_once()
    asyncio.run(run())


def fetch(blocks, *, status=200, headers=None, length=None, size=None):
    response = MagicMock(status=status, headers=headers or {}, content_length=length)
    response.content.iter_chunked.return_value.__aiter__.return_value = blocks
    session = MagicMock()
    session.__aenter__.return_value = MagicMock()
    session.__aenter__.return_value.get.return_value.__aenter__.return_value = response
    with patch.object(replay_file.aiohttp, 'TCPConnector'), \
            patch.object(replay_file.aiohttp, 'ClientSession', return_value=session) as client:
        data = asyncio.run(replay_file.download_replay(replay_file.ReplayFile(URL, size)))
        assert not client.call_args.kwargs['trust_env'] and not client.call_args.kwargs['auto_decompress']
        assert session.__aenter__.return_value.get.call_args.kwargs['allow_redirects'] is False
        return data


@pytest.mark.parametrize('status, category', [(200, 'encoding'), (302, 'redirect'), (403, '403'), (503, 'other')])
def test_rejected_response_reports_categories_only(status, category):
    with pytest.raises(replay_file.RejectedFile) as exc:
        fetch([], status=status, headers={'Content-Encoding': 'gzip', 'Location': URL})
    assert exc.value.diagnostic == 'response_' + category


def test_bounded_stream_and_header():
    assert fetch([YRP[:20], YRP[20:]], length=len(YRP), size=len(YRP)) == YRP
    extended = b'yrp2' + YRP[4:32] + bytes(48) + YRP[32:]
    assert fetch([extended]) == extended
    packed = YRP[:8] + b'\x11' + YRP[9:32] + b'compressed data' + b'SIDCHAT1'
    assert fetch([packed]) == packed
    for data in (YRP[:32], b'yrp2' + bytes(10), b'html' + YRP[4:], b'yrp1' + bytes(200),
                 YRP[:8] + b'\x12' + YRP[9:], YRP[:16] + b'\xff'*4 + YRP[20:],
                 YRP[:8] + b'\x11' + YRP[9:24] + b'\xff' + YRP[25:]):
        with pytest.raises(ValueError):
            fetch([data])
    for changes in (dict(status=302), dict(status=206), dict(headers={'Content-Encoding': 'gzip'}),
                    dict(size=len(YRP)-1), dict(size=len(YRP)+1), dict(size=True),
                    dict(length=len(YRP)+1), dict(size=replay_file.MAX_REPLAY_BYTES+1)):
        with pytest.raises(ValueError):
            fetch([YRP], **changes)
    with pytest.raises(ValueError):
        fetch([YRP, bytes(replay_file.MAX_REPLAY_BYTES)])


def test_limited_queue_cancel_expiry_and_safe_error(monkeypatch, capsys):
    async def run():
        jobs = replay_video.ReplayVideos(ResultDelivery(ReplyPager()))
        entered, release = asyncio.Event(), asyncio.Event()

        async def pending(*args):
            entered.set()
            await release.wait()
            return MP4

        fetcher = AsyncMock(return_value=YRP)
        monkeypatch.setattr(replay_video, 'download_replay', fetcher)
        monkeypatch.setattr(replay_video, 'render_video', pending)
        bot = SimpleNamespace(send=AsyncMock())
        active = asyncio.create_task(jobs.reply(bot, event()))
        await asyncio.wait_for(entered.wait(), 1)
        queued = asyncio.create_task(jobs.reply(bot, event()))
        await asyncio.sleep(0)
        await jobs.reply(bot, event())
        assert '正忙' in bot.send.await_args.args[1] and jobs.admitted == 2
        active.cancel()
        with pytest.raises(asyncio.CancelledError):
            await active
        release.set()
        await queued
        assert jobs.admitted == 0 and fetcher.await_count == 2
        assert bot.send.await_args.args[1].type == 'file_video'
        await jobs.reply(bot, event(timestamp=(datetime.now(timezone.utc)-timedelta(minutes=59)).isoformat()))
        assert fetcher.await_count == 2 and '过期' in bot.send.await_args.args[1]
        for error, expected in ((RuntimeError(URL), '失败'), (TimeoutError(URL), '超时'),
                                (replay_file.RejectedFile('address'), '下载失败'),
                                (replay_file.RejectedFile('header'), '有效'),
                                (replay_file.RejectedFile('size'), '2 MiB')):
            fetcher.side_effect = error
            await jobs.reply(bot, event())
            text = bot.send.await_args.args[1]
            assert expected in text and URL not in text and FILE['filename'] not in text
            assert jobs.admitted == 0
    asyncio.run(run())
    output = capsys.readouterr().out
    assert 'synthetic%2Bexample' not in output and 'replay_rejected_address' in output


def test_large_reply_keeps_named_video_and_does_not_fall_back(monkeypatch):
    from nonebot.adapters.qq import Bot
    from sothis_bot.qq_official.media import NamedFileBot

    async def run():
        jobs = replay_video.ReplayVideos(ResultDelivery(ReplyPager()))
        data = MP4 + bytes(4_000_000)
        monkeypatch.setattr(jobs, 'convert', AsyncMock(return_value=data))
        client = media_transport()
        client._prepare_message = Bot._prepare_message
        client._extract_send_message = Bot._extract_send_message
        client.post_group_upload = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-video'))
        client.post_group_messages = AsyncMock()
        source = event()
        await jobs.reply(NamedFileBot(client), source)
        uploaded = client.post_group_upload.await_args.kwargs
        assert uploaded['file_type'] == 2 and uploaded['file_name'] == 'replay.mp4'
        assert not uploaded['srv_send_msg'] and uploaded['group_openid'] == 'g'
        assert client.post_group_messages.await_args.kwargs['msg_id'] == source.id
        client.post_group_files.assert_not_awaited()
        client.post_group_upload.side_effect = RuntimeError('synthetic')
        await jobs.reply(NamedFileBot(client), event(id='failed'))
        assert client.post_group_upload.await_count == 2
        assert client.post_group_messages.await_count == 2
        assert client.post_group_messages.await_args.kwargs['msg_id'] == 'failed'
        assert '发送未确认' in client.post_group_messages.await_args.kwargs['content']
        client.post_group_files.assert_not_awaited()
        client.post_c2c_files.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != 'linux', reason='生产渲染进程与 FFmpeg 在 Linux 验证')
def test_real_worker_converts_complete_video_without_inheriting_secrets(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', 'synthetic')
    monkeypatch.setenv('SOTHIS_QQ_APP_SECRET', 'synthetic')
    renderer = tmp_path / 'mock-renderer'
    renderer.write_text('''#!/bin/sh
set -eu
test "$1" = --input && test "$2" = "$PWD/input.yrp" && test -f "$2" || exit 1
test "$3" = --output && test "$4" = "$PWD/video.mp4" && test ! -e "$4" || exit 1
test "$#" = 6 && test "$5" = --speed && test "$6" = 1.5 || exit 1
test "$HOME" = "$PWD" && ! printenv CREDENTIALS_DIRECTORY && ! printenv SOTHIS_QQ_APP_SECRET || exit 1
exec ffmpeg -nostdin -v error -f lavfi -i color=s=160x90:d=1 -f lavfi -i anullsrc=r=44100:cl=stereo -t 1 -c:v libx264 -pix_fmt yuv420p -c:a aac "$4"
''')
    renderer.chmod(0o700)
    video = asyncio.run(replay_render.render_video(str(renderer), YRP))
    assert video[4:8] == b'ftyp' and not list(tmp_path.glob('sothis-replay-*'))
    renderer.write_text('#!/bin/sh\nexit 2\n')
    with pytest.raises(RuntimeError):
        asyncio.run(replay_render.render_video(str(renderer), YRP))
    assert not list(tmp_path.glob('sothis-replay-*'))


@pytest.mark.skipif(sys.platform != 'linux', reason='进程组只在 Linux 使用')
def test_timeout_kills_descendants_and_rejects_linked_output(tmp_path):
    with pytest.raises(TimeoutError):
        asyncio.run(replay_render.run_isolated(
            tmp_path, '/bin/sh', '-c', '(sleep 0.4; touch leaked) & wait', timeout=0.1))
    asyncio.run(asyncio.sleep(0.5))
    assert not (tmp_path / 'leaked').exists()
    target = tmp_path / 'original'
    target.write_bytes(MP4)
    link = tmp_path / 'link'
    link.symlink_to(target)
    with pytest.raises(ValueError):
        replay_render.check_video(link, 100)
    os.link(target, tmp_path / 'other')
    with pytest.raises(ValueError):
        replay_render.check_video(target, 100)


@pytest.mark.skipif(sys.platform != 'linux', reason='进程组只在 Linux 使用')
def test_cancel_gives_renderer_time_to_release_its_worker(tmp_path):
    async def run():
        script = "trap 'touch cleaned; exit 0' TERM; touch ready; while :; do sleep 1; done"
        task = asyncio.create_task(replay_render.run_isolated(
            tmp_path, '/bin/sh', '-c', script, timeout=8))
        for _ in range(100):
            if (tmp_path / 'ready').exists():
                break
            await asyncio.sleep(.02)
        assert (tmp_path / 'ready').exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert (tmp_path / 'cleaned').exists()
    asyncio.run(run())

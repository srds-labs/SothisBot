"""历史 Markdown 图文整条发送，真实 SDK 序列化、模拟官方传输。"""
import asyncio
import hashlib
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from nonebot.adapters.qq import Bot
from nonebot.drivers import Response

from test_qq_preview import bot, event, NOW
from sothis_bot.qq_official.delivery import ReplyPager
from sothis_bot.qq_official.media import NamedFileBot
from sothis_bot.qq_official.output_templates import Output
from sothis_bot.qq_official.results import ResultDelivery
from sothis_bot.services.platform import Result


def picture():
    data = BytesIO()
    Image.new('RGB', (8, 4), 'white').save(data, format='PNG')
    return data.getvalue()


def transport(*, fail=None, foreign=False):
    client = bot()
    client._extract_qq_media = Bot._extract_qq_media
    client.send_to_group = lambda **kwargs: Bot.send_to_group(client, **kwargs)
    client.post_group_messages = lambda **kwargs: Bot.post_group_messages(client, **kwargs)
    client.adapter.request = AsyncMock(return_value=Response(200,
        headers={'ETag': '"' + hashlib.md5(picture()).hexdigest() + '"'}))
    state = {}

    async def request(req):
        path = req.url.path
        if path.endswith('/prepare'):
            state['filename'] = req.json['file_name']
            return {'upload_id': 'test-upload', 'presigned_url': 'https://test.cos.ap-guangzhou.myqcloud.com/test'}
        if path.endswith('/complete'):
            return {'image_id': 'test-image', 'url': 'qqbot-media://image/v1/test-token'}
        if path.endswith('/messages'):
            if fail:
                raise fail
            return {'id': 'test-reply', 'timestamp': NOW.isoformat()}
        if path.endswith('/media-images'):
            return {'images': [{'image_id': 'test-image', 'file_name': 'existing.png' if foreign else state['filename']}], 'next_cursor': ''}
        if path.endswith('/delete'):
            return {}
        raise AssertionError(path)

    client._request = AsyncMock(side_effect=request)
    return client


@pytest.mark.parametrize('kind', ['c2c', 'group', 'group-no-at'])
def test_history_markdown_and_chart_are_one_verified_message(kind):
    async def run():
        client = transport()
        source = event('group' if kind == 'group-no-at' else kind)
        if kind == 'group-no-at':
            from nonebot.adapters.qq.event import GroupMessageCreateEvent
            source = GroupMessageCreateEvent.model_validate(source.model_dump())
        text = '# 我的历史\n**胜率：75%**\n自定义顺序不改'
        delivery = ResultDelivery(ReplyPager())
        await delivery.send(NamedFileBot(client), source, Result(
            Output(text, 'history.mycard_reports_body_2fe0148e', 'markdown'), (picture(),)))
        requests = [c.args[0] for c in client._request.call_args_list]
        messages = [r for r in requests if r.url.path.endswith('/messages')]
        assert len(messages) == 1
        payload = messages[0].json
        assert payload['msg_type'] == 2 and payload['msg_id'] == source.id and payload['msg_seq'] == 1
        assert ('/groups/' if kind.startswith('group') else '/users/') in messages[0].url.path
        assert payload['markdown'] == {'content': text + '\n\n![历史曲线 #8px #4px](qqbot-media://image/v1/test-token)',
                                       'force_verify_image_resource': True}
        assert not payload.get('media') and not payload.get('content')
        upload = client.adapter.request.call_args.args[0]
        assert dict(upload.headers) == {'Content-Type': 'image/png'}
        assert upload.content == picture()
        assert requests[-1].method == 'DELETE'
        assert not delivery.pending
    asyncio.run(run())


@pytest.mark.parametrize('kind,command', [('c2c', '胜率查询'), ('group', '胜率统计')])
def test_winrate_uses_history_layout_and_sends_one_message(kind, command, monkeypatch, tmp_path):
    from test_qq_migration import request
    from sothis_bot.qq_official import output_templates
    from sothis_bot.qq_official.business import Queries
    from sothis_bot.services import mycard, mycard_charts

    monkeypatch.setattr(output_templates, 'HOME', tmp_path)
    player = 'test_player'
    # 开局北京时间归月，跳过没有对局的月份和 PT 未变的对局。
    records = [
        {'winner': player, 'start_time': '2026-02-28T17:00:00Z'},
        {'winner': 'other', 'start_time': '2025-12-02T00:00:00Z'},
        {'winner': player, 'start_time': '2026-01-02T00:00:00Z',
         'usernamea': player, 'pta': 1000, 'pta_ex': 1000},
        {'winner': 'other', 'start_time': '2025-12-01T00:00:00Z'},
        {'winner': player, 'start_time': '2025-12-03T00:00:00Z'},
    ]
    monkeypatch.setattr(mycard, 'fetch_player_history', AsyncMock(return_value=records))
    charts = []
    save = mycard_charts._png

    def capture(axes):
        charts.append(axes)
        return save(axes)

    monkeypatch.setattr(mycard_charts, '_png', capture)

    async def run():
        result = await Queries(None).handle(request(f'{command} {player}', kind), command, player)
        assert result.text == '## test\\_player\n总场次：4\n总胜率：50.00%\n有对局的月份：2个'
        assert result.text.mode == 'markdown'
        axes, = charts
        assert [text.get_text() for text in axes.figure.texts] == [
            '胜率走势', '2 个月 · 4 场', '50.00%', '总胜率']
        assert [tick.get_text() for tick in axes.get_xticklabels()] == ['25/12', '26/03']
        baseline, trend = axes.lines
        assert baseline.is_dashed() and list(baseline.get_ydata()) == [50, 50]
        assert list(trend.get_ydata()) == pytest.approx([100 / 3, 100])
        assert not axes.patches and not axes.texts
        dots, = axes.collections
        assert dots.get_sizes()[0] > dots.get_sizes()[1] > 0
        image, = result.images
        with Image.open(BytesIO(image)) as chart:
            assert chart.size == (800, 450) and chart.format == 'PNG'
            chart.verify()
        client = transport()
        client.adapter.request.return_value = Response(200, headers={'ETag': hashlib.md5(image).hexdigest()})
        await ResultDelivery(ReplyPager()).send(NamedFileBot(client), event(kind), result)
        message, = [c.args[0].json for c in client._request.call_args_list if c.args[0].url.path.endswith('/messages')]
        assert message['msg_type'] == 2
        assert message['markdown']['content'] == result.text + '\n\n![历史曲线 #800px #450px](qqbot-media://image/v1/test-token)'
        assert client.adapter.request.call_args.args[0].content == image

    asyncio.run(run())


def test_short_months_keep_one_continuous_line_and_fill_without_changing_totals(monkeypatch, tmp_path):
    from test_qq_migration import request
    from sothis_bot.qq_official import output_templates
    from sothis_bot.qq_official.business import Queries
    from sothis_bot.services import mycard, mycard_charts

    monkeypatch.setattr(output_templates, 'HOME', tmp_path)
    months = [(10, 20), (6, 10), (1, 1), (0, 9), (5, 10), (10, 20)]
    records = [{'winner': 'demo' if j < wins else 'other', 'start_time': f'2026-{i:02}-01T01:00:00Z'}
               for i, (wins, count) in enumerate(months, 1) for j in range(count)]
    # 第 4 月另有一场 PT 未变，不计入统计。
    records.append(dict(records[31], usernamea='demo', pta=1000, pta_ex=1000))
    monkeypatch.setattr(mycard, 'fetch_player_history', AsyncMock(return_value=records[::-1]))
    monkeypatch.setattr(mycard_charts, '_png', lambda axes: axes)
    result = asyncio.run(Queries(None).handle(request('胜率查询 demo'), '胜率查询', 'demo'))
    assert result.text == '## demo\n总场次：70\n总胜率：45.71%\n有对局的月份：6个'
    axes, = result.images
    assert [t.get_text() for t in axes.figure.texts] == [
        '胜率走势', '6 个月 · 70 场', '45.71%', '总胜率']
    assert axes.figure.canvas.get_width_height() == (800, 450)
    baseline, trend = axes.lines
    assert baseline.is_dashed() and list(baseline.get_ydata()) == pytest.approx([32 / 70 * 100] * 2)
    assert list(trend.get_xdata()) == list(range(6))
    assert list(trend.get_ydata()) == [50, 60, 100, 0, 50, 50]
    assert [list(image.get_extent()[:2]) for image in axes.images] == [[0, 5]]
    assert axes.get_ylim()[0] < 0 < 100 < axes.get_ylim()[1]
    assert not axes.patches and not axes.texts
    dots, = axes.collections
    assert list(dots.get_offsets()[:, 0]) == list(range(6))
    assert dots.get_sizes()[0] > dots.get_sizes()[1] > dots.get_sizes()[3] > dots.get_sizes()[2] > 0


def test_small_months_at_both_ends_are_connected(monkeypatch):
    from sothis_bot.services import mycard_charts
    monkeypatch.setattr(mycard_charts, '_png', lambda axes: axes)
    months = [f'2026-{i:02}' for i in range(1, 7)]
    axes = mycard_charts.draw_winrate_chart(months, [0, 0, 100, 0, 0, 0], 40, [3, 3, 10, 3, 3, 3])
    assert axes.get_ylim()[0] < 0 < 100 < axes.get_ylim()[1]
    assert len(axes.figure.texts) == 4
    assert list(axes.lines[-1].get_ydata()) == [0, 0, 100, 0, 0, 0]
    assert len(axes.images) == 1
    dots, = axes.collections
    assert dots.get_offsets().tolist() == [[0, 0], [1, 0], [2, 100], [3, 0], [4, 0], [5, 0]]


def test_winrate_old_default_upgrades_but_keeps_custom_wording_and_plain_mode(tmp_path, monkeypatch):
    from sothis_bot.qq_official import output_templates as templates

    monkeypatch.setattr(templates, 'HOME', tmp_path)
    key = 'winrate.mycard_reports_93c4a902'
    root = 'winrate.mycard_reports_body_2fe0148e'
    old = templates.default(key)
    old['template'] = templates.SCHEMA['states'][key]['plain_template']
    assert templates.upgrade_spec(key, old) == templates.default(key)
    custom = {**old, 'template': '选手 {user_id} · {overall_rate}%'}
    assert templates.upgrade_spec(key, custom) == custom
    with templates.draft(root, {**templates.default(root), 'mode': 'text'}):
        values = templates.SCHEMA['states'][key]['samples']
        assert templates.present(key, values) == old['template'].format_map(values)


@pytest.mark.parametrize('rates', [[0], [100], [50, 50], [0, 100, 40] * 24])
def test_winrate_ticks_stay_readable_for_sparse_and_long_histories(rates, monkeypatch):
    from sothis_bot.services import mycard_charts
    months = [f'{2020 + i // 12}-{i % 12 + 1:02}' for i in range(len(rates))]
    monkeypatch.setattr(mycard_charts, '_png', lambda axes: axes)
    axes = mycard_charts.draw_winrate_chart(months, rates, sum(rates) / len(rates), [10] * len(rates))
    dots, = axes.collections
    assert len(dots.get_offsets()) == len(rates)
    assert len(set(dots.get_sizes())) == 1
    assert len(axes.get_xticks()) <= 5
    assert axes.get_xticks()[0] == 0 and axes.get_xticks()[-1] == len(rates) - 1
    assert all(0 <= tick <= 100 for tick in axes.get_yticks() if axes.get_ylim()[0] <= tick <= axes.get_ylim()[1])
    assert list(axes.lines[-1].get_ydata()) == rates


@pytest.mark.parametrize('records', [None, [], [{'usernamea': 'demo', 'pta': 1000, 'pta_ex': 1000}]])
def test_winrate_without_effective_matches_has_no_chart(records, monkeypatch, tmp_path):
    from sothis_bot.qq_official import output_templates
    from sothis_bot.services import mycard, mycard_reports
    monkeypatch.setattr(output_templates, 'HOME', tmp_path)
    monkeypatch.setattr(mycard, 'fetch_player_history', AsyncMock(return_value=records))
    result = asyncio.run(output_templates.render_outputs(mycard_reports.winrate_report)('demo'))
    assert result.text and not result.images
    if records:
        assert '总场次：0' in result.text and '总胜率：0.00%' in result.text


def test_rejected_combined_message_stays_pending_without_split_or_plain_downgrade():
    from nonebot.adapters.qq.exception import ActionFailed
    import json
    async def run():
        error = ActionFailed(Response(403, content=json.dumps({'code': 40034141, 'message': 'sensitive-error'})))
        client = transport()
        original = client._request.side_effect
        failed = False
        async def request(req):
            nonlocal failed
            if req.url.path.endswith('/messages') and req.json['msg_type'] == 2 and not failed:
                failed = True
                raise error
            return await original(req)
        client._request.side_effect = request
        delivery = ResultDelivery(ReplyPager())
        await delivery.send(NamedFileBot(client), event(), Result(
            Output('# 历史', 'history.mycard_reports_body_2fe0148e', 'markdown'), (picture(),)))
        messages = [c.args[0].json for c in client._request.call_args_list if c.args[0].url.path.endswith('/messages')]
        assert [m['msg_type'] for m in messages] == [2, 0]
        assert '图文未能完成发送' in messages[1]['content']
        assert '40034141' not in messages[1]['content'] and 'sensitive-error' not in messages[1]['content']
        assert '平台拒绝' in messages[1]['content']
        assert delivery.pending
        source = event(); source.id = 'continue'
        await delivery.send(NamedFileBot(client), source)
        assert not delivery.pending
    asyncio.run(run())


@pytest.mark.parametrize('problem', ['bad-etag', 'unsupported-url', 'quota'])
def test_upload_failure_does_not_send_partial_history(problem):
    async def run():
        client = transport()
        original = client._request.side_effect
        async def request(req):
            result = await original(req)
            if req.url.path.endswith('/prepare'):
                if problem == 'unsupported-url':
                    result['presigned_url'] = 'https://localhost/private'
                elif problem == 'quota':
                    from nonebot.adapters.qq.exception import ActionFailed
                    raise ActionFailed(Response(400, content='{"code":40035007,"message":"secret"}'))
            return result
        client._request.side_effect = request
        if problem == 'bad-etag':
            client.adapter.request.return_value = Response(200, headers={'ETag': 'wrong'})
        delivery = ResultDelivery(ReplyPager())
        await delivery.send(NamedFileBot(client), event(), Result(
            Output('# 历史', 'history.mycard_reports_body_2fe0148e', 'markdown'), (picture(),)))
        messages = [c.args[0].json for c in client._request.call_args_list if c.args[0].url.path.endswith('/messages')]
        assert len(messages) == 1 and messages[0]['msg_type'] == 0
        assert '图文未能完成发送' in messages[0]['content'] and delivery.pending
        if problem == 'unsupported-url':
            client.adapter.request.assert_not_called()
    asyncio.run(run())


def test_cleanup_never_deletes_preexisting_material():
    async def run():
        client = transport(foreign=True)
        await ResultDelivery(ReplyPager()).send(NamedFileBot(client), event(), Result(
            Output('# 历史', 'history.mycard_reports_body_2fe0148e', 'markdown'), (picture(),)))
        assert not any(c.args[0].method == 'DELETE' for c in client._request.call_args_list)
    asyncio.run(run())


def test_ambiguous_send_retains_material_and_does_not_retry_automatically():
    async def run():
        client = transport()
        original = client._request.side_effect
        async def request(req):
            if req.url.path.endswith('/messages') and req.json['msg_type'] == 2:
                raise TimeoutError('sensitive-url')
            return await original(req)
        client._request.side_effect = request
        delivery = ResultDelivery(ReplyPager())
        await delivery.send(NamedFileBot(client), event(), Result(
            Output('# 历史', 'history.mycard_reports_body_2fe0148e', 'markdown'), (picture(),)))
        calls = [c.args[0] for c in client._request.call_args_list]
        assert sum(r.json.get('msg_type') == 2 for r in calls if isinstance(r.json, dict)) == 1
        assert not any(r.method == 'DELETE' for r in calls)
        assert '发送结果未确认' in calls[-1].json['content']
        assert 'sensitive-url' not in calls[-1].json['content'] and delivery.pending
    asyncio.run(run())

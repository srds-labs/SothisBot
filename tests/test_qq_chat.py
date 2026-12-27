"""聊天群范围、试聊、用量和记忆。全部使用合成的凭据与消息。"""
import asyncio
from datetime import timedelta
import hashlib
from io import BytesIO
import json
import time
from unittest.mock import AsyncMock

import httpx
from PIL import Image
import pytest

from sothis_bot.qq_official import chat, plugin
from sothis_bot.qq_official.chat_openai import ChatReply, ChatError
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.services.help_menu import render_help_image
from test_qq_migration import event, request, bot


def make_service(home, **overrides):
    profile = dict(project='proj_synthetic', valid_until=(chat._today() + timedelta(days=1)).isoformat(),
                   pair_digest=hashlib.sha256(b'fakePair123').hexdigest(), pair_expires=time.time() + 600)
    config = home / '.config/sothis-qq'
    config.mkdir(parents=True, exist_ok=True)
    (config / 'chat.json').write_text(json.dumps(profile | overrides))
    (home / 'sothis-qq-openai').write_text('synthetic')
    return chat.load_chat(home, home, 'app')


def msg(text, user='owner', group='group-x'):
    return request(text, 'group_at', user=user, group=group)


@pytest.fixture
def service(tmp_path):
    chat_service = make_service(tmp_path)
    assert asyncio.run(chat_service.pair(msg('配对聊天 fakePair123')))
    chat_service.client.reply = AsyncMock(return_value=ChatReply('答复', 100, 20))
    return chat_service


def test_one_time_pair_and_restart(tmp_path):
    assert chat.load_chat(tmp_path, tmp_path, 'app') is None
    expired = make_service(tmp_path, pair_expires=time.time() - 1)
    assert asyncio.run(expired.pair(msg('配对聊天 fakePair123'))) is None
    instance = make_service(tmp_path)
    assert not instance.accepts(msg('你好'))
    assert asyncio.run(instance.pair(msg('配对聊天 wrongCode'))) is None
    assert asyncio.run(instance.pair(request('配对聊天 fakePair123'))) is None
    assert asyncio.run(instance.pair(msg('配对聊天 fakePair123')))
    assert 'group-x' not in instance.path.read_text()
    assert 'fakePair' not in instance.path.read_text()
    resumed = chat.load_chat(tmp_path, tmp_path, 'app')
    assert resumed.accepts(msg('hello', 'friend'))
    assert not resumed.accepts(request('hello'))
    assert not resumed.accepts(msg('hello', group='elsewhere'))
    assert not asyncio.run(resumed.pair(msg('配对聊天 fakePair123', group='elsewhere')))
    assert not chat.load_chat(tmp_path, tmp_path, 'other').accepts(msg('hello'))
    assert not make_service(tmp_path, pair_expires=time.time() + 50).accepts(msg('hello'))


@pytest.mark.parametrize('overrides', [
    dict(project='secret-value'), dict(pair_digest='invalid'), dict(pair_expires=float('nan')),
    dict(valid_until='no'), dict(unexpected=True), dict(pair_expires=time.time()+9999),
])
def test_bad_config_only_disables_chat(tmp_path, overrides, capsys):
    assert make_service(tmp_path, **overrides) is None
    assert 'secret-value' not in capsys.readouterr().out


def test_continuous_requires_explicit_mai_profile_and_survives_restart(tmp_path):
    assert make_service(tmp_path, valid_until='continuous') is None
    mai = dict(pair_digest='0' * 64, pair_expires=0)
    for invalid in (None, '', '9999-12-31', 'forever'):
        assert make_service(tmp_path, valid_until=invalid, **mai) is None
    assert make_service(tmp_path, valid_until='continuous', pair_digest='0' * 64) is None
    service = make_service(tmp_path, valid_until='continuous', **mai)
    assert service.maimai and service.valid_until == chat.date.max
    restarted = chat.load_chat(tmp_path, tmp_path, 'app')
    assert restarted.maimai and chat._verified(restarted.valid_until)
    assert restarted.budget.limits == {'large': 225_000, 'small': 2_250_000}
    expired = make_service(tmp_path, valid_until='2020-01-01', **mai)
    assert expired.maimai and not chat._verified(expired.valid_until)


def test_new_group_members_chat_without_enrollment_and_clear_only_self(service):
    async def run():
        ask = service.handle
        assert await ask(msg('甲同学的内容')) == '答复'
        assert await ask(msg('乙同学的内容', 'friend')) == '答复'
        calls = service.client.reply.await_args_list
        assert [m['role'] for m in calls[1].args[1]] == ['developer', 'user']
        assert '甲同学' not in str(calls[1])
        assert 'group-x' not in str(calls)
        assert await ask(msg('深度分析 为什么')) == '答复'
        assert calls[-1].args[0] == chat.ASTRA
        assert [m['content'] for m in calls[-1].args[1][1:]] == ['甲同学的内容', '答复', '为什么']
        assert '清空' in await ask(msg('清空对话'))
        assert '本机估算' in await ask(msg('聊天额度'))
        assert service.client.reply.await_count == 3
        assert await ask(msg('轻聊 继续说')) == '答复'
        assert calls[-1].args[0] == chat.MINI and len(calls[-1].args[1]) == 2
        assert await ask(msg('上一条', 'friend')) == '答复'
        assert '乙同学' in str(calls[-1]) and '甲同学' not in str(calls[-1])
    asyncio.run(run())


def test_memory_lifetime_and_round_limit(service, monkeypatch):
    async def run():
        for i in range(8):
            await service.handle(msg(f'第{i}句'))
        messages = service.client.reply.await_args.args[1]
        assert len(messages) == 14 and messages[1]['content'] == '第1句'
        monkeypatch.setattr(chat, '_TTL', 0)
        await service.handle(msg('临时上下文'))
        await asyncio.sleep(0.01)
        assert not service.history
    asyncio.run(run())


def test_no_call_for_disabled_or_unavailable_inputs(service):
    async def run():
        for invalid in [msg('你好', group='other'), msg('配对聊天 abc'), msg('/other'), request('hello')]:
            assert await service.handle(invalid) is None
        for invalid in ['深度分析', '轻聊', '卡' * 2001]:
            assert await service.handle(msg(invalid))
        service.valid_until = chat._today() - timedelta(days=1)
        assert '暂停' in await service.handle(msg('你好'))
        service.client.reply.assert_not_awaited()
    asyncio.run(run())


def test_only_switch_models_prior_to_call(service):
    async def run():
        service.budget.limits['large'] = 0
        assert '不足' in await service.handle(msg('深度分析 请看'))
        service.client.reply.assert_not_awaited()
        assert await service.handle(msg('你好')) == '答复'
        assert service.client.reply.await_args.args[0] == chat.MINI
        service.budget.limits['small'] = 0
        assert '不足' in await service.handle(msg('你好'))
        service.client.reply.assert_awaited_once()
    asyncio.run(run())


def test_unknown_call_stays_reserved_without_retry_or_memory(service):
    service.client.reply.side_effect = ChatError()
    before = service.budget.summary()
    assert '暂时不可用' in asyncio.run(service.handle(msg('hello')))
    assert not service.history and before != service.budget.summary()
    service.client.reply.assert_awaited_once()


def test_incomplete_answer_settles_usage_without_showing_partial_text(service):
    service.client.reply.side_effect = ChatError((120, 300, 10))
    assert '暂时不可用' in asyncio.run(service.handle(msg('hello')))
    assert '224,580' in service.budget.summary()
    assert not service.history


def test_expiring_confirmation_blocks_even_after_reservation(service, monkeypatch):
    checks = iter([True, False])
    monkeypatch.setattr(chat, '_verified', lambda _: next(checks))
    assert '暂停' in asyncio.run(service.handle(msg('hello')))
    service.client.reply.assert_not_awaited()


def test_scoped_help_image():
    with Image.open(BytesIO(render_help_image(chat=True))) as image:
        assert image.size == (1200, 1438)
        image.verify()
    assert render_help_image() != render_help_image(chat=True)


def test_synthetic_group_through_sdk_to_http_and_back(tmp_path):
    instance = make_service(tmp_path)
    bodies = []

    def answer(req):
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={'status': 'completed',
            'usage': {'input_tokens': 45, 'output_tokens': 12},
            'output': [{'type': 'message', 'role': 'assistant', 'status': 'completed',
                        'content': [{'type': 'output_text', 'text': '一起聊聊吧。'}]}]})

    async def run():
        instance.client = chat.OpenAIChat('synthetic', 'proj_synthetic', transport=httpx.MockTransport(answer))
        config = PilotConfig('app', 'synthetic', users=frozenset({'owner'}), accept_joined_groups=True)
        handler = plugin.register(config, chat=instance).handlers[0].call
        client = bot()
        for i, (user, text) in enumerate([('owner', '配对聊天 fakePair123'), ('owner', 'ping'),
                                          ('owner', '今天卡手了'), ('friend', '你好呀')]):
            await handler(client, event('group_at', user=user, text=text, id=str(i)))
        assert len(bodies) == 2
        assert all(b['model'] == chat.SOL and len(b['input']) == 2 for b in bodies)
        assert [b['input'][1]['content'] for b in bodies] == ['今天卡手了', '你好呀']
        assert client.send_to_group.await_count == 4
        assert str(client.send_to_group.await_args.kwargs['message']) == '一起聊聊吧。'
    asyncio.run(run())

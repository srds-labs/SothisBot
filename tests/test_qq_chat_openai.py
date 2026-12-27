"""只使用合成凭据和 MockTransport，不访问外部模型。"""
import asyncio
import json

import httpx
import pytest

from sothis_bot.qq_official import chat_openai as chat


MESSAGES = [
    {'role': 'developer', 'content': '简明回答'},
    {'role': 'user', 'content': '今天打牌吗？'},
    {'role': 'assistant', 'content': '好。'},
    {'role': 'user', 'content': '那明天呢？'},
]


def response_data():
    return {
        'status': 'completed',
        'usage': {'input_tokens': 100, 'output_tokens': 40, 'total_tokens': 140,
                  'input_tokens_details': {'cached_tokens': 15},
                  'output_tokens_details': {'reasoning_tokens': 20}},
        'output': [
            {'type': 'reasoning', 'summary': [{'text': '内部摘要'}]},
            {'type': 'message', 'phase': 'commentary', 'role': 'assistant', 'status': 'completed',
             'content': [{'type': 'output_text', 'text': '处理中'}]},
            {'type': 'message', 'role': 'assistant', 'status': 'completed',
             'content': [{'type': 'output_text', 'text': ' 明天'}, {'type': 'output_text', 'text': '也行！ '}]},
        ],
    }


def ask(handler, model='gpt-6.1-sol', messages=MESSAGES, bound=256):
    client = chat.OpenAIChat('synthetic-test', 'proj_test', transport=httpx.MockTransport(handler))
    return asyncio.run(client.reply(model, messages, bound))


@pytest.mark.parametrize('model,effort', [
    ('gpt-6.1-sol', 'low'), ('gpt-6-astra', 'medium'), ('gpt-5.4-mini-2026-03-17', 'none'),
])
def test_exact_request_and_only_final_answer(model, effort):
    sent = []

    def respond(request):
        sent.append(request)
        return httpx.Response(200, json=response_data())

    reply = ask(respond, model)
    assert reply == chat.ChatReply('明天也行！', 100, 40, 15)
    assert reply.text not in repr(reply)
    request, = sent
    assert request.method == 'POST' and str(request.url) == 'https://api.openai.com/v1/responses'
    assert request.headers['authorization'] == 'Bearer synthetic-test'
    assert request.headers['openai-project'] == 'proj_test'
    assert json.loads(request.content) == {
        'model': model, 'input': MESSAGES, 'reasoning': {'effort': effort},
        'max_output_tokens': 256, 'service_tier': 'default',
        'store': False, 'background': False, 'stream': False, 'tools': [], 'tool_choice': 'none',
    }


@pytest.mark.parametrize('patch', [
    {'status': 'incomplete'}, {'error': {'message': '敏感文本'}}, {'output': []},
    {'output': [{'type': 'function_call'}]}, {'usage': None},
    {'usage': {'input_tokens': True, 'output_tokens': 7}},
    {'usage': {'input_tokens': 15, 'output_tokens': 257}},
    {'usage': {'input_tokens': 15, 'output_tokens': 8, 'total_tokens': 1}},
    {'usage': {'input_tokens': 10, 'output_tokens': 1, 'input_tokens_details': {'cached_tokens': 11}}},
])
def test_invalid_output_or_usage_never_becomes_a_reply(patch):
    with pytest.raises(chat.ChatError):
        ask(lambda _: httpx.Response(200, json=response_data() | patch))


def test_incomplete_response_keeps_only_validated_usage():
    with pytest.raises(chat.ChatError) as failure:
        ask(lambda _: httpx.Response(200, json=response_data() | {'status': 'incomplete'}))
    assert failure.value.usage == (100, 40, 15)
    assert not failure.value.args and failure.value.__context__ is None


@pytest.mark.parametrize('status', [200, 302, 401, 429, 500])
def test_no_follow_retry_or_error_disclosure(status, caplog):
    calls = []

    def respond(request):
        calls.append(request.url)
        return httpx.Response(status, headers={'Location': 'https://other.invalid/'}, text='敏感文本')

    with pytest.raises(chat.ChatError) as error:
        ask(respond)
    assert len(calls) == 1
    assert error.value.__context__ is None
    assert not error.value.args
    for secret in ('敏感文本', 'synthetic-test', '今天打牌'):
        assert secret not in caplog.text


def test_oversize_abort(monkeypatch):
    monkeypatch.setattr(chat, '_MAX_BYTES', 24)
    with pytest.raises(chat.ChatError):
        ask(lambda _: httpx.Response(200, json=response_data()))


def test_total_timeout(monkeypatch):
    async def slow(_):
        await asyncio.sleep(3)
        return httpx.Response(200, json=response_data())

    monkeypatch.setattr(chat, '_TIMEOUT', .01)
    with pytest.raises(chat.ChatError):
        ask(slow)


@pytest.mark.parametrize('options', [
    {'model': 'other'}, {'bound': 0}, {'messages': []},
    {'messages': [{'role': 'user', 'content': '文字', 'openid': 'extra'}]},
    {'messages': [{'role': 'user', 'content': [{'type': 'input_image'}]}]},
])
def test_reject_before_sending(options):
    with pytest.raises(chat.ChatError):
        ask(lambda _: pytest.fail('不应发起请求'), **options)

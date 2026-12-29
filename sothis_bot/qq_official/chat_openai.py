"""官方 QQ 纯文本聊天。每次预留额度只对应一次 Responses 请求。"""
import asyncio
from dataclasses import dataclass, field
import json

import httpx


_URL = 'https://api.openai.com/v1/responses'
_EFFORT = {
    'gpt-6.1-sol': 'low',
    'gpt-6-astra': 'medium',
    'gpt-5.4-mini-2026-03-17': 'none',
}
_MAX_BYTES = 512 * 1024
_TIMEOUT = 40


class ChatError(Exception):
    """不携带请求、凭据、响应体或上游错误信息。"""

    def __init__(self, usage=None):
        super().__init__()
        self.usage = usage


class RequestRejected(ChatError):
    """上游在执行前拒绝请求，仅保留 HTTP 状态码。"""

    def __init__(self, status):
        super().__init__()
        self.status = status


@dataclass(frozen=True)
class ChatReply:
    text: str = field(repr=False)
    input_tokens: int
    output_tokens: int
    cached_tokens: int = 0


def _parse_reply(payload: dict, output_bound: int) -> ChatReply:
    usage = payload['usage']
    inputs = usage['input_tokens']
    outputs = usage['output_tokens']
    cached = usage.get('input_tokens_details', {}).get('cached_tokens', 0)
    if (any(type(n) is not int for n in (inputs, outputs, cached))
            or inputs <= 0 or not 0 < outputs <= output_bound or not 0 <= cached <= inputs
            or usage.get('total_tokens', inputs + outputs) != inputs + outputs):
        raise ChatError

    # 输出被截断或被拒绝时也可能产生用量。只上报计数，不保留残文。
    try:
        text = _final_text(payload)
    except (KeyError, TypeError, AttributeError, ChatError):
        text = None
    if not text:
        raise ChatError((inputs, outputs, cached))
    return ChatReply(text, inputs, outputs, cached)


def _final_text(payload):
    if (payload.get('status') != 'completed' or payload.get('error') is not None
            or payload.get('incomplete_details') is not None):
        raise ChatError
    parts = []
    for item in payload['output']:
        if item['type'] == 'reasoning' or item.get('phase') == 'commentary':
            continue
        if (item['type'] != 'message' or item['role'] != 'assistant'
                or item.get('status') != 'completed' or item.get('phase') not in (None, 'final_answer')):
            raise ChatError
        for part in item['content']:
            if part['type'] != 'output_text' or not isinstance(part['text'], str):
                raise ChatError
            parts.append(part['text'])
    return ''.join(parts).strip()


class OpenAIChat:
    def __init__(self, api_key: str, project: str, *, transport=None):
        if not all(isinstance(s, str) and s and s.isascii() and s.isprintable() and ' ' not in s
                   for s in (api_key, project)):
            raise ChatError
        self._headers = {
            'Authorization': f'Bearer {api_key}',
            'OpenAI-Project': project,
            'Accept-Encoding': 'identity',
        }
        self._transport = transport

    async def reply(self, model: str, messages: list[dict[str, str]], output_bound: int) -> ChatReply:
        try:
            if (model not in _EFFORT or type(output_bound) is not int
                    or not 16 <= output_bound <= 128_000 or not messages):
                raise ChatError
            for message in messages:
                if (set(message) != {'role', 'content'}
                        or message['role'] not in ('developer', 'user', 'assistant')
                        or not isinstance(message['content'], str) or not message['content'].strip()):
                    raise ChatError
            body = {
                'model': model, 'input': messages, 'max_output_tokens': output_bound,
                'reasoning': {'effort': _EFFORT[model]}, 'service_tier': 'default',
                'store': False, 'background': False, 'stream': False,
                'tools': [], 'tool_choice': 'none',
            }
            payload = await asyncio.wait_for(self._post(body), timeout=_TIMEOUT)
            try:
                return _parse_reply(payload, output_bound)
            except ChatError as exc:
                usage = exc.usage
        except Exception:
            # 在异常处理块之外抛出，避免异常链保留请求头、聊天内容或错误正文。
            usage = None
        raise ChatError(usage)

    async def _post(self, body: dict) -> dict:
        async with httpx.AsyncClient(
            transport=self._transport, timeout=httpx.Timeout(30, connect=5),
            follow_redirects=False, trust_env=False,
        ) as client:
            async with client.stream('POST', _URL, headers=self._headers, json=body) as response:
                if response.status_code in (400, 401, 403, 404, 429):
                    raise RequestRejected(response.status_code)
                if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
                    raise ChatError
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > _MAX_BYTES:
                        raise ChatError
                    data.extend(chunk)
                return json.loads(data)

"""仅供本机麦麦使用的文本 Responses 网关，和原 QQ 聊天共用预留账本。"""
import asyncio
import hmac
import json

from aiohttp import web

from .chat import SOL, MINI, _verified
from .chat_openai import ChatError
from .preview import report

# 麦麦用函数选择「回答哪条消息」和「是否结束」。绝不转发原生收费工具。
_FUNCTIONS = {'reply', 'wait', 'query_memory', 'query_person_profile', 'read_tool_result'}
_TYPES = {'user': 'input_text', 'assistant': 'output_text', 'system': 'input_text', 'developer': 'input_text'}


class _InvalidHistory(ValueError):
    """仅分类记录协议差异，不输出群聊、工具参数和模型响应。"""


def _check_text(content, kind):
    if isinstance(content, str):
        return
    if not isinstance(content, list) or not content or any(
        not isinstance(part, dict) or part.get('type') != kind or not isinstance(part.get('text'), str)
        for part in content
    ):
        raise _InvalidHistory


def _text_input(items):
    if not isinstance(items, list):
        raise _InvalidHistory
    history = []
    for item in items:
        if not isinstance(item, dict):
            raise _InvalidHistory
        kind = item.get('type', 'message')
        if kind == 'reasoning':
            # 麦麦会原样重放上轮输出。本机网关使用 store=False，不能用临时 ID 取回上轮推理项。
            continue
        if kind == 'message':
            role = item.get('role')
            if role not in _TYPES:
                raise _InvalidHistory
            _check_text(item.get('content'), _TYPES[role])
        elif kind in ('function_call', 'function_call_output'):
            if not isinstance(item.get('call_id'), str) or not item['call_id']:
                raise _InvalidHistory
            if kind == 'function_call':
                if item.get('name') not in _FUNCTIONS or not isinstance(item.get('arguments'), str):
                    raise _InvalidHistory
            else:
                _check_text(item.get('output'), 'input_text')
        else:
            raise _InvalidHistory
        # call_id 关联工具与结果，id 和 status 只属于上一条响应。
        history.append({k: v for k, v in item.items() if k not in ('id', 'status')})
    if not history:
        raise _InvalidHistory
    return history


def prepare(data):
    if (data.get('stream', False) is not False or data.get('store', False) is not False
            or data.get('model') not in ('sothis', 'sothis-mini')):
        raise ValueError
    # 原样使用麦麦任务的输出预算。旧请求未传值时沿用 MaiBot 1.5 TaskConfig 的默认值。
    limit = data.get('max_output_tokens', 4096)
    if type(limit) is not int or limit < 16:
        raise ValueError
    body = dict(input=_text_input(data['input']), max_output_tokens=limit,
                service_tier='default', store=False, background=False, stream=False)
    tools = []
    for tool in data.get('tools', []):
        if tool.get('type') != 'function':
            raise ValueError
        if tool['name'] in _FUNCTIONS:
            # 麦麦用的可选参数不符合 Responses 默认的 strict schema。
            tools.append(dict(type='function', name=tool['name'], description=tool.get('description', ''),
                              parameters=tool['parameters'], strict=False))
    if tools and data.get('tool_choice') != 'none':
        body.update(tools=tools, parallel_tool_calls=False)
    if 'text' in data:
        fmt = data['text']['format']
        if fmt.get('type') not in ('json_schema', 'json_object', 'text'):
            raise ValueError
        body['text'] = {'format': fmt}
    # UTF-8 字节加上各消息、分段、函数协议开销，额度过小时拒绝，不截断会话。
    parts = sum(len(value) for m in body['input'] for value in (m.get('content'), m.get('output'))
                if isinstance(value, list))
    bound = len(json.dumps(body, ensure_ascii=False).encode()) + 2048 + 96 * (len(body['input']) + parts + len(tools))
    return body, bound


class MaiGateway:
    def __init__(self, token, service, scope):
        if not isinstance(token, str) or len(token) < 32 or not token.isascii() or not token.isalnum():
            raise ValueError('无效的本机凭据')
        self._auth = ('Bearer ' + token).encode()
        self.service, self.scope = service, scope
        self._runner = None

    async def start(self):
        app = web.Application()
        app.router.add_post('/v1/responses', self._handle)
        self._runner = web.AppRunner(app, access_log=None, shutdown_timeout=3)
        await self._runner.setup()
        await web.TCPSite(self._runner, '127.0.0.1', 18812).start()

    async def close(self):
        if self._runner:
            await self._runner.cleanup()

    async def _handle(self, request):
        if not hmac.compare_digest(request.headers.get('Authorization', '').encode(), self._auth):
            raise web.HTTPUnauthorized()
        if request.headers.get('Content-Encoding') or request.content_type != 'application/json':
            raise web.HTTPBadRequest()
        try:
            data = await request.json()
            body, bound = prepare(data)
            alias = data['model']
        except _InvalidHistory:
            report('mai_invalid_history')
            raise web.HTTPBadRequest() from None
        except (ValueError, AttributeError, TypeError, KeyError, RecursionError):
            report('mai_invalid_request')
            raise web.HTTPBadRequest() from None
        try:
            return web.json_response(await self._forward(alias, body, bound))
        except web.HTTPException:
            raise
        except Exception as exc:
            report('mai_output_limit' if isinstance(exc, _OutputLimit) else 'mai_gateway_failed')
            raise web.HTTPBadGateway() from None

    async def _forward(self, alias, body, bound):
        service = self.service
        if not service or not _verified(service.valid_until):
            raise web.HTTPServiceUnavailable()
        active = await asyncio.to_thread(self.scope.active)
        if not active:
            raise web.HTTPServiceUnavailable()
        limit = body['max_output_tokens']
        for candidate in ((SOL, MINI) if alias == 'sothis' else (MINI,)):
            reservation = await asyncio.to_thread(service.budget.reserve, candidate, bound, limit)
            if reservation is not None:
                break
        else:
            report('mai_budget_unavailable')
            raise web.HTTPTooManyRequests()
        if not _verified(service.valid_until) or active != await asyncio.to_thread(self.scope.active):
            raise web.HTTPServiceUnavailable()
        body.update(model=candidate, reasoning={'effort': 'none' if candidate == MINI else 'low'})
        result = await asyncio.wait_for(service.client._post(body), timeout=39)
        usage = result['usage']
        inputs, outputs = usage['input_tokens'], usage['output_tokens']
        cached = usage.get('input_tokens_details', {}).get('cached_tokens', 0)
        if (inputs <= 0 or not 0 < outputs <= limit or usage.get('total_tokens', inputs + outputs) != inputs + outputs):
            raise ChatError
        await asyncio.to_thread(service.budget.settle, reservation, inputs, outputs, cached)
        if (result.get('status') == 'incomplete'
                and (result.get('incomplete_details') or {}).get('reason') == 'max_output_tokens'):
            raise _OutputLimit
        if result.get('status') != 'completed' or result.get('error') or inputs > bound:
            raise ChatError
        offered = {tool['name'] for tool in body.get('tools', [])}
        for item in result['output']:
            if item['type'] == 'function_call' and item['name'] not in offered:
                raise ChatError
            if item['type'] not in ('message', 'reasoning', 'function_call'):
                raise ChatError
        return result


class _OutputLimit(ChatError):
    """上游明确报告输出截断，已按实际使用量结算。"""

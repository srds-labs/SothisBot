"""仅供本机麦麦使用的文本 Responses 网关，和原 QQ 聊天共用预留账本。"""
import asyncio
import hashlib
import hmac
import json
import time

from aiohttp import web

from .chat import SOL, MINI, _verified
from .chat_openai import ChatError
from .preview import report

# 麦麦用函数选择「回答哪条消息」和「是否结束」。绝不转发原生收费工具。
_FUNCTIONS = {'reply', 'wait', 'query_memory', 'query_person_profile', 'read_tool_result'}
_TYPES = {'user': 'input_text', 'assistant': 'output_text', 'system': 'input_text', 'developer': 'input_text'}


def _text_input(items):
    if not isinstance(items, list) or not items or len(items) > 256:
        raise ValueError
    for item in items:
        kind = item.get('type', 'message')
        if kind == 'message':
            role = item['role']
            content = item['content']
            if role not in _TYPES:
                raise ValueError
            if isinstance(content, list):
                if not content or len(content) > 256 or any(
                    part.get('type') != _TYPES[role] or not isinstance(part.get('text'), str)
                    for part in content
                ):
                    raise ValueError
            elif not isinstance(content, str):
                raise ValueError
        elif kind == 'function_call':
            if item.get('name') not in _FUNCTIONS or not isinstance(item.get('arguments'), str):
                raise ValueError
        elif kind == 'function_call_output':
            if not isinstance(item.get('output'), str):
                raise ValueError
        else:
            raise ValueError
    return items


def _require_group_target(tools):
    # 直接 @ 和引用追问已由 sothis.reply 绑定目标并移除 wait，不能覆盖它的留空约定。
    if not any(tool['name'] == 'wait' for tool in tools):
        return
    for tool in tools:
        if tool['name'] != 'reply':
            continue
        schema = tool['parameters']
        props = schema.get('properties', {})
        target = props.get('msg_id', {})
        if target.get('type') != 'string':
            continue
        target = dict(target, minLength=1, description=(
            '想接话时，填本群近 5 分钟内你要回应的真人发言的 msg_id。没有合适的消息就用 wait。'))
        required = list(schema.get('required', []))
        if 'msg_id' not in required:
            required.append('msg_id')
        tool['parameters'] = dict(schema, properties=dict(props, msg_id=target), required=required)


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
        _require_group_target(tools)
        body.update(tools=tools, parallel_tool_calls=False)
    if 'text' in data:
        fmt = data['text']['format']
        if fmt.get('type') not in ('json_schema', 'json_object', 'text'):
            raise ValueError
        body['text'] = {'format': fmt}
    # UTF-8 字节加上各消息、分段、函数协议开销，额度过小时拒绝，不截断会话。
    parts = sum(len(m['content']) for m in body['input'] if isinstance(m.get('content'), list))
    bound = len(json.dumps(body, ensure_ascii=False).encode()) + 2048 + 96 * (len(body['input']) + parts + len(tools))
    if bound > 100_000:
        raise ValueError
    return body, bound


class MaiGateway:
    def __init__(self, token, service, scope):
        if not isinstance(token, str) or len(token) < 32 or not token.isascii() or not token.isalnum():
            raise ValueError('无效的本机凭据')
        self._auth = ('Bearer ' + token).encode()
        self.service, self.scope = service, scope
        self._runner = None
        self._failed: dict[bytes, float] = {}

    async def start(self):
        app = web.Application(client_max_size=160_000)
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
            fingerprint = hashlib.sha256(json.dumps([alias, body], sort_keys=True).encode()).digest()
        except (ValueError, AttributeError, TypeError, KeyError, RecursionError):
            raise web.HTTPBadRequest() from None
        # 压缩与实时规划使用相同的模型。只阻止失败原请求立即重投，不保存聊天正文。
        now = time.monotonic()
        self._failed = {key: expiry for key, expiry in self._failed.items() if expiry > now}
        if fingerprint in self._failed:
            report('mai_duplicate_failure')
            raise web.HTTPTooManyRequests()
        try:
            return web.json_response(await self._forward(alias, body, bound))
        except web.HTTPException:
            raise
        except Exception as exc:
            self._failed[fingerprint] = time.monotonic() + 60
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

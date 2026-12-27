"""独立文案后台：复用密码记录，隔离登录会话，不载入旧 Bot 插件。"""
import asyncio
import json
import os
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from sothis_bot.services.mycard_archive.admin_auth import AdminAuth, LoginLimited, LoginRejected, SESSION_SECONDS
from .mai_dashboard import MaiDashboard, handles as native_path
from .mai_memory import MaiMemory, MemoryConflict
from .mai_persona import MaiPersona, PersonaError
from .mai_scope import MaiScope, ScopeError
from .output_templates import Store, SCHEMA, default, draft, present, validate

COOKIE = '__Host-sothis_editor'
STATIC = Path(__file__).with_name('editor_static')


class Login(BaseModel):
    model_config = ConfigDict(extra='forbid')
    password: str = Field(min_length=1, max_length=1024)


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: str
    feature: str = Field(max_length=100)
    key: str | None = Field(default=None, max_length=160)
    spec: dict | None = None
    revision: int = Field(ge=0)


class Preview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(max_length=160)
    spec: dict
    example: str | None = Field(default=None, max_length=80)


class QQPreview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    key: str = Field(max_length=160)
    revision: int = Field(ge=0)


class AddMaiGroup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operation: Literal['add']
    code: str = Field(max_length=8)
    label: str = Field(default='', max_length=32)


class ChangeMaiGroup(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    operation: Literal['rename', 'pause', 'resume', 'remove']
    id: int = Field(gt=0, le=2**53-1)
    revision: int = Field(ge=0, le=2**53-1)
    label: str = Field(default='', max_length=32)


class ChangePersona(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    name: str = Field(min_length=1, max_length=32)
    create: bool
    nickname: str = Field(min_length=1, max_length=32)
    personality: str = Field(min_length=1, max_length=4000)
    behavior_style: str = Field(max_length=4000)
    reply_style: str = Field(min_length=1, max_length=4000)


class ChangeMemory(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    group: int = Field(gt=0, le=2**53-1)
    member: int = Field(gt=0, le=2**53-1)
    revision: str = Field(pattern=r'^[a-f0-9]{64}$')
    manual: str = Field(max_length=2000)


class SourceRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    operation: str
    feature: str = Field(max_length=100)
    path: str = Field(default='', max_length=240)
    text: str = Field(default='', max_length=1_000_000)
    base: str = Field(default='', max_length=64)
    revision: int = Field(default=0, ge=0)


def create_app(*, store=None, auth=None, origin='https://bot.xyk.one', source_store=None):
    store = store or Store()
    mai_scope = MaiScope(store.home)
    persona = MaiPersona(store.home / 'sothis-mai')
    memory = MaiMemory(store.home)
    from .source_editor import SourceStore, check
    source_store = source_store or SourceStore(store.home)
    if auth is None:
        root = Path.home() / '.local/share/sothis-qq/editor'
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        auth = AdminAuth(root)
        # 路径由部署配置给出，只读复用 MyCard 密码，绝不复制或重设密码。
        auth.password_path = Path(os.environ['SOTHIS_EDITOR_PASSWORD_FILE'])
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    dashboard = MaiDashboard(store.home, auth, COOKIE, origin, STATIC / 'index.html')
    app.router.add_websocket_route('/api/host/bots/{bot_id}/proxy/api/webui/ws', dashboard.websocket)

    @app.exception_handler(RequestValidationError)
    async def invalid_body(request, error):
        # FastAPI 默认错误体包含 input；登录字段不能被原样反射。
        return JSONResponse({'detail': '请求字段或格式无效'}, status_code=422)

    @app.middleware('http')
    async def protect(request, call_next):
        if native_path(request.scope['path']):
            return await dashboard.http(request)
        limit = 2_000_000 if request.url.path == '/api/source' else 65536
        if request.method not in {'GET', 'HEAD'} and request.headers.get('origin') != origin:
            response = JSONResponse({'detail': '请求来源无效'}, status_code=403)
        elif request.headers.get('content-length', '').isdigit() and int(request.headers['content-length']) > limit:
            response = JSONResponse({'detail': '请求过大'}, status_code=413)
        else:
            # 包括无 Content-Length 的分块请求，先限长再交给 JSON 解析。
            size, chunks = 0, []
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    break
                chunks.append(chunk)
            if size > limit:
                response = JSONResponse({'detail': '请求过大'}, status_code=413)
            else:
                request._body = b''.join(chunks)
                response = await call_next(request)
        response.headers.update({
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer',
            'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
            'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    async def require(request):
        try:
            valid = await asyncio.to_thread(auth.valid, request.cookies.get(COOKIE))
        except (OSError, ValueError):
            raise HTTPException(503, '管理密码配置暂不可用') from None
        if not valid:
            raise HTTPException(401, '请先登录')

    def state():
        result = store.state()
        result['session'] = {}  # 不向网页暴露 QQ 预览会话；此后台只做网页预览。
        for key, value in result['states'].items():
            value['default'] = default(key)
        return result

    @app.get('/')
    async def index():
        return FileResponse(STATIC / 'index.html')

    @app.get('/assets/{name}')
    async def asset(name: str):
        if name not in {'editor.css', 'editor.js', 'source.js', 'maimai.js'}:
            raise HTTPException(404)
        return FileResponse(STATIC / name)

    @app.get('/api/session')
    async def session(request: Request):
        await require(request)
        return {'authenticated': True}

    @app.post('/api/login')
    async def login(body: Login, request: Request, response: Response):
        try:
            token = await asyncio.to_thread(auth.login, body.password, request.client.host)
        except LoginLimited:
            raise HTTPException(429, '尝试过多，请 15 分钟后重试', headers={'Retry-After': '900'}) from None
        except LoginRejected:
            raise HTTPException(401, '密码错误') from None
        except (OSError, ValueError, KeyError):
            raise HTTPException(503, '管理密码配置暂不可用') from None
        response.set_cookie(COOKIE, token, secure=True, httponly=True, samesite='strict', max_age=SESSION_SECONDS, path='/')
        return {'authenticated': True}

    @app.post('/api/logout')
    async def logout(request: Request, response: Response):
        await asyncio.to_thread(auth.logout, request.cookies.get(COOKIE))
        await dashboard.sessions.revoke(request.cookies.get(COOKIE))
        response.delete_cookie(COOKIE, secure=True, httponly=True, samesite='strict', path='/')
        return {'authenticated': False}

    @app.get('/api/templates')
    async def templates(request: Request):
        await require(request)
        return await asyncio.to_thread(state)

    async def mai_listing():
        try:
            return await asyncio.to_thread(mai_scope.listing)
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '暂时无法读取麦麦群列表') from None

    @app.get('/api/maimai')
    async def mai_groups(request: Request):
        await require(request)
        return await mai_listing()

    @app.post('/api/maimai')
    async def mai_change(body: AddMaiGroup | ChangeMaiGroup, request: Request):
        await require(request)
        try:
            if isinstance(body, AddMaiGroup):
                await asyncio.to_thread(mai_scope.add, body.code, body.label)
            else:
                await asyncio.to_thread(mai_scope.change, body.operation, body.id, body.revision, body.label)
        except ScopeError as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, '麦麦群设置暂不可用，请刷新后重试') from None
        return await mai_listing()

    async def mai_admin(request, action, **kwargs):
        await require(request)
        try:
            return await asyncio.to_thread(action, **kwargs)
        except (PersonaError, MemoryConflict) as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, sqlite3.Error, UnicodeError):
            raise HTTPException(503, '麦麦设置暂不可用，请稍后再试') from None

    @app.get('/api/maimai/persona')
    async def mai_persona(request: Request):
        return await mai_admin(request, persona.get)

    @app.post('/api/maimai/persona')
    async def mai_save_persona(body: ChangePersona, request: Request):
        return await mai_admin(request, persona.save, **body.model_dump())

    @app.get('/api/maimai/memory')
    async def mai_memory(request: Request, group: int = Query(gt=0, le=2**53-1),
                         member: int | None = Query(None, gt=0, le=2**53-1)):
        if member is None:
            return await mai_admin(request, memory.members, group=group)
        return await mai_admin(request, memory.get, group=group, member=member)

    @app.post('/api/maimai/memory')
    async def mai_save_memory(body: ChangeMemory, request: Request):
        return await mai_admin(request, memory.save, **body.model_dump())

    @app.post('/api/source')
    async def source(body: SourceRequest, request: Request):
        await require(request)
        try:
            if body.operation == 'list':
                return await asyncio.to_thread(source_store.listing, body.feature)
            if body.operation == 'read':
                return await asyncio.to_thread(source_store.read, body.feature, body.path)
            if body.operation == 'check':
                from .source_catalog import files
                if body.path not in files(body.feature):
                    raise ValueError('该源码不属于当前功能')
                return await asyncio.to_thread(check, body.path, body.text)
            if body.operation == 'save':
                return await asyncio.to_thread(source_store.save, body.feature, body.path, body.text, body.base, body.revision)
            if body.operation in {'publish','rollback'}:
                return await asyncio.to_thread(source_store.enqueue, body.feature, body.revision, body.operation)
            raise ValueError('源码操作无效')
        except ValueError as error:
            raise HTTPException(409, str(error)) from None
        except (OSError, KeyError, TypeError):
            raise HTTPException(503, '源码暂不可用，请重新载入；未覆盖线上代码') from None

    @app.post('/api/change')
    async def change(body: Change, request: Request):
        await require(request)
        if body.operation not in {'save', 'publish', 'rollback'}:
            raise HTTPException(400, '操作无效')
        try:
            await asyncio.to_thread(store.mutate, body.operation, body.feature, body.key, body.spec, body.revision)
            return await asyncio.to_thread(state)
        except (ValueError, KeyError, TypeError) as error:
            # 只返回本地验证文案，不反射外部正文或内部路径。
            if isinstance(error, ValueError):
                raise HTTPException(409 if '另一个页面' in str(error) else 400, str(error)) from None
            raise HTTPException(400, '模板字段无效') from None

    @app.post('/api/preview')
    async def preview(body: Preview, request: Request):
        await require(request)
        try:
            spec = validate(body.key, body.spec)
            from .editor_examples import render_example
            return render_example(store, body.key, spec, body.example)
        except (ValueError, KeyError, TypeError):
            raise HTTPException(400, '预览失败，请检查变量和模板格式') from None

    @app.post('/api/qq-preview')
    async def qq_preview(body: QQPreview, request: Request):
        await require(request)
        try:
            item = await asyncio.to_thread(store.preview, body.key, uuid.uuid4().hex, body.revision)
            return {key: item[key] for key in ('id', 'status', 'note')}
        except (ValueError, KeyError, TypeError):
            raise HTTPException(409, '草稿已变化或预览不可用，请重新载入') from None

    @app.get('/api/qq-preview/{request_id}')
    async def qq_preview_status(request_id: str, request: Request):
        await require(request)
        if not re.fullmatch(r'[a-f0-9]{32}', request_id):
            raise HTTPException(404)
        try:
            text = await asyncio.to_thread((store.queue / (request_id + '.json')).read_text, encoding='utf-8')
            item = json.loads(text)
            return {key: item[key] for key in ('id', 'status', 'note')}
        except (OSError, ValueError, KeyError):
            raise HTTPException(404, '没有找到这条预览请求') from None

    return app

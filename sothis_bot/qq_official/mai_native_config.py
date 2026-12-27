"""麦麦 1.5 原版设置界面的配置边界，不让浏览器读写托管的连接凭据。"""
import json
import re


_CONFIG = re.compile(r'(?:/api/host/bots/[^/]+/proxy)?/api/(?:webui/)?config(?:/(.*))?')
_MANAGED = '由 Sothis 管理'
_RESTRICTED = '该设置涉及托管连接，请通过本机麦麦管理入口操作'
_BOT_SECTIONS = {
    'desktop_pet', 'files', 'bot', 'personality', 'chat', 'capabilities', 'experimental',
    'visual', 'expression', 'jargon', 'a_memorix', 'message_receive', 'voice', 'emoji',
    'response_post_process', 'response_splitter', 'telemetry', 'log', 'debug', 'webui',
    'plugin', 'plugin_runtime',
}
_EDITABLE_FIELDS = {
    'bot': {'nickname', 'alias_names'},
    'webui': {'webui_style'},
}
_MANAGED_FIELDS = {
    'files': {'trusted_download_origins', 'transfer_base_url'},
    'plugin_runtime': {'ipc_socket_path', 'render'},
}
_SECRETS = {
    'api_key', 'api_keys', 'auth_token', 'api_server_allowed_api_keys', 'bearer_token',
    'access_token', 'password', 'secret', 'token', 'default_headers', 'default_query',
    'auth_header_prefix', 'headers', 'extra_params', 'authorization', 'api_token', 'api_secret',
    'base_url', 'model_list_endpoint', 'browser_ws_endpoint', 'launch_args', 'acp_command',
    'acp_args', 'acp_env', 'desktop_manifest', 'trusted_download_origins', 'transfer_base_url',
}


def is_config(path: str) -> bool:
    return _CONFIG.fullmatch(path.partition('?')[0]) is not None


def _route(path):
    match = _CONFIG.fullmatch(path.partition('?')[0])
    route = (match[1] or '').rstrip('/') if match else ''
    # 原始 TOML、提示词运行快照和未知配置接口不能按普通 JSON 处理。
    if not (route in {'bot', 'model', 'schema', 'model/versions', 'prompts'}
            or route.startswith(('schema/', 'bot/section/', 'prompts/', 'prompt-blocks/'))):
        raise ValueError(_RESTRICTED)
    return route


def _read(data):
    try:
        value = json.loads(data)
        if isinstance(value, dict):
            return value
    except (ValueError, RecursionError):
        pass
    raise ValueError('无法识别麦麦配置') from None


def _write(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode()


def _mask(value):
    if isinstance(value, list):
        return [_mask(item) for item in value]
    if not isinstance(value, dict):
        return value
    for field, item in value.items():
        if field in _SECRETS:
            if isinstance(item, dict):
                value[field] = {}
            elif isinstance(item, list):
                value[field] = [_MANAGED] if item else []
            else:
                value[field] = _MANAGED if item else ''
        elif field == 'mcp' and isinstance(item, dict):
            # 自定义服务参数、环境变量和命令行均可能携带认证信息。
            value[field] = {'enable': bool(item.get('enable')), 'servers': []}
        else:
            value[field] = _mask(item)
    return value


def protect_response(path: str, data: bytes) -> bytes:
    route = _route(path)
    if route not in {'bot', 'model', 'model/versions'} and not route.startswith('bot/section/'):
        return data
    result = _read(data)
    if result.get('success') is not True:
        raise ValueError('无法读取麦麦配置')
    if route == 'model/versions':
        # 版本解析失败时的错误详情可能含原始行。
        versions = result.get('versions', [])
        if not isinstance(versions, list):
            raise ValueError('无法读取麦麦模型版本')
        for version in [result.get('active_version'), *versions]:
            if isinstance(version, dict) and version.get('error'):
                version['error'] = '无法解析该版本'
    return _write(_mask(result))


def _section(name, value):
    if name not in _BOT_SECTIONS or not isinstance(value, dict):
        raise ValueError(_RESTRICTED)
    if name in _EDITABLE_FIELDS:
        return {k: v for k, v in value.items() if k in _EDITABLE_FIELDS[name]}
    return {k: v for k, v in value.items() if k not in _MANAGED_FIELDS.get(name, ())}


def _model_patch(data, current):
    # 原生 API 支持只保存分工。完整表单仅比对脱敏后的供应商，不回填或提交密钥。
    patch = {key: data[key] for key in ('model_task_config', '_task_revision') if key in data}
    if not isinstance(patch.get('model_task_config'), dict) or not patch.get('_task_revision'):
        raise ValueError(_RESTRICTED)
    if data.get('_model_renames') == {}:
        data.pop('_model_renames')
    extra = data.keys() - patch.keys() - {'_shared_catalog', '_warnings'}
    if extra:
        if not current or not extra <= {'api_providers', 'models', 'web'}:
            raise ValueError(_RESTRICTED)
        previous = _mask(_read(current).get('config'))
        if not isinstance(previous, dict) or any(previous.get(k) != data[k] for k in extra):
            raise ValueError(_RESTRICTED)
    return patch


def protect_request(path: str, data: bytes, *, method: str = 'POST', current: bytes | None = None) -> bytes:
    route = _route(path)
    if method in {'GET', 'HEAD'} or route.startswith('prompts/'):
        return data
    if method != 'POST':
        raise ValueError(_RESTRICTED)
    body = _read(data)
    if route == 'model':
        return _write(_model_patch(body, current))
    if route == 'bot':
        # 原版整表也是递归合并。版本摘要必须完整保留，否则原生并发校验会失败。
        revisions = body.pop('_section_revisions', None)
        filtered = {key: _section(key, val) for key, val in body.items() if key in _BOT_SECTIONS}
        if not any(filtered.values()):
            raise ValueError(_RESTRICTED)
        if revisions is not None:
            filtered['_section_revisions'] = revisions
        return _write(filtered)
    if route.startswith('bot/section/'):
        patch = _section(route.removeprefix('bot/section/'), body)
        if patch:
            return _write(patch)
    raise ValueError(_RESTRICTED)

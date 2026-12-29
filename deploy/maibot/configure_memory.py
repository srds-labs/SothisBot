"""在停止的 Sothis 麦麦 1.5.0 实例中接入本机中文向量服务。"""

import argparse
from importlib.metadata import version
import os
from pathlib import Path
import sys
import tempfile
import tomllib


MODEL = 'bge-small-zh-v1.5'
PROVIDER = 'sothis-embedding'
DEFAULT_PORT = 18813


def _named(rows, name):
    matches = [row for row in rows if row.get('name') == name]
    if len(matches) > 1:
        raise ValueError('模型目录有重复名称。')
    return matches[0] if matches else None


def _section(parent, key):
    # tomlkit 会把新字典转换成 Table，必须修改转换后的对象。
    if key not in parent:
        parent[key] = {}
    return parent[key]


def configure_memory(bot, model, *, catalog=None, port=DEFAULT_PORT):
    """只修改记忆向量配置，兼容首次启动前的单文件模型定义。"""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('本机向量服务端口无效。')
    directory = model if catalog is None else catalog
    providers, models = directory['api_providers'], directory['models']
    local = _named(providers, 'local')
    key = local.get('api_key') if local else None
    if not isinstance(key, str) or not key.strip():
        raise ValueError('缺少 Sothis 本机网关配置。')
    provider = _named(providers, PROVIDER)
    embedding_model = _named(models, MODEL)
    if embedding_model is not None and (
        embedding_model.get('model_type') != 'embedding' or embedding_model.get('api_provider') != PROVIDER
    ):
        raise ValueError('向量模型名称已被其他模型占用。')
    if any(row.get('api_provider') == PROVIDER and row.get('name') != MODEL for row in models):
        raise ValueError('本机向量供应商名称已被其他模型占用。')

    # 只复用本机鉴权，不复制文本模型的请求参数、请求头或服务地址。
    settings = dict(name=PROVIDER, client_type='openai', base_url=f'http://127.0.0.1:{port}/v1',
                    api_key=str(key))
    if provider is None:
        providers.append(settings)
    else:
        provider.update(settings)
    if embedding_model is None:
        models.append(dict(name=MODEL, model_identifier=MODEL, model_type='embedding', api_provider=PROVIDER))
    else:
        embedding_model['model_identifier'] = MODEL
    _section(model['model_task_config'], 'embedding')['model_list'] = [MODEL]
    memory = bot['a_memorix']
    embedding = _section(memory, 'embedding')
    embedding.update(model_name=MODEL, dimension=512, dimension_request_mode='never')
    _section(embedding, 'paragraph_vector_backfill')['enabled'] = True
    _section(_section(memory, 'retrieval'), 'relation_vectorization').update(
        enabled=True, backfill_enabled=True, write_on_import=True,
    )


def _replace(path, content):
    # 同目录临时文件默认为仅当前用户可读写。失败时不遗留含网关凭据的副本。
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def configure_instance(root: Path, port=DEFAULT_PORT):
    return update_instance(root, lambda bot, model, catalog: configure_memory(bot, model, catalog=catalog, port=port))


def update_instance(root: Path, configure):
    """调用方负责停服和备份。校验全部配置后按目录、任务、记忆的顺序写入。"""
    import tomlkit  # 只在麦麦独立环境读写 TOML，QQ 进程无需安装。

    bot = root / 'config' / 'bot_config.toml'
    model = root / 'config' / 'model_config.toml'
    catalog = root / 'host' / 'model_catalog.toml'
    paths = [catalog, model, bot] if catalog.exists() else [model, bot]
    if root.is_symlink() or any(p.parent.is_symlink() or p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError('请指定有效的本地麦麦实例目录。')
    original = {p: p.read_bytes() for p in paths}
    docs = {p: tomlkit.parse(data.decode('utf-8')) for p, data in original.items()}
    configure(docs[bot], docs[model], docs.get(catalog))
    changes = {}
    for path, doc in docs.items():
        parsed = doc.unwrap()
        if parsed == tomllib.loads(original[path].decode('utf-8')):
            continue
        rendered = tomlkit.dumps(doc)
        if tomllib.loads(rendered) != parsed:
            raise ValueError('TOML 写入前校验失败。')
        changes[path] = rendered.encode('utf-8')
    updated = []
    try:
        for path, data in changes.items():
            if path.read_bytes() != original[path]:
                raise RuntimeError('配置已被其他进程更新。')
            _replace(path, data)
            updated.append(path)
    except Exception:
        for path in reversed(updated):
            if path.read_bytes() == changes[path]:
                _replace(path, original[path])
        raise
    return tuple(updated)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('instance', type=Path)
    parser.add_argument('--port', type=int, default=DEFAULT_PORT)
    args = parser.parse_args()
    try:
        if version('maibot') != '1.5.0':
            sys.exit('此脚本仅支持 MaiBot 1.5.0。')
        changed = configure_instance(args.instance, args.port)
    except Exception as exc:
        # 解析或校验异常可能带有配置原文。
        sys.exit(f'向量配置更新失败（{type(exc).__name__}），请检查实例和备份。')
    print(f'向量配置已更新 {len(changed)} 个文件。')

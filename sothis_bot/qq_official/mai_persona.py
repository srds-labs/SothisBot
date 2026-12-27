"""麦麦人设编辑。只在保存时借用麦麦的 TOML 写入器，不启动麦麦或开放原生管理接口。"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
try:
    import tomllib
except ImportError:  # Python 3.10
    import tomli as tomllib


_VISIBLE = ('personality', 'behavior_style', 'reply_style')
_STYLE = (*_VISIBLE, 'multiple_reply_style', 'multiple_probability')
_CHAT = ('group_chat_prompt', 'private_chat_prompts')
_STALE = '人设已在其他地方修改，请刷新后重试'


class PersonaError(ValueError):
    """可以直接展示的操作提示。"""


def _fields(source, keys):
    return {key: source[key] for key in keys}


def _snapshot(config):
    """原生界面可以单独修改生效字段，人设库里的同名快照不一定最新。"""
    section = config['personality']
    current = section['selected_profile']
    profiles = {item['name']: dict(item) for item in section['profiles']}
    if len(profiles) != len(section['profiles']):
        raise ValueError
    if not current:
        current = '当前人设'
        suffix = 2
        while current in profiles:
            current = f'当前人设 {suffix}'
            suffix += 1
    profiles.setdefault(current, {'name': current}).update(
        _fields(section, _STYLE), **_fields(config['chat']['reply_style'], _CHAT))
    return current, profiles


def _view(config):
    current, profiles = _snapshot(config)
    visible = [_fields(item, ('name', *_VISIBLE)) for item in profiles.values()]
    nickname = config['bot']['nickname']
    if not isinstance(nickname, str) or any(type(v) is not str for item in visible for v in item.values()):
        raise ValueError
    revision = hashlib.sha256(_backup(config)).hexdigest()
    return dict(revision=revision, nickname=nickname, selected=current, profiles=visible)


def _backup(config):
    # 不备份完整配置，其中还有模型、插件和消息通道的凭据。
    section = config['personality']
    fields = dict(nickname=config['bot']['nickname'], selected_profile=section['selected_profile'],
                  profiles=[_fields(item, ('name', *_STYLE, *_CHAT)) for item in section['profiles']],
                  **_fields(section, _STYLE), **_fields(config['chat']['reply_style'], _CHAT))
    return json.dumps(fields, ensure_ascii=False, sort_keys=True).encode()


def _edited(config, name, create, nickname, changes):
    for text in (name, nickname):
        if not text.strip() or len(text) > 32 or not text.isprintable():
            raise PersonaError('人设名称和昵称请使用 1 到 32 个字的单行文字')
    for key, text in changes.items():
        if ((key != 'behavior_style' and not text.strip()) or len(text) > 4000
                or any(ord(char) < 32 and char not in '\n\t' for char in text)):
            raise PersonaError('请检查人设和表达风格的内容')
    current, profiles = _snapshot(config)
    if create:
        if name in profiles:
            raise PersonaError('已有同名人设，请换一个名称')
        profiles[name] = dict(profiles[current], name=name)
    elif name not in profiles:
        raise PersonaError('找不到该人设，请刷新后重试')

    # 按麦麦原生规则一起切换已有的群聊、私聊提示和备用表达，外部不能提交这些字段。
    target = profiles[name]
    target.update(changes)
    edited = deepcopy(config)
    edited['bot']['nickname'] = nickname
    edited['personality'].update(_fields(target, _STYLE), profiles=list(profiles.values()), selected_profile=name)
    edited['chat']['reply_style'].update(_fields(target, _CHAT))
    return edited


# 仅通过 stdin 传入白名单字段。tomlkit 位于麦麦已有的虚拟环境，不向 QQ 入口引入依赖。
_RENDER = """
import json, sys, tomlkit
from pathlib import Path
doc = tomlkit.parse(Path('bot_config.toml').read_bytes().decode())
for keys, changes in json.load(sys.stdin.buffer):
    section = doc
    for key in keys:
        section = section[key]
    for key, value in changes.items():
        if section[key] != value:
            section[key] = value
Path(sys.argv[1]).write_bytes(tomlkit.dumps(doc).encode())
"""


@contextmanager
def _temporary(path):
    fd, raw = tempfile.mkstemp(prefix='.persona-', dir=path.parent)
    os.close(fd)
    tmp = Path(raw)
    try:
        yield tmp
        with tmp.open('r+b') as out:
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class MaiPersona:
    def __init__(self, root: Path):
        self.root = Path(root).absolute()
        self.path = self.root / 'instance/config/bot_config.toml'

    def _read(self):
        if self.path.resolve() != self.path:
            raise OSError('无效的麦麦配置路径')
        info = self.path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2_000_000:
            raise OSError('麦麦配置文件无效')
        return self.path.read_bytes()

    def get(self):
        try:
            return _view(tomllib.loads(self._read().decode()))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise OSError('麦麦人设配置无效') from None

    def _render(self, tmp, edited):
        updates = [
            (['bot'], _fields(edited['bot'], ('nickname',))),
            (['personality'], _fields(edited['personality'], (*_STYLE, 'profiles', 'selected_profile'))),
            (['chat', 'reply_style'], _fields(edited['chat']['reply_style'], _CHAT)),
        ]
        subprocess.run([self.root / '.venv/bin/python', '-I', '-B', '-c', _RENDER, tmp.name],
                       cwd=self.path.parent, input=json.dumps(updates).encode(), env={},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=True)

    def save(self, *, revision, name, create, nickname, personality, behavior_style, reply_style):
        if self.path.resolve() != self.path:
            raise OSError('无效的麦麦配置路径')
        lock = self.root / '.persona.lock'
        if lock.is_symlink():
            raise OSError('人设锁无效')
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        with os.fdopen(fd, 'r+b') as stream:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(stream, fcntl.LOCK_EX)
            try:
                raw = self._read()
                config = tomllib.loads(raw.decode())
                if revision != _view(config)['revision']:
                    raise PersonaError(_STALE)
                changes = dict(personality=personality, behavior_style=behavior_style, reply_style=reply_style)
                edited = _edited(config, name.strip() if create else name, create, nickname, changes)
                if edited == config:
                    return _view(config)
                with _temporary(self.path) as tmp:
                    self._render(tmp, edited)
                    if tmp.stat().st_size > 2_000_000:
                        raise PersonaError('人设库过大，本次未保存')
                    if tomllib.loads(tmp.read_bytes().decode()) != edited:
                        raise OSError('人设校验失败')
                    backup = self.root / 'persona.previous.json'
                    if backup.is_symlink():
                        raise OSError('人设备份路径无效')
                    with _temporary(backup) as copy:
                        copy.write_bytes(_backup(config))
                        # 原生后台不持有本站的锁，写入备份和配置前分别核对。
                        if self._read() != raw:
                            raise PersonaError(_STALE)
                    if self._read() != raw:
                        raise PersonaError(_STALE)
                return _view(edited)
            except PersonaError:
                raise
            except (KeyError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
                raise OSError('无法写入麦麦人设') from None

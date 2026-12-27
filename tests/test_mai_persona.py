"""仅在临时目录验证人设快照、文件写入边界和并发更新。"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess

import pytest

from sothis_bot.qq_official.mai_persona import MaiPersona, PersonaError, tomllib


_CONFIG = '''
[bot]
nickname = "当前昵称"
alias_names = ["另一个称呼"]

[personality]
selected_profile = ""
profiles = []
personality = "当前人设文本"
behavior_style = ""
reply_style = "说短句"
multiple_reply_style = ["备用"]
multiple_probability = 0.25

[chat.reply_style]
group_chat_prompt = "不公开的群聊规则"
private_chat_prompts = "不公开的私聊规则"
group_quote_frequency = "never"

[unrelated]
synthetic = "模拟无关字段"
'''


def _toml(value):
    # 仅供合成夹具使用。正式写入器使用麦麦独立环境，QQ 进程无 tomlkit 依赖。
    if isinstance(value, dict):
        return '{' + ', '.join(f'{key} = {_toml(v)}' for key, v in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ', '.join(_toml(item) for item in value) + ']'
    return json.dumps(value, ensure_ascii=False)


def _render(path, config):
    path.write_text('\n'.join(f'{key} = {_toml(v)}' for key, v in config.items()), encoding='utf-8')


@pytest.fixture
def persona(tmp_path, monkeypatch):
    service = MaiPersona(tmp_path)
    service.path.parent.mkdir(parents=True)
    service.path.write_text(_CONFIG, encoding='utf-8')
    monkeypatch.setattr(service, '_render', _render)
    return service


def _change(service, **overrides):
    view = service.get()
    current = next(item for item in view['profiles'] if item['name'] == view['selected'])
    return {**current, 'nickname': view['nickname'], 'revision': view['revision'], 'create': False, **overrides}


def test_save_as_keeps_current_and_rejects_stale_page(persona):
    first = persona.get()
    assert first['selected'] == '当前人设' and first['nickname'] == '当前昵称'
    assert first['profiles'] == [dict(name='当前人设', personality='当前人设文本',
                                      behavior_style='', reply_style='说短句')]
    change = _change(persona, create=True, name='随口聊', personality='他问“在吗”\n回个在就行', nickname='阿夏')
    result = persona.save(**change)
    assert result == persona.get() and result['revision'] != first['revision']
    assert result['nickname'] == '阿夏' and result['selected'] == '随口聊'
    assert result['profiles'][0] == first['profiles'][0] and len(result['profiles']) == 2
    assert '不公开' not in str(result) and '模拟无关字段' not in str(result)
    config = tomllib.loads(persona.path.read_text(encoding='utf-8'))
    assert config['bot'] == {'nickname': '阿夏', 'alias_names': ['另一个称呼']}
    assert config['personality']['personality'] == change['personality']
    assert config['personality']['profiles'][1]['multiple_reply_style'] == ['备用']
    assert config['unrelated'] == {'synthetic': '模拟无关字段'}
    backup = persona.root / 'persona.previous.json'
    assert json.loads(backup.read_bytes())['nickname'] == '当前昵称'
    assert '模拟无关字段' not in backup.read_text(encoding='utf-8')
    if os.name != 'nt':
        assert persona.path.stat().st_mode & 0o777 == backup.stat().st_mode & 0o777 == 0o600
    with pytest.raises(PersonaError, match='刷新'):
        persona.save(**change)


def test_native_changes_are_preserved_when_switching(persona):
    persona.save(**_change(persona, name='第二套', create=True, nickname='新昵称'))
    config = tomllib.loads(persona.path.read_text(encoding='utf-8'))
    config['personality']['reply_style'] = '原生后台修改的表达'
    config['chat']['reply_style']['group_chat_prompt'] = '第二套规则'
    _render(persona.path, config)
    assert persona.get()['profiles'][1]['reply_style'] == '原生后台修改的表达'
    persona.save(**_change(persona, **persona.get()['profiles'][0]))
    doc = tomllib.loads(persona.path.read_text(encoding='utf-8'))
    assert doc['bot']['nickname'] == '新昵称'
    assert doc['chat']['reply_style']['group_chat_prompt'] == '不公开的群聊规则'
    assert doc['personality']['profiles'][1]['group_chat_prompt'] == '第二套规则'
    persona.save(**_change(persona, **persona.get()['profiles'][1]))
    assert persona.get()['profiles'][1]['reply_style'] == '原生后台修改的表达'


@pytest.mark.parametrize('invalid', [
    {'name': '当前人设', 'create': True}, {'name': '不存在'}, {'nickname': ' '},
    {'nickname': '跨\n行'}, {'personality': '\n'}, {'reply_style': '长' * 4001},
])
def test_invalid_changes_do_not_write(persona, invalid):
    original = persona.path.read_bytes()
    with pytest.raises(PersonaError):
        persona.save(**_change(persona, **invalid))
    assert persona.path.read_bytes() == original


def test_only_one_save_wins(persona):
    change = _change(persona, reply_style='新表达')

    def save(_):
        try:
            persona.save(**change)
            return True
        except PersonaError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(save, range(2))) == 1


def test_failed_render_or_concurrent_native_write_does_not_replace_config(persona, monkeypatch):
    initial = persona.path.read_bytes()
    change = _change(persona, reply_style='新表达')

    def broken(path, edited):
        _render(path, {key: value for key, value in edited.items() if key != 'unrelated'})

    monkeypatch.setattr(persona, '_render', broken)
    with pytest.raises(OSError):
        persona.save(**change)
    assert persona.path.read_bytes() == initial

    def concurrent(path, edited):
        _render(path, edited)
        persona.path.write_bytes(initial + b'\n# native update\n')

    monkeypatch.setattr(persona, '_render', concurrent)
    with pytest.raises(PersonaError, match='刷新'):
        persona.save(**change)
    assert persona.path.read_bytes().endswith(b'# native update\n')
    assert not (persona.root / 'persona.previous.json').exists()
    assert not list(persona.path.parent.glob('.persona-*'))


def test_isolated_writer_gets_only_profile_fields(persona, monkeypatch):
    def check(args, **kwargs):
        assert args[0] == persona.root / '.venv/bin/python' and args[1:4] == ['-I', '-B', '-c']
        assert kwargs['cwd'] == persona.path.parent and kwargs['env'] == {}
        updates = json.loads(kwargs['input'])
        assert [keys for keys, values in updates] == [['bot'], ['personality'], ['chat', 'reply_style']]
        assert '模拟无关字段' not in str(updates)
        raise subprocess.TimeoutExpired(args, 8)

    monkeypatch.setattr(subprocess, 'run', check)
    service = MaiPersona(persona.root)
    with pytest.raises(OSError, match='无法写入'):
        service.save(**_change(service, nickname='未生效'))
    assert service.get()['nickname'] == '当前昵称'


@pytest.mark.skipif(os.name == 'nt', reason='Linux 部署路径检查')
def test_refuse_symlink(persona):
    original = persona.path.rename(persona.root / 'another.toml')
    persona.path.symlink_to(original)
    with pytest.raises(OSError):
        persona.get()

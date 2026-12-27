"""本地隐藏输入和服务器回滚均使用合成数据，不连接 SSH 或 systemd。"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import stat

import pytest

from scripts import setup_qq_chat as setup


def data():
    return dict(project='proj_example', valid_until=datetime.now(timezone.utc).date().isoformat(),
                key='sk-' + 'synthetic' * 3, pair_digest=hashlib.sha256(b'PairExample1').hexdigest())


@pytest.mark.parametrize('mode', ['--maimai', '--renew'])
def test_review_shortcut_uses_today_utc_only(mode, monkeypatch):
    public = iter(['proj_example', '1'] if mode == '--maimai' else ['1'])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    monkeypatch.setattr(setup.getpass, 'getpass', lambda _: data()['key'])
    calls = []
    monkeypatch.setattr(setup.subprocess, 'run', lambda *a, **kw: calls.append(json.loads(kw['input'])))
    assert setup.main([mode]) == 0
    field = 'valid_until' if mode == '--maimai' else 'renew_until'
    assert calls[0][field] == datetime.now(timezone.utc).date().isoformat()


def test_empty_review_aborts_before_key_and_ssh(monkeypatch):
    public = iter(['proj_example', ''])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    monkeypatch.setattr(setup.getpass, 'getpass', lambda _: pytest.fail('不能索取密钥'))
    monkeypatch.setattr(setup.subprocess, 'run', lambda *a, **kw: pytest.fail('不能连接 SSH'))
    assert setup.main(['--maimai']) == 1


def test_mai_continuous_setup_and_switch_without_reentering_key(tmp_path, service, monkeypatch, capsys):
    public = iter(['proj_example', 'Y', 'y'])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    private = iter([data()['key']])
    monkeypatch.setattr(setup.getpass, 'getpass', lambda _: next(private))
    drop = tmp_path / 'test.conf'
    monkeypatch.setattr(setup.subprocess, 'run',
                        lambda *a, **kw: setup._apply(tmp_path, drop, json.loads(kw['input'])))
    assert setup.main(['--maimai']) == 0
    profile = tmp_path / 'chat.json'
    key = tmp_path / 'chat.key'
    saved = json.loads(profile.read_text())
    assert saved == dict(project='proj_example', valid_until='continuous', pair_digest='0' * 64, pair_expires=0)
    setup._apply(tmp_path, drop, {'renew_until': data()['valid_until']})
    assert json.loads(profile.read_text())['valid_until'] == data()['valid_until']
    assert setup.main(['--renew']) == 0
    assert json.loads(profile.read_text()) == saved
    assert key.read_text() == data()['key'] and not (tmp_path / 'chat.key.previous').exists()
    shown = capsys.readouterr().out
    assert '长期' in shown and 'continuous' not in shown and data()['key'] not in shown


def test_direct_chat_cannot_be_switched_to_continuous(tmp_path, service):
    drop = tmp_path / 'test.conf'
    with pytest.raises(ValueError):
        setup._apply(tmp_path, drop, data() | {'valid_until': 'continuous'})
    setup._apply(tmp_path, drop, data())
    before = (tmp_path / 'chat.json').read_bytes()
    with pytest.raises(ValueError):
        setup._apply(tmp_path, drop, {'renew_until': 'continuous'})
    assert (tmp_path / 'chat.json').read_bytes() == before


def test_input_and_output_never_include_secrets(monkeypatch, capsys):
    sample = data()
    public = iter([sample['project'], sample['valid_until']])
    private = iter([sample['key'], 'PairExample1'])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    monkeypatch.setattr(setup.getpass, 'getpass', lambda _: next(private))
    calls = []
    monkeypatch.setattr(setup.subprocess, 'run', lambda args, **kwargs: calls.append((args, kwargs)))
    assert setup.main([]) == 0
    assert setup.main(['--disable']) == 0
    assert len(calls) == 2
    args, opts = calls[0]
    assert args[0] == 'ssh' and args[-2] == 'server' and args[-1].endswith('setup_qq_chat.py --install')
    assert json.loads(opts['input']) == sample
    assert json.loads(calls[1][1]['input']) == {'disable': True}
    visible = str(args) + str(capsys.readouterr())
    assert sample['key'] not in visible and 'PairExample1' not in visible


def test_hidden_input_unavailable_aborts_before_ssh(monkeypatch):
    sample = data()
    public = iter([sample['project'], sample['valid_until']])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    monkeypatch.setattr(setup.subprocess, 'run', lambda *a, **kw: pytest.fail('不能连接 SSH'))

    def no_tty(_):
        import warnings
        warnings.warn('echo', setup.getpass.GetPassWarning)

    monkeypatch.setattr(setup.getpass, 'getpass', no_tty)
    assert setup.main([]) == 1


@pytest.mark.parametrize('days,project', [(-1, 'proj_example'), (31, 'proj_example'), (0, 'proj_../x')])
def test_refuse_invalid_authorization(days, project):
    valid_until = (datetime.now(timezone.utc).date() + timedelta(days=days)).isoformat()
    with pytest.raises(ValueError):
        setup._check(data() | dict(valid_until=valid_until, project=project))


@pytest.fixture
def service(monkeypatch):
    calls = []
    monkeypatch.setattr(setup, '_systemctl', lambda *args: calls.append(args))
    monkeypatch.setattr(setup.time, 'sleep', lambda _: None)
    return calls


@pytest.mark.skipif(os.name != 'posix', reason='服务器使用 POSIX 文件锁和权限')
def test_install_refresh_and_disable(tmp_path, service, monkeypatch):
    sample = data()
    monkeypatch.setattr(setup.time, 'time', lambda: 1200)
    setup._install(tmp_path, sample)
    folder = tmp_path / '.config/sothis-qq'
    key, profile = folder / 'chat.key', folder / 'chat.json'
    drop = tmp_path / '.config/systemd/user/sothis-qq.service.d/60-chat.conf'
    for path in (folder, drop.parent):
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    for path in (key, profile, drop):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert key.read_text() == sample['key']
    assert json.loads(profile.read_bytes()) == dict(project=sample['project'], valid_until=sample['valid_until'],
                                                   pair_digest=sample['pair_digest'], pair_expires=1800)
    assert drop.read_bytes() == setup._DROP_IN
    assert service[-3:] == [('daemon-reload',), ('restart', setup._UNIT), ('is-active', '--quiet', setup._UNIT)]
    setup._install(tmp_path, sample | {'key': sample['key'] + '2'})
    assert (folder / 'chat.key.previous').read_text() == sample['key']
    assert stat.S_IMODE((folder / 'chat.key.previous').stat().st_mode) == 0o600
    assert key.read_text() == sample['key'] + '2'
    key.unlink()
    key.mkdir()  # 关闭时不能尝试读取或修改凭据。
    setup._install(tmp_path, {'disable': True})
    assert not drop.exists() and key.is_dir() and profile.is_file()
    assert service.count(('restart', setup._UNIT)) == 3


def test_unknown_drop_in_never_replaced_or_removed(tmp_path, service):
    drop = tmp_path / '60-chat.conf'
    drop.write_bytes(b'other')
    for request in (data(), {'disable': True}):
        with pytest.raises(ValueError):
            setup._apply(tmp_path, drop, request)
    assert drop.read_bytes() == b'other' and not service


def test_renew_preserves_pairing_and_credentials(tmp_path, service):
    tomorrow = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    request = {'renew_until': tomorrow}
    drop = tmp_path / '60-chat.conf'
    with pytest.raises(ValueError):
        setup._apply(tmp_path, drop, request)
    setup._apply(tmp_path, drop, data())
    profile = tmp_path / 'chat.json'
    original = json.loads(profile.read_bytes())
    setup._apply(tmp_path, drop, request)
    assert json.loads(profile.read_bytes()) == original | {'valid_until': tomorrow}
    assert not (tmp_path / 'chat.key.previous').exists()


def test_failed_restart_restores_previous_version(tmp_path, service, monkeypatch):
    drop = tmp_path / '60-chat.conf'
    setup._apply(tmp_path, drop, data())
    before = {path: path.read_bytes() for path in tmp_path.iterdir()}
    attempts = []

    def restart():
        attempts.append(drop.exists())
        if len(attempts) == 1:
            raise RuntimeError

    monkeypatch.setattr(setup, '_restart', restart)
    with pytest.raises(RuntimeError):
        setup._apply(tmp_path, drop, data() | {'key': data()['key'] + '2'})
    assert attempts == [True, True]
    assert all(path.read_bytes() == old for path, old in before.items())
    attempts.clear()
    with pytest.raises(RuntimeError):
        setup._apply(tmp_path, drop, {'disable': True})
    assert attempts == [False, True] and drop.read_bytes() == setup._DROP_IN

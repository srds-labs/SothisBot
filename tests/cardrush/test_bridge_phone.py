"""冷恢复从当前 ActivityRecord 找到进程，避免依赖不完整的 activity top 输出。"""
import importlib.util
from pathlib import Path

import pytest


def test_phone_tunnel_fast_reconnect_preserves_forwarding_limits():
    template = Path('scripts/jihuanshe_bridge/android/ssh_config.example')
    values = [line.strip().split(None, 1) for line in template.read_text().splitlines()
              if line.strip() and not line.lstrip().startswith('#')]
    settings = dict(values)
    assert int(settings['ServerAliveInterval']) * int(settings['ServerAliveCountMax']) <= 10
    assert 2 <= int(settings['ConnectionAttempts']) <= 5
    assert int(settings['ConnectTimeout']) == 10
    assert settings['ExitOnForwardFailure'] == settings['StrictHostKeyChecking'] == 'yes'
    assert [v for k, v in values if k == 'RemoteForward'] == [
        '127.0.0.1:19245 127.0.0.1:2222', '127.0.0.1:19246 127.0.0.1:27042']


def test_tunnel_generation_requires_expected_loopback_listener(monkeypatch):
    spec = importlib.util.spec_from_file_location('listener_phone', 'scripts/jihuanshe_bridge/phone.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    phone = module.Phone()
    phone.port = 19246
    rows = ['header',
            '0: 0100007F:4B2E 00000000:0000 01 0 0 0 0 0 111',
            '1: 00000000:4B2E 00000000:0000 0A 0 0 0 0 0 222',
            '2: 0100007F:4B2D 00000000:0000 0A 0 0 0 0 0 333']
    monkeypatch.setattr(module.Path, 'read_text', lambda *a, **k: '\n'.join(rows))
    assert phone.tunnel_generation() is None
    rows.append('3: 0100007F:4B2E 00000000:0000 0A 0 0 0 0 0 444')
    assert phone.tunnel_generation() == '444'
    rows[-1] = rows[-1].replace('444', '555')
    assert phone.tunnel_generation() == '555'


# 来自 Android 16 的任务记录结构，保留了同屏多个历史小程序的干扰项。
ACTIVITIES = '''
  topResumedActivity=ActivityRecord{active u0 com.tencent.mm/.plugin.appbrand.ui.AppBrandUI00 t180}
    * Hist #0: ActivityRecord{old u0 com.tencent.mm/.plugin.appbrand.ui.AppBrandUI1 t170}
      app=ProcessRecord{p0 29003:com.tencent.mm:appbrand1/u0a212}
    * Hist #0: ActivityRecord{active u0 com.tencent.mm/.plugin.appbrand.ui.AppBrandUI00 t180}
      app=ProcessRecord{p1 27843:com.tencent.mm:appbrand0/u0a212}
    * Hist #0: ActivityRecord{other u0 com.tencent.mm/.plugin.appbrand.ui.AppBrandUI2 t181}
      app=ProcessRecord{p2 29999:com.tencent.mm:appbrand2/u0a212}
'''
TOP = '''
  ACTIVITY org.lineageos.glimpse/.ViewActivity old1 pid=29250
  ACTIVITY com.google.android.gms/.nearby.sharing.main.MainActivity old2 pid=5958
'''


def load_phone(monkeypatch, activities):
    spec = importlib.util.spec_from_file_location(
        'bridge_phone_test', Path('scripts/jihuanshe_bridge/phone.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, 'sleep', lambda _: None)
    phone = module.Phone.__new__(module.Phone)
    phone.locked = lambda: False
    phone.locate_entry = lambda: (500, 500)
    calls = []

    def adb(*args, **kwargs):
        calls.append(args)
        if args == ('shell', 'dumpsys', 'activity', 'activities'):
            return activities
        if args == ('shell', 'dumpsys', 'activity', 'top'):
            return TOP
        return ''

    phone.adb = adb
    return phone, calls


@pytest.mark.parametrize('qualified', [False, True])
def test_open_miniapp_resolves_current_task_without_activity_top(monkeypatch, qualified):
    activities = ACTIVITIES
    if qualified:
        activities = activities.replace('com.tencent.mm/.plugin',
                                        'com.tencent.mm/com.tencent.mm.plugin')
    phone, calls = load_phone(monkeypatch, activities)
    assert phone.open_miniapp() == 27843
    assert not any('start' in args or 'tap' in args for args in calls)
    assert ('shell', 'dumpsys', 'activity', 'top') not in calls


@pytest.mark.parametrize('activities', [
    ACTIVITIES.replace('topResumedActivity=', 'mLastPausedActivity='),
    ACTIVITIES.replace('app=ProcessRecord{p1 27843:com.tencent.mm:appbrand0/u0a212}', 'app=null'),
    ACTIVITIES.replace('27843:com.tencent.mm:appbrand0', '27843:com.tencent.mm'),
    ACTIVITIES.replace('ActivityRecord{active u0', 'ActivityRecord{missing u0', 1),
])
def test_open_miniapp_rejects_stale_or_wrong_process(monkeypatch, activities):
    phone, _ = load_phone(monkeypatch, activities)
    with pytest.raises(RuntimeError):
        phone.open_miniapp()


POWER = """
  mWakefulness=Awake
  mPlugType=1
  mStayOn=true
  mStayOnWhilePluggedInSetting=3
  mLastWakeTime=45000 (35000 ms ago)
lastUserActivityTime=60000 (20000 ms ago)
lastUserActivityTimeNoChangeLights=79000 (1000 ms ago)
"""


@pytest.mark.parametrize('pid,locked,power,expected', [
    (27843, False, POWER, (60000, 20, True)),
    (27843, False, POWER.replace('45000 (35000', '78000 (2000'), (78000, 2, True)),
    (27843, False, POWER.replace('Setting=3', 'Setting=0'), (60000, 20, False)),
    (27843, True, POWER, None),
    (29003, False, POWER, None),
    (27843, False, POWER.replace('Awake', 'Asleep'), None),
    (27843, False, POWER.replace('mPlugType=1', 'mPlugType=0'), None),
    (27843, False, POWER.replace('lastUserActivityTime=', 'missing='), None),
])
def test_panel_snapshot_requires_active_session_and_known_idle_time(monkeypatch, pid, locked, power, expected):
    phone, _ = load_phone(monkeypatch, ACTIVITIES)
    phone.locked = lambda: locked
    phone.adb = lambda *args: power if args[-1] == 'power' else ACTIVITIES
    assert phone.panel_snapshot(pid) == expected


def test_ssh_transport_uses_only_restricted_operations(monkeypatch):
    from types import SimpleNamespace
    phone, _ = load_phone(monkeypatch, ACTIVITIES)
    module = __import__('sys').modules.get(phone.__class__.__module__)
    # load_phone uses an unregistered module; reload for subprocess substitution.
    spec = importlib.util.spec_from_file_location('ssh_phone', 'scripts/jihuanshe_bridge/phone.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv('JHS_TRANSPORT', 'ssh')
    monkeypatch.setenv('JHS_SSH_CONFIG', '/synthetic/ssh_config')
    monkeypatch.delenv('JHS_ADB_SERIAL', raising=False)
    monkeypatch.delenv('JHS_FRIDA_BINARY', raising=False)
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout=b'ready\n')
    monkeypatch.setattr(module.subprocess, 'run', run)
    phone = module.Phone()
    phone.connect()
    assert calls[-1] == ['ssh', '-F', '/synthetic/ssh_config', '-T', 'jhs-phone', 'ping']
    assert phone.adb('exec-out', 'screencap', '-p', binary=True) == b'ready\n'
    phone.root('cat /proc/123/stat')
    assert calls[-1][-1] == 'proc-stat 123'
    phone.foreground_display('refresh')
    assert calls[-1][-1] == 'foreground-display refresh'
    with pytest.raises(ValueError):
        phone.foreground_display('start; id')
    for command in ['id', 'cat /data/private', 'kill 123; id']:
        with pytest.raises(ValueError):
            phone.root(command)
    with pytest.raises(ValueError):
        phone.ssh('digest', '/data/a;id')
    count = len(calls)
    phone.close()
    assert len(calls) == count  # Stopping the worker cannot remove boot daemons.


def test_reboot_identity_cannot_kill_another_process_with_same_pid(monkeypatch):
    from unittest.mock import Mock
    phone, _ = load_phone(monkeypatch, ACTIVITIES)
    old = {'pid': 123, 'name': 'com.tencent.mm:appbrand0', 'ticks': '456', 'boot': 'old-boot'}
    phone.identity = Mock(return_value={**old, 'boot': 'new-boot'})
    phone.root = Mock()
    phone.kill_owned(old)
    phone.root.assert_not_called()

"""会话检查不查价格，与前台查询互斥，并在离线后退避。"""
import importlib.util
import json
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


def test_on_demand_failure_persists_and_blocks_next_request(module, tmp_path):
    service = module.Worker.__new__(module.Worker)
    service.on_demand, service.directory, service.health = True, tmp_path, {}
    service.execute_query = Mock(return_value={'status': 'done', 'prices': [{'id': 1, 'error': True}]})
    with pytest.raises(RuntimeError):
        service.query('prices.js', {})
    assert (tmp_path / 'request-paused').is_file()
    with pytest.raises(RuntimeError, match='manual review'):
        service.query('prices.js', {})
    assert service.execute_query.call_count == 1


def test_on_demand_budget_survives_restart(module, tmp_path):
    (tmp_path / 'request-budget.json').write_text(json.dumps({
        'day': module.time.strftime('%Y-%m-%d', module.time.gmtime()), 'count': 30}))
    service = module.Worker.__new__(module.Worker)
    service.on_demand, service.directory = True, tmp_path
    service.execute_query = Mock()
    with pytest.raises(RuntimeError, match='budget'):
        service.query('prices.js', {})
    service.execute_query.assert_not_called()


def test_on_demand_idle_does_not_touch_phone(module):
    service = module.Worker.__new__(module.Worker)
    service.on_demand = True
    service.check_session, service.prices = Mock(), Mock()
    stop = Mock()
    stop.wait.side_effect = [False, True]
    service.maintain_session(stop)
    service.update_health(True)
    service.check_session.assert_not_called()
    service.prices.assert_not_called()


@pytest.fixture
def module(monkeypatch):
    monkeypatch.setitem(sys.modules, 'frida', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'frida_tools', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'phone', SimpleNamespace(BASE=Path('scripts/jihuanshe_bridge'), Phone=object))
    spec = importlib.util.spec_from_file_location('bridge_maintenance_test', 'scripts/jihuanshe_bridge/worker.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    monkeypatch.setattr(result, 'rpc', lambda operation: operation())
    return result


@pytest.fixture
def worker(module):
    result = module.Worker.__new__(module.Worker)
    result.lock = threading.Lock()
    result.health_guard = threading.Lock()
    result.last_scan = result.last_display_refresh = float('-inf')
    result.identity = {'pid': 123, 'name': 'com.tencent.mm:appbrand0', 'ticks': '456'}
    result.phone = Mock()
    result.panel_input = 100
    result.panel_started_at = module.time.monotonic()
    result.panel_stopped_at = float('-inf')
    result.phone.panel_snapshot.return_value = (100, 90, True)
    result.phone.identity.return_value = result.identity
    result.script = Mock()
    result.script.exports_sync.query.return_value = {'status': 'done', 'ready': True}
    result.recover = Mock()
    result.pause_background = Mock()
    result.query = Mock()
    result.update_health = Mock()
    result.health = {'ok': True}
    return result


def test_stalled_price_recovers_within_observer_budget(module, worker):
    # 复现两次各等 20 秒，再花 16 秒重建会话的故障。
    elapsed = [0]

    def stuck(code):
        elapsed[0] += 20
        return {'status': 'timeout', 'stage': 'waiting_price'}

    def fresh(code):
        elapsed[0] += 2
        return {'status': 'done', 'prices': [{'id': 7, 'market_price': 1, 'min_price': 1}]}

    worker.script.exports_sync.query.side_effect = stuck
    worker.drop = Mock(side_effect=lambda: setattr(worker, 'script', None))
    initial = worker.script

    def restore():
        elapsed[0] += 16
        worker.script = initial
        worker.script.exports_sync.query.side_effect = fresh
        worker.health = {'ok': False, 'reason': 'recovering'}

    worker.recover.side_effect = restore
    worker.query = module.Worker.query.__get__(worker)
    assert worker.prices([7])['prices'][0].get('market_price') == 1
    worker.recover.assert_called_once()
    assert elapsed[0] < 50
    assert worker.health['ok'] and worker.health['price_checked_at'] > 0


def test_still_stuck_after_rebuild_is_unhealthy_and_bounded(module, worker):
    session = worker.script
    session.exports_sync.query.return_value = {'status': 'timeout', 'stage': 'waiting_price'}
    worker.query = module.Worker.query.__get__(worker)
    worker.drop = Mock(side_effect=lambda: setattr(worker, 'script', None))
    worker.recover.side_effect = lambda: setattr(worker, 'script', session)
    assert worker.prices([7])['prices'] == [{'id': 7, 'error': True}]
    assert session.exports_sync.query.call_count == 2
    worker.recover.assert_called_once()
    assert not worker.health['ok']


def test_live_quote_renews_health_without_duplicate_probe(module, worker):
    worker.phone.wechat_version.return_value = 'same'
    worker.health = {'version': 'same', 'ok': True, 'price_checked_at': 1}
    worker.query.return_value = {'prices': [{'id': 7, 'min_price': None, 'market_price': None}]}
    worker.prices([7])
    worker.health_version_id = 7
    module.Worker.update_health(worker, True)
    assert worker.health['ok']
    worker.query.assert_called_once()


@pytest.mark.parametrize('row', [{'id': 7, 'error': True}, {'id': 7}, {'id': 8}])
def test_bad_quote_does_not_refresh_health(worker, row):
    worker.query.return_value = {'prices': [row]}
    worker.prices([7])
    assert not worker.health.get('price_checked_at')


def test_late_quote_cannot_reverse_transport_loss(worker):
    worker._transport_generation = 1

    def quote(*args):
        worker._transport_generation = None
        worker.health = {'ok': False, 'reason': 'connection'}
        return {'prices': [{'id': 7, 'market_price': 1, 'min_price': 1}]}

    worker.query.side_effect = quote
    worker.prices([7])
    assert worker.health == {'ok': False, 'reason': 'connection'}


def test_scan_replaces_checks_until_idle_and_renews_display(module, worker, monkeypatch):
    now = [100.]
    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    monkeypatch.setattr(module.time, 'time', lambda: 1000 + now[0])
    worker.dark_panel = True
    worker.operation_started = 90
    for second in range(100, 401, 5):
        now[0] = second
        worker.scan_progress()
        assert worker.health['checked_at'] == worker.health['price_checked_at'] == 1000 + second
        assert worker.check_session() is None
    worker.maintenance_progress = 400
    assert worker.watchdog_ready(now=401)
    worker.phone.connect.assert_not_called()
    assert worker.phone.foreground_display.call_count == 11
    now[0] += 10
    assert worker.check_session() is True
    worker.phone.connect.assert_called_once()


def test_late_scan_cannot_restore_disconnected_health(worker):
    worker.health = {'ok': False, 'reason': 'connection', 'checked_at': 100}
    worker.scan_progress()
    assert worker.health == {'ok': False, 'reason': 'connection', 'checked_at': 100}
    assert not worker.scan_recent()


def test_supplemental_scan_must_match_requested_rows(worker):
    worker.listing_details = Mock(return_value={'sellers': [
        dict(seller_id=2, number='A', rarity='R', card_id=1, products=[])]})
    worker.supplemental_batch(1, sellers=[2, 3])
    assert not worker.scan_recent()
    worker.supplemental_batch(1, sellers=[2])
    assert worker.scan_recent()


def test_healthy_session_checks_only_local_js_and_pauses_again(module, worker):
    assert worker.check_session() is True
    worker.script.exports_sync.query.assert_called_once_with(module.SESSION_PROBE)
    worker.script.exports_sync.lifecycle.assert_called_once_with('resume')
    worker.phone.unfreeze.assert_called_once_with(123)
    worker.recover.assert_not_called()
    worker.query.assert_not_called()
    worker.pause_background.assert_called_once()
    assert not worker.lock.locked()


@pytest.mark.parametrize('keep_foreground,ready', [(True, True), (False, True), (True, False)])
def test_recovery_keeps_dedicated_phone_foreground_only_after_success(
        module, monkeypatch, tmp_path, keep_foreground, ready):
    worker = module.Worker.__new__(module.Worker)
    worker.keep_foreground = keep_foreground
    worker.last_failure = 0
    worker.sleep_file = tmp_path / 'restore-sleep'
    worker.phone = Mock()
    worker.phone.user_unlocked.return_value = True
    worker.phone.locked.return_value = False
    worker.phone.asleep.return_value = True
    worker.phone.open_miniapp.return_value = 123
    worker.phone.identity.return_value = {'pid': 123}
    worker.phone.root.return_value = next(iter(module.SUPPORTED_RUNTIME_SHA256)) + ' runtime'
    worker.drop = Mock()
    worker.save_identity = Mock()
    worker.java = ''
    probe, script, session, device, manager = (Mock() for _ in range(5))
    probe.exports_sync.path.return_value = '/runtime.so'
    script.exports_sync.init.return_value = {'ready': ready}
    session.create_script.side_effect = [probe, script]
    device.attach.return_value = session
    manager.add_remote_device.return_value = device
    monkeypatch.setattr(module.frida, 'get_device_manager', lambda: manager, raising=False)
    if ready:
        worker.recover()
    else:
        with pytest.raises(RuntimeError, match='business context unavailable'):
            worker.recover()
    keys = [call.args[-1] for call in worker.phone.adb.call_args_list]
    assert ('3' not in keys) is (keep_foreground and ready)
    assert ('223' not in keys) is (keep_foreground and ready)
    if keep_foreground and ready:
        assert worker.sleep_file.exists()  # 停用专用模式后仍能恢复之前的息屏状态。
    else:
        assert not worker.sleep_file.exists()


def test_product_pagination_checks_complete_count_and_identity(worker):
    product = {'id': 4404, 'name': 'EX 复刻版 特典卡', 'version_count': 2, 'sample_version_ids': [1, 2]}
    def query(template, payload):
        if template == 'product-for-version.js':
            return {'product': product}
        page = payload['page']
        return {'product': product if page == 1 else None, 'total': 3, 'last_page': 2,
                'current_page': page, 'entries': [{'id': page, 'number': '无编号', 'object_type': 'card'}]}
    worker.query.side_effect = query
    result = worker.product_versions(4404)
    assert [r['id'] for r in result['versions']] == [1, 2]
    assert all(r['pack'] == product for r in result['versions'])
    product['sample_version_ids'] = [998, 999]
    with pytest.raises(ValueError, match='filter_ignored'):
        worker.product_versions(4404)


@pytest.mark.parametrize('change', [{'total': 3}, {'current_page': 1}, {'entries': [{'id': 1}]}])
def test_product_inconsistent_pagination_is_never_importable(worker, change):
    first = {'product': {'id': 4404}, 'total': 2, 'last_page': 2, 'current_page': 1, 'entries': [{'id': 1}]}
    second = {**first, 'current_page': 2, 'entries': [{'id': 2}], **change}
    worker.query.side_effect = [first, second]
    with pytest.raises(ValueError):
        worker.product_versions(4404)


def test_running_query_skips_background_check(worker):
    with worker.lock:
        assert worker.check_session() is None
        worker.phone.connect.assert_not_called()
        worker.recover.assert_not_called()
        worker.pause_background.assert_not_called()


def test_panel_lease_renews_only_for_healthy_session(worker):
    worker.dark_panel = True
    assert worker.check_session() is True
    worker.phone.foreground_display.assert_called_once_with('refresh')
    worker.phone.foreground_display.reset_mock()
    worker.phone.connect.side_effect = RuntimeError('offline')
    assert worker.check_session() is False
    worker.phone.foreground_display.assert_not_called()


def test_idle_phone_retries_when_first_panel_monitor_did_not_start(worker):
    worker.dark_panel = True
    worker.panel_input = None
    worker.phone.panel_snapshot.return_value = (100, 40, False)
    worker.maintain_display('start')
    assert worker.check_session() is True
    assert [c.args[0] for c in worker.phone.foreground_display.call_args_list] == ['start', 'start']


def test_manual_wake_then_idle_rearms_without_recovering_session(module, worker, monkeypatch):
    worker.dark_panel = True
    now = [50.]
    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    actions = []
    # 手机端 stop 最多等 5 秒才释放旧监护锁，过早 start 只会续上旧租约。
    for elapsed, stamp, idle in [(0, 200, 1), (2, 200, 3), (15, 300, 2), (40, 300, 27)]:
        now[0] = 50 + elapsed
        worker.phone.panel_snapshot.return_value = (stamp, idle, elapsed < 5)
        assert worker.check_session() is True
        actions.extend(c.args[0] for c in worker.phone.foreground_display.call_args_list)
        worker.phone.foreground_display.reset_mock()
        if elapsed < 40:
            assert 'start' not in actions
    assert actions == ['stop', 'start']
    worker.recover.assert_not_called()


def test_no_dark_panel_outside_session_and_lock_has_time_to_release(module, worker, monkeypatch):
    worker.dark_panel = True
    now = [200.]
    monkeypatch.setattr(module.time, 'monotonic', lambda: now[0])
    worker.phone.panel_snapshot.return_value = None
    worker.maintain_display('refresh')
    worker.phone.panel_snapshot.assert_called_once_with(123)
    worker.phone.foreground_display.assert_called_once_with('stop')
    worker.phone.panel_snapshot.return_value = (300, 90, True)
    now[0] += 4
    worker.maintain_display('refresh')
    worker.phone.foreground_display.assert_called_once_with('stop')
    now[0] += 3
    worker.maintain_display('refresh')
    worker.phone.foreground_display.assert_called_with('start')


def test_recovery_releases_monitor_left_by_previous_worker(worker):
    worker.dark_panel = True
    worker.panel_input = None
    worker.phone.panel_snapshot.return_value = (300, 2, True)
    worker.maintain_display('start')
    worker.phone.foreground_display.assert_called_once_with('stop')


def test_stale_stay_on_setting_cannot_hide_expired_lease(module, worker, monkeypatch):
    worker.dark_panel = True
    monkeypatch.setattr(module.time, 'monotonic', lambda: worker.panel_started_at + 121)
    worker.maintain_display('refresh')
    worker.phone.foreground_display.assert_called_once_with('start')


def test_panel_failure_preserves_a_working_price_session(worker):
    worker.dark_panel = True
    worker.phone.foreground_display.side_effect = RuntimeError('panel unavailable')
    assert worker.check_session() is True
    worker.recover.assert_not_called()


@pytest.mark.parametrize('failure', ['missing', 'reused_pid', 'logged_out', 'timeout', 'detached'])
def test_stale_context_recovers_once_then_checks_again(worker, failure):
    original_script = worker.script
    if failure == 'missing':
        worker.script = None
        worker.identity = None
    elif failure == 'reused_pid':
        worker.phone.identity.return_value = {**worker.identity, 'ticks': 'new-process'}
    elif failure == 'logged_out':
        worker.script.exports_sync.query.return_value = {'status': 'done', 'ready': False}
    elif failure == 'timeout':
        worker.script.exports_sync.query.return_value = {'status': 'timeout'}
    else:
        worker.script.exports_sync.query.side_effect = RuntimeError('detached')

    def recover():
        worker.script = original_script
        worker.identity = {'pid': 456}
        worker.script.exports_sync.query.side_effect = None
        worker.script.exports_sync.query.return_value = {'status': 'done', 'ready': True}
    worker.recover.side_effect = recover
    assert worker.check_session() is True
    worker.recover.assert_called_once()
    worker.pause_background.assert_called_once()
    worker.query.assert_not_called()
    assert not worker.lock.locked()


def test_offline_does_not_wake_phone_or_restart_context(worker, caplog):
    worker.phone.connect.side_effect = RuntimeError('private detail')
    assert worker.check_session() is False
    worker.recover.assert_not_called()
    worker.pause_background.assert_not_called()
    worker.script.exports_sync.query.assert_not_called()
    assert 'private detail' not in caplog.text
    assert not worker.lock.locked()


def test_failed_recovery_does_not_retry_in_same_cycle(worker):
    worker.script = None
    worker.recover.side_effect = RuntimeError('unavailable')
    assert worker.check_session() is False
    worker.recover.assert_called_once()
    assert not worker.lock.locked()


def test_maintenance_retries_quickly_and_retries_busy_check(worker):
    worker.check_session = Mock(side_effect=[False, False, False, False, True, None])
    waits = []
    class Stop:
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) == 7
    worker.maintain_session(Stop())
    assert waits == [10, 5, 5, 5, 5, 10, 1]
    assert worker.check_session.call_count == 6


def test_ssh_reconnect_interrupts_failed_check_wait(module, worker, monkeypatch):
    clock, checks = [0.0], []
    monkeypatch.setattr(module.time, 'monotonic', lambda: clock[0])
    worker.phone.transport = 'ssh'
    worker._transport_generation = 'original'
    worker.health = {'ok': False}
    def generation():
        if not checks or clock[0] < checks[0] + 2:
            return 'original'
        return None if clock[0] < checks[0] + 7 else 'reconnected'
    worker.phone.tunnel_generation.side_effect = generation
    def check():
        checks.append(clock[0])
        return False
    worker.check_session = Mock(side_effect=check)
    class Stop:
        def is_set(self):
            return bool(checks and checks[-1] >= checks[0] + 7)
        def wait(self, seconds):
            if self.is_set():
                return True
            clock[0] += seconds
            return False
    worker.maintain_session(Stop())
    assert 7 <= checks[-1] - checks[0] <= 8
    assert worker.last_failure == float('-inf')
    assert worker.health['ok'] is False
    assert worker.health['reason'] == 'recovering'


def test_missing_ssh_listener_fails_without_waiting_for_ssh(worker):
    worker.phone.transport = 'ssh'
    worker.phone.tunnel_generation.return_value = None
    assert worker.check_session() is False
    worker.phone.connect.assert_not_called()
    worker.recover.assert_not_called()
    assert not worker.lock.locked()


def test_replaced_listener_interrupts_wait_even_without_observed_disconnect(worker):
    worker.phone.transport = 'ssh'
    worker._transport_generation = 'old'
    worker.phone.tunnel_generation.return_value = 'new'
    worker.last_failure = 100
    stop = Mock()
    stop.wait.return_value = False
    assert worker.wait_for_check(stop, 120) is False
    stop.wait.assert_called_once_with(0)
    assert worker.health['ok'] is False


@pytest.mark.parametrize('reason,expected', [('price', 5), ('awaiting_unlock', 30),
                                          ('runtime_unsupported', 30), ('connection', 30)])
def test_retry_respects_price_failure_and_user_action(worker, reason, expected):
    worker.health = {'ok': False, 'reason': reason}
    worker.check_session = Mock(return_value=True)
    stop = Mock()
    stop.wait.side_effect = [False, True]
    worker.maintain_session(stop)
    assert stop.wait.call_args_list[-1].args == (expected,)


def test_stop_interrupts_wait_without_checking(worker):
    stop = threading.Event()
    stop.set()
    worker.check_session = Mock()
    worker.maintain_session(stop)
    worker.check_session.assert_not_called()


def test_watchdog_rejects_stalled_maintenance_and_request(module, worker):
    worker.maintenance_progress = 100
    worker.operation_started = None
    assert worker.watchdog_ready(now=200)
    assert not worker.watchdog_ready(now=401)
    worker.maintenance_progress = 400
    worker.operation_started = 100
    assert not worker.watchdog_ready(now=401)
    worker.operation_started = None
    assert worker.watchdog_ready(now=401)


def test_unexpected_check_error_does_not_kill_maintenance(worker):
    worker.check_session = Mock(side_effect=[RuntimeError('synthetic failure'), True])
    worker.health = {}
    waits = []
    class Stop:
        def wait(self, seconds):
            waits.append(seconds)
            return len(waits) == 3
    worker.maintain_session(Stop())
    assert worker.check_session.call_count == 2
    assert max(waits) <= 120


@pytest.mark.parametrize('saved', ['{', '{"pid":123}', '{"pid":123,"name":"other","ticks":"1"}'])
def test_interrupted_identity_write_does_not_prevent_restart(module, monkeypatch, tmp_path, saved):
    monkeypatch.setenv('JHS_STATE_DIR', str(tmp_path))
    (tmp_path / 'phone-session.json').write_text(saved)
    (tmp_path / 'bridges').mkdir()
    (tmp_path / 'bridges/java.js').write_text('const bridge = {};')
    module.frida_tools.__file__ = str(tmp_path / '__init__.py')
    instance = module.Worker()
    assert instance.identity is None
    identity = {'pid': 123, 'name': 'com.tencent.mm:appbrand0', 'ticks': '456'}
    instance.identity = identity
    instance.save_identity()
    assert json.loads(instance.state_file.read_text()) == identity
    assert not instance.state_file.with_suffix('.tmp').exists()


def test_probe_evaluates_without_network_or_exposing_token(module):
    harness = r'''
const vm=require('vm'),assert=require('assert');
const source=JSON.parse(process.argv[1]);
for(const loggedIn of [true,false]){
  const page={require(){return {cloudRequest(){throw Error('network must not be called');}};},
    getApp(){return {globalData:{jwt:loggedIn?'secret-never-return':''}};}};
  assert.equal(JSON.parse(vm.runInNewContext(source,page)).status,'started');
  assert.deepEqual(page.__codexJhsFastProbe,{status:'done',ready:loggedIn});
  assert(!JSON.stringify(page.__codexJhsFastProbe).includes('secret-never-return'));
}
const empty={};vm.runInNewContext(source,empty);
assert.equal(empty.__codexJhsFastProbe.ready,false);
'''
    result = subprocess.run(['node', '-e', harness, json.dumps(module.SESSION_PROBE)],
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_main_stops_maintenance_before_closing_phone(module, monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, 'fcntl', SimpleNamespace(flock=Mock(), LOCK_EX=1, LOCK_NB=2))
    monkeypatch.setenv('JHS_STATE_DIR', str(tmp_path))
    monkeypatch.setenv('JHS_ACCESS_TOKEN', 'test-only-key-with-more-than-32-characters')
    monkeypatch.setattr(module.signal, 'signal', Mock())
    started, stopped = threading.Event(), threading.Event()
    service = Mock()
    def maintain(stop):
        started.set()
        assert stop.wait(2)
        stopped.set()
    service.maintain_session.side_effect = maintain
    service.close.side_effect = lambda: stopped.is_set() or pytest.fail('phone closed before maintenance stopped')
    server = Mock()
    server.serve_forever.side_effect = lambda: started.wait(2) or pytest.fail('maintenance not started')
    monkeypatch.setattr(module, 'Worker', lambda: service)
    monkeypatch.setattr(module, 'create_server', lambda *args: server)
    module.main()
    service.warmup.assert_called_once()
    service.close.assert_called_once()
    assert stopped.is_set()

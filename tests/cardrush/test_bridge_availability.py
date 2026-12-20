"""可用率必须保留缺测、价格错误和过期快照，不能用进程存活充数。"""
import importlib.util
import io
import json

import pytest


@pytest.fixture
def module():
    spec = importlib.util.spec_from_file_location('availability_test', 'scripts/jihuanshe_bridge/availability.py')
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


def test_missing_samples_are_unknown_and_duplicates_do_not_inflate_rate(module):
    metadata = {'started_at': 100, 'ends_at': 160}
    rows = [{'kind': 'health', 'slot': 0, 'ok': True},
            {'kind': 'health', 'slot': 0, 'ok': True},
            {'kind': 'health', 'slot': 1, 'ok': False, 'reason': 'connection'},
            {'kind': 'health', 'slot': 2, 'ok': False, 'reason': 'recovering'},
            {'kind': 'health', 'slot': 5, 'ok': True},
            {'kind': 'health', 'slot': 6, 'ok': True}]
    report = module.summarize(metadata, rows, now=160)
    assert report['complete']
    assert report['health']['success'] == 2
    assert report['health']['failed'] == 2
    assert report['health']['unknown'] == 2
    assert report['health']['observed_success_percent'] == 50
    assert report['health']['longest_failed_run_slots'] == 2
    assert report['price']['unknown'] == 1
    assert report['price']['observed_success_percent'] is None


def test_late_samples_do_not_fill_unobserved_time(module):
    rows = [{'kind': 'health', 'slot': 0, 'finished_at': 100, 'ok': True},
            {'kind': 'health', 'slot': 1, 'finished_at': 119, 'ok': True},
            {'kind': 'health', 'slot': 2, 'finished_at': 120, 'ok': False}]
    report = module.summarize({'started_at': 100, 'ends_at': 130}, rows, now=130)
    assert report['health']['unknown'] == 0  # 每个桶都存在采样，但中间仍有未覆盖的时间。
    assert report['health']['estimated_seconds'] == {'available': 11, 'unavailable': 10, 'unknown': 9}
    assert report['health']['estimated_availability_percent'] == 36.6667


@pytest.mark.parametrize('body,kind,expected', [
    ({'ok': True, 'checked_at': 999, 'price_checked_at': 999, 'reason': 'ready'}, 'health', True),
    ({'ok': True, 'checked_at': 800, 'price_checked_at': 999, 'reason': 'ready'}, 'health', False),
    ({'ok': True, 'checked_at': 999, 'price_checked_at': 700, 'reason': 'ready'}, 'health', False),
    ({'ok': False, 'reason': 'private-detail'}, 'health', False),
    ({'prices': [{'id': 119467, 'min_price': None, 'market_price': None}]}, 'price', True),
    ({'prices': [{'id': 119467, 'error': True}]}, 'price', False),
    ({'prices': [{'id': 123, 'min_price': 1, 'market_price': 2}]}, 'price', False),
])
def test_probe_checks_business_result_without_recording_body(module, monkeypatch, body, kind, expected):
    monkeypatch.setattr(module.urllib.request, 'urlopen',
                        lambda *a, **k: io.BytesIO(json.dumps(body).encode()))
    result = module.probe('http://127.0.0.1:1', 'synthetic-secret', kind, 119467, now=lambda: 1000)
    assert result['ok'] is expected
    assert not {'prices', 'checked_at', 'price_checked_at'} & result.keys()
    assert 'synthetic-secret' not in json.dumps(result)
    assert 'private-detail' not in json.dumps(result)


def test_idle_probe_skips_are_visible_and_never_pass_as_real_prices(module, monkeypatch):
    def respond(request, **kwargs):
        assert json.loads(request.data)['idle_probe'] is True
        return io.BytesIO(b'{"deferred":"scan"}')
    monkeypatch.setattr(module.urllib.request, 'urlopen', respond)
    row = module.probe('http://127.0.0.1:1', 'synthetic', 'price', 7)
    assert row['ok'] is None
    rows = [dict(row, kind='price', slot=0), dict(kind='price', slot=1, ok=False)]
    report = module.summarize({'started_at': 0, 'ends_at': 120}, rows, now=120)['price']
    assert report['success'] == 0 and report['failed'] == 1 and report['unknown'] == 1
    assert report['deferred_in_unknown'] == {'deferred_scan': 1}


@pytest.mark.parametrize('outcome', [True, False, None])
def test_busy_slot_retries_only_deferrals_and_counts_one_result(module, monkeypatch, outcome):
    now = [100.]
    monkeypatch.setattr(module.time, 'time', lambda: now[0])
    monkeypatch.setattr(module.time, 'sleep', lambda delay: now.__setitem__(0, now[0] + delay))
    calls = []

    def sample(*args):
        calls.append(now[0])
        ok = outcome if len(calls) > 1 else None
        return dict(ok=ok, reason='deferred_busy' if ok is None else 'ready' if ok else 'price',
                    latency_seconds=.1)
    monkeypatch.setattr(module, 'probe', sample)
    row = module.sample_slot('url', 'synthetic', 'price', 7, 160)
    assert len(calls) == (4 if outcome is None else 2)
    assert row['ok'] is outcome and row['first_deferred'] == 'deferred_busy'
    assert row['latency_seconds'] == .1 and now[0] <= 110
    report = module.summarize({'started_at': 100, 'ends_at': 160},
                              [dict(row, kind='price', slot=0)], now=160)['price']
    assert report['success'] == int(outcome is True)
    assert report['unknown'] == int(outcome is None)
    assert report['initial_deferred'] == {'deferred_busy': 1}


def test_recent_scan_is_separate_from_actual_price_slots(module, monkeypatch):
    data = {'ok': True, 'checked_at': 999, 'price_checked_at': 999,
            'scan_checked_at': 999, 'reason': 'ready'}
    monkeypatch.setattr(module.urllib.request, 'urlopen',
                        lambda *a, **k: io.BytesIO(json.dumps(data).encode()))
    recent = module.probe('http://127.0.0.1:1', 'synthetic', 'health', 7, now=lambda: 1000)
    older = module.probe('http://127.0.0.1:1', 'synthetic', 'health', 7, now=lambda: 1010)
    rows = [dict(row, kind='health', slot=i) for i, row in enumerate([recent, older])]
    report = module.summarize({'started_at': 1000, 'ends_at': 1020}, rows, now=1020)
    assert report['health']['recent_scan_samples'] == 1
    assert report['price']['success'] == 0 and report['price']['unknown'] == 1


def test_unreachable_worker_is_failed_sample(module, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError('sensitive details must not be recorded')
    monkeypatch.setattr(module.urllib.request, 'urlopen', fail)
    result = module.probe('http://127.0.0.1:1', 'synthetic-secret', 'health', 119467)
    assert result['ok'] is False
    assert result['reason'] == 'http'
    assert 'sensitive' not in json.dumps(result)


def test_incomplete_log_line_does_not_count_as_success(module, tmp_path):
    path = tmp_path / 'samples.jsonl'
    path.write_text('{"kind":"health","slot":0,"ok":true}\n{"kind":', encoding='utf-8')
    assert len(module.read_rows(path)) == 1

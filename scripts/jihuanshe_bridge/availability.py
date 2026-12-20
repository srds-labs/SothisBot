"""独立于桥接进程的限时可用率采样；只记录状态，不保存凭据或价格正文。"""
import argparse
import json
import math
import os
import threading
import time
import urllib.error
import urllib.request
from collections import Counter
from pathlib import Path

INTERVALS = {'health': 10, 'price': 60}
DEFERRED = ('deferred_busy', 'deferred_scan')
PRICE_TIMEOUT = 50


def probe(base_url, token, kind, version_id, *, now=time.time):
    started = time.monotonic()
    payload = None if kind == 'health' else json.dumps({'version_ids': [version_id], 'idle_probe': True}).encode()
    request = urllib.request.Request(
        base_url + ('/v1/health' if kind == 'health' else '/v1/prices'), data=payload,
        headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    result = {'ok': False, 'reason': 'http'}
    try:
        with urllib.request.urlopen(request, timeout=5 if kind == 'health' else PRICE_TIMEOUT) as response:
            body = json.loads(response.read(65536))
        if kind == 'health':
            fresh = (0 <= now() - body.get('checked_at', 0) <= 90
                     and 0 <= now() - body.get('price_checked_at', 0) <= 180)
            result['ok'] = body.get('ok') is True and fresh
            scan = body.get('scan_checked_at')
            if result['ok'] and isinstance(scan, (float, int)) and 0 <= now() - scan < INTERVALS['health']:
                result['recent_scan'] = True
            allowed = {'ready', 'recovering', 'connection', 'session', 'price', 'maintenance',
                       'awaiting_unlock', 'runtime_unsupported', 'runtime_unavailable', 'business_context'}
            result['reason'] = body.get('reason') if body.get('reason') in allowed else 'not_ready'
            if body.get('ok') is True and not fresh:
                result['reason'] = 'stale'
        elif body.get('deferred') in ('scan', 'busy'):
            result.update(ok=None, reason='deferred_' + body['deferred'])
        else:
            rows = body.get('prices', [])
            result['ok'] = (len(rows) == 1 and rows[0].get('id') == version_id
                            and not rows[0].get('error')
                            and all(k in rows[0] for k in ('min_price', 'market_price')))
            result['reason'] = 'ready' if result['ok'] else 'price'
    except urllib.error.HTTPError as error:
        result['http_status'] = error.code
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {**result, 'latency_seconds': round(time.monotonic() - started, 3)}


def sample_slot(base_url, token, kind, version_id, slot_end):
    """只重试还没碰手机的让路响应，给实查留出完整的 50 秒。"""
    started = time.time()
    result = probe(base_url, token, kind, version_id)
    first = result['reason']
    if kind == 'price' and first in DEFERRED:
        result['first_deferred'] = first
        for delay in (2, 3, 3):
            if result['reason'] not in DEFERRED or time.time() + delay + PRICE_TIMEOUT > slot_end:
                break
            time.sleep(delay)
            if time.time() + PRICE_TIMEOUT > slot_end:
                break
            started = time.time()
            result = probe(base_url, token, kind, version_id)
            result['first_deferred'] = first
    return dict(result, started_at=started, finished_at=time.time())


def summarize(metadata, rows, *, now=None):
    end = min(metadata['ends_at'], time.time() if now is None else now)
    duration = max(0, end - metadata['started_at'])
    report = {'started_at': metadata['started_at'], 'ends_at': metadata['ends_at'],
              'observed_until': end, 'complete': end >= metadata['ends_at'], 'duration_seconds': duration}
    for kind, interval in INTERVALS.items():
        expected = math.ceil(duration / interval)
        slots = {row['slot']: row for row in rows if row.get('kind') == kind
                 and type(row.get('slot')) is int and 0 <= row['slot'] < expected}
        deferred = Counter()
        if kind == 'price':
            initial = Counter(row['first_deferred'] for row in slots.values()
                              if row.get('first_deferred') in DEFERRED)
            for slot, row in list(slots.items()):
                if row.get('ok') is None and row.get('reason') in DEFERRED:
                    deferred[row['reason']] += 1
                    del slots[slot]
        good = sum(row.get('ok') is True for row in slots.values())
        failures = Counter(row.get('reason', 'unknown') for row in slots.values() if row.get('ok') is not True)
        longest = run = 0
        for slot in range(expected):
            if slot in slots and slots[slot].get('ok') is not True:
                run += 1
                longest = max(longest, run)
            else:
                run = 0
        report[kind] = {
            'interval_seconds': interval, 'expected': expected, 'success': good,
            'failed': len(slots) - good, 'unknown': expected - len(slots),
            'observed_success_percent': round(100 * good / len(slots), 4) if slots else None,
            'coverage_percent': round(100 * len(slots) / expected, 4) if expected else None,
            'success_percent_including_unknown_as_not_success': round(100 * good / expected, 4) if expected else None,
            'longest_failed_run_slots': longest, 'failure_reasons': dict(failures),
        }
        if kind == 'price':
            report[kind]['deferred_in_unknown'] = dict(deferred)
            report[kind]['initial_deferred'] = dict(initial)
        if kind == 'health':
            report[kind]['recent_scan_samples'] = sum(
                r.get('ok') is True and r.get('recent_scan') is True for r in slots.values())
            # 每份快照最多代表之后一个采样周期；延迟/重启留下的空档不能被补采填平。
            timeline = sorted((r for r in slots.values() if isinstance(r.get('finished_at'), (int, float))
                               and metadata['started_at'] <= r['finished_at'] <= end),
                              key=lambda r: r['finished_at'])
            seconds = {'available': 0.0, 'unavailable': 0.0}
            for index, row in enumerate(timeline):
                following = timeline[index + 1]['finished_at'] if index + 1 < len(timeline) else end
                span = max(0, min(end, following, row['finished_at'] + interval) - row['finished_at'])
                seconds['available' if row.get('ok') is True else 'unavailable'] += span
            seconds['unknown'] = max(0, duration - sum(seconds.values()))
            report[kind]['estimated_seconds'] = {key: round(value, 3) for key, value in seconds.items()}
            report[kind]['estimated_availability_percent'] = (
                round(100 * seconds['available'] / duration, 4) if duration else None)
    return report


def read_rows(path):
    rows = []
    if path.exists():
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    rows.append(row)
            except ValueError:
                pass  # 意外退出的半行不算成功，报告中保留对应缺测。
    return rows


def write_json(path, data):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def observe(directory, duration, base_url, version_id):
    import fcntl
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (directory / 'observer.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        meta_path = directory / 'metadata.json'
        if meta_path.exists():
            metadata = json.loads(meta_path.read_text(encoding='utf-8'))
            if metadata['base_url'] != base_url or metadata['version_id'] != version_id:
                raise ValueError('observation configuration changed')
        else:
            started = time.time()
            metadata = {'started_at': started, 'ends_at': started + duration,
                        'base_url': base_url, 'version_id': version_id}
            write_json(meta_path, metadata)
        token = os.environ['JHS_ACCESS_TOKEN']
        samples = directory / 'samples.jsonl'
        rows = read_rows(samples)
        written = {(r.get('kind'), r.get('slot')) for r in rows}
        write_lock = threading.Lock()

        def sample(kind):
            interval = INTERVALS[kind]
            while time.time() < metadata['ends_at']:
                slot = int((time.time() - metadata['started_at']) // interval)
                if (kind, slot) not in written:
                    slot_end = min(metadata['ends_at'], metadata['started_at'] + (slot + 1) * interval)
                    row = {'kind': kind, 'slot': slot,
                           **sample_slot(base_url, token, kind, version_id, slot_end)}
                    with write_lock:
                        with samples.open('a', encoding='utf-8') as stream:
                            stream.write(json.dumps(row, separators=(',', ':')) + '\n')
                            stream.flush()
                            os.fsync(stream.fileno())
                        written.add((kind, slot))
                        rows.append(row)
                        write_json(directory / 'report.json', summarize(metadata, rows))
                next_at = min(metadata['ends_at'], metadata['started_at'] + (slot + 1) * interval)
                time.sleep(max(0, next_at - time.time()))

        # HTTP 健康采样不受实际查价阻塞；两者各自只有一个请求在途。
        threads = [threading.Thread(target=sample, args=(kind,)) for kind in INTERVALS]
        for thread in threads:
            thread.start()
        while any(thread.is_alive() for thread in threads):
            for thread in threads:
                thread.join(timeout=1)
            if time.time() < metadata['ends_at'] and not all(thread.is_alive() for thread in threads):
                os._exit(1)  # 交给 systemd 重启；沿用固定窗口，缺测不补成成功。
        write_json(directory / 'report.json', summarize(metadata, rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    parser.add_argument('--duration', type=int, default=86400)
    parser.add_argument('--port', type=int, default=8791)
    parser.add_argument('--version-id', type=int, default=119467)
    args = parser.parse_args()
    if not 1 <= args.duration <= 7 * 86400 or not 1 <= args.port <= 65535 or args.version_id <= 0:
        parser.error('invalid observation parameters')
    os.umask(0o077)
    observe(args.directory, args.duration, f'http://127.0.0.1:{args.port}', args.version_id)


if __name__ == '__main__':
    main()

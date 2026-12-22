"""使用真实环回 HTTP 验证鉴权及参数边界，不需要连接手机。"""
import importlib.util
import json
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest


@pytest.fixture
def bridge(monkeypatch):
    base = Path('scripts/jihuanshe_bridge')
    monkeypatch.setitem(sys.modules, 'frida', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'frida_tools', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'phone', SimpleNamespace(BASE=base, Phone=object))
    spec = importlib.util.spec_from_file_location('bridge_http_test', base / 'worker.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_on_demand_rejects_scans_and_idle_probes(bridge):
    worker = SimpleNamespace(on_demand=True, lock=threading.Lock())
    server = bridge.create_server(worker, 'synthetic-test-token', 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}',
                          headers={'Authorization': 'Bearer synthetic-test-token'}) as client:
            for path, body in [('/v1/prices', {'idle_probe': True, 'version_ids': [1]}),
                               ('/v1/listings', {}), ('/v1/listing-details', {}),
                               ('/v1/products', {})]:
                response = client.post(path, json=body)
                assert response.status_code == 503
                assert response.json() == {'error': 'on_demand_only'}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_bridge_limits_requests_and_preserves_safe_errors(bridge):
    module = bridge
    calls = []
    class Worker:
        lock = threading.Lock()
        def versions(self, name, **options):
            calls.append((name, options) if options else name)
            return {'versions': []}
        def prices(self, ids):
            raise RuntimeError('private upstream details must not escape')
        def listings(self, version_id, pages, *, prefetch=False):
            if prefetch:
                return {'prefetched_pages': []}
            return {'pages': [{'current_page': p, 'entries': []} for p in pages]}
        def listing_details(self, version_id, seller_ids):
            return {'sellers': []}
        def product_versions(self, pack_id):
            return {'product': {'id': pack_id}, 'versions': []}
        def product_for_version(self, version_id):
            return {'product': {'id': 4404}}
        def products(self, keyword):
            return {'products': [{'id': 4404, 'name': keyword}]}
    server = module.create_server(Worker(), 'test-bridge-key', 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', trust_env=False) as client:
            body = {'name_jp': '原石の皇脈'}
            assert client.post('/v1/versions', json=body).status_code == 401
            client.headers['Authorization'] = 'Bearer test-bridge-key'
            assert client.post('/v1/versions', json=body).json() == {'versions': []}
            assert calls == ['原石の皇脈']
            assert client.post('/v1/versions', json={**body, 'game_sub_key': 'sc'}).status_code == 200
            assert calls[-1] == ('原石の皇脈', {'game_sub_key': 'sc'})
            for partition in ('tcg', 'arbitrary', 1, [], None):
                assert client.post('/v1/versions', json={**body, 'game_sub_key': partition}).status_code == 400
            assert client.post('/v1/product-versions', json={'pack_id': 4404}).json()['product']['id'] == 4404
            assert client.post('/v1/product-for-version', json={'version_id': 119467}).status_code == 200
            assert client.post('/v1/products', json={'keyword': 'EX'}).json()['products'][0]['name'] == 'EX'
            assert client.post('/v1/products', json={'keyword': 1}).status_code == 400
            for bad in [True, 0, -1, '4404', 2**53]:
                assert client.post('/v1/product-versions', json={'pack_id': bad}).status_code == 400
                assert client.post('/v1/product-for-version', json={'version_id': bad}).status_code == 400
            for ids in ([1, 1], [True], [-1], [1.5], [], list(range(1, 22)), [[1]]):
                assert client.post('/v1/prices', json={'version_ids': ids}).status_code == 400
            assert client.post('/v1/versions', json={'name_jp': ' '}).status_code == 400
            assert client.post('/v1/versions', content='x' * 8193).status_code == 400
            assert client.post('/execute', json=body).status_code == 404
            assert client.post('/v1/listings', json={'card_version_id': 1, 'pages': [1, 2]}).status_code == 200
            first = {'card_version_id': 1, 'pages': [1], 'prefetch': True}
            assert client.post('/v1/listings', json=first).json() == {'prefetched_pages': []}
            for invalid in ({'prefetch': 1}, {'prefetch': 'true'}, {'pages': [2]}, {'pages': [1, 2]}):
                assert client.post('/v1/listings', json={**first, **invalid}).status_code == 400
            for invalid in ({'background': 1}, {'background': True},
                            {'background': True, 'number': 'A', 'rarity': 'R', 'card_id': True}):
                assert client.post('/v1/listings', json={**first, **invalid}).status_code == 400
            for pages in ([0], [True], [101], [1, 1], list(range(1, 7))):
                assert client.post('/v1/listings', json={'card_version_id': 1, 'pages': pages}).status_code == 400
            assert client.post('/v1/listing-details', json={'card_version_id': 1, 'seller_ids': [2]}).status_code == 200
            for sellers in ([0], [True], [2, 2], list(range(1, 7))):
                assert client.post('/v1/listing-details', json={'card_version_id': 1, 'seller_ids': sellers}).status_code == 400
            failed = client.post('/v1/prices', json={'version_ids': [1]})
            assert failed.status_code == 503 and failed.json() == {'error': 'unavailable'}
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_idle_batches_and_foreground_handoff(bridge):
    version = dict(card_version_id=7, number='A', rarity='R', card_id=3)
    first = {'pages': [dict(current_page=1, last_page=1, total=41, entries=[
        dict(card_version_id=7, seller_user_id=i, min_price=i, quantity=1) for i in range(1, 42)])]}
    started = threading.Event()
    batches = []

    class Worker:
        lock = threading.Lock()
        interrupt = False
        recent = False

        def scan_recent(self):
            return self.recent

        def prices(self, ids):
            return {'prices': ids}

        def background_listings(self, card, waiting):
            def read(payload):
                ids = payload['seller_ids']
                batches.append(ids)
                if self.interrupt:
                    started.set()
                    end = time.monotonic() + 3
                    while not waiting() and time.monotonic() < end:
                        time.sleep(.01)
                return {'sellers': [dict(seller_id=i, number='A', rarity='R', card_id=3,
                    products=[dict(price=33, remark='日版', quantity=1)] if i == 28 else []) for i in ids]}
            return bridge.collect_market(card, first, read, waiting, lambda: None)

    worker = Worker()
    server = bridge.create_server(worker, 'synthetic', 0)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{server.server_port}', trust_env=False,
                          headers={'Authorization': 'Bearer synthetic'}) as client, ThreadPoolExecutor(1) as pool:
            def scan():
                return client.post('/v1/listings', json=dict(version, pages=[1], background=True, prefetch=True)).json()
            assert len(scan()['prefetched_sellers']) == 32
            assert len(batches) == 7 and batches[-1] == [31, 32]
            idle = {'version_ids': [7], 'idle_probe': True}
            worker.recent = True
            assert client.post('/v1/prices', json=idle).json() == {'deferred': 'scan'}
            worker.recent = False
            assert client.post('/v1/prices', json=idle).json() == {'prices': [7]}
            batches.clear()
            worker.interrupt = True
            pending = pool.submit(scan)
            assert started.wait(2)
            assert client.post('/v1/prices', json=idle).json() == {'deferred': 'busy'}
            assert client.post('/v1/prices', json={'version_ids': [7]}).json() == {'prices': [7]}
            result = pending.result(timeout=4)
            assert result['yielded'] is True and len(result['prefetched_sellers']) == 5
            assert batches == [[1, 2, 3, 4, 5]]
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_cancelled_background_request_does_not_fetch_more(bridge):
    card = bridge.CardVersion(1, 'A', 'R')
    first = {'pages': [dict(current_page=1, last_page=4, total=10, entries=[])]}
    result = bridge.collect_market(card, first, lambda _: pytest.fail('cancelled'), lambda: True, lambda: None)
    assert result == {**first, 'prefetched_pages': [], 'prefetched_sellers': [], 'yielded': True}


def test_more_than_fifteen_seconds_and_only_valid_batches_advance_health(bridge, monkeypatch):
    card = bridge.CardVersion(1, 'A', 'R')
    clock, marks = [0], []
    def page(n):
        return dict(current_page=n, last_page=51, total=0, entries=[])
    def read(payload):
        clock[0] += 2
        return {'pages': [page(i) for i in payload['pages']]}
    def progress():
        marks.append(clock[0])
    monkeypatch.setattr(bridge.time, 'monotonic', lambda: clock[0])
    first = {'pages': [page(1)]}
    result = bridge.collect_market(card, first, read, lambda: False, progress)
    assert len(result['prefetched_pages']) == 50
    assert marks == list(range(0, 21, 2))
    marks.clear()
    bridge.collect_market(card, first, lambda _: {'pages': []}, lambda: False, progress)
    assert marks == [20]
    marks.clear()
    bridge.collect_market(card, {'pages': [page(2)]}, read, lambda: False, progress)
    assert marks == []


@pytest.mark.skipif(not shutil.which('node'), reason='需要 Node.js 验证手机脚本')
def test_market_template(bridge):
    def run(case, **options):
        script = bridge.render_query('market.js', {'card_version_id': 7, **options})
        harness = """
        const calls=[],getApp=()=>({globalData:{}});
        function row(id,price=id){
          return {seller_user_id:id,card_version_id:7,min_price:price,quantity:1,private:'hidden',
                  seller_username:id===2?'  カード店  ':null,seller:{phone:'hidden'}};
        }
        const api={cloudRequest:async ({page,seller_user_id:id})=>{
          if(page){
            calls.push('p'+page);
            const data=page===1?[row(1,50),row(2),row(3)]:[row(1),row(4),row(5),row(6),row(7)];
            if(mode==='changed' && page===2) data.pop();
            if(mode==='timeout') Date.now=()=>1e15;
            const pinned_products=page===1?[row(8,0)]:[];
            return {result:{data:{data,pinned_products,total:8,current_page:page,last_page:2}}};
          }
          calls.push(id);
          if(mode==='fail' && id===5) throw Error('failure');
          const item={remark:'日版',price:6,private:'hidden'};
          return {result:{data:{products:[],default_product:id===1?item:null}}};
        }};
        ((require)=>{SCRIPT})(()=>api);
        setImmediate(()=>console.log(JSON.stringify([calls,globalThis.__codexJhsFastProbe])));
        """
        code = 'const mode=' + json.dumps(case) + ';' + harness.replace('SCRIPT', script)
        output = subprocess.check_output(['node', '-'], input=code.encode(), timeout=8)
        assert b'hidden' not in output
        calls, data = json.loads(output)
        assert data.pop('status') == 'done'
        return calls, data

    assert run('', pages=[1])[0] == ['p1']
    entries = run('', pages=[1])[1]['pages'][0]['entries']
    assert entries[1]['seller_name'] == 'カード店' and entries[1]['seller_user_id'] == 2
    assert 'seller_name' not in entries[0] and 'seller_username' not in entries[1]
    assert run('', seller_ids=[3, 1])[0] == [3, 1]
    assert run('', seller_ids=[3, 1], optional_batch=True)[0] == [3, 1]
    for case, expected in [('timeout', []), ('changed', ['p2']), ('fail', ['p2', 8, 1, 2, 3, 4, 5]),
                           ('ok', ['p2', 8, 1, 2, 3, 4, 5])]:
        calls, result = run(case, pages=[1], prefetch=True)
        assert calls == ['p1', *expected]
        assert len(result['pages']) == 1
        assert len(result['prefetched_pages']) == int(case != 'timeout')
        assert len(result['prefetched_sellers']) == {'fail': 5, 'ok': 6}.get(case, 0)

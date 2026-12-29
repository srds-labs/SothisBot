"""麦麦网关只在随机回环端口测试，模型端使用 MockTransport 和合成凭据。"""
import asyncio
from contextlib import asynccontextmanager, closing
from datetime import date
import hashlib
import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from sothis_bot.qq_official import mai_gateway as mai
from sothis_bot.qq_official.chat_budget import ChatBudget
from sothis_bot.qq_official.chat_openai import OpenAIChat
from sothis_bot.qq_official.mai_scope import MaiScope


LOCAL = 'syntheticGateway' * 3
UPSTREAM = 'synthetic-provider'
PATH = '/v1/responses'
ASK = {'model': 'sothis', 'input': [{'role': 'user', 'content': '合成群聊内容'}], 'max_output_tokens': 128}
SUCCESS = {
    'status': 'completed',
    'output': [{'type': 'message', 'role': 'assistant', 'content': [{'type': 'output_text', 'text': '你好'}]}],
    'usage': {'input_tokens': 100, 'output_tokens': 40, 'total_tokens': 140,
              'input_tokens_details': {'cached_tokens': 15}},
}


def test_gateway_preserves_mai_target_rules_even_with_wait_available():
    reply = dict(type='function', name='reply', parameters={
        'type': 'object', 'required': ['chat_anlyze'],
        'properties': {'msg_id': {'type': 'string', 'description': '可留空'},
                       'chat_anlyze': {'type': 'string'}},
    })
    wait = dict(type='function', name='wait', parameters={'type': 'object'})
    required = dict(reply, parameters={**reply['parameters'], 'required': ['chat_anlyze', 'msg_id']})
    body, _ = mai.prepare(dict(ASK, tools=[required, wait]))
    assert [t['name'] for t in body['tools']] == ['reply', 'wait']
    schema = body['tools'][0]['parameters']
    assert schema['required'] == ['chat_anlyze', 'msg_id']
    assert schema == required['parameters']
    direct, _ = mai.prepare(dict(ASK, tools=[reply, wait]))
    assert direct['tools'][0]['parameters']['required'] == ['chat_anlyze']
    assert direct['tools'][0]['parameters']['properties']['msg_id'] == {'type': 'string', 'description': '可留空'}


def test_native_search_round_trip_only_billed_via_isolated_request(tmp_path, monkeypatch):
    from deploy.maibot.configure_search import configure_search, SERVICE

    async def check():
        directory = {'api_providers': [dict(name='local', base_url='http://127.0.0.1:18812/v1', api_key=LOCAL)],
                     'web': {'services': {}}}
        model = {'model_task_config': {'web_search': {'model_list': []}}}
        bot = {'capabilities': {'files': False}}
        for _ in range(2):
            configure_search(bot, model, directory)
        assert bot['capabilities'] == {'files': False, 'load_all_tools': True}
        assert model['model_task_config']['web_search']['model_list'] == [SERVICE]
        config = directory['web']['services'][SERVICE]
        assert config['adapter'] == 'exa' and config['api_key'] not in {LOCAL, UPSTREAM}
        auth = {'x-api-key': config['api_key']}
        answer = dict(type='function_call', name='web_search', arguments='{"query":"公开问题"}', call_id='q1')
        response = dict(SUCCESS, output=[answer])
        async with gateway(tmp_path, monkeypatch, result=response) as (local, instance, sent):
            tools = [dict(type='function', name=n, parameters={'type': 'object'})
                     for n in ['web_search', 'web_fetch', 'run_command', 'reply']]
            assert (await local.post(PATH, json=dict(ASK, tools=tools))).status_code == 200
            upstream = json.loads(sent[0].content)
            assert [(t['type'], t['name']) for t in upstream['tools']] == [
                ('function', 'web_search'), ('function', 'reply')]
            assert '闲聊' in upstream['tools'][0]['description']
            query = dict(query='公开问题', numResults=3, type='auto', contents={'highlights': True})
            assert (await local.post('/v1/search', json=query)).status_code == 401
            assert (await local.post('/v1/contents', headers=auth, json=query)).status_code == 404
            assert (await local.post('/v1/search', headers=auth, json=query)).status_code == 402
            assert len(sent) == 1
            budget = instance.service.budget
            budget.clock = lambda: 1_000
            budget.grant_path = tmp_path / 'grant.json'
            budget.grant_path.write_text(json.dumps(dict(
                project_sha256=hashlib.sha256(b'proj_synthetic').hexdigest(), start_utc='1970-01-01',
                expires_at='1970-01-04T00:00:00Z', limit_cents=50)))
            budget.grant_path.chmod(0o600)
            response.update(search_data())
            result = await local.post('/v1/search', headers=auth, json=query)
            assert result.status_code == 200 and result.json()['results'][0]['title'] == '公开资料'
            search = json.loads(sent[1].content)
            assert search['model'] == mai.MINI and search['input'] == '公开问题'
            assert search['tools'] == [dict(type='web_search', search_context_size='low', external_web_access=True)]
            assert search['max_tool_calls'] == 1 and search['tool_choice'] == 'required'
            assert not search['store'] and '合成群聊内容' not in str(search)
            assert str(sent[1].url) == 'https://api.openai.com/v1/responses'
            assert 'x-api-key' not in sent[1].headers
            assert calls(budget)[1][1] == 'web_search' and calls(budget)[1][-1] == 10_244_875
            response.update(SUCCESS)
            history = [*ASK['input'], answer, dict(type='function_call_output', call_id='q1', output=result.text)]
            assert (await local.post(PATH, json=dict(ASK, input=history, tools=tools))).status_code == 200
            assert len(calls(instance.service.budget)) == 3
            assert json.loads(sent[-1].content)['input'] == history
            assert all(config['api_key'].encode() not in request.content for request in sent)
            def rejected(request):
                sent.append(request)
                return httpx.Response(429)

            def timeout(request):
                sent.append(request)
                raise TimeoutError

            client = instance.service.client
            transport = client._transport
            client._transport = httpx.MockTransport(rejected)
            assert (await local.post('/v1/search', headers=auth, json=query)).status_code == 429
            assert calls(budget)[-1][-1] == 0
            client._transport = httpx.MockTransport(timeout)
            assert (await local.post('/v1/search', headers=auth, json=query)).status_code == 504
            assert calls(budget)[-1][-1] is None
            client._transport = transport
            assert (await local.post(PATH, json=ASK)).status_code == 200
            group, = instance.scope.listing()['groups']
            instance.scope.change('pause', group['id'], group['revision'])
            assert (await local.post('/v1/search', headers=auth, json=query)).status_code == 503
            assert len(sent) == 6
    asyncio.run(check())


def test_search_keyword_and_source_boundaries():
    for value in ('', 'https://example.org', 'abc@abc.com', '群友fe12cd', '第一行\n第二行', '群号123',
                  '１２３４５６７８', 'Bearer synthetic', 'sk-synthetic', 'a' * 181, None):
        with pytest.raises(ValueError):
            mai.mai_search.search_terms(value)
    first, second = mai.mai_search.results(search_data(), 3)
    assert first['title'] == '公开资料' and first['highlights'] == ['正文']
    assert second['url'] == 'https://example.org/b' and second['highlights'] == ['更多']
    assert len(mai.mai_search.results(search_data(), 1)) == 1
    for data in (SUCCESS, search_data() | {'status': 'incomplete'}):
        with pytest.raises(ValueError):
            mai.mai_search.results(data, 3)


def search_data():
    def cite(url, start):
        return dict(type='url_citation', url=url, title='公开资料', start_index=start, end_index=start+3)
    part = dict(type='output_text', text='正文[1]更多[2]', annotations=[
        cite('file:///tmp/demo', 2), cite('https://abc:pass@example.org', 2),
        cite('https://example.org/a', 2), cite('https://example.org/b', 7),
        cite('https://example.org/a', 7)])
    return dict(SUCCESS, output=[dict(type='web_search_call', status='completed'),
                                 dict(type='message', role='assistant', content=[part])])


def calls(budget):
    with closing(sqlite3.connect(budget.path)) as db:
        return db.execute('''SELECT model,bucket,reserved,input_tokens,output_tokens,cached_tokens,
                              standard_nano_usd FROM chat_calls ORDER BY id''').fetchall()


@asynccontextmanager
async def gateway(tmp_path, monkeypatch, *, large=100_000, small=100_000, result=SUCCESS):
    scope = MaiScope(tmp_path)
    scope.add(scope.issue('a' * 64))
    budget = ChatBudget(tmp_path / 'ledger.db', 'proj_synthetic', large_limit=large, small_limit=small)
    sent = []

    def upstream(request):
        sent.append(request)
        if isinstance(result, Exception):
            raise result
        return httpx.Response(200, json=result)

    service = SimpleNamespace(
        budget=budget, valid_until=date.max,
        client=OpenAIChat(UPSTREAM, budget.project, transport=httpx.MockTransport(upstream)))
    instance = mai.MaiGateway(LOCAL, service, scope)
    site = mai.web.TCPSite

    def ephemeral(runner, host, port):
        assert host == '127.0.0.1' and port == 18812
        return site(runner, host, 0)

    monkeypatch.setattr(mai.web, 'TCPSite', ephemeral)
    try:
        await instance.start()
        (_, port), = instance._runner.addresses
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{port}', trust_env=False,
                                     headers={'Authorization': 'Bearer ' + LOCAL}) as local:
            yield local, instance, sent
    finally:
        await instance.close()


def test_local_auth_scope_and_validity_all_required_before_reserving(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            service = instance.service
            for authorization in ('', LOCAL, 'Bearer ' + UPSTREAM):
                response = await local.post(PATH, headers={'Authorization': authorization}, json=ASK)
                assert response.status_code == 401
            assert (await local.post('/v1/chat/completions', json=ASK)).status_code == 404
            assert (await local.post(PATH, content='{}')).status_code == 400
            assert (await local.post(PATH, json=ASK, headers={'Content-Encoding': 'identity'})).status_code == 400
            instance.service = None
            assert (await local.post(PATH, json=ASK)).status_code == 503
            instance.service = service
            service.valid_until = date.min
            assert (await local.post(PATH, json=ASK)).status_code == 503
            service.valid_until = date.max
            item, = instance.scope.listing()['groups']
            instance.scope.change('pause', item['id'], item['revision'])
            assert (await local.post(PATH, json=ASK)).status_code == 503
            assert not sent and not service.budget.path.exists()
    asyncio.run(check())


def test_reject_unknown_models_media_invalid_history_and_paid_tools(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            for patch in (
                {'model': 'gpt-6-astra'}, {'stream': True}, {'store': True}, {'max_output_tokens': True},
                {'max_output_tokens': 15}, {'max_output_tokens': 1201.5}, {'input': []}, {'input': [None]},
                {'input': [{'role': 'tool', 'content': 'text'}]},
                {'input': [{'role': 'user', 'content': [{'type': 'input_image', 'image_url': 'synthetic'}]}]},
                {'input': [{'type': 'reasoning', 'id': 'rs_only'}]},
                {'input': [{'type': 'function_call_output', 'call_id': 'c1',
                            'output': [{'type': 'input_image', 'image_url': 'synthetic'}]}]},
                {'input': [{'type': 'function_call', 'name': 'unknown', 'arguments': '{}'}]},
                {'input': [{'type': 'function_call_output', 'output': []}]},
                {'tools': [{'type': 'web_search'}]}, {'text': {'format': {'type': 'other'}}},
            ):
                response = await local.post(PATH, json=ASK | patch)
                assert response.status_code == 400
            assert not sent and not instance.service.budget.path.exists()
    asyncio.run(check())


def test_native_query_memory_replay_and_large_text_context(tmp_path, monkeypatch):
    async def check():
        history = [{'role': 'user', 'content': '旧消息'}] * 257
        parts = [{'type': 'input_text', 'text': '中文记忆' * 60}] * 257
        call = {'type': 'function_call', 'call_id': 'c1', 'name': 'query_memory', 'arguments': '{}'}
        result = {'type': 'function_call_output', 'call_id': 'c1', 'output': parts}
        payload = dict(ASK, input=[*history, {'type': 'reasoning', 'id': 'rs_demo', 'summary': []},
                                  dict(call, id='fc_demo', status='completed'), result])
        async with gateway(tmp_path, monkeypatch, small=2_250_000) as (local, instance, sent):
            assert (await local.post(PATH, json=payload)).status_code == 200
            request, = sent
            assert json.loads(request.content)['input'] == [*history, call, result]
            row, = calls(instance.service.budget)
            assert row[1] == 'small' and row[2] > 160_000
            instance.service.budget.limits['small'] = 0
            assert (await local.post(PATH, json=payload)).status_code == 429
            assert len(sent) == 1
    asyncio.run(check())


@pytest.mark.parametrize('limit', [1201, 8192, 16384])
def test_task_output_limit_reaches_reservation_and_upstream(tmp_path, monkeypatch, limit):
    async def check():
        payload = dict(ASK, max_output_tokens=limit)
        _, bound = mai.prepare(payload)
        result = dict(SUCCESS, usage={'input_tokens': 100, 'output_tokens': 1201})
        async with gateway(tmp_path, monkeypatch, large=bound+limit-1, result=result) as (local, instance, sent):
            assert (await local.post(PATH, json=payload)).status_code == 200
            request, = sent
            assert json.loads(request.content)['max_output_tokens'] == limit
            row, = calls(instance.service.budget)
            assert row[:5] == (mai.MINI, 'small', bound + limit, 100, 1201)
    asyncio.run(check())


def test_incomplete_summary_does_not_pause_chat_or_learning(tmp_path, monkeypatch, capsys):
    from test_qq_chat_mai import make

    async def check():
        chat, _, _ = make(tmp_path)
        result = dict(SUCCESS, status='incomplete', incomplete_details={'reason': 'max_output_tokens'},
                      usage={'input_tokens': 100, 'output_tokens': 1200})
        summary = dict(ASK, max_output_tokens=1200)
        async with gateway(tmp_path, monkeypatch, result=result) as (local, instance, sent):
            chat.gateway = instance
            assert (await local.post(PATH, json=summary)).status_code == 502
            result.update(SUCCESS)
            assert chat._status() == 'ready'
            new_turn = dict(summary, input=[{'role': 'user', 'content': '下一轮普通群聊'}])
            assert (await local.post(PATH, json=new_turn)).status_code == 200
            assert (await local.post(PATH, json=dict(summary, model='sothis-mini'))).status_code == 200
            assert (await local.post(PATH, json=summary)).status_code == 200
            assert len(sent) == 4
            assert [r[4] for r in calls(instance.service.budget)] == [1200, 40, 40, 40]
            log = capsys.readouterr().out
            assert 'mai_output_limit' in log and 'mai_duplicate_failure' not in log
            assert ASK['input'][0]['content'] not in log
    asyncio.run(check())


def test_three_busy_background_requests_do_not_block_chat(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            original = instance.service.client._post
            started = asyncio.Queue()
            release = asyncio.Event()

            async def hold_background(body):
                if body['model'] == mai.MINI:
                    started.put_nowait(True)
                    await release.wait()
                return await original(body)

            monkeypatch.setattr(instance.service.client, '_post', hold_background)
            pending = [asyncio.create_task(local.post(PATH, json=dict(ASK, model='sothis-mini',
                        input=[{'role': 'user', 'content': f'学习任务{i}'}]))) for i in range(3)]
            try:
                async with asyncio.timeout(4):
                    for _ in pending:
                        await started.get()
                    assert (await local.post(PATH, json=ASK)).status_code == 200
            finally:
                release.set()
                finished = await asyncio.gather(*pending)
            assert all(r.status_code == 200 for r in finished)
            assert len(sent) == len(calls(instance.service.budget)) == 4
    asyncio.run(check())


@pytest.mark.parametrize('alias,large,model,bucket,effort,cost', [
    ('sothis', 100_000, mai.SOL, 'large', 'low', 571_500),
    ('sothis', 0, mai.MINI, 'small', 'none', 244_875),
    ('sothis-mini', 100_000, mai.MINI, 'small', 'none', 244_875),
])
def test_text_tools_ledger_and_only_preflight_fallback(tmp_path, monkeypatch, alias, large, model, bucket, effort, cost):
    async def check():
        function = {'type': 'function', 'name': 'reply', 'description': '回答', 'parameters': {'type': 'object'}}
        payload = {
            **ASK, 'model': alias, 'tools': [function, dict(function, name='unknown')],
            'service_tier': 'priority', 'background': True, 'previous_response_id': 'synthetic',
            'input': [{'role': 'user', 'content': [{'type': 'input_text', 'text': '合成输入'}]},
                      {'role': 'assistant', 'content': [{'type': 'output_text', 'text': '合成输出'}]},
                      {'type': 'function_call', 'name': 'reply', 'call_id': 'c1', 'arguments': '{}'},
                      {'type': 'function_call_output', 'call_id': 'c1', 'output': 'ok'}],
        }
        result = SUCCESS | {'output': [{'type': 'function_call', 'name': 'reply', 'arguments': '{}'}]}
        async with gateway(tmp_path, monkeypatch, large=large, result=result) as (local, instance, sent):
            response = await local.post(PATH, json=payload)
            assert response.status_code == 200 and response.json() == result
            request, = sent
            assert request.headers['authorization'] == 'Bearer ' + UPSTREAM
            assert request.headers['openai-project'] == 'proj_synthetic'
            assert json.loads(request.content) == {
                'input': payload['input'], 'model': model, 'reasoning': {'effort': effort}, 'store': False,
                'service_tier': 'default', 'max_output_tokens': 128, 'background': False, 'stream': False,
                'tools': [dict(function, strict=False)], 'parallel_tool_calls': False,
            }
            _, bound = mai.prepare(payload)
            assert bound > len(request.content)
            assert calls(instance.service.budget) == [(model, bucket, bound + 128, 100, 40, 15, cost)]
    asyncio.run(check())


def test_quota_exhaustion_never_calls_the_model(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch, large=10, small=10) as (local, instance, sent):
            for alias in ('sothis', 'sothis-mini'):
                assert (await local.post(PATH, json=ASK | {'model': alias})).status_code == 429
            assert not sent and not calls(instance.service.budget)
    asyncio.run(check())


def test_subscription_covers_whole_mini_call_only_after_daily_budget(tmp_path, monkeypatch):
    async def check():
        from test_qq_chat import make_service
        path = tmp_path / '.config/sothis-qq/maimai-grant.json'
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            chat = make_service(tmp_path, pair_digest='0' * 64, pair_expires=0, valid_until='continuous')
            budget = instance.service.budget = chat.budget
            budget.clock = lambda: 3600
            grant = dict(project_sha256=hashlib.sha256(b'proj_synthetic').hexdigest(),
                         start_utc='1970-01-01', expires_at='1970-02-01T00:00:00Z', limit_cents=2000)
            path.write_text(json.dumps(grant))
            path.chmod(0o600)
            assert (await local.post(PATH, json=ASK)).status_code == 200
            budget.limits['large'] = 0
            assert (await local.post(PATH, json=ASK)).status_code == 200
            budget.limits['small'] = 0
            assert (await local.post(PATH, json=ASK)).status_code == 200
            assert [json.loads(req.content)['model'] for req in sent] == [mai.SOL, mai.MINI, mai.MINI]
            assert [row[1] for row in calls(budget)] == ['large', 'small', 'subscription']
            assert calls(budget)[-1][3:] == (100, 40, 15, 244_875)
            assert 'subscription' not in budget.summary() and '$' not in budget.summary()
            path.write_text('invalid')
            assert (await local.post(PATH, json=ASK)).status_code == 429
            assert len(sent) == 3
            assert make_service(tmp_path).budget.grant_path is None
    asyncio.run(check())


def test_continuous_mai_stops_at_daily_limits_and_resumes_next_utc_day(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            budget = instance.service.budget
            now = 86400 * 100 + 3600
            budget.clock = lambda: now
            for model in (mai.SOL, mai.MINI):
                assert budget.reserve(model, 99_900, 100) is not None
            assert (await local.post(PATH, json=ASK)).status_code == 429
            assert not sent
            now += 86_400
            assert (await local.post(PATH, json=ASK)).status_code == 200
            assert len(sent) == 1 and calls(budget)[-1][0] == mai.SOL
    asyncio.run(check())


def test_daily_grant_expires_between_reservation_and_dispatch(tmp_path, monkeypatch):
    async def check():
        async with gateway(tmp_path, monkeypatch) as (local, instance, sent):
            service = instance.service
            reserve = service.budget.reserve

            def expiring_reservation(*args):
                ticket = reserve(*args)
                service.valid_until = date.min
                return ticket

            monkeypatch.setattr(service.budget, 'reserve', expiring_reservation)
            assert (await local.post(PATH, json=ASK)).status_code == 503
            assert not sent
            record, = calls(service.budget)
            assert record[3:] == (None,) * 4
    asyncio.run(check())


@pytest.mark.parametrize('result,settled', [
    (httpx.ReadTimeout('synthetic-provider upstream-error'), False),
    (SUCCESS | {'usage': {'input_tokens': 100, 'output_tokens': 40, 'total_tokens': 1}}, False),
    (SUCCESS | {'usage': {'input_tokens': 100, 'output_tokens': 129}}, False),
    (SUCCESS | {'status': 'incomplete', 'error': {'message': 'upstream-error'}}, True),
    (SUCCESS | {'output': [{'type': 'function_call', 'name': 'unknown'}]}, True),
    (SUCCESS | {'output': [{'type': 'web_search_call'}]}, True),
])
def test_no_retry_or_sensitive_error_disclosure(tmp_path, monkeypatch, caplog, result, settled):
    async def check():
        async with gateway(tmp_path, monkeypatch, result=result) as (local, instance, sent):
            first = await local.post(PATH, json=ASK)
            assert len(sent) == 1
            second = await local.post(PATH, json=ASK)
            assert (first.status_code, second.status_code) == (502, 502)
            assert len(sent) == 2
            for secret in ('upstream-error', UPSTREAM, LOCAL, '合成群聊内容'):
                assert secret not in first.text + second.text + caplog.text
            record, repeated = calls(instance.service.budget)
            assert repeated == record
            assert record[:2] == (mai.SOL, 'large') and record[2] > 128
            assert record[3:] == ((100, 40, 15, 571_500) if settled else (None,) * 4)
    asyncio.run(check())



def test_image_search_uses_only_structured_results_and_existing_grant(tmp_path, monkeypatch):
    async def run():
        response = search_data()
        result = dict(type='image_result', image_url='https://example.org/sample.png',
                      source_website_url='https://example.org/source')
        response['output'][0]['results'] = [dict(type='text_result'), result]
        async with gateway(tmp_path, monkeypatch, result=response) as (_, instance, sent):
            service = instance.service
            with pytest.raises(mai.mai_search.NoBudget):
                await mai.mai_search.image_results(service, '富士山')
            assert not sent
            budget = service.budget
            budget.clock = lambda: 1000
            budget.grant_path = tmp_path / 'synthetic.json'
            budget.grant_path.write_text(json.dumps(dict(
                project_sha256=hashlib.sha256(b'proj_synthetic').hexdigest(), start_utc='1970-01-01',
                expires_at='1970-01-04T00:00:00Z', limit_cents=12)))
            budget.grant_path.chmod(0o600)
            assert await mai.mai_search.image_results(service, '富士山') == [result]
            body = json.loads(sent[0].content)
            assert body['input'] == '富士山' and body['include'] == ['web_search_call.results']
            assert body['tools'][0]['type'] == 'web_search' and 'image' in body['tools'][0]['search_content_types']
            assert body['tools'][0]['search_content_types'] == ['image']
            assert body['max_tool_calls'] == 1 and calls(budget)[0][-1] == 10_244_875
            with pytest.raises(mai.mai_search.NoBudget):
                await mai.mai_search.image_results(service, '富士山')
            assert len(sent) == 1
    asyncio.run(run())


def test_image_results_use_only_citations_when_search_returns_no_images(monkeypatch):
    from unittest.mock import AsyncMock
    response = search_data()
    response['output'][0]['results'] = [dict(type='text_result')]
    part = response['output'][1]['content'][0]
    part['annotations'][2]['url'] = 'https://example.org/photo.jpg'
    part['text'] += ' https://example.org/uncited.jpg'
    request = AsyncMock(return_value=response)
    monkeypatch.setattr(mai.mai_search, '_request', request)
    results = asyncio.run(mai.mai_search.image_results(None, '公开图片'))
    assert results == [dict(source_website_url='https://example.org/photo.jpg',
                            image_url='https://example.org/photo.jpg'),
                       dict(source_website_url='https://example.org/b'),
                       dict(source_website_url='https://example.org/a')]
    request.assert_awaited_once()

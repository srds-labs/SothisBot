"""人工构造原版 WebUI 请求，不读取实例配置或建立网络连接。"""
import json

import pytest

from sothis_bot.qq_official.mai_native_config import is_config, protect_request, protect_response


BASE = '/api/host/bots/' + 'a' * 32 + '/proxy/api/webui/config'


def encode(value):
    return json.dumps(value).encode()


def test_bot_form_roundtrip_preserves_revision_and_never_submits_protected_fields():
    path = BASE + '/bot'
    original = {
        'bot': {'nickname': '甲', 'alias_names': ['小甲'], 'platform': 'sothis', 'qq_account': 'sothis'},
        'maim_message': {'enabled': True, 'enable_api_server': False,
                         'auth_token': ['synthetic-channel'], 'api_server_allowed_api_keys': ['synthetic-local']},
        'mcp': {'enable': False, 'servers': [{'env': {'OTHER': 'synthetic-env'},
                                              'authorization': {'bearer_token': 'synthetic-mcp'}}]},
        'personality': {'reply_style': '说重点'},
        'expression': {'learning_list': [{'learn': True, 'use': True}]},
        'chat': {'reply_timing': {'talk_value': 0.1}},
    }
    revisions = {key: f'revision-{key}' for key in original}
    output = protect_response(path, encode({'success': True, 'config': original, 'revisions': revisions}))
    assert b'synthetic-' not in output
    payload = json.loads(output)
    assert payload['revisions'] == revisions and payload['config']['maim_message']['enabled']
    body = payload['config']
    body['bot'].update(nickname='乙', qq_account='other', platforms=['other'])
    body['maim_message']['enable_api_server'] = True
    body['mcp']['enable'] = True
    body['personality']['reply_style'] = '简单说'
    body['_section_revisions'] = revisions
    patch = json.loads(protect_request(path, encode(body)))
    assert set(patch) == {'bot', 'expression', 'chat', 'personality', '_section_revisions'}
    assert patch['_section_revisions'] == revisions
    assert patch['bot'] == {'nickname': '乙', 'alias_names': ['小甲']}
    assert patch['personality'] == {'reply_style': '简单说'}
    for section in ('expression', 'chat'):
        assert patch[section] == original[section]


@pytest.mark.parametrize('section,values,expected', [
    ('bot', {'nickname': '乙', 'platform': 'other'}, {'nickname': '乙'}),
    ('expression', {'expression_checked_only': False}, {'expression_checked_only': False}),
    ('chat', {'max_context_size': 20}, {'max_context_size': 20}),
    ('webui', {'webui_style': 2, 'host': 'other', 'port': 1234}, {'webui_style': 2}),
    ('files', {'trusted_download_origins': ['other'], 'cache_days': 1}, {'cache_days': 1}),
])
def test_partial_save(section, values, expected):
    path = BASE + '/bot/section/' + section + '?revision=1'
    assert is_config(path)
    assert json.loads(protect_request(path, encode(values))) == expected


def test_local_agent_and_render_arguments_stay_on_the_server():
    path = BASE + '/bot'
    config = {
        'agent': {'acp_command': 'synthetic-executable', 'acp_args': ['synthetic-argument'],
                  'acp_env': {'OTHER': 'synthetic-credential'}},
        'plugin_runtime': {
            'health_check_interval_sec': 10,
            'render': {'browser_ws_endpoint': 'ws://localhost/synthetic-endpoint',
                       'launch_args': ['synthetic-option']},
        },
    }
    result = protect_response(path, encode({'success': True, 'config': config}))
    assert b'synthetic-' not in result
    patch = json.loads(protect_request(path, encode(config)))
    assert patch == {'plugin_runtime': {'health_check_interval_sec': 10}}
    for section, changes in [('agent', {'enabled': True, 'mcp_port': 1234}),
                             ('plugin_runtime', {'render': {'executable_path': 'other'}}),
                             ('webui', {'enforce_public_outbound_url': False})]:
        with pytest.raises(ValueError):
            protect_request(path + '/section/' + section, encode(changes))
        with pytest.raises(ValueError):
            protect_request(path, encode({section: changes}))


def test_model_form_uses_native_task_only_save():
    path = BASE + '/model'
    catalog = {
        'api_providers': [{'name': 'local', 'api_key': 'synthetic-local',
                           'base_url': 'https://example.invalid/synthetic-url',
                           'default_headers': {'custom': 'synthetic-header'},
                           'default_query': {'custom': 'synthetic-query'}}],
        'models': [{'name': 'small', 'extra_params': {'custom': 'synthetic-value'}}],
        'web': {'services': {'search': {'api_key': 'synthetic-web'}}},
        '_shared_catalog': {'revision': 'original'}, '_task_revision': 'current',
        'model_task_config': {'planner': {'model_list': ['small']}},
    }
    source = encode({'success': True, 'config': catalog})
    masked = protect_response(path, source)
    assert b'synthetic-' not in masked
    form = json.loads(masked)['config']
    form['_model_renames'] = {}
    form['model_task_config']['planner']['temperature'] = 0.5
    expected = {key: form[key] for key in ('_task_revision', 'model_task_config')}
    assert json.loads(protect_request(path, encode(form), current=source)) == expected
    assert json.loads(protect_request(path, encode(expected))) == expected
    with pytest.raises(ValueError):
        protect_request(path, encode(form))
    form['api_providers'][0]['base_url'] = 'https://changed.invalid'
    with pytest.raises(ValueError):
        protect_request(path, encode(form), current=source)


@pytest.mark.parametrize('suffix', ['/bot/raw', '/bot/raw/', '/model/raw', '/model/versions/a/activate',
                                    '/bot/section/maim_message', '/bot/section/mcp',
                                    '/bot/section/bot.platform', '/maisaka-prompt-preview'])
def test_secret_bearing_writes_and_unknown_operations_fail_closed(suffix):
    path = BASE + suffix
    assert is_config(path)
    with pytest.raises(ValueError):
        protect_request(path, b'{}')


def test_compat_raw_and_redaction_failures():
    for root in (BASE, '/api/config', '/api/webui/config'):
        assert is_config(root + '/raw')
        with pytest.raises(ValueError):
            protect_request(root + '/raw', b'', method='GET')
        with pytest.raises(ValueError):
            protect_response(root + '/raw', b'{}')
    for body in (b'raw-synthetic-content', encode({'detail': 'synthetic-error'})):
        with pytest.raises(ValueError) as caught:
            protect_response(BASE + '/model', body)
        assert 'synthetic' not in str(caught.value)
    assert not is_config(BASE + 'uration')
    assert not is_config('/config/bot')
    assert protect_request(BASE + '/bot', b'', method='GET') == b''
    assert protect_response(BASE + '/schema/bot', b'{}') == b'{}'
    assert protect_request(BASE + '/prompts/zh-CN/reply', b'{}', method='PUT') == b'{}'

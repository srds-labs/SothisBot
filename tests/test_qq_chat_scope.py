"""测试群授权只用临时家目录和合成群摘要。"""
from concurrent.futures import ThreadPoolExecutor
import json
import os

import pytest

from sothis_bot.qq_official.mai_scope import MaiScope, ScopeError


A, B = 'a' * 64, 'b' * 64


def test_multiple_groups_can_pause_resume_and_remove_independently(tmp_path):
    qq, web = MaiScope(tmp_path), MaiScope(tmp_path)
    assert not qq.active() and web.listing() == {'groups': []}
    assert not qq.path.exists()
    code_a = qq.issue(A)
    code_b = qq.issue(B)
    assert code_a != code_b and len(code_a) == 8 and code_a.isdigit()
    assert qq.issue(A) == ''
    assert qq.active() == {}
    if os.name != 'nt':
        assert qq.path.stat().st_mode & 0o777 == 0o600
    web.add(code_a, '  周末群  ')
    web.add(code_b)
    epochs = qq.active()
    assert set(epochs) == {A, B} and epochs[A] != epochs[B]
    first, second = web.listing()['groups']
    assert first == dict(id=first['id'], label='周末群', revision=0, enabled=True, status='waiting')
    web.change('rename', first['id'], 0, '店赛')
    assert qq.active() == epochs
    with pytest.raises(ScopeError):
        web.change('pause', first['id'], 0)
    web.change('pause', first['id'], 1)
    assert qq.active() == {B: epochs[B]}
    assert web.listing()['groups'][0]['status'] == 'paused'
    with pytest.raises(ScopeError):
        web.add(qq.issue(A))
    assert qq.active() == {B: epochs[B]}
    web.change('resume', first['id'], 2)
    assert qq.active()[A] != epochs[A] and qq.active()[B] == epochs[B]
    pending = qq.issue(B)
    web.change('remove', second['id'], 0)
    with pytest.raises(ScopeError):
        web.add(pending)
    assert set(qq.active()) == {A}
    web.add(qq.issue(B))
    assert qq.active()[B] != epochs[B]
    with pytest.raises(ScopeError):
        web.change('pause', second['id'], 0)


def test_group_code_expiry_sibling_revocation_and_login_attempt_limit(tmp_path):
    now = 1_000
    control = MaiScope(tmp_path, clock=lambda: now)
    expired = control.issue(A)
    now += 600
    with pytest.raises(ScopeError, match='过期'):
        control.add(expired)
    code = control.issue(A)
    now += 30
    other = control.issue(A)
    for _ in range(5):
        with pytest.raises(ScopeError, match='过期'):
            control.add(expired)
    with pytest.raises(ScopeError, match='尝试过多'):
        control.add(code)
    now += 60
    control.add(code)
    with pytest.raises(ScopeError, match='过期'):
        control.add(other)
    assert set(control.active()) == {A}
    with pytest.raises(ValueError):
        control.issue('raw-identity')


def test_only_one_admin_can_redeem_same_code(tmp_path):
    code = MaiScope(tmp_path).issue(A)

    def redeem(label):
        try:
            MaiScope(tmp_path).add(code, label)
            return True
        except ScopeError:
            return False

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(redeem, ['甲', '乙'])) == [False, True]
    assert set(MaiScope(tmp_path).active()) == {A}


def test_heartbeat_is_fresh_and_scoped_to_active_epoch(tmp_path):
    now = 1_000
    scope = MaiScope(tmp_path, clock=lambda: now)
    scope.add(scope.issue(A))
    scope.add(scope.issue(B))
    path = scope.path.with_name('maimai-ready.json')
    path.write_text(json.dumps({'time': now, 'status': 'unconfigured',
                                'epochs': {scope.active()[A]: 'ready'}}))

    def statuses():
        return [item['status'] for item in scope.listing()['groups']]

    assert statuses() == ['ready', 'unconfigured']
    key = scope.listing()['groups'][0]['id']
    scope.change('pause', key, 0)
    scope.change('resume', key, 1)
    assert statuses() == ['unconfigured', 'unconfigured']
    now += 60
    assert statuses() == ['waiting', 'waiting']
    path.write_text('incomplete')
    assert statuses() == ['waiting', 'waiting']

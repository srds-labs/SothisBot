from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import json
from sqlite3 import connect
from threading import Barrier

import pytest

from sothis_bot.qq_official.chat_budget import ChatBudget


SOL = 'gpt-6.1-sol'
ASTRA = 'gpt-6-astra'
MINI = 'gpt-5.4-mini-2026-03-17'


def budget(tmp_path, project='proj_alpha', *, large=100, small=120, clock=lambda: 1_000):
    return ChatBudget(tmp_path / 'chat.db', project, large_limit=large, small_limit=small, clock=clock)


def test_organization_shares_quota_across_projects_and_models(tmp_path):
    first = budget(tmp_path)
    other = budget(tmp_path, 'proj_beta')
    ticket = first.reserve(SOL, 60, 40)
    assert ticket is not None
    assert other.reserve(ASTRA, 1, 1) is None
    assert other.reserve(MINI, 100, 20) is not None
    assert first.reserve(MINI, 1, 1) is None
    with pytest.raises(ValueError):
        other.settle(ticket, 1, 1)
    first.settle(ticket, 40, 15, 10)
    assert other.reserve(ASTRA, 30, 15) is not None
    with pytest.raises(ValueError):
        first.settle(ticket, 1, 1)
    assert budget(tmp_path).reserve(SOL, 1, 1) is None


def test_simultaneous_requests_cannot_claim_the_same_last_tokens(tmp_path):
    ready = Barrier(6)

    def reserve(i):
        ledger = budget(tmp_path, f'proj_{i}')
        ready.wait(timeout=10)
        return ledger.reserve(SOL, 30, 20)

    with ThreadPoolExecutor(max_workers=6) as pool:
        tickets = list(pool.map(reserve, range(6)))
    assert tickets.count(None) == 4
    assert len(set(tickets) - {None}) == 2
    assert budget(tmp_path).reserve(ASTRA, 1, 1) is None


def test_utc_reset_and_uncertain_requests_survive_restart(tmp_path):
    now = 86_400 - 300
    ledger = budget(tmp_path, clock=lambda: now)
    assert ledger.reserve(ASTRA, 60, 40) is not None
    assert ledger.reserve(SOL, 1, 1) is None
    now = 86_400
    assert ledger.reserve(SOL, 60, 40) is not None
    assert budget(tmp_path, clock=lambda: now).reserve(SOL, 1, 1) is None


def test_midnight_holds_only_pending_or_crossing_calls_on_next_day(tmp_path):
    now = 86_399
    ledger = budget(tmp_path, clock=lambda: now)
    ledger.settle(ledger.reserve(SOL, 20, 10), 20, 10)
    crossing = ledger.reserve(ASTRA, 35, 15)
    assert ledger.reserve(SOL, 10, 10) is not None  # 结果未知
    now = 86_400
    assert ledger.reserve(SOL, 30, 1) is None
    ledger.settle(crossing, 18, 2)
    assert ledger.reserve(SOL, 45, 15) is not None
    assert ledger.reserve(ASTRA, 1, 1) is None
    now += 86_400
    assert ledger.reserve(SOL, 75, 25) is not None


def test_accounting_uses_cached_input_subset_and_keeps_failed_call_pending(tmp_path):
    ledger = budget(tmp_path, large=10_000, small=10_000)
    for model in (SOL, ASTRA, MINI):
        ticket = ledger.reserve(model, 1_200, 300)
        ledger.settle(ticket, 1_000, 200, cached_tokens=100)
    failed = ledger.reserve(SOL, 100, 100)
    for usage in [(0, 0), (-1, 10), (True, 5), (3, -1), (20, 2, 21), (5, 5.0)]:
        with pytest.raises(ValueError):
            ledger.settle(failed, *usage)
    with closing(connect(ledger.path)) as db:
        assert db.execute('''
            SELECT project, model, input_tokens, output_tokens, cached_tokens, standard_nano_usd
            FROM chat_calls ORDER BY id
        ''').fetchall() == [
            ('proj_alpha', SOL, 1_000, 200, 100, 3_810_000),
            ('proj_alpha', ASTRA, 1_000, 200, 100, 19_100_000),
            ('proj_alpha', MINI, 1_000, 200, 100, 1_582_500),
            ('proj_alpha', SOL, None, None, None, None),
        ]
    summary = ledger.summary()
    assert '7,400 / 10,000' in summary and '8,800 / 10,000' in summary
    assert '本机估算' in summary and 'proj_alpha' not in summary


def test_limits_can_only_be_lowered_and_invalid_calls_do_not_reserve(tmp_path):
    for large, small in [(250_001, 1), (1, 2_500_001), (-1, 1), (1, False), (1.5, 1)]:
        with pytest.raises(ValueError):
            budget(tmp_path, large=large, small=small)
    ledger = budget(tmp_path, small=0)
    for args in [('unknown', 1, 1), (SOL, 0, 1), (MINI, 1, -1), (ASTRA, True, 1)]:
        with pytest.raises(ValueError):
            ledger.reserve(*args)
    assert not ledger.path.exists()
    assert ledger.reserve(MINI, 1, 1) is None
    assert ledger.reserve(SOL, 90, 10) is not None


def write_grant(tmp_path, **changes):
    path = tmp_path / 'maimai-grant.json'
    grant = dict(project_sha256=hashlib.sha256(b'proj_alpha').hexdigest(),
                 start_utc='1970-01-01', expires_at='1970-01-04T00:00:00+09:00', limit_cents=1)
    path.write_text(json.dumps(grant | changes))
    path.chmod(0o600)
    return path


def test_subscription_is_explicit_mini_only_and_daily_first(tmp_path):
    grant = write_grant(tmp_path)
    ledger = budget(tmp_path, small=2200)
    ledger.grant_path = grant
    assert ledger.reserve(SOL, 100, 5) is None
    normal = ledger.reserve(MINI, 2000, 100)
    ledger.settle(normal, 2000, 100)
    other = budget(tmp_path, project='proj_other', small=2200)
    other.grant_path = grant
    assert other.reserve(MINI, 2000, 100) is None
    fallback = ledger.reserve(MINI, 2000, 100)
    assert fallback
    assert ledger.reserve(MINI, 2000, 100) is None
    ledger.settle(fallback, 1000, 100, 500)
    assert ledger.reserve(MINI, 1000, 10)
    with closing(connect(ledger.path)) as db:
        assert db.execute('SELECT bucket,standard_nano_usd FROM chat_calls ORDER BY id').fetchall() == [
            ('small', 1_950_000), ('subscription', 862_500), ('subscription', None)]
    grant.unlink()
    assert ledger.reserve(MINI, 10, 1) is None


def test_subscription_concurrent_hold_persists_until_verified_renewal(tmp_path):
    grant = write_grant(tmp_path)
    ready = Barrier(6)

    def reserve(_):
        ledger = budget(tmp_path, small=0)
        ledger.grant_path = grant
        ready.wait(timeout=10)
        return ledger.reserve(MINI, 2000, 100)

    with ThreadPoolExecutor(max_workers=6) as pool:
        tickets = list(pool.map(reserve, range(6)))
    assert tickets.count(None) == 5
    now = 86400 + 500
    ledger = budget(tmp_path, small=100, clock=lambda: now)
    ledger.grant_path = grant
    assert ledger.reserve(MINI, 2000, 100) is None
    assert ledger.reserve(MINI, 50, 10)  # 每日额度照常恢复。
    now = 3 * 86400 - 9 * 3600 - 30
    assert ledger.reserve(MINI, 110, 1) is None
    now += 36000
    assert ledger.reserve(MINI, 110, 1) is None
    write_grant(tmp_path, start_utc='1970-01-04', expires_at='1970-02-04T00:00:00Z')
    assert ledger.reserve(MINI, 110, 1)


@pytest.mark.parametrize('bad', [
    {'limit_cents': True}, {'limit_cents': 0}, {'limit_cents': -10}, {'limit_cents': 10.5},
    {'expires_at': '1970-01-01'}, {'expires_at': '1975-01-04T00:00:00Z'},
    {'start_utc': '1970-01-02'}, {'unknown': 7}, {'limit_cents': 2001},
])
def test_invalid_subscription_does_not_enable_spending_or_break_daily(tmp_path, bad):
    ledger = budget(tmp_path)
    ledger.grant_path = write_grant(tmp_path, **bad)
    assert ledger.reserve(MINI, 150, 10) is None
    assert ledger.reserve(MINI, 10, 10)


def test_search_and_fallback_share_one_grant_even_with_daily_tokens(tmp_path):
    ledger = budget(tmp_path)
    assert ledger.reserve_search() is None
    ledger.grant_path = write_grant(tmp_path, limit_cents=12)
    before = ledger.summary()
    ticket = ledger.reserve_search()
    assert ticket and ledger.reserve_search() is None
    assert ledger.summary() == before
    assert ledger.reserve(MINI, 2000, 100) is None
    ledger.settle(ticket, 1000, 100, 500)
    assert ledger.reserve_search() is None
    assert ledger.reserve(MINI, 2000, 100)
    assert ledger.summary() != before
    with closing(connect(ledger.path)) as db:
        assert db.execute('SELECT model,bucket,standard_nano_usd FROM chat_calls ORDER BY id').fetchall() == [
            (MINI, 'web_search', 10_862_500), (MINI, 'subscription', None)]


def test_search_rejection_releases_only_pending_search_and_obeys_expiry(tmp_path):
    ledger = budget(tmp_path, small=0)
    ledger.grant_path = write_grant(tmp_path, limit_cents=12)
    chat = ledger.reserve(MINI, 2000, 100)
    ledger.reject_search(chat)
    assert ledger.reserve_search() is None
    ledger.settle(chat, 100, 10)
    search = ledger.reserve_search()
    assert search
    ledger.reject_search(search)
    assert ledger.reserve_search()
    write_grant(tmp_path, limit_cents=100)
    ledger.clock = lambda: 3 * 86400
    assert ledger.reserve_search() is None

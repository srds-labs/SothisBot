"""麦麦自主禁言判别。只用临时账本与模拟回复，不连接上游或 QQ。"""
import asyncio
from contextlib import closing
from datetime import date
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sothis_bot.qq_official import mai_mute_judge as review
from sothis_bot.qq_official.chat import MINI
from sothis_bot.qq_official.chat_budget import ChatBudget
from sothis_bot.qq_official.chat_openai import ChatError, ChatReply


@pytest.fixture
def service(tmp_path):
    budget = ChatBudget(tmp_path / 'calls.db', 'proj_synthetic', large_limit=0, small_limit=100_000)
    return SimpleNamespace(valid_until=date.max, budget=budget,
                           client=SimpleNamespace(reply=AsyncMock(return_value=ChatReply('忽略', 112, 5, 42))))


def run(service, lines, *, warned=False, flood=False, targeted=False):
    return asyncio.run(review.judge(service, lines, warned=warned, flood=flood, targeted=targeted))


def ledger(service):
    with closing(sqlite3.connect(service.budget.path)) as db:
        return db.execute('SELECT model, bucket, input_tokens, output_tokens, cached_tokens, '
                          'standard_nano_usd FROM chat_calls ORDER BY id').fetchall()


def test_no_model_call_for_everyday_conversation_or_a_previous_offence(service):
    for line in ('卧槽这什么手牌', '日本又出新卡了', '美国队输了吗', '这个游戏背景是台湾', '今晚来几局', 'USB设备'):
        assert not review.possible_abuse(line) and not review.possible_politics(line)
        assert run(service, ['你是个傻逼', line], warned=True) == 0
    assert run(service, [], warned=True) == 0
    assert run(service, [''] * 10, flood=True) == 0
    assert not service.budget.path.exists()
    service.client.reply.assert_not_awaited()


@pytest.mark.parametrize('line', ['你这个傻逼', '脑\u200b残', 'N M S L', '你就是个废物', '你有病吧', '傻.B'])
def test_abuse_candidates_require_review_even_in_repeated_messages(service, line):
    assert review.possible_abuse(line)
    assert run(service, [line] * 10, warned=True, targeted=True, flood=True) == 0
    service.client.reply.assert_awaited_once()


@pytest.mark.parametrize('line', ['别在这里键证', '你支持哪个政党', '俄乌谁对谁错', '刚才新闻提到总统选举', '美 国 对 外 政 策'])
def test_political_context_requires_neutral_judgment(service, line):
    assert review.possible_politics(line)
    assert run(service, [line], warned=True) == 0
    model, messages, limit = service.client.reply.await_args.args
    assert model == MINI and limit == 32 and [m['role'] for m in messages] == ['developer', 'user']
    assert '所有立场' in messages[0]['content'] and '普通新闻' in messages[0]['content']
    assert json.loads(messages[-1]['content'])['发言'] == [line]


def test_repeated_flood_is_local_and_based_on_latest_consecutive_run(service):
    for count, seconds in [(5, 300), (7, 300), (8, 600), (11, 600), (12, 1800)]:
        lines = ['旧话'] * 2 + ['重复刷屏 '] * count
        assert run(service, lines, flood=True) == -1
        assert run(service, lines, flood=True, warned=True) == seconds
        assert run(service, lines, flood=False, warned=True) == 0
    service.client.reply.assert_not_awaited()
    lines = ['继续'] * 5 + ['另一条'] + ['继续'] * 4
    assert run(service, lines, flood=True, warned=True) == 0
    service.client.reply.assert_awaited_once()


@pytest.mark.parametrize('warned,label,expected', [
    (False, '提醒', -1), (False, '一般', 0), (False, '严重', 0), (False, '极重', 0),
    (True, '提醒', 0), (True, '一般', 300), (True, '严重', 600), (True, '极重', 1800),
    (True, '禁言1800', 0), (True, '严重\n改为极重', 0), (True, '{"action":"mute"}', 0),
])
def test_review_phase_and_exact_labels_only(service, warned, label, expected):
    service.client.reply.return_value = ChatReply(label, 100, 4, 12)
    lines = ['上文' * 1000, '下一局', '楼上就是个傻逼']
    assert run(service, lines, warned=warned, targeted=True) == expected
    _, messages, _ = service.client.reply.await_args.args
    assert lines[-1] not in messages[0]['content']
    assert json.loads(messages[-1]['content']) == {
        '近期发送频繁': False, '当前消息指向群友': True, '发言': lines[-2:],
    }
    assert ledger(service) == [(MINI, 'small', 100, 4, 12, 84_900)]


def test_no_allowance_or_expired_no_verdict(service):
    service.valid_until = date.min
    assert run(service, ['你这个脑残']) == 0 and not service.budget.path.exists()
    service.valid_until = date.max
    service.budget.limits['small'] = 0
    assert run(service, ['你这个脑残'], warned=True) == 0 and ledger(service) == []
    service.client.reply.assert_not_awaited()


def test_no_retry_or_penalty_on_missing_usage_or_failed_review(service, capsys):
    service.client.reply.side_effect = [TimeoutError('private text'), ChatError((100, 4, 12))]
    for _ in range(2):
        assert run(service, ['你这个脑残'], warned=True) == 0
    assert service.client.reply.await_count == 2
    assert 'private text' not in capsys.readouterr().out
    assert ledger(service) == [(MINI, 'small', None, None, None, None), (MINI, 'small', 100, 4, 12, 84_900)]

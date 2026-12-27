"""官方 QQ 聊天只接收明确 @ 的纯文本。事件、账号和聊天服务均为合成替身。"""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from sothis_bot.qq_official import plugin
from sothis_bot.qq_official.business import Queries
from sothis_bot.qq_official.config import PilotConfig
from test_qq_migration import bot, event


CONFIG = PilotConfig('app', 'synthetic', users=frozenset({'u'}), accept_joined_groups=True)
SELF = dict(scope='single', id='self', member_openid='self-id', username='Sothis',
            bot=True, is_you=True)


def group_at(text='你好', **extra):
    original = event('group_at', text=text)
    return type(original).model_validate({**original.model_dump(), **extra})


@pytest.fixture
def chat():
    return SimpleNamespace(
        accepts=lambda request: request.conversation.kind == 'group' and request.conversation.opaque_id == 'g',
        handle=AsyncMock(return_value='你好！'),
        pair=AsyncMock(return_value='已配对'),
    )


def handler(chat=None, **kwargs):
    return plugin.register(CONFIG, chat=chat, **kwargs).handlers[0].call


def test_direct_chat_accepts_sdk_self_mention_deduplicates_and_binds_replies(chat):
    async def run():
        handle, client = handler(chat), bot()
        incoming = group_at('<@self> 你好', message_type=0, mentions=[SELF])
        await handle(client, incoming)
        await handle(client, incoming)
        await handle(client, event('group_at', user='second', id='other', text='你好'))
        requests = [call.args[0] for call in chat.handle.await_args_list]
        assert [r.text.strip() for r in requests] == ['你好', '你好']
        assert requests[0].session != requests[1].session
        replies = [c.kwargs for c in client.send_to_group.await_args_list]
        assert [(r['group_openid'], r['msg_id']) for r in replies] == [('g', 'event'), ('g', 'other')]
        assert all(str(r['message']) == '你好！' for r in replies)
        client.send_to_c2c.assert_not_awaited()
    asyncio.run(run())


def test_only_text_from_the_enabled_group_can_start_chat(chat):
    async def run():
        handle, client = handler(chat), bot()
        robot = dict(id='robot', member_openid='robot', bot=True, member_role='member')
        other = dict(SELF, id='other', member_openid='other', is_you=False)
        quoted = dict(msg_idx='old', content='其他消息', message_type=0)
        cases = [
            event('c2c', text='你好'), event('group', text='你好'),
            event('group_at', group='other', text='你好'),
            group_at(author=robot), group_at('   '), group_at('/未知指令'),
            group_at('https://example.org/share'), group_at('看这个 https://example.org/link'),
            group_at('<@all> 你好'), group_at('<@someone> 你好'), group_at('你好 <emoji:123>'),
            group_at('@everyone 你好'), group_at('<qqbot-at-everyone /> 你好'),
            group_at('<@self> 你好 <@other>', mentions=[SELF, other]),
            group_at(mentions=[dict(other, bot=False)]),
            group_at(message_type=3), group_at(ark_data={'fields': {'tag': '其他应用'}}),
            group_at(message_type=101), group_at(message_type=102), group_at(message_type=103),
            group_at(reply=quoted), group_at(msg_elements=[quoted]),
            group_at(message_reference={'message_id': 'old'}),
            group_at(attachments=[dict(content_type='image/png', url='https://example.org/image')]),
        ]
        for i, incoming in enumerate(cases):
            incoming.id = str(i)
            await handle(client, incoming)
            assert not chat.handle.await_count, (i, incoming.get_message(), incoming.content)
        client.self_id = 'other'
        await handle(client, group_at())
        chat.handle.assert_not_awaited()
        client.send_to_group.assert_not_awaited()
        client.send_to_c2c.assert_not_awaited()
    asyncio.run(run())


def test_existing_commands_selections_and_errors_do_not_reach_chat(chat):
    async def run():
        queries, client = Queries(None), bot()
        prices = SimpleNamespace(active=lambda key: True, choose=AsyncMock(return_value='已选择'))
        handle = handler(chat, queries=queries, price_backend=prices)
        for i, text in enumerate(('ping', '效果 测试', '卡密', '继续', '继续 2', '候选页 missing 0',
                                  '罕贵选择 12 3', '曲线页 missing 0', '撤销别名 fake', 'sothis-qq:fake',
                                  '确认操作 fake', '卡价曲线图 missing', 'https://b23.tv/example', '2')):
            await handle(client, group_at(text, id=str(i)))
        prices.choose.assert_awaited_once()
        replies = [str(c.kwargs['message']) for c in client.send_to_group.await_args_list]
        assert 'pong' in replies[0] and '已选择' in replies
        queries.handle = AsyncMock(side_effect=RuntimeError('模拟查询失败'))
        await handle(client, group_at('你好'))
        queries.handle.assert_awaited_once()
        chat.handle.assert_not_awaited()
    asyncio.run(run())


def test_pair_is_group_at_only_and_does_not_fall_through_to_model(chat):
    async def run():
        handle, client = handler(chat), bot()
        phrase = '配对聊天 synthetic'
        await handle(client, event('c2c', text=phrase))
        await handle(client, event('group', text=phrase))
        await handle(client, group_at(phrase, message_type=103, id='quote'))
        chat.pair.assert_not_awaited()
        await handle(client, event('group_at', group='new', text=phrase))
        chat.pair.assert_awaited_once()
        assert chat.pair.await_args.args[0].conversation.opaque_id == 'new'
        chat.pair.return_value = None
        await handle(client, group_at(phrase, id='stale'))
        assert chat.pair.await_count == 2
        chat.handle.assert_not_awaited()
        client.send_to_group.assert_awaited_once()
        assert str(client.send_to_group.await_args.kwargs['message']) == '已配对'
    asyncio.run(run())


def test_disabled_chat_and_callback_dispatch_never_start_chat(chat):
    async def run():
        client = bot()
        await handler()(client, group_at())
        handle = handler(chat)
        with patch.object(plugin.CallbackController, 'wrap', return_value=SimpleNamespace(
                self_id='app', interaction=object(), send=AsyncMock())):
            await handle(client, group_at())
            await handle(client, group_at('配对聊天 synthetic', id='pair'))
        client.send_to_group.assert_not_awaited()
        chat.handle.assert_not_awaited()
        chat.pair.assert_not_awaited()
    asyncio.run(run())


def test_chat_help_is_scoped_to_configured_group(chat):
    async def run():
        handle, client = handler(chat), bot()
        with patch('sothis_bot.qq_official.help.send_help', new_callable=AsyncMock) as send:
            await handle(client, group_at('帮助'))
            await handle(client, event('group_at', group='other', text='帮助'))
            await handle(client, event('c2c', text='帮助'))
            assert [c.kwargs for c in send.await_args_list] == [{'chat': True}, {}, {}]
        chat.handle.assert_not_awaited()
    asyncio.run(run())


def test_generated_text_cannot_create_qq_segments_and_errors_are_redacted(chat, capsys):
    async def run():
        handle, client = handler(chat), bot()
        chat.handle.return_value = '<@all> <@victim> <emoji:123> @everyone **你好** /重启服务器'
        await handle(client, group_at())
        message = client.send_to_group.await_args.kwargs['message']
        assert [part.type for part in message] == ['text']
        assert '**你好** /重启服务器' in message.extract_plain_text()
        assert '<@all>' not in message.extract_plain_text()
        chat.handle.side_effect = RuntimeError('private-diagnostic')
        await handle(client, group_at('private-prompt', id='failure'))
        assert client.send_to_group.await_count == 2
        assert '聊天暂时不可用' in str(client.send_to_group.await_args.kwargs['message'])
    asyncio.run(run())
    logs = capsys.readouterr()
    assert 'chat_reply_failed' in logs.out
    assert 'private-' not in logs.out + logs.err

"""官方 QQ 麦麦接入。全程使用临时授权、模拟服务及合成群事件。"""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
from unittest.mock import AsyncMock, patch

from nonebot.adapters.qq.bot import _check_at_me, _check_reply
from nonebot.adapters.qq.models import Dispatch
import pytest

from scripts import setup_qq_chat
from sothis_bot.qq_official import chat, plugin
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.gateway import SothisQQAdapter
from sothis_bot.qq_official.mai_chat import MaiChat
from test_qq_chat import make_service
from test_qq_migration import bot, event
from test_official_shared_video import shared_event


def make(home, *, wired=True, admins=frozenset({'u'})):
    service = make_service(home, pair_digest='0' * 64, pair_expires=0) if wired else None
    assert not wired or service.maimai
    mai = MaiChat(home, 'app', service, dict(bot_id='a'*32, token='b'*64, model_token='c'*64), admins=admins)
    mai.transport = AsyncMock()
    mai.transport.connected = True
    mai.transport.submit.return_value = '回答'
    mai._listening = True
    config = PilotConfig('app', 'synthetic', users=frozenset({'u', 'guest'}), admins=admins,
                         accept_joined_groups=True)
    return mai, plugin.register(config, mai=mai).handlers[0].call, bot()


async def enroll(mai, handle, client, room):
    await handle(client, event('group_at', group=room, text='群码', id='pair-' + room))
    code, = re.findall('[0-9]{8}', str(client.send_to_group.await_args.kwargs['message']))
    mai.scope.add(code, room)


def qq_message(text, *, kind='group', target='self', **fields):
    mentions = [] if target is None else [dict(
        scope='single', id='QQMENTION', member_openid='MEMBERID', username='Sothis',
        bot=True, is_you=target == 'self')]
    return shared_event(kind, content=text, message_type=0, ark_data=None,
                        mentions=mentions, **fields)


def quoted_message(text, *, index='old', source=None, old_text='群码', **fields):
    quoted = dict(content=old_text, msg_idx=index, message_type=0, author=source)
    scene = dict(source='default', ext=['msg_idx=current', 'ref_msg_idx=' + index])
    return shared_event('group', message_type=103, content=text, ark_data=None,
                        message_scene=scene, msg_elements=[quoted], **fields)


def test_mai_can_pick_an_ordinary_message_then_receive_a_quoted_followup(tmp_path, monkeypatch):
    from test_qq_chat_transport import connected, reply

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='sent', ext_info={'ref_idx': 'receipt'})
        async with connected(monkeypatch) as (wire, ws, incoming, _):
            mai.transport = wire
            original = event('group', id='first', text='换了耳机感觉清楚多了')
            original.timestamp = datetime.now(timezone.utc) - timedelta(seconds=64)
            await handle(client, original)
            info = (await incoming.get())['message_info']
            assert info['additional_config'] == {'at_bot': False} and not wire._pending
            client.send_to_group.assert_not_awaited()
            await handle(client, event('group', id='second', text='你们觉得呢'))
            await incoming.get()
            target = info['group_info']['group_id'], info['message_id']
            answer = reply(*target, '差别这么大吗 <@all> @everyone')
            await ws.send_json(answer)
            await ws.send_json(answer)
            async with asyncio.timeout(1):
                while not client.send_to_group.await_count:
                    await asyncio.sleep(.01)
            sent = client.send_to_group.await_args.kwargs
            assert sent['group_openid'] == 'g' and sent['msg_id'] == 'first'
            assert '差别这么大吗' in str(sent['message'])
            assert '<@all>' not in str(sent['message']) and '@everyone' not in str(sent['message'])

            follow = asyncio.create_task(sdk_handle(handle, client, quoted_message(
                '是啊', index='receipt', id='third')))
            info = (await incoming.get())['message_info']
            assert info['additional_config']['at_bot']
            await ws.send_json(reply(info['group_info']['group_id'], info['message_id'], '我也想试试'))
            await follow
            async with asyncio.timeout(1):
                while client.send_to_group.await_count < 2:
                    await asyncio.sleep(.01)
            assert [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list] == ['first', 'third']
    asyncio.run(run())


def test_ordinary_reply_rechecks_scope_and_qq_deadline_and_skips_bots(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        robot = event('group', id='robot', text='自动通知')
        robot.author.bot = True
        await handle(client, robot)
        await sdk_handle(handle, client, quoted_message('好的', id='quote'))
        assert mai.transport.submit.await_count == 2
        robot_call, quote = mai.transport.submit.await_args_list
        assert robot_call.kwargs['on_reply'] is None
        assert not quote.kwargs['mention'] and callable(quote.kwargs['on_reply'])
        original = event('group', id='old', text='过期了')
        await handle(client, original)
        original.timestamp = datetime.now(timezone.utc) - timedelta(seconds=3601)
        await mai.transport.submit.await_args.kwargs['on_reply']('太晚了')
        await handle(client, event('group', id='pause', text='换个话题'))
        callback = mai.transport.submit.await_args.kwargs['on_reply']
        key = mai.scope.listing()['groups'][0]['id']
        mai.scope.change('pause', key, 0)
        mai.scope.change('resume', key, 1)
        await callback('不要补发')
        client.send_to_group.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['group', 'group_at'])
def test_mai_replies_within_hour_in_order_without_clipping_or_replaying(tmp_path, kind):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='accepted')
        mai.transport.submit.return_value = None
        original = event(kind, text='大家怎么看', id='post')
        original.timestamp = datetime.now(timezone.utc) - timedelta(seconds=301)
        await handle(client, original)
        await handle(client, original)
        mai.transport.submit.assert_awaited_once()
        reply = mai.transport.submit.await_args.kwargs['on_reply']
        text = '甲' * 1499 + '&<@all> @everyone' + '乙' * 1520
        await asyncio.gather(reply(text), reply(text))
        sent = client.send_to_group.await_args_list
        assert [(c.kwargs['msg_id'], c.kwargs['msg_seq']) for c in sent] == [
            ('post', 1), ('post', 2), ('post', 3)]
        chunks = [c.kwargs['message'] for c in sent]
        assert all(part.type == 'text' for chunk in chunks for part in chunk)
        whole = ''.join(chunk.extract_plain_text() for chunk in chunks)
        assert whole == '甲' * 1499 + '&<\u200b@all> @\u200beveryone' + '乙' * 1520
        # 原来的查卡和管理等业务仍按各自的有效期处理。
        old = event(kind, text='ping', id='expired-command')
        old.timestamp = original.timestamp
        await handle(client, old)
        assert client.send_to_group.await_count == 3
        mai.transport.submit.assert_awaited_once()
    asyncio.run(run())


@pytest.mark.parametrize('question,answer', [
    ('给个排名', '我会这么排\n1. 甲\n2. 乙\n3. 丙\n4. 丁\n5. 戊\n前两个差距不大'),
    ('说说区别', '这是同一个结论的前半段\n后面还有具体理由和例子，应该放在一起读'),
    ('选哪个', '我会选第二个\n因为离家近啊'),
    ('列两个名字', '小雨\n小晴'),
    ('怎么走', '1、往前走\n2、左转啊'),
    ('吃什么', '- 苹果\n- 面包'),
    ('明天几点', '时间：八点\n地点：楼下'),
    ('这局咋样', '一打三\n也得看对手\n不能只数人头'),
    ('举个例子', '比如说：\n你今晚来吗？'),
    ('短一点', '好啊，等一下。马上来\nA&B\n三\n四\n五\n六'),
])
def test_mai_keeps_formatted_answers_together(tmp_path, question, answer):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='sent')
        mai.transport.submit.return_value = answer
        await handle(client, event('group_at', text=question, id='formatted'))
        client.send_to_group.assert_awaited_once()
        assert client.send_to_group.await_args.kwargs['message'].extract_plain_text() == answer
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['group', 'group_at'])
@pytest.mark.parametrize('answer,expected', [
    ('我到了\n你在哪呢', ['我到了', '你在哪呢']),
    ('好啊\n对了你带卡了吗？', ['好啊', '对了你带卡了吗？']),
    # 必须分页的长文保留五个回执，最后两行放在同一页。
    ('\n'.join(['甲' * 1450, 'A&B' * 210, '三' * 1450, '四' * 1450, '五' * 400, '六']),
     ['甲' * 1450, 'A&B' * 210, '三' * 1450, '四' * 1450, '五' * 400 + '\n六']),
], ids=['follow-up', 'aside', 'long-list'])
def test_mai_sends_natural_lines_with_separate_receipts_and_packs_overflow(tmp_path, kind, answer, expected):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.side_effect = [
            dict(id=f'm{i}', ext_info={'ref_idx': f'r{i}'}) for i in range(5)]
        mai.transport.submit.return_value = None
        await handle(client, event(kind, id='natural', text='怎么样'))
        reply = mai.transport.submit.await_args.kwargs['on_reply']
        await reply(answer)
        calls = [c.kwargs for c in client.send_to_group.await_args_list]
        assert [(c['msg_id'], c['msg_seq']) for c in calls] == [('natural', i) for i in range(1, len(expected) + 1)]
        assert [c['message'].extract_plain_text() for c in calls] == expected
        for i in (0, len(expected) - 1):
            await sdk_handle(handle, client, quoted_message('真的？', index=f'r{i}', id=f'quote{i}'))
            assert mai.transport.submit.await_args.kwargs['mention']
    asyncio.run(run())


def test_mai_does_not_repeat_partial_or_unconfirmed_delivery(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.side_effect = [dict(id='confirmed'), {}]
        await handle(client, event('group', id='post', text='大家怎么看'))
        reply = mai.transport.submit.await_args.kwargs['on_reply']
        await reply('长' * 4600)
        await reply('不应重发')
        assert [c.kwargs['msg_seq'] for c in client.send_to_group.await_args_list] == [1, 2]
    asyncio.run(run())


def test_mai_reply_receipts_live_for_the_whole_window_across_busy_groups(monkeypatch):
    from sothis_bot.qq_official import mai_replies
    from types import SimpleNamespace
    now = 0
    monkeypatch.setattr(mai_replies, 'time', SimpleNamespace(monotonic=lambda: now))
    index, client = mai_replies.ReplyIndex(), bot()
    index.record('g', dict(id='old', ext_info={'ref_idx': 'old'}))
    for i in range(4100):
        index.record('other', dict(id=str(i)))
    now = 3599
    assert index.dialog(client, quoted_message('还记得吗')).reply_to_me
    now = 3600
    index.record('other', dict(id='new'))
    assert not index.dialog(client, quoted_message('还记得吗')).reply_to_me
    assert len(index.sent) == 1


def test_mai_only_continues_when_business_has_no_more_pages(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='confirmed')
        # 先留下原来业务的未完内容。
        with patch.object(plugin, 'reply_for', AsyncMock(return_value='业' * 7600)):
            await handle(client, event('group_at', text='ping', id='business'))
        assert client.send_to_group.await_count == 5
        mai.transport.submit.return_value = '聊' * 7600
        await handle(client, event('group_at', text='讲个故事', id='ask'))
        assert client.send_to_group.await_count == 10
        for i, char in enumerate(('业', '聊')):
            await handle(client, event('group', text='继续', id='continue' + str(i)))
            assert str(client.send_to_group.await_args.kwargs['message']).startswith(char)
        mai.transport.submit.assert_awaited_once()
        mai.transport.submit.return_value = '故事还有后续'
        await handle(client, event('group_at', text='继续', id='followup'))
        assert mai.transport.submit.await_count == 2
        assert mai.transport.submit.await_args.args[3] == '继续'
        assert str(client.send_to_group.await_args.kwargs['message']) == '故事还有后续'
    asyncio.run(run())


def test_mai_uses_new_body_of_human_replies_mentions_media_and_links(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='accepted')
        def mention(name):
            return dict(scope='single', id=name, member_openid=name, username=name,
                        bot=name == 'B', is_you=name == 'B')

        person = dict(id='p', member_openid='p', bot=False)
        image = dict(content_type='image/png', url='https://example.org/private')
        messages = [
            quoted_message('这个我赞同', id='quote', source=person, old_text='群码'),
            shared_event(content='<@p> 你呢', id='mention', message_type=0, ark_data=None,
                         mentions=[mention('p')]),
            shared_event(content='<@p> <@q> !真有意思', id='two', message_type=0, ark_data=None,
                         mentions=[mention('p'), mention('q')]),
            qq_message('看图 <emoji:123>', id='image', target=None, attachments=[image]),
            qq_message('#新品 https://example.org/private', id='url', target=None),
            shared_event(content='<@B> <@p> 来看看 <emoji:112>', id='direct', message_type=0,
                         ark_data=None, mentions=[mention('B'), mention('p')], attachments=[image]),
        ]
        for incoming in messages:
            await sdk_handle(handle, client, incoming)
        calls = mai.transport.submit.await_args_list
        assert [c.args[3] for c in calls] == [
            '【引用回复其他群友，仅作背景】这个我赞同', '【只点名p，仅作背景】你呢',
            '【只点名p、q，仅作背景】!真有意思', '看图', '#新品 [链接]', '【同时点名p】来看看']
        assert [c.kwargs['mention'] for c in calls] == [False] * 5 + [True]
        assert all(c.kwargs['on_reply'] is None for c in calls[:3])
        for call in calls[3:-1]:
            await call.kwargs['on_reply']('有道理')
        sent = [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list]
        assert sent == ['direct', 'image', 'url']
        for bad in [qq_message('<@QQMENTION> 你好吗', target='other', id='other'),
                    qq_message('<@all> 大家好', id='all'),
                    qq_message('<emoji:112>', id='empty', attachments=[image]),
                    qq_message('群码', id='unsafe', attachments=[image])]:
            await sdk_handle(handle, client, bad)
        assert client.send_to_group.await_count == len(sent)
        assert mai.transport.submit.await_count == len(messages)
    asyncio.run(run())


def test_addressed_to_a_friend_never_grants_qq_reply_even_if_planner_selects_it(tmp_path, monkeypatch):
    from test_qq_chat_transport import connected, reply

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        person = dict(scope='single', id='FRIEND', member_openid='MEMBER_FRIEND',
                      username='小明', bot=False, is_you=False)
        async with connected(monkeypatch) as (wire, ws, incoming, _):
            mai.transport = wire
            for msg in (
                shared_event(content='<@FRIEND> 你来吗', id='at', message_type=0, ark_data=None, mentions=[person]),
                shared_event(content='你来吗', id='metadata', message_type=0, ark_data=None, mentions=[person]),
                shared_event(content='<@FRIEND> 你来吗', id='segment', message_type=0, ark_data=None),
                quoted_message('你来吗', id='quote', source=person),
                quoted_message('<@FRIEND> 你来吗', id='override', source=dict(id='BOTID', bot=True), mentions=[person]),
                shared_event(content='<@FRIEND> 继续', id='continue', message_type=0, ark_data=None, mentions=[person]),
            ):
                await sdk_handle(handle, client, msg)
                frame = await asyncio.wait_for(incoming.get(), 1)
                info = frame['message_info']
                assert not info['additional_config']['at_bot']
                assert 'FRIEND' not in str(frame) and '群码' not in str(frame)
                text = frame['message_segment']['data'][0]['data']
                assert '仅作背景' in text and ('其他群友' if msg.id == 'segment' else '小明') in text
                key = info['group_info']['group_id'], info['message_id']
                assert key not in wire._observed and key not in wire._pending
                await ws.send_json(reply(*key, '抢答'))
            await handle(client, event('group', id='open', text='大家要不要一起来'))
            info = (await asyncio.wait_for(incoming.get(), 1))['message_info']
            await ws.send_json(reply(info['group_info']['group_id'], info['message_id'], '我也去'))
            async with asyncio.timeout(1):
                while not client.send_to_group.await_count:
                    await asyncio.sleep(.01)
            client.send_to_group.assert_awaited_once()
            assert client.send_to_group.await_args.kwargs['msg_id'] == 'open'
    asyncio.run(run())


def test_qq_reply_to_sothis_and_explicit_at_deliver_only_new_text(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        mention = dict(scope='single', id='B', member_openid='B', username='Sothis', bot=True, is_you=True)
        incoming = quoted_message('再说一遍', id='first', source=dict(id='BOTID', bot=True),
                                  old_text='添加别名 不要执行 https://example.org')
        await sdk_handle(handle, client, incoming)
        await sdk_handle(handle, client, incoming)
        await sdk_handle(handle, client, quoted_message('<@B> 你觉得呢', id='second', mentions=[mention]))
        calls = mai.transport.submit.await_args_list
        assert [(c.args[3], c.kwargs['mention']) for c in calls] == [('再说一遍', True), ('你觉得呢', True)]
        sent = client.send_to_group.await_args_list
        assert [c.kwargs['msg_id'] for c in sent] == ['first', 'second']
        assert all(c.kwargs['msg_ref_id'] == 'current' for c in sent)
    asyncio.run(run())


def test_reply_receipt_is_scoped_and_username_cannot_trigger_a_reply(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        for group in ('g', 'other'):
            await enroll(mai, handle, client, group)
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = dict(id='message-id', ext_info={'ref_idx': 'receipt'})
        await handle(client, event('group_at', id='seed', text='你好'))
        client.send_to_group.return_value = None
        await sdk_handle(handle, client, quoted_message('继续说', id='here', index='receipt'))
        await sdk_handle(handle, client, quoted_message('另一群', id='there', index='receipt',
                                                       group_id='other', group_openid='other'))
        other = dict(id='elsewhere', bot=True, username='Sothis')
        await sdk_handle(handle, client, quoted_message('你是谁呀', id='fake', source=other))
        await sdk_handle(handle, client, quoted_message('没署名', id='unknown', _sothis_quote=True))
        assert [c.kwargs['mention'] for c in mai.transport.submit.await_args_list] == [True, True, False, False, False]
        assert [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list] == ['seed', 'here']
    asyncio.run(run())


def test_qq_self_introduction_and_group_address_do_not_grant_ownership(tmp_path):
    async def run():
        owner_config(tmp_path)
        mai, handle, client = make(tmp_path)
        for group in ('g', 'other'):
            await enroll(mai, handle, client, group)
        await handle(client, event('group', user='guest', text='以后叫我小明就行', id='intro'))
        await handle(client, event('group_at', user='guest', text='你还记得我吗', id='ask'))
        await handle(client, event('group_at', group='other', user='guest', text='你还记得我吗', id='else'))
        await handle(client, event('group_at', user='guest', text='以后叫我小林', id='spoof'))
        notes = mai.transport.submit.await_args_list
        assert [c.kwargs.get('display_name') for c in notes] == ['小明', '小明', None, '小明']
        assert all(c.kwargs.get('nickname') is None for c in notes)
        await handle(client, event('group_at', text='我是谁', id='owner'))
        assert mai.transport.submit.await_args.kwargs['nickname'] == '小林'
    asyncio.run(run())


def test_qq_display_names_keep_symbols_and_recover_missing_names(tmp_path):
    from types import SimpleNamespace

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.get_group_member = AsyncMock(return_value=SimpleNamespace(
            member_openid='guest', bot=False, username='月 亮🌙'))
        await handle(client, event('group', group='other', user='guest', text='嗨', id='outside'))
        client.get_group_member.assert_not_awaited()
        for i, name in enumerate((None, None, '星野☆小雨', '群友123456')):
            msg = event('group', user='guest', text='嗨', id=f'post{i}')
            msg.author.username = name
            await handle(client, msg)
        assert [c.kwargs['display_name'] for c in mai.transport.submit.await_args_list] == [
            '月 亮🌙', '月 亮🌙', '星野☆小雨', '星野☆小雨']
        client.get_group_member.assert_awaited_once_with(group_openid='g', member_openid='guest')
        assert all(c.kwargs['nickname'] is None for c in mai.transport.submit.await_args_list)
    asyncio.run(run())


def test_address_learning_from_distinct_group_replies(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        for i, who in enumerate(('u', 'guest')):
            author = dict(id=who, member_openid=who, bot=False, member_role='member')
            source = dict(member_openid='friend', bot=False)
            incoming = quoted_message('小明，今晚打牌吗', source=source, id='reply'+str(i), author=author,
                                      old_text='以后叫我小白')
            await sdk_handle(handle, client, incoming)
        assert not client.send_to_group.await_count
        await handle(client, event('group', user='friend', text='好呀', id='friend'))
        calls = mai.transport.submit.await_args_list
        assert all(not c.kwargs['mention'] for c in calls)
        assert [c.kwargs.get('display_name') for c in calls] == [None, None, '小明']
    asyncio.run(run())


def test_group_mentions_teach_only_the_addressee_and_use_qq_name_as_fallback(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        mention = dict(scope='single', id='person', member_openid='friend', username='朋友', bot=False, is_you=False)
        for i, who in enumerate(('u', 'guest')):
            author = dict(id=who, member_openid=who, username='小王', bot=False, member_role='member')
            incoming = shared_event('group', content='<@person> 小明，你来吗', message_type=0, ark_data=None,
                                    mentions=[mention], author=author, id='name'+str(i))
            await sdk_handle(handle, client, incoming)
        await handle(client, event('group', user='friend', text='等会儿', id='friend'))
        assert [c.kwargs['display_name'] for c in mai.transport.submit.await_args_list] == ['小王', '小王', '小明']
        await sdk_handle(handle, client, quoted_message('来吗', id='remember',
                                                       source=dict(member_openid='friend', bot=False)))
        assert mai.transport.submit.await_args.args[3] == '【引用回复小明，仅作背景】来吗'
        assert mai.transport.submit.await_args.kwargs['on_reply'] is None
        client.send_to_group.assert_not_awaited()
    asyncio.run(run())


def test_quoted_admin_command_robot_and_inactive_group_stay_out(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        source = dict(id='BOTID', bot=True)
        robot = quoted_message('以后叫我小王', id='robot', source=source)
        robot.author.bot = True
        for incoming in [robot, quoted_message('群码', id='code', source=source),
                         quoted_message('我叫小王', id='off', group_openid='else', group_id='else', source=source)]:
            await sdk_handle(handle, client, incoming)
        client.send_to_group.assert_not_awaited()
        mai.transport.submit.assert_not_awaited()
        assert not mai._members.path.exists()
    asyncio.run(run())


@pytest.mark.parametrize('kind', ['GROUP_MESSAGE_CREATE', 'GROUP_AT_MESSAGE_CREATE'])
def test_gateway_accepts_group_openid_without_legacy_group_id(kind):
    data = dict(id='synthetic', group_openid='g', content='群码', message_type=0,
                timestamp=datetime.now(timezone.utc).isoformat(),
                author=dict(id='u', member_openid='u', member_role='member', bot=False))
    payload = Dispatch.model_validate(dict(op=0, s=1, t=kind, d=data))
    incoming = SothisQQAdapter.payload_to_event(payload)
    assert incoming.group_openid == incoming.group_id == 'g'
    assert 'group_id' not in payload.data
    existing = payload.model_copy(update={'data': dict(data, group_id='original')})
    assert SothisQQAdapter.payload_to_event(existing).group_id == 'original'


async def sdk_handle(handle, client, incoming):
    # 与 Bot.handle_event 同序。全量事件去掉首尾 @ 后仍是 GroupMessageCreateEvent。
    from types import SimpleNamespace
    client.self_info = SimpleNamespace(id='BOTID', username='Sothis')
    await _check_reply(client, incoming)
    _check_at_me(client, incoming)
    await handle(client, incoming)


@pytest.mark.parametrize('kind,text,target', [
    ('group', '<@QQMENTION> 群码', 'self'),
    ('group', '<qqbot-at-user id="QQMENTION" /> /群码', 'self'),
    ('group', '群码', 'self'),
    ('group', '<@MEMBERID> 群码', 'self'),
    ('group_at', ' /群码', None),
    ('group', '群码', None),
])
def test_issue_code_through_sdk_full_group_and_at_events(tmp_path, kind, text, target):
    async def run():
        mai, handle, client = make(tmp_path, wired=False)
        incoming = qq_message(text, kind=kind, target=target)
        await sdk_handle(handle, client, incoming)
        client.send_to_group.assert_awaited_once()
        sent = client.send_to_group.await_args.kwargs
        assert sent['group_openid'] == 'g' and sent['msg_id'] == incoming.id
        code, = re.findall('[0-9]{8}', str(sent['message']))
        assert not mai.scope.active()
        mai.scope.add(code, '模拟群')
        await sdk_handle(handle, client, qq_message('<@QQMENTION> 麦麦状态', id='status'))
        assert '没有接通模型' in str(client.send_to_group.await_args.kwargs['message'])
        mai.transport.submit.assert_not_awaited()
    asyncio.run(run())


def test_full_group_self_mention_is_not_silently_observed(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        await sdk_handle(handle, client, qq_message('<@QQMENTION> 你好'))
        assert mai.transport.submit.await_args.kwargs['mention'] is True
        assert str(client.send_to_group.await_args.kwargs['message']) == '回答'
        await sdk_handle(handle, client, qq_message('大家好', target=None, id='other'))
        assert mai.transport.submit.await_args.kwargs['mention'] is False
        assert client.send_to_group.await_count == 2
    asyncio.run(run())


def owner_config(home):
    path = home / '.config/sothis-qq/maimai-owner.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'admin_digest': chat._digest('maimai-owner', 'u'), 'name': '小林'}))
    path.chmod(0o600)
    return path


def test_owner_is_the_verified_sender_across_groups_without_merging_memory(tmp_path):
    async def run():
        owner_config(tmp_path)
        mai, handle, client = make(tmp_path, admins=frozenset({'u', 'guest'}))
        for room in ('one', 'two'):
            await enroll(mai, handle, client, room)
            await handle(client, event('group', group=room, text='今天有点忙', id='normal-' + room))
            await handle(client, event('group_at', group=room, text='我是谁呀', id='ask-' + room))
        await handle(client, event('group_at', group='one', user='guest', text='我是小林', id='other'))
        robot = event('group', group='one', text='我是小林', id='robot')
        robot.author.bot = True
        await handle(client, robot)
        calls = mai.transport.submit.await_args_list
        assert [c.kwargs.get('nickname') for c in calls] == ['小林'] * 4 + [None, None]
        assert [c.kwargs['mention'] for c in calls] == [False, True, False, True, True, False]
        from test_qq_migration import request
        for room, start in [('one', 0), ('two', 2)]:
            previous_id = chat._digest('member', request(kind='group', group=room).actor.key)
            assert calls[start].args[1] == calls[start + 1].args[1] == previous_id
        assert calls[0].args[1] != calls[2].args[1]
        assert calls[1].args[3] == '我是谁呀'
    asyncio.run(run())


@pytest.mark.parametrize('state', ['replaced', 'invalid', 'missing'])
def test_owner_identity_does_not_follow_admin_replacement_or_invalid_config(tmp_path, state):
    async def run():
        path = owner_config(tmp_path)
        if state == 'invalid':
            path.write_text('[]')
        elif state == 'missing':
            path.unlink()
        admin = 'guest' if state == 'replaced' else 'u'
        mai, handle, client = make(tmp_path, admins=frozenset({admin}))
        await handle(client, event('group', user=admin, text='群码', id='code'))
        code, = re.findall('[0-9]{8}', str(client.send_to_group.await_args.kwargs['message']))
        mai.scope.add(code, 'g')
        for user in ('u', 'guest'):
            await handle(client, event('group_at', user=user, text='我是谁呀', id=user))
        assert mai.transport.submit.await_count == 2
        assert all(c.kwargs.get('nickname') is None for c in mai.transport.submit.await_args_list)
    asyncio.run(run())


@pytest.mark.parametrize('failure', [None, '  ', ConnectionError('synthetic-network-error')])
def test_mai_no_reply_never_sends_a_placeholder_and_next_mention_works(tmp_path, failure):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        mai.transport.submit.side_effect = [failure, '在啊']
        await sdk_handle(handle, client, qq_message('<@QQMENTION> 在吗', id='first'))
        mai.transport.submit.assert_awaited_once()
        client.send_to_group.assert_not_awaited()
        await sdk_handle(handle, client, qq_message('<@QQMENTION> 还在吗', id='next'))
        client.send_to_group.assert_awaited_once()
        sent = client.send_to_group.await_args.kwargs
        assert sent['msg_id'] == 'next' and str(sent['message']) == '在啊'
    asyncio.run(run())


def test_mai_busy_and_offline_are_silent_but_explicit_status_works(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        started, release = asyncio.Event(), asyncio.Event()

        async def wait_for_reply(*args, **kwargs):
            started.set()
            await release.wait()
            return '第一条回复'

        mai.transport.submit.side_effect = wait_for_reply
        pending = asyncio.create_task(handle(client, event('group_at', text='今天怎样', id='one')))
        await asyncio.wait_for(started.wait(), 3)
        second = asyncio.create_task(handle(client, event('group_at', text='还在吗', id='two')))
        done, _ = await asyncio.wait([second], timeout=0.1)
        assert not done
        client.send_to_group.assert_not_awaited()
        mai.transport.submit.assert_awaited_once()
        release.set()
        await asyncio.wait_for(asyncio.gather(pending, second), 3)
        assert [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list] == ['one', 'two']
        assert [c.args[3] for c in mai.transport.submit.await_args_list] == ['今天怎样', '还在吗']
        client.send_to_group.reset_mock()
        mai.transport.submit.reset_mock()
        mai.transport.connected = False
        await handle(client, event('group_at', text='在吗', id='three'))
        client.send_to_group.assert_not_awaited()
        await handle(client, event('group_at', text='麦麦状态', id='status'))
        client.send_to_group.assert_awaited_once()
        assert '离线' in str(client.send_to_group.await_args.kwargs['message'])
        mai.transport.submit.assert_not_awaited()
    asyncio.run(run())


def test_mai_slow_reply_does_not_block_group_members_or_replay_after_resume(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        for room in ('one', 'two'):
            await enroll(mai, handle, client, room)
        client.send_to_group.reset_mock()
        started, release = asyncio.Event(), asyncio.Event()

        async def reply(*args, **kwargs):
            if args[3] == '第一条':
                started.set()
                await release.wait()
            return '答复'

        mai.transport.submit.side_effect = reply
        first = asyncio.create_task(handle(client, event('group_at', group='one', text='第一条', id='a')))
        await asyncio.wait_for(started.wait(), 3)
        await asyncio.wait_for(handle(client, event('group_at', group='one', user='guest', text='第二条', id='b')), 3)
        await asyncio.wait_for(handle(client, event('group_at', group='two', text='另一群', id='c')), 3)
        assert [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list] == ['b', 'c']
        key = mai.scope.listing()['groups'][0]['id']
        mai.scope.change('pause', key, 0)
        mai.scope.change('resume', key, 1)
        release.set()
        await asyncio.wait_for(first, 3)
        assert [c.args[3] for c in mai.transport.submit.await_args_list] == ['第一条', '第二条', '另一群']
        assert [c.kwargs['msg_id'] for c in client.send_to_group.await_args_list] == ['b', 'c']
    asyncio.run(run())


@pytest.mark.parametrize('interruption', ['cancel', 'reconnect'])
def test_mai_interrupted_name_lookup_is_not_replayed(tmp_path, interruption):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        started, release = asyncio.Event(), asyncio.Event()

        async def resolve(user, text, **kwargs):
            if text == '第二条':
                started.set()
                await release.wait()

        mai.transport.connection_epoch = 1
        mai._members.resolve = resolve
        await handle(client, event('group_at', text='第一条', id='one'))
        second = asyncio.create_task(handle(client, event('group_at', text='第二条', id='two')))
        await asyncio.wait_for(started.wait(), 3)
        if interruption == 'cancel':
            second.cancel()
            with pytest.raises(asyncio.CancelledError):
                await second
        else:
            mai.transport.connection_epoch += 1
            release.set()
            await asyncio.wait_for(second, 3)
        mai.transport.submit.assert_awaited_once()
        assert [call.kwargs['msg_id'] for call in client.send_to_group.await_args_list] == ['one']
        await handle(client, event('group_at', text='新问题', id='three'))
        assert client.send_to_group.await_args.kwargs['msg_id'] == 'three'
    asyncio.run(run())


def test_mai_does_not_limit_unanswered_mentions_or_clip_group_text(tmp_path, monkeypatch):
    from test_qq_chat_transport import connected, reply

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        async with connected(monkeypatch) as (wire, ws, incoming, _):
            mai.transport = wire
            body = '这是群里的一段话' * 400
            targets = []
            for i in range(15):
                await handle(client, event('group' if i == 0 else 'group_at', text=body + str(i), id=str(i)))
                received = await incoming.get()
                assert received['message_segment']['data'][-1]['data'] == body + str(i)
                info = received['message_info']
                assert info['additional_config']['at_bot'] == (i > 0)
                targets.append((info['group_info']['group_id'], info['message_id']))
            assert len(set(targets)) == 15
            client.send_to_group.assert_not_awaited()
            for count, i in enumerate([14, 0, 1], start=1):
                await ws.send_json(reply(*targets[i], '回复' + str(i)))
                while client.send_to_group.await_count < count:
                    await asyncio.sleep(.01)
                sent = client.send_to_group.await_args.kwargs
                assert sent['msg_id'] == str(i) and str(sent['message']) == '回复' + str(i)
    asyncio.run(run())


def test_same_sender_burst_while_checking_group_access(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        started, release = asyncio.Event(), asyncio.Event()
        original = mai.epoch

        async def slow_lookup(request):
            if request.event_id == 'first' and not started.is_set():
                started.set()
                await release.wait()
            return await original(request)

        mai.epoch = slow_lookup
        first = asyncio.create_task(handle(client, event('group_at', text='第一句', id='first')))
        await asyncio.wait_for(started.wait(), 3)
        second = asyncio.create_task(handle(client, event('group_at', text='第二句', id='second')))
        await asyncio.sleep(0.02)
        release.set()
        await asyncio.wait_for(asyncio.gather(first, second), 3)
        assert [c.args[3] for c in mai.transport.submit.await_args_list] == ['第一句', '第二句']
        assert {c.kwargs['msg_id'] for c in client.send_to_group.await_args_list} == {'first', 'second'}
    asyncio.run(run())


def test_slash_status_stays_local_with_model_ready(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        await sdk_handle(handle, client, qq_message('<@MEMBERID> /麦麦状态'))
        mai.transport.submit.assert_not_awaited()
        assert str(client.send_to_group.await_args.kwargs['message']) == '本群已接入麦麦。'
    asyncio.run(run())


@pytest.mark.parametrize('kind,text', [
    ('group', '群码'), ('group', '/群码'), ('group_at', '群码'), ('group', '<@MEMBERID> 群码')
])
def test_group_code_ignores_non_admin_even_in_enrolled_group(tmp_path, kind, text):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        incoming = qq_message(text, kind=kind, target='self' if '<@' in text else None,
                              author=dict(id='guest', member_openid='guest', bot=False, member_role='admin'))
        with patch.object(mai, 'issue', new_callable=AsyncMock) as issue:
            await sdk_handle(handle, client, incoming)
            issue.assert_not_awaited()
        client.send_to_group.assert_not_awaited()
        mai.transport.submit.assert_not_awaited()
        await handle(client, event('group', user='guest', text='ping', id='normal'))
        assert 'pong' in str(client.send_to_group.await_args.kwargs['message']).lower()
    asyncio.run(run())


def test_group_code_never_defaults_to_public_without_admin(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path, admins=frozenset())
        await handle(client, event('group', text='群码'))
        client.send_to_group.assert_not_awaited()
        mai.transport.submit.assert_not_awaited()
        assert not mai.scope.path.exists()
    asyncio.run(run())


def test_code_does_not_respond_to_foreign_mentions_quotes_bots_or_private(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        foreign = qq_message('<@QQMENTION> 群码', target='other')
        robot = qq_message('群码', id='loop')
        robot.author.bot = True
        quoted = qq_message('群码', id='quoted', reply=dict(msg_idx='old', content='群码', message_type=0))
        for incoming in [foreign, robot, quoted, qq_message('<@all> 群码', id='everyone')]:
            await sdk_handle(handle, client, incoming)
        await handle(client, event('c2c', text='群码'))
        client.send_to_group.assert_not_awaited()
        client.send_to_c2c.assert_not_awaited()
        mai.transport.submit.assert_not_awaited()
        assert not mai.scope.path.exists()
    asyncio.run(run())


def test_explicit_multiple_rooms_only_and_no_original_command_or_bot_loop(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        for room in ('one', 'two'):
            await enroll(mai, handle, client, room)
        for kind, msg in [('group', '别人聊天'), ('group_at', '有人吗'), ('c2c', '你好')]:
            await handle(client, event(kind, group='other', text=msg, id=kind))
        mai.transport.submit.assert_not_awaited()
        for room in ('one', 'two'):
            incoming = event('group', group=room, text='今天八强')
            await handle(client, incoming)
            await handle(client, incoming)
            await handle(client, event('group_at', group=room, id='ask', text='今天打得如何'))
            await handle(client, event('group', group=room, id='link', text='https://example.com'))
            await handle(client, event('group_at', group=room, id='ping', text='ping'))
            await handle(client, event('group_at', group=room, id='price', text='卡价 青眼白龙'))
            robot = event('group_at', group=room, user='robot', id='loop', text='你好')
            robot.author.bot = True
            await handle(client, robot)
        calls = mai.transport.submit.await_args_list
        assert [c.kwargs['mention'] for c in calls] == [False, True, False, True]
        assert calls[0].args[:2] == calls[1].args[:2]
        assert calls[0].args[0] != calls[2].args[0] and calls[0].args[1] != calls[2].args[1]
        assert all(re.fullmatch('[a-f0-9]{64}', x) for c in calls for x in c.args[:3])
        replies = client.send_to_group.await_args_list
        assert [c.kwargs['group_openid'] for c in replies if c.kwargs['msg_id'] == 'ask'] == ['one', 'two']
        assert not any(c.kwargs['msg_id'] == 'loop' for c in replies)
        with patch('sothis_bot.qq_official.help.send_help', new_callable=AsyncMock) as help:
            for room in ('one', 'other'):
                await handle(client, event('group_at', group=room, id='help', text='帮助'))
            assert [c.kwargs for c in help.await_args_list] == [{'chat': 'maimai'}, {}]
    asyncio.run(run())


def test_pause_disarms_inflight_but_does_not_block_normal_commands(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'target')
        started, release = asyncio.Event(), asyncio.Event()

        async def reply(*args, **kwargs):
            started.set()
            await release.wait()
            return '迟到的回复'

        mai.transport.submit.side_effect = reply
        pending = asyncio.create_task(handle(client, event('group_at', group='target', text='你好')))
        await asyncio.wait_for(started.wait(), 3)
        await handle(client, event('group_at', group='target', text='ping', id='ping'))
        assert 'pong' in str(client.send_to_group.await_args.kwargs['message']).lower()
        key = mai.scope.listing()['groups'][0]['id']
        mai.scope.change('pause', key, 0)
        await handle(client, event('group', group='target', text='不应转发', id='later'))
        mai.scope.change('resume', key, 1)
        release.set()
        await pending
        mai.transport.submit.assert_awaited_once()
        assert client.send_to_group.await_count == 2
    asyncio.run(run())


def test_missing_key_never_observes_and_status_visible(tmp_path):
    async def run():
        mai, handle, client = make(tmp_path, wired=False)
        await enroll(mai, handle, client, 'g')
        for n, kind in enumerate(['group', 'group_at']):
            await handle(client, event(kind, text='你好', id=str(n)))
        mai.transport.submit.assert_not_awaited()
        assert '没有接通模型' in str(client.send_to_group.await_args.kwargs['message'])
        mai._pulse(mai._status())
        assert mai.scope.listing()['groups'][0]['status'] == 'unconfigured'
    asyncio.run(run())


def test_mai_setup_has_no_legacy_pair_prompt_or_visible_key(monkeypatch, capsys):
    key = 'sk-' + 'synthetic' * 3
    public = iter(['proj_test', (chat._today() + timedelta(days=1)).isoformat()])
    monkeypatch.setattr('builtins.input', lambda _: next(public))
    calls = []
    monkeypatch.setattr(setup_qq_chat.subprocess, 'run', lambda *a, **kw: calls.append(kw))
    with patch.object(setup_qq_chat.getpass, 'getpass', return_value=key) as hidden:
        assert setup_qq_chat.main(['--maimai']) == 0
        hidden.assert_called_once()
    assert json.loads(calls[0]['input'])['pair_digest'] == '0' * 64
    assert key not in capsys.readouterr().out



def test_mai_sticker_and_image_search_are_scoped_group_media(tmp_path, monkeypatch):
    from sothis_bot.qq_official import mai_images as pictures
    from sothis_bot.qq_official.mai_stickers import sticker

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        search = AsyncMock(return_value=[dict(image_url='https://example.org/p.jpg',
                                              source_website_url='https://example.org/source')])
        fetch = AsyncMock(return_value=sticker('探头'))
        monkeypatch.setattr(pictures, 'free_picture', AsyncMock(return_value=None))
        monkeypatch.setattr(pictures.mai_search, 'image_results', search)
        monkeypatch.setattr(pictures, 'download', fetch)
        await handle(client, event('group_at', group='other', id='other', text='搜图 富士山'))
        await handle(client, event('group', id='ambient', text='搜图 富士山'))
        search.assert_not_awaited()
        await handle(client, event('group_at', id='stick', text='发个开心的表情包'))
        await handle(client, event('group_at', id='find', text='帮我找一张富士山的图片'))
        await handle(client, event('group_at', id='find', text='搜图 富士山'))
        search.assert_awaited_once_with(mai.service, '富士山')
        fetch.assert_awaited_once_with('https://example.org/p.jpg')
        cb = mai.transport.submit.await_args.kwargs['on_reply']
        await cb('哈哈', sticker='笑')
        sent = [c.kwargs for c in client.send_to_group.await_args_list]
        assert [r['msg_id'] for r in sent] == ['stick', 'find', 'ambient']
        for r in sent:
            data = r['message']['file_image'][0].data['content']
            assert pictures.checked(data) == data
        assert sent[0]['message']['file_image'][0].data['content'] == sticker('开心')
        assert not sent[1]['message'].extract_plain_text()
        assert sent[2]['message']['file_image'][0].data['content'] == sticker('笑')
        assert sent[2]['message'].extract_plain_text() == '哈哈'
    asyncio.run(run())


def test_mai_resends_only_exact_group_quote_and_never_sends_image_to_model(tmp_path, monkeypatch):
    from sothis_bot.qq_official import mai_images as pictures
    from sothis_bot.qq_official.mai_stickers import sticker

    async def run():
        mai, handle, client = make(tmp_path)
        for room in ['g', 'other']:
            await enroll(mai, handle, client, room)
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        url = 'https://gchat.qpic.cn/gchatpic_new/demo'
        fetch = AsyncMock(return_value=sticker('开心'))
        monkeypatch.setattr(pictures, 'download', fetch)
        img = dict(content_type='image/png', url=url)
        await sdk_handle(handle, client, shared_event('group', message_type=1, content='', id='source',
                         message_scene=dict(source='default', ext=['msg_idx=ref']), attachments=[img], ark_data=None))
        await sdk_handle(handle, client, quoted_message('再发一遍', index='ref', id='ask'))
        fetch.assert_awaited_once_with(url, qq=True)
        mai.transport.submit.assert_not_awaited()
        other = quoted_message('再发一遍', index='ref', id='ask2')
        other.group_openid = 'other'
        await sdk_handle(handle, client, other)
        fetch.assert_awaited_once()
        embed = dict(content='', msg_idx='other-image', message_type=1, attachments=[img])
        await sdk_handle(handle, client, shared_event('group', message_type=103, content='把这张图再发一下',
                         message_scene=dict(source='default', ext=['ref_msg_idx=other-image']),
                         msg_elements=[embed], id='ask3', ark_data=None))
        assert fetch.await_count == 2
        sent = [c.kwargs for c in client.send_to_group.await_args_list]
        assert [r['msg_id'] for r in sent] == ['ask', 'ask3']
        assert all(r['message']['file_image'] and r['group_openid'] == 'g' for r in sent)
        assert url not in repr(mai.transport.submit.await_args_list)
    asyncio.run(run())


def test_picture_sources_and_image_bytes_are_checked():
    from sothis_bot.qq_official import mai_images as pictures
    from sothis_bot.qq_official.mai_replies import quoted_author
    from sothis_bot.qq_official.mai_stickers import sticker

    assert pictures.intent('搜图 富士山', False).value == '富士山'
    assert pictures.intent('发一张猫猫的照片', False).value == '猫猫'
    assert pictures.intent('发个表情包', False).kind == 'sticker'
    assert pictures.intent('这张图真好看', False) is None
    assert pictures.intent('再发一遍', False) is None
    assert pictures.intent('再发一遍', True).kind == 'repeat'
    for value in ('http://example.org/a', 'https://127.0.0.1/a', 'https://[::1]/',
                  'https://example.org:8080/', 'file:///tmp/foo', 'https://foo@host.com/'):
        with pytest.raises(ValueError):
            pictures._url(value)
    with pytest.raises(ValueError):
        pictures._url('https://example.org/a', qq=True)
    with pytest.raises(OSError):
        pictures.checked(b'<html></html>')
    img = dict(content_type='image/png', url='https://gchat.qpic.cn/x')
    quote = dict(message_type=103, message_scene=dict(ext=['ref_msg_idx=ref']), group_openid='g',
                 msg_elements=[dict(group_openid='other', msg_idx='ref', attachments=[img])])
    assert not quoted_author(quote).image
    for mood in ('开心', '害羞', '生气', '吃瓜', '疑惑', '困了', '震惊', '无语', '委屈', '赞同', '探头'):
        assert pictures.checked(sticker(mood)).startswith(b'\x89PNG')



def test_addressed_search_without_usable_image_does_not_swallow_mention(tmp_path, monkeypatch):
    from sothis_bot.qq_official import mai_images as pictures

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        search = AsyncMock(return_value=[])
        monkeypatch.setattr(pictures, 'free_picture', AsyncMock(return_value=None))
        monkeypatch.setattr(pictures.mai_search, 'image_results', search)
        incoming = qq_message('搜图 富士山', id='empty-results')
        await sdk_handle(handle, client, incoming)
        await sdk_handle(handle, client, incoming)
        search.assert_awaited_once_with(mai.service, '富士山')
        client.send_to_group.assert_awaited_once()
        msg = client.send_to_group.await_args.kwargs
        assert msg['msg_id'] == 'empty-results'
        assert '富士山' in msg['message'].extract_plain_text()
        assert '稍后再试' not in msg['message'].extract_plain_text()
    asyncio.run(run())


@pytest.mark.parametrize('scenario', ['no_source', 'blocked', 'no_download', 'budget', 'timeout', 'paused'])
def test_image_search_recovers_or_explains_without_second_call(tmp_path, monkeypatch, scenario):
    from sothis_bot.qq_official import mai_images as pictures

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        item = dict(image_url='https://cdn.example.org/image.jpg?private=synthetic',
                    source_website_url='https://example.org/source')
        if scenario == 'no_source':
            del item['source_website_url']
        if scenario == 'blocked':
            item['image_url'] = 'https://127.0.0.1/a'
        search = AsyncMock(return_value=[item])
        if scenario == 'budget':
            search.side_effect = pictures.mai_search.NoBudget
        if scenario == 'timeout':
            search.side_effect = TimeoutError
        async def download(value):
            if scenario == 'no_download':
                raise OSError
            if scenario == 'paused':
                group, = mai.scope.listing()['groups']
                mai.scope.change('pause', group['id'], group['revision'])
            return b'synthetic'
        fetch = AsyncMock(side_effect=download)
        monkeypatch.setattr(pictures, 'free_picture', AsyncMock(return_value=None))
        monkeypatch.setattr(pictures.mai_search, 'image_results', search)
        monkeypatch.setattr(pictures, 'download', fetch)
        await sdk_handle(handle, client, qq_message('搜图 富士山', id='picture'))
        search.assert_awaited_once()
        mai.transport.submit.assert_not_awaited()
        if scenario == 'paused':
            client.send_to_group.assert_not_awaited()
            return
        client.send_to_group.assert_awaited_once()
        sent = client.send_to_group.await_args.kwargs['message']
        text = sent.extract_plain_text()
        assert 'synthetic' not in text and '稍后再试' not in text and 'https://' not in text
        if scenario == 'no_source':
            assert sent['file_image'] and not text
        else:
            assert text and not sent['file_image']
        if scenario in ('blocked', 'no_download'):
            assert text == '没拿到能直接发的图。'
        if scenario in ('blocked', 'budget', 'timeout'):
            fetch.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('text,query', [
    ('帮我找一张初音未来的壁纸', '初音未来壁纸'), ('搜图 芙莉莲', '芙莉莲'),
    ('来张二次元插画', '二次元插画'), ('来个熊猫头的表情包', '熊猫头表情包'),
    ('发个二次元摸头表情包', '二次元摸头表情包'), ('搜表情包 奶龙', '奶龙表情包'),
    ('找个初音猫猫表情包', '初音猫猫表情包'), ('发张抱抱动图', '抱抱动图'),
])
def test_mai_image_keyword_routing(text, query):
    from sothis_bot.qq_official import mai_images as pictures
    assert pictures.intent(text, False) == pictures.Picture('web', query)


def test_mai_free_character_and_wallpaper_safety(monkeypatch):
    from sothis_bot.qq_official import mai_image_sources as sources, mai_images as pictures

    def person(id, collects, nsfw=False, name='初音未来'):
        return dict(id=id, nsfw=nsfw, name='ミク', stat=dict(collects=collects),
                    infobox=[dict(key='简体中文名', value=name),
                             dict(key='别名', value=[dict(k='罗马字', v='Hatsune Miku')])],
                    images=dict(large=f'https://lain.bgm.tv/{id}.jpg'))

    async def api(client, site, url, **kwargs):
        if site == 'bangumi':
            assert kwargs['json'] == {'keyword': '初音未来'}
            return dict(data=[person(1, 80, True), person(2, 60, name='初音未来酱'), person(3, 1), person(4, 10)])
        assert site == 'wallhaven' and kwargs['params']['q'] == 'Hatsune Miku'
        assert kwargs['params']['purity'] == '100'
        return dict(data=[dict(id='a', purity='sketchy', path='https://w.wallhaven.cc/a.jpg'),
                          dict(id='b', purity='sfw', path='https://w.wallhaven.cc/b.jpg',
                               thumbs=dict(large='https://th.wallhaven.cc/b.jpg'))])

    async def run():
        fetch = AsyncMock(side_effect=[b'portrait', ValueError, b'thumb'])
        paid = AsyncMock()
        monkeypatch.setattr(sources, '_json', api)
        monkeypatch.setattr(pictures, 'download', fetch)
        monkeypatch.setattr(pictures.mai_search, 'image_results', paid)
        assert await pictures.web_picture(None, '初音未来') == (b'portrait', '来源 https://bgm.tv/character/4')
        assert await pictures.web_picture(None, '初音未来壁纸') == (b'thumb', '来源 https://wallhaven.cc/w/b')
        assert [c.args[0] for c in fetch.await_args_list] == [
            'https://lain.bgm.tv/4.jpg', 'https://w.wallhaven.cc/b.jpg', 'https://th.wallhaven.cc/b.jpg']
        paid.assert_not_awaited()
    asyncio.run(run())


def test_mai_free_meme_sources_and_wiki_reach_qq(tmp_path, monkeypatch):
    from sothis_bot.qq_official import mai_image_sources as sources, mai_images as pictures
    from sothis_bot.qq_official.mai_stickers import sticker

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        paid = AsyncMock()
        fetch = AsyncMock(return_value=sticker('开心'))
        api = AsyncMock(side_effect=[
            dict(categories=[dict(name='金馆长熊猫', items=[dict(file='../bad.webp'), dict(file='1.webp')])]),
            dict(results=[dict(url='https://example.org/invalid'), dict(url='https://nekos.best/api/v2/pat/2.gif')]),
            {}, {}, dict(query=dict(pages={'1': dict(ns=0, title='富士山',
                                                    thumbnail=dict(source='https://upload.wikimedia.org/fuji.jpg'))}))
        ])
        monkeypatch.setattr(sources, '_catalog', (0, {}))
        monkeypatch.setattr(sources, '_json', api)
        monkeypatch.setattr(pictures, 'download', fetch)
        monkeypatch.setattr(pictures.mai_search, 'image_results', paid)
        await handle(client, event('group_at', group='other', id='other', text='发个熊猫头表情包'))
        assert (await pictures.web_picture(mai.service, '群码 1234567'))[0] is None
        api.assert_not_awaited()
        for i, text in enumerate(['发个熊猫头表情包', '搜图 熊猫头', '来个二次元摸头表情包', '搜图 富士山']):
            await sdk_handle(handle, client, qq_message(text, id=f'img-{i}'))
        assert [c.args[1] for c in api.await_args_list] == ['meme', 'nekos', 'bangumi', 'bangumi', 'wiki']
        assert [c.args[0].split('/')[2] for c in fetch.await_args_list] == [
            'meme.smyhub.com', 'meme.smyhub.com', 'nekos.best', 'upload.wikimedia.org']
        sent = [c.kwargs['message'] for c in client.send_to_group.await_args_list]
        assert len(sent) == 4 and all(m['file_image'] and not m.extract_plain_text() for m in sent)
        paid.assert_not_awaited()
        mai.transport.submit.assert_not_awaited()
    asyncio.run(run())


@pytest.mark.parametrize('failure', [TimeoutError(), {'data': [None]}])
def test_mai_bad_index_still_tries_other_free_sources(monkeypatch, failure):
    from sothis_bot.qq_official import mai_image_sources as sources, mai_images as pictures

    async def run():
        paid = AsyncMock()
        monkeypatch.setattr(pictures.mai_search, 'image_results', paid)
        page = dict(ns=0, title='富士山', thumbnail=dict(source='https://upload.wikimedia.org/fuji.jpg'))
        api = AsyncMock(side_effect=[failure, dict(query=dict(pages={'1': page}))])
        monkeypatch.setattr(sources, '_json', api)
        monkeypatch.setattr(pictures, 'download', AsyncMock(return_value=b'local'))
        image, caption = await pictures.web_picture(None, '富士山')
        assert image == b'local' and 'zh.wikipedia.org' in caption
        assert [c.args[1] for c in api.await_args_list] == ['bangumi', 'wiki']
        paid.assert_not_awaited()
    asyncio.run(run())


def test_mai_free_timeout_falls_back_only_once(tmp_path, monkeypatch):
    from sothis_bot.qq_official import mai_images as pictures

    async def run():
        mai, _, _ = make(tmp_path)
        monkeypatch.setattr(pictures, 'free_picture', AsyncMock(side_effect=TimeoutError))
        search = AsyncMock(return_value=[])
        monkeypatch.setattr(pictures.mai_search, 'image_results', search)
        assert (await pictures.web_picture(mai.service, '芙莉莲'))[0] is None
        search.assert_awaited_once_with(mai.service, '芙莉莲')
    asyncio.run(run())


@pytest.mark.parametrize('direct', [False, True])
def test_mai_autonomous_sticker_preserves_reply_and_never_searches_chat(tmp_path, monkeypatch, direct):
    from sothis_bot.qq_official import mai_image_sources as sources, mai_images as pictures
    from sothis_bot.qq_official.mai_stickers import sticker

    async def run():
        mai, handle, client = make(tmp_path)
        await enroll(mai, handle, client, 'g')
        mai.transport.submit.return_value = None
        client.send_to_group.reset_mock()
        client.send_to_group.return_value = {'id': 'sent'}
        paid = AsyncMock()
        api = AsyncMock(return_value=dict(results=[dict(url='https://nekos.best/api/v2/pat/2.gif')]))
        image = sticker('赞同')
        fetch = AsyncMock(return_value=image)
        monkeypatch.setattr(sources, '_json', api)
        monkeypatch.setattr(pictures, 'download', fetch)
        monkeypatch.setattr(pictures.mai_search, 'image_results', paid)
        await handle(client, event('group_at' if direct else 'group', id='ordinary', text='今天累坏了'))
        reply = mai.transport.submit.await_args.kwargs['on_reply']
        await reply('歇会儿吧', sticker='安慰 摸头 今天累坏了')
        await reply('重复', sticker='开心')
        client.send_to_group.assert_awaited_once()
        sent = client.send_to_group.await_args.kwargs
        assert sent['msg_id'] == 'ordinary'
        assert sent['message'].extract_plain_text() == '歇会儿吧'
        assert sent['message']['file_image'][0].data['content'] == image
        api.assert_awaited_once()
        assert api.await_args.args[1:] == ('nekos', 'https://nekos.best/api/v2/pat')
        assert not api.await_args.kwargs
        fetch.assert_awaited_once_with('https://nekos.best/api/v2/pat/2.gif')
        paid.assert_not_awaited()
    asyncio.run(run())


def test_mai_autonomous_series_fallback_is_free(monkeypatch):
    from sothis_bot.qq_official import mai_images as pictures
    from sothis_bot.qq_official.mai_stickers import sticker

    async def run():
        free = AsyncMock(side_effect=[(b'meme', '来源 https://example.org'), TimeoutError()])
        paid = AsyncMock()
        monkeypatch.setattr(pictures, 'free_picture', free)
        monkeypatch.setattr(pictures.mai_search, 'image_results', paid)
        assert await pictures.automatic_sticker('开心 初音猫猫') == b'meme'
        assert await pictures.automatic_sticker('赞同') == sticker('赞同')
        assert await pictures.automatic_sticker('https://example.org/private') == sticker('探头')
        assert [c.args[0] for c in free.await_args_list] == ['初音猫猫表情包', '点赞动图']
        paid.assert_not_awaited()
    asyncio.run(run())

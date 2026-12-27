"""模拟 QQ 官方群聊事件，验证禁言命令及拒绝歧义目标的边界。"""
import asyncio
from types import SimpleNamespace

from nonebot.adapters.qq.bot import _check_at_me, _check_reply
import pytest

from sothis_bot.qq_official.mai_mute_command import MuteCommand, parse_mute
from test_official_shared_video import shared_event


BOT = SimpleNamespace(self_id='app', self_info=SimpleNamespace(id='BOTID', username='测试机器人'))
SELF = dict(scope='single', id='bot_token', member_openid='bot_member', username='测试机器人',
            bot=True, is_you=True)
FRIEND = dict(scope='single', id='token', member_openid='guest', username='测试群友', bot=False, is_you=False)
AUTHOR = dict(id='token', member_openid='guest', bot=False)
INVALID = MuteCommand('invalid')


def parse(text, *mentions, kind='group', **other):
    fields = dict(content=text, message_type=0, ark_data=None, mentions=list(mentions))
    incoming = shared_event(kind, **{**fields, **other})
    asyncio.run(_check_reply(BOT, incoming))
    _check_at_me(BOT, incoming)
    return parse_mute(incoming, BOT)


def quote(text, *mentions, author=AUTHOR, body='禁言十天', ext=None):
    return parse(text, *mentions, message_type=103,
                 message_scene=dict(source='default', ext=ext or ['msg_idx=current', 'ref_msg_idx=original']),
                 msg_elements=[dict(content=body, msg_idx='original', message_type=0, author=author)])


@pytest.mark.parametrize('kind', ['group', 'group_at'])
def test_actual_at_uses_member_openid_not_mention_token(kind):
    assert parse('<@bot_token> /禁言 <@token> 10 分钟', SELF, FRIEND, kind=kind) == MuteCommand('mute', 'guest', 600)
    assert parse('<@token> 禁言 10 分钟', FRIEND, kind=kind) == MuteCommand('mute', 'guest', 600)
    assert parse('把 <qqbot-at-user id="token" /> 禁言五分钟', FRIEND, kind=kind) == MuteCommand('mute', 'guest', 300)
    assert parse('<@guest> 解禁 <@bot_token>', FRIEND, SELF, kind=kind) == MuteCommand('unmute', 'guest')
    assert parse('／解除禁言', FRIEND, kind=kind) == MuteCommand('unmute', 'guest')


@pytest.mark.parametrize(('expression', 'seconds'), [
    ('禁言', 300), ('把他禁言十分钟', 600), ('帮我把她禁言两小时', 7200),
    ('禁言1秒', 1), ('禁言三十天', 2592000), ('禁言 2592000 秒', 2592000),
    ('禁言九十九分', 5940), ('禁言他十一秒钟', 11),
])
def test_explicit_durations_and_default(expression, seconds):
    assert quote(expression, body='这段引用中的 解禁 和 @ 不能当作命令') == MuteCommand('mute', 'guest', seconds)


def test_quote_requires_match_and_cache_when_author_is_missing():
    assert quote('解禁') == MuteCommand('unmute', 'guest')
    assert quote('<@token> 解除禁言', FRIEND) == MuteCommand('unmute', 'guest')
    assert quote('解禁', author=None) == MuteCommand('unmute', ref_idx='original')
    assert quote('禁言他 5 分钟', author=None) == MuteCommand('mute', seconds=300, ref_idx='original')
    assert quote('<@token> 禁言他 5 分钟', author={'id': 'token', 'bot': False}) == MuteCommand(
        'mute', seconds=300, ref_idx='original')
    assert quote('禁言 <@token>', FRIEND, author=None) == MuteCommand('mute', 'guest', 300, 'original')
    assert quote('禁言', author={'member_openid': 'guest'}) == MuteCommand('mute', 'guest', 300, 'original')
    assert quote('解禁', author=dict(AUTHOR, bot=True)) == INVALID
    assert quote('解禁', author=dict(AUTHOR, member_openid='u')) == INVALID
    assert quote('禁言 <@token>', FRIEND, author=dict(AUTHOR, member_openid='other')) == INVALID
    assert quote('禁言', ext=['msg_idx=here']) == INVALID
    assert quote('禁言', ext=['msg_idx=original', 'ref_msg_idx=original']) == INVALID
    assert quote('禁言', ext=['ref_msg_idx=original', 'ref_msg_idx=other']) == INVALID


def test_conflicting_or_cross_group_reference_never_falls_back_to_cache():
    item = dict(content='正文', msg_idx='one', message_type=0, author=AUTHOR)
    for items in ([dict(item, group_openid='elsewhere')], [item, item]):
        assert parse('禁言', message_type=103, msg_elements=items, message_scene=dict(
            source='default', ext=['msg_idx=current', 'ref_msg_idx=one'])) == INVALID


@pytest.mark.parametrize('text', ['禁言0秒', '禁言-3分钟', '禁言31天', '禁言2592001秒', '禁言10', '解禁1分钟',
                                  '禁言10.5分', '禁言1分30秒', '禁言10 <@token> 5分'])
def test_malformed_time_never_falls_back_to_default(text):
    assert parse(text, FRIEND) == INVALID


def test_no_implicit_nickname_target_fake_at_or_multiple_people():
    assert parse('禁言') == INVALID
    assert parse('禁言 @朋友') == INVALID
    assert parse('禁言 <@token>') == INVALID
    assert parse('禁言 <@forged>', FRIEND) == INVALID
    assert parse('禁言 <@all>', FRIEND) == INVALID
    assert parse('禁言', dict(scope='all', username='全体成员', is_you=True)) == INVALID
    assert parse('禁言', SELF) == INVALID
    assert parse('禁言', dict(FRIEND, bot=True)) == INVALID
    assert parse('禁言', dict(FRIEND, member_openid='u')) == INVALID
    assert parse('禁言', FRIEND, dict(FRIEND, id='second', member_openid='another')) == INVALID
    assert parse('禁言', dict(FRIEND, member_openid='../not-a-member')) == INVALID
    assert 'guest' not in repr(parse('禁言', FRIEND))


@pytest.mark.parametrize(('text', 'action'), [
    ('/禁言状态', 'status'), ('开启自主禁言', 'auto_on'), ('关闭自主禁言', 'auto_off'),
])
def test_controls_are_separate_from_member_operations(text, action):
    assert parse(text) == MuteCommand(action)
    assert parse('<@bot_token> ' + text, SELF) == MuteCommand(action)
    assert parse(text, FRIEND) == INVALID
    assert quote(text) == INVALID


def test_ordinary_conversations_and_unsupported_sources_do_not_become_commands():
    for text in ('能不能禁言', '禁言有什么用', '禁言吗', '禁言10分钟？', '禁言时间设置', '例如禁言他1分钟',
                 '不要禁言他', '帮我查禁言记录', '他说“禁言10分钟”', '踢人', '群码'):
        assert quote(text) is None
    assert parse('解禁', kind='c2c') is None
    assert parse('禁言', FRIEND, message_type=102) is None
    assert parse('禁言', FRIEND, author=dict(AUTHOR, bot=True, member_role='member')) is None
    assert parse('禁言', FRIEND, attachments=[dict(content_type='image/png', url='https://example.org/1.png')]) is None

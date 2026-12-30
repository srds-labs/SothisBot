"""关联 Sothis 的回复目标与主人身份，按群减少重复套用说法。"""
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime
import re
import time

from maibot_sdk import HookHandler, MaiBotPlugin


_REPLY_LIFETIME = 3600  # 与桥接器的 QQ 群原消息回复窗口一致。
_RUN = re.compile(r'[一-鿿]{2,}|[a-zA-Z]{2,12}')
_COMMON = frozenset('自己 我们 你们 他们 这个 那个 现在 已经 怎么 什么 还是 如果 就是 但是 所以 时候 可以 '
                    '这样 那样 这种 那种 因为 这个时候 你的 我的 他的 不是 只是 一个 有点 真的 感觉 其实 '
                    '的是 的话 的人 还有 一下 可能 应该 才是 事情 时候 有人 对方 怎么说'.split())


def _fragments(text, longest=8):
    # 只用连续的短片段做比较。每条消息同一说法最多计一次。
    found = set()
    for run in _RUN.findall(text):
        if run.isascii():
            found.add(run.lower())
        else:
            for size in range(2, min(len(run), longest) + 1):
                found.update(run[i:i + size] for i in range(len(run) - size + 1))
    return found - _COMMON


def _overused(history, question):
    hits = Counter()
    recent = set()
    for index, (_, _, text, _) in enumerate(reversed(history)):
        parts = _fragments(text)
        hits.update(parts)
        if index < 4:
            recent.update(parts)
    # 当前话题里的专名、提问者主动引用的词照常使用。
    question = question.lower()
    phrases = []
    for word in sorted(recent, key=lambda w: (-hits[w], -len(w), w)):
        if hits[word] < 2 or word in question:
            continue
        if any(word in other or other in word for other in phrases):
            continue
        phrases.append(word)
        if len(phrases) == 3:
            break
    return phrases


def _echo_source(message, history):
    # 只有同群纯文字的整句复读才算引用。保留短回应、补充、追问和实际引用。
    if (not history or message.get('reply_to') or message.get('is_at') or message.get('is_mentioned')
            or message.get('is_notify') or message.get('is_command')):
        return None
    text = message.get('processed_plain_text')
    if (not isinstance(text, str) or len(text.strip()) < 8
            or message.get('raw_message') != [{'type': 'text', 'data': text}]):
        return None
    stamp = float(message['timestamp'])
    for sent, mid, original, _ in reversed(history):
        if 0 <= stamp - sent <= 120 and original == text:
            return mid
    return None


def _reply_tools(tools, direct):
    """只调整 QQ 回复所需的目标，保留麦麦原有的决策工具、参数和分析方式。"""
    for index, tool in enumerate(tools):
        func = tool.get('function', {})
        if func.get('name') != 'reply':
            continue
        schema = func.get('parameters', {})
        props = dict(schema.get('properties', {}))
        target = props.get('msg_id', {})
        if target.get('type') != 'string':
            return None
        required = list(schema.get('required', []))
        if 'attach_emoji' in props:
            props['attach_emoji'] = dict(props['attach_emoji'], description=(
                '接梗、安慰或一起激动时，可以主动给这句配一张表情包。'
                '用 emotion 写情绪，content 可选，写动作如摸头、抱抱、捂脸、鼓掌，或系列如熊猫头、奶龙、初音猫猫。'
                '按动作或情绪找二次元动图，指定系列会随机选一张。别连续刷同一种，严肃话题和长解释不用。'))
        if direct and 'msg_id' not in required:
            props['msg_id'] = dict(target, description='回复本次 @ 可留空，回复其他消息需指定该条 msg_id。')
        else:
            props['msg_id'] = dict(target, minLength=1, description='填本群近 60 分钟内要回应的真人发言的 msg_id。')
            if 'msg_id' not in required:
                required.append('msg_id')
        updated = list(tools)
        parameters = dict(schema, properties=props, required=required)
        description = (func.get('description') or '') + (
            '\n群聊先看这话是对谁说的。标有「仅作背景」的消息不要回，也别借别的消息代答。'
            '直接问你就接话。别人互相问答、接着聊或事情已说完时，选 wait。'
            '面向大家的话题，有具体想法或自然接得上的梗再参与。只想附和、复述或硬找个问题就等一等。')
        updated[index] = dict(tool, function=dict(func, parameters=parameters, description=description))
        return updated
    return None


def _compact_past_replies(items, before):
    """仅在本次请求副本中省略较早的旧分析。工具结果包含实际发言，必须原样保留。"""
    turns = {}
    for index, item in enumerate(items):
        if item.get('item_type') not in ('FunctionCallItem', 'FunctionCallOutputItem'):
            continue
        turn = item.get('meta', {}).get('logical_turn_id')
        if isinstance(turn, str) and turn:
            turns.setdefault(turn, []).append(index)

    completed = []
    for indices in turns.values():
        if len(indices) != 2 or indices[1] >= before:
            continue
        index, end = indices
        call = items[index].get('tool_call') or {}
        result = items[end]
        if (items[index]['item_type'] == 'FunctionCallItem' and call.get('func_name') == 'reply'
                and result['item_type'] == 'FunctionCallOutputItem' and result.get('tool_name') == 'reply'
                and call.get('call_id') and call['call_id'] == result.get('call_id')
                and result.get('success') is True and result.get('output')):
            completed.append(index)

    # 最近两轮可能正在追问，连原来的分析和语气意图都留下。
    for index in completed[:-2]:
        item = items[index]
        call = item['tool_call']
        args = call.get('args')
        if not isinstance(args, dict) or not isinstance(args.get('chat_anlyze'), str):
            continue
        if len(args['chat_anlyze']) <= 12:
            continue
        kept = {k: v for k, v in args.items() if k not in ('reply_intent', 'expression_intent')}
        kept['chat_anlyze'] = '旧分析已省略'
        items[index] = {**item, 'tool_call': {**call, 'args': kept}}


@dataclass(eq=False)
class Mention:
    event: str
    timestamp: str
    expires: float
    owner: str = ''
    bound: bool = False

    def identity(self):
        return f'这条消息的发言人「{self.owner}」是你的主人本人。'


class SothisReply(MaiBotPlugin):
    async def on_load(self):
        self._latest = {}
        self._mentions = {}
        self._planning = {}
        self._recent = OrderedDict()
        self._stickers = OrderedDict()

    async def on_unload(self):
        self._latest.clear()
        self._mentions.clear()
        self._planning.clear()
        self._recent.clear()
        self._stickers.clear()

    async def on_config_update(self, scope, config_data, version):
        pass

    def _active(self, session):
        now = time.time()
        mentions = self._mentions.get(session, {})
        for event in [key for key, target in mentions.items() if target.expires <= now]:
            del mentions[event]
        return mentions

    @HookHandler('chat.receive.after_process', name='sothis_mention')
    async def record_mention(self, message, **kwargs):
        # 只有 Sothis 明确标记的 @ 才需要绑定目标。普通群聊由麦麦自行选消息。
        session = message.get('session_id')
        event = message.get('message_id')
        extra = message.get('message_info', {}).get('additional_config') or {}
        if (message.get('platform') != 'sothis' or not session or not isinstance(event, str)
                or not re.fullmatch('[0-9a-f]{64}', event)):
            return {'action': 'continue'}
        self._latest[session] = event
        if extra.get('at_bot') is False:
            source = _echo_source(message, self._history(session))
            if source:
                # 词频和黑话跳过通知，表达学习只看顶层文字。保留原文用于后台查看。
                quote = {'type': 'reply', 'data': {'target_message_id': source}}
                echo = {**message, 'is_notify': True, 'raw_message': [quote]}
                return {'action': 'continue', 'modified_kwargs': {**kwargs, 'message': echo}}
        if extra.get('at_bot') is True:
            stamp = float(message['timestamp'])
            now = time.time()
            if now - _REPLY_LIFETIME < stamp <= now:
                owner = extra.get('sothis_owner_name')
                if not (isinstance(owner, str) and 1 <= len(owner) <= 32 and owner.isprintable()
                        and owner == owner.strip()):
                    owner = ''
                # 同群新问题不替换旧问题，也不改变已经交给规划器的目标。
                mentions = self._active(session)
                mentions.setdefault(event, Mention(event, datetime.fromtimestamp(stamp).isoformat(),
                                                   stamp + _REPLY_LIFETIME, owner))
                self._mentions[session] = mentions
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.before_request', name='sothis_plan')
    async def plan(self, session_id, items, **kwargs):
        # 1.5.0 的 UserMessageItem 保留入站时间戳。只绑定确实看到了这次 @ 的规划。
        if session_id not in self._latest:
            return {'action': 'continue'}
        self._planning.pop(session_id, None)
        positions = {}
        for i, item in enumerate(items):
            if item.get('item_type') == 'UserMessageItem':
                positions.setdefault(item.get('meta', {}).get('timestamp'), []).append(i)
        pending = [m for m in self._active(session_id).values() if not m.bound and m.timestamp in positions]
        # 时间提示也会以 UserMessageItem 出现，只按真实入站事件认定最新发言。
        # 有多条未答的 @、时间重合或后面有人接话时，让麦麦显式选择消息。
        target = pending[0] if len(pending) == 1 else None
        if target and (target.event != self._latest[session_id] or len(positions[target.timestamp]) != 1):
            target = None
        if target:
            self._planning[session_id] = target
        updated = list(items)
        tools = _reply_tools(kwargs.get('tool_definitions') or [], direct=bool(target))
        if tools is not None:
            kwargs['tool_definitions'] = tools
            if target:
                index = positions[target.timestamp][0]
                _compact_past_replies(updated, index)
                item = updated[index]
                note = {'type': 'text', 'text': '\n【本条是群友直接 @ 你的消息。】'}
                updated[index] = {**item, 'parts': [*item.get('parts', []), note]}
        if target and target.owner:
            index = next((i for i, item in enumerate(items) if item.get('item_type') == 'SystemMessageItem'),
                         positions[target.timestamp][0])
            item = updated[index]
            parts = [*item.get('parts', []), {'type': 'text', 'text': '\n' + target.identity()}]
            updated[index] = {**item, 'parts': parts}
        if (target and target.owner) or tools is not None:
            return {'action': 'continue', 'modified_kwargs': {**kwargs, 'session_id': session_id, 'items': updated}}
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.after_response', name='sothis_bind_target')
    async def bind_target(self, session_id, output_items, **kwargs):
        target = self._planning.pop(session_id, None)
        if not target or target is not self._active(session_id).get(target.event):
            return {'action': 'continue'}
        for index, item in enumerate(output_items):
            call = item.get('tool_call') or {}
            if item.get('item_type') != 'FunctionCallItem' or call.get('func_name') != 'reply':
                continue
            # reply 的 msg_id 可省略。只补缺失值，不覆盖明确目标，也不改 wait 等决策。
            # 目标只能绑定一次，回复器后续仍需按原始消息 ID 取身份。
            args = call.get('args')
            if not isinstance(args, dict):
                break
            explicit = str(args.get('msg_id') or '').strip()
            if explicit:
                target.bound = explicit == target.event
                break
            target.bound = True
            updated = list(output_items)
            updated[index] = {**item, 'tool_call': {**call, 'args': {**args, 'msg_id': target.event}}}
            return {'action': 'continue', 'modified_kwargs': {
                **kwargs, 'session_id': session_id, 'output_items': updated,
            }}
        return {'action': 'continue'}

    @HookHandler('maisaka.replyer.before_request', name='sothis_identity')
    async def identify(self, session_id, reply_message_id, extra_prompt='', **kwargs):
        # 正文生成前麦麦已解析 msg_id 短别名。只传情绪，不放行任意附件。
        if session_id in self._latest and isinstance(reply_message_id, str) and reply_message_id:
            key = session_id, reply_message_id
            self._stickers.pop(key, None)
            args = kwargs.get('reply_tool_args') or {}
            emoji = args.get('attach_emoji') if isinstance(args, dict) else None
            if isinstance(emoji, dict):
                emoji = ' '.join(v for k in ('emotion', 'content') if isinstance(v := emoji.get(k), str))
            if isinstance(emoji, str) and emoji.strip():
                self._stickers[key] = time.time() + _REPLY_LIFETIME, emoji[:80]
                while len(self._stickers) > 256:
                    self._stickers.popitem(last=False)
        target = self._active(session_id).get(reply_message_id)
        if not target:
            return {'action': 'continue'}
        notes = [extra_prompt]
        if target.owner:
            notes.append(target.identity())
        if isinstance(kwargs.get('match_text'), str):
            repeated = _overused(self._history(session_id), kwargs['match_text'])
            if repeated:
                notes.append('最近说多了的片段「' + '」「'.join(repeated) +
                             '」。这次换个角度说，别换个近义梗照套。专名、释义和引用照常。')
        if len(notes) == 1:
            return {'action': 'continue'}
        prompt = '\n'.join(filter(None, notes))
        return {'action': 'continue', 'modified_kwargs': {
            **kwargs, 'session_id': session_id, 'reply_message_id': reply_message_id, 'extra_prompt': prompt,
        }}

    @HookHandler('send_service.after_build_message', name='sothis_reply')
    async def tag_reply(self, message, **kwargs):
        if message.get('platform') != 'sothis':
            return {'action': 'continue'}
        # 显示引用由模型自由选择，不能用它代替平台的被动回复凭证。
        info = message['message_info']
        extra = dict(info.get('additional_config') or {})
        session = message.get('session_id')
        # MaiBot 转换到 maim_message 时不携带 is_command，在此清掉指令的 QQ 路由。
        event = None if message.get('is_command') else message.get('reply_to')
        extra['sothis_reply_to'] = event
        extra.pop('sothis_sticker', None)
        if isinstance(event, str):
            sticker = self._stickers.pop((session, event), None)
            if sticker and sticker[0] > time.time():
                extra['sothis_sticker'] = sticker[1]
        target = self._active(session).pop(event, None) if isinstance(event, str) else None
        if target and self._planning.get(session) is target:
            self._planning.pop(session, None)
        tagged = {**message, 'message_info': {**info, 'additional_config': extra}}
        return {'action': 'continue', 'modified_kwargs': {**kwargs, 'message': tagged}}

    def _history(self, session):
        cutoff = time.time() - 1800
        while self._recent and next(iter(self._recent.values()))[-1][0] <= cutoff:
            self._recent.popitem(last=False)
        history = self._recent.get(session)
        if history:
            while history and history[0][0] <= cutoff:
                history.popleft()
        return history or ()

    @HookHandler('send_service.after_send', name='sothis_recent_phrases')
    async def remember(self, message, sent=False, **kwargs):
        # 只统计麦麦自己交给 Sothis 的文字。短期状态不落盘，重启即清空。
        session = message.get('session_id')
        mid = message.get('message_id')
        text = message.get('processed_plain_text')
        if (sent is True and message.get('platform') == 'sothis' and session and mid
                and isinstance(text, str) and 0 < len(text) <= 2048 and not message.get('is_command')
                and not any(entry[1] == mid for entry in self._history(session))):
            extra = message.get('message_info', {}).get('additional_config') or {}
            selected = extra.get('selected_expressions') or ()
            ids = tuple(x for x in selected if type(x) is int) if isinstance(selected, list) else ()
            history = self._recent.setdefault(session, deque(maxlen=8))
            history.append((time.time(), mid, text, ids))
            self._recent.move_to_end(session)
            if len(self._recent) > 128:
                self._recent.popitem(last=False)
        return {'action': 'continue'}

    @HookHandler('expression.select.before_select', name='sothis_expression_context')
    async def select_style(self, chat_id, **kwargs):
        reply = kwargs.get('reply_message') or {}
        target = self._active(chat_id).get(reply.get('message_id'))
        choices = kwargs.get('candidates')
        if (not target or kwargs.get('session_id') != chat_id or not isinstance(choices, list) or not choices):
            return {'action': 'continue'}
        history = self._history(chat_id)
        used_ids = {i for _, _, _, ids in history for i in ids}
        used_words = _fragments(' '.join(text for _, _, text, _ in history), 2)
        scene = _fragments((kwargs.get('target_message') or '')[:512], 4)
        # 麦麦快速模式随机推荐若干表达。只保留与本轮情境有重合、最近未用过的一条。
        best, score = [], 0
        for candidate in choices:
            if (not isinstance(candidate, dict) or not isinstance(candidate.get('style'), str)
                    or not isinstance(candidate.get('situation'), str) or candidate.get('id') in used_ids
                    or _fragments(candidate['style'], 2) & used_words):
                continue
            overlap = len(_fragments(candidate['situation'], 4) & scene)
            if overlap > score:
                best, score = [candidate], overlap
        return {'action': 'continue', 'modified_kwargs': {**kwargs, 'chat_id': chat_id, 'candidates': best}}


def create_plugin():
    return SothisReply()

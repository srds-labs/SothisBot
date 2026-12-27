"""按原始消息关联 Sothis 的回复目标和已核实的主人身份。"""
from dataclasses import dataclass
from datetime import datetime
import re
import time

from maibot_sdk import HookHandler, MaiBotPlugin


def _direct_tools(tools):
    """明确 @ 已有唯一目标，保留记忆查询，省掉等待和重新选择消息的步骤。"""
    updated = []
    for tool in tools:
        func = tool.get('function', {})
        if func.get('name') == 'wait':
            continue
        if func.get('name') == 'reply':
            schema = func.get('parameters', {})
            props = dict(schema.get('properties', {}))
            if 'chat_anlyze' not in props or 'msg_id' not in props or 'msg_id' in schema.get('required', []):
                return None
            # Sothis 的 QQ 桥只接收文字和引用，不发送附件或额外的 @ 段。
            for key in ('attach_pic', 'attach_emoji', 'attach_at', 'attach_voice'):
                if key not in schema.get('required', []):
                    props.pop(key, None)
            # 1.5.0 在 after_response 后按 schema 过滤参数，必须保留插件补填的 msg_id。
            props['msg_id'] = {**props['msg_id'], 'description': '请留空，系统自动关联这次 @ 的消息。'}
            props['chat_anlyze'] = {
                **props['chat_anlyze'],
                'description': '用一句短话概括本条提问和必要事实，复杂问题才展开。不要复述历史或消息 ID。',
            }
            func = {**func, 'parameters': {**schema, 'properties': props}}
            tool = {**tool, 'function': func}
        updated.append(tool)
    return updated if any(t.get('function', {}).get('name') == 'reply' for t in updated) else None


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
        return (f'本次 @ 你的「{self.owner}」已经由 Sothis 核对过 QQ 账号，确实是你的主人本人。'
                '如果之前说他冒充，那是你认错了。问起身份就自然地认出他，平时照常聊天，不必提核验过程。')


class SothisReply(MaiBotPlugin):
    async def on_load(self):
        self._mentions = {}
        self._planning = {}

    async def on_unload(self):
        self._mentions.clear()
        self._planning.clear()

    async def on_config_update(self, scope, config_data, version):
        pass

    @HookHandler('chat.receive.after_process', name='sothis_mention')
    async def record_mention(self, message, **kwargs):
        # 只有 Sothis 明确标记的 @ 需要回复。普通群聊只提供上下文。
        session = message.get('session_id')
        event = message.get('message_id')
        extra = message.get('message_info', {}).get('additional_config') or {}
        if (message.get('platform') == 'sothis' and session and extra.get('at_bot') is True
                and isinstance(event, str) and re.fullmatch('[0-9a-f]{64}', event)):
            stamp = float(message['timestamp'])
            now = time.time()
            for key, target in list(self._mentions.items()):
                if target.expires <= now:
                    self._mentions.pop(key, None)
                    self._planning.pop(key, None)
            # 和 MaiTransport 的等待窗口一致。新问题不能继承旧规划。
            if now - 55 < stamp <= now:
                self._planning.pop(session, None)
                owner = extra.get('sothis_owner_name')
                if not (isinstance(owner, str) and 1 <= len(owner) <= 32 and owner.isprintable()
                        and owner == owner.strip()):
                    owner = ''
                self._mentions[session] = Mention(event, datetime.fromtimestamp(stamp).isoformat(), stamp + 55, owner)
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.before_request', name='sothis_plan')
    async def plan(self, session_id, items, **kwargs):
        # 1.5.0 的 UserMessageItem 保留入站时间戳。只绑定确实看到了这次 @ 的规划。
        self._planning.pop(session_id, None)
        target = self._mentions.get(session_id)
        if not target or target.bound or target.expires <= time.time():
            return {'action': 'continue'}
        matches = [i for i, item in enumerate(items) if item.get('item_type') == 'UserMessageItem'
                   and item.get('meta', {}).get('timestamp') == target.timestamp]
        if len(matches) != 1:
            return {'action': 'continue'}
        self._planning[session_id] = target
        # 只在当前请求副本里标记目标，不改聊天正文、日常观察或其他会话。
        updated = list(items)
        tools = _direct_tools(kwargs.get('tool_definitions') or [])
        if tools is not None:
            kwargs['tool_definitions'] = tools
            _compact_past_replies(updated, matches[0])
            item = updated[matches[0]]
            note = '【本条是群友直接 @ 你的消息，请用 reply 回答本条。系统已关联目标，无需填写 msg_id。】'
            updated[matches[0]] = {**item, 'parts': [*item.get('parts', []), {'type': 'text', 'text': '\n' + note}]}
        if target.owner:
            index = next((i for i, item in enumerate(items) if item.get('item_type') == 'SystemMessageItem'), matches[0])
            item = updated[index]
            parts = [*item.get('parts', []), {'type': 'text', 'text': '\n' + target.identity()}]
            updated[index] = {**item, 'parts': parts}
        if target.owner or tools is not None:
            return {'action': 'continue', 'modified_kwargs': {**kwargs, 'session_id': session_id, 'items': updated}}
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.after_response', name='sothis_bind_target')
    async def bind_target(self, session_id, output_items, **kwargs):
        target = self._planning.pop(session_id, None)
        if not target or target.expires <= time.time() or target is not self._mentions.get(session_id):
            return {'action': 'continue'}
        for index, item in enumerate(output_items):
            call = item.get('tool_call') or {}
            if item.get('item_type') != 'FunctionCallItem' or call.get('func_name') != 'reply':
                continue
            # reply 的 msg_id 可省略。只补缺失值，不覆盖明确目标，也不改 wait 等决策。
            # 目标只能绑定一次，回复器后续仍需按原始消息 ID 取身份。
            target.bound = True
            args = call.get('args')
            if not isinstance(args, dict) or str(args.get('msg_id') or '').strip():
                break
            updated = list(output_items)
            updated[index] = {**item, 'tool_call': {**call, 'args': {**args, 'msg_id': target.event}}}
            return {'action': 'continue', 'modified_kwargs': {
                **kwargs, 'session_id': session_id, 'output_items': updated,
            }}
        return {'action': 'continue'}

    @HookHandler('maisaka.replyer.before_request', name='sothis_identity')
    async def identify(self, session_id, reply_message_id, extra_prompt='', **kwargs):
        target = self._mentions.get(session_id)
        if not target or not target.owner or target.event != reply_message_id or target.expires <= time.time():
            return {'action': 'continue'}
        prompt = '\n'.join(filter(None, [extra_prompt, target.identity()]))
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
        extra['sothis_reply_to'] = message.get('reply_to')
        session = message.get('session_id')
        target = self._mentions.get(session)
        if target and target.event == message.get('reply_to'):
            self._mentions.pop(session, None)
            self._planning.pop(session, None)
        tagged = {**message, 'message_info': {**info, 'additional_config': extra}}
        return {'action': 'continue', 'modified_kwargs': {**kwargs, 'message': tagged}}


def create_plugin():
    return SothisReply()

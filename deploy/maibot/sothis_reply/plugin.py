"""在麦麦规划和出站阶段保留 Sothis 被动回复的原始目标。"""
from datetime import datetime
import re
import time

from maibot_sdk import HookHandler, MaiBotPlugin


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
            for key, (_, _, end) in list(self._mentions.items()):
                if end <= now:
                    self._mentions.pop(key, None)
                    self._planning.pop(key, None)
            # 和 MaiTransport 的等待窗口一致。新问题不能继承旧规划。
            if now - 55 < stamp <= now:
                self._planning.pop(session, None)
                self._mentions[session] = event, datetime.fromtimestamp(stamp).isoformat(), stamp + 55
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.before_request', name='sothis_plan')
    async def plan(self, session_id, items, **kwargs):
        # 1.5.0 的 UserMessageItem 保留入站时间戳。只绑定确实看到了这次 @ 的规划。
        self._planning.pop(session_id, None)
        target = self._mentions.get(session_id)
        if target and target[2] > time.time() and any(
            item.get('item_type') == 'UserMessageItem' and item.get('meta', {}).get('timestamp') == target[1]
            for item in items
        ):
            self._planning[session_id] = target
        return {'action': 'continue'}

    @HookHandler('maisaka.planner.after_response', name='sothis_bind_target')
    async def bind_target(self, session_id, output_items, **kwargs):
        target = self._planning.pop(session_id, None)
        if not target or target[2] <= time.time() or target != self._mentions.get(session_id):
            return {'action': 'continue'}
        for index, item in enumerate(output_items):
            call = item.get('tool_call') or {}
            if item.get('item_type') != 'FunctionCallItem' or call.get('func_name') != 'reply':
                continue
            # reply 的 msg_id 可省略。只补缺失值，不覆盖明确目标，也不改 wait 等决策。
            self._mentions.pop(session_id, None)
            args = call.get('args')
            if not isinstance(args, dict) or str(args.get('msg_id') or '').strip():
                break
            updated = list(output_items)
            updated[index] = {**item, 'tool_call': {**call, 'args': {**args, 'msg_id': target[0]}}}
            return {'action': 'continue', 'modified_kwargs': {
                **kwargs, 'session_id': session_id, 'output_items': updated,
            }}
        return {'action': 'continue'}

    @HookHandler('send_service.after_build_message', name='sothis_reply')
    async def tag_reply(self, message, **kwargs):
        if message.get('platform') != 'sothis':
            return {'action': 'continue'}
        # 显示引用由模型自由选择，不能用它代替平台的被动回复凭证。
        info = message['message_info']
        extra = dict(info.get('additional_config') or {})
        extra['sothis_reply_to'] = message.get('reply_to')
        tagged = {**message, 'message_info': {**info, 'additional_config': extra}}
        return {'action': 'continue', 'modified_kwargs': {**kwargs, 'message': tagged}}


def create_plugin():
    return SothisReply()

"""在 maim_message 出站转换丢弃 reply_to 之前保留被动回复的原始目标。"""
from maibot_sdk import HookHandler, MaiBotPlugin


class SothisReply(MaiBotPlugin):
    async def on_load(self):
        pass

    async def on_unload(self):
        pass

    async def on_config_update(self, scope, config_data, version):
        pass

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

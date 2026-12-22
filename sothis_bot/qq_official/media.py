"""保留小型 PDF/文件的名称；其余发送继续交给 SDK。"""
from pathlib import PurePath

from nonebot.adapters.qq import Bot, Message, MessageSegment
from .output_templates import Output


def output_message(message):
    """在群聊、私聊和主动消息入口统一保留展示格式。"""
    if isinstance(message, Output):
        return Message(MessageSegment.markdown(str(message))) if message.mode == 'markdown' else Message(str(message))
    return Message(message)


async def send_formatted(bot, event, message, pager, *, can_continue=True):
    """发送异常只进后台诊断；保留未确认的待发内容，不额外回复。"""
    from .markdown_image import MarkdownImage, MarkdownGallery, ImageDeliveryError
    from .preview import report
    try:
        if isinstance(message, (MarkdownImage, MarkdownGallery)):
            await message.send(bot, event)
        else:
            await bot.send(event, message)
    except ImageDeliveryError as exc:
        report('markdown_image_failed', exc)
        return False
    except Exception as exc:
        report('reply_send_failed', exc)
        return False
    return True


class NamedFileBot:
    def __init__(self, bot):
        self.bot = bot

    def __getattr__(self, name):
        return getattr(self.bot, name)

    @staticmethod
    def _extract_qq_media(message):
        values = Bot._extract_qq_media(message)
        files = message['file_file']
        if not files:
            files = [part for part in message if part.type in {'file_audio', 'file_video'}
                     and isinstance(part.data.get('content'), bytes) and len(part.data['content']) > 4_000_000]
        if files:
            name = files[-1].data.get('file_name') or ('voice.mp3' if files[-1].type == 'file_audio' else 'video.mp4' if files[-1].type == 'file_video' else None)
            if name:
                if PurePath(name).name != name or '/' in name or '\\' in name or len(name) > 128:
                    raise ValueError('附件文件名无效')
                # 官方直传上限 5 MB；提前改用分片，但保持语音/视频的 file_type。
                values['file_name'] = name
        return values

    async def send_to_c2c(self, **kwargs):
        if 'message' in kwargs:
            kwargs['message'] = output_message(kwargs['message'])
        return await Bot.send_to_c2c(self, **kwargs)

    async def send_to_group(self, **kwargs):
        if 'message' in kwargs:
            kwargs['message'] = output_message(kwargs['message'])
        return await Bot.send_to_group(self, **kwargs)

    async def send(self, event, message):
        message = output_message(message)
        if Message(message)['file_file'] or any(
                part.type in {'file_audio', 'file_video'} and isinstance(part.data.get('content'), bytes)
                and len(part.data['content']) > 4_000_000 for part in message):
            return await Bot.send(self, event, message)
        return await self.bot.send(event, message)

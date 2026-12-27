"""官方 QQ 只发送帮助图片，回复始终绑定当前消息。"""
import asyncio

from nonebot.adapters.qq import MessageSegment

from sothis_bot.services.help_menu import render_help_image


async def send_help(bot, event, *, chat=False):
    try:
        image = await asyncio.to_thread(render_help_image, chat=chat)
        await bot.send(event, MessageSegment.file_image(image))
    except Exception as exc:
        from .preview import report
        report('help_reply_failed', exc)

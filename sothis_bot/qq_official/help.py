"""官方 QQ 帮助图片与文字回退，回复始终绑定当前消息。"""
import asyncio

from nonebot import logger
from nonebot.adapters.qq import MessageSegment

from sothis_bot.services.help_menu import render_help_image
from .commands import reply_for
from .delivery import context


async def send_help(bot, event, pager, *, text_only=False):
    if not text_only:
        try:
            image = await asyncio.to_thread(render_help_image)
            await bot.send(event, MessageSegment.file_image(image))
            return
        except Exception:
            logger.warning("帮助图片发送失败，尝试发送文字帮助")
    key = context(bot, event)
    if key and pager.capacity(event, key[1]):
        await pager.send(bot, event, await reply_for("帮助"))

"""官方 QQ 的群录像队列。与命令、聊天、分享视频及续页分别限流。"""
import asyncio
from datetime import datetime, timezone
import os

from nonebot.adapters.qq.event import GroupMessageCreateEvent

from sothis_bot.services.platform import Media
from sothis_bot.services.video_media import VIDEO_SEND_TIMEOUT
from .preview import report
from .replay_file import ReplayFile, RejectedFile, download_replay
from .replay_render import render_video


REPLY_LIFETIME = 3600


class ReplayVideos:
    def __init__(self, delivery):
        self.delivery = delivery
        self.renderer = os.environ.get('SOTHIS_QQ_REPLAY_RENDERER', '')
        self.slot = asyncio.Lock()
        self.admitted = 0

    def accepts(self, bot, event):
        return (bool(self.renderer) and isinstance(event, GroupMessageCreateEvent)
                and not event.author.bot and event.get_user_id() != str(bot.self_id)
                and getattr(bot, 'interaction', None) is None
                and not event.reply and isinstance(getattr(event, '_sothis_replay', None), ReplayFile))

    async def notify(self, bot, event, text):
        if self.delivery.pager.capacity(event, 'group', lifetime=REPLY_LIFETIME - 10):
            await asyncio.wait_for(bot.send(event, text), timeout=10)

    async def reply(self, bot, event):
        # 最多一个转换和一个等待者。入队即下载，避免轮到它时 QQ 附件签名失效。
        if self.admitted >= 2:
            await self.notify(bot, event, '录像转换正忙，请稍后再发。')
            return
        self.admitted += 1
        try:
            pager = self.delivery.pager
            stamp = datetime.fromisoformat(event.timestamp.replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            remaining = REPLY_LIFETIME - (pager.now() - stamp).total_seconds()
            budget = min(REPLY_LIFETIME, remaining) - VIDEO_SEND_TIMEOUT - 10
            if budget <= 0:
                await self.notify(bot, event, '这条消息快过期了，请重新发送录像。')
                return
            try:
                data = await asyncio.wait_for(self.convert(event._sothis_replay), timeout=budget)
            except RejectedFile as exc:
                report('replay_rejected_' + exc.diagnostic)
                if exc.reason == 'header':
                    text = '请发送有效的单人对战 .yrp 录像。'
                elif exc.reason == 'size':
                    text = '请检查录像是否完整，大小不能超过 2 MiB。'
                else:
                    text = '录像下载失败，请重新发送文件。'
                await self.notify(bot, event, text)
                return
            except TimeoutError as exc:
                report('replay_timeout', exc)
                await self.notify(bot, event, '录像转换超时，请稍后重试。')
                return
            except Exception as exc:
                report('replay_conversion_failed', exc)
                await self.notify(bot, event, '录像转换失败，请检查 .yrp 文件后重试。')
                return
            if not pager.capacity(event, 'group', lifetime=REPLY_LIFETIME - VIDEO_SEND_TIMEOUT):
                return
            try:
                await self.delivery.send_media(bot, event, Media('video', data, 'replay.mp4'))
                report('replay_video_api_accepted')
            except Exception as exc:
                # 上传或消息确认失败时不重发视频，也不切换为文件或主动推送。
                report('replay_send_failed', exc)
                await self.notify(bot, event, '视频发送未确认，请稍后查看。')
        finally:
            self.admitted -= 1

    async def convert(self, attachment):
        data = await download_replay(attachment)
        async with self.slot:
            return await render_video(self.renderer, data)

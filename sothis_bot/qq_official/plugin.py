"""事件绑定的查询与媒体回复；不启动旧入口后台采集，也不继承旧管理权限。"""
from dataclasses import replace

from .output_templates import present
from nonebot import on_message, on_notice
from nonebot.adapters.qq import Bot
from nonebot.adapters.qq.event import C2CMessageCreateEvent, GroupAtMessageCreateEvent, GroupMessageCreateEvent, MessageEvent
from nonebot.rule import Rule

from .commands import parse_command, reply_for, is_group_request, is_download_request
from .delivery import ReplyPager, TEXT_CHARS
from .preview import handle_preview, report
from .card_actions import CardActions
from .callbacks import CallbackController
from .editor_preview import PreviewSession
from nonebot.adapters.qq.event import InteractionCreateEvent
from .events import request_from_event, EventGate
from .business import Queries, HISTORY
from .results import ResultDelivery
from .replay_video import ReplayVideos, REPLY_LIFETIME
from .delivery import context
from .media import NamedFileBot
import asyncio


_MAI_CONTROLS = {'群码', '麦麦状态'}


def _addressed(event):
    # QQ 全量推送时，点选 @ 仍是普通群事件，SDK 还会移除首尾的 @ 段。
    # 只认平台明确标记的本机器人，不能用回复引用也会设置的 to_me。
    return isinstance(event, GroupAtMessageCreateEvent) or (
        isinstance(event, GroupMessageCreateEvent)
        and any(m.scope == 'single' and m.is_you for m in event.mentions or ())
    )


def _chat_text(bot, event, request, *, background=False, control=False, dialog=None):
    """只有麦麦允许引用本机器人的文字追问。管理命令仍拒绝引用。"""
    from sothis_bot.services.link_targets import URL
    to_me = dialog is not None and dialog.reply_to_me
    to_member = dialog.target if background and dialog is not None else None
    if (not isinstance(event, GroupMessageCreateEvent)
            or (not background and (event.author.bot or (not control and not to_me and not _addressed(event))))
            or getattr(bot, 'interaction', None) is not None
            or event.message_type not in (None, 0, 103) or event.msg_elements
            or (dialog is None and (event.message_type == 103 or event.reply or getattr(event, 'message_reference', None)))
            or getattr(event, 'ark_data', None)
            or request.attachments or request.shared_video is not None
            or request.mentions_everyone or any(m.opaque_id != to_member for m in request.mentioned_members)
            or any(marker in (event.content or '') for marker in ('@everyone', '<qqbot-at-everyone', '<emoji:', '<faceType='))
            or not request.text.strip() or URL.search(request.text)):
        return False
    # 单独 @ 一位群友只供背景和称呼学习。群聊指令仍只认当前机器人。
    if any(m.scope != 'single' or not (m.is_you or to_member == m.member_openid) for m in event.mentions or ()):
        return False
    allowed_ids = {str(bot.self_id)}
    for mention in event.mentions or ():
        allowed_ids.update((mention.id, mention.member_openid))
    return all(part.type == 'text' or (
        part.type == 'mention_user'
        and (part.data.get('is_bot') or part.data['user_id'] in allowed_ids)
    ) for part in event.get_message())


def _chat_output(text):
    # SDK 会把字符串里的 <@all> 等标记重新解析为 QQ 消息段。
    return str(text).replace('&', '&amp;').replace('<', '<\u200b').replace('@everyone', '@\u200beveryone')


def register(config, *, image_loader=None, price_backend=None, queries=None, chat=None, mai=None):
    from .mai_replies import ReplyIndex
    from .mai_mute import MaiMute
    replies = ReplyIndex()
    pager = ReplyPager()
    catalog = None
    if config.catalog_path is not None:
        from sothis_bot.services.card_catalog import CardCatalog
        catalog = CardCatalog(config.catalog_path)
    queries = queries or Queries(catalog, image_loader=image_loader)
    moderation = MaiMute(mai, config.admins, queries.state) if mai is not None else None
    results = ResultDelivery(pager)
    replays = ReplayVideos(results)
    from .alias_choices import AliasChoices, COMMANDS as alias_commands
    choices = AliasChoices(catalog)
    from .price_history import HistoryButtons
    history_buttons = HistoryButtons(queries.price_reports, results)
    cards = CardActions(catalog, image_loader=image_loader, price_backend=price_backend, result_delivery=results, price_history=history_buttons)
    gate = EventGate()
    inflight = {}

    def allowed(event: MessageEvent) -> bool:
        if isinstance(event, GroupAtMessageCreateEvent):
            return config.allows("group_at", event.get_user_id(), event.group_openid)
        if isinstance(event, GroupMessageCreateEvent):
            return config.allows("group", event.get_user_id(), event.group_openid)
        if isinstance(event, C2CMessageCreateEvent):
            return config.allows("c2c", event.get_user_id())
        return False

    matcher = on_message(rule=Rule(allowed), priority=5, block=True)

    editor = PreviewSession(config, pager, catalog, image_loader=image_loader)
    from nonebot import get_driver
    try:
        get_driver().on_startup(editor.reset)
        if queries.notifications:
            driver = get_driver()
            driver.on_bot_connect(queries.notifications.connect)
            driver.on_bot_disconnect(queries.notifications.disconnect)
            driver.on_shutdown(queries.notifications.close)
            if queries.admin and queries.admin.management:
                @driver.on_bot_connect
                async def management_connected(bot):
                    if str(bot.self_id) == config.app_id:
                        queries.admin.management.bot = bot

                @driver.on_bot_disconnect
                async def management_disconnected(bot):
                    if queries.admin.management.bot is bot:
                        queries.admin.management.bot = None
    except ValueError:
        pass  # Isolated matcher tests have no initialized driver.

    async def process(bot, event):
        if str(bot.self_id) != config.app_id or not allowed(event):
            return
        request = request_from_event(bot, event)
        key = context(bot, event)
        if replays.accepts(bot, event):
            if not pager.capacity(event, 'group', lifetime=REPLY_LIFETIME) or not gate.claim(request):
                return
            try:
                if queries.state is None or await asyncio.to_thread(queries.state.claim_event, request):
                    await replays.reply(bot, event)
            except Exception as exc:
                report('replay_request_failed', exc)
            return
        if key is None or not pager.capacity(event, key[1], lifetime=3600 if is_download_request(request) else None):
            return
        dialog = None
        if isinstance(event, GroupMessageCreateEvent):
            robot = getattr(event.author, 'bot', False)
            if mai is not None:
                dialog = replies.dialog(bot, event)
            addressed = _addressed(event) or (dialog is not None and dialog.reply_to_me)
            command, argument = parse_command(request.text)
            if moderation is not None and not robot and getattr(bot, 'interaction', None) is None:
                try:
                    if await moderation.handle(bot, event, request, dialog):
                        return
                except Exception as exc:
                    report('mai_mute_failed', exc)
                    # 管理指令不转给聊天模型猜结果，普通消息仍走原有功能。
                    if '禁' in request.text:
                        return
            # 与群内撤销按钮共用已验证的机器人管理员，QQ群角色不授予权限。
            # 在去重、忙碌提示和聊天观察前拦截，避免普通群员触发任何回复。
            if command == '群码' and not argument and request.actor.opaque_id not in config.admins:
                return
            control = mai is not None and command in _MAI_CONTROLS and not argument
            if robot or (request.shared_video is None and not addressed and not control and not is_group_request(
                    request.text, price_active=(price_backend is not None and price_backend.active(key))
                    or (queries.price_reports is not None and queries.price_reports.active(request.session)))):
                if (mai is not None and not addressed and not control
                        and request.actor.opaque_id != str(bot.self_id)
                        and request.text.strip() not in {'群码', '麦麦状态', '聊天额度', '清空对话'}
                        and not request.text.lstrip().startswith(('/', '／', '!', '#', 'sothis-qq:', '配对聊天'))
                        and _chat_text(bot, event, request, background=True, dialog=dialog)):
                    async def reply_to_group(text, *, epoch):
                        # 只在选中原消息后占用去重记录。直接回复，不改动该群友的查卡、报价续页。
                        if not gate.claim(request):
                            return
                        if queries.state is not None and not await asyncio.to_thread(queries.state.claim_event, request):
                            return
                        if (await mai.epoch(request) != epoch or not allowed(event)
                                or not pager.capacity(event, 'group')):
                            report('mai_auto_reply_expired')
                            return
                        bot.on_group_sent = replies.record
                        receipt = await bot.send(event, _chat_output(text)[:TEXT_CHARS])
                        sent = receipt.get('id') if isinstance(receipt, dict) else getattr(receipt, 'id', None)
                        report('mai_auto_reply_accepted' if sent else 'mai_auto_reply_unconfirmed')

                    # 单独点名其他群友、引用其他消息和机器人发言仍只作为背景。
                    ordinary = (not robot and not event.mentions and not event.reply and event.message_type != 103
                                and not getattr(event, 'message_reference', None))
                    try:
                        await mai.observe(request, robot=robot, dialog=dialog,
                                          on_reply=reply_to_group if ordinary else None)
                    except Exception as exc:
                        report('mai_observe_failed', exc)
                return
        if not gate.claim(request):
            return
        if (mai is not None and request.session in inflight
                and _chat_text(bot, event, request, dialog=dialog) and not is_group_request(request.text)):
            # 同一人连续 @ 时，前一句可能还在查群授权。只等入口放行，不等模型生成。
            try:
                async with asyncio.timeout(1):
                    while previous := inflight.get(request.session):
                        await previous.wait()
            except TimeoutError:
                report('mai_dispatch_busy')
                return
        if request.session in inflight:
            if not is_download_request(request):
                from .media import send_formatted
                await send_formatted(bot, event, present('paging.plugin_e278b7fd', {}), pager)
            return
        released = inflight[request.session] = asyncio.Event()
        try:
            if queries.state is not None and not await asyncio.to_thread(queries.state.claim_event, request):
                return
            await dispatch(bot, event, request, dialog)
        except Exception as exc:
            report('request_dispatch_failed', exc)
        finally:
            if inflight.get(request.session) is released:
                inflight.pop(request.session).set()

    async def dispatch(bot, event, request, dialog):
        text = event.get_plaintext()
        command, argument = parse_command(text) if request.shared_video is None else ('', '')
        if mai is not None and command in _MAI_CONTROLS and not argument and isinstance(event, GroupMessageCreateEvent):
            if not _chat_text(bot, event, request, control=True):
                report('mai_control_filtered')
                return
            if command == '群码':
                report('mai_code_requested')
                response = await mai.issue(request)
            elif epoch := await mai.epoch(request):
                # 带斜杠的状态查询也只走本地分支。
                response = await mai.answer(replace(request, text=command), epoch)
            else:
                response = '本群未启用麦麦。'
            if response:
                await pager.send(bot, event, response)
            return
        if chat is not None and command == '配对聊天':
            if _chat_text(bot, event, request):
                response = await chat.pair(request)
                if response:
                    await pager.send(bot, event, _chat_output(response))
            return
        if is_download_request(request):
            try:
                from sothis_bot.services.voice_audio import AUDIO_TIMEOUT
                from sothis_bot.services.video_media import VIDEO_TIMEOUT
                timeout = AUDIO_TIMEOUT if command == 'bm' else VIDEO_TIMEOUT
                result = await asyncio.wait_for(queries.handle(request, command, argument), timeout=timeout)
                await results.send_download(bot, event, result)
            except Exception as exc:
                report('download_request_failed', exc)
            return
        if command == "继续" and not argument and results.has_pending(bot, event):
            await results.send(bot, event)
            return
        if command != "继续":
            results.pending.pop(context(bot, event), None)
        from sothis_bot.services.help_menu import is_help_request
        if request.shared_video is None and is_help_request(text):
            # 帮助优先于卡价/候选选择，英文 menu 不能被当作罕贵度。
            pager.pending.pop(context(bot, event), None)
            from .help import send_help
            if mai is not None and await mai.epoch(request):
                await send_help(bot, event, chat='maimai')
            elif chat is not None and chat.accepts(request):
                await send_help(bot, event, chat=True)
            else:
                await send_help(bot, event)
            return
        async def query_failure(exc, *, selection=False):
            report('selection_query_failed' if selection else 'business_query_failed', exc)
            # 仅明确的只读查询提示重试；不能诱导重复提交写操作。
            if command in {'添加别名', '删除别名', '绑定', '订阅', '退订', '开启通知', '关闭通知'}:
                await pager.send(bot, event, present('operations.backend_failed'))
            elif (selection or command in alias_commands or HISTORY.fullmatch(text.strip().removeprefix('/'))
                    or command in {'前排卡组信息', '查询别名', '别名查询', '别名', '查询绑定', '绑定查询',
                                   '订阅状态', '通知状态', '每日一卡', '随机一卡', '首胜查询', '首赢查询',
                                   '胜率查询', '胜率统计', '裁定查询', '生成卡组图片', '卡组图片', '卡组',
                                   '卡组PDF', '卡价日报', '卡价曲线', '历史卡价', '卡价历史', '翻译'}):
                await pager.send(bot, event, present('paging.query_timeout' if isinstance(exc, TimeoutError)
                                                      else 'paging.query_failed'))

        try:
            if await history_buttons.handle(bot, event, request, command, argument):
                if price_backend is not None:
                    price_backend.cancel(context(bot, event))
                return
            if await choices.handle(bot, event, command, argument):
                return
        except Exception as exc:
            await query_failure(exc, selection=command in alias_commands or command in {'候选页', '曲线页', '卡价曲线图'})
            return
        try:
            result = await asyncio.wait_for(queries.handle(request, command, argument), timeout=120)
        except Exception as exc:
            await query_failure(exc)
            return
        if result is not None:
            # 业务已经返回：生成、发送或确认结果失败均不再发送通用报错。
            try:
                cancel_price = getattr(price_backend, 'cancel', None)
                if callable(cancel_price):
                    cancel_price(context(bot, event))
                from sothis_bot.services.price_reports import HistoryChoices
                if isinstance(result, HistoryChoices) and getattr(result.text, 'mode', 'text') == 'markdown':
                    await history_buttons.offer(bot, event, result.candidates, prompt=result.text)
                    return
                from sothis_bot.services.card_aliases import AliasAdded
                if isinstance(result.text, AliasAdded):
                    from .alias_undo import send_added
                    await send_added(bot, event, result.text)
                    return
                await results.send(bot, event, result,
                                   markdown_images=command in {'每日一卡', '随机一卡'})
            except Exception as exc:
                report('result_delivery_failed', exc)
            return
        if command == "输出预览" and not argument:
            await editor.open(bot, event)
            return
        if command == "样式预览" and not argument:
            await handle_preview(config, bot, event, pager, catalog)
            return
        if await cards.handle(command, argument, config, bot, event, pager):
            return
        continuing = command == "继续" and not argument
        response = None if continuing else await reply_for(text, catalog)
        if response is None and not continuing:
            from .availability import unavailable_reply
            response = unavailable_reply(command, text)
        if ((chat is not None or mai is not None) and response is None and not continuing
                and _chat_text(bot, event, request, dialog=dialog)
                and not text.lstrip().startswith(('/', '／', 'sothis-qq:', '配对聊天'))
                and command not in {'撤销别名', '取消', '退出', 'cancel'}
                and not is_group_request(text)):
            try:
                if mai is not None and (epoch := await mai.epoch(request)):
                    # 只让麦麦自己限制并发。等模型回答时仍能用查卡等原有功能。
                    inflight.pop(request.session).set()
                    answer = await mai.answer(request, epoch, dialog=dialog)
                    bot.on_group_sent = replies.record
                elif chat is not None and _chat_text(bot, event, request) and chat.accepts(request):
                    answer = await chat.handle(request)
                else:
                    return
                response = _chat_output(answer) if answer else None
            except Exception as exc:
                report('chat_reply_failed', exc)
                response = '聊天暂时不可用，请稍后再试。'
        if continuing or response is not None:
            # SDK binds the response to event.id and increments its reply sequence.
            # Do not fall back to unsolicited delivery if a reply is rejected.
            try:
                await pager.send(bot, event, response)
            except Exception as exc:
                report('reply_delivery_failed', exc)

    from .alias_undo import undo_handler
    callbacks = CallbackController(config, process, undo_handler=undo_handler(catalog))

    @matcher.handle()
    async def handle(bot: Bot, event: MessageEvent):
        bot = NamedFileBot(bot)
        await process(callbacks.wrap(bot,event),event)

    interactions = on_notice(rule=Rule(lambda event: isinstance(event, InteractionCreateEvent)), priority=4, block=True)

    @interactions.handle()
    async def interaction(bot: Bot, event: InteractionCreateEvent):
        await callbacks.handle(bot,event)

    return matcher

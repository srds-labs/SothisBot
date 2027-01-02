"""事件绑定的查询与媒体回复；不启动旧入口后台采集，也不继承旧管理权限。"""
from dataclasses import replace
import re
from weakref import WeakValueDictionary

from .output_templates import present
from nonebot import on_message, on_notice
from nonebot.adapters.qq import Bot, Message, MessageSegment
from nonebot.adapters.qq.event import C2CMessageCreateEvent, GroupAtMessageCreateEvent, GroupMessageCreateEvent, MessageEvent
from nonebot.rule import Rule

from .commands import parse_command, reply_for, is_group_request, is_download_request
from .delivery import PENDING_SECONDS, ReplyPager, TEXT_CHARS
from .mai_replies import REPLY_LIFETIME as MAI_REPLY_LIFETIME, ReplyIndex
from .preview import handle_preview, report
from .card_actions import CardActions
from .codex_bridge import CodexBridge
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


def _chat_text(bot, event, request, *, control=False):
    """旧版聊天及管理命令仍只接受单纯的文本，拒绝引用。"""
    from sothis_bot.services.link_targets import URL
    if (not isinstance(event, GroupMessageCreateEvent)
            or event.author.bot or (not control and not _addressed(event))
            or getattr(bot, 'interaction', None) is not None
            or event.message_type not in (None, 0) or event.msg_elements
            or event.reply or getattr(event, 'message_reference', None)
            or getattr(event, 'ark_data', None)
            or request.attachments or request.shared_video is not None
            or request.mentions_everyone or request.mentioned_members
            or any(marker in (event.content or '') for marker in ('@everyone', '<qqbot-at-everyone', '<emoji:', '<faceType='))
            or not request.text.strip() or URL.search(request.text)):
        return False
    if any(m.scope != 'single' or not m.is_you for m in event.mentions or ()):
        return False
    allowed_ids = {str(bot.self_id)}
    for mention in event.mentions or ():
        allowed_ids.update((mention.id, mention.member_openid))
    return all(part.type == 'text' or (
        part.type == 'mention_user'
        and (part.data.get('is_bot') or part.data['user_id'] in allowed_ids)
    ) for part in event.get_message())


def _mai_request(bot, event, request, command):
    """只取这条消息的新正文。引用、附件、QQ 表情和 @ 标识不送给模型。"""
    from sothis_bot.services.link_targets import URL
    self_ids = {str(bot.self_id), getattr(getattr(bot, 'self_info', None), 'id', None)} - {None, ''}
    if (getattr(bot, 'interaction', None) is not None or event.msg_elements or getattr(event, 'ark_data', None)
            or event.message_type not in (None, 0, 1, 7, 103) or request.shared_video is not None
            or request.actor.opaque_id in self_ids or event.author.id in self_ids or request.mentions_everyone
            or any(m.scope != 'single' or (m.bot and not m.is_you) for m in event.mentions or ())
            or any(marker in (event.content or '') for marker in ('@everyone', '<qqbot-at-everyone'))
            or request.text.lstrip().startswith(('/', '／', 'sothis-qq:', '配对聊天'))
            or command in _MAI_CONTROLS or command in {
                '撤销别名', '取消', '退出', 'cancel', '候选页', '罕贵选择', '罕贵页', '曲线页', '卡价曲线图'}):
        return None
    # 保留带链接的聊天正文，不转发可能包含私密参数的地址。业务链接优先走原有解析。
    text = request.text.strip()
    if not URL.sub('', text).strip():
        return None
    return replace(request, text=URL.sub('[链接]', text), attachments=())


def _chat_output(text):
    # SDK 会把字符串里的 <@all> 等标记重新解析为 QQ 消息段。
    return str(text).replace('&', '&amp;').replace('<', '<\u200b').replace('@everyone', '@\u200beveryone')


def _mai_chat_break(question: str, text: str) -> int:
    """换行默认只是排版，仅在两句短闲聊中识别独立的追问或补话。"""
    first, sep, second = text.partition('\n')
    if not sep or '\n' in second or not first or not second or max(len(first), len(second)) > 16:
        return 0
    if re.search(r'列表|列出|列举|列个|列两|列一下|清单|排[名行序]|步骤|对比|分点|一览|表格', question):
        return 0
    if (re.search(r'[:：、；;|•\x60#]|^\s*(?:[-*+>·①-⑳]|[（(]?[0-9一二三四五六七八九十]+[.．)）])', text, re.M)
            or first.endswith(('，', ',', '…')) or second[0].isspace()
            or second.startswith(('因为', '所以', '但是', '不过', '而且', '也就是', '比如', '例如', '如果', '要是'))):
        return 0
    if (second.endswith(('？', '?', '！', '!', '吗', '呢', '啊', '呀', '嘛'))
            or second.startswith(('对了', '话说', '等等', '诶'))):
        return len(first)
    return 0


def register(config, *, image_loader=None, price_backend=None, queries=None, chat=None, mai=None):
    from .mai_mute import MaiMute
    from . import mai_images
    from .mai_stickers import sticker as draw_sticker
    replies = ReplyIndex()
    pictures = mai_images.GroupImages()
    mai_locks = WeakValueDictionary()
    mai_pending = {}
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
    inflight = set()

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
    codex = CodexBridge(config)
    from nonebot import get_driver
    try:
        get_driver().on_startup(editor.reset)
        if config.admins:
            get_driver().on_startup(codex.start)
            get_driver().on_shutdown(codex.close)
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

    async def send_mai(bot, event, request, text, epoch, *, image=None):
        # 一次只消费原消息的 QQ 回复次数，业务续页和麦麦长回复各自保留。
        now = pager.clock()
        for key in [k for k, (expiry, _, _) in mai_pending.items() if expiry <= now]:
            mai_pending.pop(key)
        bot.on_group_sent = replies.record
        hint = str(present('paging.continue'))[:400]
        slots = pager.capacity(event, 'group', lifetime=MAI_REPLY_LIFETIME)
        if not slots:
            report('mai_auto_reply_expired')
            return
        chat_break = _mai_chat_break(request.text, text) if slots > 1 and not image else 0
        for remaining in reversed(range(slots)):
            if (await mai.epoch(request) != epoch or not allowed(event)
                    or not pager.capacity(event, 'group', lifetime=MAI_REPLY_LIFETIME)):
                report('mai_auto_reply_expired')
                return
            more = not remaining and len(text) > TEXT_CHARS
            size = TEXT_CHARS - len(hint) if more else TEXT_CHARS
            # SDK 逐段解码，不能从 &amp; 中间切开。
            if len(text) > size and (amp := text.rfind('&', size - 4, size)) >= 0:
                size = amp
            # 长文必须分页时，尽量装满整行。不能为了换行挤掉原本能发完的内容。
            line = chat_break
            chat_break = 0
            if remaining and len(text) > size:
                line = text.rfind('\n', 0, size + 1)
                if len(text) - line - 1 > remaining * TEXT_CHARS:
                    line = 0
            if line > 0:
                payload, text = text[:line], text[line + 1:]
            else:
                payload, text = text[:size], text[size:].lstrip('\n')
            outgoing = payload + hint if more else payload
            if image:
                outgoing = Message(outgoing) + MessageSegment.file_image(image)
                image = None
            receipt = await bot.send(event, outgoing)
            sent = receipt.get('id') if isinstance(receipt, dict) else getattr(receipt, 'id', None)
            if not sent:
                report('mai_auto_reply_unconfirmed')
                return
            report('mai_auto_reply_accepted')
            if not text:
                return
            if more:
                mai_pending[request.session] = (pager.clock() + PENDING_SECONDS, epoch, text)

    async def route_mai(bot, event, request, dialog, *, direct, continuing):
        # 普通发言只有被麦麦选中回复时才登记业务去重。@ 消息在进模型前登记。
        async def claim():
            if not gate.claim(request):
                return False
            return queries.state is None or await asyncio.to_thread(queries.state.claim_event, request)

        delivered = False

        async def reply(text, *, epoch, sticker=''):
            nonlocal delivered
            if delivered or not text or not text.strip():
                return
            delivered = True
            if direct or await claim():
                image = None
                if sticker:
                    try:
                        image = await mai_images.automatic_sticker(sticker)
                    except Exception as exc:
                        report('mai_sticker_failed', exc)
                await send_mai(bot, event, request, _chat_output(text), epoch, image=image)

        robot = event.author.bot
        quote = getattr(event, '_sothis_quote', None)
        picture = mai_images.intent(request.text, bool(quote and quote.index)) if not robot else None
        if picture and (direct or (picture.kind == 'repeat' and not event.mentions and not request.mentioned_members)):
            epoch = await mai.epoch(request)
            if not epoch:
                return False
            if picture.kind == 'repeat' and not pictures.quoted(event, epoch):
                picture = None
        else:
            picture = None
        if picture:
            if not pager.capacity(event, 'group', lifetime=MAI_REPLY_LIFETIME) or not await claim():
                return True
            image, caption = None, ''
            try:
                if picture.kind == 'repeat':
                    if url := pictures.quoted(event, epoch):
                        image = await mai_images.download(url, qq=True)
                elif picture.kind == 'sticker':
                    image = await asyncio.to_thread(draw_sticker, picture.value)
                else:
                    async with asyncio.timeout(25):
                        image, caption = await mai_images.web_picture(mai.service, picture.value)
            except Exception as exc:
                report('mai_image_failed', exc)
                if picture.kind == 'web':
                    caption = '这次没拿到搜图结果。'
            if image or caption:
                # 搜图保留内部来源信息，QQ 只收图片。失败时才发说明。
                await send_mai(bot, event, request, '' if image else _chat_output(caption), epoch, image=image)
            return True
        if not direct:
            await mai.observe(request, robot=robot, dialog=dialog, on_reply=None if robot else reply)
            return True

        # 只为同一人的直接提问保序到提交完成，不等模型生成，也不占用原有业务锁。
        async with mai_locks.setdefault(request.session, asyncio.Lock()):
            epoch = await mai.epoch(request)
            if not epoch:
                return False
            if not pager.capacity(event, 'group', lifetime=MAI_REPLY_LIFETIME) or not await claim():
                return True
            if continuing and (pending := mai_pending.pop(request.session, None)):
                expiry, previous, text = pending
                if expiry > pager.clock() and previous == epoch:
                    await send_mai(bot, event, request, text, epoch)
                    return True
            answer = await mai.answer(request, epoch, dialog=dialog, on_reply=reply)
        if answer:
            await reply(answer, epoch=epoch)
        return True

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
        if key is None:
            return
        in_time = pager.capacity(event, key[1], lifetime=3600 if is_download_request(request) else None)
        if not in_time and (mai is None or key[1] != 'group'
                            or not pager.capacity(event, 'group', lifetime=MAI_REPLY_LIFETIME)):
            return
        dialog = None
        if isinstance(event, GroupMessageCreateEvent):
            robot = getattr(event.author, 'bot', False)
            if mai is not None:
                dialog = replies.dialog(bot, event)
                if request.attachments and event.message_type in (None, 0, 1, 7):
                    url = mai_images.attachment(request.attachments)
                    if url and (epoch := await mai.epoch(request)):
                        pictures.remember(event, epoch, url)
            # 引用麦麦再单独 @ 别人时，以这次明确点名的对象为准。
            addressed = _addressed(event) or (dialog is not None and dialog.reply_to_me
                                               and not request.mentioned_members)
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
            business = request.shared_video is not None
            if not business and (mai is not None or not addressed):
                pricing = ((price_backend is not None and price_backend.active(key))
                           or (queries.price_reports is not None and queries.price_reports.active(request.session)))
                business = is_group_request(request.text, price_active=pricing)
            # 对别人说的“继续”也只是一句群聊，不能触发麦麦续答或取出业务续页。
            resume = command == '继续' and not argument
            if (resume and dialog and not addressed and (request.mentioned_members or dialog.quoted_other)
                    and await mai.epoch(request)):
                resume = business = False
            continuing = (resume and not results.has_pending(bot, event)
                          and not ((pending := pager.pending.get(key)) and pending.expires > pager.clock()))
            direct = addressed or continuing
            if (mai is not None and (not business or continuing) and not (robot and direct)
                    and (direct or request.text.strip() not in {'聊天额度', '清空对话'})
                    and (message := _mai_request(bot, event, request, command)) is not None):
                try:
                    if await route_mai(bot, event, message, dialog, direct=direct, continuing=continuing):
                        return
                except Exception as exc:
                    report('mai_reply_failed' if direct else 'mai_observe_failed', exc)
                    return
            if not in_time or robot or not (addressed or control or business):
                return
        if not gate.claim(request):
            return
        if request.session in inflight:
            if not is_download_request(request):
                from .media import send_formatted
                await send_formatted(bot, event, present('paging.plugin_e278b7fd', {}), pager)
            return
        inflight.add(request.session)
        try:
            if queries.state is not None and not await asyncio.to_thread(queries.state.claim_event, request):
                return
            await dispatch(bot, event, request)
        except Exception as exc:
            report('request_dispatch_failed', exc)
        finally:
            inflight.discard(request.session)

    async def dispatch(bot, event, request):
        if await codex.handle(bot, event, request):
            return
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
        if (chat is not None and response is None and not continuing
                and _chat_text(bot, event, request)
                and not text.lstrip().startswith(('/', '／', 'sothis-qq:', '配对聊天'))
                and command not in {'撤销别名', '取消', '退出', 'cancel'}
                and not is_group_request(text)):
            try:
                if chat.accepts(request):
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

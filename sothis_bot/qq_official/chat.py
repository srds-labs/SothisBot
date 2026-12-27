"""单个已配对群的纯文本聊天。只在本地保存群绑定与用量，会话不落盘。"""
import asyncio
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
from pathlib import Path
import re
import sqlite3
import time

from .chat_budget import ChatBudget
from .chat_openai import ChatError, OpenAIChat
from .preview import report

SOL = 'gpt-6.1-sol'
ASTRA = 'gpt-6-astra'
MINI = 'gpt-5.4-mini-2026-03-17'
_OUTPUT_LIMITS = {SOL: 1200, ASTRA: 4096, MINI: 640}
_PROMPT = (
    '你是 Sothis，和朋友一起玩游戏王的 AI 群友。说话自然，能接梗，也知道什么时候该认真。'
    '闲聊用一两句话回答，不要每次都反问。分析时先讲结论，再简明解释关键依据。'
    '默认使用中文纯文本，不发群指令，不使用 Markdown 或 @ 提及。'
    '你没有查卡、查询实时战绩、操作机器人或读取其他人消息的工具。不要声称执行过操作，'
    '卡片效果、价格和裁定不确定时请明确说明，可以建议对方用对应查询命令。'
)
_TTL = 30 * 60
_MAX_SESSIONS = 128


def _digest(*values):
    return hashlib.sha256(json.dumps(values, separators=(',', ':')).encode()).hexdigest()


def _today():
    return datetime.now(timezone.utc).date()


def _verified(valid_until):
    # 请求总超时 40 秒。额度确认期限的最后一分钟不发起新请求。
    return (datetime.now(timezone.utc) + timedelta(minutes=1)).date() <= valid_until


class GroupChat:
    def __init__(self, app, client, budget, *, state_path, valid_until, pair_digest, pair_expires):
        self.app = app
        self.client = client
        self.budget = budget
        self.valid_until = valid_until
        self.path = state_path
        self.pair_digest = pair_digest
        self.pair_expires = pair_expires
        self.generation = _digest(app, pair_digest, pair_expires)
        self.maimai = pair_digest == '0' * 64 and pair_expires == 0
        self.group = None
        if not self.maimai and self.path.exists():
            record = json.loads(self.path.read_text(encoding='utf-8'))
            if isinstance(record, dict) and record.get('generation') == self.generation:
                self.group = record['group']
                if not isinstance(self.group, str) or not re.fullmatch('[a-f0-9]{64}', self.group):
                    raise ValueError('无效的聊天群绑定')
        self.history = OrderedDict()
        self.slots = asyncio.Semaphore(3)

    def _group(self, request):
        actor, room = request.actor, request.conversation
        if (room.kind == 'group' and actor.kind == 'member' and actor.scope == room.opaque_id
                and room.platform == actor.platform == 'qq_official' and room.app == actor.app == self.app):
            return _digest(self.app, room.opaque_id)
        return None

    def accepts(self, request):
        return self.group is not None and self.group == self._group(request)

    async def pair(self, request):
        group = self._group(request)
        if group is None or self.group is not None or time.time() >= self.pair_expires:
            return None
        match = re.fullmatch(r'配对聊天\s+([A-Za-z0-9]{8,32})', request.text.strip())
        if not match or not hmac.compare_digest(hashlib.sha256(match[1].encode()).hexdigest(), self.pair_digest):
            return None
        # 一次性绑定仅限新配置，落盘成功后才允许调用。没有 QQ 身份或明文口令。
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        pending = self.path.with_suffix('.tmp')
        pending.write_text(json.dumps(dict(generation=self.generation, group=group)), encoding='utf-8')
        pending.replace(self.path)
        self.group = group
        return '已在本群开启聊天。直接 @Sothis 提问即可，消息和回答会与 OpenAI 共享。'

    def _forget(self, session):
        entry = self.history.pop(session, None)
        if entry:
            entry[0].cancel()

    def _remember(self, session, turns):
        self._forget(session)
        while len(self.history) >= _MAX_SESSIONS:
            self._forget(next(iter(self.history)))
        timer = asyncio.get_running_loop().call_later(_TTL, self._forget, session)
        self.history[session] = timer, turns[-6:]

    async def handle(self, request):
        if not self.accepts(request):
            return None
        text = request.text.strip()
        if not text or text.startswith(('配对聊天', '/')):
            return None
        if text == '清空对话':
            self._forget(request.session)
            return '已清空你在本群的对话。'
        if text == '聊天额度':
            return await asyncio.to_thread(self.budget.summary)
        if not _verified(self.valid_until):
            return '聊天额度待确认，已暂停。'
        model = SOL
        parts = text.split(maxsplit=1)
        if parts[0] in {'深度分析', '轻聊'}:
            if len(parts) == 1:
                return f'用法：{parts[0]} <问题>'
            model = ASTRA if parts[0] == '深度分析' else MINI
            text = parts[1]
        if len(text) > 2000:
            return '这条消息太长了，请控制在 2000 字以内。'
        if self.slots.locked():
            return '正在回复其他人，请稍后再试。'
        async with self.slots:
            try:
                return await self._answer(request.session, model, text)
            except (OSError, sqlite3.Error, ChatError, ValueError) as exc:
                report('chat_request_failed', exc)
                return '聊天暂时不可用，请稍后再试。'

    async def _answer(self, session, model, prompt):
        entry = self.history.get(session)
        turns = entry[1].copy() if entry and entry[0].when() > asyncio.get_running_loop().time() else []
        while True:
            messages = [{'role': 'developer', 'content': _PROMPT}]
            for question, answer in turns:
                messages.extend([{'role': 'user', 'content': question}, {'role': 'assistant', 'content': answer}])
            messages.append({'role': 'user', 'content': prompt})
            # UTF-8 字节数保守估算纯文本上界，额外预留消息包装和服务端开销。
            bound = 1024 + sum(64 + len(m['content'].encode()) for m in messages)
            if bound <= 16_384 or not turns:
                break
            turns.pop(0)
        for candidate in ((SOL, MINI) if model == SOL else (model,)):
            limit = _OUTPUT_LIMITS[candidate]
            reservation = await asyncio.to_thread(self.budget.reserve, candidate, bound, limit)
            if reservation is not None:
                break
        else:
            return '今天的聊天额度不足，稍后再来吧。'
        # 仅大模型组在请求前预留不足时可改用 mini。不重试未知结果，不退还失败预留。
        if not _verified(self.valid_until):
            return '聊天额度待确认，已暂停。'
        try:
            reply = await self.client.reply(candidate, messages, limit)
        except ChatError as exc:
            if exc.usage is not None:
                await asyncio.to_thread(self.budget.settle, reservation, *exc.usage)
            raise
        await asyncio.to_thread(self.budget.settle, reservation, reply.input_tokens, reply.output_tokens,
                                reply.cached_tokens)
        self._remember(session, turns + [(prompt, reply.text)])
        return reply.text


def load_chat(home: Path, credentials: Path, app: str):
    path = home / '.config/sothis-qq/chat.json'
    key = credentials / 'sothis-qq-openai'
    try:
        if not key.is_file() or not path.is_file():
            return None
        profile = json.loads(path.read_text(encoding='utf-8'))
        if set(profile) != {'project', 'valid_until', 'pair_digest', 'pair_expires'}:
            raise ValueError
        project = profile['project']
        expires = profile['pair_expires']
        if (not re.fullmatch(r'proj_[A-Za-z0-9_-]{1,128}', project)
                or not re.fullmatch('[a-f0-9]{64}', profile['pair_digest'])
                or type(expires) not in (float, int) or not math.isfinite(expires)
                or expires > time.time() + 601):
            raise ValueError
        # 只有明确选择长期使用的麦麦配置免于定期续期。旧日期仍按原期限执行。
        if profile['valid_until'] == 'continuous' and profile['pair_digest'] == '0' * 64 and expires == 0:
            valid_until = date.max
        else:
            valid_until = date.fromisoformat(profile['valid_until'])
            if valid_until > _today() + timedelta(days=30):
                raise ValueError
        state = home / '.local/share/sothis-qq'
        # 为估算误差和临界请求保留两组各 10% 的余量。
        grant = path.with_name('maimai-grant.json') if profile['pair_digest'] == '0' * 64 and expires == 0 else None
        budget = ChatBudget(state / 'chat-usage.sqlite3', project, large_limit=225_000, small_limit=2_250_000,
                            grant_path=grant)
        return GroupChat(app, OpenAIChat(key.read_text(encoding='utf-8'), project), budget,
                         state_path=state / 'chat-pair.json', valid_until=valid_until,
                         pair_digest=profile['pair_digest'], pair_expires=expires)
    except (OSError, TypeError, ValueError, KeyError, OverflowError, ChatError) as exc:
        report('chat_disabled', exc)
        return None

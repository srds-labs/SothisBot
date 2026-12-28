"""只为群内身份摘要记录称呼。名字不参与权限判断，也不保留聊天原文。"""
import asyncio
from collections import OrderedDict
from collections.abc import Iterable
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
import unicodedata

from nonebot.adapters.qq.exception import ActionFailed, ApiNotAvailable

from .preview import report


_ID = re.compile('[0-9a-f]{64}')
_LABEL = re.compile(r'[一-鿿ぁ-ヿA-Za-z0-9_·-]{1,16}')
_INTRO = re.compile(
    r'(?:(?:以后|今后)?(?:(?:你|你们)可以|大家(?:可以)?|请|就|可以)?叫我|我叫|我的(?:名字|昵称)是)'
    r' *[「“"]?([一-鿿ぁ-ヿA-Za-z0-9_·-]{1,16}?)[」”"]? *(?:就行|就好|就可以)?[吧呀啦]?[。!.~]?'
)
_ADDRESS = re.compile(
    r'([一-鿿]{2,4}|[A-Za-z][A-Za-z0-9_-]{1,15}), *(?:你|您|今晚|今天|明天|一起|在吗|在不在|来不来|有空|帮我)'
)
_GENERIC = re.compile(
    r'我|你|他|她|谁|哪|什么|为啥|怎么|为什么|难道|不是|现在|今天|明天|今晚|刚才|这个|那个|'
    r'要不|好像|可以|不行|好的|谢谢|大家|兄弟|大佬|老师|朋友|各位|没事|没错|对了|然后|所以|'
    r'干嘛|干吗|一下|一声|去|来|帮|起床|吃饭|出来|[哈嗯啊哦哎诶好对行唉]{2,}'
)
_ROLES = re.compile(r'主人|管理员|群主|机器人|开发者|麦麦|sothis|^群友|^用户|^admin$', re.I)


class MaiNames:
    def __init__(self, home: Path, reserved: Iterable[str]):
        self.path = home / '.local/share/sothis-qq/maimai-names.json'
        self.profiles = home / 'sothis-mai/instance/data/MaiBot.db'
        self._checked = set()
        self._reserved = {unicodedata.normalize('NFKC', s).strip().casefold() for s in reserved}
        self._names = None
        self._votes = OrderedDict()
        self._lock = Lock()
        self._qq = {}
        self._retry = {}
        self._unavailable_until = 0

    def qq_name(self, value):
        """QQ 允许空格、符号和表情。自报称呼仍用更严格的校验，二者都不授予身份。"""
        if not isinstance(value, str) or not value.isprintable():
            return None
        value = value.strip()
        key = unicodedata.normalize('NFKC', value).strip()
        if (not 1 <= len(key) <= 32 or key.isdecimal() or _ROLES.search(key)
                or key.casefold() in self._reserved or re.fullmatch('[a-fA-F0-9]{32}', key)
                or any(c in key for c in '<>@[]{}:【】') or not key.isprintable()):
            return None
        return value

    def sync_profile(self, group, user, name):
        """麦麦只在首次注册时取主名称。只补同群、独立账号且三处仍为原占位符的档案。"""
        if (not _ID.fullmatch(group) or not _ID.fullmatch(user) or not self.qq_name(name)
                or not self.profiles.is_file() or self.profiles.resolve() != self.profiles.absolute()):
            return False
        old = '群友' + user[:6]
        with closing(sqlite3.connect(self.profiles.as_uri() + '?mode=rw', uri=True, timeout=.25)) as db, db:
            db.execute('BEGIN')
            rows = db.execute("""
                SELECT p.id, p.individual_id FROM person_info p JOIN individuals i USING(individual_id)
                WHERE p.platform='sothis' AND p.user_id=? AND p.person_name=? AND p.user_nickname=?
                  AND i.display_name=?
                  AND NOT EXISTS (SELECT 1 FROM person_info q WHERE q.individual_id=p.individual_id AND q.id<>p.id)
                  AND EXISTS (SELECT 1 FROM mai_messages m WHERE m.platform='sothis' AND m.account_id='sothis'
                               AND m.group_id=? AND m.user_id=p.user_id)
            """, (user, old, old, old, group)).fetchall()
            if len(rows) != 1:
                return False
            person, individual = rows[0]
            db.execute('UPDATE individuals SET display_name=? WHERE individual_id=?', (name, individual))
            db.execute('UPDATE person_info SET person_name=?, user_nickname=? WHERE id=?', (name, name, person))
            return True

    async def fill_missing(self, group, user, name):
        if user in self._checked:
            return
        try:
            if await asyncio.to_thread(self.sync_profile, group, user, name):
                report('mai_member_name_filled')
            self._checked.add(user)
        except (OSError, sqlite3.Error):
            # 麦麦忙时下次发言再试，不丢聊天。
            report('mai_member_name_deferred')

    def _previous(self, group, user):
        # QQ 偶尔不带昵称，重连后也能用同一群、同一位发言人上次的名片。
        if not group or not self.profiles.is_file() or self.profiles.resolve() != self.profiles.absolute():
            return None
        with closing(sqlite3.connect(self.profiles.as_uri() + '?mode=ro', uri=True, timeout=.25)) as db:
            row = db.execute("""
                SELECT user_cardname FROM mai_messages WHERE platform='sothis' AND account_id='sothis'
                AND group_id=? AND user_id=? AND user_cardname=user_nickname
                AND user_cardname<>'' ORDER BY id DESC LIMIT 1
            """, (group, user)).fetchone()
            return self.qq_name(row[0]) if row else None

    def _clean(self, name):
        if not isinstance(name, str) or not name.isprintable():
            return None
        name = unicodedata.normalize('NFKC', name).strip()
        if (not _LABEL.fullmatch(name) or not any(c.isalpha() for c in name)
                or _ROLES.search(name) or name.casefold() in self._reserved):
            return None
        return name

    def _load(self):
        if self.path.resolve() != self.path.absolute():
            raise ValueError
        if not self.path.exists():
            return {}
        if not self.path.is_file():
            raise ValueError
        names = json.loads(self.path.read_bytes())
        if not isinstance(names, dict) or any(not _ID.fullmatch(k) or not isinstance(v, str)
                                              or not _LABEL.fullmatch(v) for k, v in names.items()):
            raise ValueError
        return names

    def _save(self, key, name):
        if self._names.get(key) == name:
            return
        updated = {**self._names, key: name}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        stream = NamedTemporaryFile(dir=self.path.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(json.dumps(updated, ensure_ascii=False).encode('utf-8'))
            temp.replace(self.path)
            self._names = updated
        finally:
            temp.unlink(missing_ok=True)

    def _vote(self, target, name, user):
        # 同一个说话人重复呼叫不增加票数。只有未定名的对象能被群友取名。
        now = monotonic()
        while self._votes and next(iter(self._votes.values()))[1] <= now:
            self._votes.popitem(last=False)
        key = target, name
        if key not in self._votes:
            self._votes[key] = user, now + 7 * 86400
        elif self._votes[key][0] != user:
            self._save(target, name)
            self._votes.pop(key)

    def _resolve(self, user, text, username, target):
        with self._lock:
            fallback = self.qq_name(username)
            try:
                if self._names is None:
                    self._names = self._load()
                text = unicodedata.normalize('NFKC', text).strip()
                if match := _INTRO.fullmatch(text):
                    name = self._clean(match[1])
                    if (name and not _GENERIC.match(name) and not name.endswith(('吗', '呢', '么'))
                            and not re.search('[他她你我]叫', name)):
                        self._save(user, name)
                elif target and _ID.fullmatch(target) and target != user and target not in self._names:
                    match = _ADDRESS.match(text)
                    if match and self._clean(match[1]) and not _GENERIC.match(match[1]):
                        self._vote(target, match[1], user)
            except (OSError, ValueError, RecursionError):
                # 文件损坏或不可写时继续处理本条消息，不重建覆盖用户文件。
                pass
            return self._clean((self._names or {}).get(user)) or fallback

    async def resolve(self, user: str, text: str, *, username: str = '', target: str = '',
                      lookup=None, member='', group='') -> str | None:
        if not _ID.fullmatch(user):
            return None
        name = await asyncio.to_thread(self._resolve, user, text, username, target)
        if not member:
            return name
        now = monotonic()
        if name:
            self._qq[user] = name, now + 3600
            return name
        cached, until = self._qq.get(user, (None, 0))
        if until > now:
            return cached
        if user not in self._qq:
            try:
                previous = await asyncio.to_thread(self._previous, group, user)
                self._qq[user] = previous, now + 3600 if previous else 0
                if previous:
                    return previous
            except (OSError, sqlite3.Error):
                report('mai_previous_name_unavailable')
        if not lookup or now < max(self._unavailable_until, self._retry.get(user, 0)):
            return cached
        # 查询失败仍投递原消息。接口未开通时不在每次发言上反复请求。
        self._retry[user] = now + 300
        try:
            info = await asyncio.wait_for(lookup(), timeout=1)
            if info.member_openid == member and info.bot is False:
                name = self.qq_name(info.username)
        except (ApiNotAvailable, ActionFailed) as exc:
            if (isinstance(exc, ApiNotAvailable) or exc.status_code in (401, 403)
                    or (isinstance(exc.body, dict) and exc.code == 11253)):
                self._unavailable_until = now + 3600
                report('mai_member_lookup_unavailable')
        except Exception:
            report('mai_member_lookup_failed')
        if name:
            self._qq[user] = name, now + 3600
            report('mai_member_lookup_found')
        return name or cached

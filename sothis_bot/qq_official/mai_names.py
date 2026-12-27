"""只为群内身份摘要记录称呼。名字不参与权限判断，也不保留聊天原文。"""
import asyncio
from collections import OrderedDict
from collections.abc import Iterable
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from threading import Lock
from time import monotonic
import unicodedata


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
        self._reserved = {unicodedata.normalize('NFKC', s).strip().casefold() for s in reserved}
        self._names = None
        self._votes = OrderedDict()
        self._lock = Lock()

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
        if not self.path.is_file() or self.path.stat().st_size > 1024 * 1024:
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
        if len(updated) > 4096:
            return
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
            if len(self._votes) >= 512:
                self._votes.popitem(last=False)
            self._votes[key] = user, now + 7 * 86400
        elif self._votes[key][0] != user:
            self._save(target, name)
            self._votes.pop(key)

    def _resolve(self, user, text, username, target):
        with self._lock:
            fallback = self._clean(username)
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

    async def resolve(self, user: str, text: str, *, username: str = '', target: str = '') -> str | None:
        if not _ID.fullmatch(user):
            return None
        return await asyncio.to_thread(self._resolve, user, text, username, target)

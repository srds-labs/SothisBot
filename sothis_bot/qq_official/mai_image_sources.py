"""公开免密图片来源。只查固定 API，不向图库发送聊天上下文或凭据。"""
import asyncio
import json
import random
import re
import time
from urllib.parse import quote, urlsplit

import aiohttp
from PIL import Image

from .preview import report


AGENT = 'SRDSLabs/SothisBot/1.0 (https://github.com/srds-labs/SothisBot)'
_MEMES = 'https://meme.smyhub.com'
_COLLECTIONS = {
    '熊猫头': '金馆长熊猫', '金馆长': '金馆长熊猫', '熊猫人': '熊猫人', '哈基米': '哈基米',
    '初音猫猫': '初音猫猫', '初音': '初音猫猫', 'miku': '初音猫猫', '奶龙': '奶龙',
    '小豆泥': '小豆泥', '猫猫虫': '猫猫虫', '吉伊卡哇': '吉伊卡哇', 'chiikawa': '吉伊卡哇',
    '滑稽': '滑稽', '抹茶旦旦': '抹茶旦旦', '白色小人': '白色小人', '汤圆酱': '汤圆酱',
    'cheems': 'cheems', 'happycat': 'happycat', '猫猫': 'happycat', '猫咪': 'happycat',
    '程序员': '程序员', '我的世界': '我的世界', '贴吧': '百度贴吧', '植物大战僵尸': '植物大战僵尸',
    '不是哥们': '不是哥们', '抽象': '抽象', '高雅人士': '高雅人士企鹅', '企鹅表情': '高雅人士企鹅',
    '小幺鸡': '小幺鸡', '鸡你太美': '鸡你太美', 'qq表情': 'QQ表情包', '喜羊羊': '喜羊羊与灰太狼',
    'momo': 'momo', 'neki猫': 'neki猫', 'emoji': 'emoji', '柚小青': '柚小青',
}
_REACTIONS = {
    '摸头|摸摸|拍拍': 'pat', '抱抱|拥抱': 'hug', '捂脸|无语': 'facepalm', '害羞|脸红': 'blush',
    '吃瓜|干饭': 'nom', '开心|高兴': 'happy', '偷笑|得意': 'smug', '笑|哈哈': 'laugh',
    '哭|难过|委屈': 'cry', '疑惑|问号|迷惑': 'confused', '困|睡觉|晚安': 'sleep',
    '惊讶|震惊|惊呆': 'shocked', '生气|愤怒': 'angry', '点赞|赞同|好耶': 'thumbsup', '鼓掌': 'clap',
    '打招呼|再见|挥手': 'wave', '思考|沉思': 'think', '点头': 'nod', '跳舞': 'dance',
    '敲头|敲打': 'bonk', '掀桌': 'tableflip', '探头|偷窥': 'lurk', '摊手': 'shrug',
    '戳戳|戳一下': 'poke', '无聊': 'bored', '敬礼': 'salute', '握手': 'handshake',
    '摇头|拒绝': 'nope', '击掌': 'highfive', '眨眼': 'wink', '盯|凝视': 'stare',
    '兴奋|快乐|愉快': 'happy', '尴尬|自嘲': 'facepalm', '无奈': 'shrug', '安慰|贴贴': 'hug',
}
_THEMES = {'二次元': 'anime', '动漫': 'anime', '二次元少女': 'anime girls',
           '猫娘': 'nekomimi', '东方project': 'Touhou', '初音': 'Hatsune Miku',
           '原神': 'Genshin Impact', '游戏王': 'Yu-Gi-Oh'}
_catalog = (0, {})


def _key(text):
    return re.sub(r'[\W_]+', '', text.casefold())


def _collection(text):
    text = _key(text)
    return next((group for name, group in _COLLECTIONS.items() if name in text), '')


def automatic_query(hint):
    """聊天配图只使用固定的表情分类，不把模型描述当成联网关键词。"""
    emotion, _, content = hint.strip().partition(' ')
    for part in (content, emotion):
        key = _key(part)
        series = next((name for name in _COLLECTIONS if name in key and name not in ('猫猫', '猫咪')), '')
        if series:
            return series + '表情包'
        for terms in _REACTIONS:
            if re.search(terms, part):
                return terms.split('|')[0] + '动图'
    return ''


async def _json(client, site, url, **kwargs):
    try:
        async with client.request('POST' if 'json' in kwargs else 'GET', url,
                                  allow_redirects=False, **kwargs) as response:
            if response.status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                report(f'mai_source_{site}_unavailable')
                return {}
            data = bytearray()
            async for part in response.content.iter_chunked(32768):
                data.extend(part)
                if len(data) > 1_000_000:
                    raise ValueError
            result = json.loads(data)
            return result if isinstance(result, dict) else {}
    except (ValueError, aiohttp.ClientError, OSError, RecursionError):
        report(f'mai_source_{site}_failed')
        return {}


async def _memes(client, group):
    global _catalog
    expiry, groups = _catalog
    if expiry <= time.monotonic():
        data = await _json(client, 'meme', _MEMES + '/memes.json')
        if isinstance(data.get('categories'), list) and data['categories']:
            groups = {cat['name']: cat['items'] for cat in data['categories']
                      if isinstance(cat, dict) and isinstance(cat.get('name'), str)
                      and isinstance(cat.get('items'), list)}
            _catalog = time.monotonic() + 3600, groups
    files = [i['file'] for i in groups.get(group, [])
             if isinstance(i, dict) and isinstance(i.get('file'), str)
             and re.fullmatch(r'[\w-]+\.(?:webp|gif|png|jpg)', i['file'], re.I)]
    for name in random.sample(files, min(3, len(files))):
        yield 'meme', _MEMES + '/meme/' + quote(group) + '/' + quote(name), _MEMES + '/'


async def _reaction(client, mood):
    data = await _json(client, 'nekos', 'https://nekos.best/api/v2/' + mood)
    for r in data.get('results', []):
        url = r.get('url', '')
        if url.startswith('https://nekos.best/api/v2/' + mood + '/'):
            yield 'nekos', url, 'https://nekos.best/'


async def _bangumi(client, term, subject=False):
    endpoint = 'subjects' if subject else 'characters'
    body = {'keyword': term}
    if subject:
        body['filter'] = {'type': [2, 4], 'nsfw': False}
    data = await _json(client, 'bangumi', 'https://api.bgm.tv/v0/search/' + endpoint,
                       params={'limit': 8}, json=body)
    matches = []
    for item in data.get('data', []):
        if item.get('nsfw') is not False or type(item.get('id')) is not int:
            continue
        names = [item.get('name'), item.get('name_cn')]
        latin = {}
        for entry in item.get('infobox') or []:
            if entry.get('key') == '简体中文名':
                names.append(entry.get('value'))
            elif entry.get('key') == '别名':
                for alias in entry.get('value') or []:
                    if isinstance(alias, dict) and isinstance(alias.get('v'), str):
                        names.append(alias['v'])
                        latin[alias.get('k')] = alias['v']
        if _key(term) not in {_key(n) for n in names if isinstance(n, str)}:
            continue
        popularity = (item.get('stat') or {}).get('collects', 0)
        matches.append((popularity, item, latin.get('英文名') or latin.get('罗马字')))
    if not matches:
        return [], ''
    _, best, english = max(matches, key=lambda match: match[0])
    link = 'https://bgm.tv/' + ('subject/' if subject else 'character/') + str(best['id'])
    images = best.get('images') or {}
    links = [('bangumi', url, link) for key in ('large', 'medium')
             if (url := images.get(key, '')).startswith('https://lain.bgm.tv/')]
    return links, english


async def _wallpapers(client, term):
    if not term or not re.fullmatch(r"[\w .'-]{1,70}", term):
        return
    params = {'q': term, 'purity': '100', 'sorting': 'relevance'}
    if term in ('anime', 'anime girls', 'nekomimi'):
        params['categories'] = '010'
    data = await _json(client, 'wallhaven', 'https://wallhaven.cc/api/v1/search', params=params)
    safe = [item for item in data.get('data', []) if item.get('purity') == 'sfw'
            and re.fullmatch(r'[a-z0-9]+', item.get('id', ''))][:5]
    random.shuffle(safe)
    for item in safe[:3]:
        page = 'https://wallhaven.cc/w/' + item['id']
        if item.get('file_size', 0) <= 5_000_000 and item.get('path', '').startswith('https://w.wallhaven.cc/'):
            yield 'wallhaven', item['path'], page
        thumb = item.get('thumbs', {}).get('large', '')
        if thumb.startswith('https://th.wallhaven.cc/'):
            yield 'wallhaven', thumb, page


async def _wiki(client, term):
    lang = 'en' if term.isascii() else 'zh'
    base = f'https://{lang}.wikipedia.org'
    data = await _json(client, 'wiki', base + '/w/api.php', params={
        'action': 'query', 'format': 'json', 'prop': 'pageimages', 'piprop': 'thumbnail',
        'pithumbsize': 800, 'redirects': 1, 'titles': term,
    })
    for page in data.get('query', {}).get('pages', {}).values():
        url = page.get('thumbnail', {}).get('source', '')
        if page.get('ns') == 0 and urlsplit(url).hostname in ('upload.wikimedia.org', 'thumb.wikimedia.org'):
            yield 'wiki', url, base + '/wiki/' + quote(page['title'].replace(' ', '_'))


async def _candidates(client, query):
    if re.search('表情包|动图|梗图|斗图', query) or _key(query) in ('熊猫头', '初音猫猫', '金馆长熊猫', 'happycat', 'cheems'):
        group = _collection(query)
        if _key(query) in ('可爱表情包', '二次元表情包', '动漫表情包'):
            group = '可爱' if '可爱' in query else '二次元'
        if group:
            async for item in _memes(client, group):
                yield item
        mood = next((name for terms, name in _REACTIONS.items() if re.search(terms, query)), '')
        if not mood and _key(query) in ('二次元表情包', '动漫表情包', '表情包', '二次元动图'):
            mood = random.choice(list(_REACTIONS.values()))
        if mood and (not group or group == '二次元'):
            async for item in _reaction(client, mood):
                yield item
        return

    term = re.sub(r'的?(?:高清)?(?:壁纸|插画|立绘|头像|海报|图片|照片)$|的图$', '', query).strip()
    if not _key(term) or len(term) > 64 or re.search(r'[:|<>/\\]', term):
        return
    wallpaper = bool(re.search('壁纸|插画', query))
    english = _THEMES.get(_key(term))
    if wallpaper and term == '富士山':
        english = 'Mount Fuji'
    art = []
    if not english:
        try:
            async with asyncio.timeout(3.5):
                art, english = await _bangumi(client, term)
                if not art:
                    art, _ = await _bangumi(client, term, subject=True)
        except (TimeoutError, ValueError, TypeError, KeyError, AttributeError):
            report('mai_source_bangumi_unavailable')
    if not wallpaper:
        for item in art:
            yield item
    if english or wallpaper or term.isascii():
        try:
            async for item in _wallpapers(client, english or term):
                yield item
        except (ValueError, TypeError, KeyError, AttributeError):
            report('mai_source_wallhaven_invalid_response')
    if wallpaper:
        for item in art:
            yield item
    async for item in _wiki(client, term):
        yield item


async def find(query, download, connector):
    """外层控制免费检索总时长，失败时不占用聊天网关。"""
    async with aiohttp.ClientSession(
        connector=connector, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False,
        timeout=aiohttp.ClientTimeout(total=3.5), headers={'User-Agent': AGENT, 'Accept-Encoding': 'identity'},
    ) as client:
        try:
            async for site, url, page in _candidates(client, query):
                try:
                    async with asyncio.timeout(3.5):
                        image = await download(url)
                except (ValueError, OSError, aiohttp.ClientError, Image.DecompressionBombError):
                    report(f'mai_source_{site}_download_failed')
                    continue
                report(f'mai_source_{site}_accepted')
                return image, '来源 ' + page
        except (ValueError, TypeError, KeyError, AttributeError):
            report('mai_source_invalid_response')
    return None

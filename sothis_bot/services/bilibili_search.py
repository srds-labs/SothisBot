"""缺少原链接的 B 站卡片仅按完整标题搜索，不查询作者或生成候选按钮。"""
from html import unescape
import re
import unicodedata

BV = re.compile(r'BV[0-9A-Za-z]{10}')


def search_text(text, *, highlighted=False):
    """仅去除搜索高亮并统一显示字符，保留标题符号。"""
    if highlighted:
        text = re.sub(r'</?em(?:\s+class=[\"\']keyword[\"\'])?\s*>', '', text, flags=re.I)
    text = unicodedata.normalize('NFKC', unescape(text))
    text = text.translate(str.maketrans({'“': '"', '”': '"', '‘': "'", '’': "'", '\u200b': '', '\ufeff': ''}))
    text = ' '.join(text.split())
    return re.sub(r'\s*([【】])\s*', r'\1', text)


def exact_videos(title, rows):
    found = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        bvid, name = row.get('bvid'), row.get('title')
        if not isinstance(bvid, str) or not BV.fullmatch(bvid) or not isinstance(name, str):
            continue
        name = search_text(name, highlighted=True)
        if name == search_text(title):
            candidate = found.setdefault(bvid, dict(bvid=bvid, title=name))
            cover = row.get('pic')
            if isinstance(cover, str) and len(cover) <= 4096:
                candidate.setdefault('cover', cover)
    return list(found.values())


async def search_title(title, *, query=None):
    if not isinstance(title, str) or not 1 <= len(title.strip()) <= 200:
        raise ValueError('标题无效')
    from bilibili_api import search
    query = query or search.search_by_type
    rows = []
    # 搜索前三页的全部结果后判断唯一，避免第一条命中就提前下载。
    for page in range(1, 4):
        data = await query(keyword=search_text(title), search_type=search.SearchObjectType.VIDEO,
                           page=page, page_size=20)
        if not isinstance(data, dict) or not isinstance(data.get('result'), list):
            raise ValueError('搜索返回无效')
        rows.extend(data['result'][:20])
        pages = data.get('numPages')
        if not data['result'] or (type(pages) is int and page >= pages):
            break
    return exact_videos(title, rows)

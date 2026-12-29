"""麦麦本机搜索桥接，只向 Exa 免费入口发送关键词，不携带 QQ 或上游凭据。"""
import json
import re
import unicodedata
from urllib.parse import urlsplit

import aiohttp


class RateLimited(Exception):
    """免费入口暂不可用，不转付费搜索。"""


def search_terms(value):
    if not isinstance(value, str) or not value.isprintable() or not 1 <= len(value.strip()) <= 180:
        raise ValueError
    value = unicodedata.normalize('NFKC', value).strip()
    if not value.isprintable() or re.search(r'@|://|https?[:：]|[0-9]{7,}|[0-9a-z_-]{28,}|(?:sk-|Bearer |token=)|'
                 r'群号|群码|验证码|密码|密钥|聊天记录|手机号|身份证|家庭住址|群友[0-9a-f]{6}', value, re.I):
        raise ValueError
    return value


def results(text, count):
    # 同时兼容 MCP 的单次 JSON 和 SSE 响应。网页只作为参考文本，不跟随返回的链接。
    events = [text] if text.lstrip().startswith('{') else [
        line[5:].strip() for line in text.splitlines() if line.startswith('data:') and line[5:].strip().startswith('{')]
    data = next((j for j in map(json.loads, events) if isinstance(j, dict) and j.get('id') == 1), {})
    response = data.get('result')
    if isinstance(response, dict) and (response.get('_meta') or {}).get('ai.exa/rateLimited'):
        raise RateLimited
    if not isinstance(response, dict) or response.get('isError') or 'error' in data:
        raise ValueError
    items = []
    for part in response['content']:
        if part.get('type') != 'text':
            continue
        for block in re.split(r'(?m)^Title: ', part['text'].replace('\r\n', '\n'))[1:]:
            title, _, body = block.partition('\n')
            link = re.search(r'(?m)^URL: (https?://\S+)$', body)
            if not title.strip() or not link:
                continue
            url = link[1]
            parsed = urlsplit(url)
            if not parsed.hostname or parsed.username or parsed.password or len(url) > 800:
                continue
            date = re.search(r'(?m)^Published: (\d{4}-\d\d-\d\d)', body)
            extract = re.split(r'(?m)^(?:Highlights|Text|Summary):\s*', body, maxsplit=1)
            snippet = ' '.join(extract[-1].split())[:600] if len(extract) == 2 else ''
            items.append(dict(title=title.strip()[:180], url=url, publishedDate=date[1] if date else None,
                              highlights=[snippet]))
            if len(items) >= count:
                return items
    if not items and not any('no results' in p.get('text', '').lower() for p in response['content']):
        raise ValueError
    return items


async def search(query, count):
    query = search_terms(query)
    if type(count) is not int or not 1 <= count <= 20:
        raise ValueError
    payload = dict(jsonrpc='2.0', id=1, method='tools/call',
                   params=dict(name='web_search_exa', arguments=dict(query=query, numResults=count)))
    headers = {'User-Agent': 'SothisBot/1.0 (+https://github.com/srds-labs/SothisBot)',
               'Accept': 'application/json, text/event-stream'}
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=10)) as client:
        async with client.post('https://mcp.exa.ai/mcp', json=payload, allow_redirects=False) as response:
            if response.status == 429:
                raise RateLimited
            if response.status != 200:
                raise ValueError
            data = bytearray()
            async for chunk in response.content.iter_chunked(16384):
                data.extend(chunk)
                if len(data) > 1024 * 1024:
                    raise ValueError
    return results(data.decode(), count)

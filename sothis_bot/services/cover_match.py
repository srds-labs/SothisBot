"""同名候选的保守封面对比；无法排除任何一个候选时不选择。"""
import asyncio
from io import BytesIO
from math import sqrt
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image, ImageChops, ImageOps, ImageStat

IMAGE_DOMAINS = ('hdslb.com', 'qpic.cn', 'ugcimg.cn', 'qlogo.cn', 'gtimg.cn', 'gtimg.com')
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_PIXELS = 12_000_000
COVER_TIMEOUT = 30
MAX_DISTANCE = .045
AMBIGUOUS_DISTANCE = .08
MIN_MARGIN = .05


def image_url(value):
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ValueError('封面地址无效')
    if value.startswith('//'):
        value = 'https:' + value
    parts = urlsplit(value)
    host = (parts.hostname or '').lower()
    if (parts.scheme not in {'https', 'http'} or parts.username or parts.password
            or parts.port not in {None, 80, 443}
            or not any(host == domain or host.endswith('.' + domain) for domain in IMAGE_DOMAINS)):
        raise ValueError('封面地址不受支持')
    return parts._replace(scheme='https', fragment='').geturl()


def fingerprint(data):
    if not 0 < len(data) <= MAX_IMAGE_BYTES:
        raise ValueError('封面大小无效')
    with Image.open(BytesIO(data)) as source:
        if (source.width * source.height > MAX_PIXELS or min(source.size) < 48
                or getattr(source, 'n_frames', 1) != 1):
            raise ValueError('封面尺寸或格式无效')
        source = ImageOps.exif_transpose(source)
        ratio = source.width / source.height
        small = source.convert('RGB').resize((64, 64), Image.Resampling.LANCZOS)
    gray = small.convert('L')
    if ImageStat.Stat(gray).stddev[0] < 12:
        raise ValueError('封面信息不足')
    pixels = gray.resize((17, 16), Image.Resampling.LANCZOS).tobytes()
    edges = tuple(pixels[y*17+x] > pixels[y*17+x+1] for y in range(16) for x in range(16))
    return ratio, small, edges


def distance(left, right):
    ratio, picture, edges = left
    other_ratio, other, other_edges = right
    if abs(ratio / other_ratio - 1) > .05:
        return 1.0
    stats = ImageStat.Stat(ImageChops.difference(picture, other))
    mean = sum(stats.mean) / (3 * 255)
    rms = sqrt(sum(v*v for v in stats.rms) / 3) / 255
    edge = sum(a != b for a, b in zip(edges, other_edges)) / len(edges)
    # 同时比较颜色、局部差异和结构，不用单一感知哈希证明身份。
    return max((mean + rms) / 2, edge / 2)


async def select_cover(preview, candidates, *, fetch=None):
    """仅返回高度吻合且显著领先的一个候选；失败、同封面、缺图一律返回 None。"""
    if not 2 <= len(candidates) <= 60:
        return None
    async def match():
        total = 0
        semaphore = asyncio.Semaphore(4)
        async with httpx.AsyncClient(timeout=8, follow_redirects=False, trust_env=False) as client:
            async def download(url):
                nonlocal total
                for _ in range(4):
                    url = image_url(url)
                    async with client.stream('GET', url) as response:
                        if response.is_redirect:
                            url = urljoin(url, response.headers['location'])
                            continue
                        response.raise_for_status()
                        data = bytearray()
                        async for chunk in response.aiter_bytes():
                            total += len(chunk)
                            data.extend(chunk)
                            if len(data) > MAX_IMAGE_BYTES or total > MAX_TOTAL_BYTES:
                                raise ValueError('封面下载量超限')
                        return bytes(data)
                raise ValueError('封面跳转次数超限')

            async def read(url):
                async with semaphore:
                    data = await (fetch or download)(image_url(url))
                    return await asyncio.to_thread(fingerprint, data)

            reference = await read(preview)
            # 全部候选完成验证后才比较，任何缺失都不能当作“不相同”。
            results = await asyncio.gather(*(read(c.get('cover')) for c in candidates), return_exceptions=True)
            if any(isinstance(result, BaseException) for result in results):
                return None
            if any(abs(reference[0] / result[0] - 1) > .05 for result in results):
                return None  # 裁剪可能改变比例，不能把无法对齐的候选直接排除。
            ranking = sorted((distance(reference, result), index) for index, result in enumerate(results))
            best, second = ranking[:2]
            if (best[0] <= MAX_DISTANCE and second[0] > AMBIGUOUS_DISTANCE
                    and second[0] - best[0] >= MIN_MARGIN):
                return candidates[best[1]]
            return None
    try:
        return await asyncio.wait_for(match(), timeout=COVER_TIMEOUT)
    except Exception:
        return None

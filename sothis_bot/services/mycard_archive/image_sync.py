"""共享卡面的百鸽目录增量更新，只处理已经缓存的图片。"""
import asyncio
import hashlib
import logging
import time

import aiohttp

from . import full_image as images
from .overframe_sync import Downloads, parse_metadata
from ..card_image_cache import write_card_image

log = logging.getLogger(__name__)
DAY = 86400


def pending(metadata, root):
    # 同一图片号只检查一次。优先已知变更、缺中文的卡、近期使用的大图，最后补齐旧小图。
    found = {}
    for folder in ('full', 'web-thumbs', '.', 'full/pre-release', 'full/fallback',
                   'fallback', 'fallback-identified', 'full/fallback-identified'):
        for path in (root / folder).glob('*.jpg'):
            if not path.stem.isdecimal():
                continue
            code = int(path.stem)
            if code not in metadata or code in found:
                continue
            state = images.read_state(code) or {}
            old = state.get('source_md5')
            try:
                stat = path.stat()
                if folder == 'full' and old == metadata[code] and (
                        state.get('file') == [stat.st_mtime_ns, stat.st_size]):
                    found[code] = None
                    continue
            except OSError:
                continue
            priority = 0 if old else 1 if 'fallback' in folder or 'pre-release' in folder else 2 if folder == 'full' else 3
            found[code] = (priority, -stat.st_mtime_ns, code)
    return [row[2] for row in sorted(v for v in found.values() if v)]


def publish(code, raw, digest):
    # metadata 针对上游原始 WebP，不能用转码后的 JPEG 做比较。
    if not raw or hashlib.md5(raw).hexdigest() != digest:
        raise ValueError('卡图与目录不一致')
    data = images.normalize_image(raw)
    images.persist_image(code, (data, 'zh'), {}, source_md5=digest)


async def sync(downloads, *, codes=None, interval=0.45):
    root = images.IMAGE_DIR
    snapshot = root / 'web-metadata.txt'
    try:
        if time.time() - snapshot.stat().st_mtime >= DAY:
            raise ValueError('目录已过期')
        metadata = parse_metadata(await asyncio.to_thread(snapshot.read_text, encoding='utf-8'))
    except (OSError, ValueError):
        raw = await downloads.get(images.CHINESE_WEBP + 'metadata')
        if not raw:
            raise OSError('无法取得卡图目录')
        metadata = parse_metadata(raw.decode())
        await asyncio.to_thread(write_card_image, snapshot, raw)
    queue = await asyncio.to_thread(pending, metadata, root)
    if codes is not None:
        queue = [code for code in queue if code in codes]
    log.info('中文卡图目录 %d 张，待同步 %d 张', len(metadata), len(queue))
    updated = failed = consecutive = 0
    for code in queue:
        try:
            raw = await downloads.get(f'{images.CHINESE_WEBP}{code}.webp')
            await asyncio.to_thread(publish, code, raw, metadata[code])
            updated += 1
            consecutive = 0
        except (OSError, ValueError, aiohttp.ClientError, TimeoutError):
            failed += 1
            consecutive += 1
            log.warning('保留原卡图 code=%s，稍后重试', code)
            if consecutive >= 5:
                break
        if (updated + failed) % 250 == 0:
            log.info('卡图同步进度 %d/%d，失败 %d', updated + failed, len(queue), failed)
        await asyncio.sleep(interval)
    log.info('中文卡图已更新 %d 张，仍待处理 %d 张', updated, len(queue) - updated)
    return updated, len(queue) - updated


async def maintain():
    # 刷新与玩家请求分离，重启后根据各卡已提交的源摘要续跑。
    while True:
        delay = 3600
        try:
            timeout = aiohttp.ClientTimeout(total=15, connect=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                _, remaining = await sync(Downloads(session, images.IMAGE_DIR))
            if not remaining:
                age = time.time() - (images.IMAGE_DIR / 'web-metadata.txt').stat().st_mtime
                delay = max(60, min(DAY, DAY - age))
        except Exception:
            log.exception('卡图目录更新失败，保留现有缓存')
        await asyncio.sleep(delay)

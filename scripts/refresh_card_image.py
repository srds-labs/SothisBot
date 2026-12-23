"""按卡密核对单张完整卡面，指定 --apply 才备份并替换所选来源的缓存。"""
import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import uuid

import aiohttp

from sothis_bot.core.config import settings
from sothis_bot.services.card_catalog import CardCatalog
from sothis_bot.services.card_image_policy import card_image_code
from sothis_bot.services.mycard_archive import full_image as images
from sothis_bot.services.mycard_archive.overframe import image_card_info
from sothis_bot.services.mycard_archive.overframe_sync import Downloads, backup_file, parse_metadata, save_json


async def retrieve(code, info, source, downloads):
    digest = None
    if source == 'webp':
        metadata = await downloads.get(images.CHINESE_WEBP + 'metadata')
        if not metadata:
            raise ValueError('无法取得百鸽目录')
        digest = parse_metadata(metadata.decode()).get(code)
        raw = await downloads.get(f'{images.CHINESE_WEBP}{code}.webp') if digest else None
        if not raw or hashlib.md5(raw).hexdigest() != digest:
            raise ValueError('缺少该卡图或原图与目录不一致')
    elif source == 'jpg':
        raw = await downloads.get(f'{images.CHINESE}{code}.jpg')
    elif source == 'pre':
        async def get_pre(session, url):
            return await downloads.get(url)
        raw = await images.fetch_pre_release(code, info, download=get_pre)
    else:
        temporary = int(info.get('temporary_id') or 0)
        resolved = code
        if code >= 100000000 or (temporary and code in (temporary, info.get('id'))):
            resolved = await images.resolved_image_id(downloads.session, info)
        raw = await downloads.get(f'{images.ENGLISH}{resolved}.jpg') if resolved else None
    if not raw:
        raise ValueError('指定图源没有可确认的卡面')
    return images.normalize_image(raw), digest


async def refresh(catalog, code, source, downloads, *, apply=False):
    info = image_card_info(catalog, code)
    if not info:
        raise ValueError('卡库中没有此编号')
    target = card_image_code(code, info)
    data, digest = await retrieve(target, info, source, downloads)
    language = source if source in ('pre', 'en') else 'zh'
    sub = {'zh': Path(), 'pre': Path('pre-release'), 'en': Path('fallback')}[language]
    file = sub / f'{target}.jpg'
    root = images.IMAGE_DIR
    report = {'code': code, 'image': target, 'source': source, 'sha256': hashlib.sha256(data).hexdigest()}
    if apply:
        backup = root / 'manual-backups' / f'{target}-{uuid.uuid4().hex}'
        paths = [Path('full') / file, Path('web-thumbs') / file, Path('web-recovery') / f'{target}.json']
        files = {str(p): backup_file(root / p, backup / p) for p in paths}
        save_json(backup / 'manifest.json', {**report, 'previous': files})
        images.persist_image(target, (data, language), info, source_md5=digest)
        if (root / 'full' / file).read_bytes() != data:
            raise OSError('写入后校验失败')
        report['backup'] = str(backup)
        report['active_language'] = images.load_disk_image(target)[1]
    return report


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('code', type=int)
    parser.add_argument('--source', choices=('webp', 'jpg', 'pre', 'en'), default='webp')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15, connect=5)) as session:
        report = await refresh(CardCatalog(settings.card_catalog_path), args.code, args.source,
                               Downloads(session, images.IMAGE_DIR), apply=args.apply)
        print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    asyncio.run(main())

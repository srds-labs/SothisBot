"""只接收 QQ 网关直接投递的群录像，不解析正文、引用、转发或用户路径。"""
from dataclasses import dataclass
from ipaddress import ip_address
import re
import socket
import struct
from urllib.parse import quote

import aiohttp
from aiohttp.resolver import ThreadedResolver
from yarl import URL


# 与 Sidera 的 replayFileLimit 一致，压缩体后还可能附带房间信息和聊天。
MAX_REPLAY_BYTES = 2 * 1024 * 1024
MAX_BODY_BYTES = 0x80000
QQ_FILE_HOSTS = frozenset({'grouptalk.c2c.qq.com', 'multimedia.nt.qq.com.cn'})
# 群文件由 QQ 的区域下载站投递，如 gzc-download.ftn.qq.com。只允许单个区域标签。
QQ_GROUP_FILE_HOST = re.compile(r'[a-z0-9]{1,54}-download\.ftn\.qq\.com')


@dataclass(frozen=True, repr=False)
class ReplayFile:
    url: str | None
    size: int | None


class RejectedFile(ValueError):
    """仅向诊断传递固定的拒绝类别，绝不传递附件内容。"""

    def __init__(self, reason):
        if reason not in {'address', 'size', 'response', 'header'}:
            raise ValueError('未知拒绝类型')
        self.reason = reason
        self.diagnostic = reason
        super().__init__(reason)


def direct_replay(data):
    """SDK 会把文件段缩减为 URL，须在转换和过滤引用消息之前检查原始附件。"""
    files = data.get('attachments')
    if (not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], dict)
            or data.get('message_type') not in (None, 0) or data.get('msg_elements')
            or data.get('ark_data') or data.get('reply') or data.get('message_reference')):
        return None
    scene = data.get('message_scene') or {}
    if not isinstance(scene, dict) or scene.get('source', 'default') != 'default':
        return None
    ext = scene.get('ext', [])
    if not isinstance(ext, list) or len(ext) > 32 or any(
            not isinstance(item, str) or item.startswith('ref_msg_idx=') for item in ext):
        return None
    item = files[0]
    name = item.get('filename') or item.get('file_name')
    if (item.get('content_type') != 'file' or not isinstance(name, str)
            or not 4 < len(name) <= 255 or not name.lower().endswith('.yrp')
            or item.get('file_name', name) != name
            or any(c in name for c in '/\\:') or not name.isprintable()
            or item.get('group_openid', data.get('group_openid')) != data.get('group_openid')):
        return None
    # 后续完全丢弃原文件名，永远不把它用作路径、命令参数或回复内容。
    return ReplayFile(item.get('url'), item.get('size'))


def qq_file_host(host):
    return host in QQ_FILE_HOSTS or QQ_GROUP_FILE_HOST.fullmatch(host) is not None


def download_url(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 8192:
        error = RejectedFile('address')
        error.diagnostic = 'address_length' if raw else 'address_missing'
        raise error
    # 仅处理开头的协议，路径或签名参数本身也可能含有 ://。
    prefix = re.match(r'(?:([a-zA-Z][a-zA-Z0-9+.-]*):)?//', raw)
    scheme = (prefix[1] or 'relative').lower() if prefix else 'omitted'
    authority, _, tail = raw[prefix.end() if prefix else 0:].partition('/')
    host, colon, port = authority.lower().partition(':')

    def reject(reason):
        # 仅记录固定枚举，不记录实际主机、端口、文件名或参数。
        protocol = scheme if scheme in ('http', 'https', 'relative', 'omitted') else 'other'
        site = ('ftn' if QQ_GROUP_FILE_HOST.fullmatch(host) else 'known' if host in QQ_FILE_HOSTS
                else 'ftn_other' if host.endswith('.ftn.qq.com') else 'qq' if host.endswith(('.qq.com', '.qq.com.cn'))
                else 'qpic' if host.endswith('.qpic.cn') else 'other')
        service = 'default' if not colon else port if port in ('443', '80') else 'other'
        flags = ('_space' if ' ' in raw else '') + ('_utf8' if not raw.isascii() else '')
        error = RejectedFile('address')
        error.diagnostic = f'address_{reason}_{protocol}_{site}_{service}{flags}'
        raise error

    if prefix and prefix[1] and scheme != 'https':
        reject('scheme')
    if not raw.isprintable() or '\\' in raw or '#' in raw:
        reject('syntax')
    if not authority.isascii() or not qq_file_host(host):
        reject('host')
    if colon and port != '443':
        reject('port')
    if not tail or tail.startswith('?'):
        reject('path')
    # 仅编码路径、查询中的非 URL 字符，保持已有百分号编码、加号及签名参数顺序。
    encoded = quote(tail, safe="/%:@!$&'()*+,;=-._~?")
    if len(authority) + len(encoded) + 1 > 8192:
        reject('length')
    return URL('https://' + authority.lower() + '/' + encoded, encoded=True)


class QQResolver(ThreadedResolver):
    """校验连接器实际使用的解析结果，避免另一次解析切换到内网地址。"""

    async def resolve(self, host, port=0, family=socket.AF_INET):
        if not qq_file_host(host) or port != 443:
            raise OSError('非 QQ 下载主机')
        addresses = await super().resolve(host, port, family)
        for address in addresses:
            ip = ip_address(address['host'])
            if ip.version != 4 or not ip.is_global or ip.is_multicast or ip.is_reserved:
                raise OSError('非公网下载地址')
        return addresses


def check_header(data):
    # 不在网关解压或执行录像。与 Sidera 单人对战头一致，完整解析留给隔离工具。
    header = {b'yrp1': 32, b'yrp2': 80}.get(bytes(data[:4]))
    if header is None or len(data) <= header:
        raise RejectedFile('header')
    version, flags, _, size = struct.unpack_from('<4I', data, 4)
    if (version < 0x12D0 or flags & ~0x11 or (version >= 0x1353 and not flags & 16)
            or size > MAX_BODY_BYTES):
        raise RejectedFile('header')
    if flags & 1:
        if (not size or data[24] >= 225
                or struct.unpack_from('<I', data, 25)[0] > 64 * 1024 * 1024):
            raise RejectedFile('header')
    elif not 112 <= len(data) - header <= MAX_BODY_BYTES:
        raise RejectedFile('header')


async def download_replay(attachment):
    url = download_url(attachment.url)
    size = attachment.size
    if size is not None and (type(size) is not int or not 32 < size <= MAX_REPLAY_BYTES):
        raise RejectedFile('size')
    connector = aiohttp.TCPConnector(resolver=QQResolver(), family=socket.AF_INET)
    async with aiohttp.ClientSession(
            connector=connector, trust_env=False, auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=30), headers={'Accept-Encoding': 'identity'},
    ) as client:
        async with client.get(url, allow_redirects=False) as response:
            status = response.status
            if status != 200 or response.headers.get('Content-Encoding', 'identity') != 'identity':
                error = RejectedFile('response')
                category = ('encoding' if status == 200 else 'redirect' if 300 <= status < 400
                            else str(status) if status in (401, 403, 404, 410, 429) else 'other')
                error.diagnostic = 'response_' + category
                raise error
            length = response.content_length
            if length is not None and (length > MAX_REPLAY_BYTES or (size is not None and length != size)):
                raise RejectedFile('size')
            data = bytearray()
            async for block in response.content.iter_chunked(65536):
                if len(data) + len(block) > (size or MAX_REPLAY_BYTES):
                    raise RejectedFile('size')
                data.extend(block)
    if any(n is not None and n != len(data) for n in (size, length)):
        raise RejectedFile('size')
    check_header(data)
    return data

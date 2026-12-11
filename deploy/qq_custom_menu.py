"""单次配置官方 QQ 私聊底部菜单；凭据只在服务器内存中使用。"""
import argparse
import json
from pathlib import Path
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class MenuError(RuntimeError):
    pass


class Client:
    def __init__(self, credential_dir):
        self.token = None
        auth = self.call('/app/getAppAccessToken', 'POST', {
            'appId': (credential_dir / 'app-id').read_text().strip(),
            'clientSecret': (credential_dir / 'app-secret').read_text().strip(),
        })
        self.token = auth.get('access_token')
        if not self.token:
            raise MenuError('QQ 未返回访问凭证')

    def call(self, path, method='GET', payload=None):
        headers = {'Content-Type': 'application/json; charset=utf-8'}
        if self.token:
            headers['Authorization'] = 'QQBot ' + self.token
        request = Request('https://api.bot.qq.com' + path, method=method,
                          headers=headers, data=None if payload is None else
                          json.dumps(payload, ensure_ascii=False).encode('utf-8'))
        try:
            with urlopen(request, timeout=25) as response:
                data = json.load(response)
        except HTTPError as error:
            # 不打印响应原文、请求头或凭据。
            try:
                data = json.load(error)
            except (ValueError, OSError):
                data = {}
            code = data.get('err_code', data.get('code', 'unknown'))
            raise MenuError(f'QQ API HTTP {error.code}，错误码 {code}') from None
        except (URLError, TimeoutError, ValueError):
            raise MenuError('QQ API 网络或响应异常；写入结果需重新查询确认') from None
        code = data.get('err_code') or data.get('code')
        if code:
            raise MenuError(f'QQ API 错误码 {code}')
        return data


def menu_payload(snapshot):
    """查询结果或版本库配置都可作为恢复输入，不发送服务端版本字段。"""
    menu = snapshot.get('menu') or {}
    if not isinstance(menu, dict) or not isinstance(menu.get('items', []), list):
        raise MenuError('菜单格式无效')
    return {'menu': menu}


def comparable_menu(snapshot):
    """QQ 回读会为折叠菜单补 icon；它不是本工具配置的行为字段。"""
    payload = json.loads(json.dumps(menu_payload(snapshot)))
    for item in payload['menu'].get('items', []):
        item.pop('icon', None)
        for child in item.get('sub_menu_items', []):
            child.pop('icon', None)
    return payload


def apply_menu(client, desired, backup):
    desired = menu_payload(desired)
    current = client.call('/v2/menu')
    # 必须先成功保存完整快照；不覆盖旧备份。
    with backup.open('x', encoding='utf-8') as stream:
        json.dump(current, stream, ensure_ascii=False, indent=2)
        stream.write('\n')
    if comparable_menu(current) == comparable_menu(desired):
        return current
    # 再读一次，发现并发编辑时不覆盖其他人的更改。
    if client.call('/v2/menu') != current:
        raise MenuError('菜单在备份后发生变化，已停止写入')
    client.call('/v2/menu', 'PUT', desired)
    actual = client.call('/v2/menu')
    if comparable_menu(actual) != comparable_menu(desired):
        raise MenuError('菜单回读与目标不一致；请查询当前状态后决定是否恢复备份')
    return actual


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--credentials', type=Path,
                        default=Path.home() / '.config/sothis-qq')
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('show')
    apply = commands.add_parser('apply')
    apply.add_argument('config', type=Path, help='仓库配置或之前保存的菜单快照')
    apply.add_argument('--backup', type=Path, required=True, help='不存在的备份文件路径')
    args = parser.parse_args()
    try:
        desired = json.loads(args.config.read_text(encoding='utf-8-sig')) if args.action == 'apply' else None
        if desired is not None:
            menu_payload(desired)
        client = Client(args.credentials)
        result = (client.call('/v2/menu') if args.action == 'show' else
                  apply_menu(client, desired, args.backup))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (MenuError, OSError, ValueError) as error:
        print(str(error) if isinstance(error, MenuError) else
              '配置、凭据或备份文件不可用；未输出私密内容。', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

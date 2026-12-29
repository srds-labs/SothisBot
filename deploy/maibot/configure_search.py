"""给已停止并备份的 MaiBot 1.5.0 实例分配本机 OpenAI 搜索桥。"""
import argparse
import hmac
from importlib.metadata import version
from pathlib import Path
import sys

if __package__:
    from .configure_memory import update_instance
else:
    from configure_memory import update_instance


SERVICE = 'sothis-search'
BASE = 'http://127.0.0.1:18812/v1'


def configure_search(bot, model, catalog=None):
    directory = catalog if catalog is not None else model
    local, = [p for p in directory['api_providers'] if p.get('name') == 'local']
    if local.get('base_url') != BASE or not local.get('api_key'):
        raise ValueError('缺少本机模型网关')
    task = model['model_task_config']['web_search']
    services = directory['web']['services']
    if task.get('model_list') not in ([], [SERVICE]):
        raise ValueError('已有联网任务分配')
    if SERVICE in services and services[SERVICE].get('base_url') != BASE:
        raise ValueError('服务名已占用')
    # exa 仅用于麦麦与本机网关之间的请求格式。本机凭据不向外部传送。
    auth = hmac.digest(local['api_key'].encode(), b'sothis-local-search-v1', 'sha256').hex()
    services[SERVICE] = dict(adapter='exa', base_url=BASE, api_key=auth, timeout=12.0)
    task['model_list'] = [SERVICE]
    # 联网工具在 1.5 默认为延迟发现。模型实际可见的工具仍由 Sothis 网关白名单决定。
    bot['capabilities']['load_all_tools'] = True


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('instance', type=Path)
    args = parser.parse_args()
    try:
        if version('maibot') != '1.5.0':
            sys.exit('此脚本仅支持 MaiBot 1.5.0。')
        updated = update_instance(args.instance, configure_search)
    except Exception as exc:
        sys.exit(f'搜索配置更新失败（{type(exc).__name__}），请检查实例和备份。')
    print(f'搜索配置已更新 {len(updated)} 个文件。')

"""为官方 QQ 测试群配置聊天，或用 --disable 关闭。只重启官方 QQ 服务。"""
import argparse
from datetime import date, datetime, timedelta, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import warnings


_UNIT = 'sothis-qq.service'
_DROP_IN = b'[Service]\nLoadCredential=sothis-qq-openai:%h/.config/sothis-qq/chat.key\n'
_REMOTE = 'python3 -I ~/sothis-qq/current/scripts/setup_qq_chat.py --install'


def _validate_until(valid_until, *, maimai=False):
    if maimai and valid_until == 'continuous':
        return
    today = datetime.now(timezone.utc).date()
    end = date.fromisoformat(valid_until)
    if end.isoformat() != valid_until or not today <= end <= today + timedelta(days=30):
        raise ValueError


def _check(data):
    if set(data) != {'project', 'valid_until', 'key', 'pair_digest'}:
        raise ValueError
    _validate_until(data['valid_until'], maimai=data['pair_digest'] == '0' * 64)
    if not re.fullmatch(r'proj_[A-Za-z0-9_-]{1,128}', data['project']):
        raise ValueError
    if not re.fullmatch(r'sk-[A-Za-z0-9_-]{16,512}', data['key']):
        raise ValueError
    if not re.fullmatch(r'[0-9a-f]{64}', data['pair_digest']):
        raise ValueError


def _prompt(renew=False, *, maimai=False):
    if not renew:
        print('先在 OpenAI 平台选好机器人专用项目，准备该项目的 API Key。')
        print('https://platform.openai.com/api-keys')
        project = input('OpenAI 项目 ID（proj_ 开头）> ').strip()
        if not re.fullmatch(r'proj_[A-Za-z0-9_-]{1,128}', project):
            raise ValueError
    print('确认此项目已开启输入输出共享并享有每日赠额，组织余额为正，赠额没有其他占用。')
    print('超额或不在赠额范围内的请求会收费。无法确认免费时，按回车退出。')
    if maimai or renew:
        print('麦麦长期使用无需续期。每天按本机用量限额运行，无法自动核实平台赠额资格。')
        print('若赠额或共享设置有变化，请及时在后台暂停。')
    choices = 'Y 长期使用麦麦，' if maimai or renew else ''
    until = input(f'已核实可免费使用，输入 {choices}1 仅限今天，或填截止日 YYYY-MM-DD（UTC，最多向后 30 天）> ').strip()
    if not until:
        return None
    if until == '1':
        until = datetime.now(timezone.utc).date().isoformat()
    elif until.lower() == 'y' and (maimai or renew):
        until = 'continuous'
    else:
        _validate_until(until)
    if renew:
        return {'renew_until': until}
    with warnings.catch_warnings():
        # 非交互终端不能隐藏输入时直接停止。
        warnings.simplefilter('error', getpass.GetPassWarning)
        key = getpass.getpass('项目 API Key（隐藏输入）> ')
        if maimai:
            # 麦麦授权单独交给管理后台。不给原有直连通道留下可猜的配对入口。
            data = dict(project=project, valid_until=until, key=key, pair_digest='0' * 64)
            _check(data)
            return data
        phrase = getpass.getpass('自选一次性配对短语（8–32 位英文字母或数字，隐藏输入）> ')
    if not re.fullmatch(r'[a-zA-Z0-9]{8,32}', phrase):
        raise ValueError
    data = dict(project=project, valid_until=until, key=key,
                pair_digest=hashlib.sha256(phrase.encode('ascii')).hexdigest())
    _check(data)
    return data


def _write(path, content):
    if content is None:
        path.unlink(missing_ok=True)
        return
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as out:
            out.write(content)
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _systemctl(*args):
    subprocess.run(['systemctl', '--user', *args], check=True, timeout=30,
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _restart():
    _systemctl('daemon-reload')
    _systemctl('restart', _UNIT)
    time.sleep(2)
    _systemctl('is-active', '--quiet', _UNIT)


def _apply(config, drop, data):
    if drop.is_symlink() or (drop.exists() and drop.read_bytes() != _DROP_IN):
        raise ValueError
    if data == {'disable': True}:
        if not drop.exists():
            return
        changes = {drop: None}
    elif set(data) == {'renew_until'}:
        path = config / 'chat.json'
        if not drop.is_file() or path.is_symlink():
            raise ValueError
        profile = json.loads(path.read_bytes())
        _validate_until(data['renew_until'], maimai=(
            profile['pair_digest'] == '0' * 64 and profile['pair_expires'] == 0))
        profile['valid_until'] = data['renew_until']
        changes = {path: json.dumps(profile).encode('ascii')}
    else:
        _check(data)
        profile = {k: data[k] for k in ('project', 'valid_until', 'pair_digest')}
        profile['pair_expires'] = 0 if data['pair_digest'] == '0' * 64 else time.time() + 600
        changes = {config / 'chat.key': data['key'].encode('ascii'),
                   config / 'chat.json': json.dumps(profile).encode('ascii'), drop: _DROP_IN}
    _systemctl('is-active', '--quiet', _UNIT)
    previous = {}
    for path in changes:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError
        previous[path] = path.read_bytes() if path.exists() else None
    for path, old in previous.items():
        if old is not None:
            _write(path.with_name(path.name + '.previous'), old)
    try:
        for path, content in changes.items():
            _write(path, content)
        _restart()
    except BaseException:
        for path, old in previous.items():
            _write(path, old)
        _restart()
        raise


def _install(home, data):
    import fcntl

    config = home / '.config/sothis-qq'
    drop_dir = home / '.config/systemd/user/sothis-qq.service.d'
    for path in (config, drop_dir):
        if path.resolve() != path:
            raise ValueError
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 串行配置，避免两次重启交错或把另一份密钥装进当前项目。
    fd = os.open(config, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _apply(config, drop_dir / '60-chat.conf', data)
    finally:
        os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--disable', action='store_true', help='撤下聊天凭据并重启官方 QQ 服务')
    mode.add_argument('--renew', action='store_true', help='切换麦麦长期使用或指定截止日，保留密钥和群配对')
    mode.add_argument('--maimai', action='store_true', help='只接通麦麦模型，群列表由管理后台指定')
    mode.add_argument('--install', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        if args.install:
            _install(Path.home(), json.load(sys.stdin))
            return 0
        data = {'disable': True} if args.disable else _prompt(args.renew, maimai=args.maimai)
        if data is None:
            print('已退出，配置未更改。')
            return 1
        subprocess.run(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'server', _REMOTE],
                       input=json.dumps(data).encode('ascii'), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (KeyboardInterrupt, EOFError):
        print('已取消。')
        return 1
    except (ValueError, getpass.GetPassWarning):
        print('已取消或输入无效，请检查项目 ID、日期、密钥和短语格式。', file=sys.stderr)
        return 1
    except Exception:
        print('配置失败，请检查 SSH、服务状态及原配置。', file=sys.stderr)
        return 1
    if args.disable:
        print('已关闭官方 QQ 聊天。')
    elif data.get('renew_until', data.get('valid_until')) == 'continuous':
        print('麦麦已设为长期使用，无需续期。测试群可在 https://bot.xyk.one/#maimai 暂停或恢复。')
    elif args.renew:
        print(f"聊天可用至 {data['renew_until']}（UTC），原群配对保持不变。")
    elif args.maimai:
        print('模型接线完成，请在 https://bot.xyk.one/#maimai 管理测试群。')
    else:
        print('服务已重启，请在十分钟内到目标群发送「@Sothis 配对聊天 你的短语」。')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

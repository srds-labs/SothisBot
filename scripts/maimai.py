"""在管理员本机打开麦麦原生管理界面，不对公网暴露原生管理端口。"""
import json
import re
import subprocess
import sys
import webbrowser


def _ticket(raw):
    url = json.loads(raw)['url']
    if not isinstance(url, str) or not re.fullmatch(r'http://127[.]0[.]0[.]1:18811/bots#ticket=[A-Za-z0-9_-]{32,80}', url):
        raise ValueError
    return url


def open_dashboard():
    # 和本机转发共用同一个 SSH 连接，端口占用时绝不把登录凭据发给其它进程。
    tunnel = subprocess.Popen(
        ['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
         '-o', 'ExitOnForwardFailure=yes', '-o', 'ServerAliveInterval=20',
         '-L', '127.0.0.1:18811:127.0.0.1:18811', 'server',
         'cd ~/sothis-mai && .venv/bin/maibot host open-webui -d "$PWD/instance" && echo READY && cat >/dev/null'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        raw = b''
        while len(raw) < 4096:
            line = tunnel.stdout.readline(4096)
            if not line:
                raise ValueError
            if line.strip() == b'READY':
                break
            raw += line
        if tunnel.poll() is not None or not webbrowser.open(_ticket(raw)):
            raise ValueError
        input('麦麦管理后台已打开。使用结束后按回车关闭本机连接。')
    finally:
        tunnel.stdin.close()
        tunnel.stdout.close()
        try:
            tunnel.wait(timeout=3)
        except subprocess.TimeoutExpired:
            tunnel.terminate()
            tunnel.wait()


def main():
    print('Sothis · 麦麦管理')
    print('1  管理 QQ 测试群')
    print('2  打开麦麦人格和记忆后台')
    print('3  接通或更换 OpenAI 专用项目')
    print('4  切换长期使用或设置截止日（保留原密钥）')
    try:
        choice = input('请输入序号 > ').strip()
        if choice == '1':
            webbrowser.open('https://bot.xyk.one/#maimai')
        elif choice == '2':
            open_dashboard()
        elif choice in ('3', '4'):
            import setup_qq_chat
            return setup_qq_chat.main(['--maimai' if choice == '3' else '--renew'])
        else:
            return 1
    except (OSError, ValueError, KeyError, TypeError, EOFError, KeyboardInterrupt):
        print('操作未完成。请检查 SSH 连接、服务状态和本机 18811 端口。')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

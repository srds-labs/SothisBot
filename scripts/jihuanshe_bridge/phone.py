"""单台已授权 OPPO 的连接与正常微信入口恢复；不复制微信登录数据。"""
import hashlib
import io
import os
import re
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path

from PIL import Image

BASE = Path(__file__).resolve().parent
SERVER_SHA256 = 'fa64b9207bcabe84d67b00d570d5bd7c01b8f27860263c294b7635ca5c1b8b09'
REMOTE = '/data/local/tmp/sothis-jhs-frida'


class Phone:
    def __init__(self):
        self.transport = os.getenv('JHS_TRANSPORT', 'adb')
        if self.transport not in {'adb', 'ssh'}:
            raise ValueError('unknown phone transport')
        self.serial = os.getenv('JHS_ADB_SERIAL', '')
        self.adb_binary = os.getenv('JHS_ADB', 'adb')
        self.binary = Path(os.getenv('JHS_FRIDA_BINARY', ''))
        self.ssh_config = os.getenv('JHS_SSH_CONFIG', '')
        self.ssh_binary = os.getenv('JHS_SSH', 'ssh')
        self.port = int(os.getenv('JHS_FRIDA_PORT', '19242'))
        self.launcher = None
        self.server_pid = None

    def adb(self, *args, check=True, binary=False):
        if self.transport == 'ssh':
            return self.ssh_shell(args, check=check, binary=binary)
        result = subprocess.run([self.adb_binary, '-s', self.serial, *map(str, args)],
                                capture_output=True, timeout=20)
        if check and result.returncode:
            raise RuntimeError('ADB operation failed')
        return result.stdout if binary else result.stdout.decode('utf-8', errors='replace').strip()

    def root(self, command, check=True):
        if self.transport == 'ssh':
            parts = shlex.split(command)
            if parts == ['pidof', 'sothis-jhs-frida']:
                return self.ssh('server-pid', check=check)
            if len(parts) == 2 and parts[0] == 'sha256sum':
                return self.ssh('digest', parts[1], check=check)
            if len(parts) == 2 and parts[0] == 'kill' and parts[1].isdigit():
                return self.ssh('kill-miniapp', parts[1], check=check)
            if len(parts) == 2 and parts[0] == 'cat':
                match = re.fullmatch(r'/proc/(\d+)/(cmdline|stat)', parts[1])
                if match:
                    return self.ssh('proc-' + match[2], match[1], check=check)
            raise ValueError('unsupported phone operation')
        return self.adb('shell', 'su -c ' + shlex.quote(command), check=check)

    def ssh(self, *args, check=True, binary=False):
        # 两端均使用固定操作；不向手机提供任意 shell 或脚本执行入口。
        if not self.ssh_config or any(not re.fullmatch(r'[A-Za-z0-9/_.:=+~-]+', str(a)) for a in args):
            raise ValueError('invalid phone operation')
        # 面板检查定期读取较大的系统文本，压缩传输，避免在手机上新增命令。
        compression = ['-C'] if args in {('activities',), ('power-state',)} else []
        result = subprocess.run([self.ssh_binary, *compression, '-F', self.ssh_config, '-T', 'jhs-phone',
                                 ' '.join(map(str, args))], capture_output=True, timeout=25)
        if check and result.returncode:
            raise RuntimeError('phone SSH operation failed')
        return result.stdout if binary else result.stdout.decode('utf-8', errors='replace').strip()

    def ssh_shell(self, args, **options):
        args = tuple(map(str, args))
        fixed = {
            ('shell', 'dumpsys', 'package', 'com.tencent.mm'): ('version',),
            ('shell', 'dumpsys', 'window', 'policy'): ('keyguard',),
            ('shell', 'dumpsys', 'power'): ('power-state',),
            ('shell', 'dumpsys', 'activity', 'activities'): ('activities',),
            ('shell', 'am', 'get-started-user-state', '0'): ('user-state',),
            ('shell', 'cat', '/proc/sys/kernel/random/boot_id'): ('boot-id',),
            ('shell', 'am', 'start', '-W', '-n', 'com.tencent.mm/.ui.LauncherUI'): ('open-wechat',),
            ('shell', 'wm', 'dismiss-keyguard'): ('dismiss-keyguard',),
            ('shell', 'input', 'swipe', '650', '320', '650', '1800', '500'): ('drawer',),
            ('exec-out', 'screencap', '-p'): ('screenshot',),
            ('shell', 'uiautomator', 'dump', '--compressed', '/data/local/tmp/sothis-jhs-ui.xml'): ('ui-dump',),
            ('shell', 'cat', '/data/local/tmp/sothis-jhs-ui.xml'): ('ui-read',),
            ('shell', 'rm', '-f', '/data/local/tmp/sothis-jhs-ui.xml'): ('ui-remove',),
        }
        if args in fixed:
            return self.ssh(*fixed[args], **options)
        if len(args) == 4 and args[:3] == ('shell', 'input', 'keyevent') and args[3] in {'3', '223', '224'}:
            return self.ssh('key', args[3], **options)
        if len(args) == 5 and args[:3] == ('shell', 'input', 'tap') and all(a.isdigit() for a in args[3:]):
            return self.ssh('tap', *args[3:], **options)
        if len(args) == 6 and args[:5] == ('shell', 'cmd', 'activity', 'unfreeze', '--sticky') and args[5].isdigit():
            return self.ssh('unfreeze', args[5], **options)
        raise ValueError('unsupported phone operation')

    def connect(self):
        if self.transport == 'ssh':
            if self.ssh('ping') != 'ready':
                raise RuntimeError('phone offline')
            return
        if self.adb('get-state', check=False) != 'device':
            self.adb('connect', self.serial)
        if self.adb('get-state', check=False) != 'device':
            raise RuntimeError('phone offline')

    def foreground_display(self, action):
        if action not in {'start', 'refresh', 'stop'}:
            raise ValueError('unsupported display action')
        if self.transport == 'ssh':
            return self.ssh('foreground-display', action)
        return self.root('/system/bin/sh /data/adb/sothis-jhs/foreground-display.sh ' + action)

    def tunnel_generation(self):
        """读取本机 SSH 反向监听的 inode；不建立未认证的探测连接。"""
        address = f'0100007F:{self.port:04X}'
        try:
            for line in Path('/proc/net/tcp').read_text(encoding='ascii').splitlines()[1:]:
                fields = line.split()
                if len(fields) > 9 and fields[1] == address and fields[3] == '0A':
                    return fields[9]
        except OSError:
            pass
        return None

    def wechat_version(self):
        """只保留包版本信息，避免把完整 dumpsys 内容写进状态或通知。"""
        text = self.adb('shell', 'dumpsys', 'package', 'com.tencent.mm')
        fields = {}
        for key, pattern in (
            ('name', r'versionName=([0-9][0-9A-Za-z._-]{0,63})'),
            ('code', r'versionCode=(\d+)'),
            ('updated', r'lastUpdateTime=([0-9 :+-]{10,40})'),
        ):
            match = re.search(pattern, text)
            if not match:
                raise RuntimeError('WeChat package version unavailable')
            fields[key] = match.group(1).strip()
        return fields

    def user_unlocked(self):
        return self.adb('shell', 'am', 'get-started-user-state', '0') == 'RUNNING_UNLOCKED'

    def start_server(self):
        self.connect()
        if self.transport == 'ssh':
            if self.root('sha256sum ' + REMOTE).split()[0] != SERVER_SHA256:
                raise RuntimeError('unexpected phone server')
            if not self.root('pidof sothis-jhs-frida', check=False).isdigit():
                raise RuntimeError('phone server unavailable')
            return  # Magisk supervises the daemon and the reverse forwarding.
        if hashlib.sha256(self.binary.read_bytes()).hexdigest() != SERVER_SHA256:
            raise RuntimeError('unexpected frida binary')
        current = self.root('pidof sothis-jhs-frida', check=False)
        if current:
            if self.root('sha256sum ' + REMOTE).split()[0] != SERVER_SHA256:
                raise RuntimeError('unexpected running server')
            self.server_pid = int(current)
        else:
            self.adb('push', self.binary, REMOTE)
            self.adb('shell', 'chmod', '700', REMOTE)
            self.launcher = subprocess.Popen(
                [self.adb_binary, '-s', self.serial, 'shell',
                 'su -c ' + shlex.quote(REMOTE + ' -l 127.0.0.1:27042 -P')],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            for _ in range(30):
                current = self.root('pidof sothis-jhs-frida', check=False)
                if current.isdigit():
                    self.server_pid = int(current)
                    break
                time.sleep(.3)
            else:
                raise RuntimeError('frida server unavailable')
        self.adb('forward', '--no-rebind', f'tcp:{self.port}', 'tcp:27042', check=False)
        if not any(line.split()[1:] == [f'tcp:{self.port}', 'tcp:27042'] and line.split()[0] == self.serial
                   for line in self.adb('forward', '--list').splitlines()):
            raise RuntimeError('ADB forward unavailable')

    def locked(self):
        policy = self.adb('shell', 'dumpsys', 'window', 'policy')
        match = re.search(r'KeyguardServiceDelegate\s+showing=(\w+)', policy)
        if not match:
            raise RuntimeError('keyguard state unavailable')
        return match.group(1) == 'true'

    def asleep(self):
        power = self.adb('shell', 'dumpsys', 'power')
        match = re.search(r'mWakefulness=(\w+)', power)
        if not match:
            raise RuntimeError('display state unavailable')
        return match.group(1) != 'Awake'

    def panel_snapshot(self, pid):
        """仅对本会话的前台小程序返回最近活动时钟、空闲秒数和充电常亮状态。"""
        if not pid or self.miniapp_pid(self.adb('shell', 'dumpsys', 'activity', 'activities')) != pid:
            return None
        if self.locked():
            return None
        power = self.adb('shell', 'dumpsys', 'power')
        if not re.search(r'(?m)^\s*mWakefulness=Awake\s*$', power):
            return None
        if not re.search(r'(?m)^\s*mPlugType=[12]\s*$', power):
            return None
        # 系统保持 Awake 时物理面板仍可能关闭，不能据此推断用户有没有亮屏。
        events = []
        for field in ('mLastWakeTime', 'lastUserActivityTime'):
            match = re.search(rf'(?m)^\s*{field}=(\d+) \((\d+) ms ago\)', power)
            if not match:
                return None
            events.append((int(match[1]), int(match[2])))
        stamp, idle_ms = max(events)
        stay_on = 'mStayOnWhilePluggedInSetting=3' in power.split() and 'mStayOn=true' in power.split()
        return stamp, idle_ms / 1000, stay_on

    def mini_foreground(self):
        activities = self.adb('shell', 'dumpsys', 'activity', 'activities')
        match = re.search(r'topResumedActivity=.*? u\d+ ([^ ]+)', activities)
        return bool(match and '.plugin.appbrand.ui.AppBrandUI' in match.group(1))

    def identity(self, pid):
        """PID 和启动时钟共同避免把复用的 PID 当作原测试进程。"""
        if not pid:
            return None
        name = self.root(f'cat /proc/{int(pid)}/cmdline', check=False).split('\0')[0]
        if not re.fullmatch(r'com\.tencent\.mm:appbrand\d+', name):
            return None
        stat = self.root(f'cat /proc/{int(pid)}/stat', check=False)
        try:
            ticks = stat.rsplit(')', 1)[1].split()[19]
        except (IndexError, ValueError):
            return None
        boot = self.adb('shell', 'cat', '/proc/sys/kernel/random/boot_id')
        if not re.fullmatch(r'[0-9a-f-]{36}', boot):
            return None
        return {'pid': int(pid), 'name': name, 'ticks': ticks, 'boot': boot}

    def kill_owned(self, identity):
        if identity and self.identity(identity['pid']) == identity:
            self.root('kill ' + str(identity['pid']))

    def unfreeze(self, pid):
        self.adb('shell', 'cmd', 'activity', 'unfreeze', '--sticky', int(pid))

    def locate_icon(self):
        raw = self.adb('exec-out', 'screencap', '-p', binary=True)
        screen = Image.open(io.BytesIO(raw)).convert('RGB')
        small = screen.resize((screen.width // 4, screen.height // 4))
        yellow = {(x, y) for y in range(small.height) for x in range(small.width)
                  if (lambda c: c[0] > 220 and c[1] > 165 and c[2] < 75)(small.getpixel((x, y)))}
        reference = Image.open(BASE / 'jhs-icon-reference.png').convert('RGB').resize((32, 32))
        candidates = []
        while yellow:
            seed = yellow.pop()
            queue, component = deque([seed]), [seed]
            while queue:
                x, y = queue.popleft()
                for point in [(x-1, y), (x+1, y)] + [(x, y+d) for d in range(-12, 13) if d]:
                    if point in yellow:
                        yellow.remove(point)
                        queue.append(point)
                        component.append(point)
            if len(component) < 300:
                continue
            x0, y0 = min(x for x, y in component)*4, min(y for x, y in component)*4
            x1, y1 = (max(x for x, y in component)+1)*4, (max(y for x, y in component)+1)*4
            if not (90 <= x1-x0 <= 200 and 90 <= y1-y0 <= 200):
                continue
            crop = screen.crop((x0, y0, x1, y1)).resize((32, 32))
            errors = [abs(a-b) for y in range(32) for x in range(32)
                      if (x-15.5)**2+(y-15.5)**2 < 13**2
                      for a, b in zip(crop.getpixel((x, y)), reference.getpixel((x, y)))]
            if sum(errors)/len(errors) < 20:
                candidates.append(((x0+x1)//2, (y0+y1)//2))
        return min(candidates, key=lambda p: p[1]) if candidates else None

    def locate_entry(self):
        path = '/data/local/tmp/sothis-jhs-ui.xml'
        try:
            self.adb('shell', 'uiautomator', 'dump', '--compressed', path)
            for node in ET.fromstring(self.adb('shell', 'cat', path)).iter('node'):
                if node.attrib.get('text') == '集换社' or node.attrib.get('content-desc') == '集换社':
                    coords = list(map(int, re.findall(r'\d+', node.attrib.get('bounds', ''))))
                    if len(coords) == 4 and coords[2] > coords[0] and coords[3] > coords[1]:
                        return (coords[0]+coords[2])//2, (coords[1]+coords[3])//2
        except (ET.ParseError, RuntimeError):
            pass
        finally:
            self.adb('shell', 'rm', '-f', path, check=False)
        return self.locate_icon()

    @staticmethod
    def miniapp_pid(activities):
        """用同一份任务快照关联前台 Activity 与进程，排除历史小程序任务。"""
        resumed = re.search(
            r'topResumedActivity=ActivityRecord\{(\S+) u\d+ '
            r'com\.tencent\.mm/(?:com\.tencent\.mm)?\.plugin\.appbrand\.ui\.AppBrandUI\w*\b',
            activities,
        )
        if not resumed:
            return None
        for block in re.split(r'(?m)(?=^[ \t]*\* Hist[ \t]+#\d+:)', activities):
            lines = block.splitlines()
            if not lines or not re.search(
                    r'ActivityRecord\{' + re.escape(resumed[1]) + r'\s', lines[0]):
                continue
            app = re.search(r'(?m)^[ \t]*app=([^\n]*)', block)
            process = re.match(
                r'ProcessRecord\{\S+ (\d+):com\.tencent\.mm:appbrand\d+/',
                app[1] if app else '',
            )
            return int(process[1]) if process else None
        return None

    def open_miniapp(self):
        if self.locked():
            raise RuntimeError('device still locked')
        current = self.miniapp_pid(self.adb('shell', 'dumpsys', 'activity', 'activities'))
        if current is not None:
            return current  # 后续业务上下文探针仍会核对目标小程序。
        self.adb('shell', 'am', 'start', '-W', '-n', 'com.tencent.mm/.ui.LauncherUI')
        time.sleep(1)
        point = self.locate_entry()
        if point is None:
            self.adb('shell', 'input', 'swipe', '650', '320', '650', '1800', '500')
            time.sleep(1)
            point = self.locate_entry()
        if point is None:
            raise RuntimeError('miniapp entry not found')
        self.adb('shell', 'input', 'tap', *point)
        for _ in range(30):
            # activity top 可能只列出其他任务；直接读取系统维护的前台任务和进程映射。
            activities = self.adb('shell', 'dumpsys', 'activity', 'activities')
            pid = self.miniapp_pid(activities)
            if pid is not None:
                return pid
            time.sleep(1)
        raise RuntimeError('miniapp PID unavailable')

    def close(self):
        if self.transport == 'ssh':
            return  # Shared boot services outlive this worker.
        try:
            current = self.root('pidof sothis-jhs-frida', check=False)
            if current == str(self.server_pid):
                self.root('kill ' + current, check=False)
            self.adb('forward', '--remove', f'tcp:{self.port}', check=False)
            self.adb('shell', 'rm', '-f', REMOTE, check=False)
        finally:
            if self.launcher:
                self.launcher.terminate()

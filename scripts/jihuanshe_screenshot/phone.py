"""Allowlisted normal UI operations over ADB or a dedicated SSH forced command."""
import re
import subprocess


class Phone:
    def __init__(self, *, adb='adb', serial=None, ssh='ssh', ssh_config=None):
        if bool(serial) == bool(ssh_config):
            raise ValueError('select exactly one phone transport')
        self.adb, self.serial = adb, serial
        self.ssh, self.ssh_config = ssh, ssh_config

    def execute(self, operation, *args):
        # Validate before passing anything to SSH, whose remote command uses a shell.
        args = tuple(str(arg) for arg in args)
        fixed = {
            'screenshot': ('exec-out', 'screencap', '-p'),
            'activities': ('shell', 'dumpsys', 'activity', 'activities'),
            'back': ('shell', 'input', '-d', '0', 'keyevent', '4'),
            'enter': ('shell', 'input', '-d', '0', 'keyevent', '66'),
        }
        if operation in fixed and not args:
            command = fixed[operation]
        elif operation == 'tap' and len(args) == 2 and self._coordinates(args):
            command = ('shell', 'input', '-d', '0', 'tap', *args)
        elif operation == 'swipe' and len(args) == 5 and self._coordinates(args[:4]) and args[4].isdigit() and 300 <= int(args[4]) <= 1500:
            command = ('shell', 'input', '-d', '0', 'swipe', *args)
        elif operation == 'digit' and len(args) == 1 and re.fullmatch('[0-9]', args[0]):
            command = ('shell', 'input', '-d', '0', 'text', args[0])
        else:
            raise ValueError('unsupported screenshot phone operation')
        argv = ([self.adb, '-s', self.serial, *command] if self.serial else
                [self.ssh, '-F', self.ssh_config, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8',
                 '-T', 'jhs-screenshot-phone', ' '.join((operation, *args))])
        result = subprocess.run(argv, capture_output=True, timeout=20, check=False)
        if result.returncode:
            raise RuntimeError('screenshot phone operation failed')
        return result.stdout

    @staticmethod
    def _coordinates(args):
        return all(re.fullmatch('[0-9]{1,4}', v) and int(v) < (1264 if i % 2 == 0 else 2780)
                   for i, v in enumerate(args))

    def foreground(self):
        activities = self.execute('activities').decode('utf-8', errors='replace')
        return bool(re.search(r'(?:topResumedActivity|mResumedActivity|ResumedActivity)=?[^\n]*'
                              r'com\.tencent\.mm/\.plugin\.appbrand\.ui\.AppBrandUI\b', activities))

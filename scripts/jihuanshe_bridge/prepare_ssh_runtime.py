"""在 Linux 准备 Android SSH 运行包；不含手机或服务器的私钥。"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
import tempfile
import urllib.request


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    manifest = Path(__file__).parent / 'android/runtime-packages.json'
    packages = json.loads(manifest.read_text(encoding='utf-8'))
    if args.output.exists():
        raise ValueError('output already exists')
    with tempfile.TemporaryDirectory(prefix='jhs-ssh-runtime-') as temporary:
        root = Path(temporary)
        for package in packages:
            source = package['source']
            if not source.startswith('https://packages.termux.dev/apt/termux-main/pool/'):
                raise ValueError('unexpected package source')
            data = urllib.request.urlopen(source, timeout=60).read()
            if hashlib.sha256(data).hexdigest() != package['sha256']:
                raise ValueError('package checksum mismatch: ' + package['name'])
            archive = root / (package['name'] + '.deb')
            archive.write_bytes(data)
            subprocess.run(['dpkg-deb', '-x', str(archive), str(root / 'extract')], check=True)
        prefix = root / 'extract/data/data/com.termux/files/usr'
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with tarfile.open(args.output, 'w:gz') as archive:
            for name in ('bin/ssh', 'bin/sshd', 'bin/ssh-keygen', 'libexec/sshd-session',
                         'libexec/sshd-auth', 'lib', 'share/doc', 'share/licenses'):
                path = prefix / name
                if path.exists():
                    archive.add(path, arcname='runtime/' + name)
            archive.add(manifest, arcname='runtime/manifest.json')
    print('SSH runtime prepared:', args.output)


if __name__ == '__main__':
    main()

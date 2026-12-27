"""Linux 录像转换。渲染器负责禁网和限制资源，网关负责进程组、超时和目录回收。"""
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import signal
import stat
import sys
from tempfile import TemporaryDirectory


RENDER_TIMEOUT = 1200
PREPARE_TIMEOUT = 390


async def stop_group(process):
    if process.returncode is None:
        # 先让启动器回收其隔离子进程和中间文件，再清理仍留在组内的编码器。
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        with suppress(TimeoutError):
            await asyncio.wait_for(process.wait(), timeout=5)
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    await process.wait()


async def run_isolated(directory, *args, timeout):
    # 不继承凭据目录、代理、Python 路径或 QQ 运行环境。
    env = dict(PATH='/usr/bin:/bin', HOME=str(directory), TMPDIR=str(directory), LANG='C.UTF-8')
    spawn = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, cwd=directory, env=env, start_new_session=True,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL))
    try:
        # 取消恰好发生在启动期间时，仍要拿到子进程句柄才能回收整组。
        process = await asyncio.shield(spawn)
        if await asyncio.wait_for(process.wait(), timeout):
            raise RuntimeError('录像处理失败')
    finally:
        await stop_group(await spawn)


def check_video(path, limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 12 <= info.st_size <= limit:
        raise ValueError('无效视频文件')
    with path.open('rb') as stream:
        if stream.read(8)[4:] != b'ftyp':
            raise ValueError('无效 MP4')


async def render_video(renderer, data):
    from sothis_bot.services.video_media import MAX_VIDEO_BYTES, MAX_SOURCE_BYTES
    if not sys.platform.startswith('linux') or not Path(renderer).is_absolute():
        raise ValueError('录像工具未配置')
    with TemporaryDirectory(prefix='sothis-replay-') as tmp:
        root = Path(tmp).resolve()
        work = root / 'render'
        work.mkdir(mode=0o700)
        source, video = work / 'input.yrp', work / 'video.mp4'
        source.write_bytes(data)
        await run_isolated(work, renderer, '--input', str(source), '--output', str(video),
                           '--speed', '1.5', timeout=RENDER_TIMEOUT)
        check_video(video, MAX_SOURCE_BYTES)
        video.rename(root / 'source.mp4')
        # 沿用现有的整段视频兼容性、时长和大小检查。FFmpeg 也只在子进程中运行。
        await run_isolated(root, '/usr/bin/prlimit', '--core=0', '--fsize=67108864',
                           '--cpu=600', '--as=2147483648', '--', sys.executable, '-I', '-B',
                           str(Path(__file__).resolve()), timeout=PREPARE_TIMEOUT)
        ready = root / 'ready.mp4'
        check_video(ready, MAX_VIDEO_BYTES)
        return await asyncio.to_thread(ready.read_bytes)


if __name__ == '__main__':
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from sothis_bot.services.video_media import prepare_video
    asyncio.run(prepare_video('source.mp4', 'ready.mp4'))

"""由测试推进墙上时间；sleep 仍真实挂起任务并保留取消语义。"""
import asyncio


class ManualClock:
    def __init__(self, now=0.0):
        self.now = now
        self.waits = asyncio.Queue()

    def __call__(self):
        return self.now

    async def sleep(self, delay):
        future = asyncio.get_running_loop().create_future()
        await self.waits.put((delay, future))
        await future

    async def next_sleep(self):
        # 实际 timeout 只作死锁看门狗，成功路径没有等待真实时间。
        return await asyncio.wait_for(self.waits.get(), timeout=1)

    def advance(self, delay, future):
        self.now += delay
        future.set_result(None)


class AsyncioClock:
    """只替换被测模块的 sleep；不修改共享 asyncio 模块。"""
    def __init__(self, clock):
        self.sleep = clock.sleep

    def __getattr__(self, name):
        return getattr(asyncio, name)

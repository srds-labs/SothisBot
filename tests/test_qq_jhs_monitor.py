import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock
import pytest

from sothis_bot.qq_official.jihuanshe_monitor import JhsMonitor
from sothis_bot.services.official_bus import OfficialBus
from sothis_bot.services.platform import Identity


def test_queue_receipt_restart_and_recovery_order(tmp_path, monkeypatch):
    import sothis_bot.qq_official.jihuanshe_monitor as module
    monkeypatch.setattr(module.time, 'time', lambda: 1000)
    bus = OfficialBus(tmp_path / 'bus')
    bus.configure(SimpleNamespace(app_id='app', users={'admin', 'reader'}, groups={'group'}, admins={'admin'}))
    admin = Identity('qq_official', 'app', 'user', 'admin')
    bus.allow_topic(admin, 'admin', True)
    client = SimpleNamespace(base_url='http://127.0.0.1:9999', token='synthetic')
    monitor = JhsMonitor(client, bus, tmp_path / 'monitor')
    healthy = dict(ok=True, checked_at=1000, price_checked_at=1000)
    monitor.health = AsyncMock(return_value=None)
    async def run():
        await monitor.tick()
        await monitor.tick()
        assert len(monitor.pending) == 1
        job = bus.claim('notice', app='app')
        assert job['target'] == admin.key
        assert bus.claim('notice', app='app') is None
        # Restart before the receipt: no duplicate and no premature recovery.
        again = JhsMonitor(client, bus, tmp_path / 'monitor')
        again.health = AsyncMock(return_value=healthy)
        await again.tick()
        assert len(again.pending) == 1
        bus.finish(job['id'], 'api_accepted')
        await again.tick()
        with bus.connect() as db:
            queued = db.execute("SELECT body FROM jobs WHERE status='pending'").fetchall()
        assert len(queued) == 1
        assert '已恢复' in queued[0][0]
    asyncio.run(run())


def test_monitor_does_not_add_or_infer_recipients(tmp_path):
    bus = OfficialBus(tmp_path / 'bus')
    bus.configure(SimpleNamespace(app_id='app', users={'admin'}, groups=set(), admins={'admin'}))
    monitor = JhsMonitor(SimpleNamespace(), bus, tmp_path / 'monitor')
    monitor.health = AsyncMock(return_value=None)
    async def run():
        await monitor.tick()
        await monitor.tick()
        assert not monitor.pending
        with bus.connect() as db:
            assert db.execute('SELECT count(*) FROM jobs').fetchone()[0] == 0
    asyncio.run(run())


def test_unknown_receipt_waits_then_retries_instead_of_stalling_forever(tmp_path, monkeypatch):
    import sothis_bot.qq_official.jihuanshe_monitor as module
    clock = [1000]
    monkeypatch.setattr(module.time, 'time', lambda: clock[0])
    bus = OfficialBus(tmp_path / 'bus')
    bus.configure(SimpleNamespace(app_id='app', users={'admin'}, groups=set(), admins={'admin'}))
    admin = Identity('qq_official', 'app', 'user', 'admin')
    bus.allow_topic(admin, 'admin', True)
    monitor = JhsMonitor(SimpleNamespace(), bus, tmp_path / 'monitor')
    async def run():
        with pytest.raises(RuntimeError):
            await monitor.send(admin.key, '故障测试', None, 1000)
        first = monitor.pending[admin.key]['id']
        job = bus.claim('notice', app='app')
        bus.finish(job['id'], 'unknown')
        clock[0] = 1599
        with pytest.raises(RuntimeError):
            await monitor.send(admin.key, '故障测试', None, 1000)
        assert monitor.pending[admin.key]['id'] == first
        clock[0] = 1601
        with pytest.raises(RuntimeError):
            await monitor.send(admin.key, '故障测试', None, 1000)
        assert monitor.pending[admin.key]['id'] != first
    asyncio.run(run())

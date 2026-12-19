"""独立于旧 OneBot 的手机健康监测；投递回执成功后才确认通知状态。"""
import asyncio
import hashlib
import json
import logging
import time
import uuid

import httpx

from sothis_bot.features.card_prices.monitoring import HealthNotifications
from sothis_bot.services.official_bus import encode
from sothis_bot.services.platform import Result


class JhsMonitor:
    def __init__(self, client, bus, directory):
        self.client, self.bus, self.directory = client, bus, directory
        self.receipt_path = directory / 'receipts.json'
        try:
            self.pending = json.loads(self.receipt_path.read_text(encoding='utf-8'))
            if not isinstance(self.pending, dict):
                raise ValueError('invalid receipt state')
        except FileNotFoundError:
            self.pending = {}
        except (ValueError, OSError):
            logging.warning('jihuanshe notification receipt state unavailable')
            self.pending = {}

    def save_receipts(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.receipt_path.with_suffix('.tmp')
        temporary.write_text(json.dumps(self.pending), encoding='utf-8')
        temporary.replace(self.receipt_path)

    async def health(self):
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                response = await client.get(self.client.base_url + '/v1/health',
                    headers={'Authorization': 'Bearer ' + self.client.token})
                response.raise_for_status()
                data = response.json()
                return data if isinstance(data, dict) else None
        except (httpx.HTTPError, ValueError):
            return None

    async def send(self, target, text, health, observed_at):
        # pending 在重启后保留；不把排队成功或结果不明当成已投递。
        previous = self.pending.get(target)
        if previous:
            status, _ = await asyncio.to_thread(self.bus.response, previous['id'])
            if status == 'api_accepted':
                logging.info('jihuanshe notification api_accepted')
                del self.pending[target]
                self.save_receipts()
                if previous['text'] == text:
                    return
            elif status in {'pending', 'processing'} or (status == 'unknown'
                    and time.time() - previous.get('queued_at', previous['observed_at']) < 600):
                raise RuntimeError('notification receipt pending')
            else:
                del self.pending[target]
                self.save_receipts()
        key = await asyncio.to_thread(self.bus.enqueue, 'notice', target, 'admin',
                                     encode(Result(text)), 'jhs:' + uuid.uuid4().hex, lifetime=600)
        self.pending[target] = {'id': key, 'text': text, 'health': health,
                                'observed_at': observed_at, 'queued_at': time.time()}
        self.save_receipts()
        raise RuntimeError('notification queued; receipt pending')

    async def tick(self):
        health = await self.health()
        targets = await asyncio.to_thread(self.bus.recipients, 'admin')
        for target in targets:
            # 官方管理主题仍要求既有授权和显式订阅；不推断数字 QQ 身份。
            name = hashlib.sha256(target.encode()).hexdigest()
            monitor = HealthNotifications(self.directory / (name + '.json'))
            try:
                pending = self.pending.get(target)
                if pending:
                    await monitor.observe(pending['health'],
                        lambda text: self.send(target, text, pending['health'], pending['observed_at']),
                        now=pending['observed_at'])
                now = time.time()
                await monitor.observe(health, lambda text: self.send(target, text, health, now), now=now)
            except Exception as error:
                logging.warning('jihuanshe notification awaiting delivery: %s', type(error).__name__)

    async def run(self):
        while True:
            try:
                await self.tick()
            except Exception as error:
                logging.error('jihuanshe monitor failed: %s', type(error).__name__)
            await asyncio.sleep(60)

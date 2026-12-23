"""Exercise SDK gateway startup without a network connection or real credentials."""
import asyncio
import unittest
from unittest.mock import AsyncMock, call, patch

from nonebot.adapters.qq import Adapter, Bot
from nonebot.adapters.qq.config import BotInfo, Config

from sothis_bot.qq_official.gateway import SothisQQAdapter


class GatewayStartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.info = BotInfo(id="123", secret="synthetic", shard=(0, 1))
        self.adapter = object.__new__(SothisQQAdapter)
        self.adapter.qq_config = Config(qq_bots=[self.info])
        self.adapter.tasks = set()
        self.adapter._forward_ws = AsyncMock()
        self.response = {
            "url": "wss://gateway.example.invalid/",
            "shards": 1,
            "session_start_limit": {
                "total": 100, "remaining": 99, "reset_after": 0, "max_concurrency": 1,
            },
        }

    async def test_gateway_failures_back_off_then_start_one_socket(self):
        failures = [TimeoutError("synthetic"), ConnectionError(), OSError()] * 2
        with patch.object(Bot, "_request", side_effect=[*failures, self.response]) as request, \
                patch("asyncio.sleep") as sleep, patch("builtins.print") as output:
            await asyncio.wait_for(self.adapter.run_bot_websocket(self.info), 2)
            await asyncio.gather(*self.adapter.tasks)
        self.assertEqual(request.await_count, 7)
        self.assertEqual(sleep.await_args_list, [call(n) for n in (5, 10, 20, 40, 60, 60)])
        self.adapter._forward_ws.assert_awaited_once()
        self.assertNotIn("synthetic", str(output.call_args_list))
        self.assertIn("gateway_retry", str(output.call_args_list))

    async def test_first_success_needs_no_retry(self):
        with patch.object(Bot, "_request", return_value=self.response) as request, \
                patch("asyncio.sleep") as sleep:
            await asyncio.wait_for(self.adapter.run_bot_websocket(self.info), 2)
            await asyncio.gather(*self.adapter.tasks)
        request.assert_awaited_once()
        sleep.assert_not_awaited()
        self.adapter._forward_ws.assert_awaited_once()

    async def test_stalled_gateway_request_is_cancelled_before_retry(self):
        stalled = asyncio.Future()

        async def lookup(request):
            if not stalled.done():
                await stalled
            return self.response

        with patch.object(Bot, "_request", side_effect=lookup) as request, \
                patch("sothis_bot.qq_official.gateway.GATEWAY_LOOKUP_TIMEOUT", 0.05), \
                patch("asyncio.sleep") as sleep:
            await asyncio.wait_for(self.adapter.run_bot_websocket(self.info), 2)
            await asyncio.gather(*self.adapter.tasks)
        self.assertTrue(stalled.cancelled())
        self.assertEqual(request.await_count, 2)
        sleep.assert_awaited_once_with(5)
        self.adapter._forward_ws.assert_awaited_once()

    async def test_shutdown_cancels_pending_retry(self):
        waiting = asyncio.Event()

        async def pause(seconds):
            waiting.set()
            await asyncio.Future()

        with patch.object(Bot, "_request", side_effect=TimeoutError) as request, \
                patch("asyncio.sleep", side_effect=pause):
            task = asyncio.create_task(self.adapter.run_bot_websocket(self.info))
            self.adapter.tasks.add(task)
            try:
                await asyncio.wait_for(waiting.wait(), 1)
            finally:
                await asyncio.wait_for(self.adapter.shutdown(), 1)
        self.assertTrue(task.cancelled())
        request.assert_awaited_once()
        self.adapter._forward_ws.assert_not_called()

    async def test_message_api_failure_is_not_retried(self):
        with patch.object(Adapter, "_call_api", side_effect=TimeoutError) as api, \
                patch("asyncio.sleep") as sleep:
            with self.assertRaises(TimeoutError):
                await self.adapter._call_api(None, "send_to_c2c", content="test")
        api.assert_awaited_once_with(None, "send_to_c2c", content="test")
        sleep.assert_not_awaited()

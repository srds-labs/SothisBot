"""按用例隔离的旧命令适配器替身，所有补丁由 monkeypatch 回收。"""
import pytest


@pytest.fixture
def matchers(monkeypatch):
    import importlib.util
    import sys
    from types import SimpleNamespace
    import nonebot
    from nonebot.exception import FinishedException
    from sothis_bot.core import commands
    registered = {}
    class Matcher:
        def __init__(self):
            self.messages = []
        def handle(self):
            def register(fn):
                self.callback = fn
                return fn
            return register
        async def finish(self, message):
            self.messages.append(message)
            raise FinishedException
    def register(name, **kwargs):
        registered[name] = Matcher()
        registered[name].options = kwargs
        return registered[name]
    monkeypatch.setattr(nonebot, 'on_command', register)
    monkeypatch.setattr(nonebot, 'require', lambda _: None)
    monkeypatch.setattr(commands, 'on_cmd', register)
    scheduler = SimpleNamespace(scheduled_job=lambda *args, **kwargs: lambda fn: fn)
    monkeypatch.setitem(sys.modules, 'nonebot_plugin_apscheduler', SimpleNamespace(scheduler=scheduler))
    monkeypatch.setitem(sys.modules, 'sothis_bot.services.ygodeck', SimpleNamespace(generate_card_list_image=None))
    spec = importlib.util.spec_from_file_location('test_card_query_adapter', 'sothis_bot/plugins/ygocard_query.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return registered



"""帮助触发、入口隔离和仅图片回复；仅使用临时配置与合成事件。"""
import asyncio
from io import BytesIO
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image, ImageFont
import pytest

from sothis_bot.services.help_menu import (
    HELP_ALIASES, help_text, is_help_request, render_help_image, sections,
)


@pytest.mark.parametrize("text", sorted(HELP_ALIASES) + [
    " /帮助 ", "HELP", "HeLp", "/help", "！ＭＥＮＵ", "#菜单", "--help", "-h",
])
def test_common_help_commands_are_recognized(text, tmp_path, monkeypatch):
    from sothis_bot.qq_official import output_templates
    from sothis_bot.qq_official.commands import is_group_request, reply_for

    monkeypatch.setattr(output_templates, "HOME", tmp_path)
    assert is_help_request(text)
    assert is_group_request(text)
    response = asyncio.run(reply_for(text))
    assert "卡片百科" in response and "卡价行情" in response
    assert "官方 QQ 测试入口" not in response
    assert len(response) < 1500


@pytest.mark.parametrize("text", [
    "", "帮我看看", "感谢帮助", "帮助我查卡", "help me", "菜单很好看", "这个功能有用",
    "效果 帮助", "https://example.com/help", "??", "///help", "功能列表更新了",
])
def test_help_does_not_match_normal_chat_or_arguments(text):
    assert not is_help_request(text)


@pytest.mark.parametrize("text", ["?", "？", "/?", "/？", "!?", "!？", "#?", "#？", " ？ ", "／？"])
def test_question_marks_never_request_help(text):
    from sothis_bot.qq_official.commands import is_group_request, reply_for

    assert not is_help_request(text)
    assert not is_group_request(text)
    assert not is_group_request(text, price_active=True)
    assert asyncio.run(reply_for(text)) is None


def test_help_image_and_commands_fit():
    data = render_help_image()
    with Image.open(BytesIO(data)) as image:
        assert image.format == "PNG"
        assert image.size == (1200, 1282)
        image.verify()
    assert len(data) < 2 * 1024 * 1024
    font_path = Path(__file__).resolve().parents[1] / "sothis_bot/resources/NotoSansCJKsc-Medium.ttf"
    smallest_font = ImageFont.truetype(str(font_path), 20)
    for _, _, commands in sections():
        assert all(smallest_font.getlength(command) <= 516 for command in commands)


def test_help_lists_official_commands_without_unwanted_footer_notes():
    text = help_text()
    assert "卡组PDF" in text and "首胜查询" in text and "订阅状态" in text
    assert "Cardrush 买取价（日元）" in text
    for removed in ("日版价格查询", "日版卡价查询", "集换社", "查分", "文字帮助", "卡价日报网页", "比赛", "继续", "管理功能", "部分功能依赖", "全量消息"):
        assert removed not in text


def test_saved_default_help_template_upgrades_without_overwriting_custom_text():
    from sothis_bot.qq_official.output_templates import SCHEMA, default, upgrade_spec, validate

    key = "common.help"
    spec = default(key)
    spec.update(template=SCHEMA['states'][key]['previous_default_templates'][0], visible=[])
    upgraded = upgrade_spec(key, spec)
    validate(key, upgraded)
    assert upgraded['template'] == '{content}' and 'content' in upgraded['visible']
    spec['template'] = '群内自定义说明'
    assert upgrade_spec(key, spec)['template'] == '群内自定义说明'


@pytest.mark.parametrize("failure", ["render", "send", "none"])
def test_official_help_only_sends_image(failure):
    from sothis_bot.qq_official.help import send_help
    from test_qq_migration import event

    bot = SimpleNamespace(self_id="app", send=AsyncMock())
    if failure == "send":
        bot.send.side_effect = RuntimeError("synthetic failure")
    with patch("sothis_bot.qq_official.help.render_help_image", return_value=b"png") as render:
        if failure == "render":
            render.side_effect = OSError("synthetic font failure")
        asyncio.run(send_help(bot, event()))
    if failure == "render":
        bot.send.assert_not_awaited()
    else:
        bot.send.assert_awaited_once()
        assert bot.send.await_args.args[1].type == "file_image"


@pytest.mark.parametrize("text", ["查分", "/查分 player", "文字帮助", "/文字帮助", "！文字帮助"])
def test_removed_commands_are_not_recognized(text):
    from sothis_bot.qq_official.commands import is_group_request, reply_for
    assert not is_help_request(text)
    assert not is_group_request(text)
    assert asyncio.run(reply_for(text)) is None


@pytest.mark.parametrize('text', ['查分', '查分 player', '文字帮助'])
def test_removed_commands_have_no_business_result(text):
    from sothis_bot.qq_official.business import Queries
    from sothis_bot.qq_official.commands import parse_command
    from test_qq_migration import request
    with patch('sothis_bot.services.mycard.fetch_player_info', new=AsyncMock()) as fetch:
        assert asyncio.run(Queries(None).handle(request(text), *parse_command(text))) is None
    fetch.assert_not_awaited()


def test_real_official_dispatch_handles_help_before_price_choices(tmp_path):
    script = r'''
import asyncio, sys
sys.path.insert(0, 'tests')
import nonebot
nonebot.logger.remove()
nonebot.init(driver='~aiohttp', _env_file=[], log_level='ERROR')
from unittest.mock import AsyncMock, Mock, patch
from types import SimpleNamespace
from sothis_bot.qq_official.plugin import register
from sothis_bot.qq_official.config import PilotConfig
from sothis_bot.qq_official.business import Queries
from sothis_bot.qq_official import output_templates
from test_official_shared_video import shared_event
from test_history_markdown import transport
from test_qq_alias_choices import messages
output_templates.HOME = __import__('pathlib').Path(sys.argv[1])
async def run():
    prices = SimpleNamespace(active=Mock(return_value=True), choose=AsyncMock())
    config = PilotConfig('synthetic-app', 'fake', users=frozenset({'u'}), accept_joined_groups=True)
    queries = Queries(None)
    queries.handle = AsyncMock(return_value=None)
    handler = register(config, queries=queries, price_backend=prices).handlers[0].call
    for kind in ('group', 'group_at', 'c2c'):
        for index, text in enumerate(('菜单', '/HELP', 'ＭＥＮＵ', '/menu')):
            client = transport()
            client.post_group_files = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-image'))
            client.post_c2c_files = AsyncMock(return_value=SimpleNamespace(file_info='synthetic-image'))
            event = shared_event(kind, id=f'{kind}-{index}', content=text, ark_data=None, message_type=0)
            await handler(client, event)
            assert len(messages(client)) == 1, (kind, text)
            assert messages(client)[0].json['msg_type'] == 7
    prices.choose.assert_not_awaited()
    queries.handle.assert_not_awaited()
asyncio.run(run())
'''
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-3000:] + result.stdout[-2000:]

"""平台菜单的备份、并发保护与恢复；全部使用合成 API，不读取真实凭据。"""
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from deploy.qq_custom_menu import MenuError, apply_menu, comparable_menu
from sothis_bot.services.help_menu import help_text


DESIRED = {'menu': {'items': [{'type': 'send_message', 'name': '帮助', 'send_message': '帮助'}]}}


def test_apply_backs_up_before_write_and_checks_readback(tmp_path):
    backup = tmp_path / 'before.json'
    current = {'menu': {}, 'version': 1}
    actual = {**DESIRED, 'version': 2}

    def call(path, method='GET', payload=None):
        if method == 'PUT':
            assert json.loads(backup.read_text()) == current
            assert payload == DESIRED
            return {'version': 2}
        return current if client.call.call_count < 4 else actual

    client = Mock()
    client.call.side_effect = call
    assert apply_menu(client, DESIRED, backup) == actual
    assert client.call.call_count == 4


def test_existing_backup_prevents_write(tmp_path):
    backup = tmp_path / 'before.json'
    backup.write_text('preserve')
    client = Mock()
    with pytest.raises(FileExistsError):
        apply_menu(client, DESIRED, backup)
    assert backup.read_text() == 'preserve'
    client.call.assert_called_once_with('/v2/menu')


def test_concurrent_edit_prevents_write(tmp_path):
    client = Mock()
    client.call.side_effect = [{'menu': {}, 'version': 1}, {**DESIRED, 'version': 2}]
    with pytest.raises(MenuError, match='发生变化'):
        apply_menu(client, DESIRED, tmp_path / 'before.json')
    assert all(call.args == ('/v2/menu',) for call in client.call.call_args_list)


def test_restore_initially_empty_menu(tmp_path):
    client = Mock()
    current = {**DESIRED, 'version': 2}
    client.call.side_effect = [current, current, {'version': 3}, {'menu': {}, 'version': 3}]
    restored = apply_menu(client, {'menu': {}}, tmp_path / 'before-restore.json')
    assert restored['menu'] == {}
    assert client.call.call_args_list[2].args == ('/v2/menu', 'PUT', {'menu': {}})


def test_same_menu_does_not_write(tmp_path):
    client = Mock()
    client.call.return_value = {**DESIRED, 'version': 2}
    apply_menu(client, DESIRED, tmp_path / 'before.json')
    client.call.assert_called_once_with('/v2/menu')


def test_platform_generated_icons_are_ignored_but_command_changes_are_not():
    actual = json.loads(json.dumps(DESIRED))
    actual['menu']['items'][0]['icon'] = 'https://example.com/platform-icon.png'
    assert comparable_menu(actual) == comparable_menu(DESIRED)
    assert 'icon' in actual['menu']['items'][0]
    actual['menu']['items'][0]['send_message'] = '不同命令'
    assert comparable_menu(actual) != comparable_menu(DESIRED)


def test_mismatched_readback_is_not_reported_as_success(tmp_path):
    client = Mock()
    client.call.side_effect = [{'menu': {}}, {'menu': {}}, {'version': 2}, {'menu': {}}]
    with pytest.raises(MenuError, match='回读与目标不一致'):
        apply_menu(client, DESIRED, tmp_path / 'before.json')
    assert client.call.call_count == 4


def test_api_failure_does_not_retry_and_keeps_backup(tmp_path):
    client = Mock()
    client.call.side_effect = [{'menu': {}}, {'menu': {}}, MenuError('网络异常')]
    backup = tmp_path / 'before.json'
    with pytest.raises(MenuError):
        apply_menu(client, DESIRED, backup)
    assert json.loads(backup.read_text()) == {'menu': {}}
    assert client.call.call_count == 3


def test_menu_limits_and_existing_help_commands():
    path = Path(__file__).resolve().parents[1] / 'deploy/qq-custom-menu.json'
    menu = json.loads(path.read_text(encoding='utf-8'))['menu']
    width = lambda text: sum(1 if ord(char) < 128 else 2 for char in text)
    assert 1 <= len(menu['items']) <= 10
    history = next(item for item in menu['items'] if item['name'] == '战绩')
    assert [(item['name'], item['send_message']) for item in history['sub_menu_items']] == [
        ('本月历史', '历史'), ('胜率查询', '胜率查询'), ('首胜查询', '首胜查询')]
    assert next(item for item in menu['items'] if item['name'] == '帮助') == {
        'name': '帮助', 'type': 'send_message', 'send_message': '帮助'}
    # 底部菜单在实际客户端会直接发送；不能放入等待用户补参数的命令。
    no_argument_commands = {
        '每日一卡', '首胜查询', '历史', '胜率查询',
        '前排卡组信息', '卡价日报', '帮助',
    }
    for group in menu['items']:
        assert width(group['name']) <= 10
        if group['type'] == 'menu':
            assert 1 <= len(group['sub_menu_items']) <= 5
            children = group['sub_menu_items']
        else:
            children = [group]
        for item in children:
            assert width(item['name']) <= 14
            if item['type'] == 'send_message':
                command = item['send_message']
                assert command in no_argument_commands
                assert command == '帮助' or command in help_text()
            else:
                assert item['type'] == 'link'
                assert item['link'] == 'https://ygo.xyk.one/deck'

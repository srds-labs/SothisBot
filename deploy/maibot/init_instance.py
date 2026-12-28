"""在独立的 MaiBot 1.5.0 环境内初始化一个未启动的 Sothis 实例。"""

import argparse
import contextlib
from importlib.metadata import version
import io
import json
import os
from pathlib import Path
import secrets
import sys

import tomlkit


def configure_bot(config, token):
    # 麦麦原版聊天室用 int(qq_account) 取头像，非数字的桥接身份只放在 platforms。
    config['bot'].update(
        platform='sothis', qq_account='', platforms=['sothis:sothis'], nickname='Sothis',
    )
    config['personality'].update(
        personality='你是 Sothis，和朋友一起玩游戏王的 AI 群友。说话自然，能接梗，也知道什么时候该认真。',
        behavior_style='群里聊到你感兴趣的话题时可以自然接话。分清不同发言人，不把玩笑或别人的转述当成本人的偏好。',
        reply_style='默认用中文纯文本，闲聊一两句，不要每次都反问。分析时先讲结论，再简明解释依据。',
        multiple_reply_style=[], multiple_probability=0,
    )
    chat = config['chat']
    chat.update(enable_reply_at=False, max_context_size=30)
    # 1.5.0 中 0 会连 @ 也静默。是否真的允许发回 QQ 由 Sothis 审核。
    chat['reply_timing'].update(
        talk_value=0.001, inevitable_at_reply=True, mentioned_bot_reply=False,
        message_debounce_mode='off', private_reply_paused=True,
    )
    chat['reply_style'].update(
        group_quote_frequency='never',
        group_chat_prompt=(
            '只用本群的上下文和记忆回答当前提问者。不使用 Markdown、@ 提及或群指令。'
            '没有实时查卡、战绩查询或操作机器人的能力，不声称执行过这些操作。'
            '对卡片效果、价格、裁定不确定时请说明。'
        ),
    )
    config['maim_message'].update(
        enabled=True, auth_token=[token], enable_api_server=False, api_server_allowed_api_keys=[],
    )
    config['response_splitter']['enable'] = False
    config['response_post_process']['enable_response_post_process'] = False
    config['telemetry']['enable'] = False
    config['debug'].update(enable_console_input=False, save_maisaka_reasoning=False)
    config['log'].update(
        log_level='WARNING', console_log_level='WARNING', file_log_level='WARNING',
        memory_diagnostics_enabled=False, llm_request_snapshot_limit=1, maisaka_prompt_preview_limit=1,
    )
    config['mcp']['enable'] = False
    config['agent'].update(enabled=False, planner_enabled=False)
    config['capabilities'].update(files=False, planner_subagent=False)
    config['desktop_pet']['enabled'] = False
    config['voice']['enable_asr'] = False
    config['emoji'].update(steal_emoji=False, do_replace=False)
    config['plugin_runtime']['enabled'] = True  # 仅安装本项目的回复关联插件。
    config['plugin_runtime']['render']['enabled'] = False
    # 群间不共享黑话、表达或记忆。人物画像由麦麦依据各成员的发言独立提取。
    for name in ('expression', 'jargon'):
        config[name]['learning_list'] = [
            dict(platform='', item_id='', type='group', use=False, learn=False),
        ]
    config['expression']['expression_self_reflect'] = False
    memory = config['a_memorix']
    memory.update(global_memory_sharing_enabled=False, shared_memory_groups=[])
    memory['plugin']['enabled'] = True
    memory['person_profile']['enabled'] = True
    memory['image_memory']['enabled'] = False
    memory['integration'].update(
        heuristic_memory_cross_chat_enabled=False,
        enable_person_profile_injection=True,
        person_fact_writeback_enabled=True,
        chat_summary_writeback_enabled=True,
    )
    memory['embedding']['fallback'].update(enabled=True, allow_metadata_only_write=True)
    memory['embedding']['paragraph_vector_backfill']['enabled'] = False
    memory['retrieval']['sparse']['enabled'] = True
    memory['retrieval']['relation_vectorization'].update(enabled=False, backfill_enabled=False)


def configure_models(config, model_token):
    # 只有本机网关持有上游凭据，麦麦内所有文本任务都经同一份额度控制。
    config['api_providers'] = [
        dict(name='local', base_url='http://127.0.0.1:18812/v1', api_key=model_token,
             client_type='openai_responses', max_retry=1, timeout=40),
    ]
    config['models'] = [
        dict(name=name, model_identifier=name, model_type='llm', api_provider='local',
             visual=False, send_temperature=False, force_stream_mode=False)
        for name in ('sothis', 'sothis-mini')
    ]
    config['web'] = dict(services={})
    # 仅绑定模型路由，保留原生任务各自的输出长度。上下文压缩与规划共用 planner。
    for name, task in config['model_task_config'].items():
        if name in ('planner', 'replyer'):
            task['model_list'] = ['sothis']
        elif name in ('utils', 'memory', 'learner', 'fast_model'):
            task['model_list'] = ['sothis-mini']
        else:
            task['model_list'] = []


def initialize(root):
    if version('maibot') != '1.5.0':
        sys.exit('此脚本仅支持 MaiBot 1.5.0。')
    os.umask(0o077)
    if root.is_symlink() or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
        sys.exit('请指定新目录或专用空目录，拒绝覆盖已有实例。')
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    root = root.resolve()
    # 先独占配置目录，避免两个并行初始化过程分别写入不同的网关凭据。
    (root / 'config').mkdir()
    os.environ.pop('MAIBOT_SHARED_MODEL_CATALOG', None)
    os.environ['MAIBOT_INSTANCE_DIR'] = str(root)
    from src.cli.tool import main

    with contextlib.redirect_stdout(io.StringIO()):
        if main(['init', '-d', str(root)]) != 0:
            sys.exit('麦麦配置模板生成失败。')
    token = secrets.token_hex(32)
    model_token = secrets.token_hex(32)
    for name, configure, value in (
        ('bot', configure_bot, token), ('model', configure_models, model_token),
    ):
        path = root / 'config' / f'{name}_config.toml'
        config = tomlkit.parse(path.read_text(encoding='utf-8'))
        configure(config, value)
        path.write_text(tomlkit.dumps(config), encoding='utf-8')
    # 完全交由 Sothis 收发，禁止麦麦另外登录或处理 QQ 消息。
    for plugin in ('chinese_typo', 'qq_official_adapter', 'telegram_adapter', 'weixin_clawbot_adapter'):
        directory = root / 'config' / 'builtin_plugins' / plugin
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'config.toml').write_text('[plugin]\nenabled = false\n', encoding='utf-8')
    host = root / 'host'
    host.mkdir(exist_ok=True)
    (host / 'config.toml').write_text(
        tomlkit.dumps(dict(webui=dict(enabled=True, hosts=['127.0.0.1'], port=18811))), encoding='utf-8',
    )
    # 避免 WebUI 首次启动将临时口令输出到 systemd 日志。
    (host / 'webui.json').write_text(json.dumps(dict(
        access_token=secrets.token_urlsafe(36), token_source='configured', first_setup_completed=True,
    )), encoding='utf-8')
    from src.host.layout import open_workspace

    # 由麦麦自己注册实例及迁移模型目录，不启动服务或连接模型。
    bot, = open_workspace(root).registry.list_bots()
    with (root / 'gateway.json').open('x', encoding='utf-8') as output:
        json.dump(dict(bot_id=bot.bot_id, token=token, model_token=model_token), output)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('instance', type=Path)
    try:
        initialize(parser.parse_args().instance)
    except Exception as exc:
        # 不能把含敏感字段的配置校验异常或堆栈复制到日志。
        sys.exit(f'麦麦实例初始化失败（{type(exc).__name__}），请检查版本、目录与配置兼容性。')

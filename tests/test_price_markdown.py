"""报价 Markdown 的层次、币种、缺失数据与普通文字切换。"""
import asyncio

import pytest

from sothis_bot.features.cardrush.models import PriceSnapshot
from sothis_bot.qq_official.price_outputs import format_comparison, rarity_prompt
from sothis_bot.qq_official.output_templates import default, draft, present, upgrade_spec
from sothis_bot.qq_official.delivery import ReplyPager
from sothis_bot.qq_official.media import NamedFileBot
from test_history_markdown import transport
from test_qq_alias_choices import source, messages
from test_qq_preview import NOW


def prices():
    return [PriceSnapshot(i, 'card', 'ウルトラ', f'TEST-JP{i:03}', i * 1500, '2026-11-18')
            for i in range(1, 4)]


@pytest.mark.parametrize('kind',['c2c','group','group-no-at'])
def test_result_sends_markdown_with_all_versions_and_only_buyback_prices(kind):
    async def run():
        result=format_comparison('card', 'UR', prices())[0]
        assert result.mode=='markdown' and result.startswith('## card | UR\n\n### TEST-JP001')
        assert result.count('### TEST-JP')==3
        assert '集换' not in result and ' 元' not in result
        assert '- Cardrush 买取价：**1,500 円**' in result
        assert result.count('Cardrush 买取价') == 3
        assert '**3,000 円**' in result and '**4,500 円**' in result
        assert '添加别名' not in result
        client=transport()
        await ReplyPager(now=lambda:NOW).send(NamedFileBot(client),source(kind),result)
        payload=messages(client)[0].json
        assert payload['msg_type']==2 and payload['markdown']['content']==result
    asyncio.run(run())


def test_plain_text_defaults_have_no_markdown_and_custom_copy_is_not_stripped():
    spec=default('price.result');spec['mode']='text'
    with draft('price.result',spec):
        result=format_comparison('card','UR',prices())[0]
        assert result.startswith('【card | UR】\nTEST-JP001')
        assert '**' not in result and '###' not in result and '> ' not in result
        assert 'Cardrush 买取价：1,500 円' in result
    spec=default('price.cardrush');spec['template']='我的报价 **{value}**'
    with draft('price.cardrush',spec):
        assert present('price.cardrush',{'value':'12 円'},plain=True)=='我的报价 **12 円**'


def test_prompt_only_shows_title_and_preserves_manual_alias_hint():
    prompt=rarity_prompt('card',{'UR':prices()})
    assert prompt.startswith('## card') and prompt.mode=='markdown'
    assert '请选择罕贵度' not in prompt and '回复编号' not in prompt
    assert 'mqqapi://' in prompt
    old=default('price.heading');old['template']='【{name}｜{rarity}】\n'
    assert upgrade_spec('price.heading',old)['template']==default('price.heading')['template']


def test_default_upgrade_adds_new_version_fields_without_revealing_hidden_old_fields():
    old=default('price.heading');old.update(template='## {name}\n\n',visible=[])
    result=upgrade_spec('price.heading',old)
    assert result['visible']==['rarity']
    assert result['template']=='## {name} | {rarity}\n\n'
    custom=default('price.version');custom.update(template='我的版本 {version}',visible=['version'])
    assert upgrade_spec('price.version',custom)==custom


@pytest.mark.parametrize('status',[400,403])
def test_failed_long_quote_retries_whole_content_and_curve_button(status, capsys):
    import json
    from unittest.mock import Mock
    from nonebot.adapters.qq.exception import ActionFailed
    from nonebot.drivers import Response
    from sothis_bot.qq_official.prices import PriceQuote
    from sothis_bot.qq_official.price_history import HistoryButtons
    from sothis_bot.qq_official.delivery import context
    async def run():
        pages=format_comparison('card','UR',prices()*30)
        assert len(pages)==1 and len(pages[0])>2800 and pages[0].count('## card | UR')==1
        quote=PriceQuote(pages[0],'markdown','card',prices()*30)
        client=transport()
        client._request.side_effect=[ActionFailed(Response(status,content=json.dumps({'code':304003,'message':'rejected'}))),
                                     {'id':'notice','timestamp':NOW.isoformat()},
                                     {'id':'retried','timestamp':NOW.isoformat()}]
        bot=NamedFileBot(client);event=source('c2c');pager=ReplyPager(now=lambda:NOW)
        keyboard=HistoryButtons(Mock(),None).quote_keyboard(bot,event,quote)
        await pager.send(bot,event,quote,keyboard=keyboard)
        sent=messages(client)
        assert len(sent)==1 and sent[0].json['markdown']['content']==quote
        assert sent[0].json['keyboard']['content']['rows'][0]['buttons'][0]['render_data']['label']=='卡价曲线'
        pending=pager.pending[context(bot,event)]
        assert pending.offset==0 and pending.text==quote and pending.keyboard==keyboard
        retry=source('c2c');retry.id='retry'
        await pager.send(bot,retry)
        assert messages(client)[-1].json['markdown']==sent[0].json['markdown']
        assert messages(client)[-1].json['keyboard']==sent[0].json['keyboard']
        assert not pager.pending
    asyncio.run(run())
    diagnostics = capsys.readouterr().out
    assert 'reply_send_failed' in diagnostics and '304003' in diagnostics

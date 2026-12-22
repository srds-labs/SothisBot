import asyncio
from unittest.mock import AsyncMock, Mock

from PIL import Image
import pytest

from sothis_bot.features.price_screenshots.images import png_bytes
from sothis_bot.qq_official.card_actions import CardActions
from sothis_bot.qq_official.screenshot_quote import ScreenshotQuote


def test_quote_rejects_uncropped_page():
    with pytest.raises(ValueError, match='crop size'):
        ScreenshotQuote(png_bytes(Image.new('RGB', (1264, 2780))))


def test_quote_sent_as_exact_original_png_without_price_history_buttons():
    data = png_bytes(Image.new('RGB', (1264, 2125), (250, 240, 140)))
    quote = ScreenshotQuote(data)
    history = Mock()
    pager = Mock(send=AsyncMock())
    asyncio.run(CardActions(None, price_history=history).send_price(Mock(), Mock(), quote, pager))
    history.quote_keyboard.assert_not_called()
    preview = pager.send.call_args.kwargs['preview']
    assert len(preview) == 1
    assert preview[0].type == 'file_image'
    assert preview[0].data['content'] == data


def test_ordinary_price_response_keeps_existing_delivery():
    pager = Mock(send=AsyncMock())
    history = Mock()
    asyncio.run(CardActions(None, price_history=history).send_price(Mock(), Mock(), 'normal result', pager))
    assert 'preview' not in pager.send.call_args.kwargs
    assert pager.send.call_args.kwargs['keyboard'] == history.quote_keyboard.return_value

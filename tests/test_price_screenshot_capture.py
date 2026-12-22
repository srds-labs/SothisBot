"""Synthetic screenshots only; no production accounts or device calls in tests."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image
import pytest

from scripts.jihuanshe_screenshot.capture import ANCHORS, capture_reviewed_page, validate_quote
from scripts.jihuanshe_screenshot.phone import Phone
from sothis_bot.features.price_screenshots.images import Crop, crop_quote, png_bytes, read_png


def quote_frame():
    image = Image.new('RGB', (1264, 2780), 'white')
    for name, position in (('market-label', (60, 316)), ('condition-label', (75, 1397)),
                           ('buy-label', (904, 2503))):
        with Image.open(ANCHORS / (name + '.png')) as reference:
            image.paste(reference, position)
    # Price/chart pixels must be preserved, never synthesized or retyped.
    image.paste((237, 39, 41), (240, 322, 300, 350))
    image.paste((255, 242, 150), (160, 450, 1100, 620))
    return image


def test_crop_preserves_every_pixel_and_excludes_both_bars():
    image = quote_frame()
    result = read_png(crop_quote(png_bytes(image)))
    assert result.size == (1264, 2125)
    assert result.tobytes() == image.crop((0, 285, 1264, 2410)).tobytes()


@pytest.mark.parametrize('data', [b'', b'not a PNG', b'x' * 8_000_001], ids=['empty', 'invalid', 'oversize'])
def test_reject_bad_images(data):
    with pytest.raises((ValueError, OSError)):
        crop_quote(data)


def test_reject_changed_display_and_crop():
    with pytest.raises(ValueError, match='display size'):
        crop_quote(png_bytes(Image.new('RGB', (1080, 2400))))
    with pytest.raises(ValueError):
        Crop(top=300, bottom=200)
    with pytest.raises(ValueError):
        Crop(top=True)


def test_layout_requires_all_three_markers_and_selected_condition():
    image = quote_frame()
    validate_quote(png_bytes(image))
    for rectangle in ((60, 316, 175, 355), (75, 1397, 224, 1440), (904, 2503, 1119, 2551)):
        changed = image.copy()
        changed.paste('white', rectangle)
        with pytest.raises(ValueError, match='layout'):
            validate_quote(png_bytes(changed))


def test_capture_does_not_send_another_app_or_reuse_an_old_quote():
    phone = Mock()
    phone.foreground.side_effect = [False]
    with pytest.raises(RuntimeError, match='foreground'):
        capture_reviewed_page(phone)
    phone.execute.assert_not_called()
    phone.foreground.side_effect = [True, False]
    phone.execute.return_value = png_bytes(quote_frame())
    with pytest.raises(RuntimeError, match='changed'):
        capture_reviewed_page(phone)


def test_capture_succeeds_without_price_extraction():
    phone = Mock()
    phone.foreground.return_value = True
    phone.execute.return_value = png_bytes(quote_frame())
    assert read_png(capture_reviewed_page(phone)).size == (1264, 2125)
    phone.execute.assert_called_once_with('screenshot')


@pytest.mark.parametrize('operation,args', [('digit', ('1;id',)), ('tap', ('1264', '1')),
                                          ('swipe', ('1', '2', '3', '4', '1')),
                                          ('shell', ('id',)), ('digit', ('１２',))])
def test_transport_rejects_unapproved_operations(operation, args):
    with patch('subprocess.run') as run:
        with pytest.raises(ValueError):
            Phone(serial='synthetic').execute(operation, *args)
        run.assert_not_called()


def test_adb_and_ssh_use_display_zero_and_dedicated_alias():
    with patch('subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=b'ok')) as run:
        Phone(serial='synthetic').execute('tap', 2, 3)
        assert run.call_args.args[0] == ['adb', '-s', 'synthetic', 'shell', 'input', '-d', '0', 'tap', '2', '3']
        Phone(ssh_config='synthetic.conf').execute('digit', '8')
        assert run.call_args.args[0][-2:] == ['jhs-screenshot-phone', 'digit 8']


def test_transport_failure_does_not_retry():
    with patch('subprocess.run', return_value=SimpleNamespace(returncode=1, stdout=b'')) as run:
        with pytest.raises(RuntimeError):
            Phone(serial='synthetic').execute('screenshot')
        assert run.call_count == 1

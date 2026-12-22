"""Capture an operator-reviewed quote page; this is not a search navigator."""
import argparse
from pathlib import Path

from PIL import Image, ImageChops, ImageStat

from sothis_bot.features.price_screenshots.images import Crop, crop_quote, read_png
from .phone import Phone


ANCHORS = Path(__file__).with_name('anchors')


def validate_quote(data: bytes):
    """Check fixed UI labels, not price text. An unknown layout fails closed."""
    image = read_png(data).convert('RGB')
    if image.size != (1264, 2780):
        raise ValueError('phone display size changed; recalibration required')
    for name, position in (
        ('market-label', (60, 316)),
        ('condition-label', (75, 1397)),
        ('buy-label', (904, 2503)),
    ):
        with Image.open(ANCHORS / (name + '.png')) as reference:
            x, y = position
            sample = image.crop((x, y, x + reference.width, y + reference.height))
            difference = ImageChops.difference(sample, reference.convert('RGB'))
            if max(ImageStat.Stat(difference).mean) > 3:
                raise ValueError('quote layout not verified; no image sent')


def capture_reviewed_page(phone: Phone, *, crop: Crop = Crop()) -> bytes:
    # This verifies page layout only, not the requested card/version identity.
    # The eventual navigator must verify that identity before calling this.
    if not phone.foreground():
        raise RuntimeError('WeChat mini program is not in the foreground')
    data = phone.execute('screenshot')
    if not phone.foreground():
        raise RuntimeError('phone foreground changed during capture')
    validate_quote(data)
    return crop_quote(data, crop)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    transport = parser.add_mutually_exclusive_group(required=True)
    transport.add_argument('--serial')
    transport.add_argument('--ssh-config')
    parser.add_argument('--adb', default='adb')
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    phone = Phone(adb=args.adb, serial=args.serial, ssh_config=args.ssh_config)
    data = capture_reviewed_page(phone)
    # Do not overwrite an earlier quote or substitute it for a failed capture.
    with args.out.open('xb') as stream:
        stream.write(data)
    print('Saved verified page crop:', args.out)


if __name__ == '__main__':
    main()

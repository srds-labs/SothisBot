"""Lossless crops of a verified result page. Never redraw market data."""
from dataclasses import dataclass
from io import BytesIO

from PIL import Image


MAX_IMAGE_BYTES = 8_000_000


@dataclass(frozen=True)
class Crop:
    width: int = 1264
    height: int = 2780
    top: int = 285
    bottom: int = 2410

    def __post_init__(self):
        if (any(type(v) is not int for v in (self.width, self.height, self.top, self.bottom))
                or not 0 < self.width <= 4096 or not 0 < self.height <= 8192
                or not 0 <= self.top < self.bottom <= self.height):
            raise ValueError('invalid screenshot crop')


def read_png(data: bytes) -> Image.Image:
    if not isinstance(data, bytes) or not 0 < len(data) <= MAX_IMAGE_BYTES:
        raise ValueError('invalid screenshot size')
    with Image.open(BytesIO(data)) as image:
        if (image.format != 'PNG' or image.width > 4096 or image.height > 8192
                or image.width * image.height > 16_000_000):
            raise ValueError('invalid screenshot format')
        image.load()
        return image.copy()


def png_bytes(image: Image.Image) -> bytes:
    stream = BytesIO()
    image.save(stream, format='PNG')
    data = stream.getvalue()
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError('screenshot too large')
    return data


def crop_quote(data: bytes, crop: Crop = Crop()) -> bytes:
    image = read_png(data)
    if image.size != (crop.width, crop.height):
        raise ValueError('phone display size changed; recalibration required')
    return png_bytes(image.crop((0, crop.top, crop.width, crop.bottom)))

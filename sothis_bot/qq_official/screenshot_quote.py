"""A screenshot result delivered as the original PNG, without price transcription."""
from sothis_bot.features.price_screenshots.images import read_png
from .output_templates import Output


class ScreenshotQuote(Output):
    def __new__(cls, png: bytes):
        image = read_png(png)
        if image.size != (1264, 2125):
            raise ValueError('unexpected quote crop size')
        value = super().__new__(cls, '查价截图', 'price.result', 'text')
        value.png = png
        return value

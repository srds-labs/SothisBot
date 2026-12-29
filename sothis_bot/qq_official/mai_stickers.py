"""按麦麦选择的情绪绘制本地猫猫表情，不渲染任意外部文字或文件。"""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont


_MOODS = (
    ('困|睡|累|晚安', '困了'),
    ('委屈|难过|哭|呜|伤心|泪|悲', '呜呜'),
    ('害羞|脸红|捂脸|心动|喜欢|爱心', '诶嘿'),
    ('震惊|惊讶|惊吓|吓|惊呆', '啊？'),
    ('无语|无奈|尴尬|汗|自嘲|沉默|叹气', '……'),
    ('吃瓜|看戏|围观|期待|偷看', '然后呢'),
    ('生气|愤怒|气愤|恼|炸毛', '气鼓鼓'),
    ('疑|问|困惑|不解|懵|歪头', '啥呀'),
    ('赞|支持|同意|点头|好耶|收到|认可|厉害', '好耶'),
    ('笑|乐|开心|快乐|高兴|兴奋|愉快|得意', '哈哈哈'),
)


def local_mood(hint):
    hint = hint.strip().removesuffix('的')
    return not hint or hint == '探头' or any(re.fullmatch(pattern, hint) for pattern, _ in _MOODS)


def sticker(hint):
    return _draw(next((word for pattern, word in _MOODS if re.search(pattern, hint)), '探头'))


@lru_cache(maxsize=12)
def _draw(word):
    ink, fur, pink = '#392839', '#fff5dc', '#ff998d'
    image = Image.new('RGBA', (640, 640))
    d = ImageDraw.Draw(image)
    # 耳朵、奶油色猫脸和橘色斑纹
    for x, sign in ((118, 1), (522, -1)):
        ear = [(x-33*sign, 266), (x-8*sign, 70), (x+157*sign, 165)]
        d.polygon(ear, fur)
        d.line(ear, ink, 19, joint='curve')
        d.polygon([(x, 216), (x+6*sign, 120), (x+95*sign, 176)], pink)
    d.ellipse((60, 114, 580, 538), fur, ink, 18)
    d.pieslice((78, 132, 562, 520), 240, 300, '#ffb25c')
    for x in (300, 340):
        d.rounded_rectangle((x-8, 139, x+8, 196), 8, '#ef8741')
    for x, sign in ((201, 1), (439, -1)):
        d.ellipse((x-55-29*sign, 340, x+55-29*sign, 388), '#ffb4a2')
        for y in (342, 373):
            d.line((x-107*sign, y, x-170*sign, y+(-10 if y == 342 else 16)), ink, 11)
        if word in ('哈哈哈', '诶嘿', '好耶'):
            d.line([(x-44, 308), (x, 268), (x+44, 308)], ink, 18, joint='curve')
        elif word in ('困了', '……'):
            d.line((x-44, 297, x+44, 297), ink, 15)
        else:
            r = 56 if word in ('呜呜', '啊？', '然后呢') else 36
            d.ellipse((x-r, 293-r, x+r, 293+r), ink)
            d.ellipse((x-r+13, 303-r, x-r+36, 326-r), 'white')
        if word == '呜呜':
            d.rounded_rectangle((x-22, 331, x+22, 430), 18, '#70d7ff')
        if word == '气鼓鼓':
            d.line((x-56*sign, 211, x+38*sign, 257), ink, 17)
        if word in ('探头', '然后呢', '诶嘿'):
            d.ellipse((x-64, 398, x+64, 510), fur, ink, 13)
    if word in ('哈哈哈', '好耶', '啊？'):
        w = 32 if word == '啊？' else 64
        d.ellipse((320-w, 340, 320+w, 442), pink, ink, 13)
    else:
        for left in (258, 320):
            d.arc((left, 311, left+63, 369), 0, 180, ink, 12)
    font = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / 'resources/NotoSansCJKsc-Medium.ttf'), 108)
    if word in ('困了', '啥呀', '啊？', '……'):
        label = {'困了': 'zZ', '啥呀': '?', '啊？': '!', '……': '…'}[word]
        d.text((528, 90), label, '#ff6641', font, anchor='mm', stroke_width=8, stroke_fill=ink)
    d.text((320, 541), word, ink, font, anchor='mm', stroke_width=18, stroke_fill='white')
    d.text((320, 541), word, ink, font, anchor='mm', stroke_width=4, stroke_fill=ink)
    out = BytesIO()
    image.resize((320, 320), Image.Resampling.LANCZOS).save(out, 'PNG')
    return out.getvalue()

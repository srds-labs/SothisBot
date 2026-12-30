"""官方 QQ 的帮助内容与图片，不读取配置、身份或业务数据。"""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import unicodedata


HELP_ALIASES = frozenset({
    "帮助", "菜单", "功能", "功能列表", "功能菜单", "使用帮助", "使用说明",
    "指令", "指令列表", "命令", "命令列表", "help", "menu", "commands",
})


def normalize_help_command(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).strip().casefold()
    if text in {"--help", "-h"}:
        return "help"
    if text.startswith(("/", "!", "#")):
        text = text[1:].strip()
    return text


def is_help_request(text: str) -> bool:
    """只匹配整条帮助指令，避免聊天、链接和其他命令中的帮助字样误触发。"""
    return normalize_help_command(text) in HELP_ALIASES


def sections():
    return (
        ("卡片百科", "每日一卡：同一用户当天各处相同", (
            "效果 / 卡图 / 卡密 <卡名或卡号>",
            "查询别名 <卡名> · 添加别名 <卡名> <别名>",
            "删除别名 <卡名> <别名> · 每日一卡",
            "共界计算 <卡名> · 裁定查询 <问题>",
        )),
        ("卡价行情", "查报价 · 看走势 · 读日报", (
            "卡价 <卡名> [罕贵度] [卡包编号]",
            "卡价曲线 <卡名> · 卡价日报",
            "按商品版本查看历史价格",
            "Cardrush 买取价（日元）",
        )),
        ("MyCard 战绩", "本月历史 · 胜率查询 · 首胜查询", (
            "绑定 <用户名> · 查询绑定",
            "历史 [用户名] · 11月历史 [用户名]",
            "胜率查询 / 胜率统计 [用户名] → 胜率与场次",
            "首胜查询 [用户名]",
        )),
        ("卡组工具", "分享构筑 · 导出卡表", (
            "卡组图片 <分享链接>",
            "卡组PDF <分享链接>",
            "卡表 → 打开网页生成器",
            "前排卡组信息",
        )),
        ("对局订阅", "关注玩家 · 接收开局提醒", (
            "订阅 <用户名> · 退订 <用户名>",
            "订阅状态",
            "开启通知 / 关闭通知 · 通知状态",
            "订阅和通知设置请在私聊中使用",
        )),
        ("日常工具", "视频解析 · 音频提取 · 翻译", (
            "视频链接 / BV 号 / 卡片 → 自动压缩视频",
            "群里发 .yrp → 整局 1.5 倍速视频，不含聊天",
            "bm <BV号> [分集] → 提取长语音",
            "翻译 / 日译中 / 中译日 / 中译中 <内容>",
        )),
    )


def notes():
    return (
        "尖括号内容需替换；方括号参数可省略；斜线分隔的是不同命令。",
        "示例：效果 青眼白龙    /    卡价 增殖的G    /    绑定 你的用户名",
    )


def help_text() -> str:
    blocks = ["Sothis Bot · 功能指南"]
    for title, subtitle, commands in sections():
        blocks.append(f"【{title}】{subtitle}\n" + "\n".join(commands))
    return "\n\n".join(blocks) + "\n\n" + "\n".join(notes())


@lru_cache(maxsize=3)
def render_help_image(*, chat=False) -> bytes:
    """仅在已开通的群展示对应版本的聊天命令。"""
    from PIL import Image, ImageDraw, ImageFont

    font_path = Path(__file__).resolve().parents[1] / "resources/NotoSansCJKsc-Medium.ttf"
    fonts = {size: ImageFont.truetype(str(font_path), size) for size in (20, 23, 24, 30, 32, 56)}
    extra = 156 if chat else 0
    canvas = Image.new("RGB", (1200, 1282 + extra), "#edf2f7")
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle((24, 24, 1176, 230), radius=30, fill="#15263e")
    draw.text((60, 48), "SOTHIS BOT", font=fonts[20], fill="#99cbdc")
    draw.text((56, 78), "你的游戏王助手", font=fonts[56], fill="white")
    draw.text((60, 165), "查卡 · 查价 · 战绩 · 卡组 · 订阅 · 日常工具", font=fonts[24], fill="#d2deeb")
    badge = "官方 QQ"
    draw.rounded_rectangle((990, 54, 1136, 102), radius=16, fill="#28435c")
    draw.text((1010, 61), badge, font=fonts[24], fill="#dceff6")
    accents = ("#237e8e", "#ab672b", "#5369b4", "#477b56", "#936397", "#3778ac")
    for index, (title, subtitle, commands) in enumerate(sections()):
        x, y = 24 + (index % 2) * 588, 250 + (index // 2) * 280
        draw.rounded_rectangle((x, y + 4, x + 564, y + 264), radius=22, fill="#dfe6ef")
        draw.rounded_rectangle((x, y, x + 564, y + 260), radius=22, fill="white")
        draw.rounded_rectangle((x + 22, y + 23, x + 72, y + 68), radius=12, fill=accents[index])
        draw.text((x + 31, y + 27), f"{index + 1:02}", font=fonts[24], fill="white")
        draw.text((x + 87, y + 19), title, font=fonts[32], fill="#182f48")
        draw.text((x + 24, y + 77), subtitle, font=fonts[20], fill=accents[index])
        for row, command in enumerate(commands):
            # 根据实际宽度缩小字号，长中文命令不能越出卡片。
            font = fonts[23] if draw.textlength(command, font=fonts[23]) <= 516 else fonts[20]
            draw.text((x + 24, y + 116 + row * 32), command, font=font, fill="#36485c")
    if chat:
        draw.rounded_rectangle((24, 1090, 1176, 1230), radius=22, fill="white")
        draw.text((48, 1104), "和 Sothis 聊天", font=fonts[30], fill="#182f48")
        if chat == 'maimai':
            draw.text((48, 1150), "@Sothis <消息>    ·    @Sothis 麦麦状态    ·    @Sothis 聊天额度", font=fonts[23], fill="#36485c")
            draw.text((48, 1186), "回复 Sothis 接着聊，引用图片说「再发一遍」。@Sothis 搜图 芙莉莲、发个熊猫头表情包。", font=fonts[23], fill="#36485c")
        else:
            draw.text((48, 1150), "@Sothis <消息>    ·    @Sothis 深度分析 <问题>    ·    @Sothis 轻聊 <消息>", font=fonts[23], fill="#36485c")
            draw.text((48, 1186), "@Sothis 清空对话    ·    @Sothis 聊天额度", font=fonts[23], fill="#36485c")
    draw.text((40, 1102 + extra), "从一句指令开始", font=fonts[30], fill="#182f48")
    for index, note in enumerate(notes()):
        draw.text((40, 1153 + index * 32 + extra), note, font=fonts[20], fill="#506177")
    draw.text((40, 1237 + extra), "帮助 / 菜单 / help / menu", font=fonts[20], fill="#237e8e")
    draw.text((1005, 1237 + extra), "SRDS Labs", font=fonts[20], fill="#718198")
    buffer = BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()

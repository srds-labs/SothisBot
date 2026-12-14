"""MyCard 积分与胜率走势，使用独立画布避免影响其他统计图。"""
from io import BytesIO
from pathlib import Path

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties
from matplotlib.lines import Line2D
from matplotlib.patches import Polygon
from matplotlib.ticker import MaxNLocator, PercentFormatter, ScalarFormatter


_FONT = FontProperties(fname=str(
    Path(__file__).resolve().parents[1] / 'resources' / 'NotoSansCJKsc-Medium.ttf'))
_BLUE, _INK, _MUTED = '#2563eb', '#182235', '#8591a4'
_MIN_MONTH_GAMES = 10


def _canvas(title, subtitle, value, detail, *, left=.085, height=450):
    # 默认 16:9；胜负记录需要多行时增加高度，保持图头距顶端的距离。
    figure = Figure(figsize=(5, height / 160), dpi=160, facecolor='white')
    FigureCanvasAgg(figure)

    def text(x, y, value, size, color, **kwargs):
        figure.text(x, 1 - (1 - y) * 450 / height, value,
                    fontproperties=_FONT, fontsize=size, color=color, **kwargs)

    # 图片接在 QQ 原生正文下方：图头贴近图片边缘，不跟随坐标轴向内缩进。
    # 用顶端对齐保持不同字号的标题与分数平齐，并减少正文到图头的额外空白。
    text(.0125, .985, title, 16, _INK, va='top')
    text(.0125, .875, subtitle, 9, _MUTED, va='top')
    text(.9875, .985, value, 19, _INK, ha='right', va='top')
    text(.9875, .875, detail, 9, _BLUE, ha='right', va='top')

    axes = figure.add_axes([left, .09, .9875 - left, .67], facecolor='white')
    axes.tick_params(axis='both', labelsize=9, colors=_MUTED, length=0, pad=6)
    axes.grid(axis='y', color='#eaf0f7', linewidth=.8, zorder=0)
    for spine in axes.spines.values():
        spine.set_visible(False)
    return axes


def _trend(axes, scores, start=0):
    bottom, top = axes.get_ylim()
    last = start + len(scores) - 1
    x = list(range(start, last + 1))
    if len(scores) > 1:
        rgb = to_rgba(_BLUE)[:3]
        gradient = [[(*rgb, .01 + .21 * i / 255)] for i in range(256)]
        image = axes.imshow(gradient, extent=[start, last, bottom, top],
                            origin='lower', aspect='auto', zorder=1)
        area = Polygon([(start, bottom), *zip(x, scores), (last, bottom)],
                       closed=True, transform=axes.transData)
        image.set_clip_path(area)
    axes.plot(x, scores, color=_BLUE, linewidth=2.2, solid_capstyle='round',
              solid_joinstyle='round', zorder=3)


def _mark_pt_peak(axes, scores, peak):
    last = len(scores) - 1
    axes.scatter([peak], [scores[peak]], s=58, color=_BLUE,
                 edgecolor='white', linewidth=1.5, zorder=5)
    # 端点峰值向图内对齐；起点恰为最高点时只标一次，避免数字重叠。
    alignment = 'left' if peak <= last * .25 else 'right' if peak >= last * .75 else 'center'
    axes.annotate(f'最高 {scores[peak]:.2f}', (peak, scores[peak]), xytext=(0, 10),
                  textcoords='offset points', ha=alignment if last else 'center', va='bottom',
                  fontproperties=_FONT, fontsize=10, color=_BLUE,
                  bbox={'boxstyle': 'round,pad=.25', 'fc': '#eff6ff', 'ec': 'none'}, zorder=6)


def _png(axes):
    buffer = BytesIO()
    axes.figure.savefig(buffer, format='png', facecolor='white')
    return buffer.getvalue()


def draw_history_chart(scores, year, month):
    """保留每场真实折线，以浅色蓝主题输出 PNG；无数据时不生成图。"""
    if not scores:
        return b''
    last = len(scores) - 1
    axes = _canvas('PT走势', f'{year} 年 {month} 月 · {last} 场',
                   f'{scores[-1]:.2f}', f'较月初 {scores[-1] - scores[0]:+.2f}')
    span = max(max(scores) - min(scores), 20)
    bottom, top = min(scores) - span * .12, max(scores) + span * .22
    padding = max(last * .025, .15)
    axes.set_xlim(-padding, last + padding)
    axes.set_ylim(bottom, top)
    axes.yaxis.set_major_locator(MaxNLocator(nbins=4))
    formatter = ScalarFormatter(useOffset=False)
    formatter.set_scientific(False)
    axes.yaxis.set_major_formatter(formatter)
    ticks = MaxNLocator(nbins=4, integer=True).tick_values(0, max(last, 1))
    # 最后一场始终可读，且不与相邻的自动刻度挤在一起。
    ticks = [tick for tick in ticks if 0 <= tick < last and last - tick >= max(last * .12, 1)]
    axes.set_xticks(sorted(set([0, *ticks, last])))
    endpoints = [0, last] if last else [0]
    axes.scatter(endpoints, [scores[i] for i in endpoints],
                 s=[22, 52] if last else [52], color=_BLUE, edgecolor='white', linewidth=1.5, zorder=4)
    peak = max(range(len(scores)), key=scores.__getitem__)
    _trend(axes, scores)
    _mark_pt_peak(axes, scores, peak)
    if peak != 0:
        near_start = peak <= last * .35 and scores[peak] - scores[0] < span * .3
        axes.annotate(f'{scores[0]:.2f}', (0, scores[0]), xytext=(2, -15 if near_start else 9),
                      textcoords='offset points', fontsize=9, color=_MUTED)
    return _png(axes)


def _short_months(axes, months, rates, games, short, height):
    """标签尽量对齐空档，相邻月份至少留出一个标签宽度，超过四个时换行。"""
    same_year = months[0][:4] == months[-1][:4]
    columns = min(4, len(short))
    for n, i in enumerate(short):
        row, col = divmod(n, columns)
        x = (col + .5) / columns
        if len(short) <= 4 and len(short) < len(months):
            target = axes.transData.transform((i, 0))[0] / axes.figure.bbox.width
            left = .125 if col == 0 else previous + .25
            x = min(.875 - .25 * (columns - col - 1), max(left, target))
            previous = x
        month = f'{int(months[i][-2:])} 月' if same_year else months[i][2:].replace('-', '/')
        # rates 是未截断的月胜率，场次不足 10 时可还原到整数胜场。
        wins = round(rates[i] * games[i] / 100)
        axes.figure.text(x, 1 - (110 + row * 46) / height,
                         f'{month} · {wins} 胜 {games[i] - wins} 负',
                         ha='center', va='center', fontsize=9, fontproperties=_FONT, color='#536780',
                         bbox={'boxstyle': 'round,pad=.3', 'fc': '#edf1f7', 'ec': 'none'})


def draw_winrate_chart(months, rates, overall_rate, games):
    """不足 10 场的月份只列胜负；总胜率、总场次和月份数仍包含全部有效对局。"""
    if not rates:
        return b''
    last = len(rates) - 1
    short = [i for i, count in enumerate(games) if count < _MIN_MONTH_GAMES]
    plotted = [i for i, count in enumerate(games) if count >= _MIN_MONTH_GAMES]
    rows = (len(short) + 3) // 4
    height = 450 + max(0, rows - 1) * 46 if plotted else 104 + rows * 46
    axes = _canvas('胜率走势', f'{len(rates)} 个月 · {sum(games):,} 场',
                   f'{overall_rate:.2f}%', '总胜率', left=.105, height=height)
    padding = max(last * .045, .15)
    axes.set_xlim(-padding, last + padding)
    if short:
        _short_months(axes, months, rates, games, short, height)
        if not plotted:
            axes.set_visible(False)
            return _png(axes)
        axes.set_position([.105, 40 / height, .8825, 280 / height])
        for i in short:
            axes.axvspan(i - .37, i + .37, facecolor='#f3f6fa', zorder=0)

    # 总胜率可能落在达标月份的范围外，确保基准线始终可见。
    visible = [rates[i] for i in plotted]
    low, high = min(min(visible), overall_rate), max(max(visible), overall_rate)
    span = max(high - low, 20)
    base = max(0, min(100 - span, (low + high - span) / 2))
    bottom, top = base - span * .12, base + span * 1.12
    ticks = MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10], integer=True).tick_values(base, base + span)
    axes.set_yticks([tick for tick in ticks if 0 <= tick <= 100])
    axes.set_ylim(bottom, top)
    axes.yaxis.set_major_formatter(PercentFormatter(decimals=0))
    # 横轴保留不足 10 场月份的位置，长历史只抽稀文字。
    intervals = min(last, 4)
    ticks = [round(i * last / intervals) for i in range(intervals + 1)] if last else [0]
    labels = [month[2:].replace('-', '/') for month in months]
    axes.set_xticks(ticks, [labels[i] for i in ticks])
    baseline = dict(color='#7999c9', linewidth=1.2, linestyle=(0, (4, 3)))
    y = 1 - 66 / height
    axes.figure.add_artist(Line2D([.845, .9], [y, y], transform=axes.figure.transFigure, **baseline))
    axes.axhline(overall_rate, zorder=2, **baseline)
    # 每段单独绘制，折线和渐变填充都不跨过未达标的月份。
    start = 0
    for end in [*short, len(rates)]:
        if end > start:
            _trend(axes, rates[start:end], start)
        start = end + 1
    # 面积随场次增加而趋缓，避免极大样本盖住折线。多年记录按点间距缩小圆点。
    scale = min(1, 24 / len(rates))
    sizes = [(16 + 110 * (games[i] - 1) / (games[i] + 100)) * scale ** 2 for i in plotted]
    axes.scatter(plotted, visible, s=sizes, color=_BLUE,
                 edgecolor='white', linewidth=scale, zorder=4)
    return _png(axes)

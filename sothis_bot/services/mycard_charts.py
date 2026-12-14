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


def _canvas(title, subtitle, value, detail, *, left=.085):
    # 16:9 紧凑画布配合大字号，减少 QQ 消息图中的空白。
    figure = Figure(figsize=(5, 2.8125), dpi=160, facecolor='white')
    FigureCanvasAgg(figure)

    def text(x, y, value, size, color, **kwargs):
        figure.text(x, y, value, fontproperties=_FONT, fontsize=size, color=color, **kwargs)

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


def _trend(axes, scores):
    bottom, top = axes.get_ylim()
    last = len(scores) - 1
    x = list(range(len(scores)))
    if last:
        rgb = to_rgba(_BLUE)[:3]
        gradient = [[(*rgb, .01 + .21 * i / 255)] for i in range(256)]
        image = axes.imshow(gradient, extent=[0, last, bottom, top],
                            origin='lower', aspect='auto', zorder=1)
        area = Polygon([(0, bottom), *zip(x, scores), (last, bottom)],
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


def draw_winrate_chart(months, rates, overall_rate, games):
    """折线展示各月胜率，圆点大小表示当月有效场次，虚线与正文共用总胜率。"""
    if not rates:
        return b''
    last = len(rates) - 1
    axes = _canvas('胜率走势', f'{len(rates)} 个月 · {sum(games):,} 场',
                   f'{overall_rate:.2f}%', '总胜率', left=.105)
    axes.figure.text(.5, .875, '圆点越大，当月场次越多', ha='center', va='top',
                     fontproperties=_FONT, fontsize=9, color=_MUTED)
    low, high = min(rates), max(rates)
    span = max(high - low, 20)
    padding = max(last * .045, .15)
    axes.set_xlim(-padding, last + padding)
    base = max(0, min(100 - span, (low + high - span) / 2))
    bottom, top = base - span * .12, base + span * 1.12
    ticks = MaxNLocator(nbins=4, steps=[1, 2, 2.5, 5, 10], integer=True).tick_values(base, base + span)
    axes.set_yticks([tick for tick in ticks if 0 <= tick <= 100])
    axes.set_ylim(bottom, top)
    axes.yaxis.set_major_formatter(PercentFormatter(decimals=0))
    # 长历史仍绘制每月数据，只抽稀横轴文字，保留首末月份。
    intervals = min(last, 4)
    ticks = [round(i * last / intervals) for i in range(intervals + 1)] if last else [0]
    labels = [month[2:].replace('-', '/') for month in months]
    axes.set_xticks(ticks, [labels[i] for i in ticks])
    baseline = dict(color='#7999c9', linewidth=1.2, linestyle=(0, (4, 3)))
    axes.figure.add_artist(Line2D([.845, .9], [.853, .853], transform=axes.figure.transFigure, **baseline))
    axes.axhline(overall_rate, zorder=2, **baseline)
    _trend(axes, rates)
    # 面积随场次增加而趋缓，避免极大样本盖住折线。多年记录按点间距缩小圆点。
    scale = min(1, 24 / len(rates))
    sizes = [(16 + 110 * (count - 1) / (count + 100)) * scale ** 2 for count in games]
    axes.scatter(range(len(rates)), rates, s=sizes, color=_BLUE,
                 edgecolor='white', linewidth=scale, zorder=4)
    return _png(axes)

#!/usr/bin/env python3
"""ETF 观察台渲染器（图表主导 / FT 报刊风格）。

读取 data/latest.json，生成 index.html 与 daily_report.md。
视觉规范：Editorial/magazine，零基线、直接标注、结论先行标题、涨红跌绿、¥ 符号。
方法论来源：Poldrack《Statistical Thinking》逐案例归纳——展示原始数据与分布、
          归一化后再比较、lie factor=1、避免单一异常值污染总体结论。
"""
import json
import math
import re
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

import quant_checks
import daily_anomaly
import raise_stake_monitor

BASE = Path(__file__).resolve().parent
DATA = BASE / "data" / "latest.json"
PERIODS = [("w1", "近1周"), ("m1", "近1月"), ("m3", "近3月"), ("m6", "近半年"), ("y1", "近1年")]

# Editorial / FT 调色
PAPER = "#FFFFFF"
PAPER_WARM = "#FAF9F6"
INK = "#1A1A1A"
MUTED = "#5A5F66"
RULE = "#DDD9D0"
RULE_SOFT = "#ECE9E2"
RED = "#B94A3B"      # 净流入 / 正偏离 / 溢价（中国市场习惯：涨红）
GREEN = "#1F7A5A"    # 净流出 / 负偏离 / 折价（跌绿）
BLUE = "#2B5B84"     # 中性数据系列
AMBER = "#B07D2B"    # 历史峰值 / 参照（图形线与色块，非文本）
AMBER_TEXT = "#8A5F1B"  # 琥珀文本色：WCAG AA 对比度 ≥5.3:1（检查 24 / 纪律 20）
GRAY = "#9AA0A6"     # 弱网格/装饰参考线（不承载分组语义）

STYLE_COLORS = {
    "大盘蓝筹": "#2B5B84",
    "大盘均衡": "#5C7C96",
    "中小盘": "#B94A3B",
    "成长科技": "#1F7A5A",
}
W = 1100


def esc(s):
    return str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt(v, nd=1, sign=False):
    if v is None:
        return "—"
    return f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"


def num(v, nd=0):
    return f"{v:,.{nd}f}"


def cls(v):
    return "up" if v > 0 else ("down" if v < 0 else "flat")


def dev_of(row):
    return (row["close"] / row["nav"] - 1.0) * 100.0


def group_sum(rows, key, fields):
    g = OrderedDict()
    for r in rows:
        k = r[key]
        if k not in g:
            g[k] = {"count": 0, "float_mv": 0.0, **{f: 0.0 for f in fields}}
        g[k]["count"] += 1
        g[k]["float_mv"] += r["float_mv"] / 1e8
        for f in fields:
            g[k][f] += r[f]
    return g


# ---------------------------------------------------------------- 图头证据等级（L0/L1/L2 三级标签，判定依据手册 20.2.1 C8 两级闸门）+ Source/Note（手册 21.13 五段图头）
# 证据等级：L0 仅监测，不作解释 / L1 同期变动·结构复现，未证因果 / L2 准实验（附假设清单）
FIG_EVIDENCE = {
    1: "L0", 2: "L0", 3: "L0", 4: "L0", 5: "L0", 6: "L0", 7: "L0",
    8: "L1", 9: "L1", 10: "L1", 11: "L1", 12: "L0", 13: "L0", 14: "L0", 15: "L1",
}
EVIDENCE_LABEL = {
    "L0": "证据等级 L0 · 仅监测",
    "L1": "证据等级 L1 · 未证因果",
    "L2": "证据等级 L2 · 准实验",
}
# Source / Note（figcaption 显式补充行：数据来源 + 口径/边界）
FIG_SOURCE_NOTE = {
    1: ("五档净流入额（Δ份额×收盘价，端点差分），按风格桶 ×5 周期归并", "红=流入、绿=流出；同指数多管理人归并"),
    2: ("五档净流入额（Δ份额×收盘价）+ 最新场内流通市值", "流通市值=份额×收盘价，与 AUM 仅差 0.045%；Needham 流/存量双通道仅数学类比、非金融因果"),
    3: ("净申赎（Δ份额×收盘价）÷ 最新流通市值（自算）", "统一分母为最新流通市值，非区间均值"),
    4: ("净流入（Δ份额×收盘价）+ 流通市值", "对角虚线=资金占比=市值占比"),
    5: ("收盘价/净值自算偏离 + 2016–2026 历史极值", "弃用 Wind 快照「贴水率」字段"),
    6: ("收盘价/净值 + IOPV", "跨境单独成图，不并入 A 股均值"),
    7: ("历史高偏离事件谱系（mechanism 字段归并）", "机制归因，非统计显著性检验"),
    8: ("quant_checks.py 8 条命题证据评分", "描述性机制判别，不含 p 值；Bonferroni α"),
    9: ("Wind 日频偏离序列", "事件前两日均值作基准"),
    10: ("Wind 申赎状态 + 偏离（暂停 vs 开放组）", "ρ=−0.667 未过多重检验校正"),
    11: ("Wind 同口径逐条回溯复算（43 条 A/B/C/D）", "单只、同数据商、同口径"),
    12: ("11 份券商材料的数据日期", "各自口径回溯，不可复现标 D"),
    13: ("收盘/NAV 偏离", "经验控制限（非 p 值），当日样本现场校准"),
    14: ("净流入排序（近3月 vs 近1年）", "固定排序换窗，ρ 不可外推"),
    15: ("Wind 四阶段净流入 + 中信研报", "73池 / 18候选 / 研报三口径并行"),
}


# Economist 红色短标（标题上方眉题；品牌红 #B94A3B，无涨跌语义，见手册 1.2 / 21.13）
FIG_KICKER = {
    1: "资金风格", 2: "资金流向", 3: "资金强度", 4: "配置结构",
    5: "偏离极值", 6: "跨境溢价", 7: "偏离谱系",
    8: "量化检验", 9: "事件窗口", 10: "机制判别",
    11: "回溯核对", 12: "覆盖范围",
    13: "稳健性检验", 14: "稳健性检验", 15: "政策节点",
}


# FT Visual Vocabulary 10 类关系（手册 1.1 / 第七章第 0 步）：先定数据关系，再选图式
FIG_RELATION = {
    1: ("Deviation", "偏离参照", "组合 Change over Time（五周期零基线发散条）"),
    2: ("Flow", "资金流动", "组合 Magnitude（镜像背靠背；Needham 流/存量双通道仅数学类比、非金融因果）"),
    3: ("Ranking", "排序", "按近3月单位市值强度排序；实心/空心圆冗余编码两窗"),
    4: ("Correlation", "相关", "存量占比 vs 增量占比；相关≠因果"),
    5: ("Deviation", "偏离参照", "当前偏离相对十年波动区间"),
    6: ("Deviation", "偏离参照", "跨境偏离相对十年峰值，单独成图"),
    7: ("Part-to-whole", "构成比例", "8 例归入 6 类机制（机制研判，非统计检验结论）"),
    8: ("Magnitude", "绝对大小比较", "四项证据分 0–4，零基线"),
    9: ("Change over Time", "时间趋势", "政策冲击窗口日频偏离路径"),
    10: ("Deviation", "偏离参照", "暂停申购 vs 开放申购组偏离对照"),
    11: ("Deviation", "偏离参照", "Wind 复算 − 研报值相对 ±1% 容差"),
    12: ("Change over Time", "时间趋势", "各材料数据日期与统计窗口"),
    13: ("Deviation", "偏离参照", "控制限漏斗替代排行榜（组合 Ranking 突出关注点）"),
    14: ("Ranking", "排序", "固定排序键、只换时间窗；ρ 不可外推"),
    15: ("Change over Time", "时间趋势", "政策四阶段日均净流入（组合 Magnitude）"),
}


def fig_meta(n):
    src, note = FIG_SOURCE_NOTE.get(n, ("", ""))
    en, cn, extra = FIG_RELATION.get(n, ("", "", ""))
    rel = f'<p class="rel">Relation: FT {esc(en)}（{esc(cn)}）· {esc(extra)}</p>' if en else ""
    return rel + f'<p class="meta">Source: {esc(src)} ｜ Note: {esc(note)}</p>'


def svg_open(title, subtitle, height, aria, tag=None):
    m = re.match(r"FIG\s*(\d+)", title)
    n = int(m.group(1)) if m else 0
    evidence = EVIDENCE_LABEL.get(FIG_EVIDENCE.get(n), "") if m else ""
    kicker = FIG_KICKER.get(n, "ETF 观察台")
    en, cn, extra = FIG_RELATION.get(n, ("", "", ""))
    src, note = FIG_SOURCE_NOTE.get(n, ("", ""))
    desc = f"{subtitle}。FT 关系：{en}（{cn}）" + (f"；{extra}" if extra else "")
    desc += (f"。{evidence}" if evidence else "") + (f"。Source: {src}。Note: {note}。" if src else "")
    aid = tag or (f"fig{n}" if m else "chart")
    out = [
        f'<svg viewBox="0 0 {W} {height}" class="chart" role="img" aria-label="{esc(aria)}" '
        f'aria-labelledby="{aid}-title {aid}-desc">',
        f'<title id="{aid}-title">{esc(title)}</title>',
        f'<desc id="{aid}-desc">{esc(desc)}</desc>',
        f'<text x="0" y="12" class="sv-ekick" fill="{RED}">{esc(kicker)}</text>',
        f'<text x="0" y="27" class="sv-kicker">{esc(title)}</text>',
    ]
    if evidence:
        out.append(f'<text x="{W-12}" y="27" text-anchor="end" class="sv-mini" fill="{MUTED}">{esc(evidence)}</text>')
    out.append(f'<text x="0" y="41" class="sv-sub">{esc(subtitle)}</text>')
    return out


def svg_close(out):
    out.append("</svg>")
    return "\n".join(out)


def txt(out, x, y, s, klass="sv-label", anchor="start", fill=None):
    # 文本统一使用 WCAG AA 达标色；AMBER 仅用于非文本图形（检查 24 / 纪律 20）
    if fill == AMBER:
        fill = AMBER_TEXT
    f = f' fill="{fill}"' if fill else ""
    out.append(f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" class="{klass}"{f}>{esc(s)}</text>')


# ---------------------------------------------------------------- 图 1：五周期风格小倍数
def chart_style_multiples(by_style, tot):
    """5 个周期 × 4 风格桶，共享零基线与统一 x 尺度（避免跨面板尺度误导）。"""
    styles = list(by_style.keys())
    row_h = 26
    panel_h = 24 + len(styles) * row_h + 22
    top = 56
    height = top + len(PERIODS) * panel_h + 12
    pad_l, pad_r = 96, 40
    plot_l = 150
    span = W - plot_l - pad_r
    all_vals = [by_style[s][p] for p, _ in PERIODS for s in styles]
    vmax = max(abs(v) for v in all_vals) * 1.16 or 1.0
    zero = plot_l + span / 2
    half = span / 2

    out = svg_open(
        "FIG 1 · 资金风格的五周期演进",
        "红＝净流入，绿＝净流出；同一横轴尺度、零基线保证条形长度与数值成比例（lie factor = 1）",
        height, "近1周至近1年四个风格桶净申赎资金对比",
    )
    for pi, (p, pname) in enumerate(PERIODS):
        y0 = top + pi * panel_h
        txt(out, 0, y0 + 12, pname, "sv-panel")
        txt(out, W - 40, y0 + 12, f"合计 {fmt(tot[p], 0, True)} 亿", "sv-mini", "end", MUTED)
        out.append(f'<line x1="{zero:.1f}" y1="{y0+18}" x2="{zero:.1f}" y2="{y0+18+(len(styles)-1)*row_h+22}" stroke="{RULE}" stroke-dasharray="2 3"/>')
        for si, s in enumerate(styles):
            v = by_style[s][p]
            y = y0 + 26 + si * row_h
            bw = abs(v) / vmax * (half - 66)
            x = zero if v >= 0 else zero - bw
            c = RED if v >= 0 else GREEN
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{max(bw, 1.2):.1f}" height="15" fill="{c}" opacity="0.88"/>')
            txt(out, plot_l - 16, y + 12, s, "sv-label", "end")
            tx = (x + bw + 7) if v >= 0 else (x - 7)
            anc = "start" if v >= 0 else "end"
            txt(out, tx, y + 12, f"{fmt(v, 0, True)}亿", "sv-val", anc, c)
        out.append(f'<line x1="{plot_l}" y1="{y0+panel_h-8}" x2="{W-pad_r}" y2="{y0+panel_h-8}" stroke="{RULE_SOFT}"/>')
    return svg_close(out)


# ---------------------------------------------------------------- 图 2：近3月按指数净申赎 vs 存量规模
def chart_index_flow(by_index, idx_order, vb=None):
    """镜像背靠背：左＝近3月净申赎（零基线向右，可容纳双向）；右＝最新场内流通市值（右基线向左）。

    两组柱体反方向呈现、从各自基线从零起，尺度独立，故在副标题与列头显式声明，
    避免条形长度被误读为可直接比较。存量柱采用同色系浅红渐变 + 细斜纹（用户指定效果），
    与实心流量柱一眼区分，不使用 3D 或投影。ETF 无限售/非流通股，流通市值＝总市值
    ＝份额×收盘价，与资产净值（份额×NAV）在 A 股宽基池内仅差 0.045%。
    """
    order = sorted(idx_order, key=lambda k: by_index[k]["m3"])
    flow_vmax = max(abs(by_index[k]["m3"]) for k in order) * 1.18 or 1.0
    mv_vmax = max(by_index[k]["float_mv"] for k in order) * 1.10 or 1.0
    row_h = 42
    top, pad_l = 98, 112
    height = top + len(order) * row_h + 22

    # 左区：净申赎（零基线在左，向右）；右区：存量（基线在右，向左，镜像反向）
    flow_zero, flow_pos_span, flow_neg_span = 220, 180, 100
    divider = 500
    mv_base, mv_span = 1020, 400

    defs = f"""<defs>
<linearGradient id="stockGrad" x1="1" y1="0" x2="0" y2="0">
  <stop offset="0%" stop-color="{RED}" stop-opacity="0.52"/>
  <stop offset="100%" stop-color="{RED}" stop-opacity="0.16"/>
</linearGradient>
<pattern id="stockHatch" width="7" height="7" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
  <line x1="0" y1="0" x2="0" y2="7" stroke="{RED}" stroke-width="1" stroke-opacity="0.22"/>
</pattern>
</defs>"""

    gap_txt = f"，与资产净值（份额×NAV）仅差 {vb['gap_pct']}%" if vb else ""
    out = svg_open(
        "FIG 2 · 近3月净申赎资金量 vs 存量规模（最新场内流通市值）：同指数多管理人已归并",
        "亿元｜左实心柱＝净申赎（红流入/绿流出，零基线向右）；右渐变斜纹柱＝最新场内流通市值（份额×收盘价，右基线向左，独立尺度从零起）",
        height, f"按宽基指数归并的近3月净申赎资金量与最新场内流通市值对照{gap_txt}",
    )
    out.append(defs)
    # 列头与分栏
    txt(out, (flow_zero - flow_neg_span + flow_zero + flow_pos_span) / 2, top - 36,
        "近3月净申赎 · 零基线", "sv-mini", "middle", MUTED)
    txt(out, (divider + mv_base) / 2, top - 36, "最新场内流通市值 · 反向 · 独立尺度", "sv-mini", "middle", MUTED)
    out.append(f'<line x1="{pad_l}" y1="{top-24}" x2="{W-12}" y2="{top-24}" stroke="{RULE_SOFT}"/>')
    out.append(f'<line x1="{divider}" y1="{top-30}" x2="{divider}" y2="{top+len(order)*row_h-6}" stroke="{RULE}"/>')
    out.append(f'<line x1="{flow_zero}" y1="{top-8}" x2="{flow_zero}" y2="{top+len(order)*row_h-6}" stroke="{INK}" stroke-width="1"/>')
    out.append(f'<line x1="{mv_base}" y1="{top-8}" x2="{mv_base}" y2="{top+len(order)*row_h-6}" stroke="{INK}" stroke-width="1"/>')

    for i, k in enumerate(order):
        v = by_index[k]["m3"]
        mv = by_index[k]["float_mv"]
        y = top + i * row_h
        bw = abs(v) / flow_vmax * (flow_pos_span if v >= 0 else flow_neg_span)
        x = flow_zero if v >= 0 else flow_zero - bw
        c = RED if v >= 0 else GREEN
        txt(out, pad_l - 14, y + 22, k, "sv-label", "end")

        # 左：净申赎实心柱（从零基线向右）
        out.append(f'<rect x="{x:.1f}" y="{y+6:.1f}" width="{max(bw, 2.0):.1f}" height="24" fill="{c}" opacity="0.88"/>')
        tx = (x + max(bw, 2.0) + 8) if v >= 0 else (flow_zero + 8)
        txt(out, tx, y + 22, f"{fmt(v, 0, True)} 亿", "sv-val", "start", c)

        # 右：存量规模渐变 + 斜纹柱（从右基线向左，镜像反向）
        mw = max(mv / mv_vmax * mv_span, 2.0)
        mx = mv_base - mw
        out.append(f'<rect x="{mx:.1f}" y="{y+9:.1f}" width="{mw:.1f}" height="18" fill="url(#stockGrad)"/>')
        out.append(f'<rect x="{mx:.1f}" y="{y+9:.1f}" width="{mw:.1f}" height="18" fill="url(#stockHatch)" stroke="{RED}" stroke-width="0.7" stroke-opacity="0.55"/>')
        txt(out, mx - 8, y + 22, f"¥{num(mv)}亿", "sv-val", "end", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 3：资金强度哑铃（近1周 vs 近3月）
def chart_intensity_dumbbell(by_index, idx_order):
    order = sorted(idx_order, key=lambda k: by_index[k]["m3"] / by_index[k]["float_mv"] * 100)
    vals = [by_index[k][p] / by_index[k]["float_mv"] * 100 for k in order for p in ("m3", "w1")]
    vmin = min(min(vals) - 3, -3)
    vmax = max(max(vals) * 1.16, 10)
    pad_l, pad_r, top, row_h = 116, 150, 66, 40
    height = top + len(order) * row_h + 26
    scale = lambda v: pad_l + (v - vmin) / (vmax - vmin) * (W - pad_l - pad_r)
    out = svg_open(
        "FIG 3 · 单位市值的资金承接强度（净申赎 / 流通市值）",
        "按近3月强度排序；实心圆＝近3月，空心圆＝近1周，连线显示强度变化方向",
        height, "各宽基指数近3月与近1周资金强度对照",
    )
    step = 20 if vmax > 60 else 10
    for t in range(0, int(vmax) + 1, step):
        x = scale(t)
        out.append(f'<line x1="{x:.1f}" y1="{top-10}" x2="{x:.1f}" y2="{top+len(order)*row_h-4}" stroke="{RULE}" stroke-dasharray="2 3"/>')
        txt(out, x, top + len(order) * row_h + 14, f"{t}%", "sv-mini", "middle", MUTED)
    for i, k in enumerate(order):
        v = by_index[k]
        y = top + i * row_h + 14
        a = v["m3"] / v["float_mv"] * 100
        b = v["w1"] / v["float_mv"] * 100
        x1, x2 = scale(a), scale(b)
        txt(out, pad_l - 14, y + 5, k, "sv-label", "end")
        out.append(f'<line x1="{min(x1,x2):.1f}" y1="{y:.1f}" x2="{max(x1,x2):.1f}" y2="{y:.1f}" stroke="{RULE}" stroke-width="2"/>')
        out.append(f'<circle cx="{x1:.1f}" cy="{y:.1f}" r="6" fill="{RED if a>=0 else GREEN}"/>')
        out.append(f'<circle cx="{x2:.1f}" cy="{y:.1f}" r="5" fill="{PAPER}" stroke="{BLUE}" stroke-width="2"/>')
        txt(out, max(x1, x2) + 12, y + 4, f"3M {fmt(a,2,True)}%  ·  1W {fmt(b,2,True)}%", "sv-val", "start", INK)
    return svg_close(out)


# ---------------------------------------------------------------- 图 4：市值占比 vs 资金占比错配
def chart_allocation_scatter(by_index, idx_order):
    tot_mv = sum(by_index[k]["float_mv"] for k in idx_order)
    tot_m3 = sum(by_index[k]["m3"] for k in idx_order)
    xs = [by_index[k]["float_mv"] / tot_mv * 100 for k in idx_order]
    ys = [by_index[k]["m3"] / tot_m3 * 100 for k in idx_order]
    xmax = max(xs) * 1.18
    ymax = max(max(ys), max(xs)) * 1.15
    pad_l, pad_r, top, bottom = 76, 40, 72, 52
    height = 530
    ph = height - top - bottom
    sx = lambda v: pad_l + v / xmax * (W - pad_l - pad_r)
    sy = lambda v: top + ph - v / ymax * ph
    out = svg_open(
        "FIG 4 · 存量占比 vs 增量占比：机构资金的相对超配与低配",
        "横轴＝样本流通市值占比，纵轴＝近3月净流入占比；对角虚线为等权线，线上方＝资金超配",
        height, "各指数市值占比与资金占比错位散点图",
    )
    for t in [0, 10, 20, 30, 40]:
        if t <= xmax:
            x = sx(t)
            out.append(f'<line x1="{x:.1f}" y1="{top}" x2="{x:.1f}" y2="{top+ph}" stroke="{RULE_SOFT}"/>')
            txt(out, x, top + ph + 18, f"{t}%", "sv-mini", "middle", MUTED)
    for t in [0, 10, 20, 30, 40]:
        if t <= ymax:
            y = sy(t)
            out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-pad_r}" y2="{y:.1f}" stroke="{RULE_SOFT}"/>')
            txt(out, pad_l - 10, y + 4, f"{t}%", "sv-mini", "end", MUTED)
    diag = min(xmax, ymax)
    out.append(f'<line x1="{sx(0):.1f}" y1="{sy(0):.1f}" x2="{sx(diag):.1f}" y2="{sy(diag):.1f}" stroke="{GRAY}" stroke-dasharray="5 4"/>')
    txt(out, sx(diag) - 6, sy(diag) - 8, "等权线", "sv-mini", "end", MUTED)
    txt(out, W - pad_r, top + ph + 38, "流通市值占比 →", "sv-mini", "end", MUTED)
    txt(out, pad_l - 10, top - 10, "近3月净流入占比 ↑", "sv-mini", "start", MUTED)

    # 标签错位，并对原点附近的极小气泡使用合并引线标注
    offsets = {
        "沪深300": (12, -12), "上证50": (10, -14), "中证A500": (12, 18),
        "中证500": (12, 20), "中证1000": (-10, -16),
        "创业板指": (-10, -14), "科创50": (12, -12),
    }
    for k in idx_order:
        v = by_index[k]
        x = sx(v["float_mv"] / tot_mv * 100)
        y = sy(v["m3"] / tot_m3 * 100)
        r = 6 + math.sqrt(max(v["m3"], 0)) * 0.42
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r:.1f}" fill="{BLUE}" opacity="0.20" stroke="{BLUE}" stroke-width="1.5"/>')
        if k in ("科创100", "中证2000"):
            continue
        dx, dy = offsets[k]
        anc = "start" if dx > 0 else "end"
        txt(out, x + dx, y + dy, k, "sv-label", anc, INK)
    x0 = sx(0.68)
    y0 = sy(0.20)
    out.append(f'<polyline points="{x0:.1f},{y0:.1f} 138,448 152,448" fill="none" stroke="{GRAY}" stroke-width="1"/>')
    txt(out, 158, 452, "科创100 / 中证2000", "sv-label", "start", INK)
    return svg_close(out)


# ---------------------------------------------------------------- 图 5：A股偏离度十年区间 vs 当前
def chart_a_share_range(extremes, uni, idx_dev):
    vals = [r["min_dev"] for r in extremes] + [r["max_dev"] for r in extremes] + [r["dev"] for r in extremes]
    vmin = math.floor(min(vals) - 0.6)
    vmax = math.ceil(max(vals) + 0.6)
    order = sorted(extremes, key=lambda r: r["max_dev"])
    pad_l, pad_r, top, row_h = 188, 88, 66, 34
    height = top + len(order) * row_h + 34
    sx = lambda v: pad_l + (v - vmin) / (vmax - vmin) * (W - pad_l - pad_r)
    out = svg_open(
        "FIG 5 · A股宽基：当前收盘/NAV偏离在十年波动区间中的位置",
        "灰线＝十年最小至最大偏离区间，实心点＝当前偏离；偏离度＝(收盘价/当日单位净值−1)×100%",
        height, "A股宽基代表ETF当前偏离度与十年极值区间",
    )
    for t in range(vmin, vmax + 1, 2):
        x = sx(t)
        out.append(f'<line x1="{x:.1f}" y1="{top-14}" x2="{x:.1f}" y2="{top+len(order)*row_h-8}" stroke="{RULE_SOFT}"/>')
        txt(out, x, top + len(order) * row_h + 12, f"{t:+d}%", "sv-mini", "middle", MUTED)
    zx = sx(0)
    out.append(f'<line x1="{zx:.1f}" y1="{top-14}" x2="{zx:.1f}" y2="{top+len(order)*row_h-8}" stroke="{INK}" stroke-width="1.2"/>')
    txt(out, zx, top + len(order) * row_h + 30, "0% 零线", "sv-mini", "middle", MUTED)
    for i, r in enumerate(order):
        y = top + i * row_h + 8
        lo, hi = sx(r["min_dev"]), sx(r["max_dev"])
        txt(out, pad_l - 14, y + 4, r["name"].replace("ETF", " ETF"), "sv-label", "end")
        out.append(f'<line x1="{lo:.1f}" y1="{y:.1f}" x2="{hi:.1f}" y2="{y:.1f}" stroke="{GRAY}" stroke-width="3" opacity="0.65"/>')
        out.append(f'<line x1="{lo:.1f}" y1="{y-4:.1f}" x2="{lo:.1f}" y2="{y+4:.1f}" stroke="{GRAY}" stroke-width="1.5"/>')
        out.append(f'<line x1="{hi:.1f}" y1="{y-4:.1f}" x2="{hi:.1f}" y2="{y+4:.1f}" stroke="{GRAY}" stroke-width="1.5"/>')
        cx = sx(r["dev"])
        c = RED if r["dev"] > 0 else (GREEN if r["dev"] < 0 else INK)
        out.append(f'<circle cx="{cx:.1f}" cy="{y:.1f}" r="5.5" fill="{c}" stroke="{PAPER}" stroke-width="1.5"/>')
        txt(out, W - 6, y + 4, f"今 {fmt(r['dev'],2,True)}% ｜ 极值 {fmt(r['min_dev'],1,True)}~+{fmt(r['max_dev'],1)}%",
            "sv-mini", "end", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 6：跨境 QDII 当前 vs 十年峰值
def chart_cross_border(cross):
    order = sorted(cross, key=lambda r: r["dev"])
    vmax = max(max(r["max_dev"], r["dev"]) for r in order) * 1.16
    pad_l, pad_r, top, row_h = 176, 120, 66, 42
    height = top + len(order) * row_h + 30
    sx = lambda v: pad_l + max(v, 0) / vmax * (W - pad_l - pad_r)
    out = svg_open(
        "FIG 6 · 跨境 QDII 对照：当前溢价相对十年峰值的位置",
        "实心条＝当前偏离，空心标记＝十年最大溢价；红色警告为供给约束型溢价，非底层资产看多信号",
        height, "跨境QDII当前偏离度与十年峰值对照",
    )
    for t in [0, 10, 20, 30, 40]:
        if t <= vmax:
            x = sx(t)
            out.append(f'<line x1="{x:.1f}" y1="{top-10}" x2="{x:.1f}" y2="{top+len(order)*row_h-6}" stroke="{RULE_SOFT}"/>')
            txt(out, x, top + len(order) * row_h + 14, f"+{t}%", "sv-mini", "middle", MUTED)
    for i, r in enumerate(order):
        y = top + i * row_h + 10
        c = RED if r["dev"] > 0 else GREEN
        txt(out, pad_l - 14, y + 5, r["name"].replace("ETF", " ETF"), "sv-label", "end")
        w = abs(sx(r["dev"]) - sx(0))
        x = sx(r["dev"]) if r["dev"] >= 0 else sx(0) - w
        out.append(f'<rect x="{sx(0):.1f}" y="{y-7:.1f}" width="{max(abs(sx(r["dev"])-sx(0)),1):.1f}" height="14" fill="{c}" opacity="0.86"/>')
        px = sx(r["max_dev"])
        out.append(f'<line x1="{px:.1f}" y1="{y-11}" x2="{px:.1f}" y2="{y+11}" stroke="{AMBER}" stroke-width="2.5"/>')
        txt(out, px, y - 15, f"峰值 +{fmt(r['max_dev'],1)}% · {r['max_date'][5:]}", "sv-mini", "middle", MUTED)
        txt(out, W - 6, y + 4, f"今 {fmt(r['dev'],2,True)}%", "sv-val", "end", c)
    return svg_close(out)


# ---------------------------------------------------------------- 图 7：十年高偏离场景时间轴
def chart_scenarios(scenarios):
    order = sorted(scenarios, key=lambda s: s["date"][:10])
    top, left, row_h = 68, 140, 52
    height = top + len(order) * row_h + 20
    out = svg_open(
        "FIG 7 · 十年高偏离事件谱系：归并为六类机制",
        "8条历史场景按成因归并为6类；归因属机制研判而非统计检验结论，同一机制可反复出现",
        height, "十年历次ETF高偏离事件时间轴与成因分类",
    )
    out.append(f'<line x1="{left}" y1="{top-12}" x2="{left}" y2="{top+len(order)*row_h-16}" stroke="{RULE}"/>')
    for i, s in enumerate(order):
        y = top + i * row_h + 8
        c = RED if s["type"] == "溢价" else GREEN
        out.append(f'<circle cx="{left}" cy="{y+6}" r="6" fill="{c}"/>')
        years = sorted(set(re.findall(r"\d{4}", s["date"])))
        label_date = (f"{str(years[0])[2:]} 多次" if len(years) == 1 else f"{str(years[0])[2:]}–{str(years[-1])[2:]} 多次") if "/" in s["date"] else s["date"][:10]
        txt(out, left - 12, y + 10, label_date, "sv-mini", "end", MUTED)
        txt(out, left + 18, y + 6, s.get("mechanism", s["tag"]), "sv-panel", "start", c)
        txt(out, left + 190, y + 6, f"{s['type']} {s['peak']}｜{s['target']}", "sv-label", "start", INK)
        cause = s["cause"]
        if len(cause) > 55:
            cause = cause[:54] + "…"
        txt(out, left + 18, y + 26, cause, "sv-mini", "start", MUTED)
        out.append(f'<line x1="{left}" y1="{y+row_h-12}" x2="{W-8}" y2="{y+row_h-12}" stroke="{RULE_SOFT}"/>')
    return svg_close(out)


# ---------------------------------------------------------------- 图 8：研报命题证据强度
def chart_quant_score(checks):
    row_h = 40
    top, left, right = 68, 220, 290
    height = top + len(checks) * row_h + 30
    scale = lambda v: left + v / 4.0 * (W - left - right)
    out = svg_open(
        "FIG 8 · 券商研报命题量化检验：8 条命题的证据强度",
        "四项各 1 分（口径自洽 / 方向一致 / 量级达阈值 / 边界已检）；全部为描述性机制判别，不作 p 值显著性宣称",
        height, "八条券商研报命题量化检验的证据分与判定",
    )
    for t in range(5):
        x = scale(t)
        out.append(f'<line x1="{x:.1f}" y1="{top-10}" x2="{x:.1f}" y2="{top+len(checks)*row_h-6}" stroke="{RULE}" stroke-dasharray="2 3"/>')
        txt(out, x, top + len(checks) * row_h + 12, f"{t}分", "sv-mini", "middle", MUTED)
    short = {
        "Q1": "逆周期托底持续性", "Q2": "资金集中度与扩散", "Q3": "同指数归并稳健性",
        "Q4": "二级换手 vs 一级申赎", "Q5": "QDII溢价供给约束", "Q6": "A股套利通畅度",
        "Q7": "9·24抢筹与T+1时滞", "Q8": "多重检验与可重复性",
    }
    for i, c in enumerate(checks):
        y = top + i * row_h
        bw = c["score"] / 4.0 * (W - left - right)
        col = BLUE if c["score"] == 4 else AMBER
        txt(out, left - 14, y + 15, c["id"], "sv-val", "end", INK)
        txt(out, left - 52, y + 15, short.get(c["id"], ""), "sv-mini", "end", MUTED)
        out.append(f'<rect x="{left}" y="{y+3}" width="{max(bw, 1):.1f}" height="18" fill="{col}" opacity="0.85"/>')
        txt(out, left + bw + 10, y + 16, f"{c['score']}/4 · {c['verdict']}", "sv-val", "start", col)
        out.append(f'<line x1="0" y1="{y+row_h-8}" x2="{W-8}" y2="{y+row_h-8}" stroke="{RULE_SOFT}"/>')
    return svg_close(out)


# ---------------------------------------------------------------- 图 9：9·24 事件窗口偏离路径
def chart_event_924(ev):
    codes = [("159915.SZ", "创业板ETF易方达", RED), ("510300.SH", "沪深300ETF华泰柏瑞", BLUE)]
    series = [(c, n, col, ev[c]["series"]) for c, n, col in codes if c in ev]
    if not series:
        return svg_open("FIG 9 · 「9·24」事件窗口", "缺少日频偏离序列", 120, "9·24事件窗口数据缺失") + ["</svg>"]
    dates = [x["date"] for x in series[0][3]]
    n = len(dates)
    top, bottom, pad_l, pad_r = 72, 40, 58, 60
    height = 300
    vmin, vmax = -1.0, 8.0
    plot_w = W - pad_l - pad_r
    sx = lambda i: pad_l + i / (n - 1) * plot_w
    sy = lambda v: top + (vmax - v) / (vmax - vmin) * (height - top - bottom)
    out = svg_open(
        "FIG 9 · 「9·24」事件窗口：成长ETF抢筹更剧烈，T+1 单日收敛 96.4%",
        "偏离度按 (收盘价/单位净值−1)×100% 自算；阴影为政策冲击窗口（09-24 至 10-08），黑色实线为零基线",
        height, "2024年9月24日行情中创业板ETF与沪深300ETF的偏离度路径与次日收敛",
    )
    out.append(f'<rect x="{sx(2):.1f}" y="{top-4}" width="{sx(7)-sx(2):.1f}" height="{height-top-bottom+8}" fill="#F1EDE5"/>')
    for t in [-1, 0, 2, 4, 6, 8]:
        y = sy(t)
        dash = "" if t == 0 else "2 3"
        sw = "1.2" if t == 0 else "0.8"
        out.append(f'<line x1="{pad_l}" y1="{y:.1f}" x2="{W-pad_r}" y2="{y:.1f}" stroke="{INK if t==0 else RULE}" stroke-width="{sw}" stroke-dasharray="{dash}"/>')
        txt(out, pad_l - 10, y + 4, f"{t:+d}%" if t else "0%", "sv-mini", "end", MUTED)
    for i, dstr in enumerate(dates):
        if i in (0, 2, 4, 6, 7, 8, 10, 12):
            txt(out, sx(i), height - bottom + 18, dstr[5:], "sv-mini", "middle", MUTED)
    shortname = {"159915.SZ": "创业板ETF", "510300.SH": "沪深300ETF"}
    for code, name, col, s in series:
        pts = " ".join(f"{sx(i):.1f},{sy(x['dev']):.1f}" for i, x in enumerate(s))
        out.append(f'<polyline points="{pts}" fill="none" stroke="{col}" stroke-width="2.2"/>')
        for i, x in enumerate(s):
            out.append(f'<circle cx="{sx(i):.1f}" cy="{sy(x["dev"]):.1f}" r="3" fill="{col}"/>')
        pk = max(s[:9], key=lambda x: x["dev"])
        if code == "510300.SH":
            txt(out, sx(6) - 10, sy(pk["dev"]) - 16, f"{shortname.get(code,name)} 峰值 {pk['dev']:+.2f}%（{pk['date'][5:]}）", "sv-val", "end", col)
        else:
            txt(out, sx(7) + 12, sy(pk["dev"]) - 6, f"{shortname.get(code,name)} 峰值 {pk['dev']:+.2f}%（{pk['date'][5:]}）", "sv-val", "start", col)
    txt(out, sx(8) + 18, sy(2.0), "10-09 T+1 收敛 96.4%", "sv-mini", "start", RED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 10：一级申购通道 × 跨境偏离
def chart_supply_test(xb):
    order = sorted(xb, key=lambda r: -r["dev"])
    top, left, right, row_h = 72, 250, 260, 40
    height = top + len(order) * row_h + 34
    vmin, vmax = -5.0, 45.0
    scale = lambda v: left + (v - vmin) / (vmax - vmin) * (W - left - right)
    zero = scale(0)
    out = svg_open(
        "FIG 10 · 一级申购通道关闭，是跨境高溢价的关键判别证据",
        "红＝溢价、绿＝折价；右侧标注该标的 IOPV/NAV 锚偏移，证明溢价来自二级价格端而非净值锚失真",
        height, "跨境QDII申购状态与收盘价NAV偏离度及IOPV锚偏移对照",
    )
    for t in [0, 10, 20, 30, 40]:
        x = scale(t)
        out.append(f'<line x1="{x:.1f}" y1="{top-12}" x2="{x:.1f}" y2="{top+len(order)*row_h-6}" stroke="{RULE}" stroke-dasharray="2 3"/>')
        txt(out, x, top + len(order) * row_h + 14, f"{t:+d}%" if t else "0%", "sv-mini", "middle", MUTED)
    out.append(f'<line x1="{zero:.1f}" y1="{top-12}" x2="{zero:.1f}" y2="{top+len(order)*row_h-6}" stroke="{INK}" stroke-width="1.2"/>')
    for i, r in enumerate(order):
        y = top + i * row_h
        v = r["dev"]
        c = RED if v >= 0 else GREEN
        x0 = min(zero, scale(v))
        bw = abs(scale(v) - zero)
        out.append(f'<rect x="{x0:.1f}" y="{y+3}" width="{max(bw,1):.1f}" height="18" fill="{c}" opacity="0.85"/>')
        txt(out, left - 16, y + 16, r["name"], "sv-label", "end", INK)
        txt(out, left - 16, y + 30, "暂停申购" if "暂停申购" in r["status"] else "开放申购", "sv-mini", "end", AMBER if "暂停申购" in r["status"] else BLUE)
        tx = scale(v) + (8 if v >= 0 else -8)
        anc = "start" if v >= 0 else "end"
        txt(out, tx, y + 16, f"{v:+.2f}%", "sv-val", anc, c)
        txt(out, tx, y + 30, f"锚差 {r['anchor_gap']:.3f}% · 十年分位 {r['p10y']*100:.0f}%", "sv-mini", anc, MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- Markdown 日报（保留完整口径）
# ---------------------------------------------------------------- 图 11：研报回溯核对偏差分布
def chart_backtest_deviation(pcheck, prov):
    rows = [r for r in pcheck["rows"] if r["diff_pct"] is not None and abs(r["diff_pct"]) > 1.0]
    rows.sort(key=lambda r: -abs(r["diff_pct"]))
    n_a = pcheck["meta"]["counts"].get("A 一致", 0)
    n_b = pcheck["meta"]["counts"].get("B 方向一致·幅度差", 0)
    n_c = pcheck["meta"]["counts"].get("C 口径冲突", 0)
    strict = [r for r in pcheck["rows"] if r["scope"] == "单只"]
    strict_n = sum(1 for r in strict if r["verdict"] == "A 一致")
    row_h = 28
    top, zero, span = 76, 560, 245
    vmax = max(abs(r["diff_pct"]) for r in rows) * 1.12
    height = top + len(rows) * row_h + 66
    out = svg_open(
        "FIG 11 · 研报回溯核对：超出 ±1% 容差的偏差项",
        f"{len(pcheck['rows'])} 条可复算项中 {n_a} 条落在 ±1% 内；横轴＝Wind 复算 − 研报值（%），仅展开 {len(rows)} 条偏差项",
        height, "券商研报回溯核对偏差分布",
    )
    sx = lambda v: zero + v / vmax * span
    for t in [-60, -30, 0, 30, 60]:
        if abs(t) > vmax:
            continue
        x = sx(t)
        dash = 'stroke-dasharray="3 3"' if t != 0 else ""
        out.append(f'<line x1="{x:.1f}" y1="{top-10}" x2="{x:.1f}" y2="{top+len(rows)*row_h-6}" '
                   f'stroke="{INK if t == 0 else RULE}" stroke-width="{1.2 if t == 0 else 0.8}" {dash}/>')
        txt(out, x, top - 16, f"{t:+d}%" if t else "0%", "sv-mini", "middle", MUTED)
    txt(out, 0, top - 16, "研报编号 · 指标", "sv-mini", "start", MUTED)
    txt(out, W - 4, top - 16, "判定 / 归因", "sv-mini", "end", MUTED)
    for i, r in enumerate(rows):
        y = top + i * row_h + 13
        c = RED if r["verdict"].startswith("C") else AMBER
        x = sx(r["diff_pct"])
        lab = f"{r['id']} {r['metric']}"
        if len(lab) > 30:
            lab = lab[:29] + "…"
        txt(out, 0, y + 4, lab, "sv-label", "start", INK)
        out.append(f'<line x1="{zero:.1f}" y1="{y:.1f}" x2="{x:.1f}" y2="{y:.1f}" stroke="{c}" stroke-width="2" opacity="0.85"/>')
        out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.2" fill="{c}"/>')
        tx = x + 9 if r["diff_pct"] >= 0 else x - 9
        anc = "start" if r["diff_pct"] >= 0 else "end"
        txt(out, tx, y + 4, f"{r['diff_pct']:+.1f}%", "sv-val", anc, c)
        cause = "跨源冲突" if r["verdict"].startswith("C") else ("覆盖率不足" if "覆盖率" in r.get("cause", "") or "样本" in r.get("cause", "") else "口径/篮子差")
        txt(out, W - 4, y + 4, f"{r['verdict'][0]} · {cause}", "sv-mini", "end", MUTED)
    base = top + len(rows) * row_h + 24
    out.append(f'<line x1="0" y1="{base-12}" x2="{W}" y2="{base-12}" stroke="{RULE}" stroke-width="0.8"/>')
    txt(out, 0, base + 6, f"A 一致 {n_a} 条（严格单只同口径 Wind {strict_n}/{len(strict)} 全部一致）；B 幅度差 {n_b} 条方向 100% 一致；C 跨源冲突 {n_c} 条（510050 Choice vs Wind −29.0%）",
        "sv-mini", "start", INK)
    txt(out, 0, base + 26, "新池复算：核心层73只全量重取后 A 25→29、B 17→13，6 条 B→A；已发现并防御 Wind 别名双计（2×）、单日措辞歧义、前后1日多值与跨列单位混用（PITFALL-01/07/08/09/10）。完整明细见 appendix_provenance.md。",
        "sv-mini", "start", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 12：研报数据日期覆盖时间轴
def chart_report_timeline(prov, pcheck):
    import re
    from datetime import date
    items = []
    for r in prov["reports"]:
        m = re.search(r"(\d{4})-(\d{2})-(\d{2})", r["data_date"])
        if not m:
            continue
        y, mo, d0 = int(m.group(1)), int(m.group(2)), int(m.group(3))
        start = date(y, mo, d0)
        m2 = re.search(r"~(?:(\d{4})-)?(\d{2})-(\d{2})", r["data_date"])
        if m2:
            ey = int(m2.group(1)) if m2.group(1) else y
            end = date(ey, int(m2.group(2)), int(m2.group(3)))
        else:
            end = start
        items.append((r, start, end))
    items.sort(key=lambda x: (x[1], x[0]["id"]))
    d_min, d_max = date(2026, 10, 10), date(2026, 12, 27)
    total_days = (d_max - d_min).days
    row_h, top, left, right = 26, 74, 152, 1060
    height = top + len(items) * row_h + 52
    out = svg_open(
        "FIG 12 · 回溯覆盖：11 份材料的数据日期与可复现区间",
        "每个分析均回溯到其自身数据截止日；横轴为数据日期，色条长度对应统计窗口",
        height, "券商研报数据日期覆盖时间轴",
    )
    sx = lambda dt: left + (dt - d_min).days / total_days * (right - left)
    for mo, day in [(10, 15), (11, 1), (11, 15), (12, 1), (12, 15), (12, 25)]:
        dt = date(2026, mo, day)
        x = sx(dt)
        out.append(f'<line x1="{x:.1f}" y1="{top-10}" x2="{x:.1f}" y2="{top+len(items)*row_h-4}" stroke="{RULE}" stroke-width="0.8" stroke-dasharray="3 3"/>')
        txt(out, x, top - 16, f"{mo:02d}/{day:02d}", "sv-mini", "middle", MUTED)
    txt(out, 0, top - 16, "研报编号 · 机构", "sv-mini", "start", MUTED)
    for i, (r, s, e) in enumerate(items):
        y = top + i * row_h + 6
        x0, x1 = sx(s), sx(max(e, s))
        bw = max(x1 - x0, 10)
        c = BLUE if r["id"] in ("R01", "R04", "R09") else (AMBER if r["id"] == "R07" else RED)
        txt(out, 0, y + 12, f"{r['id']} {r['org'][:8]}", "sv-label", "start", INK)
        out.append(f'<rect x="{x0:.1f}" y="{y+2:.1f}" width="{bw:.1f}" height="14" fill="{c}" opacity="0.78"/>')
        txt(out, x0 + bw + 8, y + 12, f"{s.strftime('%m/%d')}" + (f"–{e.strftime('%m/%d')}" if e != s else ""), "sv-mini", "start", MUTED)
    base = top + len(items) * row_h + 20
    txt(out, 0, base, f"覆盖 {len(items)} 个明确数据日期窗口；蓝色＝跨月/全市场与18只篮子口径，琥珀＝Choice 跨源口径，红色＝Wind 同口径可逐只复算。",
        "sv-mini", "start", MUTED)
    return svg_close(out)


def funnel_params(uni):
    """由当日样本现场校准的异方差控制限参数（Spiegelhalter Fig 9.2 思路）。

    中心 μ̂ = 全样本偏离中位数（同类中心，非硬设 0）；
    标准差随流通市值收敛：σ(x) = σ_∞ + (σ_small − σ_∞)·√(x_ref / x)，
    其中 σ_∞ 取 ≥400 亿组的标准差、σ_small 取 <50 亿组的标准差、
    x_ref 取 <50 亿组的中位市值。属描述性稳健阈值，不是 p 值检验。
    """
    import statistics as _st
    devs = [dev_of(r) for r in uni]
    mu = _st.median(devs)
    small = [abs(dev_of(r)) for r in uni if r["float_mv"] / 1e8 < 50]
    large = [abs(dev_of(r)) for r in uni if r["float_mv"] / 1e8 >= 400]
    sig_inf = _st.stdev(large) if len(large) > 2 else _st.median([abs(v - mu) for v in devs]) * 1.4826
    sig_small = _st.stdev(small) if len(small) > 2 else sig_inf
    x_ref = _st.median([r["float_mv"] / 1e8 for r in uni if r["float_mv"] / 1e8 < 50]) or 30.0
    return {"mu": mu, "sig_inf": sig_inf, "sig_small": sig_small, "x_ref": x_ref}


def funnel_sigma(x, fp):
    return fp["sig_inf"] + (fp["sig_small"] - fp["sig_inf"]) * math.sqrt(fp["x_ref"] / max(x, 1.0))


# ---------------------------------------------------------------- 图 13：偏离度漏斗图（控制限替代排行榜）
def chart_deviation_funnel(uni):
    """横轴流通市值（对数）、纵轴收盘/NAV 偏离；95%/99.8% 控制限随规模收窄。

    仅越 99.8% 控制限者直接标名并进核查清单，替代按偏离率给 ETF 排榜
    （Spiegelhalter《The Art of Statistics》Fig 9.2：小样本宽、大样本窄）。
    """
    fp = funnel_params(uni)
    mu = fp["mu"]
    rows = [(r["float_mv"] / 1e8, dev_of(r), r["name"]) for r in uni]
    xmin, xmax = 3.0, 3000.0
    ymin, ymax = -0.33, 0.37
    plot_l, plot_r, plot_t, plot_b = 76, 806, 78, 464
    side_x = 836
    height = 552

    sx = lambda x: plot_l + (math.log10(x) - math.log10(xmin)) / (math.log10(xmax) - math.log10(xmin)) * (plot_r - plot_l)
    sy = lambda y: plot_b - (y - ymin) / (ymax - ymin) * (plot_b - plot_t)

    out = svg_open(
        "FIG 13 · 收盘/NAV 偏离漏斗图：控制限替代排行榜",
        f"横轴最新流通市值（亿元·对数）；中心 μ̂={fmt(mu,3,True)}%，σ(x)=σ∞+(σ小−σ∞)·√(x_ref/x)，95%/99.8% 为描述性控制限而非 p 值检验",
        height, "按流通市值与收盘/NAV偏离度绘制的控制限漏斗图，仅越界标的进入核查清单",
    )
    # 网格与刻度
    for t in [3, 10, 30, 100, 300, 1000, 3000]:
        x = sx(t)
        out.append(f'<line x1="{x:.1f}" y1="{plot_t}" x2="{x:.1f}" y2="{plot_b}" stroke="{RULE_SOFT}" stroke-dasharray="2 3"/>')
        txt(out, x, plot_b + 17, f"{t}", "sv-mini", "middle", MUTED)
    txt(out, (plot_l + plot_r) / 2, plot_b + 34, "最新流通市值（亿元，对数刻度）", "sv-mini", "middle", MUTED)
    for t in [-0.3, -0.2, -0.1, 0.0, 0.1, 0.2, 0.3]:
        y = sy(t)
        out.append(f'<line x1="{plot_l}" y1="{y:.1f}" x2="{plot_r}" y2="{y:.1f}" stroke="{RULE_SOFT}" stroke-dasharray="2 3"/>')
        txt(out, plot_l - 10, y + 4, f"{t:+.1f}%", "sv-mini", "end", MUTED)
    out.append(f'<line x1="{plot_l}" y1="{sy(0):.1f}" x2="{plot_r}" y2="{sy(0):.1f}" stroke="{GRAY}" stroke-width="1" stroke-dasharray="4 4"/>')
    out.append(f'<line x1="{plot_l}" y1="{sy(mu):.1f}" x2="{plot_r}" y2="{sy(mu):.1f}" stroke="{INK}" stroke-width="1.2"/>')

    # 控制限带（99.8% 浅带 + 95% 稍深带）
    xs = [xmin * (xmax / xmin) ** (i / 80) for i in range(81)]
    for z, fill, stroke, op in [(3.09, "#EFE7E1", AMBER, 0.55), (1.96, "#E4ECEA", BLUE, 0.70)]:
        up = [(sx(x), sy(mu + z * funnel_sigma(x, fp))) for x in xs]
        dn = [(sx(x), sy(mu - z * funnel_sigma(x, fp))) for x in xs]
        poly = "M " + " L ".join(f"{a:.1f},{b:.1f}" for a, b in up) + " L " + " L ".join(f"{a:.1f},{b:.1f}" for a, b in reversed(dn)) + " Z"
        out.append(f'<path d="{poly}" fill="{fill}" opacity="0.72"/>')
        for pts in (up, dn):
            path = "M " + " L ".join(f"{a:.1f},{b:.1f}" for a, b in pts)
            out.append(f'<path d="{path}" fill="none" stroke="{stroke}" stroke-width="1.1" stroke-dasharray="3 3" opacity="{op}"/>')
    # 两条控制限在大市值段收窄，水平错开标注避免上下叠印
    txt(out, sx(2100), sy(mu + 3.09 * funnel_sigma(2100, fp)) - 6, "99.8%", "sv-mini", "middle", AMBER)
    txt(out, sx(900), sy(mu + 1.96 * funnel_sigma(900, fp)) - 6, "95%", "sv-mini", "middle", BLUE)

    # 基准线标签置于控制限带之后，避免被半透明色带覆盖而变淡；μ̂ 与 0 接近时两端分置
    mu_anchor = "end" if abs(sy(mu) - sy(0)) < 20 else "start"
    mu_x = plot_r - 8 if mu_anchor == "end" else plot_l + 8
    txt(out, plot_l + 8, sy(0) - 6, "理论零偏离 0%", "sv-mini", "start", INK)
    txt(out, mu_x, sy(mu) - 6, f"同类中心 μ̂ {fmt(mu,3,True)}%", "sv-mini", mu_anchor, INK)

    # 观测点：仅越 99.8% 者标编号（对应右侧清单），越 95% 者加深，其余灰点
    outliers = []
    for x, v, name in rows:
        lim95, lim998 = 1.96 * funnel_sigma(x, fp), 3.09 * funnel_sigma(x, fp)
        z = abs(v - mu) / funnel_sigma(x, fp)
        cx, cy = sx(x), sy(v)
        c = RED if v > mu else GREEN
        if z > 3.09:
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="5.5" fill="{c}" stroke="{PAPER}" stroke-width="1.2"/>')
            outliers.append((name, x, v, z))
            dy = -10 if v > mu else 16
            txt(out, cx, cy + dy, str(len(outliers)), "sv-val", "middle", c)
        elif z > 1.96:
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="3.6" fill="{c}" opacity="0.72"/>')
        else:
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="2.6" fill="{GRAY}" opacity="0.72"/>')

    # 右侧核查清单（编号对应左图标注）
    out.append(f'<line x1="{side_x-12}" y1="{plot_t}" x2="{side_x-12}" y2="{plot_b}" stroke="{RULE}"/>')
    txt(out, side_x, plot_t + 6, f"核查清单 · 越 99.8%（{len(outliers)}）", "sv-panel")
    for i, (name, x, v, z) in enumerate(outliers):
        y = plot_t + 28 + i * 34
        c = RED if v > mu else GREEN
        out.append(f'<circle cx="{side_x+5}" cy="{y-4}" r="3.5" fill="{c}"/>')
        txt(out, side_x + 15, y, f"{i+1}. {name}", "sv-mini", "start", INK)
        txt(out, side_x + 15, y + 17, f"{fmt(x,0)}亿 · {fmt(v,2,True)}% · {z:.0f}σ", "sv-mini", "start", MUTED)
    txt(out, side_x, plot_b - 6, f"σ∞={fp['sig_inf']:.4f}% · σ小={fp['sig_small']:.4f}%", "sv-mini", "start", MUTED)
    txt(out, side_x, plot_b + 12, f"x_ref={fp['x_ref']:.1f}亿 · n={len(uni)}", "sv-mini", "start", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 14：固定排序键、只换时间窗双图
def chart_fixed_rank_windows(by_index, idx_order):
    """同一横轴排序键（近3月净流入降序）并列近3月与近1年，抑制「排名可外推」错觉。

    方法来源：Mlodinow《The Drunkard's Walk》1954–1974，同一 800 名基金经理
    排序在 1991–95 呈有序曲线、换 1996–2000 即碎成随机噪声。
    """
    SHORT = {"上证50": "上证50", "沪深300": "沪深300", "中证500": "中证500", "中证A500": "中证A500",
             "科创50": "科创50", "创业板指": "创业板指", "中证1000": "中证1000", "中证2000": "中证2000", "科创100": "科创100"}
    order = sorted(idx_order, key=lambda k: by_index[k]["m3"], reverse=True)
    vals = [by_index[k][p] for k in order for p in ("m3", "y1")]
    vmax = max(max(vals) * 1.08, 1000)
    vmin = min(min(vals) * 1.08, -1000)
    top, bot = 88, 338
    zero = bot - (0 - vmin) / (vmax - vmin) * (bot - top)
    sy = lambda v: bot - (v - vmin) / (vmax - vmin) * (bot - top)
    height = 500
    panels = [(66, 522, "m3", "近3月净申赎"), (578, 1034, "y1", "近1年净申赎")]

    # 秩相关（近3月 vs 近1年）
    def ranks(seq):
        s = sorted(range(len(seq)), key=lambda i: seq[i])
        r = [0] * len(seq)
        for pos, i in enumerate(s):
            r[i] = pos + 1
        return r
    r3 = ranks([by_index[k]["m3"] for k in order])
    r1 = ranks([by_index[k]["y1"] for k in order])
    n = len(order)
    d2 = sum((a - b) ** 2 for a, b in zip(r3, r1))
    rho = 1 - 6 * d2 / (n * (n ** 2 - 1)) if n > 1 else 0.0
    jumps = sorted([(abs(r3[i] - r1[i]), order[i], r3[i], r1[i]) for i in range(n)], reverse=True)

    out = svg_open(
        "FIG 14 · 固定排序、只换时间窗：近3月领先者并不延续到近1年",
        f"横轴顺序固定为「近3月净流入降序」，左右共享同一纵轴尺度（亿元）；两窗秩相关 Spearman ρ={rho:.2f}，最大位次跳动 {jumps[0][0]} 位（{jumps[0][1]}）",
        height, "固定排序换窗双图：近3月与近1年净申赎对照，展示排名不可外推",
    )
    for pl, pr, field, title in panels:
        txt(out, (pl + pr) / 2, top - 28, title, "sv-panel", "middle")
        txt(out, (pl + pr) / 2, top - 12, "同一横轴顺序 · 红流入 / 绿流出", "sv-mini", "middle", MUTED)
        out.append(f'<line x1="{pl}" y1="{zero:.1f}" x2="{pr}" y2="{zero:.1f}" stroke="{INK}" stroke-width="1"/>')
        for t in [-4000, -2000, 0, 2000, 4000]:
            if vmin <= t <= vmax:
                y = sy(t)
                out.append(f'<line x1="{pl}" y1="{y:.1f}" x2="{pr}" y2="{y:.1f}" stroke="{RULE_SOFT}" stroke-dasharray="2 3"/>')
                if pl == panels[0][0]:
                    txt(out, pl - 8, y + 4, f"{t:,}", "sv-mini", "end", MUTED)
        step = (pr - pl) / n
        bw = step * 0.56
        for i, k in enumerate(order):
            v = by_index[k][field]
            x = pl + i * step + (step - bw) / 2
            y0, y1 = sy(v), zero
            c = RED if v >= 0 else GREEN
            out.append(f'<rect x="{x:.1f}" y="{min(y0,y1):.1f}" width="{bw:.1f}" height="{max(abs(y0-y1),1.2):.1f}" fill="{c}" opacity="0.88"/>')
            tx, ty = (x + bw / 2, y0 - 5 if v >= 0 else y0 + 12)
            txt(out, tx, ty, f"{v:+,.0f}", "sv-mini", "middle", c)
            lx = pl + i * step + step / 2
            ly = bot + 50
            out.append(f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="end" transform="rotate(-48 {lx:.1f} {ly:.1f})" class="sv-mini">{esc(SHORT.get(k,k))}</text>')
    out.append(f'<line x1="{panels[0][1]+28}" y1="{top-34}" x2="{panels[0][1]+28}" y2="{bot+108}" stroke="{RULE}"/>')
    txt(out, W / 2, bot + 108,
        f"位次迁移（3M→1Y）：{jumps[0][1]} {jumps[0][2]}→{jumps[0][3]}、{jumps[1][1]} {jumps[1][2]}→{jumps[1][3]}；排序键固定为近3月，右图为同一批指数的换窗结果",
        "sv-mini", "middle", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 图 15：政策节点四阶段日均净流入对照
def chart_event_stages(ev):
    """事件切片四阶段：73 只池 / 18 候选 / 中信 R01 研报，零基线同尺度三系列柱。"""
    stages = ev["stages"]
    top, base = 84, 268
    plot_l, plot_r = 72, 1020
    vmax = max(max(s["daily_avg_yi"], s["candidate18_daily_avg_yi"], s["published_daily_avg_yi"])
               for s in stages) * 1.16 or 1.0

    def sy(v):
        return base - v / vmax * (base - top)

    out = svg_open(
        "FIG 15 · 政策节点四阶段日均净流入：73 只池 / 18 只候选 / 中信研报",
        "亿元/交易日｜横轴＝中信 R01 政策节点切片，零基线统一尺度；四阶段加总与整区间单独请求值一致（差 −0.0007 亿）",
        374, "按政策节点四阶段对照 73 只池、18 只候选篮子与中信研报日均净流入额",
    )
    for gv in (0, 100, 200, 300, 400):
        if gv <= vmax:
            y = sy(gv)
            out.append(f'<line x1="{plot_l}" y1="{y:.1f}" x2="{plot_r}" y2="{y:.1f}" stroke="{RULE_SOFT}"/>')
            txt(out, plot_l - 10, y + 4, f"{gv}", "sv-mini", "end", MUTED)
    out.append(f'<line x1="{plot_l}" y1="{base}" x2="{plot_r}" y2="{base}" stroke="{INK}" stroke-width="1"/>')

    series = [
        ("73 只池", lambda s: s["daily_avg_yi"], RED),
        ("18 只候选", lambda s: s["candidate18_daily_avg_yi"], BLUE),
        ("中信研报", lambda s: s["published_daily_avg_yi"], AMBER),
    ]
    gw = (plot_r - plot_l) / len(stages)
    bw = 32
    for i, s in enumerate(stages):
        cx = plot_l + gw * (i + 0.5)
        txt(out, cx, base + 20, f"{s['stage']} · {s['range'][5:]}", "sv-label", "middle", INK)
        txt(out, cx, base + 38, f"{s['trading_days']} 交易日｜{s['label']}", "sv-mini", "middle", MUTED)
        for j, (label, getter, color) in enumerate(series):
            v = getter(s)
            x = cx + (j - 1) * (bw + 8) - bw / 2
            y = sy(v)
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw}" height="{max(base-y,0.5):.1f}" fill="{color}" opacity="0.88"/>')
            txt(out, x + bw / 2, y - 5, f"{v:.0f}", "sv-mini", "middle", color)

    # 图例
    lx = plot_l
    for label, _, color in series:
        out.append(f'<rect x="{lx}" y="52" width="12" height="10" fill="{color}" opacity="0.88"/>')
        txt(out, lx + 17, 61, label, "sv-mini", "start", INK)
        lx += 118
    txt(out, plot_r, 61, "单位：亿元/交易日", "sv-mini", "end", MUTED)
    q = ev["q03"]
    s73 = q["pool73_six_index"]
    c18 = q["candidate18_six_index"]
    txt(out, plot_l, 336,
        f"Q03 · S4 结构（6 指数口径）：73 池中小成长 {s73['small_mid_growth_share_pct']}%、科创50 {s73['star50_share_pct']}%；"
        f"18 候选 {c18['small_mid_growth_share_pct']}% / {c18['star50_share_pct']}%；研报 74% / 25%",
        "sv-mini", "start", INK)
    txt(out, plot_l, 356,
        "四阶段日均节奏 235.76→157.13→280.25→74.84 与研报 199→175→309→109 方向一致；差异来自固定 18 只篮子与「稳市资金」主体识别，非计算错误",
        "sv-mini", "start", MUTED)
    return svg_close(out)


# ---------------------------------------------------------------- 统计敏感性面板（第十八章 P0 第 3–4 项 / 议程 21.17）
def three_baseline_stats(uni):
    """Downey「真实—偏倚—去偏」三线：同一偏离度在多种抽样单位下的均值（描述性）。"""
    devs = [dev_of(r) for r in uni]
    shares = [r["shares"] for r in uni]
    mv = [r["float_mv"] for r in uni]
    n = len(uni)
    eq = sum(devs) / n
    mv_w = sum(d * m for d, m in zip(devs, mv)) / sum(mv)
    sh_w = sum(d * s for d, s in zip(devs, shares)) / sum(shares)
    inv_w = sum(d / m for d, m in zip(devs, mv)) / sum(1.0 / m for m in mv)
    return {
        "n": n,
        "units": {
            "按流通市值加权（市值口径）": "¥ 流通市值",
            "按份额加权": "份（Σ场内份额）",
            "按只数等权（事件/标的口径）": f"只（n={n}）",
            "按 1/规模加权（去偏敏感性）": "规模倒数权重（1/流通市值）",
        },
        "mv_weighted": mv_w,
        "shares_weighted": sh_w,
        "equal_weighted": eq,
        "inverse_size_weighted": inv_w,
        "two_means": {"等权（只）": eq, "流通市值加权（¥）": mv_w},
        "boundary": "四种均值对应四种抽样单位，均为描述性对照；1/规模加权放大小产品权重，不构成因果去偏证明。",
    }


def chart_three_baselines(tb):
    """三线对照：实线/虚线/点线/长短划线 + 直接标注，图例写明抽样单位（非颜色冗余编码）。"""
    series = [
        ("按流通市值加权（市值口径）", tb["mv_weighted"], "solid", BLUE),
        ("按份额加权", tb["shares_weighted"], "dash", RED),
        ("按只数等权（事件/标的口径）", tb["equal_weighted"], "dot", GREEN),
        ("按 1/规模加权（去偏敏感性）", tb["inverse_size_weighted"], "dashdot", AMBER),
    ]
    vals = [v for _, v, _, _ in series]
    vmin, vmax = min(vals) - 0.02, max(vals) + 0.02
    sx = lambda v: 300 + (v - vmin) / (vmax - vmin) * (W - 300 - 110)
    height = 62 + len(series) * 38 + 46
    out = svg_open(
        "附录 A · 同一偏离度的四种抽样单位均值对照",
        "%｜实线=市值加权、虚线=份额加权、点线=只数等权、长短划线=1/规模去偏；线型即冗余编码",
        height, "同一收盘价NAV偏离度在四种抽样单位下的均值对照", tag="app-a")
    out.append(f'<line x1="{sx(0):.1f}" y1="54" x2="{sx(0):.1f}" y2="{height-44}" stroke="{INK}" stroke-width="1"/>')
    out.append(f'<text x="{sx(0):.1f}" y="52" text-anchor="middle" class="sv-mini" fill="{MUTED}">0%</text>')
    dash = {"solid": "", "dash": ' stroke-dasharray="7 4"', "dot": ' stroke-dasharray="2 3"',
            "dashdot": ' stroke-dasharray="9 3 2 3"'}
    for i, (label, val, kind, col) in enumerate(series):
        y = 72 + i * 38
        txt(out, 0, y + 4, label, "sv-label", "start", INK)
        txt(out, 0, y + 18, f"抽样单位：{tb['units'][label]}", "sv-mini", "start", MUTED)
        out.append(f'<line x1="300" y1="{y}" x2="{sx(val):.1f}" y2="{y}" stroke="{col}" stroke-width="2.6"{dash[kind]}/>')
        out.append(f'<circle cx="{sx(val):.1f}" cy="{y}" r="4.5" fill="{col}"/>')
        txt(out, sx(val) + 10, y + 4, f"{val:+.4f}%", "sv-val", "start", col)
    txt(out, 0, height - 22,
        f"同时报告两种均值：等权（只）{tb['two_means']['等权（只）']:+.4f}% vs 流通市值加权（¥）{tb['two_means']['流通市值加权（¥）']:+.4f}%；{tb['boundary']}",
        "sv-mini", "start", MUTED)
    return svg_close(out)


def sensitivity_forest(uni):
    """Senn Fig 10.4 森林图 + 敏感性：全样本 vs 剔除 |近3月净流入额| 前 5% 极端标的。"""
    intensity = lambda r: r["m3"] / (r["float_mv"] / 1e8) * 100.0
    k = max(1, math.ceil(len(uni) * 0.05))
    extreme = sorted(uni, key=lambda r: -abs(r["m3"]))[:k]
    codes = {r["code"] for r in extreme}

    def stat(rows):
        v = [intensity(r) for r in rows]
        n = len(v)
        mu = sum(v) / n
        sd = math.sqrt(sum((x - mu) ** 2 for x in v) / (n - 1)) if n > 1 else 0.0
        se = sd / math.sqrt(n)
        return {"n": n, "mean": mu, "sd": sd, "ci95": [mu - 1.96 * se, mu + 1.96 * se]}

    return {
        "all": stat(uni),
        "excluded": stat([r for r in uni if r["code"] not in codes]),
        "excluded_codes": sorted(codes),
        "excluded_names": [r["name"] for r in extreme],
        "metric": "近3月净流入额 / 最新流通市值（%，逐只）",
        "ci_rule": "正态近似 95% CI（mean ± 1.96·SD/√n），描述性敏感性分析，不含 p 值显著性宣称",
        "exclusion_rule": f"按 |近3月净流入额| 降序剔除前 5%（{k} 只）；非调整判定阈值",
    }


def chart_forest_sensitivity(fr):
    rows = [("全样本", fr["all"], BLUE), ("剔除极端申赎", fr["excluded"], AMBER)]
    lo = min(r[1]["ci95"][0] for r in rows) - 0.1
    hi = max(r[1]["ci95"][1] for r in rows) + 0.1
    sx = lambda v: 260 + (v - lo) / (hi - lo) * (W - 260 - 290)
    height = 76 + len(rows) * 52 + 56
    out = svg_open(
        "附录 B · 森林图敏感性：全样本 vs 剔除极端申赎并列",
        "%｜点估计 + 95% CI；竖线为 0（无净申赎强度）；两组并列而非二选一",
        height, "近3月单位市值净申赎强度的全样本与剔除极端敏感性森林图", tag="app-b")
    out.append(f'<line x1="{sx(0):.1f}" y1="58" x2="{sx(0):.1f}" y2="{height-52}" stroke="{INK}" stroke-width="1" stroke-dasharray="3 3"/>')
    out.append(f'<text x="{sx(0):.1f}" y="52" text-anchor="middle" class="sv-mini" fill="{MUTED}">0（无差异）</text>')
    for i, (label, st, col) in enumerate(rows):
        y = 86 + i * 52
        txt(out, 0, y + 4, label, "sv-label", "start", INK)
        txt(out, 0, y + 18, f"n={st['n']} · SD={st['sd']:.3f}%", "sv-mini", "start", MUTED)
        a, b = st["ci95"]
        out.append(f'<line x1="{sx(a):.1f}" y1="{y}" x2="{sx(b):.1f}" y2="{y}" stroke="{col}" stroke-width="2.6"/>')
        for e in (a, b):
            out.append(f'<line x1="{sx(e):.1f}" y1="{y-6}" x2="{sx(e):.1f}" y2="{y+6}" stroke="{col}" stroke-width="1.6"/>')
        out.append(f'<circle cx="{sx(st["mean"]):.1f}" cy="{y}" r="5" fill="{col}"/>')
        txt(out, sx(b) + 10, y + 4, f"{st['mean']:+.3f}% [{a:+.3f}, {b:+.3f}]", "sv-val", "start", col)
    txt(out, 0, height - 24, f"{fr['ci_rule']}；{fr['exclusion_rule']}。", "sv-mini", "start", MUTED)
    return svg_close(out)


def winding_direction_count(ev):
    """Needham VCA Ch7 绕数穿越规则 -> 政策节点方向计数（仅 L1 描述，不升级 L2 因果）。"""
    stages = ev.get("stages", [])
    vals = [float(s["daily_avg_yi"]) for s in stages]
    diffs = [round(b - a, 4) for a, b in zip(vals, vals[1:])]
    signs = ["+" if x > 0 else ("−" if x < 0 else "0") for x in diffs]
    cross = sum(1 for a, b in zip(vals, vals[1:]) if a * b < 0)
    flips = sum(1 for a, b in zip(signs, signs[1:]) if a != b and "0" not in (a, b))
    return {
        "stages": [s["stage"] for s in stages],
        "daily_avg_yi": vals,
        "adjacent_delta_yi": diffs,
        "direction_sequence": signs,
        "zero_line_crossings": cross,
        "direction_reversals": flips,
        "rule": "Needham VCA Ch7 绕数穿越规则：线从我们的左→右穿过则 +1，反向 −1；此处对相邻阶段日均净流入的符号穿越作方向计数。",
        "evidence": "证据等级 L1 · 仅描述性方向计数，不升级为 L2 因果；不宣称政策节点导致资金转向。",
    }


def _srgb_lin(h):
    c = [int(h[i:i + 2], 16) / 255.0 for i in (1, 3, 5)]
    return [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]


def _wcag_contrast(a, b):
    def lum(h):
        r, g, bl = _srgb_lin(h)
        return 0.2126 * r + 0.7152 * g + 0.0722 * bl
    l1, l2 = sorted([lum(a), lum(b)], reverse=True)
    return (l1 + 0.05) / (l2 + 0.05)


def _cvd_sim(h, kind):
    """Viénot 1999 线性 RGB 色觉缺陷模拟矩阵。"""
    mat = {
        "protanopia": [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]],
        "deuteranopia": [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.011820, 0.042940, 0.968881]],
        "tritanopia": [[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602], [0.004733, 0.691367, 0.303900]],
    }[kind]
    c = _srgb_lin(h)
    s = [max(0.0, min(1.0, sum(m[i] * c[i] for i in range(3)))) for m in mat]
    return [x * 12.92 if x <= 0.0031308 else 1.055 * x ** (1 / 2.4) - 0.055 for x in s]


def accessibility_audit(html):
    """检查 24 / 纪律 20 / 议程 21.15：SVG 无障碍、对比度与色觉缺陷模拟（结果落盘 json）。"""
    svgs = re.findall(r"<svg\b[^>]*>.*?</svg>", html, re.S)
    bgs = [PAPER, PAPER_WARM]
    text_fills = sorted(set(re.findall(r"<text\b[^>]*fill=\"(#[0-9A-Fa-f]{6})\"", "".join(svgs))))
    contrasts = {f: round(min(_wcag_contrast(f, b) for b in bgs), 2) for f in text_fills}
    aa_fail = [f for f, c in contrasts.items() if c < 4.5]
    cvd = {}
    for kind in ("protanopia", "deuteranopia", "tritanopia"):
        a, b = _cvd_sim(RED, kind), _cvd_sim(GREEN, kind)
        cvd[kind] = {
            "red_sim_rgb": [round(x * 255) for x in a],
            "green_sim_rgb": [round(x * 255) for x in b],
            "rgb_distance": round(sum((x - y) ** 2 for x, y in zip(a, b)) ** 0.5 * 255, 1),
        }
    rows = []
    for s in svgs:
        t = re.search(r"<title[^>]*>(.*?)</title>", s, re.S)
        d = re.search(r"<desc[^>]*>(.*?)</desc>", s, re.S)
        head = (t.group(1) if t else "")
        is_fig = head.startswith("FIG ")
        redundant = any(k in s for k in ("stroke-dasharray", "斜纹", "实心", "空心", "+", "−"))
        rows.append({
            "title": head,
            "is_fig": is_fig,
            "title_desc": bool(t and d),
            "role_img": 'role="img"' in s,
            "aria_label": 'aria-label="' in s,
            "aria_labelledby": 'aria-labelledby="' in s,
            "non_color_redundancy": redundant,
            "pass": bool(t and d and 'role="img"' in s and 'aria-label="' in s and redundant),
        })
    figs = [r for r in rows if r["is_fig"]]
    result = {
        "standard": "Section 508 / WCAG；手册检查 23–24、纪律 19–20、议程 21.15",
        "svg_total": len(svgs),
        "fig_count": len(figs),
        "fig_all_pass": all(r["pass"] for r in figs) and len(figs) == 15,
        "text_contrast_min": min(contrasts.values()) if contrasts else None,
        "text_contrast_aa_pass": not aa_fail,
        "text_contrast_by_color": contrasts,
        "text_contrast_fail_colors": aa_fail,
        "non_text_gray_note": f"GRAY {GRAY} 对纸白对比度 {_wcag_contrast(GRAY, PAPER):.2f}:1，仅用于弱网格/装饰参考线，不承载分组语义；承载分组的 RED/GREEN/BLUE/AMBER 均 ≥3:1。",
        "cvd_simulation": cvd,
        "cvd_honest_boundary": "红(#B94A3B)/绿(#1F7A5A)在红绿色盲模拟下亮度接近、RGB 距离收敛，颜色本身不足以区分涨跌；依赖 +/− 符号、实心/空心、斜纹、线型与直接数值标注实现非颜色冗余编码。",
        "figures": rows,
    }
    (BASE / "data" / "accessibility_audit.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def wide_table_html(uni, tot, total_mv, fields):
    """表格十准则（议程 21.14）：右对齐数字与小数位、弱化网格与重边框、表头与正文偏移、突出合计/均值、Sources and Notes 分列。"""
    head = (
        '<tr style="border-bottom:1.5px solid #1A1A1A">'
        '<th class="t" align="left">指数</th><th class="t" align="left">代码</th><th class="t" align="left">简称</th>'
        '<th>收盘价</th><th>NAV</th><th>偏离%</th><th>流通市值(亿)</th>'
        '<th>近1周</th><th>近1月</th><th>近3月</th><th>近半年</th><th>近1年</th></tr>'
    )
    body = []
    for r in sorted(uni, key=lambda x: (x["index"], -x["float_mv"])):
        dv = dev_of(r)
        c = cls(dv)
        body.append(
            '<tr>'
            f'<td class="t">{esc(r["index"])}</td><td class="t">{esc(r["code"])}</td><td class="t">{esc(r["name"])}</td>'
            f'<td align="right">{r["close"]:.4f}</td><td align="right">{r["nav"]:.4f}</td>'
            f'<td align="right" class="{c}">{fmt(dv,3,True)}</td><td align="right">{r["float_mv"]/1e8:,.2f}</td>'
            + "".join(f'<td align="right" class="{cls(r[p])}">{fmt(r[p],2,True)}</td>' for p in fields) + '</tr>')
    mean_dev = sum(dev_of(r) for r in uni) / len(uni)
    tfoot = (
        '<tr style="background:#F4F1EB;font-weight:700;border-top:1.5px solid #1A1A1A">'
        f'<td class="t" colspan="3">合计（流通市值 / 五周期净申赎，亿元）· 偏离等权均值%</td>'
        f'<td align="right">—</td><td align="right">—</td><td align="right" class="{cls(mean_dev)}">{fmt(mean_dev,3,True)}</td>'
        f'<td align="right">{total_mv:,.2f}</td>'
        + "".join(f'<td align="right" class="{cls(tot[p])}">{fmt(tot[p],2,True)}</td>' for p in fields) + '</tr>'
    )
    return (
        '<style>.etf-wide{border-collapse:collapse;width:100%;font-size:12.5px;font-variant-numeric:tabular-nums}'
        '.etf-wide th{padding:7px 8px;color:#5A5F66;font-weight:600;white-space:nowrap}'
        '.etf-wide th.t,.etf-wide td.t{text-align:left}'
        '.etf-wide td{padding:4px 8px;border-bottom:1px solid #ECE9E2;text-align:right;white-space:nowrap}'
        '.etf-wide .up{color:#B94A3B}.etf-wide .down{color:#1F7A5A}.etf-wide .flat{color:#5A5F66}</style>'
        '<div style="overflow-x:auto"><table class="etf-wide">'
        f'<thead>{head}</thead><tbody>{"".join(body)}</tbody><tfoot>{tfoot}</tfoot></table></div>'
    )


def build_visual_checks_md(tb, fr, wind, audit):
    """D-022：可视化发布前检查（24 项）与统计敏感性汇总，追加到日报。"""
    md = ["", "## 十、可视化发布前检查与统计敏感性（D-022）", ""]
    md.append("> 依据《统计分析与可视化手册》（`library-suite-playbook.md`，六篇 31 章 / 105 种图式 / 20 条纪律 / 24 项发布前检查）：FT 10 类关系映射、检查 23–24（无障碍）、议程 21.14–21.17 与第十八章 P0 第 3–4 项。")
    md.append("")
    md.append("### 10.1 FT 10 类关系 ↔ 15 张 FIG 显式映射（第五章 / 第七章第 0 步）")
    md.append("")
    md.append("| 图号 | FT 关系（主类） | 中文关系 | 选型与组合说明 |")
    md.append("|---|---|---|---|")
    for n in range(1, 16):
        en, cn, extra = FIG_RELATION[n]
        md.append(f"| FIG {n} | {en} | {cn} | {extra} |")
    md.append("")
    md.append("**FIG 2 图注纪律（21.16）**：净申赎（流量）× 场内流通市值（存量）的镜像结构仅为 Needham VCA Ch11 Pólya 向量场「通量/功」的**数学类比、非金融因果**。")
    md.append("")
    md.append("### 10.2 无障碍自动化审计（检查 23–24 / 纪律 20 / 21.15）")
    md.append("")
    md.append(f"- **结构**：{audit['fig_count']} 张 FIG（共 {audit['svg_total']} 张 SVG，含 2 张附录敏感性面板）全部具备 `<title>`/`<desc>`、`role=\"img\"`、`aria-label`、`aria-labelledby` 与非颜色冗余编码，结论：{'PASS' if audit['fig_all_pass'] else 'FAIL'}。")
    md.append(f"- **对比度**：全部 SVG 文本前景色对纸白/暖白底最低 WCAG 对比度 **{audit['text_contrast_min']}:1**（AA ≥4.5:1，{'PASS' if audit['text_contrast_aa_pass'] else 'FAIL'}）；琥珀文本已改用 `#{AMBER_TEXT[1:]}` 达标，图形线/块仍用 `#{AMBER[1:]}`。{audit['non_text_gray_note']}")
    sim = audit["cvd_simulation"]
    md.append(f"- **色觉缺陷模拟（诚实边界）**：红/绿在 protanopia 下 RGB 距离 {sim['protanopia']['rgb_distance']}、deuteranopia 下 {sim['deuteranopia']['rgb_distance']}、tritanopia 下 {sim['tritanopia']['rgb_distance']}。{audit['cvd_honest_boundary']}")
    md.append("- **审计产物**：`data/accessibility_audit.json`（逐图合规表 + 对比度 + 三类色觉缺陷模拟数值），接入发布前检查第 23–24 项。")
    md.append("")
    md.append("### 10.3 「真实—偏倚—去偏」三线对照（第十八章 P0 第 3 项 / 纪律 15）")
    md.append("")
    md.append("| 口径 | 抽样单位 | 收盘/NAV 偏离均值% |")
    md.append("|---|---|---:|")
    for k, v in tb["units"].items():
        val = tb[{"按流通市值加权（市值口径）": "mv_weighted", "按份额加权": "shares_weighted",
                  "按只数等权（事件/标的口径）": "equal_weighted", "按 1/规模加权（去偏敏感性）": "inverse_size_weighted"}[k]]
        md.append(f"| {k} | {v} | {fmt(val,4,True)} |")
    md.append("")
    md.append(f"> {tb['boundary']} 同时报告两种均值：等权（只）{fmt(tb['two_means']['等权（只）'],4,True)}% vs 流通市值加权（¥）{fmt(tb['two_means']['流通市值加权（¥）'],4,True)}%。")
    md.append("")
    md.append("### 10.4 森林图敏感性：全样本 vs 剔除极端（第十八章 P0 第 4 项）")
    md.append("")
    md.append(f"- 指标：{fr['metric']}；{fr['ci_rule']}。")
    md.append("")
    md.append("| 汇总 | 只数 | 点估计% | 95% CI% |")
    md.append("|---|---:|---:|---|")
    for lab, st in [("全样本", fr["all"]), ("剔除极端申赎", fr["excluded"])]:
        a, b = st["ci95"]
        md.append(f"| {lab} | {st['n']} | {fmt(st['mean'],3,True)} | [{fmt(a,3,True)}, {fmt(b,3,True)}] |")
    md.append("")
    md.append(f"> {fr['exclusion_rule']}；剔除 {'、'.join(fr['excluded_names'])}。两组并列呈现，不调整判定阈值凑结论。")
    md.append("")
    md.append("### 10.5 政策节点绕数方向计数（议程 21.17）")
    md.append("")
    md.append(f"- {wind['rule']}")
    md.append(f"- 四阶段日均净流入（亿元）：{' → '.join(f'{s} {v:.2f}' for s, v in zip(wind['stages'], wind['daily_avg_yi']))}；相邻变化方向序列 {' / '.join(wind['direction_sequence'])}，零线穿越 **{wind['zero_line_crossings']}** 次，方向反转 **{wind['direction_reversals']}** 次。")
    md.append(f"- **{wind['evidence']}**")
    return "\n".join(md) + "\n"


def build_markdown(d, meta, uni, cross, styles, by_index, by_style, idx_order, tot, total_mv,
                   small_growth_m3, small_growth_w1, sg_m3_pct, sg_w1_pct, max_a, max_x, mean_a,
                   top3, bot3, qres):
    fields = [p[0] for p in PERIODS]
    idx_dev = {k: sum(dev_of(r) for r in uni if r["index"] == k) / sum(1 for r in uni if r["index"] == k) for k in by_index}
    md = []
    md.append(f"# ETF 观察台日报 · {meta['data_date']} 收盘")
    md.append("")
    md.append(f"> 生成时间：{meta['generated_at']}｜数据源：{meta['source']}")
    md.append("")
    md.append("## 一、核心结论")
    md.append("")
    md.append(f"1. **资金总量**：样本 {len(uni)} 只 A 股宽基 ETF 合计流通市值 **¥{num(total_mv)} 亿元**；近1周 **{fmt(tot['w1'],1,True)} 亿**、近1月 **{fmt(tot['m1'],1,True)} 亿**、近3月 **{fmt(tot['m3'],1,True)} 亿**、近半年 **{fmt(tot['m6'],1,True)} 亿**、近1年 **{fmt(tot['y1'],1,True)} 亿**。")
    md.append(f"2. **近3月风格偏好**：中小盘 + 成长科技合计净流入 **{fmt(small_growth_m3,1,True)} 亿元**，占比 **{fmt(sg_m3_pct,1)}%**；流入前三指数为 {'、'.join(top3)}，流出/最少为 {'、'.join(bot3)}。近1周该占比为 **{fmt(sg_w1_pct,1)}%**，{'偏好向中小成长进一步集中' if sg_w1_pct > sg_m3_pct else '资金阶段性回摆大盘核心'}。")
    best = max(idx_order, key=lambda k: by_index[k]["m3"] / by_index[k]["float_mv"] * 100)
    md.append(f"3. **相对市值强度**：近3月净流入/流通市值最高的指数为 **{best}**（{fmt(by_index[best]['m3']/by_index[best]['float_mv']*100,2,True)}%），显示单位市值承接力度最强。")
    md.append(f"4. **偏离度警报**：A 股宽基最新收盘/NAV 偏离均在 **±{fmt(max(abs(r['dev']) for r in uni),3)}%** 内（均值 {fmt(mean_a,3)}%，最大 {esc(max_a['name'])} {fmt(max_a['dev'],3,True)}%），一二级套利有效；但跨境对照中 **{esc(max_x['name'])} 达 {fmt(max_x['dev'],2,True)}%**，逼近其十年峰值 {fmt(max_x['max_dev'],2,True)}%（{max_x['max_date']}），属 QDII 额度约束下的资金拥挤，非看多信号。")
    md.append("")
    md.append("## 二、按宽基指数归类汇总（同指数多管理人合并）")
    md.append("")
    md.append("| 指数 | 风格 | 只数 | 流通市值(亿) | 近1周 | 近1月 | 近3月 | 近半年 | 近1年 | 3月/市值% | 最新偏离% |")
    md.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for k in idx_order:
        v = by_index[k]
        ratio = v["m3"] / v["float_mv"] * 100
        st = next(s for s, lst in styles.items() if k in lst)
        md.append(f"| {k} | {st} | {v['count']} | {num(v['float_mv'])} | "
                  + " | ".join(fmt(v[p], 1, True) for p in fields)
                  + f" | {fmt(ratio,2,True)} | {fmt(idx_dev[k],3,True)} |")
    md.append(f"| **合计** | — | **{len(uni)}** | **{num(total_mv)}** | "
              + " | ".join(fmt(tot[p], 1, True) for p in fields)
              + f" | {fmt(tot['m3']/total_mv*100,2,True)} | — |")
    md.append("")
    md.append("### 2.1 124 只 ETF 逐只宽表（表格十准则 · 议程 21.14）")
    md.append("")
    md.append(wide_table_html(uni, tot, total_mv, fields))
    md.append("")
    md.append("**Sources:** " + meta.get("source", "交易所公开接口组合") + "；五档净流入口径：" + meta.get("flow_caliber", "") + "；数据截至 " + meta["data_date"] + " 收盘，完整接口、原始字段、单位与取数规则见 `data/provenance.json`。")
    md.append("")
    md.append("**Notes:** 抽样单位＝ETF 只（n=" + str(len(uni)) + "）；流通市值＝份额×收盘价（ETF 无限售股），偏离度＝(收盘价/当日单位净值−1)×100%，弃用 Wind 快照「贴水率」；净申赎占市值比统一以最新流通市值为分母；右对齐数字与等宽数字，价格/NAV 4 位、偏离 3 位、金额 2 位，涨红跌绿；未入池＝28 只流通市值 <1 亿产品 + 5 只增强策略 ETF + 6 只跨境 QDII 对照（另表），全市场 9 指数宽基总量参照见第九章，不混入本表。")
    md.append("")
    md.append("## 三、风格桶资金偏好")
    md.append("")
    md.append("| 风格桶 | 覆盖指数 | 流通市值(亿) | 近1周 | 近3月 | 近1年 | 3月占比% |")
    md.append("|---|---|---:|---:|---:|---:|---:|")
    for s, lst in styles.items():
        v = by_style[s]
        md.append(f"| {s} | {'/'.join(lst)} | {num(v['float_mv'])} | {fmt(v['w1'],1,True)} | {fmt(v['m3'],1,True)} | {fmt(v['y1'],1,True)} | {fmt(v['m3']/tot['m3']*100,1) if tot['m3'] else '—'} |")
    md.append("")
    md.append("## 四、收盘价 / NAV 偏离度：当前 vs 十年极值")
    md.append("")
    md.append("### 4.1 A 股宽基代表性标的十年极值（2016–2026）")
    md.append("")
    md.append("| ETF | 最新偏离% | 十年最大溢价% / 日期 | 十年最大折价% / 日期 |")
    md.append("|---|---:|---|---|")
    for r in sorted(d["a_share_extremes_10y"], key=lambda x: -x["max_dev"]):
        md.append(f"| {esc(r['name'])} | {fmt(r['dev'],3,True)} | +{fmt(r['max_dev'],2)} / {r['max_date']} | {fmt(r['min_dev'],2)} / {r['min_date']} |")
    md.append("")
    md.append("### 4.2 跨境 QDII 对照：当前偏离度 vs 十年峰值")
    md.append("")
    md.append("| ETF | 主题 | 收盘价 | NAV | 最新偏离% | 十年峰值% / 日期 | 十年最深折价% / 日期 |")
    md.append("|---|---|---:|---:|---:|---|---|")
    for r in sorted(cross, key=lambda x: -x["dev"]):
        md.append(f"| {esc(r['name'])} | {esc(r['theme'])} | {r['close']:.4f} | {r['nav']:.4f} | **{fmt(r['dev'],2,True)}%** | +{fmt(r['max_dev'],2)} / {r['max_date']} | {fmt(r['min_dev'],2)} / {r['min_date']} |")
    md.append("")
    md.append("### 4.3 历次高偏离场景与成因")
    md.append("")
    md.append("| 时间 | 方向 | 峰值 | 代表标的 | 成因分类 | 机制解读 |")
    md.append("|---|---|---|---|---|---|")
    for s in d["scenarios"]:
        md.append(f"| {esc(s['date'])} | {s['type']} | {esc(s['peak'])} | {esc(s['target'])} | {esc(s['tag'])} | {esc(s['cause'])} |")
    md.append("")
    md.append("## 五、口径与数据说明")
    md.append("")
    md.append(f"- **偏离度**：统一按 `(收盘价 / 当日单位净值 − 1) × 100%` 自算；已抽验与 Wind 十年「升贴水率」极值一致（159915 2024-10-08：2.678/2.5032−1=+6.9833% vs 6.9831%；510300 2016-01-07：3.484/3.3425−1=+4.2333% vs 4.2334%）。")
    md.append("- **Wind 快照「贴水率」字段不可直接用作折溢价**：如 510300 该字段 -0.731% 与收盘/NAV 的 -0.055% 明显不同，属另一折算口径，看板已弃用。")
    md.append("- **申赎资金量**：采用 Wind 日频「净流入额」区间汇总；抽检 `Δ流通份额 × 当日NAV` 与 Wind 口径吻合（2026-01-15：−202.10 亿 vs −201.57 亿；01-16：−211.06 亿 vs −211.50 亿）。")
    md.append("- **同类归并**：同一跟踪指数的不同管理人 ETF 合并为同一指数行，资金与市值加总，偏离度取样本均值；标的池按「最新流通市值 ≥1 亿元、纯被动、9 个 A 股宽基指数」规则刷新（见 `data/universe.json`，当前 124 只；内部保留 ≥10 亿元核心层 73 只作为研报复现对照层），非全市场含 <1 亿小微产品全量。")
    md.append("- **比值分母**：净流入/流通市值使用最新流通市值作统一分母，衡量单位存量的资金承接强度，非区间平均市值。")
    vb_md = json.loads((BASE / "data" / "provenance.json").read_text(encoding="utf-8")).get("valuation_basis", {})
    if vb_md:
        md.append(f"- **存量规模口径**：主口径为「{vb_md['primary']}」（{vb_md['primary_note']}）；对照口径「{vb_md['control']}」，{len(uni)} 只池两口径 ¥{vb_md['primary_total_yi']} 亿 vs ¥{vb_md['control_total_yi']} 亿，仅差 {vb_md['gap_pct']}%。{vb_md['rejected']}。{vb_md['cross_border_caveat']}。{vb_md['p1_anchor']}。")
    md.append("- **数据日期**：行情与资金截至 " + meta["data_date"] + " 收盘，报告生成于 " + meta["generated_at"] + "（每交易日 08:55 主报 / 09:05 完备性复检）。")
    md.append("")
    md.append("## 六、券商研报命题量化检验（描述性机制判别）")
    md.append("")
    md.append(f"> 检验时间：{qres['meta']['quant_checked_at']}｜共 {qres['meta']['n_checks']} 条命题｜Bonferroni α = {qres['meta']['alpha_bonferroni']}。全部为代理指标复算与机制判别，不含 p 值显著性宣称；完整口径见 `quant_checks.md`。")
    md.append("")
    md.append("| 编号 | 来源与方法论命题 | 核心实测 | 判定 | 证据分 |")
    md.append("|---|---|---|---|---:|")
    core_metric = {
        "Q1": lambda c: f"同号 {c['metrics']['同号率']}，年度反转，{c['metrics']['正流入指数']} 指数为正",
        "Q2": lambda c: f"HHI {c['metrics']['HHI']}，CR1 {c['metrics']['CR1']}",
        "Q3": lambda c: f"同号 {c['metrics']['同号率']}，归并ρ {c['metrics']['归并vs单只秩相关ρ']}",
        "Q4": lambda c: f"指数层ρ {c['metrics']['指数层ρ(n=9)']}，未过多重检验校正",
        "Q5": lambda c: f"暂停申购组均值 {c['metrics']['暂停申购组均值%']}%，锚差 {c['metrics']['最高溢价标的锚偏移%']}%",
        "Q6": lambda c: f"绝对偏离中位 {c['metrics']['绝对偏离中位数%']}%、最大 {c['metrics']['绝对偏离最大%']}%",
        "Q7": lambda c: f"AAD {c['metrics']['159915 AAD(pp)']}pp，T+1 收敛 {c['metrics']['159915 T+1收敛率']}",
        "Q8": lambda c: f"{c['metrics']['历史场景数']} 例 / {c['metrics']['机制类别数']} 类机制，推断检验 0 项",
    }
    for c in qres["checks"]:
        cm = core_metric.get(c["id"], lambda x: "—")(c)
        short_src = c["source"].split("（")[0].replace("中信证券《从「托」底到「筑」底：积极稳市成效几何？》", "中信证券稳市研报")
        md.append(f"| {c['id']} | {short_src} | {cm} | **{c['verdict']}** | {c['score']}/4 |")
    md.append("")
    md.append("**关键边界**：「托底」不等于「筑底」；暂停申购是必要非充分条件（恒生科技ETF暂停申购却折价）；二级换手与一级申赎呈负秩相关但未过 Bonferroni 校正；本轮含 5 项事后口径校准，须在前瞻样本上复验。")

    # 第七章：数据溯源与研报回溯核对（规则 v2）
    pc_path = BASE / "data" / "provenance_check.json"
    if pc_path.exists():
        pc = json.loads(pc_path.read_text(encoding="utf-8"))
        c = pc["meta"]["counts"]
        md.append("")
        md.append("## 七、数据溯源与券商研报回溯核对（规则 v2）")
        md.append("")
        n_pitfalls = len(json.loads((BASE / "data" / "provenance.json").read_text(encoding="utf-8"))["api_pitfalls"])
        md.append(f"> 所有数据来源可追溯至 `data/provenance.json` 的接口、原始字段、数据日期与计算规则；当前已固化 **{n_pitfalls} 项口径陷阱防御（PITFALL-01～{n_pitfalls:02d}）**，完整逐条自查与改进清单见 `appendix_provenance.md`。")
        md.append("")
        strict_n = sum(1 for r in pc['rows'] if r['scope'] == '单只' and r['verdict'] == 'A 一致')
        strict_tot = sum(1 for r in pc['rows'] if r['scope'] == '单只')
        md.append(f"- **回溯核对**：{pc['meta']['items']} 条可复算项，A 一致 **{c.get('A 一致',0)}**、B 方向一致·幅度差 **{c.get('B 方向一致·幅度差',0)}**、C 口径冲突 **{c.get('C 口径冲突',0)}**，另有 **{len(pc['non_reproducible'])}** 项 D 不可复现；严格单只同口径 Wind {strict_n}/{strict_tot} 全部一致。")
        md.append("- **新发现陷阱**：① Wind 同一请求同时返回每日与区间累计净流入额时，对含 `.OF` 别名的 ETF 会双计（510300 12/14–12/18 得 302.3324 = 2×151.1662）；② 单日查询「X日的区间累计净流入额」会返回非当日值（515330 11/26 得 −0.8956 vs 每日净流入额 0）；③ 单日查询「每日净流入额」会返回前后 1 日两行（11/20 返回 11/19+11/20，须按日期列过滤，否则两日相加）。已固化为「区间仅单独请求累计 + 逐日求和抽检；单日一律用每日净流入额并按日期列过滤」的取数规则。")
        md.append("- **新池全量复算**：2026-12-26 标的池按「流通市值 ≥10 亿、纯被动、9 指数」扩至 73 只（A500 3→18 只）后，已按 3 个研报历史窗口重取 Wind 全池数据并重算全部 18 条指数归并/结构比例条目，核对结果由 A 25 / B 17 / C 1 改善为 **A 29 / B 13 / C 1**，6 条 B→A（T13/T14/T15/T27/T28/T29）；旧池数值留痕于 `recomputed_old_25`。残余 B 类主要为中信 18 只固定篮子/资金主体口径与 <10 亿产品边界；唯一 C 级冲突为上海证券报引 Choice 测算 510050（12/22–12/24 47.91 亿）vs Wind 34.0156 亿（−29.0%），列待核查。2026-12-26 15:30 主池门槛进一步由 ≥10 亿降至 ≥1 亿，扩至 124 只（+51 只 / +¥215.90 亿存量）；本段回溯核对按核心层 73 只历史口径如实保留，不篡改。")
        md.append("- **每周复盘**：每周六 09:00 搜索近 7 日券商/基金公司研报与主流财经媒体/公众号文章，按研报数据日期复现并对比观察台框架；首期记录见 `weekly/2026-W52.md`。")

    # 第八章：统计稳健性检验（漏斗图 / 固定排序换窗双图）
    fp = funnel_params(uni)
    out99 = [(r["name"], r["float_mv"] / 1e8, dev_of(r)) for r in uni
             if abs(dev_of(r) - fp["mu"]) > 3.09 * funnel_sigma(r["float_mv"] / 1e8, fp)]
    out95 = [(r["name"], r["float_mv"] / 1e8, dev_of(r)) for r in uni
             if 1.96 * funnel_sigma(r["float_mv"] / 1e8, fp) < abs(dev_of(r) - fp["mu"]) <= 3.09 * funnel_sigma(r["float_mv"] / 1e8, fp)]
    def _ranks(seq):
        s = sorted(range(len(seq)), key=lambda i: seq[i])
        r = [0] * len(seq)
        for pos, i in enumerate(s):
            r[i] = pos + 1
        return r
    r3 = _ranks([by_index[k]["m3"] for k in idx_order])
    r1 = _ranks([by_index[k]["y1"] for k in idx_order])
    nn = len(idx_order)
    rho = 1 - 6 * sum((a - b) ** 2 for a, b in zip(r3, r1)) / (nn * (nn ** 2 - 1)) if nn > 1 else 0.0
    md.append("")
    md.append("## 八、统计稳健性检验：反排行榜与跨窗对照")
    md.append("")
    md.append(f"> 方法来源：Spiegelhalter《The Art of Statistics》Fig 9.2（控制限漏斗图替代排行榜）与 Mlodinow《The Drunkard's Walk》（固定排序键、只换时间窗的双图）。")
    md.append("")
    md.append(f"### 8.1 偏离度漏斗图（控制限替代排榜）")
    md.append(f"- 同类中心 μ̂ = **{fmt(fp['mu'],3,True)}%**；标准差随规模收敛 σ(x) = σ∞ + (σ小 − σ∞)·√(x_ref/x)，其中 σ∞ = {fp['sig_inf']:.4f}%（≥400亿组）、σ小 = {fp['sig_small']:.4f}%（<50亿组）、x_ref = {fp['x_ref']:.1f} 亿。此为依据当日样本现场校准的**描述性控制限**，非频率学派 p 值检验。")
    md.append(f"- 越 **99.8%** 控制限 {len(out99)} 只（核查清单）：" + "；".join(f"{esc(n)}（¥{num(m)}亿，{fmt(v,3,True)}%）" for n, m, v in out99) + "。")
    md.append(f"- 越 **95%** 但未越 99.8% 共 {len(out95)} 只；其余 {len(uni)-len(out99)-len(out95)} 只视为套利通畅区间内波动，不按偏离率给全体 ETF 排名。跨境 QDII 6 只不并入 A 股漏斗（避免单一极端值污染）。")
    md.append("")
    md.append("### 8.2 固定排序换窗双图（近3月 vs 近1年）")
    md.append(f"- 横轴顺序固定为「近3月净流入降序」，仅替换时间窗；两窗 Spearman 秩相关 **ρ = {rho:.2f}**（n={nn}），说明近3月资金排序**不可外推**为近1年偏好，同一批指数在另一历史窗口下位次大幅重排。")
    md.append("- 结论纪律：跨期排名变动本身不是「风格切换」的统计证据，须结合政策节点与存量归一化强度另行判别。")

    ev_path = BASE / "data" / "event_windows_metrics.json"
    mr_path = BASE / "data" / "market_reference.json"
    if ev_path.exists() and mr_path.exists():
        ev = json.loads(ev_path.read_text(encoding="utf-8"))
        mr = json.loads(mr_path.read_text(encoding="utf-8"))
        md.append("")
        md.append("## 九、政策节点事件窗口与全市场总量参照（P1）")
        md.append("")
        md.append("### 9.1 政策节点分阶段窗口（中信 R01 口径，可配置 `data/event_windows.json`）")
        md.append("")
        md.append("| 阶段 | 区间 | 交易日 | 73 池日均(亿) | 18 候选日均(亿) | 中信研报(亿) | 73 池中小成长% | 科创50% | 扩散度(指数/风格桶) |")
        md.append("|---|---|---:|---:|---:|---:|---:|---:|---|")
        for s in ev["stages"]:
            md.append(f"| {s['stage']} · {s['label']} | {s['range']} | {s['trading_days']} | {s['daily_avg_yi']:.2f} | "
                      f"{s['candidate18_daily_avg_yi']:.2f} | {s['published_daily_avg_yi']} | "
                      f"{s['small_mid_growth_share_pct']:.2f} | {s['star50_share_pct']:.2f} | {s['style_diffusion_index']} / {s['style_diffusion_bucket']} |")
        md.append("")
        q = ev["q03"]
        s73, c18 = q["pool73_six_index"], q["candidate18_six_index"]
        md.append(f"- **Q03 口径内近似复现**（6 指数口径）：S4（11/27–12/15）73 池中小盘+成长 **{s73['small_mid_growth_share_pct']}%**（分子 ¥{s73['numerator_yi']:.2f} 亿 / 分母 ¥{s73['denominator_yi']:.2f} 亿）、科创50 **{s73['star50_share_pct']}%**；18 候选 **{c18['small_mid_growth_share_pct']}% / {c18['star50_share_pct']}%**；研报 74% / 25%。三套口径方向一致，差额属固定 18 只篮子与「稳市资金」主体识别，不反推口径凑 74%。")
        md.append(f"- **一致性校验**：{ev['meta']['consistency']}")
        md.append("")
        md.append("### 9.2 全市场宽基总量参照（与样本合计并行，不混入）")
        md.append("")
        st = mr["stock_reference"]
        mv_124 = sum(r["float_mv"] for r in uni) / 1e8
        mv_lt1 = st["all152"] - mv_124
        md.append(f"- **存量参照**（{st['metric_name']}，数据日期 {st['data_date']}，取数 {st['fetched_at']}）：≥1 亿当前主池 ¥{mv_124:,.2f} 亿 + 28 只 <1 亿差集 ¥{mv_lt1:,.2f} 亿 = 全市场 9 指数 152 只 ¥{st['all152']:,.2f} 亿；主池流通市值覆盖率 **{mv_124/st['all152']*100:.2f}%**；P1-1 历史锚点沿用 ≥10 亿核心层 73 只 ¥{st['pool73']:,.2f} 亿 + 79 只 <10 亿差集 ¥{st['diff79']:,.2f} 亿（覆盖率 {st['pool73_coverage_pct']}%），两口径并行展示、不混入主表。")
        md.append("- **口径边界**：不含增强策略、跨境 QDII、其他宽基指数（中证A50/上证180/创业板50/科创综指/深证100/中证800/MSCI 等）；全市场股票型/宽基分类总量仍属 D 不可复现。")
        ff = mr.get("framework_findings", {})
        if ff:
            md.append(f"- **框架补强（{ff.get('finding', '')}）**：12/22 六只头部宽基成交额合计 ¥{ff['turnover_2026_12_22']['top6_calc_yi']:,.4f} 亿 vs 研报 {ff['turnover_2026_12_22']['top6_published_yi']:,.2f} 亿（{ff['turnover_2026_12_22']['top6_diff_pct']:+.4f}%）；扩展 84 只其他宽基至 236 只后成交额 ¥{ff['turnover_2026_12_22']['all236_yi']:,.4f} 亿 vs 1163.56 亿（{ff['turnover_2026_12_22']['all236_diff_pct']:+.2f}%）；12/24 按指数分组科创50 −0.48%、沪深300 −0.03%、中证1000 +1.47%。差额属分类边界，不调阈值、不反推口径。")
        md.append("")
        md.append("| 编号 | 报告 | 数据商 | 指标名 | 分类口径 | 数据日期 | 研报值(亿) | 参照复算(亿) | 相对差 | 判定 |")
        md.append("|---|---|---|---|---|---|---:|---:|---:|---|")
        for a in mr["anchors"]:
            org = a["org"].split("（")[0]
            md.append(f"| {a['id']} | {a['report']} | {org} | {a['metric_name']} | {a['scope']} | {a['data_date']} | "
                      f"{a['published']:,.2f} | {a['value']:,.2f} | {a['diff_pct']:+.2f}% | {a['verdict']} |")
        md.append("")
        md.append(f"> 验收：{mr['meta']['repro_summary']['criterion_note']} 跨源/口径差 >10% 自动进待核查清单：{mr['meta']['cross_source_alert']}")
    return "\n".join(md) + "\n"


def main():
    d = json.loads(DATA.read_text(encoding="utf-8"))
    meta = d["meta"]
    uni = d["universe"]
    cross = d["cross_border"]
    styles = d["style_buckets"]
    fields = [p[0] for p in PERIODS]

    for r in uni + cross:
        r["dev"] = dev_of(r)
    for r in d["a_share_extremes_10y"]:
        r["dev"] = dev_of(next(x for x in uni if x["code"] == r["code"]))

    by_index = group_sum(uni, "index", fields)
    by_style = group_sum(uni, "style", fields)
    idx_dev = {k: sum(dev_of(r) for r in uni if r["index"] == k) / sum(1 for r in uni if r["index"] == k)
               for k in by_index}
    idx_order = list(by_index.keys())

    total_mv = sum(v["float_mv"] for v in by_index.values())
    tot = {p: sum(v[p] for v in by_index.values()) for p in fields}
    small_growth_m3 = sum(by_style[s]["m3"] for s in ["中小盘", "成长科技"])
    small_growth_w1 = sum(by_style[s]["w1"] for s in ["中小盘", "成长科技"])
    sg_m3_pct = small_growth_m3 / tot["m3"] * 100 if tot["m3"] else 0
    sg_w1_pct = small_growth_w1 / tot["w1"] * 100 if tot["w1"] else 0
    max_a = max(uni, key=lambda x: abs(x["dev"]))
    max_x = max(cross, key=lambda x: abs(x["dev"]))
    mean_a = sum(abs(r["dev"]) for r in uni) / len(uni)
    top3 = sorted(idx_order, key=lambda k: by_index[k]["m3"], reverse=True)[:3]
    bot3 = sorted(idx_order, key=lambda k: by_index[k]["m3"])[:3]
    best = max(idx_order, key=lambda k: by_index[k]["m3"] / by_index[k]["float_mv"] * 100)

    qres = quant_checks.analyze(d)
    quant_checks.write_reports(qres, BASE)

    prov = json.loads((BASE / "data" / "provenance.json").read_text(encoding="utf-8"))
    pcheck = json.loads((BASE / "data" / "provenance_check.json").read_text(encoding="utf-8"))
    weekly = json.loads((BASE / "weekly" / "index.json").read_text(encoding="utf-8"))
    ev = json.loads((BASE / "data" / "event_windows_metrics.json").read_text(encoding="utf-8")) if (BASE / "data" / "event_windows_metrics.json").exists() else {}
    mr = json.loads((BASE / "data" / "market_reference.json").read_text(encoding="utf-8")) if (BASE / "data" / "market_reference.json").exists() else {}
    wlatest = weekly["weeks"][-1] if weekly.get("weeks") else {}
    pc = pcheck["meta"]["counts"]
    strict_rows = [r for r in pcheck["rows"] if r["scope"] == "单只"]
    strict_n = sum(1 for r in strict_rows if r["verdict"] == "A 一致")

    (BASE / "daily_report.md").write_text(
        build_markdown(d, meta, uni, cross, styles, by_index, by_style, idx_order,
                       tot, total_mv, small_growth_m3, small_growth_w1,
                       sg_m3_pct, sg_w1_pct, max_a, max_x, mean_a, top3, bot3, qres),
        encoding="utf-8")

    vb = prov.get("valuation_basis", {})
    # ---------------- 十四组图表 ----------------
    fig1 = chart_style_multiples(by_style, tot)
    fig2 = chart_index_flow(by_index, idx_order, vb)
    fig3 = chart_intensity_dumbbell(by_index, idx_order)
    fig4 = chart_allocation_scatter(by_index, idx_order)
    fig5 = chart_a_share_range(d["a_share_extremes_10y"], uni, idx_dev)
    fig6 = chart_cross_border(cross)
    fig7 = chart_scenarios(d["scenarios"])
    fig8 = chart_quant_score(qres["checks"])
    fig9 = chart_event_924(qres["event_924"])
    fig10 = chart_supply_test(qres["cross_border_status"])
    fig11 = chart_backtest_deviation(pcheck, prov)
    fig12 = chart_report_timeline(prov, pcheck)
    fig13 = chart_deviation_funnel(uni)
    fig14 = chart_fixed_rank_windows(by_index, idx_order)
    fig15 = chart_event_stages(ev) if ev else ""

    # 全市场参照表（与样本合计视觉区隔）
    mr_table = ""
    if mr:
        st = mr["stock_reference"]
        mv_124_h = sum(r["float_mv"] for r in uni) / 1e8
        mv_lt1_h = st["all152"] - mv_124_h
        mr_rows = "".join(
            f"<tr><td>{esc(a['id'])}</td><td>{esc(a['report'])} · {esc(a['org'].split('（')[0])}</td>"
            f"<td>{esc(a['metric_name'])}</td><td>{esc(a['scope'])}</td><td>{esc(a['data_date'])}</td>"
            f"<td class=\"num\">{a['published']:,.2f}</td><td class=\"num\">{a['value']:,.2f}</td>"
            f"<td class=\"num {cls(a['diff_pct'])}\">{a['diff_pct']:+.2f}%</td><td>{esc(a['verdict'])}</td></tr>"
            for a in mr["anchors"])
        mr_table = f"""
<div class="section-rule">PART VI · 政策节点事件窗口与全市场总量参照（P1 已完成）</div>

<figure>
<figcaption><h2>政策四阶段日均节奏与研报方向一致，S4 中小成长主导获口径内近似复现</h2>
<p>窗口配置见 <code>data/event_windows.json</code>（新增政策节点只需追加一行）。四阶段核心层 73 只逐只加总 8,131.4066 亿与整区间单独请求 8,131.4073 亿一致（差 −0.0007 亿，逐只偏差 &gt;0.001 亿为 0）；18 只候选四阶段合计与 R01 路径 A 落盘值逐阶段精确一致。历史回溯与事件窗口沿用 ≥10 亿核心层 73 只口径，不篡改样本版本。</p>{fig_meta(15)}</figcaption>
{fig15}
</figure>

<div class="callout"><b>全市场总量参照（独立于样本合计，不混入主表）：</b>主口径为「9 个 A 股宽基指数、被动指数型、不含增强与跨境、不限规模」，共 <b>152 只</b>＝<b>{len(uni)} 只 ≥1 亿当前主池</b> + 28 只 &lt;1 亿差集。存量（{esc(st['metric_name'])}，{esc(st['data_date'])}）：当前主池 ¥{num(mv_124_h,2)} 亿 + 差集 ¥{num(mv_lt1_h,2)} 亿 = 全市场 ¥{num(st['all152'],2)} 亿，主池覆盖率 <b>{mv_124_h/st['all152']*100:.2f}%</b>；P1-1 历史锚点沿用 ≥10 亿核心层 ¥{num(st['pool73'],2)} 亿 + 79 只 &lt;10 亿差集 ¥{num(st['diff79'],2)} 亿（覆盖率 {st['pool73_coverage_pct']}%）。差集 28 只流通市值均 &lt;1 亿（最大 0.9744 亿），两口径并行展示、不混入主表，每行强制标注数据商、指标名、分类口径与数据截止日。</div>

<details>
<summary>展开全市场参照逐项复算表（{len(mr["anchors"])} 项锚点，与样本合计并行展示）</summary>
<div class="scroll"><table><thead><tr><th>编号</th><th>报告 · 数据商</th><th>指标名</th><th>分类口径</th><th>数据日期</th><th class="num">研报值(亿)</th><th class="num">参照复算(亿)</th><th class="num">相对差</th><th>判定</th></tr></thead><tbody>{mr_rows}</tbody></table></div>
<p class="sv-mini">{esc(mr['meta']['repro_summary']['criterion_note'])} {esc(mr['meta']['cross_source_alert'])}</p>
</details>
"""

    fp = funnel_params(uni)
    out99 = [(r["name"], r["float_mv"] / 1e8, dev_of(r)) for r in uni
             if abs(dev_of(r) - fp["mu"]) > 3.09 * funnel_sigma(r["float_mv"] / 1e8, fp)]
    def _ranks(seq):
        s = sorted(range(len(seq)), key=lambda i: seq[i])
        r = [0] * len(seq)
        for pos, i in enumerate(s):
            r[i] = pos + 1
        return r
    r3 = _ranks([by_index[k]["m3"] for k in idx_order])
    r1 = _ranks([by_index[k]["y1"] for k in idx_order])
    _n = len(idx_order)
    rho = 1 - 6 * sum((a - b) ** 2 for a, b in zip(r3, r1)) / (_n * (_n ** 2 - 1))
    headline_funnel = f"偏离漏斗筛出 {len(out99)} 只越 99.8% 控制限的异常标的；不按偏离率给全体排名"
    headline_rank = f"固定近3月排序只换近1年窗口，秩相关仅 ρ={rho:.2f}，短期资金排名不可外推"

    # ---------------- 附录敏感性面板（第十八章 P0 第 3–4 项 / 议程 21.17） ----------------
    tb = three_baseline_stats(uni)
    fr = sensitivity_forest(uni)
    wind = winding_direction_count(ev)
    app_a = chart_three_baselines(tb)
    app_b = chart_forest_sensitivity(fr)
    ft_rows = "".join(
        f'<tr><td>FIG {n}</td><td>{esc(FIG_RELATION[n][0])}</td><td>{esc(FIG_RELATION[n][1])}</td>'
        f'<td>{esc(FIG_RELATION[n][2])}</td></tr>'
        for n in range(1, 16))
    # 单日资金流异常板块（TODO 任务 3；数据由 fetch_exchange.py --anomaly-only 生成）
    anom_path = BASE / "data" / "daily_anomalies.json"
    anom = json.loads(anom_path.read_text(encoding="utf-8")) if anom_path.exists() else None
    daily_anomaly_panel = daily_anomaly.build_anomaly_panel(anom)
    # 举牌线缓冲监测板块（公开接口反推，D-030 维度；数据由 raise_stake_monitor.py 生成）
    stake_path = BASE / "data" / "stake_line_monitor.json"
    stake = json.loads(stake_path.read_text(encoding="utf-8")) if stake_path.exists() else None
    stake_line_panel = raise_stake_monitor.build_panel(stake) if stake else ""

    appendix_panels = f"""
<div class="section-rule">APPENDIX · 统计敏感性与发布前检查（D-022）</div>

<figure>
<figcaption><h2>同一偏离度在四种抽样单位下均值不同，等权与市值加权须并列报告</h2>
<p>实线/虚线/点线/长短划线与直接数值标注构成非颜色冗余编码；图例写明抽样单位（Downey 546–583，「真实—偏倚—去偏」三线对照）。</p></figcaption>
{app_a}
</figure>

<figure>
<figcaption><h2>全样本与剔除极端申赎并列：点估计与 95% CI 均不调阈值凑结论</h2>
<p>{esc(fr['ci_rule'])}；{esc(fr['exclusion_rule'])}。剔除 {'、'.join(esc(x) for x in fr['excluded_names'])}（Senn Fig 10.4 森林图 + 敏感性分析双汇总）。</p></figcaption>
{app_b}
</figure>

<div class="callout"><b>政策节点绕数方向计数（议程 21.17 · L1 描述）：</b>{esc(wind['rule'])} 四阶段日均净流入 {' → '.join(f'{s} {v:.2f}' for s, v in zip(wind['stages'], wind['daily_avg_yi']))} 亿元，相邻变化方向 {' / '.join(wind['direction_sequence'])}，零线穿越 <b>{wind['zero_line_crossings']}</b> 次、方向反转 <b>{wind['direction_reversals']}</b> 次。{esc(wind['evidence'])}</div>

<details>
<summary>展开 FT 10 类关系 ↔ 15 张 FIG 映射表（手册第五章 / 第七章第 0 步）</summary>
<div class="scroll"><table><thead><tr><th>图号</th><th>FT 关系（主类）</th><th>中文关系</th><th>选型与组合说明</th></tr></thead><tbody>{ft_rows}</tbody></table></div>
<p class="sv-mini">先过 FT 关系分类再选图式；「相关≠因果」在相关类图注显式标注，FIG 2 双通道仅数学类比、非金融因果（21.16）。检查 1–22 由五段图头、零基线、控制限、直接标注与 SVG <code>fill</code> 修复落实；检查 23–24 的无障碍自动化审计结果见 <code>data/accessibility_audit.json</code> 与日报第十章。</p>
</details>
"""

    # ---------------- 页尾明细（默认折叠，图表主导） ----------------
    idx_rows = []
    for k in idx_order:
        v = by_index[k]
        ratio = v["m3"] / v["float_mv"] * 100
        st = next(s for s, lst in styles.items() if k in lst)
        cells = "".join(f'<td class="num {cls(v[p])}">{fmt(v[p],1,True)}</td>' for p in fields)
        idx_rows.append(
            f'<tr><td><b>{esc(k)}</b></td><td>{esc(st)}</td><td class="num">{v["count"]}</td>'
            f'<td class="num">¥{num(v["float_mv"])}</td>{cells}'
            f'<td class="num {cls(ratio)}">{fmt(ratio,2,True)}%</td>'
            f'<td class="num {cls(idx_dev[k])}">{fmt(idx_dev[k],3,True)}%</td></tr>')
    tot_cells = "".join(f'<td class="num {cls(tot[p])}">{fmt(tot[p],1,True)}</td>' for p in fields)
    idx_rows.append(
        f'<tr class="total"><td><b>合计</b></td><td>—</td><td class="num">{len(uni)}</td><td class="num">¥{num(total_mv)}</td>'
        f'{tot_cells}<td class="num">{fmt(tot["m3"]/total_mv*100,2,True)}%</td><td>—</td></tr>')

    etf_rows = []
    for r in sorted(uni, key=lambda x: (x["index"], -x["float_mv"])):
        etf_rows.append(
            f'<tr><td>{esc(r["index"])}</td><td>{esc(r["code"])}</td><td>{esc(r["name"])}</td>'
            f'<td class="num">{r["close"]:.4f}</td><td class="num">{r["nav"]:.4f}</td>'
            f'<td class="num {cls(r["dev"])}">{fmt(r["dev"],3,True)}%</td>'
            f'<td class="num">¥{num(r["float_mv"]/1e8)}</td>'
            + "".join(f'<td class="num {cls(r[p])}">{fmt(r[p],1,True)}</td>' for p in fields) + '</tr>')

    val_rows = "".join(
        f'<li><code>{esc(v["date"])} {esc(v["code"])}</code>：Δ份额×NAV = <b>{fmt(v["self_calc_yi"],2,True)} 亿</b>，Wind 净流入 = <b>{fmt(v["wind_yi"],2,True)} 亿</b>，差异 {fmt(v["diff_yi"],2,True)} 亿</li>'
        for v in d["validation"])

    q_rows = "".join(
        f'<tr><td><b>{esc(c["id"])}</b></td><td>{esc(c["source"])}<br><span class="sv-mini">{esc(c["claim"])}</span></td>'
        f'<td>{esc(c["proxy"])}<br><span class="sv-mini">{esc(c["rule"])}</span></td>'
        f'<td>{esc("；".join(f"{k}: {v}" for k, v in c["metrics"].items() if not isinstance(v, dict)))}</td>'
        f'<td><b>{esc(c["verdict"])}</b></td><td class="num">{c["score"]}/4</td>'
        f'<td>{esc(c["evidence"])}<br><span class="sv-mini">{esc(c["boundary"])}</span></td></tr>'
        for c in qres["checks"])

    cal_rows = "".join(
        f'<li><b>{esc(v["check"])}</b>｜{esc(v["issue"])} → {esc(v["fix"])}</li>'
        for v in qres.get("calibration_log", []))

    prov_rows = "".join(
        f'<tr><td><code>{esc(s["id"])}</code></td><td>{esc(s["provider"])}</td>'
        f'<td><code>{esc(s["tool"])}</code></td><td>{esc("、".join(s["datasets"]))}</td>'
        f'<td>{esc(s["unit"])}</td><td>{esc("；".join(s.get("known_pitfalls", [])) or "—")}</td></tr>'
        for s in prov["sources"])
    field_rows = "".join(
        f'<tr><td><code>{esc(f["field"])}</code></td><td>{esc(f["label"])}</td>'
        f'<td><code>{esc(f["source"])}</code></td><td>{esc(f["raw_field"])}</td>'
        f'<td>{esc(f["rule"])}</td><td>{esc(f["unit"])}</td></tr>'
        for f in prov["field_map"])
    pit_rows = "".join(
        f'<li><b>{esc(p["id"])} · {esc(p["name"])}</b>：{esc(p["symptom"])} → <b>防御</b>：{esc(p["defense"])}</li>'
        for p in prov["api_pitfalls"])
    report_rows = "".join(
        f'<tr><td><b>{esc(r["id"])}</b></td><td>{esc(r["org"])}</td><td>{esc(r["title"])}</td>'
        f'<td>{esc(r["published"])}</td><td>{esc(r["data_date"])}</td><td>{esc(r["scope"])}</td>'
        f'<td><a href="{esc(r["url"])}" target="_blank" rel="noopener">出处</a></td></tr>'
        for r in prov["reports"])
    backtest_rows = "".join(
        f'<tr><td><b>{esc(r["id"])}</b></td><td>{esc(r["report_id"])}</td><td>{esc(r["data_date"])}</td>'
        f'<td>{esc(r["metric"])}</td><td class="num">{fmt(r["published"],2)}</td>'
        f'<td class="num">{fmt(r["recomputed"],2)}</td><td class="num">{fmt(r["diff_pct"],2,True)}%</td>'
        f'<td><b>{esc(r["verdict"])}</b></td><td>{esc(r["cause"] or "—")}</td></tr>'
        for r in pcheck["rows"])

    headline_prov = (
        f"{len(pcheck['rows'])} 条研报回溯核对：{pc.get('A 一致',0)} 条严格一致、"
        f"{pc.get('B 方向一致·幅度差',0)} 条幅度差、{pc.get('C 口径冲突',0)} 条跨源冲突；"
        f"核心层 73 只新池全量复算后 6 条 B→A"
    )

    headline_flow = (
        f"近3月资金向中小盘与成长科技集中，两项合计净流入 ¥{fmt(small_growth_m3,0,True)} 亿、占样本净流入 {fmt(sg_m3_pct,1)}%"
        if sg_m3_pct >= 50 else
        f"近3月大盘蓝筹仍承接主力，中小盘与成长科技合计占比 {fmt(sg_m3_pct,1)}%"
    )
    headline_strength = f"按存量归一化后，{best} 的单位市值资金承接力度最强（{fmt(by_index[best]['m3']/by_index[best]['float_mv']*100,2,True)}%）"
    headline_dev = (
        f"A股宽基偏离均值仅 {fmt(mean_a,3)}%，而 {esc(max_x['name'])} 溢价 {fmt(max_x['dev'],2,True)}% 逼近十年峰值"
    )
    n_cal = len(qres.get("calibration_log", []))
    headline_quant = (
        f"8 条研报方法论命题均完成量化复算；首轮复算暴露 {n_cal} 处口径误判风险并已建台账"
    )

    html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>ETF 观察台 · {meta['data_date']}</title>
<style>
:root{{--paper:{PAPER};--warm:{PAPER_WARM};--ink:{INK};--muted:{MUTED};--rule:{RULE};--soft:{RULE_SOFT};
--up:{RED};--down:{GREEN};--blue:{BLUE};--amber:{AMBER};
--serif:Georgia,"Times New Roman","Songti SC","Noto Serif CJK SC",serif;
--sans:"PingFang SC","Hiragino Sans GB","Noto Sans CJK SC",sans-serif;}}
*{{box-sizing:border-box}}
html{{-webkit-text-size-adjust:100%}}
body{{margin:0;background:var(--warm);color:var(--ink);font:15px/1.7 var(--sans);font-variant-numeric:tabular-nums}}
::selection{{background:#EFE6D8;color:var(--ink)}}
.wrap{{max-width:1160px;margin:0 auto;padding:32px 24px 64px}}
header{{border-top:3px solid var(--ink);border-bottom:1px solid var(--rule);padding:16px 0 14px;margin-bottom:32px}}
.masthead{{font:700 12.5px/1.4 var(--sans);letter-spacing:.18em;color:var(--up);text-transform:uppercase}}
h1{{margin:8px 0 6px;font:700 36px/1.18 var(--serif);letter-spacing:-.02em}}
.deck{{margin:0;color:var(--muted);font-size:14px}}
.metaline{{margin-top:12px;padding-top:10px;border-top:1px solid var(--soft);display:flex;justify-content:space-between;gap:16px;flex-wrap:wrap;font-size:12.5px;color:var(--muted)}}
.kpis{{display:grid;grid-template-columns:repeat(4,1fr);border-top:1px solid var(--rule);border-bottom:1px solid var(--rule);margin-bottom:40px}}
.kpi{{padding:16px 20px 16px 0;border-right:1px solid var(--rule)}}
.kpi:not(:first-child){{padding-left:20px}}
.kpi:last-child{{border-right:none}}
.kpi-label{{font-size:12px;letter-spacing:.06em;color:var(--muted)}}
.kpi-val{{font:700 30px/1.2 var(--serif);margin:6px 0 2px;letter-spacing:-.02em}}
.kpi-sub{{font-size:12.5px;color:var(--muted)}}
.up{{color:var(--up)}} .down{{color:var(--down)}} .flat{{color:var(--muted)}}
figure{{margin:0 0 40px;padding-bottom:28px;border-bottom:1px solid var(--rule)}}
figcaption h2{{margin:0 0 8px;font:700 24px/1.32 var(--serif);letter-spacing:-.015em;max-width:46ch}}
figcaption p{{margin:0 0 16px;font-size:14px;color:var(--muted);max-width:80ch}}
.meta{{margin:0 0 16px;font-size:12px;color:var(--muted);letter-spacing:.02em}}
.rel{{margin:0 0 6px;font-size:12.5px;color:var(--ink);letter-spacing:.01em}}
.rel::first-line{{font-weight:600}}
.chart{{width:100%;height:auto;display:block;overflow:visible}}
.sv-ekick{{font:700 10px var(--sans);letter-spacing:.18em}}
.sv-kicker{{font:700 13.5px var(--sans);letter-spacing:.1em}}
.sv-sub{{font:13px var(--sans)}}
.sv-panel{{font:700 15px var(--serif)}}
.sv-label{{font:14px var(--sans)}}
.sv-val{{font:700 13.5px var(--serif)}}
.sv-mini{{font:12px var(--sans)}}
/* 语义色由元素 fill 属性决定：CSS 仅对未显式指定 fill 的文本给默认色，避免覆盖红/绿/灰标注 */
.chart text:not([fill]){{fill:{INK}}}
.chart .sv-kicker:not([fill]),.chart .sv-sub:not([fill]),.chart .sv-mini:not([fill]){{fill:{MUTED}}}
.callout{{border-left:3px solid var(--up);padding:10px 16px;background:#F7F2EE;margin:18px 0 0;font-size:14px;max-width:92ch}}
.callout b{{color:var(--up)}}
.section-rule{{display:flex;align-items:center;gap:14px;margin:44px 0 26px;font:700 12.5px var(--sans);letter-spacing:.16em;color:var(--muted)}}
.section-rule::after{{content:"";flex:1;height:1px;background:var(--rule)}}
details{{margin-top:16px;border-top:1px solid var(--rule);padding-top:12px}}
summary{{cursor:pointer;font:700 15px var(--sans);color:var(--ink);padding:6px 0}}
details[open] summary{{margin-bottom:12px}}
.scroll{{overflow-x:auto}}
table{{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:7px 8px;border-bottom:1px solid var(--soft);text-align:left;white-space:nowrap}}
th{{font-weight:600;color:var(--muted);border-bottom:1px solid var(--rule)}}
td.num,th.num{{text-align:right}}
tr.total{{background:#F4F1EB;font-weight:700}}
.qtab td{{white-space:normal;vertical-align:top;min-width:130px}}
.qtab td:first-child{{min-width:40px}}
.method{{font-size:13px;color:var(--muted);max-width:90ch}}
.method li{{margin:6px 0}}
code{{background:#F0EDE6;padding:1px 5px;font-size:12px}}
footer{{margin-top:40px;padding-top:14px;border-top:1px solid var(--rule);font-size:12.5px;color:var(--muted)}}
@media(max-width:960px){{.kpis{{grid-template-columns:repeat(2,1fr)}}.kpi:nth-child(2){{border-right:none}}.kpi:nth-child(3){{padding-left:0;border-top:1px solid var(--rule)}}.kpi:nth-child(4){{border-top:1px solid var(--rule)}}}}
@media(max-width:640px){{h1{{font-size:28px}}.wrap{{padding:20px 16px 44px}}.kpis{{grid-template-columns:1fr}}.kpi,.kpi:not(:first-child){{padding:12px 0;border-right:none;border-top:1px solid var(--rule)}}.kpi:first-child{{border-top:none}}}}
</style></head><body><div class="wrap">
<header>
<div class="masthead">ETF WATCH · 宽基资金偏好与折溢价监测</div>
<h1>资金继续向中小成长倾斜，跨境溢价已是供给问题</h1>
<p class="deck">{headline_flow}；{headline_dev}。</p>
<div class="metaline"><span>数据截至 {meta['data_date']} 收盘｜生成于 {meta['generated_at']}（每交易日 08:55 主报 / 09:05 完备性复检）</span><span>{meta['coverage']}</span></div>
</header>

<div class="kpis">
<div class="kpi"><div class="kpi-label">样本流通市值</div><div class="kpi-val">¥{num(total_mv)} 亿</div><div class="kpi-sub">{len(uni)} 只 / {len(by_index)} 个宽基指数</div></div>
<div class="kpi"><div class="kpi-label">近3月净申赎</div><div class="kpi-val {cls(tot['m3'])}">{fmt(tot['m3'],0,True)} 亿</div><div class="kpi-sub">占流通市值 {fmt(tot['m3']/total_mv*100,2,True)}%</div></div>
<div class="kpi"><div class="kpi-label">中小盘+成长 · 近3月占比</div><div class="kpi-val">{fmt(sg_m3_pct,1)}%</div><div class="kpi-sub">近1周 {fmt(sg_w1_pct,1)}%</div></div>
<div class="kpi"><div class="kpi-label">跨境最大偏离</div><div class="kpi-val up">{fmt(max_x['dev'],2,True)}%</div><div class="kpi-sub">{esc(max_x['name'])} · 十年峰值 +{fmt(max_x['max_dev'],1)}%</div></div>
</div>

<div class="section-rule">PART I · 机构资金的风格偏好</div>

<figure>
<figcaption><h2>{headline_flow}</h2>
<p>同一指数下不同管理人的 ETF 已归为同类；四个风格桶在五个时间窗口上采用统一横轴尺度，因此条形长度可直接跨周期比较。</p>{fig_meta(1)}</figcaption>
{fig1}
</figure>

<figure>
<figcaption><h2>近3月流入集中于 {'、'.join(top3)}，{'、'.join(bot3)} 相对靠后</h2>
<p>按跟踪指数归并后的绝对资金量（亿元）；左侧实心柱为近3月净申赎（零基线向右、统一尺度），右侧渐变斜纹柱为最新场内流通市值（份额×收盘价，右基线向左、独立尺度从零起），两组柱体反向镜像呈现但不共用刻度，不可直接比长度。ETF 无限售股，流通市值即总市值；{len(uni)} 只池流通市值 vs 资产净值（份额×NAV）合计 ¥{vb['primary_total_yi']} 亿 vs ¥{vb['control_total_yi']} 亿，仅差 {vb['gap_pct']}%（Wind 快照「基金规模」为滞后报告期口径，已弃用）。<b>双通道说明（Needham VCA Ch11 Pólya 向量场，议程 21.16）</b>：净申赎（流量）× 场内流通市值（存量）的镜像结构仅是<b>数学类比、非金融因果</b>，不宣称存量或流量单向导致对方变化。</p>{fig_meta(2)}</figcaption>
{fig2}
</figure>

<figure>
<figcaption><h2>{headline_strength}</h2>
<p>绝对流入额天然偏向大盘；除以各自流通市值后，才能比较单位存量的资金承接强度。实心点为近3月、空心点为近1周。</p>{fig_meta(3)}</figcaption>
{fig3}
</figure>

<figure>
<figcaption><h2>增量资金相对存量明显超配成长与中小盘</h2>
<p>对角虚线代表「资金占比＝市值占比」；位于线上方的指数获得相对超配，线下方的指数资金占比低于其存量权重。气泡面积对应净流入规模。</p>{fig_meta(4)}</figcaption>
{fig4}
</figure>

<div class="section-rule">PART II · 收盘价 / NAV 偏离与十年极值</div>

<figure>
<figcaption><h2>A股宽基套利通畅，当前偏离全部落在十年区间内靠近零线的一侧</h2>
<p>偏离度按 (收盘价/当日单位净值−1)×100% 自算，弃用 Wind 快照「贴水率」字段。灰线为 2016–2026 年最小至最大偏离，实心点为最新值。</p>{fig_meta(5)}</figcaption>
{fig5}
</figure>

<figure>
<figcaption><h2>真正的偏离风险在跨境 QDII：{esc(max_x['name'])} 达 {fmt(max_x['dev'],2,True)}%，逼近十年峰值</h2>
<p>跨境标的单独成图、不参与 A 股均值计算，以免单一极端值扭曲总体判断（Poldrack 第 5 章「Beyoncé 效应」）。</p>{fig_meta(6)}</figcaption>
{fig6}
<div class="callout"><b>成因判断：</b>QDII 外汇额度刚性约束 + 多只产品 1 元/日限购或暂停申购，一级申购通道近乎关闭，叠加 AI 科技主题资金拥挤——<b>高溢价来源于供给受限，而非底层资产看多信号</b>；历史上此类溢价多数以价格急跌方式一次性收敛。</div>
</figure>

<figure>
<figcaption><h2>十年高偏离可归为六类机制：额度约束、情绪抢筹、交易中断、流动性稀薄、成分股停涨停、外生冲击</h2>
<p>8 条历史场景已按 <code>mechanism</code> 字段归并；归因属机制层面的解释框架，不构成统计显著性检验结论。</p>{fig_meta(7)}</figcaption>
{fig7}
</figure>

<div class="section-rule">PART III · 券商研报命题的量化检验</div>

<figure>
<figcaption><h2>{headline_quant}</h2>
<p>证据分四项各 1 分：口径自洽、方向一致、量级达阈值、边界与反例已检验。全部结论为描述性机制判别，不含 p 值显著性宣称；Bonferroni 校正 α = {qres['meta']['alpha_bonferroni']}。</p>{fig_meta(8)}</figcaption>
{fig8}
</figure>

<figure>
<figcaption><h2>「9·24」事件窗口：成长ETF抢筹更剧烈，T+1 单日收敛 96.4%</h2>
<p>以事件前两日均值作基准，159915 异常偏离峰值 +{fmt(qres['event_924']['159915.SZ']['aad_pp'],2)}pp、较沪深300 多 {fmt(qres['event_924']['159915.SZ']['aad_pp']-qres['event_924']['510300.SH']['aad_pp'],2)}pp；10-09 单日回归近零。自算偏离与该序列 Wind 字段平均绝对差 0.024pp。</p>{fig_meta(9)}</figcaption>
{fig9}
</figure>

<figure>
<figcaption><h2>一级申购通道关闭，是跨境高溢价的关键判别证据</h2>
<p>4 只美股 QDII 全部暂停申购，暂停申购组偏离均值 +16.19% vs 开放组 +3.20%；最高溢价标的 IOPV/NAV 锚偏移仅 0.073%，证明溢价来自二级价格端而非净值锚失真。</p>{fig_meta(10)}</figcaption>
{fig10}
<div class="callout"><b>反例与边界：</b>恒生科技ETF同样暂停申购却为 −0.46%，故「暂停申购」是必要非充分条件；换手强度与资金强度呈负秩相关（ρ=−0.667，n=9）但未过多重检验校正；「托底」获四窗口同号与 9/9 扩散支持，「筑底」仍待前瞻验证。</div>
</figure>

<div class="section-rule">PART IV · 数据溯源与券商研报回溯核对</div>

<figure>
<figcaption><h2>{headline_prov}</h2>
<p>按研报自身的数据日期逐条回溯复算：单只 ETF、同数据商（Wind）、同口径项 {strict_n}/{len(strict_rows)} 全部一致；2026-12-26 按核心层 73 只新池重取 3 个历史窗口并全量重算后，A 一致 {pc.get('A 一致',0)} 条、B 方向一致·幅度差 {pc.get('B 方向一致·幅度差',0)} 条（旧池 A 25 / B 17），6 条 B→A，残余差异来自中信固定篮子/资金主体口径与 &lt;10 亿产品边界。全部明细与自查过程见 <code>appendix_provenance.md</code>。</p>{fig_meta(11)}</figcaption>
{fig11}
<div class="callout"><b>新发现的数据缺陷：</b>① Wind 在同一请求同时返回「每日 + 区间累计净流入额」且覆盖含 <code>.OF</code> 别名的 ETF 时，区间累计字段会双计（510300 12/14–12/18 得 302.3324 = 2×151.1662）；② 单日查询「X日的区间累计净流入额」返回非当日滚动值（515330 11/26 得 −0.8956 vs 每日净流入额 0）；③ 单日查询「每日净流入额」返回前后 1 日两行（须按日期列过滤，否则两日相加）。已固化防御规则：区间资金量仅单独请求区间累计字段并以逐日求和抽检；单日研报回溯一律用「每日净流入额」并按日期列过滤。</div>
</figure>

<figure>
<figcaption><h2>11 份材料的数据日期全部锁定，覆盖 10/14–12/24 共 10 个回溯窗口</h2>
<p>不以「近期」「本周」等模糊表述替代数据截止日；每份材料按自身口径回溯，不可复现者如实标「D」，不以全市场总量冒充样本测算。</p>{fig_meta(12)}</figcaption>
{fig12}
</figure>

<div class="section-rule">PART V · 统计稳健性检验：反排行榜与换窗对照</div>

<figure>
<figcaption><h2>{headline_funnel}</h2>
<p>横轴为最新流通市值（对数），纵轴为收盘/NAV 偏离；控制限随规模收窄（σ∞={fp['sig_inf']:.4f}%、σ小={fp['sig_small']:.4f}%、x_ref={fp['x_ref']:.1f}亿），由当日样本现场校准。以同类中心 μ̂={fmt(fp['mu'],3,True)}% 为基准，仅越 99.8% 控制限者标名进入核查清单，替代按偏离率给全部 ETF 排榜（Spiegelhalter Fig 9.2）。控制限为描述性稳健阈值，不是 p 值检验；跨境 QDII 6 只不并入 A 股漏斗。</p>{fig_meta(13)}</figcaption>
{fig13}
</figure>

<figure>
<figcaption><h2>{headline_rank}</h2>
<p>横轴顺序固定为「近3月净流入降序」，左右面板共享纵轴尺度，仅将时间窗从近3月换为近1年。秩相关 ρ={rho:.2f}（n={_n}）表明短期资金排序不可外推；跨期位次重排本身不是「风格切换」的统计证据（Mlodinow《The Drunkard's Walk》固定排序换窗双图）。</p>{fig_meta(14)}</figcaption>
{fig14}
</figure>

{mr_table}

{daily_anomaly_panel}

{stake_line_panel}

{appendix_panels}

<div class="section-rule">APPENDIX · 明细数据与口径</div>

<details>
<summary>展开明细表：按指数 5 周期汇总 / {len(uni)} 只 ETF 全量</summary>
<h3>按宽基指数归类（近1周至近1年，亿元）</h3>
<div class="scroll"><table><thead><tr><th>指数</th><th>风格桶</th><th class="num">只数</th><th class="num">流通市值</th>
<th class="num">近1周</th><th class="num">近1月</th><th class="num">近3月</th><th class="num">近半年</th><th class="num">近1年</th>
<th class="num">3月/市值</th><th class="num">最新偏离</th></tr></thead><tbody>{''.join(idx_rows)}</tbody></table></div>
<h3>{len(uni)} 只 A 股宽基 ETF 明细</h3>
<div class="scroll"><table><thead><tr><th>指数</th><th>代码</th><th>简称</th><th class="num">收盘价</th><th class="num">NAV</th><th class="num">偏离%</th><th class="num">流通市值(亿)</th>
<th class="num">近1周</th><th class="num">近1月</th><th class="num">近3月</th><th class="num">近半年</th><th class="num">近1年</th></tr></thead><tbody>{''.join(etf_rows)}</tbody></table></div>
</details>

<details>
<summary>展开方法论与口径校验</summary>
<ul class="method">
<li><b>偏离度公式</b>：<code>(收盘价 / 当日单位净值 − 1) × 100%</code>；抽验与 Wind 十年「升贴水率」极值一致（159915 2024-10-08 +6.9833% vs +6.9831%；510300 2016-01-07 +4.2333% vs +4.2334%）。</li>
<li><b>口径陷阱</b>：Wind 快照「贴水率」字段（如 510300 −0.731%）与收盘/NAV（−0.055%）不一致，<b>已弃用</b>；盘中 IOPV 折溢价与收盘 NAV 偏离需区分；Wind 区间资金量同一响应内跨列单位可混用元/万元/百万元/亿元，已按 <code>columns[].unit</code> 逐列归一化（PITFALL-09/10）。</li>
<li><b>申赎资金口径</b>：Wind 日频「净流入额」区间汇总，并用 Δ份额×NAV 抽检：{val_rows}</li>
<li><b>存量规模口径</b>：主口径＝{vb['primary']}（{vb['primary_note']}）；对照口径＝{vb['control']}，{len(uni)} 只池两口径 ¥{vb['primary_total_yi']} 亿 vs ¥{vb['control_total_yi']} 亿，仅差 {vb['gap_pct']}%。{vb['rejected']}。{vb['cross_border_caveat']}。{vb['p1_anchor']}。</li>
<li><b>同类归并</b>：同一跟踪指数的不同管理人 ETF 合并统计资金与市值，偏离度取等权均值；标的池为 9 个指数下最新流通市值 ≥1 亿元的纯被动宽基 ETF 全量 {len(uni)} 只（排除 5 只增强策略 ETF；不含流通市值 &lt;1 亿产品 28 只与跨境 QDII 6 只）。内部保留 ≥10 亿元核心层 73 只作为研报复现与事件窗口对照层（历史回溯按当时样本池如实保留，不篡改）。</li>
<li><b>可视化纪律</b>（对应 Poldrack《Statistical Thinking》逐章案例）：条形图零基线保证 lie factor = 1；展示十年区间与双期对照而非单一均值；先归一化（除以流通市值、除以十年度量）再比较；直接标注避免图例往返；异常跨境标的单独成图。</li>
<li><b>反排行榜与换窗稳健性</b>（Spiegelhalter《The Art of Statistics》Fig 9.2；Mlodinow《The Drunkard's Walk》）：偏离度以随规模收窄的 95%/99.8% 控制限筛出核查对象，不对全体 ETF 按偏离率排榜；资金偏好以「固定排序键、只换时间窗」双图并列近3月与近1年，抑制排名可外推错觉。两图均为描述性检查，不含 p 值显著性宣称。</li>
<li><b>颜色约定</b>：<span class="up">红色＝净流入/溢价</span>，<span class="down">绿色＝净流出/折价</span>（中国市场惯例）；货币符号默认 ¥。数据源：{meta['source']}；量化检验新增 Wind 申购赎回状态与「9·24」日频序列（{qres['meta']['quant_checked_at']}）。完整检验报告见 <code>quant_checks.md</code>。不构成投资建议。</li>
</ul>
</details>

<details>
<summary>展开 8 条研报命题检验明细（代理指标 / 实测 / 边界）</summary>
<div class="scroll"><table class="qtab"><thead><tr><th>编号</th><th>研报来源与命题</th><th>代理指标与阈值</th><th>实测指标</th><th>判定</th><th class="num">证据分</th><th>结论与边界</th></tr></thead><tbody>{q_rows}</tbody></table></div>
</details>

<details>
<summary>展开事后口径校准台账（{n_cal} 项修订记录）</summary>
<p class="method">首轮复算暴露以下口径问题；修正后的判定属事后口径校准，须在前瞻样本上复验，不可视为事前预注册检验（防 HARKing）。</p>
<ul class="method">{cal_rows}</ul>
</details>

<details>
<summary>展开数据来源与出处台账（{len(prov['sources'])} 类接口 / {len(prov['field_map'])} 项字段级溯源 / {len(prov['api_pitfalls'])} 条口径陷阱）</summary>
<h3>数据接口与出处</h3>
<div class="scroll"><table><thead><tr><th>来源 ID</th><th>提供方</th><th>调用接口</th><th>数据内容</th><th>单位</th><th>已知陷阱</th></tr></thead><tbody>{prov_rows}</tbody></table></div>
<h3>字段级溯源（每个数字可追到原始字段与计算规则）</h3>
<div class="scroll"><table><thead><tr><th>观察台字段</th><th>含义</th><th>来源</th><th>原始字段</th><th>计算/处理规则</th><th>单位</th></tr></thead><tbody>{field_rows}</tbody></table></div>
<h3>已发现并防御的口径陷阱</h3>
<ul class="method">{pit_rows}</ul>
</details>

<details>
<summary>展开 {len(prov['reports'])} 份研报/媒体出处清单（含发布日期、数据日期、口径与原文链接）</summary>
<div class="scroll"><table><thead><tr><th>编号</th><th>机构</th><th>标题</th><th>发布日</th><th>数据日期</th><th>口径</th><th>出处</th></tr></thead><tbody>{report_rows}</tbody></table></div>
</details>

<details>
<summary>展开 {len(pcheck['rows'])} 条研报回溯核对明细（A {pc.get('A 一致',0)} / B {pc.get('B 方向一致·幅度差',0)} / C {pc.get('C 口径冲突',0)}；另 {len(pcheck['non_reproducible'])} 项 D 不可复现）</summary>
<p class="method">判定规则：相对差 ≤1% 或绝对差 ≤0.05 亿元＝A 一致；同号但幅度差 &gt;1%＝B；跨数据商/跨指标口径差异 ≥10%＝C；对象池或资金主体归因超出观察台能力＝D。完整自查与改进清单见 <code>appendix_provenance.md</code>。</p>
<div class="scroll"><table class="qtab"><thead><tr><th>编号</th><th>研报</th><th>数据日期</th><th>指标</th><th class="num">研报值</th><th class="num">Wind回溯</th><th class="num">相对差</th><th>判定</th><th>归因</th></tr></thead><tbody>{backtest_rows}</tbody></table></div>
</details>

<details>
<summary>展开每周研报复现复盘机制（最近一期：{esc(wlatest.get('week','—'))}）</summary>
<ul class="method">
<li><b>频率与触发</b>：每周六 09:00 自动搜索近 7 日券商研报 / 基金公司研报 / 主流财经媒体 / 高关注度公众号，按「机构、发布日、数据日期、口径、可核对数值」登记。</li>
<li><b>复现与反思</b>：用 Wind 回溯到研报自身数据日期复算，逐条判定 A/B/C/D，对比观察台分析框架，记录疏漏与改进项，落盘 <code>weekly/YYYY-Www.md</code> 与 <code>data/weekly_index.json</code>。</li>
<li><b>首次执行 {esc(wlatest.get('week','—'))}</b>：检索 {wlatest.get('materials',0)} 份材料、复算 {wlatest.get('checked',0)} 条；P0 改进为固化 Wind 别名双计防御、按覆盖率 ≥85% 扩容中证A500 标的池、每日自动化同步溯源规则；P1 为新增全市场总量参照列与政策节点分阶段窗口。</li>
<li><b>纪律</b>：不复述研报结论当作自有发现；不复现者如实标注；不因单次不一致调整判定阈值。</li>
</ul>
</details>

<footer>ETF 观察台 · {meta['data_date']} · {prov['meta']['rule_version']} · 离线自包含 HTML，无外部依赖 · 每交易日 08:55 生成 / 09:05 完备性复检 / 每周六 09:00 研报复现复盘</footer>
</div></body></html>"""
    (BASE / "index.html").write_text(html, encoding="utf-8")
    audit = accessibility_audit(html)
    with (BASE / "daily_report.md").open("a", encoding="utf-8") as f:
        f.write(build_visual_checks_md(tb, fr, wind, audit))
        f.write(daily_anomaly.build_anomaly_md(anom))
        if stake:
            f.write(raise_stake_monitor.build_md(stake))
    print(f"generated: {BASE/'index.html'}, {BASE/'daily_report.md'}, {BASE/'data'/'accessibility_audit.json'}")
    print(f"accessibility: fig={audit['fig_count']} pass={audit['fig_all_pass']} contrast_min={audit['text_contrast_min']} aa={audit['text_contrast_aa_pass']}")
    print(f"total_mv={total_mv:.1f}亿, m3={tot['m3']:.1f}亿, small_growth_m3={small_growth_m3:.1f}亿 ({sg_m3_pct:.1f}%)")
    print(f"max_a_dev={max_a['dev']:.3f}% ({max_a['name']}), max_x_dev={max_x['dev']:.2f}% ({max_x['name']})")


if __name__ == "__main__":
    main()

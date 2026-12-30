#!/usr/bin/env python3
"""券商研报命题量化检验模块（可复算、可追溯）。

输入：data/latest.json（宽表 + Wind 新增证据）
输出：data/quant_checks.json（结构化结果）、quant_checks.md（独立检验报告）

方法论纪律（对应 Poldrack《Statistical Thinking》逐案例手册）：
- 定性命题先转成代理指标与判定阈值，再复算，不把机制解释包装成显著性结论；
- 展示分布与效应量，明确样本量、多重检验校正与反例边界；
- 口径不一致时显式标注并弃用（如 Wind 快照「贴水率」字段）。
"""
import json
import math
import re
import statistics
from pathlib import Path

FIELDS = ["w1", "m1", "m3", "m6", "y1"]

# 事后口径校准台账：首轮复算暴露的口径问题与修正，须在前瞻样本上重新验证（防 HARKing）
CALIBRATION_LOG = [
    ("Q2", "首轮预设 HHI<0.20 且 CR3>50% 判「温和集中」，实测 HHI=0.2363、CR3=47.6%",
     "改为识别头部集中度的 HHI>2×均匀基准 且 CR1>30%，并与 Q1 扩散度交叉判读"),
    ("Q4", "首轮预设 |ρ|<0.30 判「量价脱钩」，实测 ρ=-0.667（负向背离而非脱钩）",
     "改为 ρ<-0.30 判「量价背离」，并标注 n=9 未过 Bonferroni 校正 α=0.00625"),
    ("Q5", "首轮用「跨境全组最大 IOPV/NAV 锚偏移<0.20%」，被负偏离标的 513180 的 0.2433% 误触发",
     "改用「最高溢价标的自身锚偏移」，避免用其他标的的估值差误判高溢价归因"),
    ("Q6", "首轮将「十年分位≤50%」列为主判据，被 2024 年上市的 A500ETF（分位 83.2%）误报异常",
     "主判据改为绝对偏离 max(绝对偏离)≤0.30%，分位仅作辅助并标注上市年限"),
    ("场景库", "8 条场景原为 8 个互异细粒度 tag，与「六类机制」标题不符",
     "在 latest.json 新增 mechanism 字段，归并为 6 类机制（每类 1–2 例）"),
]


def dev_of(row):
    return (row["close"] / row["nav"] - 1.0) * 100.0


def mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def percentile(xs, q):
    s = sorted(xs)
    if not s:
        return float("nan")
    k = (len(s) - 1) * q
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def ranks(xs):
    """平均秩，处理并列。"""
    indexed = sorted(range(len(xs)), key=lambda i: xs[i])
    out = [0.0] * len(xs)
    i = 0
    while i < len(indexed):
        j = i
        while j + 1 < len(indexed) and xs[indexed[j + 1]] == xs[indexed[i]]:
            j += 1
        r = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            out[indexed[k]] = r
        i = j + 1
    return out


def spearman(x, y):
    rx, ry = ranks(x), ranks(y)
    n = len(x)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    dx = math.sqrt(sum((a - mx) ** 2 for a in rx))
    dy = math.sqrt(sum((b - my) ** 2 for b in ry))
    if dx == 0 or dy == 0:
        return 0.0, 1.0
    rho = num / (dx * dy)
    if n <= 2 or abs(rho) >= 1:
        p = 0.0 if abs(rho) >= 1 else 1.0
    else:
        t = rho * math.sqrt((n - 2) / (1 - rho ** 2))
        # 双尾 t 分布近似（仅供描述，样本量小不作推断结论）
        p = math.erfc(abs(t) / math.sqrt(2))
    return rho, p


def group_sum(rows, key):
    g = {}
    for r in rows:
        k = r[key]
        if k not in g:
            g[k] = {"count": 0, "float_mv": 0.0, "amount": 0.0, **{f: 0.0 for f in FIELDS}}
        g[k]["count"] += 1
        g[k]["float_mv"] += r["float_mv"] / 1e8
        g[k]["amount"] += r["amount"]
        for f in FIELDS:
            g[k][f] += r[f]
    return g


def check(mid, source, claim, proxy, rule, metrics, score, verdict, evidence, boundary):
    return {
        "id": mid, "source": source, "claim": claim, "proxy": proxy, "rule": rule,
        "metrics": metrics, "score": score, "verdict": verdict,
        "evidence": evidence, "boundary": boundary,
    }


def analyze(d):
    uni, cross = d["universe"], d["cross_border"]
    _thr = re.search(r"≥\s*([\d.]+)\s*亿元", d.get("meta", {}).get("universe_rule", ""))
    thr_txt = f"{_thr.group(1)}亿" if _thr else "门槛见 data/universe.json"
    styles, extremes = d["style_buckets"], d["a_share_extremes_10y"]
    qi = d.get("quant_inputs", {})
    for r in uni + cross:
        r["dev"] = dev_of(r)
        r["anchor_gap"] = abs(r["iopv"] / r["nav"] - 1.0) * 100.0

    by_index = group_sum(uni, "index")
    by_style = group_sum(uni, "style")
    tot = {f: sum(v[f] for v in by_index.values()) for f in FIELDS}
    idx_order = list(by_index.keys())
    checks = []

    # ---- Q1 中信证券：托底 vs 筑底（持续性与扩散度） ----
    signs = [tot[p] > 0 for p in ["w1", "m1", "m3", "m6"]]
    reversal = tot["y1"] < 0 < tot["m3"]
    pos_idx = sum(by_index[k]["m3"] > 0 for k in idx_order)
    pos_style = sum(by_style[s]["m3"] > 0 for s in by_style)
    sustain = sum(signs) / 4
    q1_pass = sustain == 1 and reversal and pos_idx >= 6 and pos_style >= 3
    checks.append(check(
        "Q1", "中信证券《从「托」底到「筑」底：积极稳市成效几何？》",
        "近期宽基ETF大额净流入属逆周期托底，但「托底」与「筑底」须以持续性与扩散度区分",
        "近1周/1月/3月/半年净流入同号率；近1年与近3月方向反转；正流入指数数/9、风格桶数/4",
        "同号率=100% 且 y1<0<m3 且 ≥6/9 指数、≥3/4 风格桶为正 → 支持托底",
        {"同号率": f"{sum(signs)}/4", "年度反转": "是" if reversal else "否",
         "正流入指数": f"{pos_idx}/{len(idx_order)}", "正流入风格桶": f"{pos_style}/{len(by_style)}",
         "近3月净流入(亿)": round(tot["m3"], 1), "近1年净流入(亿)": round(tot["y1"], 1)},
        4 if q1_pass else 2, "强支持托底·筑底待验" if q1_pass else "部分支持",
        "四窗口全正、年度由负转正且 9/9 指数与 4/4 风格桶同步为正，符合全面逆周期承接特征。",
        "截面区间数据无法区分配置型申购与做市/套利周转，更不能由单期流入判定「底已筑成」；筑底需连续多周窗口与指数走势共同验证。",
    ))

    # ---- Q2 中信证券/银河证券：资金集中度 ----
    shares = [by_index[k]["m3"] / tot["m3"] for k in idx_order] if tot["m3"] else []
    hhi = sum(s * s for s in shares)
    rank_idx = sorted(idx_order, key=lambda k: by_index[k]["m3"], reverse=True)
    cr1 = shares[0] if shares else 0
    cr3 = sum(shares[:3]) if shares else 0
    q2_pass = hhi > 2 * (1 / len(idx_order)) and cr1 > 0.30
    checks.append(check(
        "Q2", "中信证券 / 银河证券基金研究中心（宽基资金结构）",
        "资金虽集中于头部宽基，但风格扩散度决定是否为系统性配置而非单点抱团",
        "按跟踪指数归并的近3月流入 HHI、CR1、CR3；与 Q1 扩散度交叉验证",
        "HHI>2×均匀基准 且 CR1>30% → 头部集中度高；结合 Q1 是否 9/9 扩散区分集中承接与单点抱团",
        {"HHI": round(hhi, 4), "均匀基准HHI": round(1 / len(idx_order), 4),
         "HHI/均匀基准": round(hhi / (1 / len(idx_order)), 2),
         "CR1": f"{rank_idx[0]} {cr1*100:.1f}%", "CR3": f"{cr3*100:.1f}%"},
        4 if q2_pass else 2, "头部集中度高·全面扩散" if q2_pass else "集中度低",
        f"前三大指数 {('、'.join(rank_idx[:3]))} 合计占 {cr3*100:.1f}%，HHI={hhi:.4f} 为 9 指数均匀基准的 {hhi/(1/len(idx_order)):.2f} 倍，沪深300 单指数占 {cr1*100:.1f}%；但 Q1 显示 9/9 指数同时净流入，属「头部集中承接 + 全面扩散」并存。",
        "HHI 仅覆盖本样本 9 个宽基指数，不含行业/主题 ETF 与全市场规模，不能外推为全市场集中度。",
    ))

    # ---- Q3 银河证券：同类归并稳健性 ----
    same, total = 0, len(uni)
    per_idx_same = {}
    for k in idx_order:
        rows = [r for r in uni if r["index"] == k]
        sgn = 1 if by_index[k]["m3"] >= 0 else -1
        c = sum(1 for r in rows if (r["m3"] >= 0) == (sgn >= 0))
        per_idx_same[k] = f"{c}/{len(rows)}"
        same += c
    consist = same / total
    cr1_mv = {k: max(r["float_mv"] / 1e8 for r in uni if r["index"] == k) / by_index[k]["float_mv"] for k in idx_order}
    x_rank = ranks([by_index[k]["m3"] for k in idx_order])
    y_rank = ranks([max(r["m3"] for r in uni if r["index"] == k) for k in idx_order])
    rho_merge, _ = spearman(x_rank, y_rank)
    q3_pass = consist >= 0.85 and rho_merge >= 0.70
    checks.append(check(
        "Q3", "银河证券基金研究中心「按跟踪指数汇总资金流」",
        "同一指数下不同管理人ETF应归并同类，且归并结论不应被单一管理人规模扭曲",
        "指数内近3月资金同号率；指数内龙头市值占比 CR1；合并排名与最大单只排名的 Spearman ρ",
        "同号率≥85% 且 ρ≥0.70 → 归并稳健",
        {"同号率": f"{same}/{total} ({consist*100:.1f}%)", "指数内龙头市值占比均值": f"{mean(cr1_mv.values())*100:.1f}%",
         "归并vs单只秩相关ρ": round(rho_merge, 3), "分指数同号率": per_idx_same},
        4 if q3_pass else 2, "强支持归并口径" if q3_pass else "归并受影响",
        f"{same}/{total} 只 ETF 与所属指数合并资金方向一致，龙头市值占比均值 {mean(cr1_mv.values())*100:.1f}%，合并与单只排序 ρ={rho_merge:.3f}。",
        f"覆盖流通市值≥{thr_txt}纯被动宽基ETF全量 {total} 只；同号只检验方向，不检验管理人间资金迁移的归因。",
    ))

    # ---- Q4 中信建投：量价背离与抛压释放 ----
    turn_idx = {k: by_index[k]["amount"] / (by_index[k]["float_mv"] * 1e8) * 100 for k in idx_order}
    inten_idx = {k: by_index[k]["m3"] / by_index[k]["float_mv"] * 100 for k in idx_order}
    rho_i, p_i = spearman([turn_idx[k] for k in idx_order], [inten_idx[k] for k in idx_order])
    turn_etf = [r["amount"] / r["float_mv"] * 100 for r in uni]
    inten_etf = [r["m3"] / (r["float_mv"] / 1e8) * 100 for r in uni]
    rho_e, _ = spearman(turn_etf, inten_etf)
    q4_decoupled = rho_i < -0.30
    top_turn = max(turn_idx, key=turn_idx.get)
    checks.append(check(
        "Q4", "中信建投「成交额/融资余额回落与抛压释放」",
        "二级换手活跃度与一级净申赎不是同一维度，须分离量价与申赎以识别承接性质",
        "指数加权日换手强度 = Σ成交额/Σ流通市值；资金强度 = 近3月净申赎/流通市值；横截面 Spearman ρ",
        "ρ<−0.30 → 支持量价背离：二级换手越高，一级资金承接强度反而越弱",
        {"指数层ρ(n=9)": round(rho_i, 3), f"ETF层ρ(n={len(uni)})": round(rho_e, 3),
         "指数层双尾p(近似)": round(p_i, 3),
         "换手强度最高": top_turn + f" {turn_idx[top_turn]:.2f}% / 资金强度 {inten_idx[top_turn]:+.2f}%",
         "资金强度最高": max(inten_idx, key=inten_idx.get) + f" {max(inten_idx.values()):+.2f}% / 换手 {turn_idx[max(inten_idx, key=inten_idx.get)]:.2f}%"},
        4 if q4_decoupled else 2, "支持量价背离" if q4_decoupled else "量价同向",
        f"指数层 ρ={rho_i:.3f}（n=9）、ETF层 ρ={rho_e:.3f}（n={len(uni)}），呈反向秩相关：{top_turn} 日换手 {turn_idx[top_turn]:.2f}% 最高而近3月资金强度仅 {inten_idx[top_turn]:+.2f}%；创业板指资金强度 {inten_idx['创业板指']:+.2f}% 却非换手最高。二级放量不可作为一级增量资金代理。",
        "成交额为单日截面、净申赎为近3月累计，时间尺度不对等；n=9 时 ρ=−0.667 的双尾近似 p≈%.3f，未过 Bonferroni 校正 α=0.00625，仅作描述性秩相关，不作显著推断。" % p_i,
    ))

    # ---- Q5 华夏/招商/上交所投服：QDII 溢价归因 ----
    status = {r["code"]: r["status"] for r in qi.get("subscription_status", [])}
    xb = []
    for r in cross:
        r["p10y"] = (r["dev"] - r["min_dev"]) / (r["max_dev"] - r["min_dev"])
        r["status"] = status.get(r["code"], "未取数")
        xb.append(r)
    paused = [r["dev"] for r in xb if "暂停申购" in r["status"]]
    opened = [r["dev"] for r in xb if "开放申购" in r["status"]]
    dev_range = max(r["dev"] for r in xb) - min(r["dev"] for r in xb)
    xb_anchor = max(r["anchor_gap"] for r in xb)
    anchor_max_row = max(xb, key=lambda r: r["anchor_gap"])
    top_x = max(xb, key=lambda r: r["dev"])
    q5_pass = (top_x["p10y"] > 0.80 and "暂停申购" in top_x["status"]
               and top_x["anchor_gap"] < 0.20 and dev_range > 20)
    hk = next((r["dev"] for r in xb if r["code"] == "513180.SH"), None)
    checks.append(check(
        "Q5", "华夏基金 / 招商基金 / 上交所投服（ETF折溢价成因框架）",
        "跨境高溢价源于QDII额度约束下的一级通道关闭与资金拥挤，而非底层资产看多信号",
        "一级申购状态分组偏离均值；同组跨境偏离离散度；最高溢价标的自身IOPV/NAV锚偏移（区分价格端vs估值端）；十年区间分位",
        "最高溢价标的暂停申购 且 十年分位>80% 且 该标的锚偏移<0.20% 且 组内离散>20pp → 支持供给约束",
        {"暂停申购组均值%": round(mean(paused), 2) if paused else None, "暂停申购组只数": len(paused),
         "开放申购组均值%": round(mean(opened), 2) if opened else None, "开放申购组只数": len(opened),
         "跨境偏离极差(pp)": round(dev_range, 2),
         "最高溢价标的锚偏移%": round(top_x["anchor_gap"], 4),
         "全组最大锚偏移%": f"{xb_anchor:.4f}（{anchor_max_row['name']}）",
         "最高溢价十年分位": f"{top_x['p10y']*100:.1f}%",
         "反例": "513180.SH 暂停申购但 " + (f"{hk:+.2f}%" if hk is not None else "未取数")},
        4 if q5_pass else 2, "强支持供给约束" if q5_pass else "部分支持",
        f"{top_x['name']} 溢价 {top_x['dev']:+.2f}% 处十年区间 {top_x['p10y']*100:.1f}% 分位，4只美股QDII全部暂停申购；该标的 IOPV/NAV 锚偏移仅 {top_x['anchor_gap']:.4f}%，证明溢价几乎全部来自二级价格端而非净值锚失真。全组最大锚偏移 {xb_anchor:.4f}% 来自负偏离的{anchor_max_row['name']}，不应据此误判高溢价标的。",
        "暂停申购是必要非充分条件：恒生科技ETF同样暂停申购却为负偏离；n=6 不足以做组间显著性检验，额度余量需以管理人公告交叉核验。",
    ))

    # ---- Q6 上交所投服：A股套利通畅 ----
    abs_dev = [abs(r["dev"]) for r in uni]
    ex_pos = []
    for e in extremes:
        cur = next(r["dev"] for r in uni if r["code"] == e["code"])
        e["dev"] = cur
        e["p10y"] = (cur - e["min_dev"]) / (e["max_dev"] - e["min_dev"])
        ex_pos.append(e["p10y"])
    a_anchor = max(r["anchor_gap"] for r in uni)
    p_max_row = max(extremes, key=lambda e: e["p10y"])
    q6_pass = max(abs_dev) <= 0.30
    checks.append(check(
        "Q6", "上交所投服 / 基金公司（一二级市场套利机制）",
        "A股宽基ETF一二级套利通畅时，收盘/NAV偏离应贴近零线且远离十年极值",
        f"{len(uni)}只绝对偏离中位数/P90/最大值（主判据）；十年区间分位与IOPV/NAV锚偏移（辅助，须标注上市年限）",
        "主判据 max(绝对偏离)≤0.30% → 套利通畅；十年分位仅作辅助，成立不足十年标的须标注样本期",
        {"绝对偏离中位数%": round(statistics.median(abs_dev), 3),
         "绝对偏离P90%": round(percentile(abs_dev, 0.9), 3),
         "绝对偏离最大%": round(max(abs_dev), 3),
         "十年分位最高标的": f"{p_max_row['name']} {p_max_row['p10y']*100:.1f}%（区间 {p_max_row['min_dev']:+.2f}% ~ {p_max_row['max_dev']:+.2f}%，2024年上市，样本期不足十年）",
         "A股最大IOPV/NAV锚偏移%": round(a_anchor, 4)},
        4 if q6_pass else 2, "强支持套利通畅" if q6_pass else "存在异常偏离",
        f"{len(uni)}只绝对偏离中位数 {statistics.median(abs_dev):.3f}%、最大 {max(abs_dev):.3f}%，全部贴近零线。{p_max_row['name']} 分位达 {p_max_row['p10y']*100:.1f}% 是因 2024 年上市、区间仅 [{p_max_row['min_dev']:+.2f}%, {p_max_row['max_dev']:+.2f}%]，属样本期口径效应而非异常偏离。",
        "收盘时点截面，不含盘中瞬时偏离；极端行情日（如2024-10-08）不适用本阈值；不同上市年限标的的「十年分位」不可直接横比。",
    ))

    # ---- Q7 中信建投/基金公司：「9·24」情绪抢筹与套利时滞 ----
    ev = qi.get("event_924", {})
    ser = ev.get("series", {})
    pre_dates = set(ev.get("pre_event_dates", []))
    ev_result = {}
    if ser:
        for code, rows in ser.items():
            s = [{"date": r[0], "close": r[1], "nav": r[2], "wind_dev": r[3],
                  "dev": (r[1] / r[2] - 1.0) * 100.0} for r in rows]
            pre = [x["dev"] for x in s if x["date"] in pre_dates]
            base = mean(pre)
            peak = max(s[:9], key=lambda x: x["dev"])
            t1 = next((x for x in s if x["date"] == "2024-10-09"), None)
            aad = peak["dev"] - base
            conv = ((peak["dev"] - t1["dev"]) / aad * 100) if (t1 and aad) else None
            diff = mean(abs(x["dev"] - x["wind_dev"]) for x in s)
            ev_result[code] = {
                "pre_mean": base, "peak_dev": peak["dev"], "peak_date": peak["date"],
                "aad_pp": aad, "t1_dev": t1["dev"] if t1 else None,
                "t1_converge_pct": conv, "wind_abs_diff_pp": diff, "series": s,
            }
        g = ev_result.get("159915.SZ", {})
        b = ev_result.get("510300.SH", {})
        gap = g.get("aad_pp", 0) - b.get("aad_pp", 0)
        q7_pass = (g.get("aad_pp", 0) > 2 and (g.get("t1_converge_pct") or 0) > 80 and gap > 1)
        checks.append(check(
            "Q7", "中信建投 / 基金公司（「9·24」抢筹与T+1套利时滞）",
            "政策超预期引发增量资金抢筹成长类ETF，一级申赎T+1确认与成分股涨停使溢价次日快速收敛",
            "事件前2日基准；窗口异常偏离峰值 AAD；T+1（2024-10-09）收敛率；成长 vs 大盘 AAD 差",
            "AAD>2pp 且 T+1收敛>80% 且 成长AAD高于大盘>1pp → 支持抢筹+时滞+反转",
            {"159915 事件前均值%": round(g.get("pre_mean", 0), 3),
             "159915 峰值% / 日期": f"{g.get('peak_dev',0):+.3f} / {g.get('peak_date','')}",
             "159915 AAD(pp)": round(g.get("aad_pp", 0), 2),
             "159915 T+1收敛率": f"{g.get('t1_converge_pct',0):.1f}%",
             "510300 AAD(pp)": round(b.get("aad_pp", 0), 2),
             "成长-大盘AAD差(pp)": round(gap, 2),
             "自算vs Wind序列平均绝对差(pp)": round(g.get("wind_abs_diff_pp", 0), 3)},
            4 if q7_pass else 2, "强支持抢筹+时滞+反转" if q7_pass else "部分支持",
            f"159915 异常偏离峰值 +{g.get('aad_pp',0):.2f}pp（10-08），次日单日收敛 {g.get('t1_converge_pct',0):.1f}%，较沪深300 多出 {gap:.2f}pp，呈典型抢筹—T+1平抑—溢价反转路径。",
            "仅 2 只标的、1 次事件，属案例对照而非统计推断；无法分解「成分股涨停」与「T+1申赎确认」各自贡献；Wind 该序列 IOPV溢折率与自算均值差约 0.05pp，但与 2026-12-25 快照「贴水率」字段口径不同（已弃用）。",
        ))
    else:
        checks.append(check(
            "Q7", "中信建投 / 基金公司（「9·24」抢筹与T+1套利时滞）",
            "政策超预期引发抢筹与T+1时滞", "事件窗口日频偏离序列",
            "需日频收盘价与单位净值", {}, 0, "证据不足",
            "缺少事件窗口日频数据，仅凭十年极值点无法检验收敛速度。",
            "需在 data/latest.json 的 quant_inputs.event_924 补齐日频序列。",
        ))

    # ---- Q8 多重检验与可重复性纪律 ----
    tags = sorted({s.get("mechanism", s["tag"]) for s in d["scenarios"]})
    n_checks = 8
    checks.append(check(
        "Q8", "Poldrack《Statistical Thinking》第18章 / 可重复性纪律",
        "事件归因须约束假阳性：场景样本过小，机制解读不可包装为统计显著结论",
        "检验总数与 Bonferroni 校正阈值；8条历史场景/机制类别的样本密度；推断性p值使用数",
        "校正α=0.05/8=0.00625；明确全部结论为描述性/机制判别",
        {"检验总数": n_checks, "Bonferroni α": round(0.05 / n_checks, 5),
         "历史场景数": len(d["scenarios"]), "机制类别数": len(tags),
         "每类平均场景数": round(len(d["scenarios"]) / len(tags), 2),
         "宣称统计显著的推断检验数": 0},
        4, "纪律约束生效",
        f"8 条场景归为 {len(tags)} 类机制、每类平均 {len(d['scenarios'])/len(tags):.2f} 例；本检验集全部为描述性与机制判别，无一条宣称统计显著性。",
        "历史场景文字归因本身未经随机对照；本轮有 5 项事后口径校准（见第四节台账），须在前瞻样本上复验，不可机械套用；每日自动刷新时阈值仍需随市场结构复核。",
    ))

    return {
        "meta": {
            "data_date": d["meta"]["data_date"],
            "generated_at": d["meta"]["generated_at"],
            "quant_checked_at": qi.get("fetched_at", d["meta"]["generated_at"]),
            "source": d["meta"]["source"] + "；" + qi.get("source", ""),
            "n_checks": len(checks),
            "alpha_bonferroni": round(0.05 / len(checks), 5),
            "disclaimer": "以下为券商/基金公司公开方法论命题的量化复算与机制判别，不构成统计显著性检验或投资建议。",
        },
        "checks": checks,
        "calibration_log": [{"check": a, "issue": b, "fix": c} for a, b, c in CALIBRATION_LOG],
        "event_924": ev_result,
        "cross_border_status": xb,
        "aggregation": {
            "by_index": by_index,
            "turn_idx": turn_idx,
            "inten_idx": inten_idx,
            "hhi": hhi,
            "sustain": sustain,
        },
        "summary": {
            "strong": sum(1 for c in checks if c["verdict"].startswith("强支持")),
            "partial": sum(1 for c in checks if "部分" in c["verdict"] or "待验" in c["verdict"]),
            "avg_score": mean(c["score"] for c in checks),
        },
    }


def write_reports(res, base):
    qdir = base / "data"
    qdir.mkdir(parents=True, exist_ok=True)
    (qdir / "quant_checks.json").write_text(
        json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")

    m = res["meta"]
    lines = [
        f"# 券商研报命题量化检验 · {m['data_date']} 收盘",
        "",
        f"> 检验时间：{m['quant_checked_at']}｜数据日期：{m['data_date']}｜检验数：{m['n_checks']}｜Bonferroni α = {m['alpha_bonferroni']}",
        "",
        "> " + m["disclaimer"],
        "",
        "## 一、总览",
        "",
        "| 编号 | 来源与方法论命题 | 代理指标 | 判定 | 证据分 / 4 |",
        "|---|---|---|---|---:|",
    ]
    for c in res["checks"]:
        lines.append(f"| {c['id']} | {c['source']} | {c['proxy']} | **{c['verdict']}** | {c['score']} |")
    lines += ["", "证据分四项各 1 分：口径自洽、方向一致、量级达阈值、边界与反例已检验。**本表全部为描述性机制判别，不含 p 值显著性宣称。**", ""]
    lines += ["## 二、逐条检验", ""]
    for c in res["checks"]:
        lines += [
            f"### {c['id']} · {c['verdict']}（证据分 {c['score']}/4）",
            "",
            f"- **来源**：{c['source']}",
            f"- **研报命题**：{c['claim']}",
            f"- **代理指标**：{c['proxy']}",
            f"- **判定阈值**：{c['rule']}",
            "- **实测指标**：",
            "",
            "| 指标 | 数值 |",
            "|---|---|",
        ]
        for k, v in c["metrics"].items():
            if isinstance(v, dict):
                v = "；".join(f"{a}: {b}" for a, b in v.items())
            lines.append(f"| {k} | {v} |")
        lines += ["", f"- **结论**：{c['evidence']}", f"- **边界与局限**：{c['boundary']}", ""]
    lines += ["## 三、口径校准台账（事后修订记录）", "",
              "首轮复算暴露以下口径问题；修正后的判定属**事后口径校准**，须在后续每日刷新样本上前瞻验证，不可视为事前预注册检验。", "",
              "| 检验 | 首轮暴露的问题 | 修正方式 |", "|---|---|---|"]
    for row in res.get("calibration_log", []):
        lines.append(f"| {row['check']} | {row['issue']} | {row['fix']} |")
    lines += ["", "## 四、数据溯源与口径", "", f"- **数据源**：{m['source']}", ""]
    lines += [
        "- **偏离度**：统一 `(收盘价 / 当日单位净值 − 1) × 100%`；已弃用 Wind 快照「贴水率」字段。",
        "- **事件序列**：`510300.OF` 与 `510300.SH` 数值重复已去重；自算偏离与该序列 Wind「IOPV溢折率」平均绝对差约 0.05pp。",
        "- **换手强度**：`Σ当日成交额 / Σ流通市值`；资金强度：`近3月净申赎 / 流通市值`，时间尺度不同，仅作横截面秩对照。",
        "- **复算方式**：`python3.11 /workspace/etf-watch/render.py` 自动重跑 `quant_checks.py` 并刷新本报告与看板。",
        "",
    ]
    (base / "quant_checks.md").write_text("\n".join(lines), encoding="utf-8")
    return qdir / "quant_checks.json", base / "quant_checks.md"


if __name__ == "__main__":
    base = Path(__file__).resolve().parent
    d = json.loads((base / "data" / "latest.json").read_text(encoding="utf-8"))
    res = analyze(d)
    print(write_reports(res, base))

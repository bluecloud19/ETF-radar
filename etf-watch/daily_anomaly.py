#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单日资金流异常捕捉与实时解读（TODO 任务 3）。

口径纪律（D-030 / PITFALL-14 / TODO 任务 3）：
    单日净申赎 = (份额_t − 份额_{t−1}) × 当日 NAV / 1e8（亿元）
    事件前流通市值 = 份额_{t−1} × 当日不复权收盘价 / 1e8（亿元）
    异常强度 = |单日净申赎| / 事件前流通市值 × 100%
    - 分母取「事件前份额」而非事件后市值，避免大额申赎撑大分母稀释异常强度。
    - NAV 优先取当日官方单位净值；历史回查若官方仅提供最新 NAV，则以当日
      不复权收盘价代理，并在 nav_source 显式标注「close_proxy」。
    - 单日口径属逐日精确口径（Δ份额×当日NAV），与五档区间「端点差分×收盘价」
      近似（PITFALL-14，系统性偏低）区分展示，禁止混称。

解读纪律：仅输出 L1 描述、机制候选与「存量后果检查」（L1 事实延展），
不升级为 L2 因果断言，不输出买卖建议；缺数据项标「需人工核实」，不臆断。
"""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path

THRESHOLD_WATCH = 10.0      # 关注：|单日净申赎| / 事件前流通市值 ≥ 10%
THRESHOLD_EXTREME = 20.0    # 显著异常：≥ 20%
STAKE_LINE_PCT = 5.0        # 《证券法》权益变动披露/举牌线
STAKE_NEAR_PCT = 4.5        # 临近区下界
STAKE_WATCH_PCT = 4.0       # 关注区下界
STAKE_SNAPSHOT = Path(__file__).resolve().parent / "data" / "stake_line_monitor.json"

STOCK_IMPACT_CHECKLIST = [
    "流量→存量：单日 Δ份额如何改变 ETF 存量规模，完全复制下的持仓后果是什么",
    "监管阈值：单只 ETF 对单只成分股距 5% 举牌线的缓冲、已触线/临近/关注组数",
    "同一管理人合计：旗下多只指数产品对同一公司的合计持股是否触线（本口径未含管理人维度）",
    "规则口径：PCF 反推以公告为准；线性外推非承诺阈值；L1 事实延展不升级因果",
]

# 已核实验收对照基准（TODO.md 任务 3，2026-12-30 用户 Wind 终端截图）
VERIFIED_CASES = {
    "588060.SH@2026-12-25": {
        "name": "科创50ETF广发",
        "daily_flow_yi": 79.9476,          # 799,476 万元 ≈ 79.95 亿元（Wind 口径）
        "sse_shares_prev": 11407140000.0,  # 2026-12-24 上交所官方 TOT_VOL × 1e4
        "sse_shares_now": 21607140000.0,   # 2026-12-25 上交所官方 TOT_VOL × 1e4
        "delta_shares_yi": 102.0,          # 单日份额差 = 102 亿份
        "wind_nav": 0.7838,
        "wind_close": 0.784,
        "wind_prev_float_mv_yi": 89.0,     # Wind 流通值 89 亿（申购前）
        "ratio_pct": 89.8,                 # 79.95 / 89 ≈ 90%（按事件前市值口径）
        "source": "Wind 终端截图（用户 2026-12-30 提供，见 TODO.md 任务 3）",
        # 本机/手工复核（D-028 维度，不改 D-030 云端主源）：
        # etf-watch/data/raw_shadow/ricequant/verify_588060_20261225.json
        "rqdata_nav": 0.7838,              # size/units，与 Wind 一致（差 0）
        "rqdata_daily_flow_yi": 79.9476,   # 102 亿份 × 0.7838，与 Wind 零偏差
        "rqdata_prev_float_mv_yi": 89.4319776,
        "rqdata_ratio_pct": 89.3949,
        "rqdata_dev_pct": 0.0255,          # close/nav − 1，几乎平价
        "rqdata_close_proxy_bias_pct": 0.0255,  # 公开接口 close_proxy 79.968 相对精确值偏高
        "rqdata_evidence": "data/raw_shadow/ricequant/verify_588060_20261225.json",
    }
}


def classify(ratio_pct: float) -> str:
    """按事件前流通市值占比分级。"""
    if ratio_pct >= THRESHOLD_EXTREME:
        return "显著异常"
    if ratio_pct >= THRESHOLD_WATCH:
        return "关注"
    return "正常"


def load_stake_snapshot() -> dict | None:
    """读取举牌线缓冲快照（可选软依赖；缺失不阻断主报）。"""
    try:
        return json.loads(STAKE_SNAPSHOT.read_text(encoding="utf-8"))
    except Exception:
        return None


def stock_impact_check(row: dict, snapshot: dict | None = None) -> dict:
    """存量后果检查（L1 事实延展）：把单日流量转为存量与 5% 阈值距离。

    snapshot 为 raise_stake_monitor.py 产出的 data/stake_line_monitor.json；
    若快照交易日与扫描日不一致，显式标注，仅作存量风险背景，不作当日存量断言。
    """
    snap = load_stake_snapshot() if snapshot is None else snapshot
    code6 = str(row["code"]).split(".")[0]
    scan_day = str(row["date"]).replace("-", "")
    out = {
        "checked": True,
        "snapshot_available": bool(snap),
        "snapshot_date": None,
        "snapshot_aligned": False,
        "matched_fund": False,
        "breached_count": 0,
        "near_count": 0,
        "watch_count": 0,
        "closest_buffer_pp": None,
        "top_holdings": [],
        "rule_status": (
            "《证券法》持股达 5% 须三日内报告公告、期间不得买卖，现行有效；"
            "证监会 2026-10-09 征求意见稿拟豁免纯被动基金 5%–20% 权益披露与敏感期禁买，尚未落地"
        ),
        "manager_aggregation": "同一管理人旗下多只指数产品对同一公司的合计持股需人工核实（本口径未含管理人维度）",
        "caliber_boundary": "PCF 反推持股比例以上市公司公告为准；规模增量系线性外推，非承诺阈值",
    }
    if not snap:
        return out
    fund_rows = [f for f in snap.get("funds", []) if f.get("code") == code6]
    out["snapshot_date"] = fund_rows[0].get("trading_day") if fund_rows else None
    out["snapshot_aligned"] = bool(out["snapshot_date"] and out["snapshot_date"] == scan_day)
    pairs = [r for r in snap.get("rows", []) if r.get("fund_code") == code6]
    out["matched_fund"] = bool(pairs)
    if not pairs:
        return out
    out["breached_count"] = sum(1 for r in pairs if r["stake_pct"] >= STAKE_LINE_PCT)
    out["near_count"] = sum(1 for r in pairs if STAKE_NEAR_PCT <= r["stake_pct"] < STAKE_LINE_PCT)
    out["watch_count"] = sum(1 for r in pairs if STAKE_WATCH_PCT <= r["stake_pct"] < STAKE_NEAR_PCT)
    by_buffer = sorted(pairs, key=lambda r: abs(r["buffer_pp"]))
    out["closest_buffer_pp"] = round(by_buffer[0]["buffer_pp"], 4)
    out["top_holdings"] = [
        {"stock_name": r["stock_name"], "stake_pct": round(r["stake_pct"], 3),
         "buffer_pp": round(r["buffer_pp"], 3)}
        for r in sorted(pairs, key=lambda r: -r["stake_pct"])[:3]
    ]
    return out


def stock_impact_note(row: dict, check: dict | None = None) -> str:
    """生成存量后果检查文本（L1 事实延展，不升级因果、不给投资建议）。"""
    c = stock_impact_check(row) if check is None else check
    base = (
        f"存量后果检查（L1 事实延展，非因果断言）：{row['code']} 当日 Δ份额 "
        f"{row['delta_shares_yi']:+,.2f} 亿份 → 存量 {row['shares_now']/1e8:,.2f} 亿份；"
    )
    if not c["snapshot_available"]:
        return (base + "未关联到举牌线快照（运行 `python3 raise_stake_monitor.py` 生成 "
                f"`data/stake_line_monitor.json`）；{c['rule_status']}；{c['manager_aggregation']}。")
    if not c["matched_fund"]:
        return (base + f"举牌线快照 {c['snapshot_date']} 未覆盖本标的（可在 raise_stake_monitor.py "
                f"的 DEFAULT_FUNDS 中补充）；{c['rule_status']}；{c['manager_aggregation']}。")
    align = ("与扫描日一致" if c["snapshot_aligned"]
             else f"与扫描日 {row['date']} 不一致，仅作存量风险背景，不作当日存量断言")
    top = c["top_holdings"][0]
    specifics = (
        f"关联举牌线快照 {c['snapshot_date']}（{align}）：该 ETF 已触线(≥5%) {c['breached_count']} 组、"
        f"临近(4.5%–5%) {c['near_count']} 组、关注(4%–4.5%) {c['watch_count']} 组；"
        f"距 5% 最近缓冲 {c['closest_buffer_pp']:+.3f}pp（最高 {top['stock_name']} {top['stake_pct']:.3f}%）；"
    )
    return (base + specifics + c["rule_status"] + "；" + c["manager_aggregation"] + "；"
            + c["caliber_boundary"] + "。")


def explain(row: dict, sample_stats: dict | None = None, stock_check: dict | None = None) -> str:
    """生成单日异常解读（L1 描述 + 机制候选 + 存量后果检查，不作因果断言）。"""
    ratio = row["ratio_pct"]
    level = row["level"]
    direction = "净申购" if row["daily_flow_yi"] > 0 else "净赎回"
    parts = [
        f"【{level}】{row['name']}（{row['code']}）{row['date']} 单日{direction} "
        f"¥{row['daily_flow_yi']:,.2f} 亿，占事件前流通市值 ¥{row['prev_float_mv_yi']:,.2f} 亿的 "
        f"{ratio:.1f}%；份额由 {row['shares_prev']/1e8:,.2f} 亿份变为 {row['shares_now']/1e8:,.2f} 亿份"
        f"（Δ{row['delta_shares_yi']:+,.2f} 亿份）。"
    ]
    nav_note = ("当日官方单位净值" if row["nav_source"] == "official_nav"
                else f"当日不复权收盘价代理（{row['nav_source']}，历史官方 NAV 不可得）")
    parts.append(f"计价：Δ份额 × {nav_note} {row['nav']:.4f}；分母为事件前份额×当日收盘价，非申赎后市值。")
    if sample_stats:
        parts.append(
            f"历史/截面对照：本次扫描 {sample_stats['scanned']} 只的 |占比| 中位数 "
            f"{sample_stats['median_abs_ratio_pct']:.2f}%、95 分位 {sample_stats['p95_abs_ratio_pct']:.2f}%、"
            f"最大 {sample_stats['max_abs_ratio_pct']:.2f}%；本标的居第 {row['rank_abs_ratio']} 位。"
        )
    v = VERIFIED_CASES.get(f"{row['code']}@{row['date']}")
    if v:
        parts.append(
            f"已核实基准对照：Wind 当日净申赎 {v['daily_flow_yi']:.4f} 亿元、份额差 {v['delta_shares_yi']:.0f} 亿份、"
            f"按 Wind 事件前流通值 {v['wind_prev_float_mv_yi']:.0f} 亿算占比约 {v['ratio_pct']:.0f}%；"
            f"公开接口复算与 Wind 精确值偏差 {abs(row['daily_flow_yi']-v['daily_flow_yi'])/v['daily_flow_yi']*100:.2f}%。"
        )
        if "rqdata_daily_flow_yi" in v:
            parts.append(
                f"本机 RQData 逐日净值复核（size/units = {v['rqdata_nav']:.4f}）："
                f"单日净申赎 {v['rqdata_daily_flow_yi']:.4f} 亿元、占事件前流通市值 "
                f"{v['rqdata_prev_float_mv_yi']:.2f} 亿的 {v['rqdata_ratio_pct']:.2f}%，与 Wind 零偏差；"
                f"公开接口 close_proxy 较之偏高 {v['rqdata_close_proxy_bias_pct']:.4f}%。"
                f"复核证据 {v['rqdata_evidence']}，属 D-028 本机/手工维度，不改写 D-030 云端主源字段。"
            )
    if v and "rqdata_dev_pct" in v:
        dev_note = (f"当日偏离度 {row.get('dev_pct', 0):+.3f}%（逐日净值口径）"
                    if row["nav_source"] != "close_proxy"
                    else f"当日偏离度约 {v['rqdata_dev_pct']:+.4f}%（本机 RQData 逐日净值复核）")
    else:
        dev_note = (f"当日偏离度 {row.get('dev_pct', 0):+.3f}%"
                    if row["nav_source"] != "close_proxy" else "当日偏离度因历史官方 NAV 不可得未核实")
    parts.append(
        "机制候选（L1 描述，不升级因果）：①单只 or 少数机构大额一级市场申购/赎回；"
        "②做市商为应对二级流动性冲击的申赎与库存调整；③折溢价套利（"
        f"{dev_note}、成交额 ¥{row.get('amount_yi', 0):,.2f} 亿可辅助观察）。"
        "具体成因须结合申赎清单、做市与公告核实，不作因果断言。"
    )
    if v and "rqdata_dev_pct" in v:
        parts.append(
            "因当日几乎平价（偏离度约 "
            f"{v['rqdata_dev_pct']:+.4f}%），③折溢价套利驱动可能性低，L1 主候选仍为①/②；"
            "本句为权重提示，不构成因果断言。"
        )
    parts.append(
        "资金面含义：大额申购会即时扩张存量规模并压低溢价（或加深折价）、同时稀释后续占比分母；"
        "五档区间净流入采用端点差分×收盘价近似（PITFALL-14，系统性偏低），与本单日逐日口径不可直接相加或混称精确。"
    )
    parts.append(stock_impact_note(row, stock_check))
    return "".join(parts)


def scan(rows: list[dict], target_date: str, prev_date: str, caliber: str = "") -> dict:
    """对逐日份额计算结果做异常扫描与解读。

    rows 每项需含：code, name, date, shares_prev, shares_now, close, nav,
                   nav_source, daily_flow_yi, prev_float_mv_yi, ratio_pct,
                   可选 dev_pct / amount_yi / group。
    """
    abs_ratios = sorted((abs(r["ratio_pct"]) for r in rows), reverse=True)
    n = len(abs_ratios)
    if n:
        median = abs_ratios[n // 2]
        p95 = abs_ratios[max(0, int(n * 0.05) - 1)]
        mx = abs_ratios[0]
    else:
        median = p95 = mx = 0.0
    stats = {
        "scanned": n,
        "median_abs_ratio_pct": round(median, 3),
        "p95_abs_ratio_pct": round(p95, 3),
        "max_abs_ratio_pct": round(mx, 3),
    }
    anomalies = []
    for r in rows:
        item = dict(r)
        item["level"] = classify(item["ratio_pct"])
        item["rank_abs_ratio"] = abs_ratios.index(abs(item["ratio_pct"])) + 1 if n else 0
        if item["level"] != "正常":
            check = stock_impact_check(item)
            item["stock_impact"] = check
            item["interpretation"] = explain(item, stats, check)
            anomalies.append(item)
    anomalies.sort(key=lambda x: -abs(x["ratio_pct"]))
    return {
        "date": target_date,
        "prev_trading_date": prev_date,
        "caliber": caliber or "单日净申赎 = (份额_t − 份额_{t−1}) × 当日NAV / 1e8；异常强度 = |单日净申赎| / (份额_{t−1} × 当日收盘价 / 1e8) × 100%",
        "thresholds": {"watch_pct": THRESHOLD_WATCH, "extreme_pct": THRESHOLD_EXTREME},
        "stock_impact_checklist": STOCK_IMPACT_CHECKLIST,
        "sample_stats": stats,
        "anomaly_count": len(anomalies),
        "extreme_count": sum(1 for a in anomalies if a["level"] == "显著异常"),
        "anomalies": anomalies,
        "verified_cases": VERIFIED_CASES,
        "disclaimer": "L1 描述、机制候选与存量后果检查（L1 事实延展），非因果断言、非投资建议；历史 NAV 不可得时以当日不复权收盘价代理并标注。",
    }


def build_anomaly_md(result: dict | None) -> str:
    """追加到 daily_report.md 的 Markdown 板块。"""
    if not result or not result.get("anomalies"):
        return ("\n## 单日资金流异常捕捉\n\n"
                "当前尚无逐日份额扫描结果（运行 `python3 fetch_exchange.py --anomaly-only` 生成 "
                "`data/daily_anomalies.json`）。阈值：≥10% 关注、≥20% 显著异常；分母为事件前流通市值。\n")
    lines = [
        "\n## 单日资金流异常捕捉与实时解读",
        "",
        f"> 扫描日期 {result['date']}（对比前一交易日 {result['prev_trading_date']}）；"
        f"共扫描 {result['sample_stats']['scanned']} 只，触发 **{result['anomaly_count']}** 只"
        f"（显著异常 {result['extreme_count']} 只）。",
        f"> 口径：{result['caliber']}",
        f"> 阈值：|占比| ≥ {result['thresholds']['watch_pct']:.0f}% 关注，≥ {result['thresholds']['extreme_pct']:.0f}% 显著异常。",
        f"> {result['disclaimer']}",
        "",
        "| 级别 | 代码 | 名称 | 单日净申赎(亿) | 事件前市值(亿) | 占比 | Δ份额(亿份) | NAV来源 |",
        "|---|---|---|---:|---:|---:|---:|---|",
    ]
    for a in result["anomalies"]:
        lines.append(
            f"| **{a['level']}** | {a['code']} | {a['name']} | {a['daily_flow_yi']:+,.2f} | "
            f"{a['prev_float_mv_yi']:,.2f} | {a['ratio_pct']:+.1f}% | {a['delta_shares_yi']:+,.2f} | {a['nav_source']} |"
        )
    lines.append("")
    for a in result["anomalies"][:8]:
        lines.append(f"- {a['interpretation']}")
    lines.append("")
    lines.append("> 存量后果检查清单（L1 事实延展，每笔异常必过）：")
    for i, item in enumerate(STOCK_IMPACT_CHECKLIST, 1):
        lines.append(f"> {i}. {item}")
    lines.append("")
    return "\n".join(lines)


def build_anomaly_panel(result: dict | None) -> str:
    """追加到 index.html 的 HTML 板块（不新增 svg.chart，保持 15 张 FIG 编号不变）。"""
    esc = lambda s: (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))
    if not result or not result.get("anomalies"):
        return ('<div class="section-rule">PART V-b · 单日资金流异常捕捉</div>'
                '<div class="callout">当前尚无逐日份额扫描结果；运行 '
                '<code>python3 fetch_exchange.py --anomaly-only</code> 生成 '
                '<code>data/daily_anomalies.json</code> 后自动呈现。'
                '阈值：≥10% 关注、≥20% 显著异常；分母为事件前流通市值。</div>')
    st = result["sample_stats"]
    rows = "".join(
        f'<tr><td><b>{esc(a["level"])}</b></td><td>{esc(a["code"])}</td><td>{esc(a["name"])}</td>'
        f'<td class="num {"up" if a["daily_flow_yi"]>=0 else "down"}">{a["daily_flow_yi"]:+,.2f}</td>'
        f'<td class="num">{a["prev_float_mv_yi"]:,.2f}</td>'
        f'<td class="num {"up" if a["ratio_pct"]>=0 else "down"}">{a["ratio_pct"]:+.1f}%</td>'
        f'<td class="num">{a["delta_shares_yi"]:+,.2f}</td><td>{esc(a["nav_source"])}</td></tr>'
        for a in result["anomalies"]
    )
    notes = "".join(f'<li>{esc(a["interpretation"])}</li>' for a in result["anomalies"][:8])
    return f"""
<div class="section-rule">PART V-b · 单日资金流异常捕捉与实时解读（逐日份额 × 当日 NAV）</div>
<div class="callout"><b>扫描 {esc(result['date'])}（对比 {esc(result['prev_trading_date'])}）：</b>
共 {st['scanned']} 只，触发 <b>{result['anomaly_count']}</b> 只（显著异常 {result['extreme_count']} 只）；
|占比| 中位数 {st['median_abs_ratio_pct']:.2f}%、95 分位 {st['p95_abs_ratio_pct']:.2f}%、最大 {st['max_abs_ratio_pct']:.2f}%。
阈值：≥{result['thresholds']['watch_pct']:.0f}% 关注、≥{result['thresholds']['extreme_pct']:.0f}% 显著异常；
分母为事件前流通市值（份额<sub>t−1</sub>×当日收盘价），避免申赎后市值稀释异常强度。
口径：{esc(result['caliber'])}。{esc(result['disclaimer'])}<br>
<b>存量后果检查（每笔异常必过）：</b>{'；'.join(f'{i}. {esc(x)}' for i, x in enumerate(STOCK_IMPACT_CHECKLIST, 1))}</div>
<div class="scroll"><table><thead><tr><th>级别</th><th>代码</th><th>名称</th><th class="num">单日净申赎(亿)</th>
<th class="num">事件前市值(亿)</th><th class="num">占比</th><th class="num">Δ份额(亿份)</th><th>NAV来源</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<details><summary>展开异常实时解读（L1 描述、机制候选与存量后果检查）</summary><ul class="method">{notes}</ul></details>
"""

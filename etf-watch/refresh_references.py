#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P1-1 / P1-2 取数与刷新脚本（B4 + B5）。

设计目的
--------
把此前对话期手工完成的「P1-1 全市场总量参照」与「P1-2 政策节点事件窗口」
从一次性补数改为可审计、可复跑的标准流水线：

    --plan       按 data/market_scope_9index.json / universe.json / event_windows.json
                 生成 Wind MCP 串行取数分批清单（每批≤10只，含精确问句与落盘文件名）
    （人工/自动化按清单调用 Wind MCP，把逐只原值落盘到 data/raw_refs/*.json）
    --apply      从 data/raw_refs 读取逐只原值，完成 PITFALL-08 日期过滤、
                 PITFALL-09 单位归一化、逐只求和、A/B/C/D 判定、
                 四阶段自洽校验与 B5 待核查清单刷新
    --watchlist  输出跨源冲突 / B 级锚点 / 未确认篮子的状态与到期提醒

重要约束
--------
1. 本脚本不直接调用 Wind MCP（MCP 由宿主/自动化逐批串行执行）；脚本负责
   「生成可执行取数计划 + 对落盘原值做确定性复算」，杜绝手算与手填。
2. 默认 dry-run，只输出 diff；显式 --write 才覆盖目标 JSON。
3. 缺少逐只原值底稿的锚点/阶段一律标 RAW_MISSING 并保留现值，不猜数、不填零。
4. 判定阈值固定为规则 v2（A ≤1%），不因单次不一致调整阈值凑结论。
5. 全部防御对齐 PITFALL-01～10（本脚本取数与确定性复算范围）；PITFALL-11～16 为份额复现、时间守卫与日 K 线切换，见 data/provenance.json。尤其：
   - 跨多日只用「区间累计净流入额」，单日一律用「每日净流入额」（PITFALL-07）
   - 单日返回「前1日/后1日」多行时按日期列严格过滤（PITFALL-08）
   - 逐列读取 columns[].unit 归一化为亿元（PITFALL-09/10）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
RAW_DIR = DATA / "raw_refs"
BATCH_SIZE = 10
A_THRESHOLD_PCT = 1.0


# ---------------------------------------------------------------------------
# 基础工具：单位归一化、日期过滤、交易日计数
# ---------------------------------------------------------------------------

UNIT_FACTORS = {
    "亿元": 1.0,
    "亿元(人民币)": 1.0,
    "百万元": 1e-2,
    "万元": 1e-4,
    "元": 1e-8,
    "人民币元": 1e-8,
}


def normalize_unit(value, unit: str | None, field: str = "value") -> float:
    """PITFALL-09：逐批按 columns[].unit 归一化为亿元。"""
    if value is None or value == "" or value == "-":
        return 0.0
    try:
        v = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 不是数值: {value!r}") from exc
    if not unit:
        return v
    u = str(unit).strip()
    key = next((k for k in UNIT_FACTORS if k and (k == u or k in u)), None)
    if key is None:
        # 未知单位时拒绝静默通过，防止 100× / 1e8× 量级错误
        raise ValueError(f"未知单位 {unit!r}（{field}={v}），请显式映射后重跑")
    return v * UNIT_FACTORS[key]


def date_in_range(d: str, start: str | None, end: str | None) -> bool:
    if start and d < start:
        return False
    if end and d > end:
        return False
    return True


# parse_rows 的静默失败告警收集器：上游 Wind 改列名时，别名链全 miss 会静默丢行/归零，
# 这里累积告警，由 cmd_apply 在结尾统一 flush 到 report，把静默失败变成可见失败（D-018）。
_PARSE_WARNINGS: list[str] = []


def parse_rows(obj: dict, target_date: str | None = None,
               start: str | None = None, end: str | None = None) -> dict[str, float]:
    """把 raw_refs 中的 rows 归一化为 {code: 亿元}。

    支持两种形态：
    - dict: {"510300.SH": 195.5919, ...}（沿用 market_reference_details.json 底稿）
    - list: [{"code":..., "date":..., "value":..., "unit":...}, ...]
      当 list 含 date 且给出 target_date 时按 PITFALL-08 严格过滤；
      每行可自带 unit，否则回退到 obj['meta']['unit']。
    """
    meta = obj.get("meta", {})
    default_unit = meta.get("unit") or obj.get("unit")
    rows = obj.get("rows", obj)
    out: dict[str, float] = {}
    if isinstance(rows, dict):
        for code, val in rows.items():
            if not re.match(r"^\d{6}\.(SH|SZ|BJ|OF)$", str(code)):
                continue
            out[str(code)] = out.get(str(code), 0.0) + normalize_unit(val, default_unit, code)
        return out
    if not isinstance(rows, list):
        raise ValueError("rows 必须是 dict 或 list")
    for row in rows:
        code = row.get("code") or row.get("windcode") or row.get("Wind代码")
        if not code:
            _PARSE_WARNINGS.append(
                f"parse_rows: 行缺少 code（code/windcode/Wind代码 全 miss），已跳过；"
                f"上游 Wind 可能已改列名。行内容: {json.dumps(row, ensure_ascii=False)[:80]}")
            continue
        code = str(code).strip()
        d = row.get("date") or row.get("日期") or row.get("trade_date")
        if d:
            d = str(d)[:10]
            if target_date and d != target_date:
                continue  # PITFALL-08：过滤「前1日/后1日」
            if not date_in_range(d, start, end):
                continue
        elif target_date:
            # 无日期列却要求单日过滤时，宁可不纳入也不静默混入前后1日
            continue
        val = row.get("value")
        if val is None:
            val = (row.get("净流入额（亿元）") or row.get("每日净流入额")
                   or row.get("区间累计净流入额") or row.get("成交额")
                   or row.get("流通市值"))
        if val is None:
            _PARSE_WARNINGS.append(
                f"parse_rows: {code} 数值字段全 miss（value/净流入额（亿元）/每日净流入额/"
                f"区间累计净流入额/成交额/流通市值），按 0 计；上游 Wind 可能已改列名。")
        unit = row.get("unit") or default_unit
        out[code] = out.get(code, 0.0) + normalize_unit(val, unit, code)
    return out


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def save_json(path: Path, obj: dict) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def trading_days(start: str, end: str) -> int:
    """依据 data/trading_calendar.json 统计区间内 A 股交易日数。"""
    cal = load_json(DATA / "trading_calendar.json")["calendars"]
    holidays: set[str] = set()
    makeup_closed: set[str] = set()
    for year in {start[:4], end[:4]}:
        y = cal.get(year, {})
        for h in y.get("holiday_ranges", []):
            d0 = datetime.strptime(h["start"], "%Y-%m-%d").date()
            d1 = datetime.strptime(h["end"], "%Y-%m-%d").date()
            cur = d0
            while cur <= d1:
                holidays.add(cur.isoformat())
                cur += timedelta(days=1)
        makeup_closed.update(y.get("makeup_weekend_closed", []))
    d0 = datetime.strptime(start, "%Y-%m-%d").date()
    d1 = datetime.strptime(end, "%Y-%m-%d").date()
    n = 0
    cur = d0
    while cur <= d1:
        iso = cur.isoformat()
        if cur.weekday() < 5 and iso not in holidays and iso not in makeup_closed:
            n += 1
        cur += timedelta(days=1)
    return n


def verdict_of(diff_pct: float, out_of_scope: bool = False) -> str:
    if out_of_scope:
        return "D 不可复现（口径越界）"
    if abs(diff_pct) <= A_THRESHOLD_PCT:
        return "A 一致"
    return "B 方向一致·幅度差"


def r4(x: float) -> float:
    return round(float(x), 4)


def r2(x: float) -> float:
    return round(float(x), 2)


# ---------------------------------------------------------------------------
# --plan：生成串行取数分批清单
# ---------------------------------------------------------------------------

def chunks(seq: list[str], size: int = BATCH_SIZE) -> list[list[str]]:
    return [seq[i:i + size] for i in range(0, len(seq), size)]


def make_batches(scope: str, metric: str, codes: list[str],
                 start: str | None, end: str | None, save_as: str,
                 note: str) -> list[dict]:
    period = f"{start} 至 {end}" if start and end else (start or end)
    if metric == "区间累计净流入额":
        q = f"查询{{codes}}在{period}的区间累计净流入额"
        defense = "PITFALL-01（仅单独请求区间累计，禁止与每日字段同请求）；PITFALL-06（兼容两种区间列名）；PITFALL-09（逐批读 columns[].unit 归一化亿元）"
    elif metric == "每日净流入额":
        q = f"查询{{codes}}在{period}的每日净流入额"
        defense = "PITFALL-07（单日一律用每日净流入额）；PITFALL-08（返回前1日/后1日多行时按日期列严格过滤）；PITFALL-09（逐批读 columns[].unit）"
    elif metric == "成交额":
        q = f"查询{{codes}}在{period}的成交额"
        defense = "PITFALL-09（逐批读 columns[].unit，亿元×1/百万元÷100/元÷1e8；与 get_fund_kline 交叉验证）"
    else:
        q = f"查询{{codes}}在{period}的{metric}"
        defense = "PITFALL-09（逐批读 columns[].unit）"
    out = []
    for i, batch in enumerate(chunks(codes), 1):
        out.append({
            "batch_id": f"{save_as.replace('.json','')}_B{i:02d}",
            "scope": scope,
            "metric": metric,
            "start": start,
            "end": end,
            "codes": batch,
            "question": q.replace("{codes}", ",".join(batch)),
            "save_as": f"data/raw_refs/{save_as}",
            "defenses": defense,
            "note": note,
        })
    return out


def cmd_plan(args) -> int:
    scope_all = load_json(DATA / "market_scope_9index.json")["all"]
    universe = load_json(DATA / "universe.json")
    pool_codes = universe["codes"] if isinstance(universe.get("codes"), list) else list(universe["all"].keys())
    # 研报回溯与事件窗口沿用 ≥10亿核心层 73 只历史口径，保证历史可比、不篡改回溯记录
    core_codes = universe.get("core_layer_codes") or pool_codes
    ev_cfg = load_json(DATA / "event_windows.json")
    basket = load_json(DATA / "r01_basket.json")["basket"]
    cand_codes = [b["code"] for b in basket]

    batches: list[dict] = []
    if args.scope in ("event", "all"):
        for w in ev_cfg["windows"]:
            batches += make_batches(
                scope=f"P1-2 {w['stage']} ({w['label']})",
                metric="区间累计净流入额",
                codes=core_codes,
                start=w["start"], end=w["end"],
                save_as=f"event_{w['stage']}.json",
                note=f"{len(core_codes)}只核心层池（≥10亿，历史研报对照口径）；逐阶段单独请求；落盘后运行 --apply --write",
            )
        for a in ev_cfg.get("single_day_anchors", []):
            batches += make_batches(
                scope="P1-2 单日锚点", metric="每日净流入额",
                codes=cand_codes, start=a["date"], end=a["date"],
                save_as=f"event_single_{a['date'].replace('-','')}.json",
                note=f"对照研报 {a['published_yi']} 亿，按日期列过滤",
            )

    if args.scope in ("market", "all"):
        all_codes = list(scope_all.keys())
        # 存量参照不再走 raw_refs/market_stock_152.json（死约定，已废弃 D-018）：该文件名从未落盘，
        # 权威数据源 = market_scope_9index.json 的 market_mv_yi（get_fund_price_indicators 流通市值，
        # PITFALL-05），由 --apply 直接读该字段回填 stock_reference，无需 --plan 生成取数批次。
        anchor_specs = [
            ("market_turnover_20261222", "成交额", all_codes, "2026-12-22", "2026-12-22", "MR11 六只头部成交额 + 全市场成交额边界"),
            ("market_flow_1201_1222", "区间累计净流入额", all_codes, "2026-12-01", "2026-12-22", "MR01 12月累计"),
            ("market_flow_1101_1222", "区间累计净流入额", core_codes, "2026-11-01", "2026-12-22", "MR03 11月以来"),
            ("market_flow_0928_1222", "区间累计净流入额", core_codes, "2026-09-28", "2026-12-22", "MR06 9/28以来"),
            ("market_flow_1214_1218", "区间累计净流入额", core_codes, "2026-12-14", "2026-12-18", "MR07 R02 越界对照"),
            ("market_flow_1126", "每日净流入额", all_codes, "2026-11-26", "2026-11-26", "MR02 11/26单日"),
            ("market_flow_1207", "每日净流入额", all_codes, "2026-12-07", "2026-12-07", "MR04 12/7单日"),
            ("market_flow_1224", "每日净流入额", all_codes, "2026-12-24", "2026-12-24", "MR05 12/24单日 + MR08/09/10 按指数分组"),
        ]
        for name, metric, codes, s, e, note in anchor_specs:
            batches += make_batches("P1-1 " + note, metric, codes, s, e, name + ".json", note)

    payload = {
        "meta": {
            "generated_at": now_str(),
            "script": "refresh_references.py --plan",
            "batch_size": BATCH_SIZE,
            "total_batches": len(batches),
            "total_codes_in_pool": len(pool_codes),
            "total_codes_in_scope": len(scope_all),
            "execution": "串行逐批调用 Wind Finance MCP（严禁并行；遇 QPS 报错降级每批 5 只）",
            "raw_schema": {
                "meta": {"unit": "逐列 unit（元/万元/百万元/亿元）", "metric": "...", "start": "...", "end": "...", "fetched_at": "..."},
                "rows": [{"code": "510300.SH", "date": "2026-12-24", "value": 29.38, "unit": "亿元"}],
                "unit_rule": "PITFALL-10：必须逐列读 columns[].unit 换算成亿元，禁止按批次套用单一单位",
                "alt_rows": "也兼容 {code: value} 字典（沿用 market_reference_details.json 底稿）",
            },
            "next_step": "按 question 逐批取数并把归一化后的结果合并写入 save_as，然后运行 python3 refresh_references.py --apply --write",
        },
        "batches": batches,
    }
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        save_json(p, payload)
        print(f"计划已写入 {p}，共 {len(batches)} 批")
    else:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------------------
# --apply：从 raw_refs 确定性复算
# ---------------------------------------------------------------------------

def load_raw_dir(raw_dir: Path) -> dict[str, dict]:
    if not raw_dir.exists():
        return {}
    return {p.stem: load_json(p) for p in sorted(raw_dir.glob("*.json"))}


def calc_stage_from_raw(raw: dict, w: dict, idx_map: dict[str, str],
                        cand_codes: set[str]) -> dict:
    """按事件窗口单个阶段的逐只原值重算全部指标，schema 与 event_windows_metrics.json 一致。"""
    rows = parse_rows(raw, start=w["start"], end=w["end"])
    buckets = w.get("_style_buckets", {})
    smg = set(buckets.get("中小盘+成长", []))
    big_set = set(buckets.get("大盘", []))
    six = set(buckets.get("r01_six_index", [])) or (big_set | smg)
    ndays = trading_days(w["start"], w["end"])

    by_index: dict[str, float] = {}
    cand18_total = 0.0
    for code, val in rows.items():
        idx = idx_map.get(code)
        if not idx:
            continue
        by_index[idx] = round(by_index.get(idx, 0.0) + val, 4)
        if code in cand_codes:
            cand18_total += val

    total = sum(rows.values())
    small_mid_growth = sum(v for i, v in by_index.items() if i in smg)
    big = sum(v for i, v in by_index.items() if i in big_set)
    star50 = by_index.get(buckets.get("q03_star50", "科创50"), 0.0)
    six_total = sum(v for i, v in by_index.items() if i in six)
    six_smg = sum(v for i, v in by_index.items() if i in six and i in smg)
    six_star50 = by_index.get(buckets.get("q03_star50", "科创50"), 0.0)
    dom = max(by_index, key=by_index.get) if by_index else "-"
    pos = sum(1 for v in by_index.values() if v > 0)
    bpos = sum(1 for i, v in by_index.items() if i in big_set and v > 0
               ) + sum(1 for i, v in by_index.items() if i in smg and v > 0)
    daily_avg = total / ndays if ndays else 0.0
    pub_daily = w.get("published_daily_avg_yi")
    return {
        "stage": w["stage"],
        "label": w["label"],
        "range": f"{w['start']}~{w['end']}",
        "trading_days": ndays,
        "total_yi": r4(total),
        "daily_avg_yi": r2(daily_avg),
        "published_daily_avg_yi": pub_daily,
        "daily_avg_diff_pct": r2((daily_avg / pub_daily - 1) * 100) if pub_daily else None,
        "candidate18_total_yi": r4(cand18_total),
        "candidate18_daily_avg_yi": r2(cand18_total / ndays) if ndays else 0.0,
        "by_index_yi": {k: r4(v) for k, v in sorted(by_index.items(), key=lambda x: -x[1])},
        "by_style_yi": {"大盘": r4(big), "中小盘+成长": r4(small_mid_growth)},
        "small_mid_growth_yi": r4(small_mid_growth),
        "small_mid_growth_share_pct": r2(small_mid_growth / total * 100) if total else 0.0,
        "star50_yi": r4(star50),
        "star50_share_pct": r2(star50 / total * 100) if total else 0.0,
        "six_index_total_yi": r4(six_total),
        "six_index_small_mid_growth_yi": r4(six_smg),
        "six_index_small_mid_growth_share_pct": r2(six_smg / six_total * 100) if six_total else 0.0,
        "six_index_star50_share_pct": r2(six_star50 / six_total * 100) if six_total else 0.0,
        "style_diffusion_index": f"{pos}/{len(by_index)}",
        "style_diffusion_bucket": f"{bpos}/2",
        "dominant_index": dom,
    }


def apply_events(raw: dict, cfg: dict, idx_map: dict[str, str],
                 cand_codes: set[str], existing: dict, write: bool,
                 report: list[str]) -> dict | None:
    buckets = cfg["meta"]["style_buckets"]
    wmap = {w["stage"]: {**w, "_style_buckets": buckets} for w in cfg["windows"]}
    needed = [f"event_{w['stage']}" for w in cfg["windows"]]
    missing = [k for k in needed if k not in raw]
    if missing:
        report.append(f"[EVENT] RAW_MISSING: {', '.join(missing)}（保留现有 event_windows_metrics.json，不猜数）")
    if len(missing) == len(needed):
        return None
    stages = []
    for w in cfg["windows"]:
        key = f"event_{w['stage']}"
        if key in raw:
            stages.append(calc_stage_from_raw(raw[key], wmap[w["stage"]], idx_map, cand_codes))
        elif existing.get("stages"):
            old = next((s for s in existing["stages"] if s["stage"] == w["stage"]), None)
            if old:
                stages.append(old)
    consistency = existing.get("meta", {}).get("consistency", "")
    if not missing and stages:
        tot = r4(sum(s["total_yi"] for s in stages))
        consistency = f"脚本复算四阶段合计 {tot} 亿（逐只原值来自 data/raw_refs/event_S*.json，PITFALL-01/07/08/09 已防御）"
        report.append(f"[EVENT] 四阶段合计重算 = {tot} 亿")
    out = {
        "meta": {
            **existing.get("meta", {}),
            "created_at": existing.get("meta", {}).get("created_at", now_str()),
            "updated_at": now_str(),
            "refreshed_by": "refresh_references.py --apply",
            "raw_dir": str(RAW_DIR.relative_to(BASE)),
            "consistency": consistency,
        },
        "stages": stages,
        "q03": existing.get("q03", {}),
    }
    s4_raw = raw.get("event_S4")
    s4 = next((s for s in stages if s["stage"] == "S4"), None)
    if s4_raw and s4:
        out["q03"] = recalc_q03(s4, s4_raw, cfg, cand_codes, existing.get("q03", {}))
    old_map = {s["stage"]: s for s in existing.get("stages", [])}
    for s in stages:
        o = old_map.get(s["stage"])
        if o and abs(s["total_yi"] - o["total_yi"]) > 0.02:
            report.append(f"[EVENT] {s['stage']} total_yi 变化: {o['total_yi']} -> {s['total_yi']}")
    if write and not missing:
        save_json(DATA / "event_windows_metrics.json", out)
        report.append("[EVENT] 已写入 data/event_windows_metrics.json")
    return out


def recalc_q03(s4: dict, raw_s4: dict, cfg: dict,
               cand_codes: set[str], old_q03: dict) -> dict:
    buckets = cfg["meta"]["style_buckets"]
    smg = set(buckets["中小盘+成长"])
    six = set(buckets.get("r01_six_index", [])) or (set(buckets["大盘"]) | smg)
    pub = old_q03.get("published_small_mid_growth_share_pct", 74)
    pub_star = old_q03.get("published_star50_share_pct", 25)
    rows = parse_rows(raw_s4, start=s4["range"].split("~")[0], end=s4["range"].split("~")[1])
    idx_map = {c: v.get("index") for c, v in load_json(DATA / "code_name_map.json").items()}
    cand_by_index: dict[str, float] = {}
    for code, val in rows.items():
        if code in cand_codes and code in idx_map:
            i = idx_map[code]
            cand_by_index[i] = cand_by_index.get(i, 0.0) + val
    c6_total = sum(v for i, v in cand_by_index.items() if i in six)
    c6_smg = sum(v for i, v in cand_by_index.items() if i in smg)
    c6_star = cand_by_index.get(buckets["q03_star50"], 0.0)
    return {
        **old_q03,
        "pool73_nine_index": {
            "numerator_yi": s4["small_mid_growth_yi"],
            "denominator_yi": s4["total_yi"],
            "small_mid_growth_share_pct": s4["small_mid_growth_share_pct"],
            "star50_yi": s4["star50_yi"],
            "star50_share_pct": s4["star50_share_pct"],
            "diff_pct_vs_pub": [r2(s4["small_mid_growth_share_pct"] - pub),
                                r2(s4["star50_share_pct"] - pub_star)],
        },
        "pool73_six_index": {
            "numerator_yi": s4["six_index_small_mid_growth_yi"],
            "denominator_yi": s4["six_index_total_yi"],
            "small_mid_growth_share_pct": s4["six_index_small_mid_growth_share_pct"],
            "star50_yi": s4["star50_yi"],
            "star50_share_pct": s4["six_index_star50_share_pct"],
            "diff_pct_vs_pub": [r2(s4["six_index_small_mid_growth_share_pct"] - pub),
                                r2(s4["six_index_star50_share_pct"] - pub_star)],
        },
        "candidate18_six_index": {
            "numerator_yi": r4(c6_smg),
            "denominator_yi": r4(c6_total),
            "small_mid_growth_share_pct": r2(c6_smg / c6_total * 100) if c6_total else 0.0,
            "star50_share_pct": r2(c6_star / c6_total * 100) if c6_total else 0.0,
            "diff_pct_vs_pub": [r2((c6_smg / c6_total * 100) - pub) if c6_total else 0.0,
                                r2((c6_star / c6_total * 100) - pub_star) if c6_total else 0.0],
        },
    }


def apply_market(raw: dict, scope_all: dict, pool_codes: set[str],
                 idx_map: dict[str, str], existing: dict, write: bool,
                 report: list[str]) -> dict:
    out = json.loads(json.dumps(existing))

    def total_of(key: str, codes: set[str] | None = None,
                 start: str | None = None, end: str | None = None) -> tuple[float | None, int]:
        if key not in raw:
            return None, 0
        rows = parse_rows(raw[key], target_date=start if start == end else None,
                          start=start, end=end)
        sel = {c: v for c, v in rows.items() if (codes is None or c in codes)}
        return r4(sum(sel.values())), len(sel)

    # 存量参照：权威数据源 = market_scope_9index.json 的 market_mv_yi（get_fund_price_indicators
    # 流通市值，PITFALL-05）。不再依赖 raw_refs/market_stock_152.json（死约定，已废弃 D-018）。
    scope = load_json(DATA / "market_scope_9index.json")
    mv = scope.get("market_mv_yi") or {}
    if mv:
        st = mv.get("all152", 0.0)
        p = mv.get("pool73", 0.0)
        out["stock_reference"] = {
            **existing.get("stock_reference", {}),
            "pool73": p,
            "diff79": mv.get("diff79", 0.0),
            "all152": st,
            "pool73_coverage_pct": r2(p / st * 100) if st else 0.0,
            "diff_share_pct": mv.get("diff_share_pct", 0.0),
            "by_index_counts": scope.get("by_index_counts", {}),
            "updated_at": now_str(),
            "refreshed_by": "refresh_references.py --apply（源 market_scope_9index.json.market_mv_yi）",
        }
        report.append(f"[MARKET] 存量参照已从 market_scope_9index.json 重算 "
                      f"pool73={p} diff79={mv.get('diff79')} all152={st}")
    else:
        report.append("[MARKET] 存量参照源缺失：market_scope_9index.json.market_mv_yi 为空（保留现有 stock_reference）")

    six_top = {"510300.SH", "159915.SZ", "588000.SH", "588080.SH", "510050.SH", "159922.SZ"}
    all_set = set(scope_all)
    spec = {
        "MR01": ("market_flow_1201_1222", all_set, "all152"),
        "MR02": ("market_flow_1126", all_set, "all152"),
        "MR03": ("market_flow_1101_1222", pool_codes, "pool73"),
        "MR04": ("market_flow_1207", all_set, "all152"),
        "MR05": ("market_flow_1224", all_set, "all152"),
        "MR06": ("market_flow_0928_1222", pool_codes, "pool73"),
        "MR07": ("market_flow_1214_1218", pool_codes, "pool73"),
        "MR11": ("market_turnover_20261222", six_top, "all152"),
    }
    for a in out["anchors"]:
        aid = a["id"]
        if aid in spec:
            key, codes, field = spec[aid]
            v, n = total_of(key, codes)
            if v is None or (codes == all_set and n < len(scope_all) - 1):
                report.append(f"[MARKET] {aid} RAW_MISSING: {key}（保留现值 {a['value']}）")
                continue
            pub = a["published"]
            diff_pct = r2((v / pub - 1) * 100) if pub else 0.0
            old_v = a.get("value")
            if old_v is not None and abs(v - old_v) > 0.02:
                report.append(f"[MARKET] {aid} 变化: {old_v} -> {v}（diff_pct {a.get('diff_pct')} -> {diff_pct}）")
            a[field] = v
            a["value"] = v
            a["diff_pct"] = diff_pct
            a["verdict"] = verdict_of(diff_pct, aid == "MR07")
            a["fetched_at"] = raw[key].get("meta", {}).get("fetched_at", now_str())
            a["refreshed_by"] = "refresh_references.py --apply"

    # MR08/09/10：12/24 按跟踪指数分组（科创50 / 沪深300 / 中证1000 全量 49 只）
    grp_key = "market_flow_1224" if "market_flow_1224" in raw else "market_flow_1224_partial"
    if grp_key in raw:
        rows = parse_rows(raw[grp_key], target_date="2026-12-24")
        group_map = {"MR08": "科创50", "MR09": "沪深300", "MR10": "中证1000"}
        for a in out["anchors"]:
            idx = group_map.get(a["id"])
            if not idx:
                continue
            cs = [c for c, i in idx_map.items() if i == idx]
            v = r4(sum(rows.get(c, 0.0) for c in cs))
            pub = a["published"]
            diff_pct = r2((v / pub - 1) * 100) if pub else 0.0
            old_v = a.get("value")
            if old_v is not None and abs(v - old_v) > 0.02:
                report.append(f"[MARKET] {a['id']}({idx}, {len(cs)}只) 变化: {old_v} -> {v}")
            a["pool73"] = v
            a["all152"] = v
            a["value"] = v
            a["diff_pct"] = diff_pct
            a["verdict"] = verdict_of(diff_pct)
            a["refreshed_by"] = "refresh_references.py --apply"

    rs = out["meta"].setdefault("repro_summary", {})
    rs["A_consistent"] = sum(1 for a in out["anchors"] if a["verdict"].startswith("A"))
    rs["B_magnitude_gap"] = sum(1 for a in out["anchors"] if a["verdict"].startswith("B"))
    rs["D_out_of_scope"] = sum(1 for a in out["anchors"] if a["verdict"].startswith("D"))
    rs["total_anchors"] = len(out["anchors"])
    out["meta"]["updated_at"] = now_str()
    out["meta"]["refreshed_by"] = "refresh_references.py --apply"
    out["meta"]["raw_dir"] = str(RAW_DIR.relative_to(BASE))
    if write:
        save_json(DATA / "market_reference.json", out)
        report.append("[MARKET] 已写入 data/market_reference.json")
    return out


def build_watchlist(mr: dict, basket: dict, today: date | None = None) -> list[dict]:
    """B5：把跨源冲突、B 级锚点、未确认篮子转成带状态与到期日的待核查清单。"""
    today = today or date.today()
    review_day = (today + timedelta(days=7)).isoformat()
    items: list[dict] = [{
        "id": "WL-CROSS-01",
        "kind": "cross_source_conflict",
        "ref": "T43 / PITFALL-03 · 510050 12/22–12/24",
        "status": "CLOSED",
        "severity": "HIGH",
        "published_vs_wind": "Choice 47.91 亿 vs Wind 34.0156 亿（−29.0%）；官方份额×NAV 复算 34.0317 亿",
        "review_after": "2026-12-30",
        "owner": "周六复盘",
        "next_action": "已闭环（2026-12-30）：上交所官方份额逐日 Δ份额×当日NAV（申赎口径）复算 34.0317 亿 = Wind（+0.047%），Choice 高估 +40.8% 属「成交盘口」vs「申赎」定义差，非申赎确认时点差",
    }]
    notes = {
        "MR04": "银河「宽基型」分类含 9 指数以外产品，扩展 84 只后 +1.48% 仍略超 A 阈值",
        "MR05": "R06 宽基 83.77 亿小于三大指数合计 106.40 亿，属 Wind 二级分类口径差",
        "MR06": "9/28 以来起点与研报分类边界差 −4.08%；7/1 以来扩展 157 只差 −2.40%",
        "MR10": "中证1000ETF 7 只 +1.47%，小样本低基数敏感",
    }
    for a in mr.get("anchors", []):
        if not a["verdict"].startswith("B"):
            continue
        items.append({
            "id": f"WL-{a['id']}",
            "kind": "B_grade_anchor",
            "ref": f"{a['id']} / {a.get('report','')} · {a.get('data_date','')}",
            "status": "OPEN",
            "severity": "MEDIUM",
            "published_vs_wind": f"研报 {a.get('published')} 亿 vs 复算 {a.get('value')} 亿（{a.get('diff_pct')}%）",
            "review_after": review_day,
            "owner": "周六复盘",
            "next_action": notes.get(a["id"], "核对分类边界与数据日期，不得调阈值凑 A"),
        })
    if not basket.get("meta", {}).get("confirmed", False):
        items.append({
            "id": "WL-R01-BASKET",
            "kind": "unconfirmed_basket",
            "ref": "data/r01_basket.json · 候选18只",
            "status": "OPEN",
            "severity": "MEDIUM",
            "published_vs_wind": "confirmed=false；按流通市值头部推定，非中信原文披露",
            "review_after": review_day,
            "owner": "R01 路径 B",
            "next_action": "取得中信完整研报 PDF/附表后回填 confirmed=true 并重算 T18–T24 与 Q03",
        })
    for it in items:
        if it.get("status") == "CLOSED":
            it["due_state"] = "CLOSED"
            continue
        ra = date.fromisoformat(it["review_after"])
        it["due_state"] = "DUE" if today >= ra else (
            "DUE_SOON" if (ra - today).days <= 3 else "TRACKING")
    return items


def cmd_apply(args) -> int:
    _PARSE_WARNINGS.clear()
    raw = load_raw_dir(Path(args.raw_dir))
    scope_all = load_json(DATA / "market_scope_9index.json")["all"]
    universe = load_json(DATA / "universe.json")
    pool_codes = set(universe["codes"] if isinstance(universe.get("codes"), list)
                     else universe["all"].keys())
    core_codes = set(universe.get("core_layer_codes") or pool_codes)
    cfg = load_json(DATA / "event_windows.json")
    code_name_map = load_json(DATA / "code_name_map.json")
    idx_map = {c: v.get("index") for c, v in code_name_map.items()}
    idx_map.update({c: v.get("index") for c, v in scope_all.items()})
    cand_codes = {b["code"] for b in load_json(DATA / "r01_basket.json")["basket"]}
    ev_old = load_json(DATA / "event_windows_metrics.json")
    mr_old = load_json(DATA / "market_reference.json")
    basket = load_json(DATA / "r01_basket.json")

    report: list[str] = [f"raw_refs: {len(raw)} 个文件 @ {args.raw_dir}"]
    apply_events(raw, cfg, idx_map, cand_codes, ev_old, args.write, report)
    mr = apply_market(raw, scope_all, core_codes, idx_map, mr_old, args.write, report)

    wl = build_watchlist(mr, basket)
    mr["watchlist"] = wl
    if args.write:
        save_json(DATA / "market_reference.json", mr)
        report.append(f"[B5] watchlist 已更新（{len(wl)} 项，到期 {sum(1 for x in wl if x['due_state']=='DUE')} 项）")
    else:
        report.append(f"[B5] watchlist 预览（{len(wl)} 项，dry-run 未写入）")

    if _PARSE_WARNINGS:
        report.append(f"⚠️ 字段别名全 miss 告警（{len(_PARSE_WARNINGS)} 条，上游 Wind 可能已改列名）：")
        report.extend(_PARSE_WARNINGS)
    print("\n".join(report))
    return 0


def cmd_watchlist(args) -> int:
    mr = load_json(DATA / "market_reference.json")
    basket = load_json(DATA / "r01_basket.json")
    items = mr.get("watchlist") or build_watchlist(mr, basket)
    if args.json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    print(f"待核查与到期提醒（{len(items)} 项，生成于 {now_str()}）")
    print("| ID | 类型 | 关联 | 状态/到期 | 下一步 |")
    print("|---|---|---|---|---|")
    for it in items:
        due = {"DUE": "已到期", "DUE_SOON": "即将到期", "TRACKING": "跟踪中", "CLOSED": "已闭环"}.get(it["due_state"], "-")
        print(f"| {it['id']} | {it['kind']} | {it['ref']} | {it['status']} / {due}（{it['review_after']}） | {it['next_action']} |")
    return 0


def main() -> int:
    argv = list(sys.argv[1:])
    for flag in ("--plan", "--apply", "--watchlist"):
        if argv and argv[0] == flag:
            argv[0] = flag.lstrip("-")
            break
    ap = argparse.ArgumentParser(description="ETF 观察台 P1-1/P1-2 取数计划与确定性复算")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_plan = sub.add_parser("plan", help="生成 Wind MCP 串行取数分批清单")
    p_plan.add_argument("--scope", choices=["event", "market", "all"], default="all")
    p_plan.add_argument("--out", default="", help="计划 JSON 输出路径，缺省打印到 stdout")
    p_apply = sub.add_parser("apply", help="从 data/raw_refs 复算锚点与事件窗口")
    p_apply.add_argument("--raw-dir", default=str(RAW_DIR))
    p_apply.add_argument("--write", action="store_true", help="显式允许覆盖目标 JSON（缺省 dry-run）")
    p_wl = sub.add_parser("watchlist", help="输出待核查与到期提醒")
    p_wl.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "plan":
        return cmd_plan(args)
    if args.cmd == "apply":
        return cmd_apply(args)
    return cmd_watchlist(args)


if __name__ == "__main__":
    sys.exit(main())

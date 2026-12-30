#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETF 举牌线（5% 权益披露）缓冲监测（D-030 云端公开接口维度）。

数据源（全部无凭据、云端可达）：
    - 上交所 ETF 申赎清单（PCF）：
        COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_JBXX_C  -> CREATION_REDEMPTION_UNIT / NAV / TRADING_DAY
        COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_COMPONENT_C -> INSTRUMENT_ID / INSTRUMENT_NAME / QUANTITY
    - 上交所 ETF 份额：COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L -> TOT_VOL（万份）
    - 腾讯行情 qt.gtimg.cn：f[3] 现价、f[45] 总市值（亿元），等价于总股本×现价

核心公式（比「规模×指数权重」更直接、更精确）：
    单位数 = 基金总份额 / 最小申购赎回单位份额
    单只 ETF 持股数 = 单位数 × PCF 中该成分股 QUANTITY
    占已发行股份比例 ≈ (持股数 × 现价) / 总市值 × 100%
    （等价于 持股数 / 总股本，规避股本单位换算；与上市公司公告可能有申赎时点与股本口径差，以公告为准）

分级（L1 描述，不构成投资建议）：
    已触线 ≥5.00%（须按《证券法》履行权益变动披露与敏感期禁买；2026-10 征求意见稿拟豁免纯被动基金 5%–20%，尚未落地）
    临近 4.50%–5.00% / 关注 4.00%–4.50%
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path

import requests

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
SSE_REF = "https://www.sse.com.cn/disclosure/fund/etflist/detail.shtml"
SSE_QUERY = "https://query.sse.com.cn/commonQuery.do"
QT_URL = "https://qt.gtimg.cn/q="

SQL_JBXX = "COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_JBXX_C"
SQL_COMP = "COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_COMPONENT_C"
SQL_SHARES = "COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"

STAKE_LINE_PCT = 5.0
LEVEL_NEAR = 4.50
LEVEL_WATCH = 4.00

# 默认监测：跟踪科创50 的主要产品 + 已密集触线的窄基对照
DEFAULT_FUNDS = {
    "588000": "科创50ETF华夏",
    "588080": "科创50ETF易方达",
    "588060": "科创50ETF广发",
    "588050": "科创50ETF工银",
    "588090": "科创50ETF华泰柏瑞",
    "588170": "科创半导体ETF华夏",
}


def _get_text(url: str, referer: str, retries: int = 3, timeout: int = 30) -> str:
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, headers={"User-Agent": UA, "Referer": referer}, timeout=timeout)
            r.raise_for_status()
            txt = r.text.strip()
            if txt:
                return txt
        except Exception as e:
            last = e
            time.sleep(0.6 * (i + 1))
    raise RuntimeError(f"取数失败（重试 {retries} 次）: {url[:140]} -> {last!r}")


def _jsonp(text: str):
    if text.startswith("jsonp"):
        return json.loads(text[text.find("(") + 1:text.rfind(")")])
    return json.loads(text)


def _sse_result(sql_id: str, fund_id: str | None = None) -> list[dict]:
    url = f"{SSE_QUERY}?jsonCallBack=jsonpCallback1&isPagination=false&sqlId={sql_id}"
    if fund_id:
        url += f"&FUNDID2={fund_id}"
    return _jsonp(_get_text(url, f"{SSE_REF}?fundid={fund_id or ''}")).get("result", [])


def fetch_sse_shares_map() -> dict[str, float]:
    url = f"{SSE_QUERY}?sqlId={SQL_SHARES}"
    res = json.loads(_get_text(url, "https://www.sse.com.cn/")).get("result", [])
    return {x["SEC_CODE"]: float(x["TOT_VOL"]) * 1e4 for x in res if x.get("TOT_VOL")}


def fetch_pcf(fund_code: str) -> dict:
    jb = _sse_result(SQL_JBXX, fund_code)
    comp = _sse_result(SQL_COMP, fund_code)
    if not jb or not comp:
        raise RuntimeError(f"PCF 缺失: {fund_code} (jb={len(jb)}, comp={len(comp)})")
    j = jb[0]
    return {
        "trading_day": str(j.get("TRADING_DAY", "")),
        "nav": str(j.get("NAV", "")).replace("￥", "").replace(",", ""),
        "creation_redemption_unit": float(j["CREATION_REDEMPTION_UNIT"]),
        "nav_per_cu": str(j.get("NAVPERCU", "")).replace("￥", "").replace(",", ""),
        "components": [
            {
                "code": str(c["INSTRUMENT_ID"]),
                "name": str(c["INSTRUMENT_NAME"]),
                "quantity": float(c["QUANTITY"]),
            }
            for c in comp
        ],
    }


def fetch_quotes(codes: list[str]) -> dict[str, dict]:
    out = {}
    for i in range(0, len(codes), 60):
        chunk = codes[i:i + 60]
        url = QT_URL + ",".join(("sh" if c.startswith("6") else "sz") + c for c in chunk)
        txt = ""
        for i in range(3):
            try:
                resp = requests.get(url, headers={"User-Agent": UA, "Referer": "https://gu.qq.com/"}, timeout=20)
                resp.raise_for_status()
                txt = resp.content.decode("gbk", errors="replace")
                if txt.strip():
                    break
            except Exception:
                time.sleep(0.6 * (i + 1))
        for line in txt.strip().split("\n"):
            p = line.split("~")
            if len(p) > 45:
                try:
                    out[p[2]] = {
                        "name": p[1],
                        "close": float(p[3]),
                        "float_mv_yi": float(p[44]),
                        "total_mv_yi": float(p[45]),
                    }
                except ValueError:
                    continue
    return out


def classify(pct: float) -> str:
    if pct >= STAKE_LINE_PCT:
        return "已触线"
    if pct >= LEVEL_NEAR:
        return "临近"
    if pct >= LEVEL_WATCH:
        return "关注"
    return "正常"


def compute(funds: dict[str, str], top: int = 20) -> dict:
    shares_map = fetch_sse_shares_map()
    pcfs = {}
    all_codes = set()
    for code in funds:
        pcf = fetch_pcf(code)
        pcfs[code] = pcf
        all_codes.update(c["code"] for c in pcf["components"])
    quotes = fetch_quotes(sorted(all_codes))

    rows = []
    fund_summaries = []
    for code, fname in funds.items():
        pcf = pcfs[code]
        total_shares = shares_map.get(code)
        unit = pcf["creation_redemption_unit"]
        if not total_shares or not unit:
            raise RuntimeError(f"份额/申赎单位缺失: {code}")
        n_units = total_shares / unit
        try:
            nav = float(pcf["nav"])
        except ValueError:
            nav = 0.0
        fund_mv_yi = total_shares * nav / 1e8 if nav else 0.0
        fund_summaries.append({
            "code": code, "name": fname, "trading_day": pcf["trading_day"],
            "shares_yi": round(total_shares / 1e8, 2),
            "nav": nav, "fund_mv_yi": round(fund_mv_yi, 2),
            "creation_redemption_unit": unit,
            "components": len(pcf["components"]),
        })
        for c in pcf["components"]:
            q = quotes.get(c["code"])
            if not q or q["total_mv_yi"] <= 0 or q["close"] <= 0:
                continue
            hold = n_units * c["quantity"]
            stake_pct = (hold * q["close"]) / (q["total_mv_yi"] * 1e8) * 100.0
            # 线性外推：成分股权重与个股总市值不变时，规模再增多少亿会推到 5%
            scale_to_5_yi = fund_mv_yi * (STAKE_LINE_PCT / stake_pct - 1.0) if stake_pct > 0 else None
            rows.append({
                "fund_code": code,
                "fund_name": fname,
                "trading_day": pcf["trading_day"],
                "stock_code": c["code"],
                "stock_name": c["name"],
                "pcf_quantity": c["quantity"],
                "hold_shares": round(hold, 2),
                "hold_mv_yi": round(hold * q["close"] / 1e8, 4),
                "stock_total_mv_yi": q["total_mv_yi"],
                "stake_pct": round(stake_pct, 4),
                "buffer_pp": round(STAKE_LINE_PCT - stake_pct, 4),
                "scale_to_5pct_yi": round(scale_to_5_yi, 2) if scale_to_5_yi is not None and scale_to_5_yi >= 0 else 0.0,
                "level": classify(stake_pct),
            })
    rows.sort(key=lambda r: -r["stake_pct"])
    ret = {
        "role": "D-030 云端公开接口维度 · 举牌线缓冲监测（L1 描述，非投资建议）",
        "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
        "stake_line_pct": STAKE_LINE_PCT,
        "levels": {"已触线": "≥5.00%", "临近": "4.50%–5.00%", "关注": "4.00%–4.50%"},
        "caliber": (
            "持股数 = (上交所 TOT_VOL×1e4 / PCF CREATION_REDEMPTION_UNIT) × PCF QUANTITY；"
            "占已发行股份比例 ≈ (持股数×现价) / 腾讯总市值 × 100%（等价于持股数/总股本）；"
            "scale_to_5pct_yi 为权重与总市值不变下的规模线性外推，非承诺阈值。"
        ),
        "sources": [SQL_JBXX, SQL_COMP, SQL_SHARES, "qt.gtimg.cn(f[3],f[45])"],
        "funds": fund_summaries,
        "counts": {
            "total_pairs": len(rows),
            "breached": sum(1 for r in rows if r["level"] == "已触线"),
            "near": sum(1 for r in rows if r["level"] == "临近"),
            "watch": sum(1 for r in rows if r["level"] == "关注"),
        },
        "top": rows[:top],
        "rows": rows,
        "rule_note": (
            "现行《证券法》：持股达5%须三日内报告公告且期间不得买卖，此后每增减5%及触及1%刻度须披露；"
            "《关于短线交易监管的若干规定》第六条（四）已明确纯指数基金因指数变动或申赎导致的持股变动不构成短线交易；"
            "2026-10-09 证监会《公开募集证券投资基金运作管理办法（征求意见稿）》拟对纯被动基金5%–20%豁免权益披露"
            "与敏感期禁买，尚未正式落地。本表由公开 PCF 反推，与上市公司公告可能存在申赎时点与股本口径差，以公告为准。"
        ),
        "disclaimer": "L1 描述与规则提示，不升级因果断言、不构成投资建议；被动举牌不谋求公司控股权。",
    }
    return ret


def build_md(res: dict, top: int = 12) -> str:
    c = res["counts"]
    lines = [
        "\n## 举牌线缓冲监测（5% 权益披露临界）",
        "",
        f"> 监测 {len(res['funds'])} 只 ETF × 成分股合计 {c['total_pairs']} 组；"
        f"**已触线 {c['breached']} 组、临近（4.5%–5%）{c['near']} 组、关注（4%–4.5%）{c['watch']} 组**。",
        f"> 口径：{res['caliber']}",
        f"> 规则：{res['rule_note']}",
        "",
        "| 级别 | ETF | 个股 | 持股比例 | 距5%缓冲(pp) | 持股(万股) | 到5%需增规模(亿) |",
        "|---|---|---|---:|---:|---:|---:|",
    ]
    for r in res["top"][:top]:
        scale = "已超" if r["level"] == "已触线" else f"{r['scale_to_5pct_yi']:,.1f}"
        lines.append(
            f"| **{r['level']}** | {r['fund_code']} {r['fund_name']} | {r['stock_code']} {r['stock_name']} | "
            f"{r['stake_pct']:.3f}% | {r['buffer_pp']:+.3f} | {r['hold_shares']/1e4:,.2f} | {scale} |"
        )
    lines.extend(["", f"> {res['disclaimer']}", ""])
    return "\n".join(lines)


def build_panel(res: dict, top: int = 12) -> str:
    esc = lambda s: str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    c = res["counts"]
    def row_html(r):
        cls = "up" if r["stake_pct"] >= 5 else ""
        scale = "已超" if r["level"] == "已触线" else f"{r['scale_to_5pct_yi']:,.1f}"
        return (
            f'<tr><td><b>{esc(r["level"])}</b></td><td>{esc(r["fund_code"])}</td><td>{esc(r["fund_name"])}</td>'
            f'<td>{esc(r["stock_code"])} {esc(r["stock_name"])}</td>'
            f'<td class="num {cls}">{r["stake_pct"]:.3f}%</td>'
            f'<td class="num">{r["buffer_pp"]:+.3f}</td>'
            f'<td class="num">{r["hold_shares"]/1e4:,.2f}</td>'
            f'<td class="num">{scale}</td></tr>'
        )
    rows = "".join(row_html(r) for r in res["top"][:top])
    return f"""
<div class="section-rule">PART V-c · 举牌线缓冲监测（5% 权益披露临界）</div>
<div class="callout"><b>监测 {len(res['funds'])} 只 ETF × {c['total_pairs']} 组成分股：</b>
<b>已触线 {c['breached']} 组</b>、临近（4.5%–5%）{c['near']} 组、关注（4%–4.5%）{c['watch']} 组。
口径：{esc(res['caliber'])} {esc(res['rule_note'])} {esc(res['disclaimer'])}</div>
<div class="scroll"><table><thead><tr><th>级别</th><th>ETF代码</th><th>ETF名称</th><th>个股</th>
<th class="num">持股比例</th><th class="num">距5%(pp)</th><th class="num">持股(万股)</th>
<th class="num">到5%需增(亿)</th></tr></thead><tbody>{rows}</tbody></table></div>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="ETF 举牌线（5%）缓冲监测")
    ap.add_argument("--funds", default=None, help="逗号分隔的上交所 ETF 代码（默认内置 6 只）")
    ap.add_argument("--top", type=int, default=20, help="JSON 保留前 N 组（默认 20）")
    ap.add_argument("--out", default=str(DATA / "stake_line_monitor.json"), help="输出路径")
    args = ap.parse_args()
    funds = DEFAULT_FUNDS if not args.funds else {
        c.strip(): DEFAULT_FUNDS.get(c.strip(), c.strip()) for c in args.funds.split(",") if c.strip()
    }
    res = compute(funds, top=args.top)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
    print("WROTE:", out)
    print("funds:", [(f["code"], f["fund_mv_yi"], f["trading_day"]) for f in res["funds"]])
    print("counts:", res["counts"])
    print("top5:", [(r["fund_code"], r["stock_name"], r["stake_pct"], r["level"]) for r in res["top"][:5]])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

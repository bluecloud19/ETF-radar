#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交易所公开接口取数（D-030 云端主源，可复跑）。

把 D-030「云端公开接口组合」落地为确定性取数脚本，供自动化步骤 2 与本机/手工
复用。取数口径与 data/provenance.json 契约一致：

    shares_sse  = query.sse.com.cn/commonQuery.do（TOT_VOL 万份 → ×1e4 份）
    shares_szse = fund.szse.cn/api/report/ShowReport（xlsx，基金规模(份)）
    kline_sh/sz = yunhq.sse.com.cn:32042/v1/{sh1|sz1}/dayk/{code}（close/amount）
    nav/iopv    = qt.gtimg.cn/q={...}（[81]=单位净值 NAV，[78]=IOPV）

关键口径（PITFALL 对齐）：
    - 份额以交易所官方为准，禁用腾讯 f[72]（PITFALL-17）
    - 收盘价/成交额用 yunhq 直取（PITFALL-16），过滤 date==target
    - 偏离度 dev = (close/nav - 1)×100%（PITFALL-02，弃用快照贴水率）
    - 五档净流入 = Δ份额 × 当日收盘价 / 1e8（端点差分近似，PITFALL-14 B级偏低，
      逐日精确 ΣΔunits×nav 仅本机/手工米筐可得）
    - float_mv = 份额 × 收盘价（元）；amount 单位元

用法：
    python3 fetch_exchange.py --date 2026-12-29          # 取指定交易日（默认上一交易日）
    python3 fetch_exchange.py --write                    # 落盘写 latest.json（默认 dry-run）

输出：单行 JSON 摘要（covered 数、缺失字段、五档净流入口径标注）。
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests
import pandas as pd

import trading_calendar
import daily_anomaly

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
CST = timezone(timedelta(hours=8))

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
PERIOD_DAYS = {"w1": 5, "m1": 21, "m3": 63, "m6": 126, "y1": 250}

SSE_REFERER = "https://www.sse.com.cn/"
SZSE_REFERER = "https://fund.szse.cn/"


# ---------------------------------------------------------------------------
# 交易日推算
# ---------------------------------------------------------------------------

def trading_day_back(d: date, n: int, cal: dict) -> date:
    """从 d 往前推 n 个交易日（不含 d 本身）。"""
    cur = d
    cnt = 0
    while cnt < n:
        cur -= timedelta(days=1)
        ok, _ = trading_calendar.day_status(cur, cal)
        if ok:
            cnt += 1
    return cur


# ---------------------------------------------------------------------------
# 取数原语（带指数退避）
# ---------------------------------------------------------------------------

def _get(url: str, headers: dict, timeout: int = 30, retries: int = 4):
    last = None
    for i in range(retries):
        try:
            r = requests.get(url, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r
            last = f"HTTP {r.status_code}"
        except Exception as e:  # noqa: BLE001
            last = repr(e)
        time.sleep(2 ** i)  # 1,2,4,8
    raise RuntimeError(f"取数失败（重试 {retries} 次）: {url} -> {last}")


def fetch_sse_shares(date_str: str) -> dict[str, float]:
    """上交所全市场 ETF 份额，返回 {code: 份}。"""
    url = ("https://query.sse.com.cn/commonQuery.do"
           "?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L"
           f"&STAT_DATE={date_str}")
    r = _get(url, {"User-Agent": UA, "Referer": SSE_REFERER})
    d = r.json()
    out: dict[str, float] = {}
    for row in d.get("result", []):
        code = row.get("SEC_CODE", "")
        try:
            tot_vol = float(row["TOT_VOL"])
        except (KeyError, TypeError, ValueError):
            continue
        out[code] = tot_vol * 1e4  # 万份 → 份
    return out


def fetch_szse_shares(date_str: str) -> dict[str, float]:
    """深交所全市场 ETF 份额（xlsx），返回 {code: 份}。"""
    url = ("https://fund.szse.cn/api/report/ShowReport"
           "?SHOWTYPE=xlsx&CATALOGID=scsj_fund_jjgm&TABKEY=tab1&jjlb=ETF"
           f"&txtStart={date_str}&txtEnd={date_str}")
    r = _get(url, {"User-Agent": UA, "Referer": SZSE_REFERER}, timeout=60)
    df = pd.read_excel(io.BytesIO(r.content), header=0)
    out: dict[str, float] = {}
    for _, row in df.iterrows():
        try:
            code = str(int(row["基金代码"])).zfill(6)
            size = float(row["基金规模(份)"])
        except (KeyError, TypeError, ValueError):
            continue
        out[code] = size
    return out


def fetch_kline(exchange: str, code: str, target_int: int) -> dict | None:
    """yunhq 日K，取 target 日 close/amount + 上市日（首根 K 线）。exchange: 'sh'|'sz'。"""
    url = (f"https://yunhq.sse.com.cn:32042/v1/{exchange}1/dayk/{code}"
           "?select=date,open,high,low,close,volume,amount&begin=-300&end=-1")
    r = _get(url, {"User-Agent": UA}, timeout=20)
    d = r.json()
    kline = d.get("kline", [])
    res = None
    listing_int = None
    for k in kline:
        if listing_int is None:
            listing_int = k[0]
        if k[0] == target_int:
            res = {"close": float(k[4]), "amount": float(k[6])}
    if res is not None and listing_int is not None:
        s = str(listing_int)
        res["listing_date"] = date(int(s[:4]), int(s[4:6]), int(s[6:8]))
    return res


def fetch_tencent(codes: list[tuple[str, str]]) -> dict[str, dict]:
    """腾讯批量行情，返回 {code: {nav, iopv}}。codes: [(code, 'sh'|'sz')]."""
    q = ",".join(f"{m}{c}" for c, m in codes)
    r = _get(f"https://qt.gtimg.cn/q={q}", {"User-Agent": UA}, timeout=20)
    r.encoding = "gbk"
    out: dict[str, dict] = {}
    for line in r.text.strip().split(";"):
        line = line.strip()
        if "=" not in line:
            continue
        _, body = line.split("=", 1)
        f = body.strip('"').split("~")
        if len(f) < 82:
            continue
        code = f[2]
        try:
            nav = float(f[81])
            iopv = float(f[78])
        except (IndexError, ValueError):
            continue
        out[code] = {"nav": nav, "iopv": iopv}
    return out


def fetch_sse_nav_info(code: str) -> tuple[float | None, int | None]:
    """上交所官方单位净值（commonQuery.do，FUNDID2=code，NAV 去全角￥）与净值日期 TRADING_DAY。"""
    url = ("https://query.sse.com.cn/commonQuery.do"
           "?sqlId=COMMON_SSE_CP_JJLB_ETFJJGK_GGSGSHQD_JBXX_C"
           f"&FUNDID2={code}")
    r = _get(url, {"User-Agent": UA, "Referer": SSE_REFERER})
    res = r.json().get("result", [])
    if not res:
        return None, None
    nav_str = str(res[0].get("NAV", "")).replace("￥", "").replace(",", "")
    try:
        nav = float(nav_str)
    except ValueError:
        nav = None
    td = res[0].get("TRADING_DAY")
    try:
        td_int = int(td)
    except (TypeError, ValueError):
        td_int = None
    return nav, td_int


def fetch_sse_nav(code: str) -> float | None:
    """兼容旧调用：只返回 NAV 数值。"""
    return fetch_sse_nav_info(code)[0]


def fetch_szse_nav(date_str: str) -> dict[str, float]:
    """深交所官方开放式基金净值（www.sse.org.cn CATALOGID=1953，返回 {code: nav}）。"""
    rnd = __import__("random").random()
    url = ("https://www.sse.org.cn/api/report/ShowReport"
           "?SHOWTYPE=xls&CATALOGID=1953"
           f"&txtQueryDate={date_str}&tab1PAGENO=1&random={rnd}&TABKEY=tab1")
    r = _get(url, {"User-Agent": UA, "Referer": "https://www.szse.cn/"}, timeout=30)
    df = pd.read_excel(io.BytesIO(r.content), header=0)
    out: dict[str, float] = {}
    for _, row in df.iterrows():
        try:
            code = str(int(row["Code"])).zfill(6)
            nav = float(row["NAV"])
        except (KeyError, TypeError, ValueError):
            continue
        out[code] = nav
    return out


def _chunks(seq, size):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def split_code(c: str) -> tuple[str, str]:
    """'510300.SH' -> ('510300', 'sh')；'159915.SZ' -> ('159915', 'sz')。"""
    code, mkt = c.split(".")
    return code, mkt.lower()


def run_anomaly_scan(target: date, cal: dict, latest: dict) -> dict:
    """逐日份额单日净申赎扫描（TODO 任务 3），只写 data/daily_anomalies.json。

    不触碰 latest.json / run_state.json（HANDOFF do_not_touch）。
    目标日 NAV 仅在官方净值日期与目标日一致时采用，否则用当日不复权收盘价代理
    并显式标 nav_source=close_proxy（PITFALL-14 / D-030 诚实边界）。
    """
    prev = trading_day_back(target, 1, cal)
    target_int = int(target.strftime("%Y%m%d"))
    sse_now, sse_prev = fetch_sse_shares(target.isoformat()), fetch_sse_shares(prev.isoformat())
    sz_now, sz_prev = fetch_szse_shares(target.isoformat()), fetch_szse_shares(prev.isoformat())
    entries = ([(u["code"], u["name"], "A股宽基") for u in latest["universe"]]
               + [(c["code"], c["name"], "跨境QDII") for c in latest["cross_border"]])

    rows: list[dict] = []
    missing: list[str] = []
    for code, name, group in entries:
        c6, mkt = split_code(code)
        s_now = (sse_now if mkt == "sh" else sz_now).get(c6)
        s_prev = (sse_prev if mkt == "sh" else sz_prev).get(c6)
        try:
            k = fetch_kline(mkt, c6, target_int)
        except RuntimeError:
            k = None
        close = k.get("close") if k else None
        if s_now is None or s_prev is None or not close:
            missing.append(code)
            continue
        nav, nav_source = close, "close_proxy"
        if mkt == "sh":
            try:
                n, td = fetch_sse_nav_info(c6)
                if n and td == target_int:
                    nav, nav_source = n, "official_nav"
            except RuntimeError:
                pass
        flow_yi = (s_now - s_prev) * nav / 1e8
        prev_mv_yi = s_prev * close / 1e8
        ratio_pct = flow_yi / prev_mv_yi * 100 if prev_mv_yi > 0 else 0.0
        dev_pct = (close / nav - 1) * 100 if nav else 0.0
        rows.append({
            "code": code, "name": name, "group": group, "date": target.isoformat(),
            "shares_prev": s_prev, "shares_now": s_now,
            "delta_shares_yi": round((s_now - s_prev) / 1e8, 4),
            "close": close, "nav": nav, "nav_source": nav_source,
            "daily_flow_yi": round(flow_yi, 4),
            "prev_float_mv_yi": round(prev_mv_yi, 4),
            "ratio_pct": round(ratio_pct, 3),
            "dev_pct": round(dev_pct, 3),
            "amount_yi": round(k.get("amount", 0) / 1e8, 4),
        })
        time.sleep(0.03)

    result = daily_anomaly.scan(
        rows, target.isoformat(), prev.isoformat(),
        caliber=("单日净申赎 = (份额_t − 份额_{t−1}) × 当日NAV / 1e8（逐日精确口径）；"
                 "异常强度 = |单日净申赎| / (份额_{t−1} × 当日不复权收盘价 / 1e8) × 100%；"
                 "NAV 官方日期不等于目标日时用收盘价代理并标 close_proxy；"
                 "与五档区间端点差分近似（PITFALL-14）区分，禁止混称精确"),
    )
    result["missing"] = missing
    result["generated_at"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    out_path = DATA / "daily_anomalies.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="取数目标交易日 YYYY-MM-DD（默认上一交易日）")
    ap.add_argument("--write", action="store_true", help="落盘写 latest.json（默认 dry-run）")
    ap.add_argument("--out", default=None, help="raw 中间结果输出路径（可选）")
    ap.add_argument("--anomaly-only", action="store_true",
                    help="只扫描逐日份额单日净申赎并写 data/daily_anomalies.json（不触碰 latest.json/run_state.json）")
    args = ap.parse_args()

    cal = trading_calendar.load_calendar()
    if args.date:
        target = date.fromisoformat(args.date)
    else:
        target = date.fromisoformat(
            trading_calendar.check_day(datetime.now(CST).date(), cal)["previous_trading_day"]
        )
    target_int = int(target.strftime("%Y%m%d"))

    # 读 latest.json 现状
    latest_path = DATA / "latest.json"
    d = json.loads(latest_path.read_text(encoding="utf-8"))
    if args.anomaly_only:
        res = run_anomaly_scan(target, cal, d)
        print(json.dumps({
            "target_date": res["date"],
            "prev_trading_date": res["prev_trading_date"],
            "scanned": res["sample_stats"]["scanned"],
            "missing": len(res["missing"]),
            "anomaly_count": res["anomaly_count"],
            "extreme_count": res["extreme_count"],
            "top3": [{"code": a["code"], "name": a["name"],
                      "daily_flow_yi": a["daily_flow_yi"], "ratio_pct": a["ratio_pct"],
                      "level": a["level"], "nav_source": a["nav_source"]}
                     for a in res["anomalies"][:3]],
            "written": str(DATA / "daily_anomalies.json"),
        }, ensure_ascii=False, indent=2))
        return 0
    uni = d["universe"]
    xb = d["cross_border"]

    all_codes = [u["code"] for u in uni] + [c["code"] for c in xb]
    sh_codes = [split_code(c) for c in all_codes if c.endswith(".SH")]
    sz_codes = [split_code(c) for c in all_codes if c.endswith(".SZ")]
    sh_keys = {c for c, _ in sh_codes}
    sz_keys = {c for c, _ in sz_codes}

    # ---- 1. 份额：当前 + 五档区间首日（沪 6 次 / 深 6 次）----
    dates = {"now": target}
    for p, n in PERIOD_DAYS.items():
        dates[p] = trading_day_back(target, n, cal)
    sse_shares = {p: fetch_sse_shares(dt.isoformat()) for p, dt in dates.items()}
    szse_shares = {p: fetch_szse_shares(dt.isoformat()) for p, dt in dates.items()}

    def shares_of(code: str, key: str) -> float | None:
        tbl = sse_shares[key] if code in sh_keys else szse_shares[key]
        return tbl.get(code)

    # ---- 2. 收盘价/成交额：yunhq 逐只 ----
    kline_map: dict[str, dict] = {}
    for code, mkt in sh_codes + sz_codes:
        try:
            k = fetch_kline(mkt, code, target_int)
        except RuntimeError:
            k = None
        if k:
            kline_map[code] = k
        time.sleep(0.05)

    # ---- 3. nav：沪=上交所 commonQuery.do 逐只；深=www.sse.org.cn CATALOGID=1953 全量；腾讯仅 IOPV + 兜底 ----
    sse_nav_map: dict[str, float | None] = {}
    for code, mkt in sh_codes:
        try:
            sse_nav_map[code] = fetch_sse_nav(code)
        except RuntimeError:
            sse_nav_map[code] = None
        time.sleep(0.05)

    szse_nav_map: dict[str, float] = {}
    try:
        szse_nav_map = fetch_szse_nav(target.isoformat())
    except RuntimeError:
        pass

    tencent: dict[str, dict] = {}
    for batch in _chunks(sh_codes + sz_codes, 45):
        try:
            tencent.update(fetch_tencent(batch))
        except RuntimeError:
            pass
        time.sleep(0.2)

    # 上市日份额缓存（未满区间兜底，对齐 Wind「上市以来累计」口径）
    listing_cache: dict[str, float | None] = {}

    def listing_shares(code: str, mkt: str, ld) -> float | None:
        key = f"{code}:{ld}"
        if key not in listing_cache:
            try:
                tbl = fetch_sse_shares(ld.isoformat()) if mkt == "sh" else fetch_szse_shares(ld.isoformat())
                listing_cache[key] = tbl.get(code)
            except RuntimeError:
                listing_cache[key] = None
        return listing_cache[key]

    # ---- 4. 计算并回填 ----
    missing_fields: dict[str, list[str]] = {}
    new_uni = []
    for u in uni:
        code, mkt = split_code(u["code"])
        row = dict(u)  # 保留静态字段 index/style/name
        miss = []
        close = kline_map.get(code, {}).get("close")
        amount = kline_map.get(code, {}).get("amount")
        nav = sse_nav_map.get(code) if mkt == "sh" else szse_nav_map.get(code)
        if nav is None:
            nav = tencent.get(code, {}).get("nav")  # 兜底（跨境 QDII 等官方列表缺失/滞后）
        iopv = tencent.get(code, {}).get("iopv")
        shares_now = shares_of(code, "now")

        if close is None:
            close = u.get("close")
            miss.append("close")
        if amount is None:
            amount = u.get("amount")
            miss.append("amount")
        if nav is None:
            nav = u.get("nav")
            miss.append("nav")
        if iopv is None:
            iopv = u.get("iopv")
        if shares_now is None:
            shares_now = u.get("shares")
            miss.append("shares")

        row["close"] = close
        row["amount"] = amount
        row["nav"] = nav
        row["iopv"] = iopv
        row["shares"] = shares_now
        row["float_mv"] = shares_now * close if (shares_now and close) else u.get("float_mv")

        # 五档净流入（端点差分 × 当日收盘价，亿元）
        for p in PERIOD_DAYS:
            s0 = shares_of(code, p)
            if s0 is not None and shares_now is not None and close:
                row[p] = round((shares_now - s0) * close / 1e8, 6)
            else:
                # 区间首日无份额 → 上市不足该区间，用「上市以来累计净流入」兜底
                ld = kline_map.get(code, {}).get("listing_date")
                s_list = listing_shares(code, mkt, ld) if ld else None
                if s_list is not None and shares_now is not None and close:
                    row[p] = round((shares_now - s_list) * close / 1e8, 6)
                else:
                    row[p] = u.get(p)
                    miss.append(p)
        if miss:
            missing_fields[u["code"]] = miss
        new_uni.append(row)

    new_xb = []
    for c in xb:
        code, mkt = split_code(c["code"])
        row = dict(c)
        close = kline_map.get(code, {}).get("close")
        nav = sse_nav_map.get(code) if mkt == "sh" else szse_nav_map.get(code)
        if nav is None:
            nav = tencent.get(code, {}).get("nav")  # 跨境 QDII 兜底（官方列表滞后/缺失）
        iopv = tencent.get(code, {}).get("iopv")
        if close is None:
            close = c.get("close")
        if nav is None:
            nav = c.get("nav")
        if iopv is None:
            iopv = c.get("iopv")
        row["close"] = close
        row["nav"] = nav
        row["iopv"] = iopv
        new_xb.append(row)

    # ---- meta ----
    covered = len(all_codes) - len(missing_fields)
    meta = dict(d["meta"])
    meta["data_date"] = target.isoformat()
    meta["generated_at"] = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    meta["source"] = (
        "交易所公开接口组合（D-030）：上交所 commonQuery.do 份额/NAV + 深交所 fund.szse.cn 份额"
        " + 深交所 www.sse.org.cn CATALOGID=1953 净值 + yunhq 沪深日K 收盘/成交额 + 腾讯行情 IOPV/兜底"
    )
    meta["flow_caliber"] = "五档净流入 = Δ份额 × 当日收盘价（端点差分近似，PITFALL-14 B级偏低，禁止宣称精确；逐日精确 ΣΔunits×nav 仅本机/手工米筐可得）"
    meta["nav_note"] = "NAV 沪市=上交所 commonQuery.do、深市=www.sse.org.cn 开放式基金净值（CATALOGID=1953）；跨境 QDII 官方列表缺失/滞后时用腾讯兜底并标注"
    meta["iopv_note"] = "IOPV 无公开历史接口，取腾讯实时参考净值（[78]），仅作锚偏移辅助检验"

    summary = {
        "target_date": target.isoformat(),
        "all_codes": len(all_codes),
        "covered": covered,
        "missing": len(missing_fields),
        "missing_fields": missing_fields,
        "sh_codes": len(sh_codes),
        "sz_codes": len(sz_codes),
        "kline_covered": len(kline_map),
        "tencent_covered": len(tencent),
        "flow_caliber": meta["flow_caliber"],
    }

    if args.write:
        out = dict(d)
        out["universe"] = new_uni
        out["cross_border"] = new_xb
        out["meta"] = meta
        latest_path.write_text(
            json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        # run_state
        rs_path = DATA / "run_state.json"
        rs = json.loads(rs_path.read_text(encoding="utf-8")) if rs_path.exists() else {}
        rs.update({
            "run_date": datetime.now(CST).strftime("%Y-%m-%d"),
            "target_data_date": target.isoformat(),
            "status": "OK" if covered == len(all_codes) else "PARTIAL",
            "generated_at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
            "data_source": "exchange_public_v1",
            "missing_fields": missing_fields,
        })
        rs_path.write_text(json.dumps(rs, ensure_ascii=False, indent=2), encoding="utf-8")
        # 举牌线缓冲快照（存量后果检查的数据依赖）：软依赖，失败仅记 warning 不阻断主报
        try:
            import raise_stake_monitor
            stake = raise_stake_monitor.compute(raise_stake_monitor.DEFAULT_FUNDS, top=20)
            (DATA / "stake_line_monitor.json").write_text(
                json.dumps(stake, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            summary["stake_line_monitor"] = {"counts": stake["counts"]}
        except Exception as exc:
            summary["stake_line_monitor"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        # 单日资金流异常扫描（TODO 任务 3）：独立落 data/daily_anomalies.json，不写运行态
        anom = run_anomaly_scan(target, cal, d)
        summary["daily_anomalies"] = {
            "scanned": anom["sample_stats"]["scanned"],
            "anomaly_count": anom["anomaly_count"],
            "extreme_count": anom["extreme_count"],
        }
        summary["written"] = True
    else:
        summary["written"] = False

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

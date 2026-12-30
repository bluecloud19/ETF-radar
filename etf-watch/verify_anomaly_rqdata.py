#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单日资金流异常的本机 RQData 精确复核脚本（D-028 本机/手工维度）。

边界（D-030）：
    本脚本**仅用于本机/手工复核**，不接入云端自动化主源、不改写 latest.json /
    daily_anomalies.json / daily_report.md / index.html；复核结论须人工确认后再决定
    是否回写主线。云端自动化主源仍为 exchange_shares_primary_v1 公开接口组合。

口径（D-028 决定①，与本主线 daily_anomaly.py 对齐）：
    代码映射 .SH -> .XSHG、.SZ -> .XSHE
    单位净值 nav = size / units（etf.get_daily_units 的期末总净资产值 / 期末总份额）
    单日净申赎 = (units_t - units_{t-1}) * nav_t / 1e8（亿元）
    事件前流通市值 = units_{t-1} * close_t / 1e8（不复权当日收盘价，PITFALL-18 自算）
    异常强度 = |单日净申赎| / 事件前流通市值 * 100%
    偏离度 = (close_t / nav_t - 1) * 100%

凭据纪律（AGENT.md 第七条 5.1 / ENVIRONMENT.json.credentials）：
    优先使用本机已配置的 `rqsdk license`；若用 --license-file，则在单次进程内读入
    为内存变量并传入 rqdatac.init(uri=...)，不回显、不落盘、不写 Git 配置。
    TRIAL 仅 1 GiB 配额，本脚本只复核单只靶点以免消耗额度。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"


def to_rq(code: str) -> str:
    if code.endswith(".SH"):
        return code[:-3] + ".XSHG"
    if code.endswith(".SZ"):
        return code[:-3] + ".XSHE"
    return code


def to_display(code: str) -> str:
    if code.endswith(".XSHG"):
        return code[:-5] + ".SH"
    if code.endswith(".XSHE"):
        return code[:-5] + ".SZ"
    return code


def _date_key(v) -> str:
    """把 Timestamp / datetime / date / 'YYYY-MM-DD' / 'YYYYMMDD' / 20261224 归一为 YYYYMMDD。"""
    return str(v).replace("-", "").replace("/", "")[:8]


def _to_float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _row_values(df, field: str, date_str: str) -> dict:
    """按日期取一行数值字段字典；兼容 DatetimeIndex / date 索引 / 字符串或整数索引 / 日期列。"""
    import pandas as pd

    if not isinstance(df, pd.DataFrame):
        raise TypeError(f"{field} 返回非 DataFrame: {type(df)}")
    target = _date_key(date_str)

    def pick(row):
        out = {}
        for c in df.columns:
            val = _to_float(row[c])
            if val is not None:
                out[c] = val
        return out

    # 1) 索引匹配（Timestamp / date / str / int 均可；兼容 MultiIndex 任一层命中日期）
    for pos, key in enumerate(df.index):
        parts = key if isinstance(key, tuple) else (key,)
        if any(_date_key(part) == target for part in parts):
            return pick(df.iloc[pos])

    # 2) 日期列匹配
    for col in df.columns:
        if str(col).lower() in ("date", "trading_date", "trade_date", "datetime", "end_date"):
            for i, val in enumerate(df[col]):
                if _date_key(val) == target:
                    return pick(df.iloc[i])

    hint = (f"shape={df.shape}, index_type={type(df.index).__name__}, "
            f"index_sample={[str(x) for x in list(df.index)[:8]]}, columns={list(df.columns)}")
    raise KeyError(f"{field} 无 {date_str} 行；{hint}")


def main() -> int:
    ap = argparse.ArgumentParser(description="本机 RQData 精确复核 588060.SH 单日资金流异常")
    ap.add_argument("--code", default="588060.XSHG", help="RQData 代码，默认 588060.XSHG")
    ap.add_argument("--date", default="2026-12-25", help="目标交易日 YYYY-MM-DD")
    ap.add_argument("--prev-date", default="2026-12-24", help="前一交易日 YYYY-MM-DD")
    ap.add_argument("--license-file", default=None,
                    help="可选：单次进程内读入的 RQDATAC_CONF/license URI 文件（权限 600）")
    ap.add_argument("--out", default=None, help="可选：复核结果 JSON 输出路径（默认只打印）")
    args = ap.parse_args()

    try:
        import rqdatac
    except ImportError:
        print("ERROR: 本机未安装 rqdatac；请在已安装 RQData SDK 的 Python 环境中运行。", file=sys.stderr)
        return 2

    uri = None
    if args.license_file:
        p = Path(args.license_file)
        if not p.is_file():
            print(f"ERROR: license 文件不存在: {p}", file=sys.stderr)
            return 2
        uri = p.read_text(encoding="utf-8").strip()  # 仅内存变量，绝不打印
        if not uri:
            print("ERROR: license 文件为空", file=sys.stderr)
            return 2
        rqdatac.init(uri=uri)
        del uri
    else:
        rqdatac.init()

    try:
        quota = rqdatac.user.get_quota()
        print("RQDATA_QUOTA:", json.dumps(quota, ensure_ascii=False, default=str))
    except Exception as e:
        print("RQDATA_QUOTA_UNAVAILABLE:", type(e).__name__, file=sys.stderr)

    # 交易日校验：仅在 target_date 非交易日时给出提示，不静默改日期
    try:
        tdays = [str(d)[:10] for d in rqdatac.get_trading_dates(args.prev_date, args.date)]
        if args.date not in tdays or args.prev_date not in tdays:
            print(f"WARN: 交易日表 {args.prev_date}~{args.date} = {tdays}，请核对日期参数", file=sys.stderr)
    except Exception as e:
        print("WARN: 交易日表不可用:", type(e).__name__, file=sys.stderr)

    code = args.code
    units_df = rqdatac.etf.get_daily_units(code, start_date=args.prev_date, end_date=args.date)
    price_df = rqdatac.get_price(
        code, start_date=args.prev_date, end_date=args.date,
        frequency="1d", adjust_type="none",
        fields=["close", "volume", "total_turnover"],
    )
    u_prev = _row_values(units_df, "get_daily_units", args.prev_date)
    u_now = _row_values(units_df, "get_daily_units", args.date)
    p_now = _row_values(price_df, "get_price", args.date)
    p_prev = _row_values(price_df, "get_price", args.prev_date)

    units_prev, units_now = u_prev["units"], u_now["units"]
    nav = u_now["size"] / u_now["units"]
    nav_prev = u_prev["size"] / u_prev["units"]
    close_now = p_now["close"]
    close_prev = p_prev["close"]

    delta_units = units_now - units_prev
    daily_flow_yi = delta_units * nav / 1e8
    # 与 daily_anomaly.py 完全对齐的分母：事件前份额 × 当日不复权收盘价
    prev_float_mv_yi = units_prev * close_now / 1e8
    ratio_pct = daily_flow_yi / prev_float_mv_yi * 100.0
    # 交叉对照：事件前份额 × 前一交易日收盘价
    prev_float_mv_alt_yi = units_prev * close_prev / 1e8
    dev_pct = (close_now / nav - 1.0) * 100.0

    result = {
        "role": "本机/手工复核（D-028 ricequant_daily_primary_v1；D-030 不改云端主源）",
        "code": to_display(code),
        "date": args.date,
        "prev_date": args.prev_date,
        "units_prev": units_prev,
        "units_now": units_now,
        "delta_units_yi": delta_units / 1e8,
        "size_prev": u_prev["size"],
        "size_now": u_now["size"],
        "nav_prev": nav_prev,
        "nav": nav,
        "nav_source": "rqdata_size_div_units",
        "close_prev": close_prev,
        "close_now": close_now,
        "volume_now": p_now.get("volume"),
        "total_turnover_now": p_now.get("total_turnover"),
        "daily_flow_yi": daily_flow_yi,
        "prev_float_mv_yi": prev_float_mv_yi,
        "prev_float_mv_alt_yi": prev_float_mv_alt_yi,
        "ratio_pct": ratio_pct,
        "dev_pct": dev_pct,
        "caliber": "Δunits × (size/units)_t / 1e8；分母 = units_{t-1} × close_t（不复权，PITFALL-18 自算）",
        "comparisons": {},
    }

    # 与主线公开接口复算 & Wind 已核实基准对照
    verified = {
        "wind_daily_flow_yi": 79.9476,
        "wind_nav": 0.7838,
        "wind_close": 0.784,
        "wind_prev_float_mv_yi": 89.0,
        "sse_units_prev": 11407140000.0,
        "sse_units_now": 21607140000.0,
        "exchange_close_proxy_flow_yi": 79.968,
    }
    result["comparisons"]["wind"] = {
        "flow_diff_yi": daily_flow_yi - verified["wind_daily_flow_yi"],
        "flow_diff_pct": (daily_flow_yi - verified["wind_daily_flow_yi"]) / verified["wind_daily_flow_yi"] * 100.0,
        "nav_diff": nav - verified["wind_nav"],
        "units_prev_diff": units_prev - verified["sse_units_prev"],
        "units_now_diff": units_now - verified["sse_units_now"],
    }
    result["comparisons"]["exchange_close_proxy"] = {
        "flow_diff_yi": daily_flow_yi - verified["exchange_close_proxy_flow_yi"],
        "flow_diff_pct": (daily_flow_yi - verified["exchange_close_proxy_flow_yi"]) / verified["exchange_close_proxy_flow_yi"] * 100.0,
    }

    anom_path = DATA / "daily_anomalies.json"
    if anom_path.is_file():
        try:
            anom = json.loads(anom_path.read_text(encoding="utf-8"))
            hit = next((a for a in anom.get("anomalies", [])
                        if a.get("code") == to_display(code) and a.get("date") == args.date), None)
            if hit:
                result["comparisons"]["daily_anomalies_json"] = {
                    "nav_source": hit["nav_source"],
                    "flow_diff_yi": daily_flow_yi - hit["daily_flow_yi"],
                    "flow_diff_pct": (daily_flow_yi - hit["daily_flow_yi"]) / hit["daily_flow_yi"] * 100.0,
                    "ratio_diff_pp": ratio_pct - hit["ratio_pct"],
                }
        except Exception as e:
            print("WARN: 读取 daily_anomalies.json 失败:", type(e).__name__, file=sys.stderr)

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print("WROTE:", out)
    print("NOTE: 本脚本只读复核，不改写主线主产物；A/B/C/D 等级按项目既定阈值人工判定。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""09:05 完备性复检的确定性判定器（本地校验，不调用 Wind）。

本脚本只回答「当前落盘数据是否齐备、是否需要定点补跑」：
- 交易日闸门复用 trading_calendar.py（上交所年度休市公告）
- 检查 latest.json 的 meta.data_date 是否等于目标上一交易日
- 检查 universe / cross_border 全部标的的关键字段是否非空
- 检查 08:55 主任务写入的 run_state.json 状态

真实补取由复检 Agent 通过 Wind Finance MCP 执行，禁止填零或编造。

退出码：0=PASS；1=NEED_REPAIR；2=NOT_TRADING_DAY；3=UNKNOWN_YEAR
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import trading_calendar as tc

BASE = Path(__file__).resolve().parent
POSITIVE_FIELDS = ("close", "nav", "iopv", "shares", "float_mv", "amount")
FLOW_FIELDS = ("w1", "m1", "m3", "m6", "y1")
TEXT_FIELDS = ("code", "name", "index")


def main() -> int:
    today = datetime.now(tc.CST).date()
    cal = tc.load_calendar()
    day = tc.check_day(today, cal)
    base = {
        "run_date": today.isoformat(),
        "is_trading_day": day["is_trading_day"],
        "previous_trading_day": day["previous_trading_day"],
        "calendar_reason": day["reason"],
        "calendar_source": day["source_url"],
    }
    if day["is_trading_day"] is None:
        print(json.dumps({**base, "status": "UNKNOWN_YEAR"}, ensure_ascii=False))
        return 3
    if not day["is_trading_day"]:
        print(json.dumps({**base, "status": "NOT_TRADING_DAY"}, ensure_ascii=False))
        return 2

    target = day["previous_trading_day"]
    latest = json.loads((BASE / "data" / "latest.json").read_text(encoding="utf-8"))
    run = json.loads((BASE / "data" / "run_state.json").read_text(encoding="utf-8"))
    problems: list[str] = []
    missing: list[str] = []

    actual_date = latest.get("meta", {}).get("data_date")
    if actual_date != target:
        problems.append(f"latest.json meta.data_date={actual_date}，目标上一交易日={target}")
    if run.get("run_date") != today.isoformat():
        problems.append(f"run_state.run_date={run.get('run_date')}，非今日；主任务可能未运行")
    if run.get("status") not in ("OK", "PARTIAL"):
        problems.append(f"run_state.status={run.get('status')}，主任务未正常完成")
    for f in run.get("missing_fields", []):
        missing.append(f"run_state:{f}")

    counts = {}
    for grp in ("universe", "cross_border"):
        rows = latest.get(grp, [])
        counts[grp] = len(rows)
        if not rows:
            problems.append(f"{grp} 为空")
        for r in rows:
            cid = r.get("code", "?")
            for f in TEXT_FIELDS:
                if not r.get(f):
                    missing.append(f"{cid}.{f}")
            for f in POSITIVE_FIELDS:
                v = r.get(f)
                if v is None or v == "" or (isinstance(v, (int, float)) and v <= 0):
                    missing.append(f"{cid}.{f}")
            for f in FLOW_FIELDS:
                v = r.get(f)
                if v is None or v == "":
                    missing.append(f"{cid}.{f}")

    if missing:
        problems.append(f"字段缺失/非正共 {len(missing)} 处：" + ", ".join(missing[:30]))

    status = "PASS" if not problems else "NEED_REPAIR"
    print(json.dumps({
        **base, "status": status, "target_data_date": target,
        "actual_data_date": actual_date, "run_state_status": run.get("status"),
        "checked_counts": counts, "missing_count": len(missing),
        "missing_fields": missing[:60], "problems": problems,
    }, ensure_ascii=False))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())

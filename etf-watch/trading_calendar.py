#!/usr/bin/env python3
"""A 股交易日闸门（ETF 观察台自动化专用）。

判定依据：上交所年度休市安排公告，见 data/trading_calendar.json。
不能用「工作日」替代「交易日」：调休周末是法定工作日但股市休市，
法定节假日则是交易日休市。

用法：
    python3 trading_calendar.py [YYYY-MM-DD]

输出：单行 JSON
    {"date", "is_trading_day", "previous_trading_day", "reason", "source", "year_coverage"}
退出码：
    0 = 交易日
    2 = 非交易日（周末 / 公告休市日）
    3 = 该年份日历未收录（禁止猜测，须先补充交易所公告）
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone

from pathlib import Path

BASE = Path(__file__).resolve().parent
CAL = BASE / "data" / "trading_calendar.json"
CST = timezone(timedelta(hours=8))


def load_calendar() -> dict:
    return json.loads(CAL.read_text(encoding="utf-8"))


def _parse(d: str) -> date:
    return date.fromisoformat(d)


def day_status(d: date, cal: dict) -> tuple[bool | None, str]:
    """只判断单日，不递归。True=交易日，False=休市，None=年份未覆盖。"""
    key = str(d.year)
    year_cal = cal.get("calendars", {}).get(key)
    if year_cal is None:
        return None, (
            f"{key} 年休市安排尚未收录，禁止凭工作日猜测；"
            "请先按上交所年度休市公告补充 data/trading_calendar.json，"
            "并用 Wind 指数日线交叉核验。"
        )
    makeup = set(year_cal.get("makeup_weekend_closed", []))
    if d.weekday() >= 5:
        return False, ("周末休市（调休上班日，股市仍休市）" if d.isoformat() in makeup else "周末休市")
    hit = None
    for r in year_cal["holiday_ranges"]:
        if _parse(r["start"]) <= d <= _parse(r["end"]):
            hit = r["name"]
            break
    if hit:
        return False, f"交易所公告休市（{hit}）"
    return True, "周一至周五且不在休市公告内"


def _find_prev(d: date, cal: dict) -> date | None:
    prev = d - timedelta(days=1)
    for _ in range(20):
        ok, _ = day_status(prev, cal)
        if ok:
            return prev
        prev -= timedelta(days=1)
    return None


def check_day(d: date, cal: dict) -> dict:
    ok, reason = day_status(d, cal)
    prev = _find_prev(d, cal) if ok is not None else None
    return {
        "date": d.isoformat(),
        "weekday": ["周一", "周二", "周三", "周四", "周五", "周六", "周日"][d.weekday()],
        "is_trading_day": ok,
        "previous_trading_day": prev.isoformat() if prev else None,
        "reason": reason,
        "source": cal.get("source_name", ""),
        "source_url": cal.get("source_url", ""),
        "year_coverage": str(d.year) in cal.get("calendars", {}),
    }


def is_trading_day(d: date) -> bool:
    res = check_day(d, load_calendar())
    if res["is_trading_day"] is None:
        raise RuntimeError(res["reason"])
    return bool(res["is_trading_day"])


def previous_trading_day(d: date) -> date:
    res = check_day(d, load_calendar())
    if not res["previous_trading_day"]:
        raise RuntimeError("无法确定上一交易日，请检查交易日历覆盖范围")
    return _parse(res["previous_trading_day"])


def main() -> int:
    cal = load_calendar()
    if len(sys.argv) > 2:
        print("用法: python3 trading_calendar.py [YYYY-MM-DD]", file=sys.stderr)
        return 3
    d = _parse(sys.argv[1]) if len(sys.argv) == 2 else datetime.now(CST).date()
    res = check_day(d, cal)
    print(json.dumps(res, ensure_ascii=False))
    if res["is_trading_day"] is None:
        return 3
    return 0 if res["is_trading_day"] else 2


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""刷新 ARTIFACTS.json 的路径哈希基线（D-024 / D-025）。

读取现有条目清单（truth_sources / derived_outputs），仅重算 sha256、bytes、mtime
与顶层状态字段；不增删条目，避免误把临时文件或派生物登记为真相源。
用法：编辑任何受控文件后执行 python3 scripts/refresh_artifacts.py（可在任一 clone 根目录执行）
"""
import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path

# 契约根目录跟随脚本自身定位（D-031）；可用 --root 或 ETF_WATCH_ROOT 覆盖。
ROOT = Path(os.environ.get("ETF_WATCH_ROOT") or Path(__file__).resolve().parents[1]).resolve()
ART = ROOT / "ARTIFACTS.json"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    global ROOT, ART
    ap = argparse.ArgumentParser(description="刷新 ARTIFACTS.json 哈希基线")
    ap.add_argument("--root", type=Path, help="显式指定契约根目录（默认由脚本位置推导）")
    args = ap.parse_args()
    if args.root is not None:
        ROOT = args.root.resolve()
        ART = ROOT / "ARTIFACTS.json"

    obj = json.loads(ART.read_text(encoding="utf-8"))
    for section in ("truth_sources", "derived_outputs"):
        for item in obj.get(section, []):
            p = ROOT / item["path"]
            if not p.is_file():
                raise SystemExit(f"MISSING: {p}")
            item["sha256"] = sha256(p)
            item["bytes"] = p.stat().st_size
            item["mtime"] = datetime.datetime.fromtimestamp(
                p.stat().st_mtime
            ).strftime("%Y-%m-%d %H:%M:%S")

    def load(rel):
        return json.loads((ROOT / rel).read_text(encoding="utf-8"))

    latest = load("etf-watch/data/latest.json")
    run = load("etf-watch/data/run_state.json")
    recheck = load("etf-watch/data/recheck_state.json")
    env = load("ENVIRONMENT.json")
    obj["generated_at"] = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    obj["data_date"] = (latest.get("meta") or {}).get("data_date")
    obj["run_state_status"] = run.get("status")
    obj["recheck_state_status"] = recheck.get("status")
    obj["account_runtime_state_doc"] = (
        (env.get("account_level_assets") or {}).get("library_nodes", {}).get("runtime_state_doc")
    )
    obj["policy"] = (
        "交接引用路径 + sha256 + data_date，不引用文字描述；派生物可由 rebuild_cmd 重建；"
        "资料库展示副本须标注同步来源与数据日期；账号级运行态真相见 account_runtime_state_doc（D-025），"
        "automation_get.resultPaths 仅作元数据线索"
    )
    ART.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"ARTIFACTS refreshed: truth={len(obj['truth_sources'])} "
        f"derived={len(obj['derived_outputs'])} runtime_doc={obj['account_runtime_state_doc']}"
    )


if __name__ == "__main__":
    main()

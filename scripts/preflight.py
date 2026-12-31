#!/usr/bin/env python3
"""开工前自检门禁（D-023 第七条 / D-024 决定④）。

只读、无副作用、不联网。核验六项：工作区、连接器、Python 依赖、凭据通道、
时间与运行态、文档版本。输出 PASS / FAIL / UNKNOWN。

退出码：
  0 = PASS（或 --automation 模式下的 UNKNOWN，仅告警不阻断）
  1 = FAIL（禁止动手改文件 / 阻断自动化）
  2 = UNKNOWN（人工续接模式，如实报告后按需恢复）
"""
import argparse
import importlib.util
import json
import os
import re
import sys
from pathlib import Path

# 契约根目录跟随脚本自身定位（D-031）：clone 到任意目录均自洽；
# 可用 --root 或 ETF_WATCH_ROOT 显式覆盖，不再硬编码 /workspace。
ROOT = Path(os.environ.get("ETF_WATCH_ROOT") or Path(__file__).resolve().parents[1]).resolve()
ETF = ROOT / "etf-watch"


def load_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def check_workspace():
    required = [
        "DECISIONS.md", "AGENT.md", "README.md", "HANDOFF.json", "ENVIRONMENT.json",
        "etf-watch/未解决问题总账.md", "etf-watch/render.py", "etf-watch/trading_calendar.py",
        "etf-watch/completeness_check.py", "etf-watch/data/universe.json",
        "etf-watch/data/latest.json", "etf-watch/data/provenance.json",
        "etf-watch/data/run_state.json", "etf-watch/data/recheck_state.json",
    ]
    missing = [p for p in required if not (ROOT / p).is_file()]
    if missing:
        return "FAIL", f"主线文件缺失 {len(missing)} 项: {', '.join(missing[:6])}"
    return "PASS", f"主线文件齐全（核验 {len(required)} 项）"


def check_connectors():
    """只读检查：本会话能否导入候选源 SDK；MCP 挂载无法从文件系统判定，如实 UNKNOWN。"""
    env = load_json(ROOT / "ENVIRONMENT.json") or {}
    mounted = env.get("connectors", {}).get("mounted_this_session", [])
    found = [m for m in ["ima", "tdocs"] if any(ROOT.rglob(f"*{m}*"))]
    sdk = {m: bool(importlib.util.find_spec(m)) for m in ["tqsdk", "rqalpha", "ricequant"]}
    detail = (
        f"ENVIRONMENT.json 声明本会话挂载={mounted or '未声明'}；"
        f"候选 SDK 导入={sdk}；MCP 挂载状态脚本不可实证"
    )
    return "UNKNOWN", detail


def check_dependencies():
    lock = ROOT / "requirements.lock"
    if not lock.is_file():
        return "FAIL", "requirements.lock 缺失，无法核验依赖"
    core = []
    for line in lock.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("core_") or line.startswith("# "):
            continue
        if "==" in line:
            pkg = line.split("==")[0].strip()
            if pkg in {"beautifulsoup4", "numpy", "pandas", "requests", "pillow", "matplotlib"}:
                core.append(pkg)
    import_names = {"beautifulsoup4": "bs4", "pillow": "PIL"}
    missing = [p for p in core if not importlib.util.find_spec(import_names.get(p, p))]
    if missing:
        return "FAIL", f"核心依赖缺失: {', '.join(missing)}（按 requirements.lock 按需恢复）"
    return "PASS", f"核心依赖齐全（{len(core)} 项）"


def check_credentials():
    env = load_json(ROOT / "ENVIRONMENT.json") or {}
    paths = env.get("credentials", {}).get("known_paths", [])
    exist = [p for p in paths if Path(p).exists()]
    env_vars = [k for k in ("TQ_USER", "TQ_PASSWORD", "RICEQUANT_TOKEN", "WIND_TOKEN") if os.environ.get(k)]
    if exist or env_vars:
        return "UNKNOWN", f"凭据通道存在（{len(exist)} 文件 / {len(env_vars)} 环境变量）；按 D-020 不读取明文"
    return "UNKNOWN", "本会话无历史凭据文件与环境变量（会话级隔离属正常；按需走安全通道，不视为接口缺失）"


def check_time_and_state():
    """区分会话级副本陈旧与账号级自动化已运行（D-025）。"""
    run = load_json(ETF / "data/run_state.json") or {}
    recheck = load_json(ETF / "data/recheck_state.json") or {}
    latest = load_json(ETF / "data/latest.json") or {}
    env = load_json(ROOT / "ENVIRONMENT.json") or {}
    doc = (env.get("account_level_assets") or {}).get("library_nodes", {}).get("runtime_state_doc")
    data_date = (latest.get("meta") or {}).get("data_date")
    rs, rcs = run.get("status"), recheck.get("status")
    if rs == "NOT_RUN" or rcs == "NOT_RUN":
        account = (
            f"账号级真相须读资料库《ETF观察台_运行态_最新.md》(node_id={doc})（D-025 设计 / D-026 实证自动回写未生效，当前由路径 A 人工回写兜底）"
            if doc else "D-025 账号级运行态文档尚未登记"
        )
        return "UNKNOWN", (
            f"会话级副本陈旧：run_state={rs}, recheck_state={rcs}, latest.meta.data_date={data_date}；"
            f"仅说明本会话工作区（{ROOT}）未被自动化写入，不代表账号级自动化未运行；{account}；"
            "禁止据会话级 NOT_RUN 或 resultPaths 元数据断言实跑成功/失败"
        )
    gen = run.get("generated_at") or ""
    fetch = run.get("wind_fetch_time") or ""
    if gen and fetch and gen < fetch:
        return "FAIL", f"时间戳倒挂：generated_at({gen}) 早于 wind_fetch_time({fetch})"
    return "PASS", f"会话级运行态：run_state={rs}, recheck_state={rcs}, data_date={data_date}"


def check_doc_versions():
    handoff = load_json(ROOT / "HANDOFF.json") or {}
    decisions = (ROOT / "DECISIONS.md").read_text(encoding="utf-8") if (ROOT / "DECISIONS.md").is_file() else ""
    agent = (ROOT / "AGENT.md").read_text(encoding="utf-8") if (ROOT / "AGENT.md").is_file() else ""
    ids = re.findall(r"^### (D-\d{3})", decisions, re.M)
    latest_id = ids[-1] if ids else None
    rules = len(re.findall(r"^## [一二三四五六七]、", agent, re.M))
    exp_id = handoff.get("decisions_latest")
    exp_rules = handoff.get("agent_rules_count")
    if latest_id != exp_id or rules != exp_rules:
        return "FAIL", (
            f"文档版本漂移：DECISIONS 最新={latest_id}（期望 {exp_id}），"
            f"AGENT.md 条款数={rules}（期望 {exp_rules}）；先裁决编号再动手"
        )
    return "PASS", f"文档版本一致：最新决策={latest_id}，AGENT.md 条款数={rules}"


CHECKS = [
    ("工作区", check_workspace),
    ("连接器", check_connectors),
    ("Python依赖", check_dependencies),
    ("凭据通道", check_credentials),
    ("时间与运行态", check_time_and_state),
    ("文档版本", check_doc_versions),
]


def main():
    ap = argparse.ArgumentParser(description="ETF 观察台开工前自检门禁（只读）")
    ap.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    ap.add_argument("--automation", action="store_true", help="自动化前置模式：FAIL 阻断，UNKNOWN 仅告警")
    ap.add_argument("--root", type=Path, help="显式指定契约根目录（默认由脚本位置推导，亦可用 ETF_WATCH_ROOT）")
    args = ap.parse_args()

    global ROOT, ETF
    if args.root is not None:
        ROOT = args.root.resolve()
        ETF = ROOT / "etf-watch"

    results = []
    for name, fn in CHECKS:
        try:
            status, detail = fn()
        except Exception as exc:
            status, detail = "FAIL", f"核验异常: {exc}"
        results.append({"check": name, "status": status, "detail": detail})

    if any(r["status"] == "FAIL" for r in results):
        overall = "FAIL"
    elif any(r["status"] == "UNKNOWN" for r in results):
        overall = "UNKNOWN"
    else:
        overall = "PASS"

    payload = {
        "overall": overall,
        "mode": "automation" if args.automation else "manual",
        "checks": results,
        "boundary_note": f"会话级工作区（{ROOT}）与每次自动化独立 runtime 不互通；automation_get.resultPaths 仅为账号级元数据线索，跨会话运行真相以资料库《ETF观察台_运行态_最新.md》为准（D-025 设计 / D-026 路径 A 人工回写兜底）",
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"PREFLIGHT: {overall}" + (" (ALERT: UNKNOWN 仅告警，继续执行)" if args.automation and overall == "UNKNOWN" else ""))
        for r in results:
            print(f"  [{r['status']:7s}] {r['check']}: {r['detail']}")
        if overall == "FAIL":
            print("  -> 禁止改文件 / 阻断自动化；先恢复环境或裁决文档版本。")

    if overall == "FAIL":
        return 1
    if overall == "UNKNOWN" and not args.automation:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

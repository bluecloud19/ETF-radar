#!/usr/bin/env python3
"""编辑后一致性扫描（D-024 决定①②）。只读、无副作用。

覆盖：本地权威文档 + 产物哈希 + 旧口径残留；可选 --library 读取资料库续接提示词核对。
账号级自动化提示词由平台工具核对，本脚本输出需核对清单并标 UNKNOWN，不伪造在线检查。
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

# 契约根目录跟随脚本自身定位（D-031）；可用 --root 或 ETF_WATCH_ROOT 覆盖。
ROOT = Path(os.environ.get("ETF_WATCH_ROOT") or Path(__file__).resolve().parents[1]).resolve()
STALE_PATTERNS = [
    r"10 项口径陷阱", r"PITFALL-01～10", r"六条硬规则", r"AGENT\.md 六条",
    r"D-001～D-022", r"D-021（AGENT\.md 第七条）", r"12/28 08:55", r"P0/P1/P2",
]


def sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def load_artifacts():
    try:
        return json.loads((ROOT / "ARTIFACTS.json").read_text(encoding="utf-8"))
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description="ETF 观察台一致性扫描")
    ap.add_argument("--library", action="store_true", help="同时核对资料库续接提示词")
    ap.add_argument("--root", type=Path, help="显式指定契约根目录（默认由脚本位置推导）")
    args = ap.parse_args()
    global ROOT
    if args.root is not None:
        ROOT = args.root.resolve()

    issues = []
    handoff = json.loads((ROOT / "HANDOFF.json").read_text(encoding="utf-8"))
    decisions = (ROOT / "DECISIONS.md").read_text(encoding="utf-8")
    agent = (ROOT / "AGENT.md").read_text(encoding="utf-8")
    ids = re.findall(r"^### (D-\d{3})", decisions, re.M)
    rules = len(re.findall(r"^## [一二三四五六七]、", agent, re.M))
    if (ids[-1] if ids else None) != handoff["decisions_latest"]:
        issues.append(f"决策编号与 HANDOFF 不一致: {ids[-1] if ids else None} vs {handoff['decisions_latest']}")
    if rules != handoff["agent_rules_count"]:
        issues.append(f"AGENT.md 条款数与 HANDOFF 不一致: {rules} vs {handoff['agent_rules_count']}")

    arts = load_artifacts()
    if arts:
        hash_mismatch = []
        for group in ("truth_sources", "derived_outputs"):
            for it in arts.get(group, []):
                p = ROOT / it["path"]
                if not p.is_file():
                    hash_mismatch.append(f"{it['path']} (缺失)")
                elif sha(p) != it["sha256"]:
                    hash_mismatch.append(it["path"])
        if hash_mismatch:
            issues.append("产物哈希漂移（内容已变更，需刷新 ARTIFACTS.json）: " + ", ".join(hash_mismatch))
    else:
        issues.append("ARTIFACTS.json 缺失或不可解析")

    # 只扫描「现行活跃载体」；DECISIONS.md 的历史决策背景、refresh_references.py 的
    # 取数范围说明及历史说明文件属于合法历史记录，不按陈旧残留误报（假阳性防御）。
    active_files = [
        "AGENT.md", "README.md", "HANDOFF.json", "ENVIRONMENT.json", "ARTIFACTS.json",
        "etf-watch/未解决问题总账.md", "etf-watch/index.html", "etf-watch/daily_report.md",
        "etf-watch/render.py", "etf-watch/数据源稳定性试验方案.md",
        "etf-watch/新会话环境核验与接口恢复清单.md",
    ]
    stale_hits = []
    for rel in active_files:
        p = ROOT / rel
        if not p.is_file():
            issues.append(f"活跃载体缺失: {rel}")
            continue
        text = p.read_text(encoding="utf-8")
        for pat in STALE_PATTERNS:
            if re.search(pat, text):
                stale_hits.append(f"{rel} <- {pat}")
    if stale_hits:
        issues.append("陈旧表述残留: " + "; ".join(stale_hits[:12]))

    lib_state = "SKIP"
    if args.library:
        node = "0v9l4U75CBvmOHhHFmjlE3"
        cmd = [
            "python3", "/root/.codebuddy/skills/library/doc/scripts/document.py",
            "read", "--node-id", node,
        ]
        try:
            out = subprocess.check_output(cmd, text=True, stderr=subprocess.DEVNULL)
            md = json.loads(out)["data"]["markdown"]
            if "D-025" not in md or "步骤 -1" not in md or "七条硬规则" not in md:
                issues.append("资料库续接提示词与本地 D-025 / 步骤 -1 / 七条硬规则不同步")
            if "pRLuADbxt9NuROYwKNVzLF" not in md:
                issues.append("资料库续接提示词缺少 D-025 账号级运行态文档指针")
            else:
                lib_state = "PASS"
        except Exception as exc:
            lib_state = "UNKNOWN"
            issues.append(f"资料库在线核对失败: {exc}")

    print("CONSISTENCY:", "PASS" if not issues else "FAIL")
    print(f"  decisions_latest={ids[-1] if ids else None}, agent_rules={rules}, library={lib_state}")
    print("  online_checks_required: 自动化 18871183（ACTIVE 主报→复检单任务）须经平台工具核对 preflight 前置与 D-025 直写回写引用；18877667 已暂停、18881267 已删除")
    for it in issues:
        print("  [ISSUE]", it)
    return 0 if not issues else 1


if __name__ == "__main__":
    sys.exit(main())

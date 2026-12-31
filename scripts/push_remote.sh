#!/usr/bin/env bash
# 远端 Git 主线载体推送脚本（D-024 决定③）。
# 前置：用户已提供远端仓库地址并执行 git remote add origin <URL>；未配置则明确报错，不伪造远端。
set -euo pipefail
# 契约根目录跟随脚本自身定位（D-031）；可用 ETF_WATCH_ROOT 覆盖。
ROOT="${ETF_WATCH_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$ROOT"
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "[FAIL] $ROOT 不是 Git 仓库，请先执行 git init" >&2
  exit 1
fi
if ! git remote get-url origin >/dev/null 2>&1; then
  echo "[FAIL] 未配置 origin 远端。请提供仓库地址后执行：git remote add origin <URL>" >&2
  echo "[INFO] 当前仅本地 Git 主线生效，远端 Git 尚未启用（D-024 决定③）。" >&2
  exit 1
fi
# 沿用 D-024 门禁语义：FAIL 阻断，UNKNOWN 仅告警不阻断
# （人工模式 preflight 对会话隔离项固定返回 UNKNOWN=2，若不带 --automation 会永久阻断推送）
preflight_json="$(python3 scripts/preflight.py --root "$ROOT" --automation --json)"
preflight_overall="$(printf '%s' "$preflight_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["overall"])')"
if [ "$preflight_overall" = "FAIL" ]; then
  echo "[FAIL] preflight=FAIL，禁止推送" >&2
  exit 1
fi
if [ "$preflight_overall" = "UNKNOWN" ]; then
  echo "[WARN] preflight=UNKNOWN（会话隔离项属预期），继续执行推送（D-024）" >&2
fi
git add -A
git commit -m "etf-watch handoff checkpoint $(date +%Y-%m-%dT%H:%M:%S%z)" || true
git push -u origin "$(git branch --show-current)"
echo "[OK] 已推送主线到远端 origin"

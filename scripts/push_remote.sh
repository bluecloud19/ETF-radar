#!/usr/bin/env bash
# 远端 Git 主线载体推送脚本（D-024 决定③）。
# 前置：用户已提供远端仓库地址并执行 git remote add origin <URL>；未配置则明确报错，不伪造远端。
set -euo pipefail
cd /workspace
if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "[FAIL] /workspace 不是 Git 仓库，请先执行 git init" >&2
  exit 1
fi
if ! git remote get-url origin >/dev/null 2>&1; then
  echo "[FAIL] 未配置 origin 远端。请提供仓库地址后执行：git remote add origin <URL>" >&2
  echo "[INFO] 当前仅本地 Git 主线生效，远端 Git 尚未启用（D-024 决定③）。" >&2
  exit 1
fi
python3 scripts/preflight.py >/dev/null || {
  echo "[FAIL] preflight 未通过，禁止推送" >&2
  exit 1
}
git add -A
git commit -m "etf-watch handoff checkpoint $(date +%Y-%m-%dT%H:%M:%S%z)" || true
git push -u origin "$(git branch --show-current)"
echo "[OK] 已推送主线到远端 origin"

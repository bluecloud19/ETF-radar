#!/usr/bin/env bash
# 生成跨会话主线交接包（D-024）。只读源文件，输出带时间戳的 zip，不覆盖历史包。
set -euo pipefail
# 契约根目录跟随脚本自身定位（D-031）；可用 ETF_WATCH_ROOT 覆盖。
ROOT="${ETF_WATCH_ROOT:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT="${ROOT}/ETF观察台_主线工作区_${STAMP}.zip"
cd "$ROOT"
python3 scripts/preflight.py --root "$ROOT" --json >/dev/null || {
  echo "[WARN] preflight 非 PASS；交接包仍生成，但须在说明中标注告警状态" >&2
}
zip -q -r "$OUT" \
  DECISIONS.md AGENT.md README.md HANDOFF.json ENVIRONMENT.json ARTIFACTS.json \
  TODO.md 跨电脑衔接清单.md \
  requirements.lock scripts etf-watch \
  -x '*/__pycache__/*' '*/.DS_Store' '*.pyc' "${OUT##*/}"
echo "HANDOFF_BUNDLE=$OUT"
unzip -l "$OUT" | tail -3

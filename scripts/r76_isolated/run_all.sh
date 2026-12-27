#!/usr/bin/env bash
# 一條命令重現 R76-B 全部真元件驗證（先 supabase start；只接受本機站，會清空該站 public 結構與 bucket）。
#   PYTHON=/path/venv/bin/python scripts/r76_isolated/run_all.sh 輸出目錄 [私有 world.py]
#   LONG_DAYS=245 可調整長跑交易日數；PRIVATE_PYTHONPATH 供私有 world 需要的額外模組路徑。
set -euo pipefail
OUT=$(mkdir -p "$1" && cd "$1" && pwd); WORLD=${2:-}; PY=${PYTHON:-python3}
cd "$(dirname "$0")/../.."
R76_STACK=1 "$PY" test_r76_paper_ledger.py | tee "$OUT/ledger_stack.log"
"$PY" scripts/r76_isolated/paper_flow.py "$OUT/flow_stack_synthetic.json" --stack | tee "$OUT/flow_stack_synthetic.log"
if [ -n "$WORLD" ]; then
  PYTHONPATH=${PRIVATE_PYTHONPATH:-} "$PY" scripts/r76_isolated/paper_flow.py "$OUT/flow_stack_private.json" --stack --world "$WORLD" | tee "$OUT/flow_stack_private.log"
fi
"$PY" scripts/r76_isolated/long_run.py "$OUT/long_run.json" "${LONG_DAYS:-60}" 160 | tee "$OUT/long_run.log"
echo "全部通過；收據在 $OUT"

#!/usr/bin/env bash
# 【零成本 30 秒体验】APO_LLM_BACKEND=mock 跑通完整 ASC + MR-SAR + Prune 闭环
#
#   bash scripts/run_quickstart.sh
#
# 全程不调用大模型 / 生图 / 真实评测：确定性假模型 + 内置 mock 角色 + --no-eval 离线阶段。
# 停止条件约定：默认跑完 2 轮判决即结束；长跑时 touch workspace/STOP 可优雅停止。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
export APO_LLM_BACKEND=mock
export APO_LLM_BASE_URL=""
export APO_LLM_API_KEY=""
export APO_LLM_MODEL="example-model"

ROUNDS="${APO_QUICKSTART_ROUNDS:-2}"
LOG="$HERE/workspace/quickstart.log"

cd "$HERE"
mkdir -p workspace state
printf '0' > workspace/STOP
printf '{"champion": "v0", "versions": {}, "history": []}\n' > state/lineage.json
printf '# 历史经验\n' > state/lessons.md
printf '{"phase": "baseline", "candidate": null, "fail_signal_run": null, "optimizer_failures": 0}\n' > workspace/loop_state.json
for f in workspace/runs/*/analysis_done.json; do
  [ -f "$f" ] && printf '{}\n' > "$f"
done
: > "$LOG"

run() {
  echo "" | tee -a "$LOG"
  echo ">>> $*" | tee -a "$LOG"
  "$@" 2>&1 | tee -a "$LOG"
}

echo "============================================================" | tee "$LOG"
echo " SCALPEL / apo-kit · 零成本闭环体验 (APO_LLM_BACKEND=mock)" | tee -a "$LOG"
echo " 示例目录: ./examples/01_quickstart_mock" | tee -a "$LOG"
echo "============================================================" | tee -a "$LOG"

run python3 -m apo_kit.cli check
run python3 -m apo_kit.cli loop --rounds "$ROUNDS" --local
run python3 -m apo_kit.cli ridge-attr --run-factor-analysis --no-eval
run python3 -m apo_kit.cli prune --run-compression --no-eval --no-record --max-iters 1

# 停止条件：闭环完成写入 STOP（与 workspace/STOP 优雅停止约定一致）
printf 'STOP\n' > workspace/STOP
echo "" | tee -a "$LOG"
echo ">>> 已写入 workspace/STOP（停止条件）" | tee -a "$LOG"

echo "" | tee -a "$LOG"
echo ">>> 产物与零成本校验" | tee -a "$LOG"
python3 "$HERE/scripts/verify_zero_cost.py" "$LOG" 2>&1 | tee -a "$LOG"

echo "" | tee -a "$LOG"
echo "✅ 零成本闭环通过：ASC → MR-SAR → Prune" | tee -a "$LOG"

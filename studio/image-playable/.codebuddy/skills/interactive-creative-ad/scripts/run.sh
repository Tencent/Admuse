#!/usr/bin/env bash
# S3–S7 主入口：驱动引擎跑完整条 J0–J9（路由/设计/素材/代码/验证/修复）。
#
#   bash scripts/run.sh --product inputs/gap.json \
#        --images a.jpg --images b.jpg [--video v.mp4] \
#        [--tier standard] [--orientation portrait] \
#        [--content-impl auto|skin|arcade|synth|interactive] \
#        [--variant 1|2|3|切面词] \
#        [--store-android URL] [--store-ios URL] \
#        [--run-id ID] [--bg] [--no-browser] [--clean] [--timeout 1800]
#        [--from design|assets|build|...] [--stages intake,understand,content]
#   bash scripts/run.sh --retry <run-id>          # 按上一轮的缺陷再来一轮
#   bash scripts/run.sh --run-id <id> --from content --content-impl synth
#
# 跨平台兼容（Linux / macOS / Bash 3.2+），且产物输出到 WORK_ROOT（不污染 skill 文件夹）。
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=_engine.sh
source "$HERE/_engine.sh"

ORIG_ARGS=("$@")
PRODUCT=""; IMAGES=(); VIDEOS=(); TIER="standard"; ORIENTATION="portrait"
STORE_ANDROID=""; STORE_IOS=""; RUN_ID=""; BG=0; NO_BROWSER=0; CLEAN=0; NO_DOCTOR=0; TIMEOUT=1800
RETRY=""; GOT_TIER=0; GOT_ORIENT=0; GOT_PRODUCT=0; GOT_MEDIA=0; GOT_STORE=0
VARIANT=""; CONTENT_IMPL=""; FROM=""; STAGES=""

while [ "$#" -gt 0 ]; do
  case "$1" in
    --product|--input) PRODUCT="$2"; GOT_PRODUCT=1; shift 2 ;;
    --images|--image) IMAGES+=("$2"); GOT_MEDIA=1; shift 2 ;;
    --video|--videos) VIDEOS+=("$2"); GOT_MEDIA=1; shift 2 ;;
    --tier) TIER="$2"; GOT_TIER=1; shift 2 ;;
    --orientation) ORIENTATION="$2"; GOT_ORIENT=1; shift 2 ;;
    --variant) VARIANT="$2"; shift 2 ;;
    --content-impl) CONTENT_IMPL="$2"; shift 2 ;;
    --retry) RETRY="$2"; shift 2 ;;
    --store-android) STORE_ANDROID="$2"; GOT_STORE=1; shift 2 ;;
    --store-ios) STORE_IOS="$2"; GOT_STORE=1; shift 2 ;;
    --from) FROM="$2"; shift 2 ;;
    --stages) STAGES="$2"; shift 2 ;;
    --run-id) RUN_ID="$2"; shift 2 ;;
    --timeout) TIMEOUT="$2"; shift 2 ;;
    --bg) BG=1; shift ;;
    --no-browser) NO_BROWSER=1; shift ;;
    --no-clean) shift ;;
    --clean) CLEAN=1; shift ;;
    --no-doctor) NO_DOCTOR=1; shift ;;
    -h|--help) sed -n '2,10p' "${BASH_SOURCE[0]}"; exit 0 ;;
    *) echo "[run] 未知参数：$1" >&2; exit 2 ;;
  esac
done

ENGINE="$(forge_engine_root)"
WORK_ROOT="$(forge_work_root)"
START_PWD="$PWD"
RUNS_DIR="$WORK_ROOT/runs"
LOGS_DIR="$WORK_ROOT/logs"
RID_FILE="$(forge_last_rid_file "$WORK_ROOT")"

# 输入路径必须在 cd 到引擎之前解析
_abspath() {
  case "$1" in
    http://*|https://*|/*) printf '%s\n' "$1" ;;
    *) printf '%s/%s\n' "$PWD" "$1" ;;
  esac
}
[ -n "$PRODUCT" ] || [ -n "$RETRY" ] || [ -n "$FROM" ] || [ -n "$STAGES" ] || [ "${#IMAGES[@]}" -gt 0 ] || [ "${#VIDEOS[@]}" -gt 0 ] || { echo "[run] 缺 --product / --images / --video（或用 --retry <run-id> 复用上一轮输入，或 --run-id <id> --from <阶段> 续跑）" >&2; exit 2; }
[ -n "$PRODUCT" ] && PRODUCT="$(_abspath "$PRODUCT")"
if [ "${#IMAGES[@]}" -gt 0 ]; then
  for i in "${!IMAGES[@]}"; do IMAGES[$i]="$(_abspath "${IMAGES[$i]}")"; done
fi
if [ "${#VIDEOS[@]}" -gt 0 ]; then
  for i in "${!VIDEOS[@]}"; do VIDEOS[$i]="$(_abspath "${VIDEOS[$i]}")"; done
fi
[ -z "$PRODUCT" ] || { [ -f "$PRODUCT" ] || { echo "[run] 商品信息不存在：$PRODUCT" >&2; exit 2; }; }
if [ -z "$RETRY" ] && [ -z "$FROM" ] && [ -z "$STAGES" ] && [ "${#IMAGES[@]}" -eq 0 ] && [ "${#VIDEOS[@]}" -eq 0 ]; then
  echo "[run] 没有给素材：按纯文本商品处理，素材位由 J5 生图（给图会有更高的还原度）"
fi
if [ "${#IMAGES[@]}" -gt 0 ]; then
  for f in "${IMAGES[@]}"; do
    case "$f" in
      http://*|https://*) ;;
      *) [ -f "$f" ] || { echo "[run] 素材不存在：$f" >&2; exit 2; } ;;
    esac
  done
fi
if [ "${#VIDEOS[@]}" -gt 0 ]; then
  for v in "${VIDEOS[@]}"; do
    case "$v" in
      http://*|https://*) ;;
      *) [ -f "$v" ] || { echo "[run] 视频不存在：$v" >&2; exit 2; } ;;
    esac
  done
fi

mkdir -p "$RUNS_DIR" "$LOGS_DIR"
cd "$ENGINE"

# ---- --retry：按上一轮的缺陷再来一轮 -------------------------------------
if [ -n "$RETRY" ]; then
  PREV="$RUNS_DIR/$RETRY"
  [ -d "$PREV" ] || PREV="$ENGINE/runs/$RETRY"
  [ -d "$PREV" ] || { echo "[run] 没有这个 run：$RETRY" >&2; exit 2; }
  python3 - "$PREV" <<'PY' || true
import json, sys
from pathlib import Path
prev = Path(sys.argv[1])
latest, rounds, order = {}, {}, []
for rep in sorted(prev.glob("verify/v*/report.json")):
    try:
        d = json.loads(rep.read_text(encoding="utf-8"))
    except Exception:
        continue
    for it in (d.get("defects") or []):
        if not isinstance(it, dict):
            it = {"id": str(it)}
        did = str(it.get("id") or it.get("title") or "?")
        if did not in latest:
            order.append(did)
        latest[did] = it
        rounds[did] = rounds.get(did, 0) + 1
if not order:
    print("[retry] 上一轮没有记录缺陷（可能是失败而非带缺陷交付）——仍然整轮重跑")
else:
    print(f"[retry] 针对 {len(order)} 条缺陷重跑：")
    for did in order:
        tail = f"（已跨 {rounds[did]} 轮）" if rounds[did] > 1 else ""
        print(f"        - {did}{tail}")
PY

  if [ -z "$PRODUCT" ] || [ "${#IMAGES[@]}" -eq 0 ] || [ "${#VIDEOS[@]}" -eq 0 ]; then
    REC_P=""; REC_I=(); REC_V=()
    while IFS=$'\t' read -r kind val; do
      [ -n "$val" ] || continue
      case "$kind" in
        product) REC_P="$val" ;;
        image) REC_I+=("$val") ;;
        video) REC_V+=("$val") ;;
      esac
    done < <(python3 - "$PREV" "$PREV/retry_product.json" <<'PY' || true
import json, os, sys
from pathlib import Path
prev, out = Path(sys.argv[1]), Path(sys.argv[2])
try:
    d = json.loads((prev / "intake" / "inputs.json").read_text(encoding="utf-8"))
except Exception:
    d = {}
p = d.get("product") or {}
if p:
    out.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    print("product\t" + str(out))
for f in (d.get("images") or []):
    s = str(f or "").strip()
    if s and (s.startswith(("http://", "https://")) or os.path.isfile(s)):
        print("image\t" + s)
for v in (d.get("videos") or []):
    s = str(v or "").strip()
    if s and (s.startswith(("http://", "https://")) or os.path.isfile(s)):
        print("video\t" + s)
PY
)
    [ -z "$PRODUCT" ] && PRODUCT="$REC_P"
    if [ "${#IMAGES[@]}" -eq 0 ] && [ "${#REC_I[@]}" -gt 0 ]; then
      IMAGES=("${REC_I[@]}")
    fi
    if [ "${#VIDEOS[@]}" -eq 0 ] && [ "${#REC_V[@]}" -gt 0 ]; then
      VIDEOS=("${REC_V[@]}")
    fi
  fi
  [ -n "$PRODUCT" ] || [ "${#IMAGES[@]}" -gt 0 ] || [ "${#VIDEOS[@]}" -gt 0 ] || { echo "[run] 上一轮没留下输入，请显式给 --product 或素材" >&2; exit 2; }
  case "$PRODUCT" in /*) ;; *) [ -n "$PRODUCT" ] && PRODUCT="$WORK_ROOT/$PRODUCT" ;; esac
  if [ "${#IMAGES[@]}" -gt 0 ]; then
    for i in "${!IMAGES[@]}"; do
      case "${IMAGES[$i]}" in http://*|https://*|/*) ;; *) IMAGES[$i]="$WORK_ROOT/${IMAGES[$i]}" ;; esac
    done
  fi
  if [ "${#VIDEOS[@]}" -gt 0 ]; then
    for i in "${!VIDEOS[@]}"; do
      case "${VIDEOS[$i]}" in http://*|https://*|/*) ;; *) VIDEOS[$i]="$WORK_ROOT/${VIDEOS[$i]}" ;; esac
    done
  fi

  if [ "$GOT_TIER" -eq 0 ] || [ "$GOT_ORIENT" -eq 0 ] || [ -z "$STORE_ANDROID$STORE_IOS" ]; then
    OPT=()
    while IFS= read -r line; do
      OPT+=("$line")
    done < <(python3 - "$PREV" <<'PY' || true
import json, sys
from pathlib import Path
prev = Path(sys.argv[1])
def j(rel):
    try:
        return json.loads((prev / rel).read_text(encoding="utf-8"))
    except Exception:
        return {}
o = (j("intake/inputs.json").get("options") or {})
st = j("intake/store.json")
print(o.get("tier") or "standard")
print(o.get("orientation") or "portrait")
print(st.get("android") or "")
print(st.get("ios") or "")
PY
)
    [ "$GOT_TIER" -eq 0 ] && TIER="${OPT[0]:-$TIER}"
    [ "$GOT_ORIENT" -eq 0 ] && ORIENTATION="${OPT[1]:-$ORIENTATION}"
    [ -z "$STORE_ANDROID" ] && STORE_ANDROID="${OPT[2]:-}"
    [ -z "$STORE_IOS" ] && STORE_IOS="${OPT[3]:-}"
  fi
  echo "[retry] 复用上一轮输入：商品=$PRODUCT　素材 ${#IMAGES[@]} 张　视频 ${#VIDEOS[@]} 条　档位=$TIER　朝向=$ORIENTATION"
fi

if [ -n "$FROM" ] && [ -n "$STAGES" ]; then
  echo "[run] 同时给了 --from 和 --stages，按 --stages" >&2
  FROM=""
fi
if [ -n "$FROM" ] || [ -n "$STAGES" ]; then
  [ -n "$RUN_ID" ] || { echo "[run] 续跑或只跑部分阶段要带已经存在的 --run-id" >&2; exit 2; }
  PREV="$RUNS_DIR/$RUN_ID"
  [ -d "$PREV" ] || PREV="$ENGINE/runs/$RUN_ID"
  if [ -n "$FROM" ] && [ ! -d "$PREV" ]; then
    echo "[run] 没有这个 run：$RUN_ID" >&2
    exit 2
  fi
  if [ -d "$PREV" ] && { [ "$GOT_PRODUCT" -eq 0 ] || [ "${#IMAGES[@]}" -eq 0 ] || [ "${#VIDEOS[@]}" -eq 0 ] || [ "$GOT_TIER" -eq 0 ] || [ "$GOT_ORIENT" -eq 0 ] || [ "$GOT_STORE" -eq 0 ]; }; then
    REC_P=""; REC_I=(); REC_V=(); REC_TIER=""; REC_ORIENT=""; REC_AND=""; REC_IOS=""
    while IFS=$'\t' read -r kind val; do
      [ -n "$val" ] || continue
      case "$kind" in
        product) REC_P="$val" ;;
        image) REC_I+=("$val") ;;
        video) REC_V+=("$val") ;;
        tier) REC_TIER="$val" ;;
        orientation) REC_ORIENT="$val" ;;
        android) REC_AND="$val" ;;
        ios) REC_IOS="$val" ;;
      esac
    done < <(python3 - "$PREV" "$PREV/resume_product.json" <<'PY' || true
import json, os, sys
from pathlib import Path
prev, out = Path(sys.argv[1]), Path(sys.argv[2])
try:
    d = json.loads((prev / "intake" / "inputs.json").read_text(encoding="utf-8"))
except Exception:
    d = {}
p = d.get("product") or {}
if p:
    out.write_text(json.dumps(p, ensure_ascii=False, indent=2), encoding="utf-8")
    print("product\t" + str(out))
for f in (d.get("images") or []):
    s = str(f or "").strip()
    if s and (s.startswith(("http://", "https://")) or os.path.isfile(s)):
        print("image\t" + s)
for v in (d.get("videos") or []):
    s = str(v or "").strip()
    if s and (s.startswith(("http://", "https://")) or os.path.isfile(s)):
        print("video\t" + s)
o = d.get("options") or {}
print("tier\t" + str(o.get("tier") or "standard"))
print("orientation\t" + str(o.get("orientation") or "portrait"))
st = d.get("store") if isinstance(d.get("store"), dict) else {}
if not st:
    try:
        st = json.loads((prev / "intake" / "store.json").read_text(encoding="utf-8"))
    except Exception:
        st = {}
print("android\t" + str(st.get("android") or ""))
print("ios\t" + str(st.get("ios") or ""))
PY
)
    [ "$GOT_PRODUCT" -eq 0 ] && PRODUCT="$REC_P"
    if [ "${#IMAGES[@]}" -eq 0 ] && [ "${#REC_I[@]}" -gt 0 ]; then
      IMAGES=("${REC_I[@]}")
    fi
    if [ "${#VIDEOS[@]}" -eq 0 ] && [ "${#REC_V[@]}" -gt 0 ]; then
      VIDEOS=("${REC_V[@]}")
    fi
    [ "$GOT_TIER" -eq 0 ] && [ -n "$REC_TIER" ] && TIER="$REC_TIER"
    [ "$GOT_ORIENT" -eq 0 ] && [ -n "$REC_ORIENT" ] && ORIENTATION="$REC_ORIENT"
    # 只补一端时保留另一端。两端都算「商店变了」会跳过恢复，没写的那一端会被空字符串盖掉。
    [ -z "$STORE_ANDROID" ] && STORE_ANDROID="$REC_AND"
    [ -z "$STORE_IOS" ] && STORE_IOS="$REC_IOS"
  fi
  [ -n "$PRODUCT" ] || [ "${#IMAGES[@]}" -gt 0 ] || [ "${#VIDEOS[@]}" -gt 0 ] || { echo "[run] 这一轮没留下输入，请显式给 --product 或素材" >&2; exit 2; }
fi
if [ -n "$FROM" ]; then
  PLAN_ARGS=(--run-dir "$PREV" --from "$FROM" --clean-stale)
  [ "$GOT_PRODUCT" -eq 1 ] && PLAN_ARGS+=(--new-product)
  [ "$GOT_MEDIA" -eq 1 ] && PLAN_ARGS+=(--media-changed)
  [ -n "$CONTENT_IMPL" ] && PLAN_ARGS+=(--content-impl "$CONTENT_IMPL")
  [ -n "$VARIANT" ] && PLAN_ARGS+=(--variant-changed)
  [ "$GOT_STORE" -eq 1 ] && PLAN_ARGS+=(--store-changed)
  STAGES="$(python3 -m forge.resume_plan "${PLAN_ARGS[@]}")" || exit $?
  echo "[run] 续跑 $RUN_ID ：$STAGES"
elif [ -n "$STAGES" ]; then
  STAGE_ARGS=(--stages "$STAGES")
  [ -d "$PREV" ] && STAGE_ARGS+=(--run-dir "$PREV" --clean-stale)
  STAGES="$(python3 -m forge.resume_plan "${STAGE_ARGS[@]}")" || exit $?
fi

if [ -z "$RUN_ID" ]; then
  if [ -n "$RETRY" ]; then
    n=2
    while [ -d "$RUNS_DIR/${RETRY}-r$n" ]; do n=$((n + 1)); done
    RUN_ID="${RETRY}-r$n"
  elif [ -n "$PRODUCT" ]; then
    RUN_ID="$(basename "$PRODUCT" .json)_$(date +%m%d_%H%M%S)"
  else
    RUN_ID="media_$(date +%m%d_%H%M%S)"
  fi
fi

# 体检放在父进程启动前做一次（后台子进程带 --no-doctor 跳过重复体检）
DOCTOR_PY="$HERE/forge_doctor.py"
[ -f "$DOCTOR_PY" ] || DOCTOR_PY="$ENGINE/scripts/forge_doctor.py"
if [ "$NO_DOCTOR" -eq 0 ] && [ -f "$DOCTOR_PY" ]; then
  if ! python3 "$DOCTOR_PY" --root "$ENGINE" --quick > "$LOGS_DIR/${RUN_ID}.doctor.log" 2>&1; then
    echo "[run] 体检有阻断项，先看 $LOGS_DIR/${RUN_ID}.doctor.log" >&2
    cat "$LOGS_DIR/${RUN_ID}.doctor.log" >&2
    exit 1
  fi
  echo "[run] 体检通过"
fi

echo "$RUN_ID" > "$RID_FILE" 2>/dev/null || true

if [ "$BG" -eq 1 ]; then
  FILTERED=()
  SKIP_NEXT=0
  for a in "${ORIG_ARGS[@]}"; do
    if [ "$SKIP_NEXT" -eq 1 ]; then SKIP_NEXT=0; continue; fi
    case "$a" in
      --bg) continue ;;
      --run-id) SKIP_NEXT=1; continue ;;
      --run-id=*) continue ;;
    esac
    FILTERED+=("$a")
  done
  FILTERED+=(--run-id "$RUN_ID" --no-doctor)
  FORGE_WORKDIR="$WORK_ROOT" python3 - "$START_PWD" "${BASH_SOURCE[0]}" "$LOGS_DIR/${RUN_ID}.log" "${FILTERED[@]}" <<'PY'
import subprocess, sys
cwd, script, log_path, *args = sys.argv[1:]
with open(log_path, "wb") as lf:
    subprocess.Popen(["bash", script, *args], cwd=cwd, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
PY
  echo "[run] 已后台启动 run-id=$RUN_ID"
  echo "  结果： python3 \"$HERE/read_result.py\" \"$RUN_ID\""
  echo "  报告： python3 \"$HERE/creative_report.py\" \"$RUN_ID\""
  echo "  日志： $LOGS_DIR/${RUN_ID}.log"
  exit 0
fi

# 若是全新运行（未指定 --from / --stages 续跑）且同名目录已存在，先清空旧目录，防止 usage.jsonl 与 verify/v* 被跨次累加或覆盖
if [ -z "$FROM" ] && [ -z "$STAGES" ] && [ -n "$RUN_ID" ] && [ -d "$RUNS_DIR/$RUN_ID" ]; then
  echo "[run] 清理已存在的同名旧目录以保证全新运行计时与产物纯净：$RUNS_DIR/$RUN_ID"
  rm -rf "$RUNS_DIR/$RUN_ID"
fi

ARGS=(--run-id "$RUN_ID" --runs-root "$RUNS_DIR")
[ -n "$PRODUCT" ] && ARGS+=(--product "$PRODUCT")
if [ "${#IMAGES[@]}" -gt 0 ]; then
  for f in "${IMAGES[@]}"; do ARGS+=(--images "$f"); done
fi
if [ "${#VIDEOS[@]}" -gt 0 ]; then
  for f in "${VIDEOS[@]}"; do ARGS+=(--video "$f"); done
fi
ARGS+=(--tier "$TIER" --orientation "$ORIENTATION")
if [ -n "$CONTENT_IMPL" ]; then
  case "$CONTENT_IMPL" in
    auto|skin|arcade|synth|interactive) ARGS+=(--content-impl "$CONTENT_IMPL") ;;
    *) echo "[run] --content-impl 只能是 auto|skin|arcade|synth|interactive，收到：$CONTENT_IMPL" >&2; exit 2 ;;
  esac
fi
[ -n "$STORE_ANDROID" ] && ARGS+=(--store-android "$STORE_ANDROID")
[ -n "$STORE_IOS" ] && ARGS+=(--store-ios "$STORE_IOS")
[ -n "$STAGES" ] && ARGS+=(--stages "$STAGES")
ARGS+=(--verify-impl full)
[ "$NO_BROWSER" -eq 0 ] && ARGS+=(--browser)

echo "[run] 引擎：$ENGINE"
echo "[run] 产物目录：$RUNS_DIR/$RUN_ID"
echo "[run] run-id：$RUN_ID（上限 ${TIMEOUT}s）"

export PYTHONDONTWRITEBYTECODE=1
export PYTHONUNBUFFERED=1
[ -n "$VARIANT" ] && export FORGE_VARIANT="$VARIANT"
if [ "$CLEAN" -eq 1 ]; then
  find core forge strategies qa mcp scripts -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
fi

FORGE_VLM_MIN_INTERVAL=3 python3 - "$TIMEOUT" "${ARGS[@]}" <<'PY' &
import subprocess, sys
timeout_s = int(sys.argv[1])
cmd = [sys.executable, "-m", "forge", "run", *sys.argv[2:]]
try:
    r = subprocess.run(cmd, timeout=timeout_s)
    sys.exit(r.returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
PY
RUN_PID=$!
trap 'echo ""; echo "[run] 收到中断：正在结束引擎进程…"; kill -TERM "$RUN_PID" 2>/dev/null || true; sleep 1; kill -9 "$RUN_PID" 2>/dev/null || true; echo "[run] 已中断。残留产物：$RUNS_DIR/$RUN_ID"; exit 130' INT TERM
wait "$RUN_PID"
RUN_RC=$?
trap - INT TERM
echo "[run] 完成：$RUNS_DIR/$RUN_ID/deliver/playable.html"
if [ "$RUN_RC" -eq 124 ]; then
  echo "[run] ⚠ 超时（${TIMEOUT}s）被中断：$RUNS_DIR/$RUN_ID 里是半成品，不是交付物"
elif [ "$RUN_RC" -ne 0 ]; then
  echo "[run] ⚠ 引擎退出码 $RUN_RC"
fi
if [ -z "$STORE_ANDROID" ] && [ -z "$STORE_IOS" ]; then
  echo "[run] 提醒：本次没给落地页。结束页仍有按钮，点击不会打开商店。"
  echo "      要跳转就补 --store-android 或 --store-ios 后从出包续跑：bash \"$HERE/run.sh\" --run-id $RUN_ID --from build --store-android <链接>"
fi
echo "[run] 判定：python3 \"$HERE/read_result.py\" \"$RUN_ID\""

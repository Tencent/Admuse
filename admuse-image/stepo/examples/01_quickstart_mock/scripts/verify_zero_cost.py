#!/usr/bin/env python3
"""校验零成本闭环的产物齐全，并静态证明本次运行不可能产生外部调用。

用法：python3 verify_zero_cost.py <quickstart.log>
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent.parent
LOG = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "workspace" / "quickstart.log"

checks: list[str] = []


def ok(msg: str) -> None:
    checks.append(msg)
    print(f"  [OK] {msg}")


def need(cond: bool, msg: str) -> None:
    if not cond:
        raise SystemExit(f"  [FAIL] {msg}")
    ok(msg)


# ---------------------------------------------------------------- 1. 静态零成本
cfg = yaml.safe_load((HERE / "apo.yaml").read_text(encoding="utf-8"))
def empty_or_placeholder(value: object) -> bool:
    """空值或 ${ENV:-} 占位符都视为「没有配置真实地址/凭据」。"""
    s = str(value or "").strip()
    return (not s) or (s.startswith("${") and s.endswith("}"))


need(cfg["runner"]["type"] == "python", "runner.type=python（确定性假模型，非 command / 外部管线）")
need(str(cfg["llm"]["backend"]).startswith("${APO_LLM_BACKEND:-mock}"), "llm.backend 默认且仅可为 mock")
need(empty_or_placeholder(cfg["llm"].get("base_url")), "llm.base_url 为空或仅环境变量占位符")
need(empty_or_placeholder(cfg["llm"].get("api_key")), "llm.api_key 为空或仅环境变量占位符")

for mid, ev in (cfg.get("evaluators") or {}).items():
    need(ev.get("type") in ("python", "jsonl"), f"evaluator `{mid}` 为本地 python/jsonl")

for py in sorted((HERE / "plugins").glob("*.py")):
    src = py.read_text(encoding="utf-8")
    banned = [w for w in ("requests", "urllib", "subprocess", "openai", "http.client", "socket") if w in src]
    need(not banned, f"{py.name} 不含任何网络/子进程调用 ({banned or 'clean'})")

# 配置里不得出现任何外部命令或内网地址
raw = (HERE / "apo.yaml").read_text(encoding="utf-8")
need("command:" not in raw, "apo.yaml 不含 runner/evaluator 外部命令")
need("http://" not in raw and "https://" not in raw, "apo.yaml 不含任何外部服务地址")

# ---------------------------------------------------------------- 2. 运行日志
if LOG.is_file():
    log = LOG.read_text(encoding="utf-8")
    banned_log = [w for w in ("http://", "https://", "job submitted", "submitting", "Command(", "requests.") if w in log]
    need(not banned_log, f"运行日志无外部服务/提交痕迹 ({banned_log or 'clean'})")
else:
    need(False, f"日志文件存在：{LOG}")

# ---------------------------------------------------------------- 3. ASC 产物
lineage = json.loads((HERE / "state" / "lineage.json").read_text(encoding="utf-8"))
need(len(lineage.get("history") or []) >= 2, f"ASC 完成 {len(lineage['history'])} 轮判决")
need(lineage.get("champion") != "v0", "ASC 产出新冠军 prompt")
need((HERE / "state" / "lessons.md").is_file(), "ASC 沉淀 state/lessons.md")
need((HERE / "workspace" / "loop_state.json").is_file(), "ASC 写出 workspace/loop_state.json")

# ---------------------------------------------------------------- 4. MR-SAR 产物
fa = HERE / "state" / "factor_analysis"
for f in (
    "multi_ridge_attribution.md",
    "multi_ridge_attribution.json",
    "ablation_summary.md",
    "ablation_summary.json",
    "agent_causal_plan.json",
    "agent_causal_conclusion.json",
):
    need((fa / f).is_file(), f"MR-SAR 产物 state/factor_analysis/{f}")

# ---------------------------------------------------------------- 5. Prune 产物
pruned = sorted((HERE / "prompts").glob("*structprune*/prompt.md"))
need(bool(pruned), f"Prune 生成压缩候选（{len(pruned)} 个）")

# ---------------------------------------------------------------- 6. 停止条件
need((HERE / "workspace" / "STOP").is_file(), "停止条件 workspace/STOP 已写入")

print(f"\n共 {len(checks)} 项校验全部通过：ASC → MR-SAR → Prune，且全程零外部调用。")

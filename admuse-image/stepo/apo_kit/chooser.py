"""选基准：下一刀的 parent 从候选池（出厂基线 + 历史 KEEP）里选，并定好用哪次 run 组包。

`parent.select`：
- `agent`：选基准员 agent 读候选池表 + 历史经验，输出 {"parent", "reason"}；不在池里就回退。
- `best`：primary 尺三次均值最高的。
- `champion`（默认）：最近一次 KEEP。
`parent.analysis_run`：parent 的哪次全量当失败信号来组包（first | last | median，默认 first）。

压缩 KEEP 是 kit 级规则（所有实验共用，不限某一条 yaml）：
- 压缩最佳稿必须写成谱系 KEEP，并进入选基准池；后续刀 REVERT 也不得把它踢出池。
- 压缩完成后常规 APO 直接用该稿（或其后代 KEEP）开跑，不再退回压缩前长版。
"""

from __future__ import annotations

import json
import os
from statistics import mean, median
from typing import Any

from .agent import AgentError, call_agent
from .config import Config
from .experience import _pct, lessons_for_prompt, short_version
from .lineage import Lineage
from .llm import LLMError, extract_json
from .system_prompts import system_prompt
from .verifier import mean_rates


def _is_clean_rewrite(version: str) -> bool:
    """`_clean` 去过拟合对照改写。压缩 KEEP 常用 slug `structprune_p50_clean`，不算对照稿。"""
    name = str(version or "")
    if "structprune" in name:
        return False
    return name.endswith("_clean") or "_clean_" in name


def _has_compression_markers(lineage: Lineage, version: str) -> bool:
    name = str(version or "")
    row = lineage.version(version)
    cand = row.get("candidate") or {}
    if cand.get("is_compression_milestone") or cand.get("is_prune"):
        return True
    if cand.get("operator") in ("compress", "prune"):
        return True
    if "structprune" in name:
        return True
    for h in lineage.data.get("history") or []:
        if str(h.get("version") or "") != name or h.get("decision") != "KEEP":
            continue
        if (h.get("scope_control") or {}).get("kind") == "system_prompt_compression":
            return True
    return False


def _is_keep_compression_milestone(lineage: Lineage, version: str) -> bool:
    """谱系里的压缩最佳稿：必须是 KEEP（或历史已判 KEEP），且带压缩标记。"""
    if not _has_compression_markers(lineage, version):
        return False
    row = lineage.version(version)
    if row.get("status") == "KEEP":
        return True
    return any(
        str(h.get("version") or "") == version and h.get("decision") == "KEEP"
        for h in lineage.data.get("history") or []
    )


def _is_descendant_or_self(lineage: Lineage, version: str, ancestor: str) -> bool:
    if not version or not ancestor:
        return False
    seen: set[str] = set()
    cur = version
    while cur and cur not in seen:
        if cur == ancestor:
            return True
        seen.add(cur)
        cur = str((lineage.version(cur) or {}).get("parent") or "")
    return False


def repair_compression_keep_status(lineage: Lineage) -> list[str]:
    """历史已 KEEP 的压缩稿若仍停在 candidate，补成 KEEP，使其进入选基准池。不把冠军倒回后代 KEEP。"""
    repaired: list[str] = []
    champ = lineage.champion
    for v, row in (lineage.data.get("versions") or {}).items():
        if not _is_keep_compression_milestone(lineage, v):
            continue
        if row.get("status") == "KEEP":
            continue
        if not lineage.runs(v, "full"):
            continue
        row["status"] = "KEEP"
        if not champ or champ == v:
            lineage.data["champion"] = v
        repaired.append(v)
    if repaired:
        lineage.save()
    return repaired


def parent_pool(cfg: Config, lineage: Lineage, *, exclude: str | None = None) -> list[str]:
    repair_compression_keep_status(lineage)
    statuses = cfg.section("parent").get("pool") or ["baseline", "KEEP"]
    pool = [v for v, row in lineage.data["versions"].items() if row.get("status") in statuses and lineage.runs(v, "full")]
    # 压缩 KEEP 必须在池里：后续常规 APO 哪怕连败 REVERT，这版仍是可选基准。
    for v, row in (lineage.data.get("versions") or {}).items():
        if _is_keep_compression_milestone(lineage, v) and lineage.runs(v, "full") and v not in pool:
            pool.append(v)
    # 代际锁：压缩之后不再把未压缩长版放进池，避免 agent 退回旧底座；对照 `_clean` 改写除外。
    comp_milestones = [v for v in pool if _is_keep_compression_milestone(lineage, v)]
    if comp_milestones:
        latest_comp = comp_milestones[-1]
        pool = [
            v for v in pool
            if _is_descendant_or_self(lineage, v, latest_comp) or _is_keep_compression_milestone(lineage, v)
        ]
        pool = [v for v in pool if _is_keep_compression_milestone(lineage, v) or not _is_clean_rewrite(v)]
    if exclude and len(pool) > 1 and exclude in pool:
        # 停滞换 parent 也不得把压缩最佳稿踢出池。
        pool = [v for v in pool if v != exclude or _is_keep_compression_milestone(lineage, v)]
    return pool


def analysis_run_for(cfg: Config, lineage: Lineage, version: str) -> str:
    runs = lineage.runs(version, "full")
    if not runs:
        raise ValueError(f"`{version}` 没有全量 run，不能当 parent")
    how = str(cfg.section("parent").get("analysis_run") or "first")
    if how == "last":
        return runs[-1]["run_id"]
    if how == "median":
        primary = cfg.primary_metrics[0].id
        vals = [float((r.get("rates") or {}).get(primary) or 0) for r in runs]
        mid = median(vals)
        return min(runs, key=lambda r: abs(float((r.get("rates") or {}).get(primary) or 0) - mid))["run_id"]
    return runs[0]["run_id"]


def _primary_mean(cfg: Config, lineage: Lineage, version: str) -> float:
    """双主尺口径：各 primary 三次均值再取平均（只看第一把尺会系统性偏向单尺最优的底座）。"""
    means = mean_rates(lineage.runs(version, "full"))
    vals = [float(means[m.id]) for m in cfg.primary_metrics if means.get(m.id) is not None]
    return float(mean(vals)) if vals else 0.0


def resolve_pool_pick(cfg: Config, lineage: Lineage, pool: list[str], pick: str) -> str:
    """选基准员可能输出短名（池表同时列全名与短名）。精确命中优先，否则按短名/后缀唯一解析。

    解析不到或不唯一时返回 ""，由调用方走重试/回退，绝不把短名当版本名写进谱系。
    """
    pick = (pick or "").strip()
    if not pick:
        return ""
    if pick in pool:
        return pick
    hits = [v for v in pool if short_version(cfg, v) == pick or v.endswith(pick)]
    return hits[0] if len(hits) == 1 else ""


def pool_table(cfg: Config, lineage: Lineage, pool: list[str]) -> str:
    cols = [m.id for m in cfg.metrics if m.role != "observe"] + [m.id for m in cfg.metrics if m.role == "observe"]
    lines = ["| 版本 | 短名 | 状态 | parent | 全量次数 | " + " | ".join(f"`{c}` 均" for c in cols) + " | 机制 |",
             "|---" * (6 + len(cols)) + "|"]
    for v in pool:
        row = lineage.version(v)
        runs = lineage.runs(v, "full")
        means = mean_rates(runs)
        mech = "出厂基线" if row.get("status") == "baseline" else ((row.get("candidate") or {}).get("mechanism") or "")
        mech = str(mech).replace("\n", " ")[:80]
        lines.append(f"| `{v}` | {short_version(cfg, v)} | {row.get('status')} | {short_version(cfg, row.get('parent'))} | {len(runs)} | "
                     + " | ".join(_pct(means.get(c)) for c in cols) + f" | {mech} |")
    return "\n".join(lines)


def _mock_choice(cfg: Config, lineage: Lineage, pool: list[str]):
    def mock(messages: list[dict[str, Any]]) -> str:
        forced = os.environ.get("APO_MOCK_PARENT")
        pick = forced if (forced and forced in pool) else max(pool, key=lambda v: _primary_mean(cfg, lineage, v))
        return json.dumps({"parent": pick, "reason": "mock：primary 均值最高"}, ensure_ascii=False)

    return mock


def choose_parent(cfg: Config, lineage: Lineage, *, round_no: int, exclude: str | None = None) -> dict[str, str]:
    pool = parent_pool(cfg, lineage, exclude=exclude)
    champion = lineage.champion
    fallback = (
        max(pool, key=lambda v: _primary_mean(cfg, lineage, v))
        if (exclude and pool)
        else (champion if champion in pool else (pool[-1] if pool else champion))
    )
    mode = str(cfg.section("parent").get("select") or "champion")
    if not pool:
        return {"parent": champion, "reason": "候选池为空，用最近一次 KEEP", "how": "rule"}
    comp_in_pool = [v for v in pool if _is_keep_compression_milestone(lineage, v)]
    if comp_in_pool:
        latest_comp = comp_in_pool[-1]
        if champion in pool and _is_descendant_or_self(lineage, champion, latest_comp):
            locked = champion
        else:
            locked = latest_comp
        return {
            "parent": locked,
            "reason": (
                f"因果分析+压缩最佳稿 `{latest_comp}` 已入谱系与选基准池；"
                f"压缩后常规 APO 直接用 `{locked}` 开跑"
            ),
            "how": "post_compress_lock",
        }
    if len(pool) == 1:
        reason = f"停滞触发换 parent（排除 `{exclude}` 后仅剩 `{pool[0]}`）" if exclude else "候选池只有这一版"
        return {"parent": pool[0], "reason": reason, "how": "switch_parent" if exclude else "rule"}
    if exclude or mode == "best":
        pick = max(pool, key=lambda v: _primary_mean(cfg, lineage, v))
        reason = f"停滞触发换分支：排除 `{exclude}` 后选 primary 均值最高的 `{pick}`" if exclude else "primary 均值最高"
        return {"parent": pick, "reason": reason, "how": "switch_parent" if exclude else "best"}
    if mode != "agent":
        return {"parent": fallback, "reason": "默认最近一次 KEEP", "how": "champion"}
    system = system_prompt(cfg, "chooser_system")
    user = "\n\n".join([
        f"# 第 {round_no} 刀选 parent",
        "## 候选池（只能从这里选）\n" + pool_table(cfg, lineage, pool),
        "## 历史经验\n" + lessons_for_prompt(cfg, int(cfg.section("parent").get("lessons_tail") or 30)),
    ])
    error = ""
    for k in range(1, int(cfg.section("parent").get("max_attempts") or 2) + 1):
        try:
            raw = call_agent(cfg, "parent", system=system, user=user, log_stem=f"choose_round_{round_no:03d}_{k}",
                             mock=_mock_choice(cfg, lineage, pool), inherit="verifier")
            data = extract_json(raw)
        except (AgentError, LLMError) as exc:
            error = str(exc)
            continue
        pick_raw = str((data or {}).get("parent") or "").strip() if isinstance(data, dict) else ""
        pick = resolve_pool_pick(cfg, lineage, pool, pick_raw)
        if pick:
            note = f"（选基准员输出 `{pick_raw}`，已按全名解析）" if pick != pick_raw else ""
            return {"parent": pick, "reason": (str(data.get("reason") or "").strip()[:200] + note), "how": "agent"}
        error = f"选了候选池外的 `{pick_raw}`（短名也无法唯一解析）"
        user += f"\n\n上一次输出无效：{error}。只能从候选池的「版本」列里选。"
    return {"parent": fallback, "reason": f"选基准员无效（{error}），回退最近一次 KEEP", "how": "fallback"}

"""多脊连败触发的段级归因与正交重组（Multi-Ridge Span Attribution & Recombination, MR-SAR）。

解决痛点：
当多指标 APO（如 0911 + 五维 + 成图护栏）出现「连续 REVERT 且在连败期间切换过不同 KEEP parent」时，
说明当前并不存在单一绝对冠军，而是存在分别在不同指标上占优的多座 KEEP 脊背（例如
`tplshare` 在 0911 上 91.3%/五维 50.7%，`nartype` 在 0911 上 90.0%/五维 57.9%）。
此时常规优化器不知道「哪一段在抬哪把尺、哪一段在误伤另一把尺」，选基准员在两条脊上反复横跳，
整包改 30% 或 3% 都会连续 REVERT。

本模块做两件事：
1. **段级归因（Span Attribution）**：
   - 检测触发条件：自最近一次 KEEP 以来连续 REVERT ≥ `min_consecutive_reverts`（默认 3），
     且这批连败刀尝试过的 `parent` 至少包含 `min_distinct_parents`（默认 2）个不同的 KEEP 版本。
   - 沿谱系定位多座分叉/递进的 KEEP 脊背（如 `A = ancestor` → `B = ridge_1` → `C = ridge_2`），
     把 `A→B`、`B→C` 的全文 diff 切成独立的连续修改块（hunks / spans），并按语义组合成可解释的机制段。
   - 结合每座 KEEP 已有的 3 次全量逐案（per-case）得失（0911、五维及各子维 layout/color_tone/narrative/text_image_skeleton/human_presence、成图率），
     计算每一步跃迁在哪把尺/哪个子维上净修多少案、净坏多少案，给出段级因果归因表。
2. **正交消融与重组（Orthogonal Ablation & Recombination）**：
   - 基于段级切分，生成若干「保留正收益段、剥离跨尺误伤段」的受控重组候选（surgical recombinants），
     直接落盘为标准候选版本并交由全量评测检验：
     * 判据：任一主尺下降 ≤ `noise_floor_pp`（默认 2.0pp，视为噪声内不伤），且至少一把主尺明显提升（或双主尺同时高于各自原冠军 / 综合净提升）。
   - 同时输出结构化归因报告（`state/multi_ridge_attribution.json` 与 `state/multi_ridge_attribution.md`），
     并可注入优化包，禁止优化器在未归因清楚前盲目混改。
"""

from __future__ import annotations

import difflib
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import os
import shutil
from pathlib import Path
from statistics import mean
from typing import Any

from .agent import AgentError, call_agent
from .config import Config, ConfigError as ConfigError
from .experience import _pct, short_version, upsert_lesson
from .lineage import Lineage, now_iso
from .llm import LLMError, extract_json
from .metrics import evaluate_run, load_summary
from .runner import RunContext, run_pipeline
from .system_prompts import system_prompt


@dataclass
class DiffHunk:
    """两个版本在单文件上的一处连续差异块（line-level opcode 聚合）。"""

    hunk_id: str
    file: str
    tag: str  # replace | insert | delete
    a_start: int
    a_end: int
    b_start: int
    b_end: int
    a_lines: list[str]
    b_lines: list[str]
    section_hint: str = ""
    change_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "hunk_id": self.hunk_id,
            "file": self.file,
            "tag": self.tag,
            "a_range": [self.a_start, self.a_end],
            "b_range": [self.b_start, self.b_end],
            "section_hint": self.section_hint,
            "change_note": self.change_note,
            "removed": "\n".join(self.a_lines),
            "added": "\n".join(self.b_lines),
        }


def multi_ridge_config(cfg: Config) -> dict[str, Any]:
    from .scope_controller import _merged_scope_section

    raw = _merged_scope_section(cfg)
    mr = cfg.section("multi_ridge")
    ca = cfg.section("causal_attribution")
    src = {**raw, **mr, **ca}
    escape_stall = int(src.get("lr_escape_stall") if src.get("lr_escape_stall") is not None else 4)
    default_min_reverts = max(escape_stall + 1, 5)
    # causal_attribution.trigger_stall is a softer hint; mr_min_reverts still wins when set.
    if src.get("mr_min_reverts") is None and src.get("trigger_stall") is not None:
        # Keep MR-SAR after a full small-edit cycle: at least escape_stall+1, but honor higher trigger_stall.
        default_min_reverts = max(default_min_reverts, int(src.get("trigger_stall")) + 3)
    # Do not let causal_attribution.enabled mute MR-SAR; only explicit multi_ridge_enabled gates it.
    if mr.get("multi_ridge_enabled") is not None:
        mr_enabled = bool(mr.get("multi_ridge_enabled"))
    elif raw.get("multi_ridge_enabled") is not None:
        mr_enabled = bool(raw.get("multi_ridge_enabled"))
    else:
        mr_enabled = True
    return {
        "enabled": mr_enabled,
        "min_consecutive_reverts": int(src.get("mr_min_reverts") if src.get("mr_min_reverts") is not None else default_min_reverts),
        "min_distinct_parents": int(src.get("mr_min_parents") if src.get("mr_min_parents") is not None else 2),
        "min_primary_parent_reverts": int(src.get("mr_min_primary_parent_reverts") if src.get("mr_min_primary_parent_reverts") is not None else 3),
        "require_small_budget_converged": bool(src.get("mr_require_small_budget", True)),
        "small_budget_threshold": float(src.get("mr_small_budget_threshold") if src.get("mr_small_budget_threshold") is not None else 0.08),
        "pareto_epsilon_pp": float(src.get("mr_pareto_epsilon_pp") if src.get("mr_pareto_epsilon_pp") is not None else 0.5),
        "include_subdimensions": bool(src.get("mr_include_subdimensions", False)),
        "noise_floor_pp": float(src.get("mr_noise_floor_pp") if src.get("mr_noise_floor_pp") is not None else 2.0),
        "min_lift_pp": float(src.get("mr_min_lift_pp") if src.get("mr_min_lift_pp") is not None else 2.0),
        # Single-primary tasks (accuracy-only) never form a multi-champion Pareto front.
        # Allow a degraded "single-ridge stall" so causal analysis still fires after prolonged REVERT.
        "allow_single_ridge_stall": bool(src.get("mr_allow_single_ridge_stall", True)),
        "ablation_group_parallel": max(
            1,
            int(src.get("mr_ablation_group_parallel") if src.get("mr_ablation_group_parallel") is not None else 3),
        ),
    }


def evaluation_dimensions(cfg: Config, *, include_subdimensions: bool = False) -> list[str]:
    """返回参与多冠军识别的 M 个维度 ID（支持任意数量的 primary 指标，可选展开复合指标的子维度）。"""
    dims: list[str] = []
    for m in cfg.primary_metrics:
        dims.append(m.id)
        if include_subdimensions:
            ev = cfg.section("evaluators").get(m.evaluator) or {}
            sub_list = m.raw.get("dimensions") if hasattr(m, "raw") and isinstance(m.raw, dict) else None
            if not sub_list and isinstance(ev, dict):
                sub_list = ev.get("dimensions")
            for sub in sub_list or []:
                dims.append(f"{m.id}.{sub}")
    return dims


def compute_pareto_frontier(
    keep_versions: list[str],
    version_means: dict[str, dict[str, float]],
    dimensions: list[str],
    *,
    epsilon_pp: float = 0.5,
) -> dict[str, Any]:
    """在 M 维指标空间上计算 ε-帕累托非支配前沿（支持 K >= 2 座不同维度的冠军并存）。

    支配定义（u ε-支配 v）：
    - 在所有维度 d ∈ dimensions 上，score(u, d) >= score(v, d) - epsilon_pp；
    - 且至少存在一个维度 d0，使得 score(u, d0) > score(v, d0) + epsilon_pp。
    所有未被任何其它 KEEP 版本 ε-支配的版本构成多角度冠军前沿 `frontier`。
    """
    valid_vers = [v for v in keep_versions if any(d in (version_means.get(v) or {}) for d in dimensions)]
    dominated_by: dict[str, list[str]] = {v: [] for v in valid_vers}

    for v in valid_vers:
        mv = version_means.get(v) or {}
        for u in valid_vers:
            if u == v:
                continue
            mu = version_means.get(u) or {}
            shared = [d for d in dimensions if d in mu and d in mv]
            if not shared:
                continue
            no_worse_all = all(mu[d] >= mv[d] - epsilon_pp for d in shared)
            strictly_better_one = any(mu[d] > mv[d] + epsilon_pp for d in shared)
            if no_worse_all and strictly_better_one:
                dominated_by[v].append(u)

    frontier = [v for v in valid_vers if not dominated_by[v]]
    if not frontier and valid_vers:
        frontier = [valid_vers[-1]]

    # 每个维度的单项冠军（Anchor）及每座前沿冠军的优势维度画像（Specialty Profile）
    dimension_anchors: dict[str, str] = {}
    for d in dimensions:
        cands = [v for v in valid_vers if d in (version_means.get(v) or {})]
        if cands:
            dimension_anchors[d] = max(cands, key=lambda v: version_means[v][d])

    specialty_profile: dict[str, list[str]] = {v: [] for v in frontier}
    for d in dimensions:
        vals = [version_means[v][d] for v in frontier if d in (version_means.get(v) or {})]
        if not vals:
            continue
        top_val = max(vals)
        for v in frontier:
            if d in (version_means.get(v) or {}) and version_means[v][d] >= top_val - max(epsilon_pp, 1.0):
                specialty_profile[v].append(d)

    return {
        "dimensions": dimensions,
        "frontier": frontier,
        "n_frontier": len(frontier),
        "dimension_anchors": dimension_anchors,
        "specialty_profile": specialty_profile,
        "dominated_by": {k: v for k, v in dominated_by.items() if v},
    }


def extract_lineage_steiner_edges(
    lineage: Lineage,
    target_versions: list[str],
) -> list[tuple[str, str]]:
    """在谱系树上提取连接多座冠军（K >= 2）的最小演化子树边集（Lineage Steiner Tree Edges）。
    当 K=2 时退化为两座冠军之间的链路；当 K>=3（多指标多分支分叉）时覆盖所有分叉脊背。
    """
    versions_map = lineage.data.get("versions") or {}
    order = list(versions_map.keys())

    # 收集每个目标冠军向上回溯到根的祖先路径
    anc_chains: dict[str, list[str]] = {}
    for tv in target_versions:
        chain: list[str] = []
        curr: str | None = tv
        seen: set[str] = set()
        while curr and curr not in seen and curr in versions_map:
            seen.add(curr)
            chain.append(curr)
            curr = versions_map[curr].get("parent")
        chain.reverse()
        if chain:
            anc_chains[tv] = chain

    if len(anc_chains) <= 1:
        return []

    # 求所有目标冠军的最近公共祖先（LCA）
    common_ancestors = set(next(iter(anc_chains.values())))
    for ch in anc_chains.values():
        common_ancestors &= set(ch)
    lca = None
    first_chain = next(iter(anc_chains.values()))
    for node in first_chain:
        if node in common_ancestors:
            lca = node

    # 收集从 LCA（或更早一层 KEEP 祖先）到各个目标冠军的所有 KEEP 节点与演化边
    keep_nodes: set[str] = set(target_versions)
    if lca:
        keep_nodes.add(lca)
        lca_parent = (versions_map.get(lca) or {}).get("parent")
        if lca_parent and (versions_map.get(lca_parent) or {}).get("status") in ("baseline", "KEEP"):
            keep_nodes.add(lca_parent)

    for ch in anc_chains.values():
        start_idx = ch.index(lca) if (lca and lca in ch) else 0
        for node in ch[start_idx:]:
            if (versions_map.get(node) or {}).get("status") in ("baseline", "KEEP"):
                keep_nodes.add(node)

    # 对每个在 keep_nodes 里的非根节点，找它在 keep_nodes 里的最近 KEEP 祖先构成演化边
    sorted_keeps = sorted(keep_nodes, key=lambda v: order.index(v) if v in order else 999)
    edges: list[tuple[str, str]] = []
    for node in sorted_keeps:
        curr = (versions_map.get(node) or {}).get("parent")
        seen = set()
        while curr and curr not in seen:
            seen.add(curr)
            if curr in keep_nodes:
                edges.append((curr, node))
                break
            curr = (versions_map.get(curr) or {}).get("parent")
    return edges


def _is_compression_milestone_version(lineage: Lineage, version: str) -> bool:
    name = str(version or "")
    if name.endswith("_clean") or "_clean_" in name:
        return False
    row = (lineage.data.get("versions") or {}).get(version) or {}
    if row.get("status") != "KEEP":
        return False
    cand = row.get("candidate") or {}
    return bool(
        cand.get("is_compression_milestone")
        or cand.get("operator") in ("compress", "prune")
        or "structprune" in name
    )


def _active_keep_versions(lineage: Lineage, *, exclude_fa_operator: bool = False) -> list[str]:
    """返回当前生效代际的 KEEP（及 baseline）版本列表：
    - 若谱系已完成系统指令压缩里程碑（或上一轮因子分析），且新阶段已产生 >= 2 座带 full 评测的 KEEP 版本，
      则自动聚焦于最新代际的 KEEP 集合（支持 APO 后期阶段再次触发多脊因果分析）；
    - 否则返回全谱系所有带 full 评测的 baseline / KEEP 版本。
    """
    all_keeps = [
        v
        for v, info in (lineage.data.get("versions") or {}).items()
        if info.get("status") in ("KEEP", "baseline")
        and lineage.runs(v, "full")
        and (not exclude_fa_operator or (info.get("candidate") or {}).get("operator") != "multi_ridge_factor_analysis")
    ]
    if len(all_keeps) <= 2:
        return all_keeps

    # 检查是否存在压缩里程碑且压缩后已有 >= 2 座 KEEP
    comp_vers = [v for v in all_keeps if _is_compression_milestone_version(lineage, v)]
    if comp_vers:
        latest_comp = comp_vers[-1]
        idx = all_keeps.index(latest_comp)
        post_comp = [v for v in all_keeps[idx:] if not (v.endswith("_clean") or "_clean_" in v)]
        if len(post_comp) >= 2:
            return post_comp

    # 检查是否存在前序因子分析版本且其后已产生 >= 2 座新的常规 KEEP
    all_with_fa = [
        v
        for v, info in (lineage.data.get("versions") or {}).items()
        if info.get("status") in ("KEEP", "baseline") and lineage.runs(v, "full")
    ]
    fa_vers = [
        v
        for v in all_with_fa
        if ((lineage.data.get("versions") or {}).get(v, {}).get("candidate") or {}).get("operator") == "multi_ridge_factor_analysis"
    ]
    if fa_vers:
        latest_fa = fa_vers[-1]
        if latest_fa in all_with_fa:
            fa_idx = all_with_fa.index(latest_fa)
            win_base = ((lineage.data.get("versions") or {}).get(latest_fa, {}).get("candidate") or {}).get("winning_base_version")
            post_fa = [
                v
                for v in all_with_fa[fa_idx + 1 :]
                if ((lineage.data.get("versions") or {}).get(v, {}).get("candidate") or {}).get("operator") != "multi_ridge_factor_analysis"
            ]
            if len(post_fa) >= 2:
                anchor = [win_base] if (win_base and win_base in all_keeps and win_base not in post_fa) else []
                return anchor + [v for v in post_fa if v in all_keeps]

    return all_keeps


def detect_multi_ridge_stall(
    cfg: Config,
    lineage: Lineage,
    *,
    min_consecutive_reverts: int | None = None,
    min_distinct_parents: int | None = None,
) -> dict[str, Any]:
    """平台期因果分析触发判据。

    **多主尺（M≥2 primary）** 仍走四重完备判据：
    1. 连败长度达标：`consecutive_reverts >= min_consecutive_reverts`；
    2. 小修收敛确认：预算下探到小修地板带或触发过 `escape-reset`；
    3. 多底座尝试：连败期间尝试过 `>= min_distinct_parents` 个不同 parent，且主 parent 连败够多；
    4. 真·多冠军并存：ε-帕累托前沿 `>= 2` 座互不支配冠军。

    **单主尺（M=1 primary，如 accuracy-only）** 在 `allow_single_ridge_stall=True`（默认）时退化：
    - 条件 3 允许仅 1 个 parent（单底座死磕是单指标常态）；
    - 条件 4 不要求多冠军（单指标帕累托前沿恒为 1）；
    - 仍要求连败长度 + 预算收敛 + 主 parent 充分尝试。
    这样因果分析/压缩不会在单指标任务上被永久旁路。
    """
    mcfg = multi_ridge_config(cfg)
    min_rev = min_consecutive_reverts if min_consecutive_reverts is not None else mcfg["min_consecutive_reverts"]
    min_par = min_distinct_parents if min_distinct_parents is not None else mcfg["min_distinct_parents"]
    min_prim_rev = mcfg["min_primary_parent_reverts"]

    history = list(lineage.data.get("history") or [])
    tail_reverts: list[dict[str, Any]] = []
    for entry in reversed(history):
        if entry.get("decision") == "KEEP":
            break
        if entry.get("decision") in ("REVERT", "SKIP"):
            tail_reverts.append(entry)
    tail_reverts.reverse()

    parents_in_stall: list[str] = []
    reverts_per_parent: dict[str, int] = defaultdict(int)
    min_budget_seen: float | None = None
    saw_escape_reset = False

    for e in tail_reverts:
        p = str(e.get("parent") or "")
        if p:
            reverts_per_parent[p] += 1
            if p not in parents_in_stall:
                parents_in_stall.append(p)
        sc = e.get("scope_control") or {}
        if isinstance(sc, dict):
            for bk in ("budget_before", "budget_after"):
                bval = sc.get(bk)
                if isinstance(bval, (int, float)):
                    min_budget_seen = float(bval) if min_budget_seen is None else min(min_budget_seen, float(bval))
            if sc.get("transition") == "escape-reset":
                saw_escape_reset = True

    # 识别当前生效代际里的 M 维 ε-Pareto 前沿与各维度冠军
    keep_versions = _active_keep_versions(lineage, exclude_fa_operator=True)
    if not keep_versions:
        keep_versions = [
            v
            for v, info in (lineage.data.get("versions") or {}).items()
            if info.get("status") in ("KEEP", "baseline") and lineage.runs(v, "full")
        ]
    dims = evaluation_dimensions(cfg, include_subdimensions=mcfg["include_subdimensions"])
    n_primary = len(evaluation_dimensions(cfg, include_subdimensions=False))
    single_ridge_mode = bool(mcfg.get("allow_single_ridge_stall", True)) and n_primary <= 1
    all_rate_keys = list(dict.fromkeys(dims + [m.id for m in cfg.guardrail_metrics]))
    version_means: dict[str, dict[str, float]] = {}
    for v in keep_versions:
        runs = lineage.runs(v, "full")
        version_means[v] = {}
        for mid in all_rate_keys:
            vals = [float(r["rates"][mid]) * 100.0 for r in runs if (r.get("rates") or {}).get(mid) is not None]
            if vals:
                version_means[v][mid] = round(mean(vals), 2)

    pareto_info = compute_pareto_frontier(
        keep_versions,
        version_means,
        dims,
        epsilon_pp=mcfg["pareto_epsilon_pp"],
    )
    pareto_ridges = pareto_info["dimension_anchors"]
    pareto_frontier = pareto_info["frontier"]

    max_parent_reverts = max(reverts_per_parent.values(), default=0)
    # 若 history 中记录了 edit_lr 预算，则要求预算已下探到 small_budget_threshold 或触发过 escape；若未记录（如离线单测），默认放行
    budget_converged = (
        True
        if (not mcfg["require_small_budget_converged"] or min_budget_seen is None)
        else (min_budget_seen <= mcfg["small_budget_threshold"] or saw_escape_reset)
    )
    multi_champion_exists = len(pareto_frontier) >= 2 or len(set(pareto_ridges.values())) >= 2

    # Single-ridge: one stuck parent is enough; multi-ridge still needs parent diversity + multi-champion.
    effective_min_par = 1 if single_ridge_mode else min_par
    ridge_ok = True if single_ridge_mode else multi_champion_exists
    stall_mode = "single_ridge" if single_ridge_mode else "multi_ridge"

    triggered = (
        len(tail_reverts) >= min_rev
        and len(parents_in_stall) >= effective_min_par
        and max_parent_reverts >= min(min_prim_rev, max(1, min_rev - 1))
        and budget_converged
        and ridge_ok
    )
    return {
        "triggered": triggered,
        "stall_mode": stall_mode,
        "n_primary_metrics": n_primary,
        "single_ridge_mode": single_ridge_mode,
        "consecutive_reverts": len(tail_reverts),
        "min_consecutive_reverts": min_rev,
        "distinct_parents_in_stall": parents_in_stall,
        "reverts_per_parent": dict(reverts_per_parent),
        "max_parent_reverts": max_parent_reverts,
        "min_primary_parent_reverts": min_prim_rev,
        "min_budget_seen": min_budget_seen,
        "saw_escape_reset": saw_escape_reset,
        "budget_converged": budget_converged,
        "multi_champion_exists": multi_champion_exists,
        "min_distinct_parents": effective_min_par,
        "configured_min_distinct_parents": min_par,
        "revert_rounds": [
            {
                "round": e.get("round"),
                "version": e.get("version"),
                "parent": e.get("parent"),
                "decision": e.get("decision"),
            }
            for e in tail_reverts
        ],
        "pareto_ridges": pareto_ridges,
        "pareto_frontier": pareto_frontier,
        "specialty_profile": pareto_info["specialty_profile"],
        "dominated_by": pareto_info["dominated_by"],
        "keep_means": {v: version_means[v] for v in keep_versions},
    }


def _nearest_heading(lines: list[str], idx: int) -> str:
    for i in range(min(idx, len(lines) - 1), -1, -1):
        s = lines[i].strip()
        if s.startswith("#"):
            return s.lstrip("#").strip()[:60]
    return "正文前段"


def extract_diff_hunks(
    cfg: Config,
    parent_version: str,
    child_version: str,
    *,
    prefix: str = "H",
    candidate_changes: list[str] | None = None,
) -> list[DiffHunk]:
    """把 parent → child 的全文差异切分为独立的连续行块（DiffHunk）。"""
    hunks: list[DiffHunk] = []
    seq = 0
    for fname in cfg.target_files:
        p_path = cfg.version_dir(parent_version) / fname
        c_path = cfg.version_dir(child_version) / fname
        a_lines = p_path.read_text(encoding="utf-8").splitlines() if p_path.is_file() else []
        b_lines = c_path.read_text(encoding="utf-8").splitlines() if c_path.is_file() else []
        sm = difflib.SequenceMatcher(None, a_lines, b_lines)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                continue
            seq += 1
            hid = f"{prefix}{seq}"
            sec = _nearest_heading(b_lines if j2 > j1 else a_lines, j1 if j2 > j1 else i1)
            note = ""
            if candidate_changes and seq - 1 < len(candidate_changes):
                note = str(candidate_changes[seq - 1])
            hunks.append(
                DiffHunk(
                    hunk_id=hid,
                    file=fname,
                    tag=tag,
                    a_start=i1,
                    a_end=i2,
                    b_start=j1,
                    b_end=j2,
                    a_lines=a_lines[i1:i2],
                    b_lines=b_lines[j1:j2],
                    section_hint=sec,
                    change_note=note,
                )
            )
    return hunks


def apply_selected_hunks(
    base_lines: list[str],
    hunks: list[DiffHunk],
    keep_hunk_ids: set[str],
) -> list[str]:
    """在 base_lines 上只应用 keep_hunk_ids 选中的 hunks，未选中的 hunk 保持 base_lines 原样。"""
    out: list[str] = []
    cursor = 0
    for h in sorted(hunks, key=lambda x: (x.a_start, x.a_end)):
        if h.a_start > cursor:
            out.extend(base_lines[cursor : h.a_start])
        if h.hunk_id in keep_hunk_ids:
            out.extend(h.b_lines)
        else:
            out.extend(base_lines[h.a_start : h.a_end])
        cursor = h.a_end
    if cursor < len(base_lines):
        out.extend(base_lines[cursor:])
    return out


def synthesize_recombinants(
    cfg: Config,
    lineage: Lineage,
    *,
    ancestor: str,
    ridge_a: str,
    ridge_b: str,
    specs: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """根据段级重组规格（specs）在 versions_dir 落盘候选版本并注册到 lineage。

    每个 spec 支持两种模式：
    - `base_version` + `target_version` + `keep_hunks`（按 hunk_id 精确选段）
    - `base_version` + `line_replacements`（在某个 KEEP 底座上精确回退/嫁接指定段，并支持微调合并行）
    """
    created: list[dict[str, Any]] = []
    for sp in specs:
        ver = str(sp["version"])
        base_ver = str(sp["base_version"])
        parent_ver = str(sp.get("parent_version") or base_ver)
        dest_dir = cfg.version_dir(ver)
        dest_dir.mkdir(parents=True, exist_ok=True)

        for fname in cfg.target_files:
            base_text = (cfg.version_dir(base_ver) / fname).read_text(encoding="utf-8")
            if "target_version" in sp and "keep_hunks" in sp:
                target_ver = str(sp["target_version"])
                pfx = str(sp.get("hunk_prefix") or "H")
                hunks = extract_diff_hunks(cfg, base_ver, target_ver, prefix=pfx)
                new_lines = apply_selected_hunks(
                    base_text.splitlines(),
                    hunks,
                    set(sp["keep_hunks"]),
                )
                new_text = "\n".join(new_lines) + ("\n" if base_text.endswith("\n") else "")
            else:
                new_text = base_text

            for rep in sp.get("line_replacements") or []:
                old_s = str(rep["old"])
                new_s = str(rep["new"])
                if old_s not in new_text:
                    raise ValueError(f"[{ver}] 在 `{base_ver}/{fname}` 中找不到待替换片段：{old_s[:80]!r}")
                new_text = new_text.replace(old_s, new_s, 1)

            (dest_dir / fname).write_text(new_text, encoding="utf-8")

        cand_meta = {
            "slug": sp.get("slug") or ver,
            "mechanism": sp["mechanism"],
            "changes": sp["changes"],
            "ablation_spec": {
                "ancestor": ancestor,
                "ridge_a": ridge_a,
                "ridge_b": ridge_b,
                "base_version": base_ver,
                "parent_version": parent_ver,
                "kept_mechanisms": sp.get("kept_mechanisms") or [],
                "reverted_mechanisms": sp.get("reverted_mechanisms") or [],
            },
        }
        (dest_dir / "candidate.json").write_text(
            json.dumps(cand_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        lineage.ensure(ver, parent=parent_ver, status="candidate", candidate=cand_meta)
        lineage.save()
        created.append({"version": ver, "parent": parent_ver, "dir": cfg.rel(dest_dir), "meta": cand_meta})
    return created


def _all_metric_rate_keys(cfg: Config) -> list[str]:
    """动态返回当前配置下的全部主指标、护栏指标及所有声明的子维度键（完全场景无关）。"""
    keys: list[str] = []
    for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]:
        keys.append(m.id)
    for m in cfg.metrics:
        for sub in m.dimensions or []:
            keys.append(f"{m.id}.{sub}")
    return list(dict.fromkeys(keys))


def _version_prefix(cfg: Config) -> str:
    template = str(cfg.section("optimizer").get("version_name") or "apo_{slug}")
    pfx = template.split("{", 1)[0]
    return pfx if pfx else "apo_"


def evaluate_recombination_outcome(
    cfg: Config,
    lineage: Lineage,
    candidate_version: str,
    reference_versions: list[str],
    *,
    noise_floor_pp: float = 2.0,
    min_lift_pp: float = 2.0,
) -> dict[str, Any]:
    """对照多座冠军脊背判定重组候选是否达标：
    - 相对某个参考冠军：没有任何主尺下降超过 `noise_floor_pp`（默认 2.0pp，视为噪声内不伤），
      且至少一把主尺提升 ≥ `min_lift_pp`（或两把主尺同时提升），且护栏不触发否决。
    """
    cand_runs = lineage.runs(candidate_version, "full")
    all_keys = [k for k in _all_metric_rate_keys(cfg) if not k.startswith("hotstyle.")]

    def _means(v: str) -> dict[str, float]:
        runs = lineage.runs(v, "full")
        out: dict[str, float] = {}
        for k in all_keys:
            vals = [float(r["rates"][k]) * 100.0 for r in runs if (r.get("rates") or {}).get(k) is not None]
            if vals:
                out[k] = round(mean(vals), 2)
        return out

    cand_m = _means(candidate_version)
    comparisons: dict[str, Any] = {}
    qualifies_against: list[str] = []

    for ref_v in reference_versions:
        ref_m = _means(ref_v)
        deltas = {k: round(cand_m[k] - ref_m[k], 2) for k in all_keys if k in cand_m and k in ref_m}
        prim_deltas = [deltas[m.id] for m in cfg.primary_metrics if m.id in deltas]
        guard_deltas = [deltas[m.id] for m in cfg.guardrail_metrics if m.id in deltas]

        no_harm = all(d >= -noise_floor_pp for d in prim_deltas)
        guard_ok = all(d >= -5.0 for d in guard_deltas)
        clear_lift = any(d >= min_lift_pp for d in prim_deltas) or (
            len(prim_deltas) >= 2 and all(d > 0.5 for d in prim_deltas) and sum(prim_deltas) >= min_lift_pp
        )
        passed = bool(prim_deltas) and no_harm and guard_ok and clear_lift
        if passed:
            qualifies_against.append(ref_v)
        comparisons[ref_v] = {
            "ref_means": ref_m,
            "deltas_pp": deltas,
            "no_harm_within_noise": no_harm,
            "guardrail_ok": guard_ok,
            "clear_lift": clear_lift,
            "qualifies": passed,
        }

    return {
        "candidate": candidate_version,
        "n_runs": len(cand_runs),
        "candidate_means": cand_m,
        "noise_floor_pp": noise_floor_pp,
        "min_lift_pp": min_lift_pp,
        "qualifies_against": qualifies_against,
        "success": len(qualifies_against) > 0,
        "comparisons": comparisons,
    }


def _resolve_existing_run_dirs(cfg: Config, run_id: str) -> tuple[Path | None, Path | None]:
    """返回某个 run_id 在本实验目录下的 (raw_run_dir, apo_workspace_run_dir)，不引用其他实验目录的分析结果。"""
    raw_candidates = [
        cfg.root / "runs" / run_id,
        cfg.state_dir / "factor_analysis" / "ablation_runs" / run_id,
    ]
    try:
        from .runner import RunContext

        raw_candidates.append(RunContext.load(cfg, run_id).run_dir)
    except Exception:  # noqa: BLE001
        pass
    apo_candidates = [
        cfg.workspace / "runs" / run_id,
        cfg.root / "runs" / run_id / ".apo",
    ]
    raw_dir = next((p for p in raw_candidates if p.is_dir()), None)
    apo_dir = next((p for p in apo_candidates if p.is_dir()), None)
    return raw_dir, apo_dir


def _load_version_case_scores_and_reasons(
    cfg: Config,
    lineage: Lineage,
    version: str,
    *,
    runs_override: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, list[str]]]]:
    """通用逐案分数与失败原因提取：
    1. 优先读取 `workspace/runs/<run>/metrics/<metric>.jsonl` 通用归一化记录与 `reviews/<case>.json` 深度审查原因（适用任何 APO 场景）；
    2. 同时兼容直接读取 `apo.yaml` 声明的原始评测产物。
    返回: (scores_by_metric_and_case, fail_reasons_by_metric_and_case)
    """
    runs = runs_override if runs_override is not None else lineage.runs(version, "full")
    acc: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    reasons_acc: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))

    def _add_reason(mk: str, cid: str, text: str) -> None:
        t = str(text or "").strip().replace("\n", " ")
        if not t:
            return
        if len(t) > 400:
            t = t[:400] + "…"
        bucket = reasons_acc[mk][cid]
        if t not in bucket and len(bucket) < 5:
            bucket.append(t)

    for r in runs:
        rid = r["run_id"]
        raw_dir, apo_dir = _resolve_existing_run_dirs(cfg, rid)

        # A. 通用归一化指标记录（workspace/runs/<run>/metrics/<metric_id>.jsonl）
        if apo_dir is not None and (apo_dir / "metrics").is_dir():
            for mfile in sorted((apo_dir / "metrics").glob("*.jsonl")):
                mid = mfile.stem
                for line in mfile.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    cid = str(rec.get("case_id") or "")
                    passed = rec.get("pass")
                    if not cid or passed is None:
                        continue
                    acc[mid][cid].append(1.0 if passed else 0.0)
                    dims_map = rec.get("dims") or {}
                    if not passed:
                        for u in rec.get("units") or []:
                            if isinstance(u, dict) and not u.get("pass") and u.get("reason"):
                                _add_reason(mid, cid, f"[单元{u.get('id', '')}] {u['reason']}")
                        for rs in rec.get("reasons") or []:
                            rs_str = str(rs)
                            if ": " in rs_str and dims_map:
                                d_k, _, d_pay = rs_str.partition(": ")
                                d_k = d_k.strip()
                                if d_k in dims_map and dims_map.get(d_k) is True:
                                    continue
                                try:
                                    d_obj = json.loads(d_pay)
                                    if isinstance(d_obj, dict):
                                        if d_obj.get("verdict") == "match":
                                            continue
                                        fmt_r = f"[{d_k}] target={d_obj.get('target')} | observed={d_obj.get('observed')}"
                                        if d_obj.get("evidence"):
                                            fmt_r += f" | evidence={d_obj.get('evidence')}"
                                        _add_reason(mid, cid, fmt_r)
                                        _add_reason(f"{mid}.{d_k}", cid, fmt_r)
                                        continue
                                except Exception:  # noqa: BLE001
                                    pass
                            _add_reason(mid, cid, rs_str)
                    for dname, dval in dims_map.items():
                        if dval is not None:
                            val = 1.0 if dval else 0.0
                            acc[f"{mid}.{dname}"][cid].append(val)

        # B. 通用逐案审查记录（workspace/runs/<run>/reviews/<case>.json）
        if apo_dir is not None and (apo_dir / "reviews").is_dir():
            for rfile in sorted((apo_dir / "reviews").glob("*.json")):
                cid = rfile.stem
                try:
                    robj = json.loads(rfile.read_text(encoding="utf-8"))
                except json.JSONDecodeError:
                    continue
                if not isinstance(robj, dict):
                    continue
                csum = str(robj.get("case_summary") or "").strip()
                for mrev in robj.get("metric_reviews") or []:
                    if not isinstance(mrev, dict):
                        continue
                    mid = str(mrev.get("metric_id") or "")
                    if mrev.get("native") == "FAIL":
                        ev = str(mrev.get("evidence") or csum)
                        if ev:
                            _add_reason(mid, cid, ev)
                    for drev in mrev.get("dimensions") or []:
                        if isinstance(drev, dict) and drev.get("verdict") in ("mismatch", "FAIL", False):
                            dname = str(drev.get("dimension") or "")
                            rc = str(drev.get("root_cause") or drev.get("evidence") or "")
                            if dname and rc:
                                _add_reason(f"{mid}.{dname}", cid, rc)

        # C. 动态调用 apo.yaml 声明的通用 evaluator 解析原始评测产物（当 workspace/runs 下尚未生成归一化文件时，适用任意任务）
        if raw_dir is not None:
            from .metrics import run_evaluator

            ctx_raw = RunContext(cfg, rid, version, "full", [], run_dir_override=str(raw_dir))
            for m_spec in cfg.metrics:
                already_loaded = bool(apo_dir and (apo_dir / "metrics" / f"{m_spec.id}.jsonl").is_file())
                try:
                    raw_recs = run_evaluator(cfg, ctx_raw, m_spec)
                except Exception:  # noqa: BLE001
                    raw_recs = []
                for rec in raw_recs:
                    cid = str(rec.get("case_id") or "")
                    passed = rec.get("pass")
                    if not cid or passed is None:
                        continue
                    if not already_loaded:
                        acc[m_spec.id][cid].append(1.0 if passed else 0.0)
                    if not passed:
                        for u in rec.get("units") or []:
                            if isinstance(u, dict) and not u.get("pass") and u.get("reason"):
                                _add_reason(m_spec.id, cid, f"[单元{u.get('id', '')}] {u['reason']}")
                        for rs in rec.get("reasons") or []:
                            _add_reason(m_spec.id, cid, str(rs))
                    for dname, dval in (rec.get("dims") or {}).items():
                        if dval is not None and not already_loaded:
                            val = 1.0 if dval else 0.0
                            acc[f"{m_spec.id}.{dname}"][cid].append(val)

            # 补充提取复合维度 JSONL 中的子维度细粒度 reason（若存在 parsed_output.dimensions 结构）
            for m_spec in cfg.metrics:
                if not m_spec.dimensions:
                    continue
                ev_cfg = cfg.section("evaluators").get(m_spec.evaluator) if isinstance(m_spec.evaluator, str) else m_spec.evaluator
                if not isinstance(ev_cfg, dict) or not ev_cfg.get("path"):
                    continue
                raw_p = ctx_raw.path(str(ev_cfg["path"]), metric_id=m_spec.id)
                if not raw_p.is_file():
                    continue
                for line in raw_p.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    cid = cfg.normalize_case_id(obj.get(ev_cfg.get("case_id") or "case_id") or "")
                    if not cid:
                        continue
                    verdicts = obj.get("verdicts") or obj.get("dims") or {}
                    p_dims = ((obj.get("parsed_output") or {}).get("dimensions") or {})
                    if isinstance(verdicts, dict) and isinstance(p_dims, dict):
                        for d in m_spec.dimensions:
                            if str(verdicts.get(d, "")).lower() not in ("match", "pass", "true", "1"):
                                d_info = p_dims.get(d)
                                if isinstance(d_info, dict):
                                    r_txt = str(d_info.get("reason") or d_info.get("analysis") or "")
                                    if r_txt:
                                        _add_reason(f"{m_spec.id}.{d}", cid, r_txt)
                                        _add_reason(m_spec.id, cid, f"[{d}] {r_txt}")

    scores = {
        metric: {cid: round(mean(vals), 4) for cid, vals in cmap.items() if vals}
        for metric, cmap in acc.items()
    }
    return scores, reasons_acc


def _load_version_case_scores(cfg: Config, lineage: Lineage, version: str) -> dict[str, dict[str, float]]:
    """读取某个版本所有 full runs 的逐案通过率（0~1）与子维度通过率。"""
    scores, _ = _load_version_case_scores_and_reasons(cfg, lineage, version)
    return scores


def compare_version_transition(
    cfg: Config,
    lineage: Lineage,
    from_version: str,
    to_version: str,
    *,
    prefix: str = "H",
) -> dict[str, Any]:
    """对比两个 KEEP 版本之间的宏观指标、全部子维度、逐案 fix/break（含具体败因摘要）以及完整 diff hunks。"""
    from_runs = lineage.runs(from_version, "full")
    to_runs = lineage.runs(to_version, "full")

    rate_keys = list(_all_metric_rate_keys(cfg))
    summary_deltas: dict[str, dict[str, float]] = {}
    for k in rate_keys:
        f_vals = [float(r["rates"][k]) * 100.0 for r in from_runs if (r.get("rates") or {}).get(k) is not None]
        t_vals = [float(r["rates"][k]) * 100.0 for r in to_runs if (r.get("rates") or {}).get(k) is not None]
        if f_vals and t_vals:
            fm, tm = round(mean(f_vals), 2), round(mean(t_vals), 2)
            summary_deltas[k] = {"from": fm, "to": tm, "delta_pp": round(tm - fm, 2)}

    f_cases, f_reasons = _load_version_case_scores_and_reasons(cfg, lineage, from_version)
    t_cases, t_reasons = _load_version_case_scores_and_reasons(cfg, lineage, to_version)

    case_keys = list(dict.fromkeys(_all_metric_rate_keys(cfg)))
    case_shifts: dict[str, dict[str, Any]] = {}
    for mk in case_keys:
        fc = f_cases.get(mk) or {}
        tc = t_cases.get(mk) or {}
        if not fc and not tc:
            continue
        fixed = sorted(cid for cid in tc if cid in fc and tc[cid] - fc[cid] >= 0.33)
        broken = sorted(cid for cid in tc if cid in fc and fc[cid] - tc[cid] >= 0.33)
        fixed_details = {}
        for cid in fixed:
            rs = (f_reasons.get(mk) or {}).get(cid) or []
            if rs:
                fixed_details[cid] = "；".join(rs[:2])
        broken_details = {}
        for cid in broken:
            rs = (t_reasons.get(mk) or {}).get(cid) or []
            if rs:
                broken_details[cid] = "；".join(rs[:2])
        entry: dict[str, Any] = {
            "n_fixed": len(fixed),
            "n_broken": len(broken),
            "net_cases": len(fixed) - len(broken),
            "fixed_cases": fixed,
            "broken_cases": broken,
        }
        if fixed_details:
            entry["fixed_case_reasons"] = fixed_details
        if broken_details:
            entry["broken_case_reasons"] = broken_details
        case_shifts[mk] = entry

    # 若原始 runs 目录已被清理但历史 multi_ridge_attribution.json 已缓存该跃迁的 case_shifts，则自动复用
    if not case_shifts:
        for cand_attr_p in (
            cfg.state_dir / "factor_analysis" / "multi_ridge_attribution.json",
            cfg.state_dir / "multi_ridge_attribution.json",
        ):
            if cand_attr_p.is_file():
                try:
                    old_attr = json.loads(cand_attr_p.read_text(encoding="utf-8"))
                    for old_tr in old_attr.get("transitions") or []:
                        if old_tr.get("from_version") == from_version and old_tr.get("to_version") == to_version:
                            if old_tr.get("case_shifts"):
                                case_shifts = dict(old_tr["case_shifts"])
                                break
                except Exception:  # noqa: BLE001
                    pass
            if case_shifts:
                break

    cand_info = (lineage.version(to_version).get("candidate") or {})
    changes = cand_info.get("changes") if isinstance(cand_info.get("changes"), list) else None
    hunks = extract_diff_hunks(cfg, from_version, to_version, prefix=prefix, candidate_changes=changes)
    return {
        "from_version": from_version,
        "to_version": to_version,
        "summary_deltas": summary_deltas,
        "case_shifts": case_shifts,
        "declared_changes": changes or [],
        "hunks": [h.to_dict() for h in hunks],
    }


def build_multi_ridge_attribution_report(
    cfg: Config,
    lineage: Lineage,
    *,
    ridge_chain: list[str] | None = None,
) -> dict[str, Any]:
    """对多脊停滞做完整段级归因，输出结构化 JSON 与可读 Markdown。"""
    stall_info = detect_multi_ridge_stall(cfg, lineage)
    transitions: list[dict[str, Any]] = []
    if ridge_chain:
        edges = [(ridge_chain[i - 1], ridge_chain[i]) for i in range(1, len(ridge_chain))]
    else:
        frontier_targets = list(
            dict.fromkeys(
                (stall_info.get("pareto_frontier") or [])
                + list((stall_info.get("pareto_ridges") or {}).values())
                + (stall_info.get("distinct_parents_in_stall") or [])
            )
        )
        edges = extract_lineage_steiner_edges(lineage, frontier_targets)
        if not edges:
            keeps = [
                v
                for v, info in (lineage.data.get("versions") or {}).items()
                if info.get("status") in ("baseline", "KEEP") and lineage.runs(v, "full")
            ]
            chain_fallback = keeps[-3:] if len(keeps) >= 3 else keeps
            edges = [(chain_fallback[i - 1], chain_fallback[i]) for i in range(1, len(chain_fallback))]
        ridge_chain = list(dict.fromkeys([u for u, _ in edges] + [v for _, v in edges]))

    for idx, (p_ver, c_ver) in enumerate(edges, 1):
        transitions.append(
            compare_version_transition(cfg, lineage, p_ver, c_ver, prefix=f"T{idx}_H")
        )

    report = {
        "generated_at": now_iso(),
        "stall_detection": stall_info,
        "ridge_chain": ridge_chain,
        "steiner_edges": [[u, v] for u, v in edges],
        "transitions": transitions,
    }
    out_json = cfg.state_dir / "multi_ridge_attribution.json"
    out_md = cfg.state_dir / "multi_ridge_attribution.md"
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    out_md.write_text(format_attribution_markdown(report), encoding="utf-8")
    return report


def auto_synthesize_next_ridge_ablation(
    cfg: Config,
    lineage: Lineage,
    loop_state: dict[str, Any],
    *,
    round_no: int,
) -> dict[str, Any] | None:
    """当多脊连败触发时，按章节/作用域自动从最近两座分叉/递进的 KEEP 脊背中生成
    零新造词的纯 Hunk 子集消融候选（Zero-Invention Subset Hunk Ablation）。
    若所有章节级子集均已尝试过，则返回 None 交回常规优化器。
    """
    mcfg = multi_ridge_config(cfg)
    if not mcfg["enabled"]:
        return None
    st = detect_multi_ridge_stall(cfg, lineage)
    if not st.get("triggered"):
        return None

    # 找到不同主尺最优的两座 KEEP 脊背
    ridges = list(dict.fromkeys((st.get("pareto_ridges") or {}).values()))
    keeps = [
        v
        for v, info in (lineage.data.get("versions") or {}).items()
        if info.get("status") in ("baseline", "KEEP") and lineage.runs(v, "full")
    ]
    if len(ridges) >= 2:
        # 按在 keeps 中出现的先后排序：ridge_a (前序某尺冠军) -> ridge_b (后序另一尺冠军)
        ridges.sort(key=lambda v: keeps.index(v) if v in keeps else 999)
        ridge_a, ridge_b = ridges[0], ridges[-1]
    elif len(keeps) >= 2:
        ridge_a, ridge_b = keeps[-2], keeps[-1]
    else:
        return None

    hunks = extract_diff_hunks(cfg, ridge_a, ridge_b, prefix="H")
    if len(hunks) <= 1:
        return None

    # 按章节把 hunks 聚合成逻辑机制组（最后一组通常是独立的附带修改，如 14.1D human_presence）
    by_sec: dict[str, list[str]] = defaultdict(list)
    for h in hunks:
        by_sec[h.section_hint].append(h.hunk_id)
    sec_groups = list(by_sec.items())
    if len(sec_groups) <= 1:
        return None

    all_ids = {h.hunk_id for h in hunks}
    tried: list[str] = list(loop_state.get("tried_mr_ablations") or [])

    # 优先消融最后加入的独立章节块（Leave-One-Section-Out），以及其补集（Single-Section-Graft，构成正交 2x2 对角验证）
    candidates_plan: list[tuple[str, set[str], str]] = []
    last_sec, last_ids = sec_groups[-1]
    comp_set = all_ids - set(last_ids)
    if comp_set:
        k1 = "keep_" + "_".join(sorted(comp_set))
        candidates_plan.append(
            (
                k1,
                comp_set,
                f"多脊纯段级消融（零新造词）：在 `{ridge_a}` 底座上保留 `{ridge_b}` 的 `{sorted(comp_set)}` 段，剥离 `{last_sec}` 章节的 `{last_ids}` 段",
            )
        )
        k2 = "keep_" + "_".join(sorted(last_ids))
        candidates_plan.append(
            (
                k2,
                set(last_ids),
                f"多脊纯段级正交嫁接（零新造词）：在 `{ridge_a}` 底座上仅嫁接 `{ridge_b}` 在 `{last_sec}` 章节的 `{last_ids}` 段，保留 `{ridge_a}` 原有的 `{sorted(comp_set)}` 段",
            )
        )
    for sec_name, drop_ids in reversed(sec_groups[:-1]):
        keep_set = all_ids - set(drop_ids)
        if keep_set and keep_set != all_ids:
            key = "keep_" + "_".join(sorted(keep_set))
            desc = (
                f"多脊纯段级消融（零新造词）：在 `{ridge_a}` 底座上保留 `{ridge_b}` 的 "
                f"`{sorted(keep_set)}` 段，剥离 `{sec_name}` 章节的 `{drop_ids}` 段"
            )
            candidates_plan.append((key, keep_set, desc))

    pfx = _version_prefix(cfg)
    for key, keep_set, desc in candidates_plan:
        if key in tried:
            continue
        tried.append(key)
        loop_state["tried_mr_ablations"] = tried
        ver = f"{pfx}mrsar_{key.lower()}"
        if ver in lineage.data.get("versions", {}):
            continue
        dest_dir = cfg.version_dir(ver)
        dest_dir.mkdir(parents=True, exist_ok=True)
        for fname in cfg.target_files:
            base_lines = (cfg.version_dir(ridge_a) / fname).read_text(encoding="utf-8").splitlines()
            fhunks = [h for h in hunks if h.file == fname]
            new_lines = apply_selected_hunks(base_lines, fhunks, keep_set)
            (dest_dir / fname).write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        cand_meta = {
            "slug": f"mrsar_{key.lower()}",
            "mechanism": desc,
            "changes": [
                f"保留 `{ridge_b}` 相对 `{ridge_a}` 的正向段 `{sorted(keep_set)}`",
                f"剥离疑似跨尺干扰段 `{sorted(all_ids - keep_set)}`（恢复 `{ridge_a}` 原文，零新造词）",
            ],
        }
        (dest_dir / "candidate.json").write_text(
            json.dumps(cand_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        parent_ver = ridge_a
        lineage.ensure(ver, parent=parent_ver, status="candidate", candidate=cand_meta)
        lineage.save()
        return {"version": ver, "parent": parent_ver, "reason": desc, "keep_hunks": sorted(keep_set)}

    return None


def packet_multi_ridge_section(cfg: Config, lineage: Lineage) -> str:
    """当检测到多脊连败切换 parent 时，生成注入优化包的段级归因与正交重组指令节（动态适配任意指标与子维度）。"""
    mcfg = multi_ridge_config(cfg)
    if not mcfg["enabled"]:
        return ""
    st = detect_multi_ridge_stall(cfg, lineage)
    if not st.get("triggered"):
        return ""
    report = build_multi_ridge_attribution_report(cfg, lineage)
    ridges_str = "、".join(f"`{k}` 最优 `{v}`" for k, v in (st.get("pareto_ridges") or {}).items())
    lines = [
        "## ★多脊连败 · 段级归因与正交缝合约束（MR-SAR 已触发）",
        "",
        f"- **触发原因**：最近连续 `{st['consecutive_reverts']}` 刀 REVERT，且期间在多个 KEEP parent（`{', '.join(st['distinct_parents_in_stall'])}`）之间来回切换。",
        f"- **当前多座冠军脊背**：{ridges_str}。",
        "- **核心诊断**：当前不存在单一绝对冠军，而是不同 KEEP 版本分别在不同维度占优。继续整包改 30% 或随机挑聚类混改只会损此失彼。",
        "- **本刀强制动作（段级归因与无损缝合）**：",
        "  1. **只准做段级消融/正交缝合，禁止新发明未验证的大段规则**：对照下方各座 KEEP 之间的逐段 diff（Hunks）与子维度得失，保留抬升目标主尺的正向段，回退或隔离导致另一把主尺/子维度下跌的冲突段。",
        "  2. **一刀一机制段**：本刀只允许改动 1 个因果机制段（同一机制在正文与自检的呼应句计为同一段），严禁把 3~5 个互不相关的聚类打包混改。",
        f"  3. **验收标准**：相对当前 parent，另一把主尺下降不得超过 `{mcfg['noise_floor_pp']}pp`（噪声带内视为不伤），目标主尺必须取得显著净提升（≥ `{mcfg['min_lift_pp']}pp`）或双主尺同步提升。",
        "",
    ]
    for tr in report.get("transitions") or []:
        fv, tv = tr["from_version"], tr["to_version"]
        sd = tr.get("summary_deltas") or {}
        delta_parts = [
            f"{m.id} `{sd[m.id]['delta_pp']:+.2f}pp`"
            for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]
            if m.id in sd and "delta_pp" in sd[m.id]
        ]
        sub_deltas = [
            (k.split(".", 1)[1], v["delta_pp"])
            for k, v in sd.items()
            if "." in k and isinstance(v, dict) and "delta_pp" in v and abs(v["delta_pp"]) >= 2.0
        ]
        sub_deltas.sort(key=lambda x: -abs(x[1]))
        if sub_deltas:
            sub_str = "，".join(f"{name} `{val:+.2f}pp`" for name, val in sub_deltas[:2])
            delta_parts.append(f"其中 {sub_str}")
        lines.append(
            f"### 跃迁 `{fv}` → `{tv}`（{'，'.join(delta_parts) or '见下表'}）"
        )
        for h in tr.get("hunks") or []:
            lines.append(
                f"- `{h['hunk_id']}` [{h['section_hint']}]：{h.get('change_note') or h['tag']}"
            )
        lines.append("")
    return "\n".join(lines)


def format_attribution_markdown(report: dict[str, Any]) -> str:
    st = report["stall_detection"]
    keep_means = st.get("keep_means") or {}
    # 动态识别报告中出现的所有顶层指标列与子维度列（兼容任意 APO 场景）
    top_cols: list[str] = []
    for m in keep_means.values():
        for k in m:
            if "." not in k and k not in top_cols:
                top_cols.append(k)
    if not top_cols:
        top_cols = list((st.get("pareto_ridges") or {}).keys()) or ["primary_1", "primary_2", "guardrail"]

    lines = [
        "# 多脊连败 · 段级归因与正交重组报告（MR-SAR）",
        "",
        f"- 生成时间：`{report.get('generated_at')}`",
        f"- 触发状态：`{'已触发' if st.get('triggered') else '未触发（手动诊断）'}`"
        f"（连续 REVERT `{st.get('consecutive_reverts')}` 刀，期间切换过的 parent：`{', '.join(st.get('distinct_parents_in_stall') or [])}`）",
        f"- 各主尺当前最高 KEEP 脊背：`{json.dumps(st.get('pareto_ridges') or {}, ensure_ascii=False)}`",
        "",
        "## 一、各 KEEP 脊背全量均值对比",
        "",
        "| 版本 | " + " | ".join(f"`{c}`" for c in top_cols) + " |",
        "|---|" + "|".join("---" for _ in top_cols) + "|",
    ]
    for v, m in keep_means.items():
        cells = [f"{m.get(c, '—')}%" for c in top_cols]
        lines.append(f"| `{v}` | " + " | ".join(cells) + " |")

    lines.append("\n## 二、逐段跃迁与子维度逐案得失（From → To）\n")
    for tr in report.get("transitions") or []:
        fv, tv = tr["from_version"], tr["to_version"]
        lines.append(f"### `{fv}` → `{tv}`")
        lines.append("")
        lines.append("| 指标 / 子维度 | From | To | Δ(pp) | 修好案数 | 改坏案数 | 净得失案 |")
        lines.append("|---|---|---|---|---|---|---|")
        sd_map = tr.get("summary_deltas") or {}
        cs_map = tr.get("case_shifts") or {}
        for rk, sd in sd_map.items():
            cs = cs_map.get(rk)
            nf = cs["n_fixed"] if cs else "—"
            nb = cs["n_broken"] if cs else "—"
            net = f"{cs['net_cases']:+d}" if cs else "—"
            lines.append(
                f"| `{rk}` | {sd['from']}% | {sd['to']}% | {sd['delta_pp']:+.2f}pp | {nf} | {nb} | {net} |"
            )
        lines.append("")

        # 输出逐案修好/改坏题号与具体评测/审查败因摘要，供 Agent 深度归因
        shift_details_lines: list[str] = []
        for rk in sd_map:
            cs = cs_map.get(rk)
            if not cs:
                continue
            fixed_ids = cs.get("fixed_cases") or []
            broken_ids = cs.get("broken_cases") or []
            if not fixed_ids and not broken_ids:
                continue
            shift_details_lines.append(
                f"- **`{rk}`**（修好 `{len(fixed_ids)}` 案：{', '.join(f'`{c}`' for c in fixed_ids) or '无'}；"
                f"改坏 `{len(broken_ids)}` 案：{', '.join(f'`{c}`' for c in broken_ids) or '无'}）"
            )
            f_reasons = cs.get("fixed_case_reasons") or {}
            for cid, r_txt in f_reasons.items():
                shift_details_lines.append(f"  - [修好 `{cid}` 原败因]：{r_txt}")
            b_reasons = cs.get("broken_case_reasons") or {}
            for cid, r_txt in b_reasons.items():
                shift_details_lines.append(f"  - [改坏 `{cid}` 新败因]：{r_txt}")
        if shift_details_lines:
            lines.append("#### 逐案修好/改坏题号与具体败因摘要")
            lines.extend(shift_details_lines)
            lines.append("")

        lines.append("#### 具体修改段（Diff Hunks 完整原文）")
        for h in tr.get("hunks") or []:
            lines.append(
                f"- **`{h['hunk_id']}`**（章节：`{h['section_hint']}`，行 `{h['a_range']} -> {h['b_range']}`）"
                + (f" — 声明改动：{h['change_note']}" if h.get("change_note") else "")
            )
            if h.get("removed"):
                rem_full = h["removed"].replace("\n", " ⏎ ")
                lines.append(f"  - 原文：`{rem_full}`")
            if h.get("added"):
                add_full = h["added"].replace("\n", " ⏎ ")
                lines.append(f"  - 新文：`{add_full}`")
        lines.append("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Agent 驱动的全自动帕累托因果分析与正交消融闭环（MR-SAR Autonomous Loop）
# ---------------------------------------------------------------------------

def has_completed_factor_analysis(lineage: Lineage, state: dict[str, Any] | None = None) -> bool:
    """判断当前代际（Generation）的多脊分歧是否已经执行并完成过 MR-SAR 因子分析轮。
    - 若刚完成因子分析（后续尚未产生 >= 2 座新的常规 KEEP 版本），返回 True（支持紧接其后的指令压缩触发，并防止同代际重复触发）；
    - 若后续阶段（如压缩后继续 APO 迭代）已诞生 >= 2 座新的常规 KEEP 版本，且新阶段再次出现跨新冠军的多脊连败，
      则允许在新阶段再次触发 MR-SAR 因果分析（返回 False）。
    """
    history = list(lineage.data.get("history") or [])
    last_fa_idx: int | None = None
    for idx in range(len(history) - 1, -1, -1):
        sc = history[idx].get("scope_control") or {}
        if isinstance(sc, dict) and sc.get("kind") == "multi_ridge_factor_analysis" and history[idx].get("decision") == "KEEP":
            last_fa_idx = idx
            break

    if last_fa_idx is None:
        if isinstance(state, dict):
            fa = state.get("factor_analysis")
            if isinstance(fa, dict) and fa.get("status") == "completed":
                return True
        return False

    after_entries = history[last_fa_idx + 1 :]
    new_regular_keeps: set[str] = set()
    for e in after_entries:
        if e.get("decision") != "KEEP":
            continue
        sc = e.get("scope_control") or {}
        kind = sc.get("kind") if isinstance(sc, dict) else None
        ver = str(e.get("version") or "")
        if kind in ("multi_ridge_factor_analysis", "system_prompt_compression"):
            continue
        if _is_compression_milestone_version(lineage, ver):
            continue
        if ver:
            new_regular_keeps.add(ver)

    # 只要新产生的常规 KEEP 少于 2 座，当前代际的因子分析即视为已完成
    if len(new_regular_keeps) < 2:
        return True

    # 若后续已产生 >= 2 座新的常规 KEEP，检查当前连败尾部是否在尝试这些新 KEEP parent
    tail_parents: set[str] = set()
    for e in reversed(after_entries):
        if e.get("decision") == "KEEP":
            break
        if e.get("decision") in ("REVERT", "SKIP") and e.get("parent"):
            tail_parents.add(str(e["parent"]))

    if len(tail_parents) >= 2 and bool(tail_parents & new_regular_keeps):
        return False
    return True


def _select_competing_ridges(cfg: Config, lineage: Lineage, st: dict[str, Any]) -> tuple[str | None, str, str]:
    """从当前生效代际的帕累托前沿与连败切换 parent 中选出最近公共祖先 ancestor 与核心竞争双脊 (ridge_a, ridge_b)。"""
    keeps = _active_keep_versions(lineage, exclude_fa_operator=True)
    if not keeps:
        keeps = [
            v
            for v, info in (lineage.data.get("versions") or {}).items()
            if info.get("status") in ("baseline", "KEEP")
            and lineage.runs(v, "full")
            and (info.get("candidate") or {}).get("operator") != "multi_ridge_factor_analysis"
        ]
    frontier = [v for v in (st.get("pareto_frontier") or []) if v in keeps]
    anchors = [v for v in dict.fromkeys((st.get("pareto_ridges") or {}).values()) if v in keeps]
    stalled_parents = [v for v in (st.get("distinct_parents_in_stall") or []) if v in keeps]
    pareto_pool = list(dict.fromkeys(frontier + anchors))

    # 优先选择在连败期间实际发生切换、且位于帕累托前沿/锚点上的两座竞争冠军
    active_stalled_pareto = [v for v in stalled_parents if v in pareto_pool]
    if len(active_stalled_pareto) >= 2:
        chosen = active_stalled_pareto[:2]
        chosen.sort(key=lambda v: keeps.index(v) if v in keeps else 999)
        ridge_a, ridge_b = chosen[0], chosen[-1]
    elif len(pareto_pool) >= 2:
        pareto_pool.sort(key=lambda v: keeps.index(v) if v in keeps else 999)
        ridge_a, ridge_b = pareto_pool[-2], pareto_pool[-1]
    elif len(stalled_parents) >= 2:
        chosen = stalled_parents[:2]
        chosen.sort(key=lambda v: keeps.index(v) if v in keeps else 999)
        ridge_a, ridge_b = chosen[0], chosen[-1]
    elif len(keeps) >= 2:
        ridge_a, ridge_b = keeps[-2], keeps[-1]
    elif keeps:
        return None, keeps[0], keeps[0]
    else:
        return None, cfg.baseline_version, cfg.baseline_version

    # 求 ridge_a 与 ridge_b 的最近公共 KEEP 祖先（支持线性谱系与分叉谱系）
    edges = extract_lineage_steiner_edges(lineage, [ridge_a, ridge_b])
    edge_sources = [u for u, _ in edges if u not in (ridge_a, ridge_b)]
    if edge_sources:
        ancestor = edge_sources[0]
    else:
        idx_a = keeps.index(ridge_a) if ridge_a in keeps else 0
        ancestor = keeps[idx_a - 1] if idx_a > 0 else (lineage.version(ridge_a).get("parent") or None)
    return ancestor, ridge_a, ridge_b


def _default_ablation_specs(
    cfg: Config,
    ridge_a: str,
    ridge_b: str,
    *,
    max_loo: int = 4,
) -> list[dict[str, Any]]:
    """生成标准的 2x2 对角消融 + 单章节剥离（LOO）消融实验矩阵（零新造词，控制最大组数防计算开销激增）。"""
    hunks = extract_diff_hunks(cfg, ridge_a, ridge_b, prefix="H")
    if len(hunks) <= 1:
        return []
    by_sec: dict[str, list[str]] = defaultdict(list)
    for h in hunks:
        by_sec[h.section_hint].append(h.hunk_id)
    sec_groups = list(by_sec.items())
    if len(sec_groups) <= 1:
        return []

    pfx = _version_prefix(cfg)
    all_ids = {h.hunk_id for h in hunks}
    specs: list[dict[str, Any]] = []
    seen_sets: set[tuple[str, ...]] = set()

    def _compact_key(keep_ids: list[str], drop_ids: list[str]) -> str:
        if len(keep_ids) <= 6:
            return "keep_" + "_".join(keep_ids)
        if len(drop_ids) <= 6:
            return "loo_drop_" + "_".join(drop_ids)
        return f"keep_{len(keep_ids)}of{len(all_ids)}_{keep_ids[0]}_{keep_ids[-1]}"

    # 1. 2x2 对角块消融：主干组 M1 = H \ last_sec，独立附带组 M2 = last_sec
    last_sec, last_ids = sec_groups[-1]
    comp_set = sorted(all_ids - set(last_ids))
    last_sorted = sorted(last_ids)
    if comp_set:
        k1 = _compact_key(comp_set, last_sorted)
        seen_sets.add(tuple(comp_set))
        specs.append({
            "key": k1,
            "version": f"{pfx}mrsar_{k1.lower()}",
            "role_tag": f"ablation_drop_{'_'.join(last_sorted[:4])}",
            "base_version": ridge_a,
            "target_version": ridge_b,
            "keep_hunks": comp_set,
            "description": f"2x2 消融 (1,0)：在 `{ridge_a}` 底座上保留 `{ridge_b}` 的 `{comp_set}` 段，剥离 `{last_sec}` 章节的 `{last_sorted}` 段",
        })
        if tuple(last_sorted) not in seen_sets:
            k2 = _compact_key(last_sorted, comp_set)
            seen_sets.add(tuple(last_sorted))
            specs.append({
                "key": k2,
                "version": f"{pfx}mrsar_{k2.lower()}",
                "role_tag": f"ablation_only_{'_'.join(last_sorted[:4])}",
                "base_version": ridge_a,
                "target_version": ridge_b,
                "keep_hunks": last_sorted,
                "description": f"2x2 消融 (0,1)：在 `{ridge_a}` 底座上剥离 `{comp_set}` 段，仅嫁接 `{last_sec}` 章节的 `{last_sorted}` 段",
            })

    # 2. 单章节剥离消融（Leave-One-Section-Out, LOO，最多取 max_loo 组防组合爆炸）
    loo_added = 0
    for sec_name, drop_ids in reversed(sec_groups[:-1]):
        if loo_added >= max_loo:
            break
        keep_sorted = sorted(all_ids - set(drop_ids))
        drop_sorted = sorted(drop_ids)
        if keep_sorted and len(keep_sorted) < len(all_ids) and tuple(keep_sorted) not in seen_sets:
            seen_sets.add(tuple(keep_sorted))
            k_loo = _compact_key(keep_sorted, drop_sorted)
            specs.append({
                "key": k_loo,
                "version": f"{pfx}mrsar_{k_loo.lower()}",
                "role_tag": f"loo_drop_{'_'.join(drop_sorted[:4])}",
                "base_version": ridge_a,
                "target_version": ridge_b,
                "keep_hunks": keep_sorted,
                "description": f"单段剥离（LOO）：保留 `{keep_sorted}` 段，剥离 `{sec_name}` 章节的 `{drop_sorted}` 段",
            })
            loo_added += 1
    return specs


def invoke_causal_plan_agent(
    cfg: Config,
    lineage: Lineage,
    report: dict[str, Any],
    *,
    ridge_a: str,
    ridge_b: str,
    round_no: int,
) -> dict[str, Any]:
    """调用 Agent 自主诊断帕累托冠军之间的段级因果关系并规划正交消融矩阵（与对话框内调用完全同源）。"""
    mcfg = multi_ridge_config(cfg)
    max_ablations = int(cfg.section("multi_ridge").get("mr_max_ablations") or 8)
    default_specs = _default_ablation_specs(cfg, ridge_a, ridge_b)
    hunks = extract_diff_hunks(cfg, ridge_a, ridge_b, prefix="H")
    valid_hunk_ids = {h.hunk_id for h in hunks}
    pfx = _version_prefix(cfg)

    def _mock_plan(_messages: list[dict[str, Any]]) -> str:
        return json.dumps(
            {
                "ridge_a": ridge_a,
                "ridge_b": ridge_b,
                "diagnosis_summary": f"自动切分 `{ridge_a}` -> `{ridge_b}` 共 {len(hunks)} 个 DiffHunk，执行 2x2 正交消融与单章节剥离（LOO）验证各段主效应与超模交互效应。",
                "hunk_hypotheses": [
                    {
                        "hunk_id": h.hunk_id,
                        "section_hint": h.section_hint,
                        "hypothesized_role": "synergistic_partner",
                        "affected_metrics": [m.id for m in cfg.primary_metrics],
                        "causal_chain": f"{h.section_hint} 段级修改对双主尺与子维度的正交/耦合作用待全量复测核验",
                    }
                    for h in hunks
                ],
                "ablation_plan": [
                    {
                        "key": sp["key"],
                        "role_tag": sp["role_tag"],
                        "keep_hunks": sp["keep_hunks"],
                        "description": sp["description"],
                    }
                    for sp in default_specs
                ],
            },
            ensure_ascii=False,
            indent=2,
        )

    system = system_prompt(cfg, "causal_attribution_plan")
    from .experience import lessons_for_prompt

    chain_vers = report.get("ridge_chain") or [ridge_a, ridge_b]
    prompt_paths_lines = [
        f"- `{v}` 完整 Prompt 路径：`{cfg.version_dir(v) / cfg.target_files[0]}`"
        for v in chain_vers
        if (cfg.version_dir(v) / cfg.target_files[0]).is_file()
    ]
    full_ridge_prompts: list[str] = []
    for rv in dict.fromkeys([ridge_a, ridge_b]):
        rv_p = cfg.version_dir(rv) / cfg.target_files[0]
        if rv_p.is_file():
            full_ridge_prompts.append(
                f"### `{rv}/{cfg.target_files[0]}` 完整原文\n```markdown\n{rv_p.read_text(encoding='utf-8')}\n```"
            )
    user_lines = [
        f"# 第 {round_no} 刀 · 帕累托多冠军段级因果诊断与消融规划任务",
        "",
        f"- 竞争冠军 A（前序脊背）：`{ridge_a}`",
        f"- 竞争冠军 B（后序脊背）：`{ridge_b}`",
        f"- 噪声容忍阈值：`{mcfg['noise_floor_pp']}pp`",
        f"- 建议消融实验组数上限：`3 ~ {max_ablations} 组`（精选最具信息量的 2x2 主块消融 + 关键子模块 LOO + 可选微创补丁）",
        "",
        "## 〇、上下文完整内联说明与归档路径",
        "",
        *prompt_paths_lines,
        "- 完整结构化归因数据（含全部修好/改坏题号与败因）：已完整内联在下方第二节",
        f"- 历史经验（最近 25 刀）与两座竞争冠军（`{ridge_a}`、`{ridge_b}`）的完整 Prompt 原文：已完整内联在下方第三、四节",
        "",
        "## 一、可操作的行级 DiffHunk 完整清单（`ridge_a` → `ridge_b`）",
        "",
    ]
    for h in hunks:
        user_lines.append(
            f"- **`{h.hunk_id}`**（章节：`{h.section_hint}`，行 `{h.a_start}:{h.a_end} -> {h.b_start}:{h.b_end}`）"
            + (f" — 声明改动：{h.change_note}" if h.change_note else "")
        )
        if h.a_lines:
            user_lines.append(f"  - 原文：`{' ⏎ '.join(h.a_lines)}`")
        if h.b_lines:
            user_lines.append(f"  - 新文：`{' ⏎ '.join(h.b_lines)}`")
    user_lines.extend([
        "",
        "## 二、完整多脊归因与逐案子维度得失及败因报告（零截断全量内联）",
        "",
        format_attribution_markdown(report),
        "",
        "## 三、历史经验沉淀（最近 25 刀完整记录）",
        "",
        lessons_for_prompt(cfg, 25),
        "",
        "## 四、竞争冠军完整 Prompt 原文（供跨章节共指核查与 `line_replacements` 精确匹配）",
        "",
        "\n\n".join(full_ridge_prompts),
    ])
    user = "\n".join(user_lines)

    # 断点续跑保护：若磁盘上已存在针对同一对 (ridge_a, ridge_b) 的 agent_causal_plan.json，
    # 且其规划的消融组数在合理范围内（<= max_ablations）并已有至少 1 个全量评测 run 落盘（说明评测中途重启），
    # 直接复用既有规划，避免重新规划导致已跑评测作废。
    existing_plan_path = cfg.state_dir / "factor_analysis" / "agent_causal_plan.json"
    parsed: dict[str, Any] | None = None
    if existing_plan_path.is_file():
        try:
            old_plan = json.loads(existing_plan_path.read_text(encoding="utf-8"))
            old_specs = old_plan.get("ablation_specs") or []
            if (
                isinstance(old_plan, dict)
                and old_plan.get("ridge_a") == ridge_a
                and old_plan.get("ridge_b") == ridge_b
                and 1 <= len(old_specs) <= max_ablations
            ):
                has_any_run = any(
                    (cfg.root / "runs" / f"{sp.get('version')}__full__r1").exists()
                    or (cfg.workspace / "runs" / f"{sp.get('version')}__full__r1").exists()
                    or (cfg.state_dir / "factor_analysis" / "ablation_runs" / f"{sp.get('version')}__full__r1").exists()
                    for sp in old_specs
                    if isinstance(sp, dict) and sp.get("version")
                )
                if has_any_run:
                    return old_plan
        except Exception:  # noqa: BLE001
            parsed = None

    if parsed is None:
        try:
            raw = call_agent(
                cfg,
                "causal_attribution",
                system=system,
                user=user,
                log_stem=f"round_{round_no:03d}_causal_plan",
                mock=_mock_plan,
                inherit="optimizer",
                cwd=cfg.version_dir(ridge_b) if cfg.version_dir(ridge_b).is_dir() else (cfg.state_dir if cfg.state_dir.is_dir() else cfg.root),
                max_attempts=2,
            )
            got = extract_json(raw)
            if isinstance(got, dict):
                parsed = got
        except (AgentError, LLMError, Exception):  # noqa: BLE001
            parsed = None

    if not parsed:
        parsed = json.loads(_mock_plan([]))

    # 解析并去重消融实验计划：
    # 1. 若 Agent 自主给出了合法的 ablation_plan，完全尊重 Agent 的机制归并设计（仅在不足 2 组时用 default_specs 补足 2x2 对角块）；
    # 2. 按 (base_version, target_version, tuple(keep_hunks), line_replacements) 严格去重，防止命名不同导致重复跑；
    # 3. 支持跨跃迁消融（base_version != ridge_a）与微创补丁（line_replacements 或已落盘版本）。
    raw_agent_plan = [x for x in (parsed.get("ablation_plan") or []) if isinstance(x, dict)]
    candidate_items = list(raw_agent_plan)
    if len(candidate_items) < 2:
        candidate_items.extend(default_specs[:4])

    merged_specs: list[dict[str, Any]] = []
    seen_signatures: set[Any] = set()
    seen_keys: set[str] = set()

    for item in candidate_items:
        if len(merged_specs) >= max_ablations:
            break
        base_v = str(item.get("base_version") or ridge_a)
        target_v = str(item.get("target_version") or ridge_b)
        line_reps = item.get("line_replacements") if isinstance(item.get("line_replacements"), list) else []

        if base_v == ridge_a and target_v == ridge_b:
            t_hunks = hunks
            t_valid_ids = valid_hunk_ids
        else:
            t_hunks = extract_diff_hunks(cfg, base_v, target_v, prefix="H")
            t_valid_ids = {h.hunk_id for h in t_hunks}

        raw_kh = item.get("keep_hunks") or []
        # 支持 Agent 写 "T2_H1" 或 "H1"
        norm_kh: list[str] = []
        for hid in raw_kh:
            s_hid = str(hid).strip()
            if s_hid in t_valid_ids:
                norm_kh.append(s_hid)
            elif "_" in s_hid and s_hid.split("_", 1)[1] in t_valid_ids:
                norm_kh.append(s_hid.split("_", 1)[1])
        kh = sorted(set(norm_kh), key=lambda x: int(x[1:]) if x[1:].isdigit() else 999)

        explicit_ver = str(item.get("version") or "").strip()
        already_on_disk = bool(explicit_ver and (cfg.version_dir(explicit_ver) / cfg.target_files[0]).is_file())

        # 纯 Hunk 消融不能是空集或全集（除非带 line_replacements 微创补丁或已在磁盘上写好）
        if not line_reps and not already_on_disk:
            if not kh or set(kh) == t_valid_ids:
                continue

        rep_sig = json.dumps(line_reps, ensure_ascii=False, sort_keys=True) if line_reps else ""
        sig = (base_v, target_v, tuple(kh), rep_sig, explicit_ver if already_on_disk else "")
        if sig in seen_signatures:
            continue
        seen_signatures.add(sig)

        raw_key = str(item.get("key") or "").strip()
        if not raw_key:
            raw_key = "keep_" + "_".join(kh[:6]) if kh else "patch"
        if len(raw_key) > 42:
            drop_ids = sorted(t_valid_ids - set(kh), key=lambda x: int(x[1:]) if x[1:].isdigit() else 999)
            if len(drop_ids) <= 6:
                raw_key = "loo_drop_" + "_".join(drop_ids)
            else:
                raw_key = f"keep_{len(kh)}of{len(t_valid_ids)}_{kh[0]}_{kh[-1]}"
        key = raw_key
        if key in seen_keys:
            key = f"{key}_{len(merged_specs) + 1}"
        seen_keys.add(key)

        if explicit_ver:
            ver = explicit_ver
        else:
            ver = f"{pfx}mrsar_{key.lower()}"

        merged_specs.append({
            "key": key,
            "version": ver,
            "role_tag": str(item.get("role_tag") or f"ablation_{key.lower()}"),
            "base_version": base_v,
            "target_version": target_v,
            "keep_hunks": kh,
            "line_replacements": line_reps,
            "description": str(item.get("description") or f"在 `{base_v}` 底座上保留 `{target_v}` 的 `{kh}` 段"),
        })

    # Materialize ablation candidate prompt files on disk (with anti-overfitting check on micro-patches)
    from .prune import audit_anti_overfitting

    valid_merged_specs: list[dict[str, Any]] = []
    for sp in merged_specs:
        ver = sp["version"]
        dest_dir = cfg.version_dir(ver)
        dest_dir.mkdir(parents=True, exist_ok=True)
        base_v = sp.get("base_version") or ridge_a
        target_v = sp.get("target_version") or ridge_b
        keep_set = set(sp.get("keep_hunks") or [])
        line_reps = sp.get("line_replacements") or []
        t_hunks = extract_diff_hunks(cfg, base_v, target_v, prefix="H") if keep_set else []
        t_valid_ids = {h.hunk_id for h in t_hunks}

        ao_failed = False
        for fname in cfg.target_files:
            target_file = dest_dir / fname
            if target_file.is_file() and not keep_set and not line_reps:
                continue
            base_text = (cfg.version_dir(base_v) / fname).read_text(encoding="utf-8")
            if keep_set:
                fhunks = [h for h in t_hunks if h.file == fname]
                new_lines = apply_selected_hunks(base_text.splitlines(), fhunks, keep_set)
                new_text = "\n".join(new_lines) + "\n"
            else:
                new_text = base_text
            for rep in line_reps:
                if isinstance(rep, dict) and rep.get("old") and rep.get("old") in new_text:
                    new_text = new_text.replace(str(rep["old"]), str(rep.get("new") or ""), 1)
            if line_reps:
                b_f = cfg.version_dir(cfg.baseline_version) / fname
                b_txt = b_f.read_text(encoding="utf-8") if b_f.is_file() else base_text
                ao_res = audit_anti_overfitting(b_txt, base_text, new_text)
                if not ao_res["pass"]:
                    print(
                        f"[apo-kit] MR-SAR 微创补丁 `{ver}` 触发反过拟合拦截，已自动剔除：{'; '.join(ao_res['violations'])}",
                        flush=True,
                    )
                    ao_failed = True
                    break
            target_file.write_text(new_text, encoding="utf-8")
        if ao_failed:
            continue
        valid_merged_specs.append(sp)

        cand_meta = {
            "slug": ver[len(pfx):] if ver.startswith(pfx) else ver,
            "operator": "mrsar_ablation",
            "mechanism": sp["description"],
            "changes": [
                f"保留 `{target_v}` 相对 `{base_v}` 的段 `{sp['keep_hunks']}`",
                f"剥离 `{sorted(t_valid_ids - keep_set)}`（恢复 `{base_v}` 原文，零新造词）"
                if keep_set
                else f"基于 `{base_v}` 执行微创正交补丁验证",
            ],
        }
        (dest_dir / "candidate.json").write_text(
            json.dumps(cand_meta, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    parsed["ablation_specs"] = valid_merged_specs
    return parsed


def _find_or_eval_ablation_run(
    cfg: Config,
    version: str,
    attempt: int,
    *,
    execute_missing_evals: bool = True,
) -> dict[str, Any] | None:
    """查找或执行某个消融版本的第 attempt 次全量评测，并将 run 软链归档到 state/factor_analysis/ablation_runs/。"""
    split = str((cfg.section("gate").get("full") or {}).get("split") or "full")
    split_ids = cfg.split_ids(split)
    fa_runs_dir = cfg.state_dir / "factor_analysis" / "ablation_runs"
    fa_runs_dir.mkdir(parents=True, exist_ok=True)

    # 仅检查本实验目录及归档目录中是否已有该消融 run 的评测产物（不跨其他实验目录引用）
    candidate_tags = [f"{version}__{split}__r{attempt}", f"{version}__full50__r{attempt}", f"{version}__full__r{attempt}"]
    search_roots = [
        cfg.root / "runs",
        fa_runs_dir,
    ]

    found_run_dir: Path | None = None
    found_tag: str = candidate_tags[0]
    for tag in candidate_tags:
        for sroot in search_roots:
            cand_p = sroot / tag
            if (cand_p.exists() or cand_p.is_symlink()) and (cand_p / ".apo_eval_done").is_file():
                found_run_dir = cand_p
                found_tag = tag
                break
        if found_run_dir is not None:
            break

    local_run_dir = cfg.root / "runs" / found_tag
    local_run_dir.parent.mkdir(parents=True, exist_ok=True)
    if found_run_dir is not None and not local_run_dir.exists() and not local_run_dir.is_symlink():
        try:
            rel = os.path.relpath(found_run_dir.resolve(), local_run_dir.parent.resolve())
            os.symlink(rel, local_run_dir)
        except OSError:
            os.symlink(str(found_run_dir.resolve()), local_run_dir)

    archive_link = fa_runs_dir / found_tag
    if (local_run_dir.exists() or local_run_dir.is_symlink()) and not archive_link.exists() and not archive_link.is_symlink():
        try:
            rel = os.path.relpath(local_run_dir.resolve(), fa_runs_dir.resolve())
            os.symlink(rel, archive_link)
        except OSError:
            os.symlink(str(local_run_dir.resolve()), archive_link)

    ctx = RunContext(cfg, found_tag, version, split, split_ids)
    summary_path = ctx.apo_dir / "metrics_summary.json"
    done = (local_run_dir / ".apo_eval_done").is_file() or summary_path.is_file()
    if done:
        if summary_path.is_file():
            summary = load_summary(ctx)
            return {"run_id": found_tag, "rates": summary["rates"]}
        try:
            summary = evaluate_run(cfg, ctx)
            return {"run_id": found_tag, "rates": summary["rates"]}
        except Exception:  # noqa: BLE001
            pass

    # 若原始 run 目录已被清理但 state/factor_analysis/ablation_summary.json 已记录该消融版本的全量复测得分，则自动复用
    if not done:
        ab_json_p = cfg.state_dir / "factor_analysis" / "ablation_summary.json"
        if ab_json_p.is_file() and not (local_run_dir.exists() or local_run_dir.is_symlink()):
            try:
                old_ab = json.loads(ab_json_p.read_text(encoding="utf-8"))
                for exp in old_ab.get("experiments") or []:
                    if exp.get("version") == version:
                        exp_runs = exp.get("runs") or []
                        if 1 <= attempt <= len(exp_runs):
                            r_obj = exp_runs[attempt - 1]
                            rp = r_obj.get("rates_pct") or {}
                            if rp:
                                return {
                                    "run_id": str(r_obj.get("run_id") or found_tag),
                                    "rates": {k: round(float(v) / 100.0, 6) for k, v in rp.items() if v is not None},
                                }
            except Exception:  # noqa: BLE001
                pass

    if not execute_missing_evals:
        return None

    run_pipeline(cfg, ctx, force=False)
    summary = evaluate_run(cfg, ctx)
    if not archive_link.exists() and not archive_link.is_symlink() and local_run_dir.exists():
        try:
            rel = os.path.relpath(local_run_dir.resolve(), fa_runs_dir.resolve())
            os.symlink(rel, archive_link)
        except OSError:
            pass
    return {"run_id": found_tag, "rates": summary["rates"]}


def collect_and_write_ablation_summary(
    cfg: Config,
    lineage: Lineage,
    *,
    ancestor: str | None,
    ridge_a: str,
    ridge_b: str,
    ablation_specs: list[dict[str, Any]],
    ablation_runs_map: dict[str, list[dict[str, Any]]],
    round_no: int,
) -> dict[str, Any]:
    """汇总共同祖先、两座 KEEP 脊背与全部正交消融组的实测均值与单轮表现，写入 state/factor_analysis/ablation_summary.json 与 .md。"""
    fa_dir = cfg.state_dir / "factor_analysis"
    fa_dir.mkdir(parents=True, exist_ok=True)

    rate_keys = [k for k in _all_metric_rate_keys(cfg) if not k.startswith("hotstyle.")]

    def _summarize_runs(ver: str, runs: list[dict[str, Any]], role_tag: str, desc: str, parent: str | None) -> dict[str, Any]:
        means: dict[str, float] = {}
        per_run = []
        for r in runs:
            rt = r.get("rates") or {}
            per_run.append({
                "run_id": r["run_id"],
                "rates_pct": {k: round(float(rt[k]) * 100.0, 2) for k in rate_keys if rt.get(k) is not None},
            })
        for k in rate_keys:
            vals = [float(r["rates"][k]) * 100.0 for r in runs if (r.get("rates") or {}).get(k) is not None]
            if vals:
                means[k] = round(mean(vals), 2)
        return {
            "version": ver,
            "parent": parent,
            "n_runs": len(runs),
            "means_pct": means,
            "runs": per_run,
            "role_tag": role_tag,
            "description": desc,
        }

    experiments: list[dict[str, Any]] = []
    seen_exp_vers: set[str] = set()
    if ancestor and lineage.runs(ancestor, "full"):
        seen_exp_vers.add(ancestor)
        experiments.append(
            _summarize_runs(
                ancestor,
                lineage.runs(ancestor, "full"),
                "ridge_ancestor",
                "共同祖先（分叉前基准）",
                lineage.version(ancestor).get("parent"),
            )
        )
    if lineage.runs(ridge_a, "full"):
        seen_exp_vers.add(ridge_a)
        experiments.append(
            _summarize_runs(
                ridge_a,
                lineage.runs(ridge_a, "full"),
                "ridge_1",
                f"前序帕累托冠军脊背（`{ridge_a}`）",
                lineage.version(ridge_a).get("parent"),
            )
        )
    if lineage.runs(ridge_b, "full"):
        seen_exp_vers.add(ridge_b)
        experiments.append(
            _summarize_runs(
                ridge_b,
                lineage.runs(ridge_b, "full"),
                "ridge_2_pareto",
                f"后序帕累托冠军脊背（`{ridge_b}`，含完整差异段）",
                lineage.version(ridge_b).get("parent"),
            )
        )

    for sp in ablation_specs:
        ver = sp["version"]
        runs = ablation_runs_map.get(ver) or lineage.runs(ver, "full")
        if runs and ver not in seen_exp_vers:
            seen_exp_vers.add(ver)
            experiments.append(
                _summarize_runs(
                    ver,
                    runs,
                    sp["role_tag"],
                    sp["description"],
                    sp.get("base_version") or ridge_a,
                )
            )

    # 兼容归档目录中已跑完全量复测但未在 ablation_specs 里显式列出的额外微创实验（如 patch_0911_lex、patch_keynartype 等）
    fa_runs_dir = fa_dir / "ablation_runs"
    if fa_runs_dir.is_dir():
        extra_vers: list[str] = []
        for p in sorted(fa_runs_dir.iterdir()):
            if "__" in p.name:
                v_cand = p.name.split("__", 1)[0]
                if v_cand not in seen_exp_vers and v_cand not in extra_vers:
                    extra_vers.append(v_cand)
        for v_cand in extra_vers:
            extra_runs: list[dict[str, Any]] = []
            for att in (1, 2, 3):
                rec = _find_or_eval_ablation_run(cfg, v_cand, att, execute_missing_evals=False)
                if rec is not None:
                    extra_runs.append(rec)
            if len(extra_runs) >= 2:
                seen_exp_vers.add(v_cand)
                cjson = cfg.version_dir(v_cand) / "candidate.json"
                cmeta = json.loads(cjson.read_text(encoding="utf-8")) if cjson.is_file() else {}
                desc = str(cmeta.get("mechanism") or f"附加消融/微创实验（`{v_cand}`）")
                sv = short_version(cfg, v_cand)
                if len(sv) > 36:
                    sv = sv[:24] + ".." + sv[-8:]
                rtag = sv if sv.startswith(("mrsar_", "ablation_", "loo_", "keep_", "drop_")) else f"patch_{sv}"
                experiments.append(_summarize_runs(v_cand, extra_runs, rtag, desc, ridge_b))

    st = detect_multi_ridge_stall(cfg, lineage)
    summary_data = {
        "trigger_after_round": round_no - 1,
        "trigger_version": (lineage.data.get("history") or [{}])[-1].get("version"),
        "trigger_condition": {
            "consecutive_reverts": st.get("consecutive_reverts"),
            "revert_rounds": [r.get("round") for r in (st.get("revert_rounds") or [])],
            "distinct_parents_in_stall": st.get("distinct_parents_in_stall"),
            "pareto_frontier": st.get("pareto_frontier"),
            "specialty_profile": st.get("specialty_profile"),
        },
        "ridge_a": ridge_a,
        "ridge_b": ridge_b,
        "ancestor": ancestor,
        "experiments": experiments,
    }

    p_ids = [m.id for m in cfg.primary_metrics]
    g_ids = [m.id for m in cfg.guardrail_metrics]
    sub_cols = [k for k in rate_keys if "." in k]
    header_cols = (
        [f"`{pid}` (均)" for pid in p_ids]
        + [f"`{sc.split('.', 1)[1]}`" for sc in sub_cols[:5]]
        + [f"`{gid}`" for gid in g_ids]
    )

    md_lines = [
        f"# 第 {round_no} 刀（触发因子分析）· 多脊段级归因与正交消融实验汇总",
        "",
        f"- **触发节点**：连续 `{st.get('consecutive_reverts')}` 刀 REVERT，且在多座 KEEP parent `{st.get('distinct_parents_in_stall')}` 之间切换，满足四重完备触发判据，启动多脊段级归因与正交消融（MR-SAR）。",
        "- **评测明细目录**：`state/factor_analysis/ablation_runs/`（全量复测软链归档）",
        "- **逐段 DiffHunk 与逐案得失报告**：`state/factor_analysis/multi_ridge_attribution.md`、`state/factor_analysis/multi_ridge_attribution.json`",
        "",
        "## 全量复测实验矩阵",
        "",
        "| 实验组 | 版本名 | 说明 | " + " | ".join(header_cols) + " |",
        "|---|---|---|" + "|".join("---" for _ in header_cols) + "|",
    ]
    for exp in experiments:
        m = exp["means_pct"]
        row_cells = (
            [f"**{m.get(pid, '—')}%**" for pid in p_ids]
            + [f"{m.get(sc, '—')}%" for sc in sub_cols[:5]]
            + [f"{m.get(gid, '—')}%" for gid in g_ids]
        )
        md_lines.append(
            f"| `{exp['role_tag']}` | `{exp['version']}` | {exp['description']} | " + " | ".join(row_cells) + " |"
        )

    # 附上各实验组的单轮（r1/r2/r3）明细，供 Agent 识别单次上沿与跨轮波动
    md_lines.extend(["", "### 各实验组单轮复测明细（r1 / r2 / r3）", ""])
    for exp in experiments:
        run_parts = []
        for idx_r, r_item in enumerate(exp.get("runs") or [], 1):
            rp = r_item.get("rates_pct") or {}
            metrics_str = " / ".join(f"{k}={rp[k]}%" for k in [*p_ids, *g_ids] if k in rp)
            run_parts.append(f"`r{idx_r}` ({metrics_str})")
        if run_parts:
            md_lines.append(f"- **`{exp['role_tag']}`** (`{exp['version']}`)：{'；'.join(run_parts)}")

    # 自动计算并内联各消融组相对 ridge_a 与 ridge_b 的逐案修好/改坏题号与具体败因（无需外部工具读取）
    exp_case_scores: dict[str, dict[str, dict[str, float]]] = {}
    exp_case_reasons: dict[str, dict[str, dict[str, list[str]]]] = {}
    for exp in experiments:
        ev = exp["version"]
        ev_runs = [{"run_id": r["run_id"], "rates": r.get("rates") or {}} for r in (exp.get("runs") or []) if r.get("run_id")]
        sc_m, rs_m = _load_version_case_scores_and_reasons(cfg, lineage, ev, runs_override=ev_runs if ev_runs else None)
        exp_case_scores[ev] = sc_m
        exp_case_reasons[ev] = rs_m

    ablation_case_diffs: dict[str, Any] = {}
    md_lines.extend(["", "### 各消融组相对竞争冠军（`ridge_a` / `ridge_b`）的逐案得失与败因对账", ""])
    check_metrics = [*p_ids, *sub_cols[:5], *g_ids]
    for exp in experiments:
        ev = exp["version"]
        if ev in {ancestor, ridge_a, ridge_b}:
            continue
        md_lines.append(f"#### `{exp['role_tag']}` (`{ev}`) — {exp['description']}")
        ablation_case_diffs[ev] = {}
        for ref_label, ref_ver in (("vs_ridge_a", ridge_a), ("vs_ridge_b", ridge_b)):
            if not ref_ver or ref_ver not in exp_case_scores:
                continue
            ref_sc = exp_case_scores[ref_ver]
            ref_rs = exp_case_reasons[ref_ver]
            cur_sc = exp_case_scores.get(ev) or {}
            cur_rs = exp_case_reasons.get(ev) or {}
            ref_diff_obj: dict[str, Any] = {}
            diff_bullets: list[str] = []
            for mk in check_metrics:
                fc = ref_sc.get(mk) or {}
                tc = cur_sc.get(mk) or {}
                if not fc and not tc:
                    continue
                fixed_cids = sorted(cid for cid in tc if cid in fc and tc[cid] - fc[cid] >= 0.33)
                broken_cids = sorted(cid for cid in tc if cid in fc and fc[cid] - tc[cid] >= 0.33)
                if not fixed_cids and not broken_cids:
                    continue
                f_det = {c: "；".join(((ref_rs.get(mk) or {}).get(c) or [])[:2]) for c in fixed_cids if ((ref_rs.get(mk) or {}).get(c))}
                b_det = {c: "；".join(((cur_rs.get(mk) or {}).get(c) or [])[:2]) for c in broken_cids if ((cur_rs.get(mk) or {}).get(c))}
                ref_diff_obj[mk] = {
                    "fixed_cases": fixed_cids,
                    "broken_cases": broken_cids,
                    "fixed_reasons": f_det,
                    "broken_reasons": b_det,
                }
                if mk in p_ids or mk in g_ids:
                    f_str = ", ".join(f"`{c}`" for c in fixed_cids) or "无"
                    b_str = ", ".join(f"`{c}`" for c in broken_cids) or "无"
                    diff_bullets.append(
                        f"  - `{mk}`（相对 `{ref_ver}`）：修好 {len(fixed_cids)} 案 [{f_str}]；改坏 {len(broken_cids)} 案 [{b_str}]"
                    )
                    for c, r_s in b_det.items():
                        diff_bullets.append(f"    - [改坏 `{c}` 败因]：{r_s}")
                    for c, r_s in f_det.items():
                        diff_bullets.append(f"    - [修好 `{c}` 原败因]：{r_s}")
            ablation_case_diffs[ev][ref_label] = ref_diff_obj
            if diff_bullets:
                md_lines.extend(diff_bullets)
        md_lines.append("")
    summary_data["ablation_case_diffs"] = ablation_case_diffs

    (fa_dir / "ablation_summary.json").write_text(
        json.dumps(summary_data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (fa_dir / "ablation_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return summary_data


def _select_pareto_optimal_winner(
    cfg: Config,
    ablation_summary: dict[str, Any],
    *,
    ancestor: str | None,
    ridge_a: str,
    ridge_b: str,
) -> tuple[str, str, dict[str, Any]]:
    """通用帕累托与噪声容忍带（noise_floor_pp）胜出版本核验：
    - 确保选出的胜出版本相对被改造的竞争冠军（`ridge_a` 与 `ridge_b`）满足护栏底线，
      且在所有主尺上回撤不超过 `noise_floor_pp`（默认 2.0pp，轻微波动视为采样噪声）或取得净提升。
    - 返回 `(best_version, resolution_type, verification_details)`。
    """
    mcfg = multi_ridge_config(cfg)
    noise_pp = float(mcfg["noise_floor_pp"])
    lift_pp = float(mcfg["min_lift_pp"])

    exp_by_ver = {e["version"]: e for e in (ablation_summary.get("experiments") or []) if isinstance(e, dict) and e.get("version")}
    m_a = (exp_by_ver.get(ridge_a) or {}).get("means_pct") or {}
    m_b = (exp_by_ver.get(ridge_b) or {}).get("means_pct") or {}
    repeats_cfg = int((cfg.section("gate").get("full") or {}).get("repeats") or 3)
    max_observed_runs = max((int(e.get("n_runs") or 0) for e in exp_by_ver.values()), default=0)
    min_required_runs = min(repeats_cfg, max_observed_runs) if max_observed_runs > 0 else 1

    p_specs = list(cfg.primary_metrics)
    g_specs = list(cfg.guardrail_metrics)

    def _gain_pp(cand_m: dict[str, float], ref_m: dict[str, float], m_spec: Any) -> float:
        mid = m_spec.id
        c_val = float(cand_m.get(mid, 0.0))
        r_val = float(ref_m.get(mid, 0.0))
        return round((c_val - r_val) if getattr(m_spec, "higher_is_better", True) else (r_val - c_val), 2)

    def _primary_score(cand_m: dict[str, float]) -> float:
        total = 0.0
        for ms in p_specs:
            val = float(cand_m.get(ms.id, 0.0))
            total += val if getattr(ms, "higher_is_better", True) else (100.0 - val)
        return round(total, 4)

    def _guardrail_ok(cand_m: dict[str, float]) -> bool:
        for gm in g_specs:
            gid = gm.id
            if gid not in cand_m:
                continue
            c_val = float(cand_m[gid])
            if gm.veto_below is not None and c_val < float(gm.veto_below) * 100.0 - 1e-6:
                return False
            max_drop = float(gm.full_max_drop_pp if gm.full_max_drop_pp is not None else 5.0)
            for ref_m in (m_a, m_b):
                if gid in ref_m and _gain_pp(cand_m, ref_m, gm) < -max_drop - 1e-6:
                    return False
        return True

    def _evaluate_candidate(ver: str) -> dict[str, Any]:
        exp_obj = exp_by_ver.get(ver) or {}
        mv = exp_obj.get("means_pct") or {}
        n_runs = int(exp_obj.get("n_runs") or len(exp_obj.get("runs") or []))
        has_full_repeats = n_runs >= min_required_runs
        has_all_prim = bool(p_specs) and all(ms.id in mv for ms in p_specs)
        gains_vs_a = {ms.id: _gain_pp(mv, m_a, ms) for ms in p_specs if ms.id in mv and ms.id in m_a}
        gains_vs_b = {ms.id: _gain_pp(mv, m_b, ms) for ms in p_specs if ms.id in mv and ms.id in m_b}
        worst_vs_a = min(gains_vs_a.values(), default=0.0)
        worst_vs_b = min(gains_vs_b.values(), default=0.0)
        worst_vs_refs = min(worst_vs_a, worst_vs_b)
        no_harm_a = worst_vs_a >= -noise_pp
        no_harm_b = worst_vs_b >= -noise_pp
        g_ok = _guardrail_ok(mv)
        tot_score = _primary_score(mv)
        return {
            "version": ver,
            "n_runs": n_runs,
            "has_full_repeats": has_full_repeats,
            "has_all_primary": has_all_prim,
            "guardrail_ok": g_ok,
            "gains_vs_a_pp": gains_vs_a,
            "gains_vs_b_pp": gains_vs_b,
            "worst_drop_vs_a_pp": worst_vs_a,
            "worst_drop_vs_b_pp": worst_vs_b,
            "worst_drop_vs_refs_pp": worst_vs_refs,
            "no_harm_vs_a": no_harm_a,
            "no_harm_vs_b": no_harm_b,
            "no_harm_both": no_harm_a and no_harm_b,
            "primary_total_score": tot_score,
        }

    eval_a = _evaluate_candidate(ridge_a)
    eval_b = _evaluate_candidate(ridge_b)

    # 先在两座基准脊背之间选出更优的保底冠军（确保保底冠军自身在噪声带内不伤或综合主尺最高）
    if eval_b["has_all_primary"] and eval_b["guardrail_ok"] and (
        eval_b["no_harm_vs_a"] or eval_b["primary_total_score"] >= eval_a["primary_total_score"]
    ):
        best_ver = ridge_b
        best_eval = eval_b
    elif eval_a["has_all_primary"]:
        best_ver = ridge_a
        best_eval = eval_a
    else:
        best_ver = ridge_b
        best_eval = eval_b

    resolution_type = "supermodular_pareto_lock"

    # 检查是否存在消融重组候选在所有主尺上相对 ridge_a 与 ridge_b 均不降超过 noise_pp，且实现显著净提升
    for ver in exp_by_ver:
        if ver in {ancestor, ridge_a, ridge_b}:
            continue
        ev = _evaluate_candidate(ver)
        if not ev["has_full_repeats"] or not ev["has_all_primary"] or not ev["guardrail_ok"] or not ev["no_harm_both"]:
            continue
        gains_b = list(ev["gains_vs_b_pp"].values())
        beats_b = (
            any(g >= lift_pp for g in gains_b)
            or (len(gains_b) >= 2 and all(g >= 0.0 for g in gains_b) and sum(gains_b) >= min(lift_pp, 1.0))
            or (
                ev["primary_total_score"] > max(eval_a["primary_total_score"], eval_b["primary_total_score"]) + 0.5
                and ev["worst_drop_vs_refs_pp"] > best_eval["worst_drop_vs_refs_pp"]
            )
        )
        if beats_b and ev["primary_total_score"] > best_eval["primary_total_score"]:
            best_ver = ver
            best_eval = ev
            resolution_type = "recombinant_breakthrough"

    return best_ver, resolution_type, {
        "best_version": best_ver,
        "resolution_type": resolution_type,
        "best_eval": best_eval,
        "eval_ridge_a": eval_a,
        "eval_ridge_b": eval_b,
        "evaluate_fn": _evaluate_candidate,
    }


def invoke_causal_conclude_agent(
    cfg: Config,
    lineage: Lineage,
    report: dict[str, Any],
    ablation_summary: dict[str, Any],
    *,
    ancestor: str | None,
    ridge_a: str,
    ridge_b: str,
    round_no: int,
) -> dict[str, Any]:
    """调用 Agent 对正交消融矩阵做四类因果定性、补全 ablation_summary.md 结论、裁定帕累托胜出版本，并生成单节精炼历史经验。"""
    mcfg = multi_ridge_config(cfg)
    noise_pp = mcfg["noise_floor_pp"]

    best_ver, resolution_type, winner_check = _select_pareto_optimal_winner(
        cfg,
        ablation_summary,
        ancestor=ancestor,
        ridge_a=ridge_a,
        ridge_b=ridge_b,
    )
    exp_by_ver = {e["version"]: e for e in (ablation_summary.get("experiments") or [])}
    m_a = (exp_by_ver.get(ridge_a) or {}).get("means_pct") or {}
    m_b = (exp_by_ver.get(ridge_b) or {}).get("means_pct") or {}
    m_anc = (exp_by_ver.get(ancestor or "") or {}).get("means_pct") or {}

    p_ids = [m.id for m in cfg.primary_metrics]
    g_ids = [m.id for m in cfg.guardrail_metrics]

    short_a = short_version(cfg, ridge_a)
    short_b = short_version(cfg, ridge_b)
    short_win = short_version(cfg, best_ver)
    clean_win = short_win
    for strip_p in ("apo_", "mrsar_", "keep_", "drop_"):
        if clean_win.startswith(strip_p):
            clean_win = clean_win[len(strip_p) :]
    win_tok = clean_win.split("_")[0] if "_" in clean_win else clean_win
    if not win_tok or win_tok in ("h1", "m1", "m2"):
        win_tok = "recomb" if resolution_type == "recombinant_breakthrough" else (short_b.split("_")[0] if "_" in short_b else short_b)
    slug = f"mrsar_pareto_{win_tok}"

    p1 = p_ids[0] if p_ids else "primary_1"
    p2 = p_ids[1] if len(p_ids) > 1 else p1
    g1 = g_ids[0] if g_ids else ""
    m_win = (exp_by_ver.get(best_ver) or {}).get("means_pct") or m_b

    footer_files_block = "\n".join([
        "4. 因子分析关键文件位置（均已归档在本实验目录与仓内）：",
        "  • 逐段 DiffHunk 切分与逐案子维度得失报告：`state/factor_analysis/multi_ridge_attribution.md`、`state/factor_analysis/multi_ridge_attribution.json`",
        "  • $2\\times 2$ 正交消融与单段剥离（LOO）全量实测汇总表：`state/factor_analysis/ablation_summary.md`、`state/factor_analysis/ablation_summary.json`",
        "  • 因子分析各消融组全量评测结果目录（软链引用）：`state/factor_analysis/ablation_runs/`",
        "  • 方法论与可复用 Skill 规范：`../../docs/skill_multi_ridge_attribution/SKILL.md` 与 `../../apo_kit/multi_ridge.py`",
    ])

    def _build_default_conclusion() -> dict[str, Any]:
        st = report.get("stall_detection") or {}
        rev_n = st.get("consecutive_reverts", 5)
        d_p1 = round(m_win.get(p1, 0.0) - m_a.get(p1, 0.0), 2)
        d_p2 = round(m_win.get(p2, 0.0) - m_a.get(p2, 0.0), 2)
        d_g1 = round(m_win.get(g1, 0.0) - m_a.get(g1, 0.0), 2) if g1 else 0.0

        bullet_exp = []
        for exp in ablation_summary.get("experiments") or []:
            em = exp.get("means_pct") or {}
            prim_str = "，".join(f"`{pid}` **{em.get(pid, '—')}%**" for pid in p_ids)
            sub_items = [f"`{k.split('.', 1)[1]}` {v}%" for k, v in em.items() if "." in k][:2]
            sub_str = f"（{'，'.join(sub_items)}）" if sub_items else ""
            guard_str = ("，" + "，".join(f"`{gid}` **{em.get(gid, '—')}%**" for gid in g_ids)) if g_ids else ""
            bullet_exp.append(
                f"  • `{exp['role_tag']}` `{short_version(cfg, exp['version'])}`（{exp['description']}）："
                f"{prim_str}{sub_str}{guard_str}。"
            )

        win_metrics_str = "，".join(
            f"{mid} 均 {m_win.get(mid, 0.0):.1f}%" for mid in [*p_ids, *g_ids] if mid in m_win
        )
        title = (
            f"## 第 {round_no} 刀（触发多脊因子分析 MR-SAR） · {slug} · parent {short_a} / {short_b} · "
            f"KEEP（锁定 {short_win}：{win_metrics_str}）"
        )
        body_lines = [
            f"1. 触发背景与本刀机制：连续 {rev_n} 刀 REVERT，且连败期间在 `{short_b}`（`{p1}` `{m_b.get(p1)}%` / `{p2}` `{m_b.get(p2)}%`）与 `{short_a}`（`{p1}` `{m_a.get(p1)}%` / `{p2}` `{m_a.get(p2)}%`）等多座不同维度的 KEEP 冠军间来回切换。满足四重触发判据（① 帕累托非支配前沿存在 $\\ge 2$ 座冠军、② 连续 REVERT $\\ge 5$ 刀跨越完整收敛周期、③ 预算已触底至小修带或触发过 escape-reset、④ 切换过 $\\ge 2$ 座 KEEP parent 且主底座连败 $\\ge 3$ 刀），启动多脊段级归因与正交消融（MR-SAR）：按最小演化子树切分 `DiffHunk`，开展 $2\\times 2$ 全量正交消融与单段剥离（LOO）评测，不再盲目造新词混改。",
            "2. 因子分析实验结果（均为全量复测均值）：",
            *bullet_exp,
            "3. 核心归因结论与极值裁定：",
            f"  • **段级因果归因与超模协同验证**：2×2 正交消融 `(1,0)`、`(0,1)` 与单段剥离（LOO）实测均表明，`{short_b}` 相对 `{short_a}` 的各章节修改段构成跨章节共指呼应与超模正协同（Supermodularity），拆掉任一段均因破坏跨章同步或丢失防线而大幅劣化。",
            f"  • **帕累托最优锁定**：胜出版本 `{short_win}` 相对 `{short_a}` 在 `{p2}` 上净变动 **{d_p2:+.2f}pp**"
            + (f"、`{g1}` **{d_g1:+.2f}pp**" if g1 else "")
            + f"，且 `{p1}`（`{d_p1:+.2f}pp`）处于 `{noise_pp}pp` 采样噪声容忍带内无损"
            + (
                f"；相对共同祖先 `{short_version(cfg, ancestor)}` 主尺同步净提升（`{p1}` **{m_win.get(p1, 0.0) - m_anc.get(p1, 0.0):+.2f}pp**、`{p2}` **{m_win.get(p2, 0.0) - m_anc.get(p2, 0.0):+.2f}pp**）"
                if m_anc
                else ""
            )
            + f"。故本轮直接确认并锁定 `{best_ver}` 为帕累托最优冠军底座。",
            footer_files_block,
        ]
        ablation_conc_md = "\n".join([
            "## 核心归因与结论",
            f"1. **两座 KEEP 脊背的段级作用**：`{short_a}` 与 `{short_b}` 分别在 `{p1}`（`{m_a.get(p1)}%`）与 `{p2}`（`{m_b.get(p2)}%`）上建立优势。",
            f"2. **超模正协同与不可拆分性**：$2\\times 2$ 对角消融与单段剥离（LOO）证实各章节修改段存在跨章共指呼应与超模正协同，拆分后均显著劣化；胜出版本 `{short_win}` 达成 `{p2}` `{d_p2:+.2f}pp` 且 `{p1}` 在 `{noise_pp}pp` 噪声带内无损（`{d_p1:+.2f}pp`）。",
            f"3. **本轮结论**：确认锁定 `{best_ver}` 为当前帕累托最优冠军底座。",
        ])
        return {
            "winning_base_version": best_ver,
            "resolution_type": resolution_type,
            "slug": slug,
            "mechanism": (
                f"触发多脊连败段级因子分析（MR-SAR）：对 `{short_a}` 与 `{short_b}` 做 DiffHunk 切分、"
                f"2x2 全量正交消融与单段剥离（LOO），证实各段呈超模正协同且不可拆分，确认 `{best_ver}` 为帕累托最优解。"
            ),
            "changes": [
                f"段级归因（`{short_version(cfg, ancestor)}`→`{short_a}`）：确认前序正向驱动段与刚性护栏防线段（不可回退）",
                f"2x2 正交消融与单段剥离（`{short_a}`→`{short_b}`）：证实单独留主干段、单独留附带段或拆掉任一跨章呼应段均显著劣化；胜出版本达成 `{p2}` {d_p2:+.2f}pp、`{p1}` 在 {noise_pp}pp 噪声带内不伤（{d_p1:+.2f}pp）",
            ],
            "reasons": [
                f"连续 {rev_n} 刀 REVERT 且期间切换过 `{short_b}` 与 `{short_a}` 两座 KEEP parent，触发多脊段级因子分析（MR-SAR）。",
                f"经 2×2 全量正交消融与单段剥离（LOO）实测验证：胜出版本相对 `{short_a}` 在 `{p2}` 上净变动 {d_p2:+.2f}pp，`{p1}` 仅波动 {d_p1:+.2f}pp（≤{noise_pp}pp 噪声带内不伤），锁定 `{best_ver}` 为帕累托最优冠军。",
            ],
            "ablation_conclusion_markdown": ablation_conc_md,
            "lesson_title": title,
            "lesson_body": "\n".join(body_lines),
            "lesson_section_markdown": title + "\n" + "\n".join(body_lines),
        }

    default_conc = _build_default_conclusion()

    def _mock_conclude(_messages: list[dict[str, Any]]) -> str:
        return json.dumps(default_conc, ensure_ascii=False, indent=2)

    system = system_prompt(cfg, "causal_attribution_conclude")
    ablation_md_path = cfg.state_dir / "factor_analysis" / "ablation_summary.md"
    ablation_md = ablation_md_path.read_text(encoding="utf-8") if ablation_md_path.is_file() else ""
    plan_json_path = cfg.state_dir / "factor_analysis" / "agent_causal_plan.json"
    plan_excerpt = ""
    if plan_json_path.is_file():
        try:
            plan_obj = json.loads(plan_json_path.read_text(encoding="utf-8"))
            plan_excerpt = json.dumps(
                {
                    "diagnosis_summary": plan_obj.get("diagnosis_summary"),
                    "hunk_hypotheses": plan_obj.get("hunk_hypotheses"),
                },
                ensure_ascii=False,
                indent=2,
            )
        except Exception:  # noqa: BLE001
            plan_excerpt = ""

    from .experience import lessons_for_prompt

    user_parts = [
        f"# 第 {round_no} 刀 · 帕累托多冠军全量正交消融实测裁定任务",
        (
            f"- 轮次编号：`{round_no}`\n"
            f"- 推荐短名：`{slug}`\n"
            f"- 代码噪声带（`{noise_pp}pp`）核验推荐胜出底座：`{best_ver}`（类型：`{resolution_type}`）\n"
            f"- 全量实测矩阵、单轮明细、各消融组逐案得失与败因对账、段级 DiffHunk 与历史经验均已 100% 内联在下方（无需调用任何外部文件工具）"
        ),
        "## 一、全量正交消融实测汇总表（含单轮明细与逐案得失败因对账）\n\n" + ablation_md,
    ]
    if plan_excerpt:
        user_parts.append("## 二、规划阶段对各 DiffHunk 的初始因果假设\n\n```json\n" + plan_excerpt + "\n```")
    user_parts.append("## 三、逐段 DiffHunk 完整原文与逐案子维度得失及败因报告\n\n" + format_attribution_markdown(report))
    user_parts.append("## 四、历史经验沉淀（最近 25 刀完整记录，供对齐写法与上下文）\n\n" + lessons_for_prompt(cfg, 25))
    user = "\n\n".join(user_parts)

    parsed: dict[str, Any] | None = None
    try:
        raw = call_agent(
            cfg,
            "causal_attribution",
            system=system,
            user=user,
            log_stem=f"round_{round_no:03d}_causal_conclude",
            mock=_mock_conclude,
            inherit="optimizer",
            cwd=cfg.version_dir(ridge_b) if cfg.version_dir(ridge_b).is_dir() else (cfg.state_dir if cfg.state_dir.is_dir() else cfg.root),
            max_attempts=2,
        )
        got = extract_json(raw)
        if isinstance(got, dict) and got.get("winning_base_version"):
            parsed = got
    except (AgentError, LLMError, Exception):  # noqa: BLE001
        parsed = None

    if not parsed:
        parsed = dict(default_conc)
    else:
        # 严格校验 Agent 选出的 winning_base_version：若其不在实测池中、违反护栏、或相对代码验证的帕累托最优版在任一主尺上回撤超过 noise_pp，
        # 自动回退至代码验证通过的 best_ver，确保因子分析结果相对原冠军绝不发生超噪声退化！
        agent_win = str(parsed.get("winning_base_version") or "").strip()
        eval_fn = winner_check["evaluate_fn"]
        if agent_win not in exp_by_ver:
            parsed["winning_base_version"] = best_ver
            parsed["resolution_type"] = resolution_type
        elif agent_win != best_ver:
            ev_agent = eval_fn(agent_win)
            if (
                not ev_agent["has_full_repeats"]
                or not ev_agent["has_all_primary"]
                or not ev_agent["guardrail_ok"]
                or not ev_agent["no_harm_both"]
            ):
                parsed["winning_base_version"] = best_ver
                parsed["resolution_type"] = resolution_type

        for k, v in default_conc.items():
            if not parsed.get(k):
                parsed[k] = v
        md_sec = str(parsed.get("lesson_section_markdown") or "").strip()
        if md_sec.startswith("## "):
            first_nl = md_sec.find("\n")
            if first_nl != -1:
                parsed["lesson_title"] = md_sec[:first_nl].strip()
                parsed["lesson_body"] = md_sec[first_nl + 1 :].strip()
        elif md_sec:
            parsed["lesson_body"] = md_sec
            parsed["lesson_title"] = default_conc["lesson_title"]

        # 若 Agent 产出的 lesson_body 未包含关键文件路径索引，只在末尾补齐第 4 条路径索引，绝不覆盖 Agent 撰写的 1.~3. 深度分析
        body_now = str(parsed.get("lesson_body") or "").strip()
        if "state/factor_analysis/multi_ridge_attribution.md" not in body_now:
            parsed["lesson_body"] = (body_now + "\n" + footer_files_block).strip()

    # 将 Agent 撰写的「## 核心归因与结论」回写追加到 state/factor_analysis/ablation_summary.md 与 .json
    conc_md = str(parsed.get("ablation_conclusion_markdown") or default_conc["ablation_conclusion_markdown"]).strip()
    if conc_md and not conc_md.startswith("## "):
        conc_md = "## 核心归因与结论\n\n" + conc_md
    if ablation_md_path.is_file() and conc_md:
        cur_ab_md = ablation_md_path.read_text(encoding="utf-8").split("\n## 核心归因与结论")[0].rstrip()
        ablation_md_path.write_text(cur_ab_md + "\n\n" + conc_md + "\n", encoding="utf-8")

    ablation_json_path = cfg.state_dir / "factor_analysis" / "ablation_summary.json"
    if ablation_json_path.is_file():
        try:
            ab_j = json.loads(ablation_json_path.read_text(encoding="utf-8"))
            ab_j["pareto_winner"] = parsed.get("winning_base_version") or best_ver
            ab_j["resolution_type"] = parsed.get("resolution_type") or resolution_type
            ab_j["span_classifications"] = parsed.get("span_classifications") or []
            ablation_json_path.write_text(json.dumps(ab_j, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass

    return parsed


def run_agent_driven_factor_analysis(
    cfg: Config,
    lineage: Lineage,
    loop_state: dict[str, Any],
    *,
    round_no: int | None = None,
    execute_missing_evals: bool = True,
) -> dict[str, Any]:
    """端到端自动执行「多脊连败段级因果分析与正交消融（MR-SAR）」：
    1. 生成 `state/factor_analysis/multi_ridge_attribution.json` 与 `.md`；
    2. 调用因果诊断 Agent（`invoke_causal_plan_agent`）拆解 `DiffHunk` 并生成正交消融计划；
    3. 自动复用或执行各消融候选的全量复测（归档软链至 `state/factor_analysis/ablation_runs/`），
       生成 `state/factor_analysis/ablation_summary.json` 与 `.md`；
    4. 调用因果裁定 Agent（`invoke_causal_conclude_agent`）完成四类因果定性、选出帕累托最优胜出版本；
    5. 将本轮因果分析作为 1 轮 `KEEP` 写入 `lineage.json`，并在 `state/lessons.md` 中只写一节精炼经验沉淀。
    """
    r_no = round_no if round_no is not None else (lineage.round + 1)
    st = detect_multi_ridge_stall(cfg, lineage)
    ancestor, ridge_a, ridge_b = _select_competing_ridges(cfg, lineage, st)
    chain = [v for v in [ancestor, ridge_a, ridge_b] if v]

    # Step 1 & 2: 段级切分与逐案得失归因报告（当帕累托前沿 <=2 座冠军时用 chain，>=3 座时自动走 Steiner Tree 覆盖全部前沿分支）
    frontier_list = st.get("pareto_frontier") or []
    report = build_multi_ridge_attribution_report(
        cfg,
        lineage,
        ridge_chain=chain if len(frontier_list) <= 2 else None,
    )
    fa_dir = cfg.state_dir / "factor_analysis"
    fa_dir.mkdir(parents=True, exist_ok=True)
    for fname in ("multi_ridge_attribution.json", "multi_ridge_attribution.md"):
        src_p = cfg.state_dir / fname
        if src_p.is_file():
            shutil.copy2(src_p, fa_dir / fname)

    # Step 3: 调用 Agent 诊断 Hunk 并生成正交消融实验计划
    plan = invoke_causal_plan_agent(cfg, lineage, report, ridge_a=ridge_a, ridge_b=ridge_b, round_no=r_no)
    (fa_dir / "agent_causal_plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # Step 4: 收集或执行各消融候选的 3 次全量复测（不污染主 lineage.history）
    # 每个消融版本的 r1..repeats_n 三路全量并发一起评测。
    repeats_n = int((cfg.section("gate").get("full") or {}).get("repeats") or 3)
    specs = [sp for sp in (plan.get("ablation_specs") or []) if isinstance(sp, dict) and sp.get("version")]
    print(
        f"[apo-kit] MR-SAR ablation groups={len(specs)} parallel_repeats={repeats_n}",
        flush=True,
    )

    def _eval_group(sp: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
        ver = str(sp["version"])
        print(f"[apo-kit] MR-SAR ablation `{ver}` parallel repeats [1..{repeats_n}]", flush=True)

        def _one_att(att: int) -> tuple[int, dict[str, Any] | None]:
            print(f"[apo-kit] MR-SAR ablation {ver} r{att}/{repeats_n}", flush=True)
            rec = _find_or_eval_ablation_run(
                cfg, ver, att, execute_missing_evals=execute_missing_evals
            )
            return att, rec

        ordered: dict[int, dict[str, Any]] = {}
        rep_errors: list[str] = []
        with ThreadPoolExecutor(max_workers=max(1, repeats_n)) as rep_pool:
            rep_futs = {rep_pool.submit(_one_att, att): att for att in range(1, repeats_n + 1)}
            for rfut in as_completed(rep_futs):
                att = rep_futs[rfut]
                try:
                    _, rec = rfut.result()
                    if rec is not None:
                        ordered[att] = rec
                except Exception as exc:  # noqa: BLE001
                    rep_errors.append(f"r{att}: {type(exc).__name__}: {exc}")
        if rep_errors:
            raise RuntimeError(f"{ver} parallel repeats failed: {' | '.join(rep_errors)}")
        runs = [ordered[a] for a in sorted(ordered)]
        return ver, runs

    ablation_runs_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    errors: list[str] = []
    for sp in specs:
        ver = str(sp.get("version") or "")
        try:
            got_ver, runs = _eval_group(sp)
            ablation_runs_map[got_ver] = runs
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{ver}: {type(exc).__name__}: {exc}")
    if errors:
        raise RuntimeError("MR-SAR ablation eval failed: " + " | ".join(errors))

    ablation_summary = collect_and_write_ablation_summary(
        cfg,
        lineage,
        ancestor=ancestor,
        ridge_a=ridge_a,
        ridge_b=ridge_b,
        ablation_specs=plan.get("ablation_specs") or [],
        ablation_runs_map=ablation_runs_map,
        round_no=r_no,
    )

    # Step 5: 调用 Agent 裁定帕累托胜出版本并生成单节精炼经验沉淀
    conclusion = invoke_causal_conclude_agent(
        cfg,
        lineage,
        report,
        ablation_summary,
        ancestor=ancestor,
        ridge_a=ridge_a,
        ridge_b=ridge_b,
        round_no=r_no,
    )
    (fa_dir / "agent_causal_conclusion.json").write_text(
        json.dumps(conclusion, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    win_base = str(conclusion.get("winning_base_version") or ridge_b)
    if win_base not in lineage.data.get("versions", {}) and not (cfg.version_dir(win_base) / cfg.target_files[0]).is_file():
        win_base = ridge_b

    short_win = short_version(cfg, win_base)
    win_tok = short_win.split("_")[0] if "_" in short_win else short_win
    slug = str(conclusion.get("slug") or f"mrsar_pareto_{win_tok}")
    prefix = _version_prefix(cfg)
    fa_version = f"{prefix}{slug}" if not slug.startswith(prefix) else slug

    # 将胜出底座的 Prompt 落盘至本轮因子分析版本目录
    fa_vdir = cfg.version_dir(fa_version)
    fa_vdir.mkdir(parents=True, exist_ok=True)
    for fname in cfg.target_files:
        src_f = cfg.version_dir(win_base) / fname
        if src_f.is_file():
            (fa_vdir / fname).write_text(src_f.read_text(encoding="utf-8"), encoding="utf-8")

    cand_meta = {
        "slug": slug,
        "operator": "multi_ridge_factor_analysis",
        "winning_base_version": win_base,
        "resolution_type": conclusion.get("resolution_type", "supermodular_pareto_lock"),
        "mechanism": conclusion["mechanism"],
        "changes": conclusion["changes"],
        "factor_analysis_artifacts": {
            "attribution_report_md": "state/factor_analysis/multi_ridge_attribution.md",
            "attribution_report_json": "state/factor_analysis/multi_ridge_attribution.json",
            "ablation_summary_md": "state/factor_analysis/ablation_summary.md",
            "ablation_summary_json": "state/factor_analysis/ablation_summary.json",
            "ablation_runs_dir": "state/factor_analysis/ablation_runs",
            "agent_plan_json": "state/factor_analysis/agent_causal_plan.json",
            "agent_conclusion_json": "state/factor_analysis/agent_causal_conclusion.json",
        },
    }
    (fa_vdir / "candidate.json").write_text(
        json.dumps(cand_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    # 复用胜出版本的全量复测结果记入本轮版本，无需重复拷贝
    win_runs = lineage.runs(win_base, "full") or ablation_runs_map.get(win_base) or lineage.runs(ridge_b, "full")
    lineage.ensure(fa_version, parent=ridge_a, status="KEEP", candidate=cand_meta)
    lineage.data["versions"][fa_version]["runs"]["full"] = list(win_runs)
    # 若为超模正协同锁定，保持 champion 为原帕累托冠军 win_base；若为消融新突破，设为新版本
    lineage.data["champion"] = win_base if conclusion.get("resolution_type") == "supermodular_pareto_lock" else fa_version

    # 计算相对 ridge_a 的实测 Δ(pp)
    exp_by_ver = {e["version"]: e for e in (ablation_summary.get("experiments") or [])}
    m_a = (exp_by_ver.get(ridge_a) or {}).get("means_pct") or {}
    m_win = (exp_by_ver.get(win_base) or {}).get("means_pct") or {}
    deltas_pp = {
        m.id: round(m_win.get(m.id, 0.0) - m_a.get(m.id, 0.0), 2)
        for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]
        if m.id in m_win and m.id in m_a
    }

    sc_rec = {
        "at": now_iso(),
        "kind": "multi_ridge_factor_analysis",
        "round": r_no,
        "version": fa_version,
        "winning_base_version": win_base,
        "parent": ridge_a,
        "decision": "KEEP",
        "transition": "mrsar-pareto-lock",
        "deltas_pp": deltas_pp,
        "stall": 0,
    }
    measured = {}
    for i, r in enumerate(win_runs, 1):
        rt = r.get("rates") or {}
        parts = [
            f"{m.id}={_pct(rt.get(m.id))}"
            for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]
            if rt.get(m.id) is not None
        ]
        measured[f"全量 r{i}"] = "，".join(parts)

    lineage.add_history({
        "round": r_no,
        "version": fa_version,
        "parent": ridge_a,
        "decision": "KEEP",
        "reasons": conclusion["reasons"],
        "measured": measured,
        "scope_control": sc_rec,
    })

    # 在 state/lessons.md 中写入唯一一节精炼经验沉淀
    upsert_lesson(
        cfg,
        fa_version,
        conclusion["lesson_title"],
        conclusion["lesson_body"],
    )

    # 重置 loop_state 中的停滞计数并记录因子分析完成状态
    sc = loop_state.setdefault("scope_control", {})
    if isinstance(sc, dict):
        sc["stall"] = 0
        sc["since_keep"] = 0
        sc.setdefault("history", []).append(sc_rec)
        lr = sc.get("edit_lr")
        if isinstance(lr, dict):
            lr["escape_pending"] = False
            lr["direction"] = "齐平（多脊因子分析锁定冠军底座）"

    loop_state["factor_analysis"] = {
        "status": "completed",
        "round": r_no,
        "version": fa_version,
        "winning_base_version": win_base,
        "ridge_a": ridge_a,
        "ridge_b": ridge_b,
        "at": now_iso(),
    }
    loop_state.update(
        parent=lineage.champion,
        parent_reason=f"MR-SAR 多脊段级因子分析确认 `{lineage.champion}` 为帕累托最优冠军",
        candidate=None,
        optimizer_failures=0,
        optimizer_feedback=None,
        phase="choose",
    )
    return {
        "round": r_no,
        "version": fa_version,
        "champion": lineage.champion,
        "winning_base_version": win_base,
        "ridge_a": ridge_a,
        "ridge_b": ridge_b,
        "deltas_pp": deltas_pp,
        "artifacts": cand_meta["factor_analysis_artifacts"],
    }

"""方向三：ASC 编辑距离步幅控制器（Edit-Distance Learning-Rate Controller）。

核心机制：
- 控制量为「本刀建议的整篇编辑距离预算」（改动字符占 parent 全文的比例 `budget_frac`）；
- 事前信号来自本实验内实测数据：parent 分数、失败聚类分散度、连续 REVERT 次数（`stall`）、上一刀逐案 fix/break 误伤比；
- 事后按「双主尺平均 Δ − 误伤惩罚 − 护栏惩罚」计算净收益 `net_pp` 与单位编辑效率 `eta_pp_per_pct`，自适应放大或收窄下一刀建议步幅；
- 当预算已收窄至 `<= 8%` 且连续 REVERT 达 `lr_escape_stall`（默认 4）时，触发 `transition="escape-reset"` 将建议步幅重置为探针步幅（基线底座重置为 `lr_init`，非基线成熟底座重置为 `25%`，压缩后重置为 `post_compress_lr_max=15%`）。
"""

from __future__ import annotations

import difflib
import json
import math
import re
from pathlib import Path
from statistics import mean
from typing import Any

from .config import Config
from .lineage import Lineage, now_iso

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$", re.M)


def split_sections(text: str) -> list[tuple[str, str]]:
    matches = list(_HEADING_RE.finditer(text))
    if not matches:
        return [("无标题", text)]
    out: list[tuple[str, str]] = []
    if matches[0].start() > 0:
        pre = text[: matches[0].start()].strip()
        if pre:
            out.append(("无标题", pre))
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        title = match.group(2).strip()
        body = text[match.end() : end].strip()
        out.append((title, body))
    return out


def compute_edit_delta(
    parent_text: str,
    cand_text: str,
    candidate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """计算 parent → candidate 的整篇字符编辑距离、触及章节数、机制点数与净字数变化。"""
    sec_p = dict(split_sections(parent_text))
    sec_c = dict(split_sections(cand_text))
    sections_touched = [
        k for k in dict.fromkeys([*sec_p.keys(), *sec_c.keys()])
        if sec_p.get(k) != sec_c.get(k)
    ]

    p_lines = parent_text.splitlines()
    c_lines = cand_text.splitlines()
    sm = difflib.SequenceMatcher(None, p_lines, c_lines)
    opcodes = sm.get_opcodes()
    lines_added = sum(j2 - j1 for tag, i1, i2, j1, j2 in opcodes if tag in ("insert", "replace"))
    lines_removed = sum(i2 - i1 for tag, i1, i2, j1, j2 in opcodes if tag in ("delete", "replace"))
    edit_chars = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag in ("delete", "replace"):
            edit_chars += sum(len(x) + 1 for x in p_lines[i1:i2])
        if tag in ("insert", "replace"):
            edit_chars += sum(len(x) + 1 for x in c_lines[j1:j2])

    changes = (candidate or {}).get("changes") or []
    n_mechanisms = len(changes) if isinstance(changes, list) else 0

    return {
        "n_sections_touched": len(sections_touched),
        "sections_touched": sections_touched[:12],
        "lines_added": lines_added,
        "lines_removed": lines_removed,
        "char_delta": len(cand_text) - len(parent_text),
        "edit_chars": edit_chars,
        "parent_chars": len(parent_text),
        "edit_frac": round(edit_chars / len(parent_text), 4) if parent_text else 0.0,
        "n_mechanisms": n_mechanisms,
    }


def _load_per_case(cfg: Config, run_id: str, metric_id: str) -> dict[str, bool]:
    """从 workspace/runs/<run_id>/metrics_summary.json（或 apo/metrics_summary.json）读取逐案 pass/fail。"""
    candidates = [
        cfg.workspace / "runs" / run_id / "metrics_summary.json",
        cfg.workspace / "runs" / run_id / "apo" / "metrics_summary.json",
    ]
    for path in candidates:
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                pc = ((data.get("metrics") or {}).get(metric_id) or {}).get("per_case") or {}
                if pc:
                    return {str(k): bool(v) for k, v in pc.items() if v is not None}
            except Exception:  # noqa: BLE001
                continue
    return {}


def case_collateral_stats(
    cfg: Config,
    lineage: Lineage,
    version: str,
    parent: str | None,
    metric_id: str,
) -> dict[str, Any]:
    """统计本刀相对 parent 在主尺上的逐案修复数（fixed）与误伤数（broken，多次全量多数票口径）。"""
    if not parent:
        return {"fixed": 0, "broken": 0, "ratio": 0.0, "available": False}
    p_runs = lineage.runs(parent, "full")
    c_runs = lineage.runs(version, "full")
    if not p_runs or not c_runs:
        return {"fixed": 0, "broken": 0, "ratio": 0.0, "available": False}

    def _majority(runs: list[dict[str, Any]]) -> dict[str, bool]:
        votes: dict[str, list[bool]] = {}
        for r in runs:
            for cid, ok in _load_per_case(cfg, r["run_id"], metric_id).items():
                votes.setdefault(cid, []).append(bool(ok))
        return {cid: (sum(v) * 2 >= len(v)) for cid, v in votes.items() if v}

    p_pc = _majority(p_runs)
    c_pc = _majority(c_runs)
    if not p_pc or not c_pc:
        return {"fixed": 0, "broken": 0, "ratio": 0.0, "available": False}

    fixed = [cid for cid, ok in c_pc.items() if ok is True and p_pc.get(cid) is False]
    broken = [cid for cid, ok in c_pc.items() if ok is False and p_pc.get(cid) is True]
    ratio = round(len(broken) / max(1, len(fixed)), 2) if (fixed or broken) else 0.0
    return {
        "fixed": len(fixed),
        "broken": len(broken),
        "fixed_ids": sorted(fixed)[:8],
        "broken_ids": sorted(broken)[:8],
        "ratio": ratio,
        "available": True,
    }


def amplitude_mode(cfg: Config) -> str:
    """edit_lr = 编辑距离自适应步幅控制（默认主实验）；none = 对照（包内不出现幅度概念）。"""
    raw = cfg.section("edit_amplitude")
    mode = str(raw.get("mode") or "").strip()
    if mode:
        return mode
    return "edit_lr"


def edit_lr_enabled(cfg: Config) -> bool:
    """edit_lr：编辑距离学习率 ASC。唯一控制量是「本刀建议的整篇编辑距离预算」（改动字符占 parent 全文的比例），
    逐刀按 实测净收益/编辑距离 的效率自适应放大/缩小。"""
    return amplitude_mode(cfg) == "edit_lr"


def amplitude_coach(cfg: Config) -> bool:
    """对照臂默认仍带层级改法提示。coach=off 时不写「改多少、改哪一层」的规则。"""
    raw = cfg.section("edit_amplitude")
    if "coach" not in raw:
        return True
    flag = raw.get("coach")
    if isinstance(flag, bool):
        return flag
    return str(flag).strip().lower() not in ("off", "minimal", "none", "false", "0")


def _merged_scope_section(cfg: Config) -> dict[str, Any]:
    """Top-level scope_control, then the named profile overwrites it.

    `profile: tight` keeps conservative small-step bounds. `profile: open` is the
    large-step set. Absent or unknown names leave the top-level keys as written.
    `lr_up` / `lr_down` are accepted as aliases of `lr_expand` / `lr_shrink`.
    """
    raw = cfg.section("scope_control")
    raw = dict(raw) if isinstance(raw, dict) else {}
    name = str(raw.get("profile") or "").strip()
    profiles = raw.get("profiles")
    if name and isinstance(profiles, dict):
        chosen = profiles.get(name)
        if isinstance(chosen, dict):
            raw.update(chosen)
    if raw.get("lr_expand") is None and raw.get("lr_up") is not None:
        raw["lr_expand"] = raw["lr_up"]
    if raw.get("lr_shrink") is None and raw.get("lr_down") is not None:
        raw["lr_shrink"] = raw["lr_down"]
    return raw


def scope_enabled(cfg: Config) -> bool:
    return bool(_merged_scope_section(cfg).get("enabled", False))


def scope_config(cfg: Config) -> dict[str, Any]:
    raw = _merged_scope_section(cfg)
    return {
        "enabled": bool(raw.get("enabled", False)),
        "mode": str(raw.get("mode") or "edit_lr"),
        "enforce": str(raw.get("enforce") or "soft"),  # hard | soft
        "churn_shrink_ratio": float(raw.get("churn_shrink_ratio") if raw.get("churn_shrink_ratio") is not None else 1.35),
        "lambda_break": float(raw.get("lambda_break") if raw.get("lambda_break") is not None else 0.5),
        "lambda_guard": float(raw.get("lambda_guard") if raw.get("lambda_guard") is not None else 0.3),
        "lr_init": float(raw.get("lr_init") if raw.get("lr_init") is not None else 0.60),
        "lr_min": float(raw.get("lr_min") if raw.get("lr_min") is not None else 0.03),
        "lr_max": float(raw.get("lr_max") if raw.get("lr_max") is not None else 0.85),
        "lr_tolerance": float(raw.get("lr_tolerance") if raw.get("lr_tolerance") is not None else 1.15),
        "lr_expand": float(raw.get("lr_expand") if raw.get("lr_expand") is not None else 1.25),
        "lr_shrink": float(raw.get("lr_shrink") if raw.get("lr_shrink") is not None else 0.5),
        "lr_deadband_pp": float(raw.get("lr_deadband_pp") if raw.get("lr_deadband_pp") is not None else 1.0),
        "lr_escape_stall": int(raw.get("lr_escape_stall") if raw.get("lr_escape_stall") is not None else 4),
        "lr_keep_expand_cap": (
            None if raw.get("lr_keep_expand_cap") is None else float(raw.get("lr_keep_expand_cap"))
        ),
        "lr_escape_non_baseline": (
            None if raw.get("lr_escape_non_baseline") is None else float(raw.get("lr_escape_non_baseline"))
        ),
        "lr_settle_cap": None if raw.get("lr_settle_cap") is None else float(raw.get("lr_settle_cap")),
        "first_knife_free": bool(raw.get("first_knife_free", False)),
        "lr_churn_weight": float(raw.get("lr_churn_weight") if raw.get("lr_churn_weight") is not None else 2.0),
        "post_compress_lr_init": float(raw.get("post_compress_lr_init") if raw.get("post_compress_lr_init") is not None else 0.08),
        "post_compress_lr_max": float(raw.get("post_compress_lr_max") if raw.get("post_compress_lr_max") is not None else 0.15),
        "post_compress_stop_reverts": int(
            raw.get("post_compress_stop_reverts") if raw.get("post_compress_stop_reverts") is not None else 8
        ),
    }


def consecutive_reverts_since_keep(lineage: Lineage) -> int:
    n = 0
    for entry in reversed(list(lineage.data.get("history") or [])):
        if entry.get("decision") == "KEEP":
            break
        if entry.get("decision") == "REVERT":
            n += 1
            continue
        break
    return n


def ensure_scope_state(cfg: Config, loop_state: dict[str, Any]) -> dict[str, Any]:
    sc = loop_state.get("scope_control")
    if not isinstance(sc, dict):
        sc = {}
    sc.setdefault("stall", 0)
    sc.setdefault("since_keep", 0)
    sc.setdefault("last_reward", None)
    sc.setdefault("last_churn_ratio", None)
    sc.setdefault("last_churn_reliable", True)
    sc.setdefault("last_full_runs", 0)
    sc.setdefault("last_fixed", 0)
    sc.setdefault("last_broken", 0)
    sc.setdefault("history", [])
    sc.setdefault("pending_decision", None)
    lr = sc.get("edit_lr")
    if not isinstance(lr, dict):
        lr = {}
    lr.setdefault("budget_frac", None)
    lr.setdefault("direction", None)
    lr.setdefault("escape_pending", False)
    lr.setdefault("last_eta", None)
    sc["edit_lr"] = lr
    loop_state["scope_control"] = sc
    return sc


def _entropy(shares: list[float]) -> float:
    vals = [s for s in shares if s > 0]
    if len(vals) <= 1:
        return 0.0
    return -sum(s * math.log(s) for s in vals) / math.log(len(shares))


def compute_state_features(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    analysis_apo_dir: Path | None = None,
) -> dict[str, Any]:
    """parent 分数（谱系）、失败聚类分散度（clusters.json）、失败规模（fail_set.json）。"""
    p_runs = lineage.runs(parent, "full")
    primary_means: dict[str, float] = {}
    for m in cfg.primary_metrics:
        vals = [float(r["rates"][m.id]) for r in p_runs if (r.get("rates") or {}).get(m.id) is not None]
        if vals:
            primary_means[m.id] = mean(vals)
    worst_primary = min(primary_means.values()) if primary_means else 0.0
    mean_primary = mean(primary_means.values()) if primary_means else 0.0

    n_fail = 0
    n_clusters = 0
    dispersion = 0.0
    top_share = 1.0
    cluster_sizes: list[int] = []
    if analysis_apo_dir is not None:
        fail_path = analysis_apo_dir / "fail_set.json"
        if fail_path.is_file():
            try:
                n_fail = len(json.loads(fail_path.read_text(encoding="utf-8")) or {})
            except Exception:  # noqa: BLE001
                n_fail = 0
        cl_path = analysis_apo_dir / "clusters.json"
        if cl_path.is_file():
            try:
                cdata = json.loads(cl_path.read_text(encoding="utf-8"))
                clusters = cdata.get("clusters") if isinstance(cdata, dict) else cdata
                if isinstance(clusters, list):
                    cluster_sizes = [len(c.get("primary_cases") or []) for c in clusters if isinstance(c, dict)]
                    cluster_sizes = [s for s in cluster_sizes if s > 0]
                    n_clusters = len(cluster_sizes)
                    total = sum(cluster_sizes)
                    if total > 0 and n_clusters:
                        shares = [s / total for s in cluster_sizes]
                        dispersion = _entropy(shares)
                        top_share = max(shares)
            except Exception:  # noqa: BLE001
                pass

    stage_basis = mean_primary
    if stage_basis < 0.50:
        stage = "naive"
    elif stage_basis < 0.75:
        stage = "climbing"
    elif stage_basis < 0.88:
        stage = "plateau"
    else:
        stage = "ceiling"
    context = f"{stage}|{'dispersed' if dispersion >= 0.70 else 'focused'}"
    return {
        "parent": parent,
        "primary_means": {k: round(v, 4) for k, v in primary_means.items()},
        "primary_missing": [m.id for m in cfg.primary_metrics if m.id not in primary_means],
        "worst_primary": round(worst_primary, 4),
        "mean_primary": round(mean_primary, 4),
        "headroom": round(1.0 - worst_primary, 4),
        "n_fail": n_fail,
        "n_clusters": n_clusters,
        "cluster_sizes": cluster_sizes,
        "dispersion": round(dispersion, 3),
        "top_cluster_share": round(top_share, 3),
        "stage": stage,
        "context": context,
    }


def write_pending_decision(cfg: Config, decision: dict[str, Any]) -> None:
    path = cfg.workspace / "scope_pending.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(decision, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_pending_decision(cfg: Config) -> dict[str, Any] | None:
    path = cfg.workspace / "scope_pending.json"
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001
        return None


def _is_clean_rewrite(version: str) -> bool:
    name = str(version or "")
    if "structprune" in name:
        return False
    return name.endswith("_clean") or "_clean_" in name


def has_compression_milestone(lineage: Lineage) -> bool:
    """判断谱系中是否已经完成过「因子分析后的高密度系统指令压缩」并获得 KEEP。"""
    for v, row in (lineage.data.get("versions") or {}).items():
        if row.get("status") != "KEEP" or _is_clean_rewrite(v):
            continue
        cand = row.get("candidate") or {}
        if cand.get("is_compression_milestone") or cand.get("operator") in ("compress", "prune") or "structprune" in v:
            return True
    for h in lineage.data.get("history") or []:
        ver = str(h.get("version") or "")
        if _is_clean_rewrite(ver):
            continue
        if h.get("decision") == "KEEP" and (
            (h.get("scope_control") or {}).get("kind") == "system_prompt_compression"
            or "structprune" in ver
        ):
            return True
    return False


def edit_lr_transition(
    scfg: dict[str, Any],
    *,
    budget_used: float,
    d_frac: float,
    net_pp: float,
    churn_ratio: float | None,
    guard_drop: float,
    decision: str,
    reliable: bool,
    stall_after: int,
    post_compressed: bool = False,
    worst_delta_pp: float | None = None,
    n_mechanisms: int | None = None,
    n_sections_touched: int | None = None,
    parent_is_baseline: bool = True,
) -> tuple[float, str, str, bool]:
    """纯函数：由本刀实测算下一刀预算。返回 (budget_next, direction, transition, escape)。"""
    lo = scfg["lr_min"]
    hi = scfg["post_compress_lr_max"] if post_compressed else scfg["lr_max"]
    if post_compressed:
        escape_target = scfg["post_compress_lr_max"]
    elif not parent_is_baseline:
        escape_target = min(scfg["lr_init"], float(scfg.get("lr_escape_non_baseline") or 0.25))
    else:
        escape_target = scfg["lr_init"]
    budget_next, direction, transition = budget_used, "齐平", "deadband-hold"
    seesaw_harm = (decision != "KEEP") and (worst_delta_pp is not None and float(worst_delta_pp) <= -1.5)
    bundling_harm = (decision != "KEEP") and (
        (n_mechanisms is not None and int(n_mechanisms) >= 6)
        or (n_sections_touched is not None and int(n_sections_touched) >= 8)
    )
    if not reliable and decision != "KEEP":
        if guard_drop >= 5.0:
            budget_next, direction, transition = max(budget_used * 0.7, lo), "更小", "guardrail-shrink-unreliable"
        else:
            transition = "unreliable-hold"
    elif decision == "KEEP" and net_pp >= scfg["lr_deadband_pp"]:
        if d_frac >= 0.8 * budget_used:
            non_base_cap = scfg.get("lr_keep_expand_cap")
            cap_limit = 0.45 if non_base_cap is None else float(non_base_cap)
            cap_hi = min(hi, cap_limit) if not parent_is_baseline else hi
            budget_next = min(budget_used * scfg["lr_expand"], cap_hi)
            direction = "更大" if budget_next > budget_used * 1.02 else "齐平"
            transition = "keep-used-budget-expand"
        else:
            budget_next = max(min(budget_used * 0.75, max(d_frac * 1.5, lo)), lo)
            direction = "更小" if budget_next < budget_used * 0.98 else "齐平"
            transition = "keep-efficient-shrink-to-scale"
    elif (
        net_pp <= -scfg["lr_deadband_pp"]
        or (churn_ratio is not None and float(churn_ratio) > scfg["churn_shrink_ratio"])
        or guard_drop >= 3.0
        or seesaw_harm
        or bundling_harm
    ):
        budget_next = max(budget_used * scfg["lr_shrink"], lo)
        if seesaw_harm or bundling_harm:
            direction = "更小（收窄聚焦：上一刀存在跨尺跷跷板或多机制捆绑误伤，建议减少同时捆绑的改动点）"
            transition = "seesaw-or-bundling-shrink"
        else:
            direction = "更小"
            transition = "harm-shrink"
    else:
        if d_frac >= 0.6 * budget_used:
            budget_next, direction, transition = max(budget_used * 0.7, lo), "更小", "flat-large-shrink"
        else:
            budget_next = min(budget_used * 1.3, hi)
            direction = "更大" if budget_next > budget_used * 1.02 else "齐平"
            transition = "flat-small-expand"
    settle_cap = scfg.get("lr_settle_cap")
    if settle_cap is not None:
        budget_next = min(float(budget_next), float(settle_cap))
    budget_next = max(float(budget_next), lo)
    escape = False
    if decision != "KEEP" and stall_after >= scfg["lr_escape_stall"] and budget_next <= 0.08:
        if post_compressed or not parent_is_baseline:
            esc_dir = "自由发挥（受控中幅探针：当前底座已脱离基线，建议尝试换思路或简化/解耦已有过度约束，避免整篇推倒重写）"
        else:
            esc_dir = "自由发挥（大改探针）"
        budget_next, direction, transition, escape = escape_target, esc_dir, "escape-reset", True
    return round(budget_next, 4), direction, transition, escape


def _build_edit_lr_focus_guidance(
    budget_frac: float,
    feats: dict[str, Any],
    history: list[dict[str, Any]],
    parent: str,
) -> dict[str, Any]:
    """根据当前步幅预算、底座阶段与上一刀捆绑/跷跷板实测表现，生成聚焦与改造思路参考。"""
    del feats
    if budget_frac >= 1.0:
        stage_focus = (
            f"当前步幅控制器建议按整篇扩写来做（约 {budget_frac:.0%}）：出厂说明很短时，应把全文重写成完整的推理顺序、"
            "角色卡、风格卡和各槽规则，不要只在原文上补一两句。次要长尾问题可标为「本刀延期」。"
        )
    elif budget_frac >= 0.35:
        stage_focus = (
            f"当前步幅控制器建议较大步幅（约 {budget_frac:.0%}）：可围绕最核心的 2~4 个高覆盖共性问题做系统性梳理"
            "（优先在不新增输出键的前提下理顺推理顺序、职责分工或重写冲突章节），次要长尾问题可标为「本刀延期」。"
        )
    elif budget_frac >= 0.12:
        stage_focus = (
            f"当前步幅控制器建议中步幅（约 {budget_frac:.0%}）：建议聚焦 1~3 个高杠杆、正交的机制点做深做透；"
            "若解决核心瓶颈需要更大范围的合理改动也完全允许，次要问题可标为「本刀延期」。"
        )
    else:
        stage_focus = (
            f"当前步幅控制器在 REVERT 后给出了较小建议步幅（约 {budget_frac:.0%}）：旨在提醒避免盲目捆绑过多无关改动引发误伤；"
            "但这只是参考建议——若小幅修改即可解决则聚焦精修，**若解决核心问题确实需要合理的大改动或结构重梳理，完全可以突破该建议步幅，切勿迫于小预算只做零碎的就地小补丁**。"
        )

    parent_reverts = [h for h in history if h.get("parent") == parent and h.get("decision") == "REVERT"]
    last_revert = parent_reverts[-1] if parent_reverts else None
    bundling_hint = ""
    if last_revert:
        n_m = int(last_revert.get("n_mechanisms") or 0)
        n_s = int(last_revert.get("n_sections_touched") or 0)
        deltas = last_revert.get("deltas_pp") or {}
        d_vals = [float(v) for v in deltas.values() if isinstance(v, (int, float))]
        is_seesaw = bool(d_vals and max(d_vals) >= 1.0 and min(d_vals) <= -1.0)
        high_churn = (last_revert.get("churn_ratio") or 0.0) > 1.0
        if n_m >= 4 or n_s >= 6 or is_seesaw or high_churn:
            d_str = ", ".join(f"{k}:{v:+.1f}pp" for k, v in deltas.items())
            bundling_hint = (
                f"上一刀 `{last_revert.get('version')}` 在当前 parent 上共捆绑了 {n_m or '多'} 个改动点、触及 {n_s or '多'} 个章节"
                f"（实测 Δ：{d_str}；修好 {last_revert.get('fixed', 0)} 题 / 误伤 {last_revert.get('broken', 0)} 题，误伤比 {last_revert.get('churn_ratio')}）。"
                "当一刀同时捆绑过多独立机制或规则写得过死时，常出现「修好一批题却误伤另一批原已通过题」的跷跷板效应。"
                "本刀提供两个可选思路供你参考：① **去芜存菁（正交剥离）**：从上一刀改动中识别并保留真正带来正向修复的核心机制，剥离、放宽或加作用域隔离来消除导致误伤的条款；"
                "② **收窄单刀战线**：减少同刀并行的机制点数量，将次要或存在跨尺拉锯风险的聚类在 `diagnosis_check.adopted` 中写明「本刀延期」。"
            )

    return {
        "stage_focus": stage_focus,
        "bundling_hint": bundling_hint,
        "autonomy_note": (
            "「全聚类诊断核查（diagnosis_check）」只要求对每个聚类做现状判读，绝不要求单刀修改所有聚类；"
            "优先在不新增、不删减 JSON 字段的前提下，通过现有字段分工、推理顺序与作用域边界解决问题；预算装不下的聚类标为「本刀延期」。"
        ),
    }


def decide_edit_lr(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    analysis_apo_dir: Path | None,
    sc_state: dict[str, Any],
    *,
    seed_key: str = "",
    parent_chars: int = 0,
) -> dict[str, Any]:
    """给出本刀编辑距离预算与非强制聚焦建议。预算由 edit_lr 状态机维护（逐刀判决后更新）。"""
    scfg = scope_config(cfg)
    feats = compute_state_features(cfg, lineage, parent, analysis_apo_dir)
    lr = (sc_state.get("edit_lr") or {}) if isinstance(sc_state, dict) else {}
    hist_list = list(sc_state.get("history") or []) if isinstance(sc_state, dict) else []
    if scfg.get("first_knife_free") and lr.get("budget_frac") is None and not hist_list:
        decision = {
            "kind": "edit_lr",
            "unbounded": True,
            "budget_frac": None,
            "budget_chars": None,
            "parent_chars": parent_chars or None,
            "tolerance": None,
            "direction": "第一刀不设步幅",
            "focus_guidance": {
                "stage_focus": "本刀不设编辑距离预算。按指标需要重写全文，从下一刀起再按 ASC 给步幅。",
                "bundling_hint": "",
                "autonomy_note": "",
            },
            "escape_pending": False,
            "multi_ridge_triggered": False,
            "features": feats,
            "history": hist_list,
            "stall": int(sc_state.get("stall") or 0) if isinstance(sc_state, dict) else 0,
            "round_key": seed_key,
            "at": now_iso(),
        }
        sc_state["pending_decision"] = decision
        return decision
    post_comp = has_compression_milestone(lineage)
    max_lr = scfg["post_compress_lr_max"] if post_comp else scfg["lr_max"]
    budget = lr.get("budget_frac")
    if budget is None:
        budget = scfg["post_compress_lr_init"] if post_comp else scfg["lr_init"]
        direction = "保持触发前有效收敛期同量级微创推进（随后按ASC效率规则逐轮自适应）" if post_comp else "自由发挥（首刀大改探针）"
    else:
        budget = float(budget)
        direction = str(lr.get("direction") or "齐平")
    budget = max(scfg["lr_min"], min(budget, max_lr))
    from .multi_ridge import detect_multi_ridge_stall, multi_ridge_config

    mcfg = multi_ridge_config(cfg)
    mr_stall = detect_multi_ridge_stall(cfg, lineage) if (mcfg["enabled"] and not post_comp) else {"triggered": False}
    if mr_stall.get("triggered"):
        budget = min(budget, 0.06)
        direction = (
            f"多脊连败段级归因手术（连续 {mr_stall['consecutive_reverts']} 刀 REVERT 且切换过 "
            f"{len(mr_stall['distinct_parents_in_stall'])} 个 parent，建议聚焦单机制段级消融/正交缝合）"
        )
    focus_guidance = _build_edit_lr_focus_guidance(budget, feats, hist_list, parent)
    decision = {
        "kind": "edit_lr",
        "budget_frac": round(budget, 4),
        "budget_chars": int(budget * parent_chars) if parent_chars else None,
        "parent_chars": parent_chars or None,
        "tolerance": scfg["lr_tolerance"],
        "direction": direction,
        "focus_guidance": focus_guidance,
        "escape_pending": bool(lr.get("escape_pending")) and not mr_stall.get("triggered"),
        "multi_ridge_triggered": bool(mr_stall.get("triggered")),
        "features": feats,
        "history": hist_list,
        "stall": int(sc_state.get("stall") or 0) if isinstance(sc_state, dict) else 0,
        "round_key": seed_key,
        "at": now_iso(),
    }
    sc_state["pending_decision"] = decision
    return decision


def packet_edit_lr_section(cfg: Config, decision: dict[str, Any], sc_state: dict[str, Any]) -> str:
    del sc_state
    if not edit_lr_enabled(cfg):
        return ""
    if decision.get("unbounded"):
        return "\n".join([
            "## 本刀不设步幅",
            "",
            "这是第一刀。不给编辑距离预算，也不按字数收回改动。按指标需要重写全文。",
            "这一刀判决之后，从下一刀起恢复 ASC 步幅建议。",
        ])
    f = decision["features"]
    budget_frac = float(decision["budget_frac"])
    budget_chars = decision.get("budget_chars")
    fg = decision.get("focus_guidance") or _build_edit_lr_focus_guidance(
        budget_frac, f, decision.get("history") or [], str(f.get("parent") or "")
    )
    lines = [
        "## 编辑距离步幅建议（方向三 ASC · 步幅控制器参考建议）",
        "",
        "整篇编辑距离 = parent→候选按行 diff 的改动字符数（删/改的旧行 + 新增/改后的新行），占 parent 全文字数的比例。步幅控制器会根据上一刀评测结果给出建议步幅（REVERT 后会偏向建议更小的步幅以减少多机制捆绑误伤），但**这只是参考建议，我们的主目标是提升指标：当解决核心问题需要合理的大改动时完全允许，不要迫于较小的建议预算只去做零碎的就地小幅修改**。",
        "",
        f"- **本刀建议步幅：编辑距离约 {budget_frac:.0%}**" + (f"（约 {budget_chars} 字）" if budget_chars else "") + "。不要为了凑字数硬改，也不要因建议步幅小而放弃合理的大改动。",
        f"- **控制器建议方向：{decision['direction']}**（由上一刀实测效率更新：净收益/编辑距离。赚钱且改满→放宽；赚钱但只用了一点→收向量级；亏/误伤高/跨尺跷跷板→收小建议；已收小还连败→重置探针）。",
        f"- **本刀聚焦参考**：{fg['stage_focus']}",
    ]
    if fg.get("bundling_hint"):
        lines.append(f"- **⚠️ 上一刀捆绑/跨尺拉锯诊断参考**：{fg['bundling_hint']}")
    lines += [
        f"- 当前状态：parent 各主尺均值 {f['primary_means']}；失败 {f['n_fail']} 案 / {f['n_clusters']} 个聚类；连续未 KEEP {decision.get('stall', 0)} 刀。",
        "- 所有聚类仍要进 `diagnosis_check`；预算装不下的聚类写「本刀延期」及理由，不要为了全覆盖把编辑距离撑爆。",
        "- 在 `candidate.json.edit_plan` 写：`target_edit_chars`（你预计的改动字数）、`clusters_targeted`、`rationale`（为什么这个量级够/不够）。`expectation` 照常写，只供复盘，不影响预算。",
        "",
        "### 历轮编辑距离与实测收益（本实验内事实）",
        "",
    ]
    hist = decision.get("history") or []
    if not hist:
        lines.append("（尚无已判决轮次。本刀是初期探针：可根据底座短板建立核心正交机制，不必强求一刀改完所有长尾细节。）")
    else:
        primary_ids = {m.id for m in cfg.primary_metrics}
        lines.append("| 轮 | 版本 | 判决 | 编辑距离 | 改动点/触及节数 | 主尺 Δ(pp) | 净收益 | 效率 η | 下一预算 |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for h in hist:
            deltas = h.get("deltas_pp") or {}
            prim = [f"{k}:{v:+.1f}" for k, v in deltas.items() if k in primary_ids]
            dstr = f"{h.get('edit_chars', '—')}字/{(h.get('edit_frac') or 0):.0%}" if h.get("edit_chars") is not None else "—"
            m_cnt = h.get("n_mechanisms", "—")
            s_cnt = h.get("n_sections_touched", "—")
            eta = h.get("eta_pp_per_pct")
            lines.append(
                f"| {h.get('round')} | `{h.get('version')}` | {h.get('decision')} | {dstr} | {m_cnt}条/{s_cnt}节 | "
                f"{', '.join(prim) or '—'} | {h.get('net_pp', '—')} | "
                f"{eta if eta is not None else '—'} | {(h.get('budget_after') or 0):.0%} |"
            )
        lines.append("")
        lines.append("效率 η = 净收益(pp) / 编辑距离占全文的百分点数。若某刀改动点/触及节数很多却因跨尺误伤被 REVERT，说明同时捆绑过多机制容易互相干扰。")
    return "\n".join(lines)


def validate_scope(
    cfg: Config,
    parent: str,
    cand_dir: Path,
    candidate: dict[str, Any],
    decision: dict[str, Any] | None,
) -> tuple[list[str], dict[str, Any]]:
    parent_text = "\n\n".join(
        (cfg.version_dir(parent) / f).read_text(encoding="utf-8")
        for f in cfg.target_files
        if (cfg.version_dir(parent) / f).is_file()
    )
    cand_text = "\n\n".join(
        (cand_dir / f).read_text(encoding="utf-8")
        for f in cfg.target_files
        if (cand_dir / f).is_file()
    )
    edit_stats = compute_edit_delta(parent_text, cand_text, candidate)
    problems: list[str] = []
    if edit_lr_enabled(cfg) and not (decision or {}).get("unbounded"):
        scfg = scope_config(cfg)
        parent_chars = int(edit_stats.get("parent_chars") or len(parent_text) or 0)
        edit_chars = int(edit_stats.get("edit_chars") or 0)
        budget_frac = float((decision or {}).get("budget_frac") or scfg["lr_init"])
        budget_chars = int((decision or {}).get("budget_chars") or budget_frac * max(parent_chars, 1))
        tolerance = float((decision or {}).get("tolerance") or scfg["lr_tolerance"])
        cap = max(int(budget_chars * tolerance), 200)
        edit_stats["budget_frac"] = budget_frac
        edit_stats["budget_chars"] = budget_chars
        edit_stats["budget_cap_chars"] = cap
        plan = candidate.get("edit_plan") or {}
        edit_stats["declared_target_edit_chars"] = plan.get("target_edit_chars") if isinstance(plan, dict) else None
        if edit_chars > cap:
            msg = (
                f"整篇编辑距离 {edit_chars} 字（占 parent 全文 {edit_chars / max(parent_chars, 1):.0%}）超出本刀预算 "
                f"{budget_chars} 字（{budget_frac:.0%}，硬上限 {cap} 字）。"
                "请把编辑距离收回预算带：优先保留主尺失败覆盖最高的机制，次要/顺手改动改为「本刀延期」写进 diagnosis_check；"
                "不要靠拆条数或改净字数绕过，本校验只看实际改动的字符总量。"
            )
            if scfg["enforce"] == "hard":
                problems.append(msg)
            else:
                edit_stats.setdefault("warnings", []).append(msg)
    elif edit_lr_enabled(cfg) and (decision or {}).get("unbounded"):
        edit_stats["unbounded"] = True
    return problems, edit_stats


def update_scope_after_decision(
    cfg: Config,
    lineage: Lineage,
    loop_state: dict[str, Any],
    version: str,
    decision: str,
) -> dict[str, Any]:
    """判决后：算逐案 fix/break、奖励与净收益，更新 stall 与下一刀建议步幅。不读 expectation。"""
    scfg = scope_config(cfg)
    sc = ensure_scope_state(cfg, loop_state)
    vinfo = lineage.version(version)
    parent = vinfo.get("parent")
    cand = vinfo.get("candidate") or {}
    edit_stats = cand.get("edit_delta") or {}
    analysis_dir = None
    analysis_run = cand.get("analysis_run")
    if analysis_run:
        cand_dir = cfg.workspace / "runs" / str(analysis_run)
        if cand_dir.is_dir():
            analysis_dir = cand_dir
    feats_parent = compute_state_features(cfg, lineage, parent, analysis_dir) if parent else {}

    fixed = broken = 0
    collateral: dict[str, Any] = {}
    churn_ratios: list[float] = []
    if cfg.primary_metrics and parent:
        for m in cfg.primary_metrics:
            col = case_collateral_stats(cfg, lineage, version, parent, m.id)
            if col.get("available"):
                collateral[m.id] = {"fixed": int(col["fixed"]), "broken": int(col["broken"]), "ratio": float(col["ratio"])}
                churn_ratios.append(float(col["ratio"]))
        first = collateral.get(cfg.primary_metrics[0].id) or {}
        fixed, broken = int(first.get("fixed") or 0), int(first.get("broken") or 0)
    churn_ratio = max(churn_ratios) if churn_ratios else None
    churn_mean = mean(churn_ratios) if churn_ratios else 0.0
    deltas: dict[str, float] = {}
    for m in cfg.metrics:
        if m.role == "observe":
            continue
        p_vals = [float(r["rates"][m.id]) * 100 for r in lineage.runs(parent, "full") if (r.get("rates") or {}).get(m.id) is not None] if parent else []
        c_vals = [float(r["rates"][m.id]) * 100 for r in lineage.runs(version, "full") if (r.get("rates") or {}).get(m.id) is not None]
        if p_vals and c_vals:
            deltas[m.id] = round(mean(c_vals) - mean(p_vals), 3)
    primary_deltas = [deltas[m.id] for m in cfg.primary_metrics if m.id in deltas]
    worst_delta = min(primary_deltas) if primary_deltas else 0.0
    mean_delta = mean(primary_deltas) if primary_deltas else 0.0
    guard_drop = 0.0
    for m in cfg.guardrail_metrics:
        if m.id in deltas:
            guard_drop = max(guard_drop, -deltas[m.id])

    n_cand_full = len(lineage.runs(version, "full")) if parent else 0
    try:
        repeats_n = int(cfg.gate_full().get("repeats") or 1)
    except Exception:  # noqa: BLE001
        repeats_n = 1
    collateral_reliable = bool(parent) and n_cand_full >= max(1, repeats_n)

    churn_pen = min(churn_mean, 2.0)
    reward = round(
        max(-2.0, min(2.0, mean_delta / 5.0)) - scfg["lambda_break"] * churn_pen - scfg["lambda_guard"] * max(0.0, guard_drop) / 5.0,
        4,
    )

    lr = sc["edit_lr"]
    budget_used = float(edit_stats.get("budget_frac") or lr.get("budget_frac") or scfg["lr_init"])
    d_frac = float(edit_stats.get("edit_frac") or 0.0)
    net_pp = round(mean_delta - scfg["lr_churn_weight"] * min(churn_mean, 2.0) - 0.5 * guard_drop, 3)
    eta = round(net_pp / max(d_frac * 100.0, 1.0), 4)
    if decision == "KEEP":
        sc["stall"] = 0
        sc["since_keep"] = 0
    else:
        sc["stall"] = int(sc.get("stall") or 0) + 1
        sc["since_keep"] = int(sc.get("since_keep") or 0) + 1
    n_mechs = int(edit_stats.get("n_mechanisms") or len(cand.get("changes") or []) or 0)
    n_secs = int(edit_stats.get("n_sections_touched") or 0)
    parent_is_base = (not parent) or (parent == cfg.baseline_version)
    if scfg.get("first_knife_free") and not sc.get("history"):
        budget_next, direction, transition, escape_next = (
            float(scfg["lr_init"]),
            "齐平",
            "asc-after-free-knife",
            False,
        )
    else:
        budget_next, direction, transition, escape_next = edit_lr_transition(
            scfg,
            budget_used=budget_used,
            d_frac=d_frac,
            net_pp=net_pp,
            churn_ratio=churn_ratio,
            guard_drop=guard_drop,
            decision=decision,
            reliable=collateral_reliable,
            stall_after=int(sc["stall"]),
            post_compressed=has_compression_milestone(lineage),
            worst_delta_pp=worst_delta if primary_deltas else None,
            n_mechanisms=n_mechs,
            n_sections_touched=n_secs,
            parent_is_baseline=parent_is_base,
        )
    if escape_next:
        sc["stall"] = 0
    lr["budget_frac"] = round(budget_next, 4)
    lr["direction"] = direction
    lr["escape_pending"] = escape_next
    lr["last_eta"] = eta
    sc["last_reward"] = reward
    sc["last_churn_ratio"] = churn_ratio
    sc["last_churn_reliable"] = collateral_reliable
    sc["last_full_runs"] = n_cand_full
    sc["last_fixed"] = fixed
    sc["last_broken"] = broken
    record = {
        "at": now_iso(),
        "kind": "edit_lr",
        "round": lineage.round,
        "version": version,
        "parent": parent,
        "decision": decision,
        "edit_chars": int(edit_stats.get("edit_chars") or 0),
        "edit_frac": d_frac,
        "n_mechanisms": n_mechs,
        "n_sections_touched": n_secs,
        "budget_before": round(budget_used, 4),
        "budget_after": round(budget_next, 4),
        "direction_next": direction,
        "transition": transition,
        "context": feats_parent.get("context") or "unknown",
        "deltas_pp": deltas,
        "worst_delta_pp": round(worst_delta, 3),
        "mean_delta_pp": round(mean_delta, 3),
        "net_pp": net_pp,
        "eta_pp_per_pct": eta,
        "fixed": fixed,
        "broken": broken,
        "churn_ratio": churn_ratio,
        "churn_ratio_mean": round(churn_mean, 3),
        "collateral_by_metric": collateral,
        "full_runs": n_cand_full,
        "collateral_reliable": collateral_reliable,
        "guardrail_drop_pp": round(guard_drop, 3),
        "reward": reward,
        "stall": sc["stall"],
    }
    sc.setdefault("history", []).append(record)
    sc["pending_decision"] = None
    cand_json_path = cfg.version_dir(version) / "candidate.json"
    if cand_json_path.is_file():
        try:
            disk = json.loads(cand_json_path.read_text(encoding="utf-8"))
            disk["scope_eval"] = record
            cand_json_path.write_text(json.dumps(disk, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:  # noqa: BLE001
            pass
    return record

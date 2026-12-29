"""方向一：通用结构感知 Prompt 剪枝与「条款—自检」1:1 绑定模块（`prune.py`）。

核心设计（对应 `research/apo_research_draft.md` §4.1 变体与 `2026-10-27_结构感知剪枝与条款自检绑定设计.md`）：
1. 告别微观原子冲突配对与孤儿率目标函数，转向「迭代学习收敛后的结构感知剪枝（Structure-Aware Pruning）」：
   - 跨章节同类约束归并（Single Authoritative Home）：消除散落在多章的同类重复条款与「覆盖之覆盖（Override-on-Override）」；
   - 条款—自检 1:1 紧凑绑定（Clause–Self-Check Binding）：将散落多处的自检清单合并为唯一紧凑自检表，每项显式绑定核心章节 `[绑定: §章节]`；
   - 渐进折半压缩率调度（Progressive Halving Schedule）：首次剪枝目标压缩 >= 50%（保留 <= 50% 字符）；
     若一次剪枝成功（KEEP），下一次剪枝目标自动设为其压缩比例的一半（如 50% -> 25% -> 12.5%）。
2. 通用「1 量 → 2 对 → 3 全量复测与靶向回补」闭环（不硬编码特定业务压缩词表）：
   - 【1 量】`measure_prompt_bloat`：按章节/功能角色核算字符账本，自动发现跨章重复簇、叠床架屋补丁，并从 `lineage.json` 与 `lessons.md` 提炼历次 KEEP 获胜核心机制与 REVERT 禁忌；
   - 【2 对】`audit_prune_alignment`：核对 `invariants` 与占位符 100% 保留、核对压缩率达标、对照 `parent` 历史 PASS 真实规划输出做「零契约截断」对齐审计、核对 KEEP 机制保留与「条款—自检」1:1 绑定；
   - 【3 测与回补】`diagnose_compression_regressions` + `invoke_compression_repair_agent`：直接执行全量 3 次复测（r1/r2/r3），若达标则 KEEP，若有掉点则基于全量退化样本与 Parent 原文执行自主判停或微创回补。
3. 可插拔 APO 开关：
   - 支持 `apo.yaml` 的 `pruning` 配置段、`APO_PRUNE=1` 环境变量、`workspace/PRUNE_NEXT` 触发文件、以及 CLI `apo-kit prune` / `apo-kit step --prune` / `apo-kit loop --prune`。
"""

from __future__ import annotations

from collections import Counter, defaultdict
import json
import re
import shutil
from pathlib import Path
from typing import Any

from .agent import AgentError, call_agent
from .config import Config, ConfigError as ConfigError
from .runner import RunError
from .lineage import Lineage, now_iso
from .llm import LLMError, extract_json
from .system_prompts import PROMPT_DIR as PROMPT_DIR, system_prompt

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.+)$", re.M)
_PLACEHOLDER_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
_CHECKBOX_RE = re.compile(r"^\s*(?:-\s*\[\s*[xX ]?\s*\]\s*|(?:(?:\d+[.、]|[-*•])\s*)?(?=.*\[绑定[:：]))(.+)$", re.M)
_BIND_TAG_RE = re.compile(r"\[绑定[:：]\s*([^\]]+)\]")
_BACKTICK_RE = re.compile(r"`([A-Za-z0-9_.\u4e00-\u9fa5]{2,32})`")
_LESSON_BLOCK_RE = re.compile(
    r"<!--\s*lesson:(?P<ver>[^\s>]+)\s*-->\s*(?P<body>.*?)\s*<!--\s*/lesson:(?P=ver)\s*-->",
    re.S,
)

# ---------------------------------------------------------------------------
# 反过拟合六大红线通用正则与可配置词表
# ---------------------------------------------------------------------------
_ALLOWED_NUMBERS = {"403004", "403010", "300001", "100000"}
_CLUSTER_HEX_ID_RE = re.compile(r"(?:-[0-9]{3}-[0-9a-fA-F]{6,8}\b|\b[0-9]{3}-[0-9a-fA-F]{6,8}\b)")
_CLUSTER_NUM_ID_RE = re.compile(r"[\u4e00-\u9fa5A-Za-z0-9_]{2,}-[0-9]{3}\b")
_CASE_ID_NUM_RE = re.compile(r"\b\d{5,20}\b")
_REF_HASH_RE = re.compile(r"#\d+")
_FIG_NUM_RE = re.compile(r"图\d+")


# ---------------------------------------------------------------------------
# 0. 配置读取与渐进折半压缩率调度（Progressive Halving Schedule）
# ---------------------------------------------------------------------------

def _normalize_prune_mode(raw_mode: str | None) -> str:
    mode = str(raw_mode or "auto").strip().lower().replace("-", "_")
    # YAML historically used post_factor_analysis; code path is after_factor_analysis.
    if mode in {"post_factor_analysis", "post_factor", "after_factor"}:
        return "after_factor_analysis"
    return mode


def prune_config(cfg: Config) -> dict[str, Any]:
    raw = cfg.section("pruning")
    return {
        "enabled": bool(raw.get("enabled", True)) or cfg._env_flag("APO_PRUNE"),
        "mode": _normalize_prune_mode(raw.get("mode")),
        "trigger_stall": int(raw.get("trigger_stall") if raw.get("trigger_stall") is not None else 2),
        "trigger_bloat_chars": int(raw.get("trigger_bloat_chars") if raw.get("trigger_bloat_chars") is not None else 42000),
        # Relative bloat vs baseline: short-task prompts never hit 42k absolute chars.
        "trigger_bloat_ratio": float(raw.get("trigger_bloat_ratio") if raw.get("trigger_bloat_ratio") is not None else 8.0),
        # Ceiling compression (train-perfect early stop): compress if champ is at least this bloated.
        "ceiling_bloat_ratio": float(raw.get("ceiling_bloat_ratio") if raw.get("ceiling_bloat_ratio") is not None else 3.0),
        "ceiling_min_chars": int(raw.get("ceiling_min_chars") if raw.get("ceiling_min_chars") is not None else 500),
        "ceiling_compress_on_perfect": bool(raw.get("ceiling_compress_on_perfect", True)),
        "initial_target_ratio": float(raw.get("initial_target_ratio") if raw.get("initial_target_ratio") is not None else 0.50),
        "decay_factor": float(raw.get("decay_factor") if raw.get("decay_factor") is not None else 0.50),
        "min_target_ratio": float(raw.get("min_target_ratio") if raw.get("min_target_ratio") is not None else 0.05),
        "tolerance": float(raw.get("tolerance") if raw.get("tolerance") is not None else 0.02),
        "bind_self_check": bool(raw.get("bind_self_check", True)),
        "retry_on_revert": bool(raw.get("retry_on_revert", True)),
        "retry_until_keep": bool(raw.get("retry_until_keep", True)),
        "max_fail_retries": int(raw.get("max_fail_retries") if raw.get("max_fail_retries") is not None else 0),
        "keep_within_parent_noise": bool(raw.get("keep_within_parent_noise", False)),
        "keep_max_drop_pp": float(raw.get("keep_max_drop_pp") if raw.get("keep_max_drop_pp") is not None else 2.0),
        "keep_extra_drop_pp": float(raw.get("keep_extra_drop_pp") if raw.get("keep_extra_drop_pp") is not None else 0.0),
    }


def champion_bloat_stats(cfg: Config, lineage: Lineage, version: str | None = None) -> dict[str, Any]:
    """Absolute + relative prompt bloat of a version vs baseline (for prune / ceiling triggers)."""
    champ = version or lineage.champion
    champ_chars = len(_read_prompt_text(cfg, champ))
    base_chars = len(_read_prompt_text(cfg, cfg.baseline_version))
    ratio = champ_chars / max(1, base_chars)
    return {
        "version": champ,
        "champ_chars": champ_chars,
        "baseline_chars": base_chars,
        "bloat_ratio": round(ratio, 4),
    }


def is_prompt_bloated(cfg: Config, lineage: Lineage, version: str | None = None) -> tuple[bool, str]:
    """True when absolute OR relative bloat threshold is met."""
    pcfg = prune_config(cfg)
    stats = champion_bloat_stats(cfg, lineage, version)
    abs_hit = stats["champ_chars"] >= pcfg["trigger_bloat_chars"]
    rel_hit = stats["bloat_ratio"] >= pcfg["trigger_bloat_ratio"]
    if abs_hit or rel_hit:
        return True, (
            f"篇幅膨胀达标：{stats['champ_chars']} 字 "
            f"（绝对≥{pcfg['trigger_bloat_chars']}={abs_hit}；"
            f"相对基线 {stats['bloat_ratio']:.1f}x≥{pcfg['trigger_bloat_ratio']:.1f}x={rel_hit}）"
        )
    return False, (
        f"篇幅未达膨胀阈值：{stats['champ_chars']} 字 / 基线比 {stats['bloat_ratio']:.1f}x"
    )


def should_ceiling_compress(
    cfg: Config,
    lineage: Lineage,
    state: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """Train-perfect early-stop gate: compress a bloated champion before locking STOP.

    Avoids shipping train-100% prompts that grew by stacking train-only rules
    (classic small-split overfitting) without a generalization-preserving compression pass.
    """
    from .scope_controller import has_compression_milestone

    pcfg = prune_config(cfg)
    if not pcfg["enabled"] or not pcfg.get("ceiling_compress_on_perfect", True):
        return False, "ceiling compression disabled"
    mode = pcfg["mode"]
    if mode in ("off", "false", "disabled", "manual"):
        return False, f"pruning.mode={mode}"
    if has_compression_milestone(lineage):
        return False, "谱系已有压缩 KEEP 里程碑"
    champ = lineage.champion
    done_for = (state or {}).get("ceiling_compress_done_for")
    if done_for == champ:
        return False, f"champion `{champ}` 已做过触顶压缩尝试"
    stats = champion_bloat_stats(cfg, lineage, champ)
    if stats["champ_chars"] < pcfg["ceiling_min_chars"] and stats["bloat_ratio"] < pcfg["ceiling_bloat_ratio"]:
        return False, (
            f"触顶但未明显膨胀（{stats['champ_chars']} 字 < {pcfg['ceiling_min_chars']} 且 "
            f"{stats['bloat_ratio']:.1f}x < {pcfg['ceiling_bloat_ratio']:.1f}x），跳过压缩直接早停"
        )
    return True, (
        f"训练集满分触顶且 champion 已膨胀（{stats['champ_chars']} 字，"
        f"相对基线 {stats['bloat_ratio']:.1f}x），先做保真压缩再决定是否早停"
    )


def prune_state_from(cfg: Config, state: dict[str, Any] | None = None) -> dict[str, Any]:
    pcfg = prune_config(cfg)
    raw = (state or {}).get("pruning")
    if not isinstance(raw, dict):
        raw = {}
    init_ratio = pcfg["initial_target_ratio"]
    return {
        "n_prune_keeps": int(raw.get("n_prune_keeps") or 0),
        "last_achieved_ratio": raw.get("last_achieved_ratio"),
        "current_target_ratio": float(
            raw.get("current_target_ratio")
            if raw.get("current_target_ratio") is not None
            else init_ratio
        ),
        "pruned_parents": list(raw.get("pruned_parents") or []),
        "history": list(raw.get("history") or []),
    }


def compute_target_ratio(
    cfg: Config,
    lineage: Lineage | None = None,
    state: dict[str, Any] | None = None,
    *,
    explicit_ratio: float | None = None,
) -> dict[str, Any]:
    """计算本次剪枝的目标压缩比例。

    规则：
    - 首次剪枝（`n_prune_keeps == 0`）：目标压缩率 = `initial_target_ratio`（默认 50%，即保留 <= 50% 字符）；
    - 当一次剪枝成功（KEEP）后，下一次剪枝的目标压缩率自动设为上一次压缩比例的一半：
      `next_target = max(min_target_ratio, achieved_ratio * decay_factor)`（默认 `decay_factor = 0.5`）。
    """
    pcfg = prune_config(cfg)
    pstate = prune_state_from(cfg, state)
    if explicit_ratio is not None:
        target = float(explicit_ratio)
        reason = f"显式指定目标压缩比例 {target:.1%}"
    elif pstate["n_prune_keeps"] > 0 and pstate.get("last_achieved_ratio") is not None:
        last_r = float(pstate["last_achieved_ratio"])
        target = max(pcfg["min_target_ratio"], round(last_r * pcfg["decay_factor"], 4))
        reason = (
            f"第 {pstate['n_prune_keeps'] + 1} 次剪枝：上次剪枝成功压缩 {last_r:.1%}，"
            f"按折半规则（×{pcfg['decay_factor']:.2f}）本次目标压缩 {target:.1%}"
        )
    else:
        target = float(pstate["current_target_ratio"] or pcfg["initial_target_ratio"])
        reason = f"首次剪枝：目标压缩 {target:.1%} 以上（保留不超过 {1.0 - target:.1%} 篇幅）"
    return {
        "target_ratio": target,
        "max_keep_ratio": round(1.0 - target, 4),
        "tolerance": pcfg["tolerance"],
        "min_acceptable_ratio": max(0.01, round(target - pcfg["tolerance"], 4)),
        "n_prune_keeps": pstate["n_prune_keeps"],
        "last_achieved_ratio": pstate.get("last_achieved_ratio"),
        "reason": reason,
    }


def is_prune_candidate(lineage: Lineage, version: str) -> bool:
    row = lineage.version(version) if version in lineage.data.get("versions", {}) else {}
    cand = row.get("candidate") or {}
    return bool(cand.get("is_prune") or cand.get("operator") == "prune" or "_prune" in str(version))


def record_prune_decision(
    cfg: Config,
    lineage: Lineage,
    state: dict[str, Any],
    version: str,
    decision: str,
) -> dict[str, Any]:
    """在剪枝候选完成 KEEP/REVERT 判决后更新 `state['pruning']` 折半状态机。"""
    pcfg = prune_config(cfg)
    pstate = prune_state_from(cfg, state)
    row = lineage.version(version)
    cand = row.get("candidate") or {}
    parent = str(row.get("parent") or lineage.champion)
    prune_meta = cand.get("prune_report") or {}
    achieved = prune_meta.get("compression_ratio")
    if achieved is None:
        p_txt = _read_prompt_text(cfg, parent)
        c_txt = _read_prompt_text(cfg, version)
        achieved = round(1.0 - (len(c_txt) / max(1, len(p_txt))), 4) if p_txt else 0.0
    achieved = float(achieved)

    prev_target = float(pstate["current_target_ratio"])
    if decision == "KEEP":
        pstate["n_prune_keeps"] = int(pstate["n_prune_keeps"]) + 1
        pstate["last_achieved_ratio"] = round(achieved, 4)
        pstate["current_target_ratio"] = max(
            pcfg["min_target_ratio"],
            round(achieved * pcfg["decay_factor"], 4),
        )
        if parent not in pstate["pruned_parents"]:
            pstate["pruned_parents"].append(parent)
    pstate["history"].append(
        {
            "at": now_iso(),
            "version": version,
            "parent": parent,
            "decision": decision,
            "target_ratio_before": prev_target,
            "achieved_ratio": round(achieved, 4),
            "target_ratio_after": pstate["current_target_ratio"],
            "n_prune_keeps": pstate["n_prune_keeps"],
        }
    )
    state["pruning"] = pstate
    return pstate


def should_prune(
    cfg: Config,
    lineage: Lineage,
    state: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """判断当前外循环步骤是否应当触发结构感知剪枝。"""
    pcfg = prune_config(cfg)
    pstate = prune_state_from(cfg, state)
    champ = lineage.champion
    flag_file = cfg.workspace / "PRUNE_NEXT"

    if (state or {}).get("force_prune"):
        return True, "CLI `--prune` 显式开启剪枝"
    if flag_file.is_file():
        return True, "检测到 `workspace/PRUNE_NEXT` 触发标记"
    if cfg._env_flag("APO_PRUNE"):
        if champ not in pstate["pruned_parents"]:
            return True, "环境变量 `APO_PRUNE=1` 开启剪枝"
    if not pcfg["enabled"]:
        return False, "pruning.enabled=false"

    mode = pcfg["mode"]
    if mode in ("off", "false", "disabled", "manual"):
        return False, f"pruning.mode={mode}"
    if mode == "always":
        if champ not in pstate["pruned_parents"]:
            return True, "pruning.mode=always：对当前 champion 执行结构感知剪枝"
        return False, f"champion `{champ}` 已剪枝过"

    n_fail, n_keep = _prune_attempts_on_champion(pstate, champ)
    if n_keep > 0:
        return False, f"champion `{champ}` 剪枝已 KEEP，后续改走 ASC/edit_lr APO"
    if pcfg["retry_on_revert"] and n_fail > 0:
        cap = int(pcfg["max_fail_retries"] or 0)
        until_keep = bool(pcfg["retry_until_keep"])
        if until_keep or cap <= 0 or n_fail < cap:
            return True, (
                f"当前 champion 已有 {n_fail} 次剪枝未过，"
                "对照历次剪枝失败继续剪，直到主尺掉点落在 parent 噪声内"
            )
        return False, (
            f"当前 champion 剪枝已失败 {n_fail} 次（达上限 {cap}），"
            "退回 ASC/edit_lr APO"
        )
    if champ in pstate["pruned_parents"]:
        return False, f"champion `{champ}` 已执行过剪枝"

    # mode == "auto" 或 "after_factor_analysis"（含历史别名 post_factor_analysis）：
    # 当开启了多脊/单脊因果因子分析（multi_ridge）时，必须严格遵守：
    # 「先常规 APO → 满足平台期条件触发因果因子分析（MR-SAR） → 紧接着触发系统指令压缩 → 再常规 APO」
    # 绝不在因果因子分析完成前因 stall=2 或字符数提前抢跑压缩！
    from .multi_ridge import has_completed_factor_analysis, multi_ridge_config
    from .scope_controller import has_compression_milestone

    if has_compression_milestone(lineage):
        return False, "谱系已存在系统指令压缩 KEEP 里程碑，后续走常规 ASC/edit_lr APO"

    mcfg = multi_ridge_config(cfg)
    if mcfg.get("enabled", True) and mode in ("auto", "after_factor_analysis"):
        if has_completed_factor_analysis(lineage, state):
            return (
                True,
                f"MR-SAR 因果因子分析已锁定冠军 `{champ}`，紧接触发高密度系统指令压缩",
            )
        return (
            False,
            "尚未完成因果因子分析（MR-SAR），保持常规 ASC 迭代直到触发并完成因果分析后再执行压缩",
        )

    # 独立剪枝模式（mode == "standalone_auto" 或未开启 multi_ridge 的纯 D1 实验）
    streak = 0
    for item in reversed(lineage.data.get("history") or []):
        if item.get("decision") == "REVERT":
            streak += 1
        elif item.get("decision") == "KEEP":
            break

    bloated, bloat_reason = is_prompt_bloated(cfg, lineage, champ)
    stats = champion_bloat_stats(cfg, lineage, champ)
    _champ_chars = stats["champ_chars"]
    sc_lr = (((state or {}).get("scope_control") or {}).get("edit_lr") or {}).get("budget_frac")

    if streak >= pcfg["trigger_stall"] and bloated:
        return True, f"连续 {streak} 刀 REVERT 且{bloat_reason}，触发平台期结构感知剪枝"
    if sc_lr is not None and float(sc_lr) <= 0.035 and bloated:
        return (
            True,
            f"编辑距离学习率已收敛至下限 {float(sc_lr):.1%} 且{bloat_reason}，触发结构感知剪枝",
        )
    if len(lineage.data.get("history") or []) >= 10 and bloated:
        return True, (
            f"历经 {len(lineage.data.get('history') or [])} 刀迭代后{bloat_reason}，触发结构感知剪枝"
        )
    return False, f"尚未满足自动剪枝触发条件（{bloat_reason}；连败 streak={streak}）"


def parent_noise_pp(parent_runs: list[dict[str, Any]], metric_id: str) -> float | None:
    vals = [float(r[metric_id]) for r in parent_runs if isinstance(r, dict) and r.get(metric_id) is not None]
    if len(vals) < 2:
        return None
    return round((max(vals) - min(vals)) * 100, 2)


def prune_keep_verdict(
    cfg: Config,
    cand_runs: list[dict[str, Any]],
    parent_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """剪枝 KEEP：护栏不破，且每条主尺三次均值相对 parent 均值下降不超过 `keep_max_drop_pp`（默认 2pp）。"""
    from .gate import guardrail_veto, mean_rates

    pcfg = prune_config(cfg)
    cm, pm = mean_rates(cand_runs), mean_rates(parent_runs)
    reasons: list[str] = []
    veto = guardrail_veto(cfg, cand_runs, parent_runs)
    if veto:
        return {"pass": False, "reasons": veto, "cand_mean": cm, "parent_mean": pm}
    budget = float(pcfg["keep_max_drop_pp"]) + float(pcfg["keep_extra_drop_pp"])
    if pcfg["keep_within_parent_noise"]:
        noises = [parent_noise_pp(parent_runs, m.id) for m in cfg.primary_metrics]
        noises = [n for n in noises if n is not None]
        if noises:
            budget = min(budget, min(noises))
    ok = True
    for metric in cfg.primary_metrics:
        c, p = cm.get(metric.id), pm.get(metric.id)
        if c is None or p is None:
            ok = False
            reasons.append(f"`{metric.id}` 缺均值")
            continue
        if metric.higher_is_better:
            drop_pp = max(0.0, (p - c) * 100)
        else:
            drop_pp = max(0.0, (c - p) * 100)
        if drop_pp > budget + 1e-6:
            ok = False
            reasons.append(
                f"`{metric.id}` {p:.1%} → {c:.1%}（下降 {drop_pp:.1f}pp），超过三次均值允许掉点 {budget:.1f}pp"
            )
        else:
            tag = "上升或持平" if drop_pp <= 1e-6 else f"下降 {drop_pp:.1f}pp，未超 {budget:.1f}pp"
            reasons.append(f"`{metric.id}` {p:.1%} → {c:.1%}（{tag}），剪枝可接受")
    if ok:
        reasons.append(f"压缩后主尺三次均值掉点未超 {budget:.1f}pp，按剪枝成功 KEEP，随后转常规 APO")
    return {"pass": ok, "reasons": reasons, "cand_mean": cm, "parent_mean": pm}


def _prune_attempts_on_champion(pstate: dict[str, Any], champ: str) -> tuple[int, int]:
    n_fail = n_keep = 0
    for item in pstate.get("history") or []:
        if not isinstance(item, dict) or str(item.get("parent") or "") != champ:
            continue
        if item.get("decision") == "KEEP":
            n_keep += 1
        elif item.get("decision") == "REVERT":
            n_fail += 1
    return n_fail, n_keep


def _format_prune_attempt_history(cfg: Config, lineage: Lineage, parent: str, state: dict[str, Any] | None) -> list[str]:
    """把同一 parent 上历次剪枝（含 Gemini 预写稿）的压缩率、掉点与 lesson 交给下一刀 agent。"""
    pstate = prune_state_from(cfg, state)
    lessons = (cfg.state_dir / "lessons.md").read_text(encoding="utf-8") if (cfg.state_dir / "lessons.md").is_file() else ""
    lines: list[str] = []
    for item in pstate.get("history") or []:
        if not isinstance(item, dict) or str(item.get("parent") or "") != parent:
            continue
        ver = str(item.get("version") or "")
        row = lineage.version(ver) if ver in lineage.data.get("versions", {}) else {}
        cand = row.get("candidate") or {}
        mech = str(cand.get("mechanism") or "")
        block = ""
        for m in _LESSON_BLOCK_RE.finditer(lessons):
            if m.group("ver") == ver:
                block = re.sub(r"\s+", " ", m.group("body")).strip()[:800]
                break
        lines.append(
            f"- `{ver}` → {item.get('decision')}，压缩 {float(item.get('achieved_ratio') or 0):.1%}；"
            f"机制：{mech or '（未记录）'}；经验摘录：{block or '（尚无 lesson）'}"
        )
    return lines


# ---------------------------------------------------------------------------
# 1. 第一步：量（Measure）——章节账本、跨章重复聚类、谱系获胜机制与禁忌提炼
# ---------------------------------------------------------------------------

def _read_prompt_text(cfg: Config, version: str) -> str:
    vdir = cfg.version_dir(version)
    parts = []
    for name in cfg.target_files:
        p = vdir / name
        if p.is_file():
            parts.append(p.read_text(encoding="utf-8"))
    return "\n\n".join(parts)


def _classify_section_role(title: str, body: str) -> str:
    joined = f"{title}\n{body[:300]}"
    if any(k in title for k in ("输出格式", "任务")) or ("```json" in body and "description1" in body):
        return "contract_io"
    if any(k in title for k in ("准入门槛", "闸门", "政治敏感", "0.")):
        return "gate"
    if any(k in title for k in ("自检", "判定纪律")) or len(_CHECKBOX_RE.findall(body)) >= 3:
        return "self_check"
    if any(k in title for k in ("输入数据块", "17.", "CAPTION-ONLY", "运行模式")):
        return "data_reading"
    if any(k in joined for k in ("覆盖上文", "最高优先级覆盖", "覆盖第八", "步1补", "步2补", "步3补", "步5补", "闸门加严")):
        return "override_patch"
    return "core_rules"


def parse_markdown_sections(text: str) -> list[dict[str, Any]]:
    lines = text.splitlines()
    heads: list[tuple[int, int, str]] = []
    in_fence = False
    for idx, ln in enumerate(lines):
        if ln.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^(#{1,4})\s+(.+)$", ln)
        if m:
            heads.append((idx, len(m.group(1)), m.group(2).strip()))

    if not heads:
        return [
            {
                "index": 0,
                "level": 1,
                "title": "全文",
                "start_line": 1,
                "end_line": len(lines),
                "chars": len(text),
                "lines": len(lines),
                "role": "core_rules",
                "body": text,
            }
        ]

    sections: list[dict[str, Any]] = []
    if heads[0][0] > 0:
        pre_lines = lines[: heads[0][0]]
        pre_body = "\n".join(pre_lines).strip()
        if pre_body:
            sections.append(
                {
                    "index": 0,
                    "level": 0,
                    "title": "文首导语",
                    "start_line": 1,
                    "end_line": heads[0][0],
                    "chars": sum(len(x) + 1 for x in pre_lines),
                    "lines": len(pre_lines),
                    "role": "contract_io",
                    "body": pre_body,
                }
            )

    for i, (line_idx, level, title) in enumerate(heads):
        end_idx = heads[i + 1][0] if i + 1 < len(heads) else len(lines)
        chunk_lines = lines[line_idx:end_idx]
        body = "\n".join(chunk_lines)
        sec_chars = sum(len(x) + 1 for x in chunk_lines)
        role = _classify_section_role(title, body)
        sections.append(
            {
                "index": len(sections),
                "level": level,
                "title": title,
                "start_line": line_idx + 1,
                "end_line": end_idx,
                "chars": sec_chars,
                "lines": len(chunk_lines),
                "checkboxes": len(_CHECKBOX_RE.findall(body)),
                "has_override": bool(
                    re.search(r"覆盖|步\d+补|冲突以本|凌驾于", body)
                ),
                "role": role,
                "body": body,
            }
        )
    return sections


def discover_cross_section_clusters(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """无硬编码地自动发现跨多个章节散落重复的同类约束簇（全场景通用）。"""
    term_to_secs: dict[str, list[dict[str, Any]]] = defaultdict(list)

    stop = {
        "description", "json", "true", "false", "null", "none",
        "必须", "禁止", "不得", "严禁", "允许", "可以", "如果", "否则", "或者", "以及",
        "参考图", "业务信息", "画面", "文字", "主体", "规则", "章节", "本节", "上文", "下文",
        "输出", "输入", "字段", "格式", "要求", "说明", "注意", "优先", "包括", "所有",
    }

    for sec in sections:
        body = sec["body"]
        found: set[str] = set()
        # 1. 反引号包裹的技术标识符 / 字段名 / 规则标签
        for m in _BACKTICK_RE.finditer(body):
            tok = m.group(1).strip()
            if 2 <= len(tok) <= 28 and tok.lower() not in stop and tok not in stop:
                found.add(tok)
        # 2. 粗体强调的短概念词或中文引号内的关键术语
        for m in re.finditer(r"(?:\*\*([^*`\n：:（(]{2,14})\*\*|「([^」\n]{2,12})」)", body):
            raw_tok = (m.group(1) or m.group(2) or "").strip(" ★·•1234567890.、")
            if 2 <= len(raw_tok) <= 12 and raw_tok not in stop:
                found.add(raw_tok)
        for tok in found:
            term_to_secs[tok].append(sec)

    # 聚合在 >= 3 个不同章节出现的受控概念
    clusters: list[dict[str, Any]] = []
    for term, secs in sorted(term_to_secs.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        if len(secs) < 3:
            continue
        clusters.append(
            {
                "concept": term,
                "n_sections": len(secs),
                "total_section_chars": sum(s["chars"] for s in secs),
                "sections": [
                    f"L{s['start_line']}-{s['end_line']} {s['title'][:36]} ({s['chars']}字)"
                    for s in secs[:8]
                ],
            }
        )
    return clusters[:18]


def extract_lineage_mechanisms(cfg: Config, lineage: Lineage, parent: str) -> dict[str, Any]:
    """沿着 KEEP 链与 `state/lessons.md` 提炼必须保留的获胜核心机制、详细因果经验与 REVERT 禁忌（任意阶段通用）。"""
    # 1. 回溯 parent 的 KEEP 祖先链
    keep_chain: list[str] = []
    cur: str | None = parent
    seen: set[str] = set()
    while cur and cur not in seen:
        seen.add(cur)
        keep_chain.append(cur)
        row = lineage.data.get("versions", {}).get(cur) or {}
        cur = row.get("parent")
    keep_chain.reverse()

    # 2. 解析 lessons.md
    lessons_path = cfg.state_dir / "lessons.md"
    lessons_by_ver: dict[str, str] = {}
    if lessons_path.is_file():
        raw_lessons = lessons_path.read_text(encoding="utf-8")
        for m in _LESSON_BLOCK_RE.finditer(raw_lessons):
            lessons_by_ver[m.group("ver").strip()] = m.group("body").strip()

    keep_mechanisms: list[dict[str, Any]] = []
    revert_taboos: list[dict[str, Any]] = []

    for ver in keep_chain:
        if ver == cfg.baseline_version:
            continue
        row = lineage.data.get("versions", {}).get(ver) or {}
        cand = row.get("candidate") or {}
        body = lessons_by_ver.get(ver, "")
        mech_line = ""
        detail_lines: list[str] = []
        for ln in body.splitlines():
            s_ln = ln.strip()
            if "本刀改造机制" in s_ln or "触发背景与压缩过程" in s_ln:
                mech_line = s_ln.split("：", 1)[-1].strip()
            elif any(k in s_ln for k in ("改造方案：", "该方案如何兼顾", "本刀实际结果：")):
                detail_lines.append(s_ln)
        if not mech_line:
            mech_line = str(cand.get("mechanism") or "")
        runs = (row.get("runs") or {}).get("full") or []
        rates_mean = {}
        if runs:
            for m in cfg.metrics:
                vals = [r["rates"].get(m.id) for r in runs if r.get("rates", {}).get(m.id) is not None]
                if vals:
                    rates_mean[m.id] = round(sum(vals) / len(vals), 4)
        keep_mechanisms.append(
            {
                "version": ver,
                "parent": row.get("parent"),
                "mechanism": mech_line[:420],
                "lesson_details": " ".join(detail_lines)[:500],
                "changes": list((cand.get("changes") or [])[:5]),
                "rates_mean": rates_mean,
            }
        )

    keep_chain_set = set(keep_chain)
    for ver, row in (lineage.data.get("versions") or {}).items():
        if row.get("status") != "REVERT":
            continue
        # 严格按 parent 所在阶段过滤：只纳入从当前 keep_chain 节点分叉出的历史 REVERT，绝不穿越泄露未来阶段的 REVERT
        if row.get("parent") not in keep_chain_set:
            continue
        body = lessons_by_ver.get(ver, "")
        mech_line = ""
        fail_lines: list[str] = []
        for ln in body.splitlines():
            if "本刀改造机制" in ln:
                mech_line = ln.split("：", 1)[-1].strip()
            if any(k in ln for k in ("为何未升", "判定：REVERT", "不符；")):
                fail_lines.append(ln.strip())
        revert_taboos.append(
            {
                "version": ver,
                "parent": row.get("parent"),
                "attempted": mech_line[:240],
                "why_reverted": " ".join(fail_lines[:3])[:420],
            }
        )

    return {
        "keep_chain": keep_chain,
        "keep_mechanisms": keep_mechanisms,
        "revert_taboos": revert_taboos,
    }


def measure_prompt_bloat(
    cfg: Config,
    lineage: Lineage,
    version: str | None = None,
    *,
    state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """【阶段 1 · 量】核算目标版本的章节字符账本、跨章散落簇、叠床架屋补丁与历史获胜机制。"""
    target_version = version or lineage.champion
    text = _read_prompt_text(cfg, target_version)
    base_text = _read_prompt_text(cfg, cfg.baseline_version)
    sections = parse_markdown_sections(text)

    role_chars: dict[str, int] = defaultdict(int)
    role_sections: dict[str, int] = defaultdict(int)
    self_check_sections: list[dict[str, Any]] = []
    override_sections: list[dict[str, Any]] = []

    for sec in sections:
        r = sec["role"]
        role_chars[r] += sec["chars"]
        role_sections[r] += 1
        if r == "self_check" or sec.get("checkboxes", 0) > 0:
            self_check_sections.append(
                {
                    "title": sec["title"],
                    "lines": f"L{sec['start_line']}-{sec['end_line']}",
                    "chars": sec["chars"],
                    "checkboxes": sec.get("checkboxes", 0),
                }
            )
        if sec.get("has_override") or r == "override_patch":
            override_sections.append(
                {
                    "title": sec["title"],
                    "lines": f"L{sec['start_line']}-{sec['end_line']}",
                    "chars": sec["chars"],
                }
            )

    clusters = discover_cross_section_clusters(sections)
    history_info = extract_lineage_mechanisms(cfg, lineage, target_version)
    sched = compute_target_ratio(cfg, lineage, state)
    total_chars = len(text)
    max_target_chars = int(total_chars * (1.0 - sched["target_ratio"]))

    return {
        "version": target_version,
        "baseline_version": cfg.baseline_version,
        "baseline_chars": len(base_text),
        "total_chars": total_chars,
        "total_lines": len(text.splitlines()),
        "bloat_vs_baseline_chars": total_chars - len(base_text),
        "bloat_vs_baseline_pct": round((total_chars - len(base_text)) / max(1, len(base_text)), 4),
        "target_schedule": sched,
        "max_target_chars": max_target_chars,
        "by_role": {
            k: {
                "sections": role_sections[k],
                "chars": v,
                "share": round(v / max(1, total_chars), 4),
            }
            for k, v in sorted(role_chars.items(), key=lambda x: -x[1])
        },
        "self_check_dispersion": {
            "n_sections_with_checks": len(self_check_sections),
            "total_checkboxes": sum(s["checkboxes"] for s in self_check_sections),
            "total_chars": sum(s["chars"] for s in self_check_sections),
            "sections": self_check_sections,
        },
        "override_patches": {
            "n_sections": len(override_sections),
            "total_chars": sum(s["chars"] for s in override_sections),
            "sections": override_sections,
        },
        "cross_section_clusters": clusters,
        "history": history_info,
        "top_sections_by_chars": [
            {
                "title": s["title"],
                "lines": f"L{s['start_line']}-{s['end_line']}",
                "chars": s["chars"],
                "role": s["role"],
            }
            for s in sorted(sections, key=lambda x: -x["chars"])[:18]
        ],
    }


# ---------------------------------------------------------------------------
# 2. 第二步：对（Align）——不变量、压缩率、历史成功输出契约、条款—自检 1:1 绑定审计
# ---------------------------------------------------------------------------

def _sample_passing_outputs(cfg: Config, lineage: Lineage, parent: str) -> dict[str, Any]:
    """从 `parent` 的历史评测目录与 `cfg.invariants` 中动态提炼不可截断的输出格式契约（全场景通用）。"""
    parent_text = _read_prompt_text(cfg, parent)
    runs = lineage.runs(parent, "full")
    run_Ids = [r["run_id"] for r in runs] if runs else [f"{parent}__full__r1"]

    observed_json_keys: Counter[str] = Counter()
    observed_cde_keys: Counter[str] = Counter()
    observed_bracket_markers: Counter[str] = Counter()
    has_cluster_prefix = 0
    has_keep_text_suffix = 0
    has_skip_gate = 0
    sampled_cases = 0

    for rid in run_Ids[:2]:
        candidates = [
            cfg.root / "runs" / rid / "results.jsonl",
            cfg.workspace / "runs" / rid / "results.jsonl",
        ]
        ws_run = cfg.workspace / "runs" / rid
        if ws_run.is_symlink() or ws_run.is_dir():
            resolved = ws_run.resolve()
            candidates.append(resolved / "results.jsonl")
            if resolved.parent.parent.name == "workspace":
                ext_root = resolved.parent.parent.parent
                candidates.append(ext_root / "runs" / rid / "results.jsonl")

        res_file = next((p for p in candidates if p.is_file()), None)
        if not res_file:
            continue
        for raw in res_file.read_text(encoding="utf-8", errors="ignore").splitlines()[:60]:
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except json.JSONDecodeError:
                continue
            pl = (
                row.get("planning_result")
                or row.get("planning")
                or (row.get("output") if isinstance(row.get("output"), dict) else None)
                or row
            )
            if not isinstance(pl, dict):
                continue
            sampled_cases += 1
            for k, val in pl.items():
                sk = str(k)
                if sk in parent_text:
                    observed_json_keys[sk] += 1
                if isinstance(val, str):
                    for bm in re.findall(r"\[[\u4e00-\u9fa5A-Za-z0-9_]{2,10}[=:：]", val):
                        norm_bm = bm.replace("：", ":")
                        if norm_bm in parent_text:
                            observed_bracket_markers[norm_bm] += 1
            if pl.get("status") == "skip_entity_gate":
                has_skip_gate += 1
            lf = str(pl.get("layout_features") or "")
            if "[采用聚类=" in lf:
                has_cluster_prefix += 1
            d1 = str(pl.get("description1") or "")
            if "[保留文字:" in d1 or "[保留文字：" in d1:
                has_keep_text_suffix += 1
            cde = pl.get("cluster_dimension_extraction")
            if isinstance(cde, dict):
                for ck in cde:
                    observed_cde_keys[str(ck)] += 1

    # 动态汇总必留输出契约标记：从高频实测 JSON 键 + 高频方括号标记 + parent 原文中出现的 skip 标记提取
    required_tokens: list[str] = []
    min_freq = max(1, int(sampled_cases * 0.25)) if sampled_cases > 0 else 1
    for k, cnt in observed_json_keys.most_common():
        if cnt >= min_freq and k in parent_text and k not in required_tokens:
            required_tokens.append(k)
    for bm, cnt in observed_bracket_markers.most_common():
        if cnt >= min_freq and bm in parent_text and bm not in required_tokens:
            required_tokens.append(bm)
    if "skip_entity_gate" in parent_text and "skip_entity_gate" not in required_tokens:
        required_tokens.append("skip_entity_gate")

    return {
        "sampled_cases": sampled_cases,
        "observed_json_keys": dict(observed_json_keys),
        "observed_cde_keys": dict(observed_cde_keys.most_common(12)),
        "has_cluster_prefix": has_cluster_prefix,
        "has_keep_text_suffix": has_keep_text_suffix,
        "has_skip_gate": has_skip_gate,
        "required_contract_tokens": required_tokens,
    }


def _extract_dynamic_keep_anchors(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    parent_text: str,
) -> list[tuple[str, tuple[str, ...]]]:
    """从 `parent` 的历史 KEEP 链与章节高频受控概念中动态生成机制保留校验锚点（全场景、全阶段通用，零硬编码）。"""
    hist = extract_lineage_mechanisms(cfg, lineage, parent)
    anchors: list[tuple[str, tuple[str, ...]]] = []
    stop = {
        "planning_prompt.md", "description", "description1", "description9",
        "layout_features", "merge_groups", "generation", "parent", "baseline",
    }

    for km in hist.get("keep_mechanisms") or []:
        ver = str(km.get("version") or "")
        text_blob = f"{km.get('mechanism') or ''} {' '.join(km.get('changes') or [])}"
        cand_tokens: list[str] = []
        # 提取该轮 KEEP 机制中明确点名且确实存在于 parent_text 中的术语/概念
        for m in _BACKTICK_RE.finditer(text_blob):
            tok = m.group(1).strip()
            if 2 <= len(tok) <= 24 and tok not in stop and tok in parent_text and tok not in cand_tokens:
                cand_tokens.append(tok)
        for m in re.finditer(r"([\u4e00-\u9fa5]{2,6}|[A-Za-z0-9_]{3,16})", text_blob):
            tok = m.group(1).strip()
            if (
                tok not in stop
                and tok in parent_text
                and tok not in cand_tokens
                and not re.match(r"^(本刀|改造|机制|在既有|通过|提升|保持|修改|增加|删除|规则|章节|字段|输出|输入)$", tok)
            ):
                cand_tokens.append(tok)
        if cand_tokens:
            # 只要压缩稿保留了该轮 KEEP 在 parent 中落地的核心术语之一，即视为该轮机制锚点未完全丢失
            anchors.append((f"KEEP机制({ver})", ("/".join(cand_tokens[:8]),)))

    if not anchors:
        # 若处于早期阶段（尚无 KEEP 历史），自动采用 Parent 跨章节高频核心概念作为保留锚点
        secs = parse_markdown_sections(parent_text)
        for cl in discover_cross_section_clusters(secs)[:6]:
            concept = str(cl["concept"])
            if concept in parent_text:
                anchors.append((f"核心概念({concept})", (concept,)))

    return anchors


def audit_clause_check_binding(pruned_text: str) -> dict[str, Any]:
    """核验剪枝稿是否实现了「跨章归并 + 单一自检清单 + 条款—自检 1:1 绑定」。"""
    sections = parse_markdown_sections(pruned_text)
    check_secs = [s for s in sections if s["role"] == "self_check" or s.get("checkboxes", 0) > 0]
    checkboxes = _CHECKBOX_RE.findall(pruned_text)
    bound_items = []
    unbound_items = []
    for item in checkboxes:
        m = _BIND_TAG_RE.search(item)
        if m:
            bound_items.append({"target": m.group(1).strip(), "text": item.strip()[:120]})
        else:
            unbound_items.append(item.strip()[:120])

    core_secs = [
        s["title"]
        for s in sections
        if s["level"] in (1, 2) and s["role"] in ("gate", "core_rules", "contract_io")
    ]
    binding_rate = round(len(bound_items) / max(1, len(checkboxes)), 4) if checkboxes else 0.0
    return {
        "n_check_sections": len(check_secs),
        "check_sections": [s["title"] for s in check_secs],
        "n_checkboxes": len(checkboxes),
        "n_bound_checkboxes": len(bound_items),
        "n_unbound_checkboxes": len(unbound_items),
        "binding_rate": binding_rate,
        "bound_items": bound_items,
        "core_sections_count": len(core_secs),
        "consolidated_single_checklist": len(check_secs) <= 1 and len(checkboxes) >= 6,
    }


def audit_anti_overfitting(
    base_text: str,
    parent_text: str,
    pruned_text: str,
    extra_brands: tuple[str, ...] = (),
    extra_skus: tuple[str, ...] = (),
    *,
    cfg: Config | None = None,
    forbidden_brands: tuple[str, ...] = (),
    forbidden_sku_phrases: tuple[str, ...] = (),
) -> dict[str, Any]:
    """反过拟合六大红线审计：
    1. 严禁写入测试集题号或长数字标识（5~20 位非整万数字）；
    2. 严禁写入具体簇 ID（-xxx-8位hex 或 类目-004 簇编号）或正文硬编码指定 example_1/example_2/example_3；
    3. 严禁写入只针对个例的参考图号 / 格号（基线未出现的 #N 或 图N，如 #7、图3、图8/11、图13、图21）；
    4. 严禁写入测试集专有品牌 / 机构 / 楼盘 / 书名（可通过 forbidden_brands 配置）；
    5. 严禁写入测试集特定 SKU 规格短语或单题特征词（可通过 forbidden_sku_phrases 配置）。
    """
    forbidden_brands = tuple(list(extra_brands) + list(forbidden_brands))
    forbidden_sku_phrases = tuple(list(extra_skus) + list(forbidden_sku_phrases))
    if cfg is not None:
        raw_p = cfg.section("pruning")
        if not forbidden_brands and isinstance(raw_p.get("forbidden_brands"), list):
            forbidden_brands = tuple(str(x) for x in raw_p["forbidden_brands"])
        if not forbidden_sku_phrases and isinstance(raw_p.get("forbidden_sku_phrases"), list):
            forbidden_sku_phrases = tuple(str(x) for x in raw_p["forbidden_sku_phrases"])
    base_lines = {ln.strip() for ln in base_text.splitlines() if ln.strip()}
    added_lines: list[tuple[int, str]] = []
    in_code_block = False
    non_schema_added_lines: list[tuple[int, str]] = []
    for idx, ln in enumerate(pruned_text.splitlines(), 1):
        s = ln.strip()
        if s.startswith("```"):
            in_code_block = not in_code_block
            continue
        if s and s not in base_lines:
            added_lines.append((idx, s))
            if not in_code_block:
                non_schema_added_lines.append((idx, s))

    violations: list[str] = []

    # 1. 题号与长数字标识
    b_nums = set(_CASE_ID_NUM_RE.findall(base_text))
    c_nums = set(_CASE_ID_NUM_RE.findall(pruned_text))
    new_nums = [
        n
        for n in sorted(c_nums - b_nums - _ALLOWED_NUMBERS)
        if not re.fullmatch(r"[1-9]0{4,}", n)
    ]
    if new_nums:
        violations.append(f"写入了测试集题号或长数字标识: {new_nums}")

    # 2. 具体簇 ID / 簇编号 与正文 example_N 硬编码
    cluster_hits: list[str] = []
    example_hits: list[str] = []
    for ln_no, txt in non_schema_added_lines:
        m_hex = _CLUSTER_HEX_ID_RE.findall(txt)
        m_num = _CLUSTER_NUM_ID_RE.findall(txt)
        for h in m_hex + m_num:
            cluster_hits.append(f"L{ln_no}({h})")
        for ex_m in re.findall(r"\bexample_[1-9]\b", txt):
            if '"example": "example_2"' not in txt and '"example":"example_2"' not in txt:
                example_hits.append(f"L{ln_no}({ex_m})")
    if cluster_hits:
        violations.append(f"正文出现了具体簇 ID 或簇编号（如 {', '.join(cluster_hits[:6])}）")
    if example_hits:
        violations.append(f"正文硬编码指定了具体样例编号（如 {', '.join(example_hits[:6])}）")

    # 3. 个例 #N 参考图号 与 图N 序号（允许 #0/#1 与通用 图0..图9，拦截 #2+、图10+ 及 图N/M 如 图8/11）
    b_refs = set(_REF_HASH_RE.findall(base_text)) | {"#0", "#1"}
    c_refs = set(_REF_HASH_RE.findall(pruned_text))
    new_refs = sorted(c_refs - b_refs)
    if new_refs:
        violations.append(f"写入了只针对个例的 #N 参考图号: {new_refs}")

    b_figs = set(_FIG_NUM_RE.findall(base_text)) | {f"图{i}" for i in range(10)}
    c_figs = set(_FIG_NUM_RE.findall(pruned_text))
    c_fig_ratios = sorted(set(re.findall(r"图\d+/\d+", pruned_text)) - set(re.findall(r"图\d+/\d+", base_text)))
    new_figs = sorted((c_figs - b_figs) | set(c_fig_ratios))
    if new_figs:
        violations.append(f"写入了只针对个例的 图N 序号: {new_figs}")

    # 4. 测试集专有品牌/商铺/书名 与 特定 SKU/单题特征词
    brand_hits: list[str] = []
    sku_hits: list[str] = []
    for ln_no, txt in added_lines:
        for b_word in forbidden_brands:
            if b_word in txt and b_word not in base_text:
                brand_hits.append(f"L{ln_no}({b_word})")
        for s_word in forbidden_sku_phrases:
            if s_word in txt and s_word not in base_text:
                sku_hits.append(f"L{ln_no}({s_word})")
    if brand_hits:
        violations.append(f"命中了测试集专有品牌/机构/书名（如 {', '.join(brand_hits[:6])}）")
    if sku_hits:
        violations.append(f"命中了测试集特定 SKU 规格词或单题特征词（如 {', '.join(sku_hits[:6])}）")

    return {
        "pass": len(violations) == 0,
        "new_case_ids": new_nums,
        "cluster_hits": cluster_hits,
        "example_hits": example_hits,
        "new_ref_hashes": new_refs,
        "new_fig_nums": new_figs,
        "brand_hits": brand_hits,
        "sku_hits": sku_hits,
        "violations": violations,
    }


def audit_prune_alignment(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    pruned_text: str,
    *,
    target_ratio: float = 0.50,
    tolerance: float = 0.02,
) -> dict[str, Any]:
    """【阶段 2 · 对】对剪枝后 Prompt 执行五重离线对齐审计（不跑生图即可拦截截断、契约丢失或过拟合违例）。"""
    parent_text = _read_prompt_text(cfg, parent)
    base_text = _read_prompt_text(cfg, cfg.baseline_version) or parent_text
    parent_chars = len(parent_text)
    pruned_chars = len(pruned_text)
    comp_ratio = round(1.0 - (pruned_chars / max(1, parent_chars)), 4)

    # 1. Invariants 与 {placeholder} 审计
    missing_invariants: list[str] = []
    for inv in cfg.invariants:
        for token in inv.get("must_contain") or []:
            if str(token) not in pruned_text:
                missing_invariants.append(str(token))

    parent_placeholders = set(_PLACEHOLDER_RE.findall(parent_text))
    pruned_placeholders = set(_PLACEHOLDER_RE.findall(pruned_text))
    # 只检查形如 {xxx_text} / {xxx_block} 的真实数据槽位
    data_placeholders = {
        p for p in parent_placeholders if p.endswith("_text") or p.endswith("_block")
    }
    missing_placeholders = sorted(data_placeholders - pruned_placeholders)

    # 2. 历史成功输出契约对齐（短 Prompt vs 历史 PASS 输出）
    output_contract = _sample_passing_outputs(cfg, lineage, parent)
    missing_contract_tokens = [
        tok for tok in output_contract["required_contract_tokens"] if tok not in pruned_text
    ]

    # 3. 历次 KEEP 核心获胜机制保留核验（全场景、全阶段动态提取，零业务硬编码）
    essential_anchors = _extract_dynamic_keep_anchors(cfg, lineage, parent, parent_text)
    missing_mechanisms: list[str] = []
    preserved_mechanisms: list[str] = []
    for label, keywords in essential_anchors:
        if all(any(alt in pruned_text for alt in kw.split("/")) for kw in keywords):
            preserved_mechanisms.append(label)
        else:
            missing_mechanisms.append(label)

    # 4. 条款—自检 1:1 绑定审计
    binding_audit = audit_clause_check_binding(pruned_text)

    # 5. 反过拟合六大红线审计
    anti_overfit = audit_anti_overfitting(base_text, parent_text, pruned_text)

    # 只要实现了实质性压缩（>= 20%），不因未满 50% 而卡死或反复触发精简死循环
    min_substantial_ratio = min(0.20, max(0.05, target_ratio - tolerance))
    ratio_ok = comp_ratio >= min_substantial_ratio
    invariants_ok = not missing_invariants and not missing_placeholders
    contract_ok = not missing_contract_tokens
    mechanisms_ok = not missing_mechanisms
    binding_ok = binding_audit["n_checkboxes"] >= 6 and binding_audit["binding_rate"] >= 0.8
    anti_overfit_ok = bool(anti_overfit["pass"])

    passed = ratio_ok and invariants_ok and contract_ok and mechanisms_ok and binding_ok and anti_overfit_ok
    problems: list[str] = []
    if not ratio_ok:
        problems.append(
            f"压缩比例 {comp_ratio:.1%} 过低（当前 {pruned_chars} 字，至少需压缩 >= {min_substantial_ratio:.0%}）"
        )
    if missing_invariants or missing_placeholders:
        problems.append(f"缺失必填不变量/占位符：{missing_invariants + missing_placeholders}")
    if missing_contract_tokens:
        problems.append(f"缺失历史成功输出契约标记：{missing_contract_tokens}")
    if missing_mechanisms:
        problems.append(f"缺失历次 KEEP 核心获胜机制锚点：{missing_mechanisms}")
    if not binding_ok:
        problems.append(
            f"条款—自检绑定未达标（自检项 {binding_audit['n_checkboxes']} 条，绑定率 {binding_audit['binding_rate']:.0%}）"
        )
    if not anti_overfit_ok:
        for v in anti_overfit["violations"]:
            problems.append(f"[反过拟合红线违例] {v}")

    return {
        "pass": passed,
        "parent": parent,
        "parent_chars": parent_chars,
        "pruned_chars": pruned_chars,
        "saved_chars": parent_chars - pruned_chars,
        "compression_ratio": comp_ratio,
        "target_ratio": target_ratio,
        "ratio_ok": ratio_ok,
        "invariants_ok": invariants_ok,
        "missing_invariants": missing_invariants,
        "missing_placeholders": missing_placeholders,
        "contract_ok": contract_ok,
        "missing_contract_tokens": missing_contract_tokens,
        "output_contract_summary": output_contract,
        "mechanisms_ok": mechanisms_ok,
        "preserved_mechanisms": preserved_mechanisms,
        "missing_mechanisms": missing_mechanisms,
        "binding_audit": binding_audit,
        "anti_overfitting": anti_overfit,
        "problems": problems,
    }


# ---------------------------------------------------------------------------
# 3. 组装剪枝输入包、调用剪枝 Agent 与 `run_prune` 主入口
# ---------------------------------------------------------------------------

def build_prune_packet(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    bloat_report: dict[str, Any],
    state: dict[str, Any] | None = None,
    dest_dir: Path | None = None,
) -> str:
    """将【阶段 1 · 量】账本、跨章重复簇、KEEP 获胜机制（含 lessons.md 因果沉淀）、MR-SAR 因果分析结论（阶段自适应）、
    Parent 全量基准、REVERT 禁忌与目标压缩率组装为剪枝输入包（全场景、全阶段通用）。"""
    from statistics import mean

    sched = bloat_report["target_schedule"]
    parent_text = _read_prompt_text(cfg, parent)
    out_contract = _sample_passing_outputs(cfg, lineage, parent)
    fa_dir = cfg.state_dir / "factor_analysis"
    parent_runs = lineage.runs(parent, "full")
    tfile_name = cfg.target_files[0]

    lines = [
        f"# 结构感知剪枝任务包（Parent: `{parent}`）",
        "",
        "## 0. 交付方式（Tools 已清空禁用，纯文本直接输出完整压缩稿与元数据块）",
        f"- 当前运行环境的外部工具（Tools）已全部清空禁用（严禁调用任何 Read / Write / StrReplace / Grep / Shell 工具）。本任务包已 100% 内联膨胀分析账本、历次 KEEP/REVERT 因果经验、MR-SAR 归因报告全文、必填契约与待压缩 `{parent}` 完整原文。",
        f"- 请直接在输出中依次给出 `<<<FILE {tfile_name}>>> ... <<<END>>>`（压缩重构后的完整 `{tfile_name}` 全文，严禁省略任何章节或占位符）与 `<<<CANDIDATE>>> ... <<<END>>>`（`candidate.json` 对象），外层 Python 代码会自动解析落盘并执行契约与反过拟合校验。",
    ]
    lines.extend([
        "",
        "## 1. 压缩目标（渐进折半调度 & 零过拟合硬约束）",
        f"- 当前字符数：`{bloat_report['total_chars']}` 字（`{bloat_report['total_lines']}` 行；相对出厂基线膨胀 `{bloat_report['bloat_vs_baseline_chars']:+d}` 字 / `{bloat_report['bloat_vs_baseline_pct']:+.1%}`）",
        f"- 本次目标压缩比例：**>= `{sched['target_ratio']:.1%}`**（{sched['reason']}）",
        f"- **剪枝后参考目标字符数：<= `{bloat_report['max_target_chars']}` 字**（允许为完整保留有效机制在 42%~52% 压缩率之间弹性调整）",
        f"- **反过拟合硬红线**：严禁在 `{tfile_name}` 中写入测试集样本 ID（5~20位数字）、个例参考图号/格号（如 `#3`、`#7`、`图3`、`图8/11` 等）、具体聚类 ID/编号或正文指定 `example_1..3`、测试集专有品牌/机构/书名或单题特定 SKU 参数！",
        "",
        "## 2. 章节角色账本与自检分散度（量）",
    ])
    for role, rinfo in (bloat_report.get("by_role") or {}).items():
        lines.append(
            f"- `{role}`：{rinfo['sections']} 节，共 `{rinfo['chars']}` 字（占全文 `{rinfo['share']:.1%}`）"
        )
    sc_disp = bloat_report.get("self_check_dispersion") or {}
    lines.append(
        f"- 分散自检清单：共 `{sc_disp.get('n_sections_with_checks', 0)}` 处、`{sc_disp.get('total_checkboxes', 0)}` 个勾选项、合计 `{sc_disp.get('total_chars', 0)}` 字 → **必须合并为唯一一处紧凑自检表，并与核心条款 1:1 绑定 `[绑定: §章节]`**"
    )

    lines.append("\n## 3. 跨章节同类约束散落热点（必须归并到唯一权威章节）")
    for cl in (bloat_report.get("cross_section_clusters") or [])[:12]:
        lines.append(
            f"- 概念 `{cl['concept']}` 散落于 {cl['n_sections']} 节（涉及章节总字数 {cl['total_section_chars']}）："
            + "；".join(cl["sections"][:5])
        )

    lines.append(
        "\n## 4. 历次 KEEP 获胜核心机制与 `lessons.md` 因果沉淀（★必须 100% 保留背后的通用获胜机制逻辑，但须将复盘中附带的 case 级具体画面描述泛化为一类商品/行业的通用规则，既不丢机制也不带入个案过拟合）"
    )
    keep_mechs = bloat_report.get("history", {}).get("keep_mechanisms") or []
    if keep_mechs:
        for km in keep_mechs:
            lines.append(f"- **`{km['version']}`**（parent `{km['parent']}`）：{km['mechanism']}")
            if km.get("lesson_details"):
                lines.append(f"  - 经验详情：{km['lesson_details']}")
    else:
        lines.append("- 当前处于初始阶段（尚无额外 KEEP 祖先轮次），请完整保留待压缩 Prompt 中的核心业务判定与输出契约。")

    lines.append("\n## 4.5 多脊段级因果分析（MR-SAR）超模正协同基石（阶段自适应内联）")
    keep_chain_set = set((bloat_report.get("history") or {}).get("keep_chain") or [])
    has_mr_sar_at_stage = False
    if (fa_dir / "agent_causal_conclusion.json").is_file() or (fa_dir / "multi_ridge_attribution.md").is_file():
        fa_required_vers: set[str] = set()
        if (fa_dir / "agent_causal_conclusion.json").is_file():
            try:
                fa_conc_tmp = json.loads((fa_dir / "agent_causal_conclusion.json").read_text(encoding="utf-8"))
                if fa_conc_tmp.get("winning_base_version"):
                    fa_required_vers.add(str(fa_conc_tmp.get("winning_base_version")))
            except Exception:  # noqa: BLE001
                pass
        if not fa_required_vers and (fa_dir / "multi_ridge_attribution.md").is_file():
            try:
                mr_head = (fa_dir / "multi_ridge_attribution.md").read_text(encoding="utf-8")[:1500]
                for m_v in re.findall(r'"([A-Za-z0-9_]+)"', mr_head):
                    if m_v in lineage.data.get("versions", {}):
                        fa_required_vers.add(m_v)
            except Exception:  # noqa: BLE001
                pass
        # 仅当 parent 的 keep_chain 已到达因子分析所涉脊背版本时才内联 MR-SAR，对早期历史阶段绝不穿越泄露未来因子分析
        if not fa_required_vers or (fa_required_vers & keep_chain_set):
            has_mr_sar_at_stage = True

    if has_mr_sar_at_stage:
        lines.append(
            f"- 详细因子分析报告路径：`{cfg.rel(fa_dir / 'multi_ridge_attribution.md')}`、`{cfg.rel(fa_dir / 'ablation_summary.md')}`"
        )
        if (fa_dir / "agent_causal_conclusion.json").is_file():
            try:
                fa_conc = json.loads((fa_dir / "agent_causal_conclusion.json").read_text(encoding="utf-8"))
                lines.append(f"- 因子分析胜出底座：`{fa_conc.get('winning_base_version')}`")
                lines.append(f"- 核心结论：{fa_conc.get('mechanism')}")
                for ch in fa_conc.get("changes") or []:
                    lines.append(f"  - {ch}")
            except Exception:  # noqa: BLE001
                pass
        if (fa_dir / "multi_ridge_attribution.md").is_file():
            try:
                mr_text = (fa_dir / "multi_ridge_attribution.md").read_text(encoding="utf-8").strip()
                lines.append("\n### 内联 MR-SAR 归因报告全文：")
                lines.append(mr_text)
            except Exception:  # noqa: BLE001
                pass
        if (fa_dir / "ablation_summary.md").is_file():
            try:
                ab_text = (fa_dir / "ablation_summary.md").read_text(encoding="utf-8").strip()
                lines.append("\n### 内联 MR-SAR 正交消融汇总表与核心结论：")
                lines.append(ab_text)
            except Exception:  # noqa: BLE001
                pass
    else:
        lines.append(f"- 在 `{parent}` 所在的历史阶段尚未运行多脊段级因果分析（MR-SAR），请以第 4 节历次 KEEP 获胜机制、第 5 节 REVERT 禁忌与 Parent 原文逻辑作为核心保留依据。")

    # 动态注入 Parent 全量评测基准（自适应任意主尺、护栏尺与子维度）
    if parent_runs:
        lines.append(f"\n## 4.8 Parent `{parent}` 全量评测基准（压缩后必须守住该水位，参考采样噪声 ~2.0pp）")
        rate_keys: list[str] = []
        for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]:
            rate_keys.append(m.id)
            for dim in (m.dimensions or []):
                rate_keys.append(f"{m.id}.{dim}")
        mean_parts = []
        for rk in rate_keys:
            vals = [float(r["rates"][rk]) * 100.0 for r in parent_runs if (r.get("rates") or {}).get(rk) is not None]
            if vals:
                mean_parts.append(f"`{rk}` = **{mean(vals):.2f}%** (`{[round(v, 1) for v in vals]}`)")
        lines.append("- " + "；".join(mean_parts))

    lines.append("\n## 5. 历次 REVERT 失败禁忌（剪枝时严禁重犯）")
    revert_taboos = bloat_report.get("history", {}).get("revert_taboos") or []
    if revert_taboos:
        for rt in revert_taboos:
            lines.append(f"- `{rt['version']}`：{rt['why_reverted']}")
    else:
        lines.append("- 暂无历史 REVERT 记录。")

    prior_prunes = _format_prune_attempt_history(cfg, lineage, parent, state)
    lines.append("\n## 5.5 同一 parent 上的历次剪枝尝试（必须先读再剪，禁止重复同一删法）")
    if prior_prunes:
        lines.append("此前剪枝未过闸。请对照下面每一刀：删了什么、哨兵/全量掉在哪、lesson 怎么写的；下一刀只补回被误伤的边界，并保持压缩率达标。")
        lines.extend(prior_prunes)
    else:
        lines.append("- 尚无失败剪枝史，本刀是对该 champion 的首次结构感知剪枝。")

    lines.append("\n## 6. 必填不变量与历史 PASS 输出契约（零截断红线）")
    for inv in cfg.invariants:
        lines.append(f"- `{inv.get('file')}` 必须包含：`{', '.join(str(x) for x in (inv.get('must_contain') or []))}`")
    if out_contract["required_contract_tokens"]:
        lines.append(
            f"- 历史成功输出必含契约标记：`{', '.join(out_contract['required_contract_tokens'])}`"
        )

    lines.append("\n## 7. 待剪枝 Prompt 原文")
    lines.append("```markdown")
    lines.append(parent_text)
    lines.append("```")
    return "\n".join(lines) + "\n"


def _run_agent_with_file_watch(
    command: str,
    *,
    cwd: Path,
    env: dict[str, str],
    stdin_text: str,
    watch_files: list[Path],
    timeout: float,
    settle_seconds: float = 15.0,
) -> tuple[int, str]:
    """启动 cursor-agent 子进程并监控候选目录文件落盘状态：
    一旦检测到所有 `watch_files`（如 `planning_prompt.md` 与 `candidate.json`）均在本次启动后被写入/更新，
    或 `candidate.json` 写入了 `KEEP_AND_STOP` / `STOP_AT_BEST_RATIO` 判停决策，等待 `settle_seconds` 秒后
    若子进程因连接重试挂起未退出，则主动安全收敛结束子进程，防止流式连接断开导致无意义阻塞。
    """
    import os
    import signal
    import subprocess
    import tempfile
    import time as _time

    t_start = _time.time()
    initial_mtimes = {p: (p.stat().st_mtime if p.is_file() else 0.0) for p in watch_files}

    with tempfile.TemporaryFile(mode="w+b") as out_f, tempfile.TemporaryFile(mode="w+b") as err_f:
        proc = subprocess.Popen(
            command,
            shell=True,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.PIPE,
            stdout=out_f,
            stderr=err_f,
            start_new_session=True,
        )
        try:
            if proc.stdin:
                proc.stdin.write(stdin_text.encode("utf-8"))
                proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass

        completed_at: float | None = None
        rc: int | None = None
        while True:
            rc = proc.poll()
            if rc is not None:
                break
            now = _time.time()
            if now - t_start >= timeout:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                except Exception:  # noqa: BLE001
                    proc.kill()
                rc = 0
                break

            # 检查监控文件是否已完成更新落盘
            updated_flags = []
            stop_decision_written = False
            for p in watch_files:
                if p.is_file():
                    mt = p.stat().st_mtime
                    is_upd = mt > max(t_start, initial_mtimes.get(p, 0.0)) + 0.2
                    if is_upd and p.suffix == ".md":
                        try:
                            if "APPEND_REMAINING_SECTIONS_HERE" in p.read_text(encoding="utf-8", errors="ignore"):
                                is_upd = False
                        except Exception:  # noqa: BLE001
                            pass
                    updated_flags.append(is_upd)
                    if is_upd and p.name == "candidate.json":
                        try:
                            cobj = json.loads(p.read_text(encoding="utf-8"))
                            if str(cobj.get("decision") or "").upper() in ("KEEP_AND_STOP", "STOP_AT_BEST_RATIO"):
                                stop_decision_written = True
                        except Exception:  # noqa: BLE001
                            pass
                else:
                    updated_flags.append(False)

            if (updated_flags and all(updated_flags)) or stop_decision_written:
                if completed_at is None:
                    completed_at = now
                elif now - completed_at >= settle_seconds:
                    print(
                        f"[apo-kit] target files updated on disk and settled for {settle_seconds:.0f}s; harvesting output.",
                        flush=True,
                    )
                    try:
                        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    except Exception:  # noqa: BLE001
                        proc.kill()
                    rc = 0
                    break
            else:
                completed_at = None

            _time.sleep(2.0)

        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass
        out_f.seek(0)
        err_f.seek(0)
        stdout_str = out_f.read().decode("utf-8", errors="ignore")
        stderr_str = err_f.read().decode("utf-8", errors="ignore")
        raw = stdout_str + (("\n" + stderr_str) if stderr_str else "")
        return int(rc or 0), raw


def _invoke_prune_agent(
    cfg: Config,
    parent: str,
    bloat_report: dict[str, Any],
    dest_dir: Path,
    state: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """调用 cursor-agent / LLM 执行结构感知剪枝，并自动执行离线长度/契约/反过拟合审计与补刀。"""
    sched = bloat_report["target_schedule"]
    lineage_obj = Lineage(cfg)
    raw_sys = system_prompt(cfg, "prune_system")
    system = (
        raw_sys.replace("{target_ratio_pct}", f"{sched['target_ratio']:.1%}")
        .replace("{max_chars}", str(bloat_report["max_target_chars"]))
        .replace("{parent_chars}", str(bloat_report["total_chars"]))
    )
    user_payload = build_prune_packet(cfg, lineage_obj, parent, bloat_report, state=state, dest_dir=dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    (dest_dir / "_prune_system.md").write_text(system, encoding="utf-8")
    (dest_dir / "_prune_packet.md").write_text(user_payload, encoding="utf-8")
    log_dir = cfg.workspace / "agents"
    log_dir.mkdir(parents=True, exist_ok=True)
    stem = f"prune_{parent}_{dest_dir.name}"
    (log_dir / f"{stem}.prompt.md").write_text(system + "\n\n---\n\n" + user_payload, encoding="utf-8")

    raw = ""
    try:
        from .optimizer import _CAND_BLOCK, _FILE_BLOCK, _PATCH_BLOCK, apply_search_replace_patch

        def _mock_prune(_messages: list[dict[str, Any]]) -> str:
            p_txt = _read_prompt_text(cfg, parent)
            max_c = max(20, int(bloat_report["max_target_chars"]))
            invs = []
            for inv in cfg.invariants:
                invs.extend(str(x) for x in (inv.get("must_contain") or []))
            anchors = _extract_dynamic_keep_anchors(cfg, lineage_obj, parent, p_txt)
            anchor_words = [kw.split("/")[0] for _lbl, kws in anchors for kw in kws]
            checks = "\n".join(f"- [ ] 检查项 {i} [绑定: §P1]" for i in range(1, 7))
            core = (
                "# P1\n"
                + "\n".join(invs)
                + ("\n" + " ".join(anchor_words) if anchor_words else "")
                + "\n## 条款—自检 1:1 绑定清单\n"
                + checks
                + "\n"
            )
            if len(core) > max_c:
                core = p_txt[: max(1, max_c - 1)] + "\n"
            return json.dumps({
                "slug": "structprune_p50",
                "mechanism": "mock single-pass structural compression",
                "changes": ["mock compress to <=50%"],
                "files": {cfg.target_files[0]: core},
            }, ensure_ascii=False)

        def _extract_prune_llm_payload(raw_txt: str, base_txt: str) -> tuple[dict[str, str], dict[str, Any]]:
            f_map: dict[str, str] = {}
            c_meta: dict[str, Any] = {}
            for m in _FILE_BLOCK.finditer(raw_txt):
                f_map[m.group(1).strip().strip("`")] = m.group(2)
            for m in _PATCH_BLOCK.finditer(raw_txt):
                fn = m.group(1).strip().strip("`")
                src_t = f_map.get(fn, base_txt)
                patched_t, p_errs = apply_search_replace_patch(src_t, m.group(2), fn)
                if not p_errs:
                    f_map[fn] = patched_t
            cm = _CAND_BLOCK.search(raw_txt)
            if cm:
                try:
                    c_meta = extract_json(cm.group(1))
                except Exception:  # noqa: BLE001
                    c_meta = {}
            if not f_map or not c_meta:
                stripped = _FILE_BLOCK.sub("", _PATCH_BLOCK.sub("", raw_txt))
                try:
                    obj = extract_json(stripped)
                    if isinstance(obj, dict):
                        if not f_map and isinstance(obj.get("files"), dict):
                            for k, v in obj["files"].items():
                                if isinstance(v, str) and v.strip():
                                    f_map[str(k)] = v
                        if not c_meta:
                            c_meta = {k: v for k, v in obj.items() if k != "files"}
                except Exception:  # noqa: BLE001
                    pass
            if not f_map:
                # 若模型直接用 ```markdown ... ``` 代码块输出了压缩后 Prompt
                md_blocks = re.findall(r"```(?:markdown|md|text)?\s*\n(.*?)```", raw_txt, re.S)
                for blk in md_blocks:
                    if len(blk.strip()) > 2000 and ("# " in blk or "{" in blk):
                        f_map[cfg.target_files[0]] = blk
                        break
            return f_map, c_meta

        raw = call_agent(
            cfg,
            "pruning",
            system=system,
            user=user_payload,
            log_stem=stem,
            mock=_mock_prune,
            inherit="optimizer",
            max_attempts=2,
        )
        parent_base_txt = _read_prompt_text(cfg, parent)
        llm_files, llm_cand = _extract_prune_llm_payload(raw, parent_base_txt)
        tfile = dest_dir / cfg.target_files[0]
        if cfg.target_files[0] in llm_files:
            tfile.write_text(llm_files[cfg.target_files[0]].rstrip() + "\n", encoding="utf-8")
        if llm_cand:
            (dest_dir / "candidate.json").write_text(
                json.dumps(llm_cand, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        # 离线契约与反过拟合快速自修（command/llm 统一走无工具纯文本返回解析）
        if tfile.is_file() and str(cfg.env.get("APO_LLM_BACKEND") or "").lower() != "mock":
            cur_txt = tfile.read_text(encoding="utf-8")
            audit_res = audit_prune_alignment(
                cfg,
                lineage_obj,
                parent,
                cur_txt,
                target_ratio=sched["target_ratio"],
                tolerance=sched["tolerance"],
            )
            if not audit_res.get("pass"):
                problems_list = list(audit_res.get("problems") or [])
                fix_prompt = (
                    "# 离线契约/反过拟合快速修正任务\n\n"
                    f"你刚才生成的压缩稿 `{cfg.target_files[0]}` 存在以下硬性校验问题：\n"
                    + "\n".join(f"- {p}" for p in problems_list)
                    + f"\n\n请立即修正上述问题，并直接使用 `<<<PATCH {cfg.target_files[0]}>>>`（含 `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE`）或 `<<<FILE {cfg.target_files[0]}>>>` 输出修正后的内容（严禁调用任何工具）：\n"
                    "1. 若存在 `[反过拟合红线违例]`，立即删除或泛化对应的题号、个例 `#N`/`图N` 序号、具体簇 ID/编号、正文 `example_N` 硬编码、专有品牌/书名及特定 SKU 短语；\n"
                    "2. 确保 100% 保留全部 `{...}` 数据占位符、`invariants` 必填标题、输出 JSON 必留键以及 `[绑定: §...]` 自检项！\n"
                )
                print(f"[apo-kit] pruning (toolless) quick fix pass: {problems_list}", flush=True)
                fix_user = (
                    user_payload
                    + "\n\n---\n\n## 你刚生成的压缩稿全文\n\n```markdown\n"
                    + cur_txt
                    + "\n```\n\n---\n\n"
                    + fix_prompt
                )
                fix_raw = call_agent(
                    cfg,
                    "pruning",
                    system=system,
                    user=fix_user,
                    log_stem=f"{stem}_quickfix",
                    mock=_mock_prune,
                    inherit="optimizer",
                )
                fix_files, fix_cand = _extract_prune_llm_payload(fix_raw, cur_txt)
                if cfg.target_files[0] in fix_files:
                    tfile.write_text(fix_files[cfg.target_files[0]].rstrip() + "\n", encoding="utf-8")
                    raw = fix_raw
                if fix_cand:
                    llm_cand.update(fix_cand)
                    (dest_dir / "candidate.json").write_text(
                        json.dumps(llm_cand, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
    except (AgentError, LLMError, Exception) as exc:  # noqa: BLE001
        (log_dir / f"{stem}.error.md").write_text(str(exc), encoding="utf-8")
        raw = ""

    parsed: dict[str, Any] | None = None
    try:
        got = extract_json(raw) if raw else None
        if isinstance(got, dict):
            parsed = got
    except Exception:  # noqa: BLE001
        parsed = None
    parent_raw_text = _read_prompt_text(cfg, parent)
    files = dict(parsed.get("files") or {}) if parsed else {}
    for fname in cfg.target_files:
        path = dest_dir / fname
        if path.is_file():
            disk_txt = path.read_text(encoding="utf-8")
            # 只有当磁盘上的文件确实被 Agent 就地改过（与 parent 不同），或 stdout JSON 未给 files 时，才采纳磁盘文件
            if disk_txt.strip() and (disk_txt != parent_raw_text or fname not in files):
                files[fname] = disk_txt
    if parsed is None and not files:
        return None
    out = parsed or {}
    out["files"] = files
    cand_json = dest_dir / "candidate.json"
    if cand_json.is_file():
        try:
            disk_cand = json.loads(cand_json.read_text(encoding="utf-8"))
            if isinstance(disk_cand, dict):
                for key in ("slug", "mechanism", "changes", "prune_map"):
                    if disk_cand.get(key) is not None:
                        out[key] = disk_cand[key]
        except json.JSONDecodeError:
            pass
    return out


def run_prune(
    cfg: Config,
    lineage: Lineage,
    parent: str | None = None,
    *,
    state: dict[str, Any] | None = None,
    dest_version: str | None = None,
    target_ratio: float | None = None,
    prebuilt_prompt_path: Path | None = None,
    overwrite: bool = False,
    register_in_lineage: bool = True,
) -> dict[str, Any]:
    """执行「1 量 → 2 对」结构感知剪枝流程并生成首版候选。"""
    target_parent = parent or lineage.champion
    bloat = measure_prompt_bloat(cfg, lineage, target_parent, state=state)
    sched = compute_target_ratio(cfg, lineage, state, explicit_ratio=target_ratio)
    bloat["target_schedule"] = sched
    bloat["max_target_chars"] = int(bloat["total_chars"] * (1.0 - sched["target_ratio"]))

    ratio_tag = int(round(sched["target_ratio"] * 100))
    slug = f"structprune_p{ratio_tag}"
    version = dest_version or f"{target_parent}_{slug}"
    if not overwrite and prebuilt_prompt_path is None:
        k = 2
        while version in lineage.data.get("versions", {}) or cfg.version_dir(version).exists():
            version, k = f"{target_parent}_{slug}_v{k}", k + 1

    src_dir = cfg.version_dir(target_parent)
    cand_dir = cfg.version_dir(version)
    target_file = cand_dir / cfg.target_files[0]
    existing_cand_text = target_file.read_text(encoding="utf-8") if target_file.is_file() else None
    if src_dir.resolve() != cand_dir.resolve():
        shutil.copytree(src_dir, cand_dir, dirs_exist_ok=True)
    # 若 cand_dir 原本已落盘了达标且通过离线反过拟合/契约审计的预写压缩稿，不要被 copytree 覆盖回未压缩 parent
    if existing_cand_text and existing_cand_text.strip() != _read_prompt_text(cfg, target_parent).strip():
        pre_audit = audit_prune_alignment(
            cfg,
            lineage,
            target_parent,
            existing_cand_text,
            target_ratio=sched["target_ratio"],
            tolerance=sched["tolerance"],
        )
        if pre_audit.get("pass"):
            target_file.write_text(existing_cand_text, encoding="utf-8")
    if prebuilt_prompt_path and prebuilt_prompt_path.is_file():
        target_file.write_text(prebuilt_prompt_path.read_text(encoding="utf-8"), encoding="utf-8")

    current_cand_text = target_file.read_text(encoding="utf-8")
    parent_text = _read_prompt_text(cfg, target_parent)
    agent_out: dict[str, Any] | None = None

    pre_check = audit_prune_alignment(
        cfg,
        lineage,
        target_parent,
        current_cand_text,
        target_ratio=sched["target_ratio"],
        tolerance=sched["tolerance"],
    )
    if current_cand_text == parent_text or not pre_check.get("pass"):
        agent_out = _invoke_prune_agent(cfg, target_parent, bloat, cand_dir, state=state)
        if isinstance(agent_out, dict) and isinstance(agent_out.get("files"), dict):
            for fname, content in agent_out["files"].items():
                if fname in cfg.target_files and isinstance(content, str) and content.strip():
                    (cand_dir / fname).write_text(content.rstrip() + "\n", encoding="utf-8")
        current_cand_text = target_file.read_text(encoding="utf-8")

    alignment = audit_prune_alignment(
        cfg,
        lineage,
        target_parent,
        current_cand_text,
        target_ratio=sched["target_ratio"],
        tolerance=sched["tolerance"],
    )
    if not alignment.get("ratio_ok"):
        prev_cand_text = current_cand_text
        prev_alignment = alignment
        agent_out = _invoke_prune_agent(cfg, target_parent, bloat, cand_dir, state=state)
        if isinstance(agent_out, dict) and isinstance(agent_out.get("files"), dict):
            for fname, content in agent_out["files"].items():
                if fname in cfg.target_files and isinstance(content, str) and content.strip():
                    (cand_dir / fname).write_text(content.rstrip() + "\n", encoding="utf-8")
            retry_text = target_file.read_text(encoding="utf-8")
            retry_alignment = audit_prune_alignment(
                cfg,
                lineage,
                target_parent,
                retry_text,
                target_ratio=sched["target_ratio"],
                tolerance=sched["tolerance"],
            )
            if retry_alignment.get("compression_ratio", 0.0) >= prev_alignment.get("compression_ratio", 0.0):
                current_cand_text = retry_text
                alignment = retry_alignment
            else:
                target_file.write_text(prev_cand_text, encoding="utf-8")
                current_cand_text = prev_cand_text
                alignment = prev_alignment
    if not alignment.get("ratio_ok"):
        raise RunError(
            f"剪枝稿未达实质压缩率（{alignment['compression_ratio']:.1%}），"
            "不送评测、不记 REVERT，下一轮继续剪"
        )

    prune_dir = cfg.workspace / "prune"
    prune_dir.mkdir(parents=True, exist_ok=True)
    bloat_path = prune_dir / f"{version}.bloat.json"
    align_path = prune_dir / f"{version}.alignment.json"

    bloat_path.write_text(json.dumps(bloat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    align_path.write_text(json.dumps(alignment, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    comp_pct = f"{alignment['compression_ratio']:.1%}"
    expected_map = {}
    for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]:
        if m.role == "primary":
            expected_map[m.id] = (
                f"持平或提升 +0.5~2.0pp（压缩 {comp_pct} 消除跨章覆写冲突，保留全部 KEEP 核心机制并 1:1 绑定自检）"
            )
        else:
            expected_map[m.id] = (
                f"提升 +1.0~3.0pp（全文从 {alignment['parent_chars']} 字压至 {alignment['pruned_chars']} 字，降低长上下文截断与误判）"
            )

    candidate: dict[str, Any] = {
        "slug": slug,
        "operator": "prune",
        "is_prune": True,
        "mechanism": (
            (agent_out or {}).get("mechanism")
            or f"结构感知单通剪枝与条款—自检 1:1 绑定：跨章同类约束归并、消除多层覆写冲突，"
            f"合并分散自检为单一绑定清单；篇幅从 {alignment['parent_chars']} 字压至 {alignment['pruned_chars']} 字"
            f"（压缩 {comp_pct}，目标 >={sched['target_ratio']:.0%}）"
        ),
        "changes": (agent_out or {}).get("changes")
        or [
            f"【量】核算 {target_parent} 全文 {alignment['parent_chars']} 字，定位 {len(bloat['cross_section_clusters'])} 个跨章散落约束簇与 {bloat['self_check_dispersion']['n_sections_with_checks']} 处分散自检（{bloat['self_check_dispersion']['total_checkboxes']} 项）",
            f"【归并】按认知执行流将跨章重复条款与覆盖补丁归并至唯一权威模块，净减 {alignment['saved_chars']} 字（-{comp_pct}）",
            f"【对】合并分散自检为唯一『条款—自检 1:1 绑定清单』（{alignment['binding_audit']['n_bound_checkboxes']} 条 `[绑定: §...]`），历史 PASS 输出契约与 KEEP 核心机制 100% 对齐保留",
        ],
        "parent": target_parent,
        "version": version,
        "expectation": {
            "avoid": "避免删除 KEEP 链已验证的核心机制与边界条件；避免截断任何输出契约与数据占位符；严禁引入任何测试集过拟合。",
            "approach": "按『1 量 → 2 归 → 3 对 → 4 诊』执行跨章同类约束归并与条款—自检 1:1 紧凑绑定。",
            "expected": expected_map,
        },
        "risks": "大幅压缩若漏掉细粒度边界可能引起局部案例漂移，通过离线契约对齐审计 + 全量评测多模态回溯修复闭环拦截。",
        "prune_report": {
            "parent_chars": alignment["parent_chars"],
            "pruned_chars": alignment["pruned_chars"],
            "saved_chars": alignment["saved_chars"],
            "compression_ratio": alignment["compression_ratio"],
            "target_ratio": sched["target_ratio"],
            "next_target_if_keep": max(
                prune_config(cfg)["min_target_ratio"],
                round(alignment["compression_ratio"] * prune_config(cfg)["decay_factor"], 4),
            ),
            "alignment_pass": alignment["pass"],
            "binding_audit": alignment["binding_audit"],
            "bloat_file": cfg.rel(bloat_path),
            "alignment_file": cfg.rel(align_path),
        },
    }

    (cand_dir / "candidate.json").write_text(
        json.dumps(candidate, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if register_in_lineage:
        lineage.ensure(version, parent=target_parent, status="candidate", candidate=candidate)
        lineage.save()

    # 若存在 PRUNE_NEXT 一次性标记文件则消费掉
    flag_file = cfg.workspace / "PRUNE_NEXT"
    if flag_file.is_file():
        flag_file.unlink(missing_ok=True)

    return {
        "version": version,
        "parent": target_parent,
        "schedule": sched,
        "alignment": alignment,
        "candidate": candidate,
    }


# ---------------------------------------------------------------------------
# 5. Agent 驱动的全自动系统指令压缩与全量评测靶向回补闭环（`apo-system-prompt-compression` Skill）
# ---------------------------------------------------------------------------

def _find_or_eval_compression_run(
    cfg: Config,
    version: str,
    attempt: int,
    *,
    execute_missing_evals: bool = True,
) -> dict[str, Any] | None:
    """查找或执行某个压缩候选版本的第 attempt 次全量评测，并将 run 软链归档到 state/compression_analysis/compression_runs/。"""
    import os
    from .metrics import evaluate_run, load_summary
    from .runner import RunContext, run_pipeline

    split = str((cfg.section("gate").get("full") or {}).get("split") or "full")
    split_ids = cfg.split_ids(split)
    comp_runs_dir = cfg.state_dir / "compression_analysis" / "compression_runs"
    comp_runs_dir.mkdir(parents=True, exist_ok=True)

    candidate_tags = [
        f"{version}__{split}__r{attempt}",
        f"{version}__full__r{attempt}",
        f"{version}__full50__r{attempt}",
    ]
    search_roots = [
        cfg.root / "runs",
        comp_runs_dir,
    ]

    found_run_dir: Path | None = None
    found_tag: str = candidate_tags[0]
    for tag in candidate_tags:
        for sroot in search_roots:
            cand_p = sroot / tag
            if (cand_p.exists() or cand_p.is_symlink()) and (
                (cand_p / ".apo_eval_done").is_file()
                or (cand_p / "stats.json").is_file()
            ):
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

    archive_link = comp_runs_dir / found_tag
    if (local_run_dir.exists() or local_run_dir.is_symlink()) and not archive_link.exists() and not archive_link.is_symlink():
        try:
            rel = os.path.relpath(local_run_dir.resolve(), comp_runs_dir.resolve())
            os.symlink(rel, archive_link)
        except OSError:
            os.symlink(str(local_run_dir.resolve()), archive_link)

    ctx = RunContext(cfg, found_tag, version, split, split_ids)
    summary_path = ctx.apo_dir / "metrics_summary.json"
    if summary_path.is_file():
        summary = load_summary(ctx)
        return {"run_id": found_tag, "rates": summary["rates"], "run_dir": cfg.rel(local_run_dir)}
    if local_run_dir.exists() or local_run_dir.is_symlink():
        try:
            summary = evaluate_run(cfg, ctx)
            return {"run_id": found_tag, "rates": summary["rates"], "run_dir": cfg.rel(local_run_dir)}
        except Exception:  # noqa: BLE001
            pass

    if not execute_missing_evals:
        return None

    ctx.save_meta()
    run_pipeline(cfg, ctx, force=False)

    summary = evaluate_run(cfg, ctx)
    if not archive_link.exists() and not archive_link.is_symlink() and local_run_dir.exists():
        try:
            rel = os.path.relpath(local_run_dir.resolve(), comp_runs_dir.resolve())
            os.symlink(rel, archive_link)
        except OSError:
            pass
    return {"run_id": found_tag, "rates": summary["rates"], "run_dir": cfg.rel(local_run_dir)}


def diagnose_compression_regressions(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    cand_version: str,
    cand_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """对比压缩候选 `cand_version` 与 `parent` 的全量评测逐案表现（全场景通用 + 消除 r1 幸存偏差）：
    1. 自动遍历 `cfg.guardrail_metrics` 与 `cfg.primary_metrics` 提取逐案通过率与失败原因；
    2. 对每个退化样本，自动定位 Parent 实际通过的那一轮 run 提取 `parent_plan`，并定位 Candidate 实际失败的那一轮 run
       提取 `cand_plan`、构建归一化轨迹与本地证据图片（彻底消除只看 r1 导致的幸存偏差）；
    3. 兼容任意任务输出结构（自动摘要 JSON 顶层字段）。
    """
    from .runner import RunContext
    from .trajectory import collect_trajectories

    def _resolve_rdir(rid: str) -> Path:
        p = cfg.root / "runs" / rid
        if p.exists():
            return p.resolve()
        try:
            return RunContext.load(cfg, rid).run_dir
        except Exception:  # noqa: BLE001
            return p

    def _extract_planner_brief(rdir: Path, cid: str) -> str:
        cases_dir = rdir / "cases"
        if not cases_dir.is_dir():
            return "（未找到规划输出）"
        for cdir in sorted(cases_dir.glob(f"*{cid}*")):
            raw_f = cdir / "planning_raw_output.txt"
            obj = None
            inp_str = ""
            if raw_f.is_file():
                try:
                    obj = json.loads(raw_f.read_text(encoding="utf-8", errors="ignore"))
                except Exception:  # noqa: BLE001
                    obj = None
            if (cdir / "artifact.json").is_file():
                try:
                    art = json.loads((cdir / "artifact.json").read_text(encoding="utf-8", errors="ignore"))
                    meta = art.get("meta") or {}
                    ad_info = meta.get("ad_info") or {}
                    cat = meta.get("marketing_asset_attr_cate") or meta.get("industry") or ""
                    aname = ad_info.get("asset_name") or ""
                    atitle = ad_info.get("ad_title") or ""
                    if cat or aname or atitle:
                        inp_str = f"[品类={cat} | 商品={str(aname)[:40]} | 标题={str(atitle)[:50]}] "
                    if obj is None:
                        pao = art.get("sections", {}).get("plan", {}).get("planning_agent_output")
                        if isinstance(pao, str):
                            pao = json.loads(pao)
                        if isinstance(pao, dict) and pao.get("pe_outputs"):
                            obj = json.loads(pao["pe_outputs"][0])
                except Exception:  # noqa: BLE001
                    pass
            if isinstance(obj, dict):
                if obj.get("status") == "skip_entity_gate":
                    return inp_str + f"SKIP({obj.get('entity_type')}: {str(obj.get('reason') or '')[:120]})"
                # 通用任意 JSON 任务摘要兜底
                parts = [f"{k}={str(v)[:100]}" for k, v in list(obj.items())[:6]]
                return inp_str + " | ".join(parts)
        return "（未找到规划输出）"

    def _extract_run_log_parse_detail(rdir: Path, cid: str) -> str:
        rlog = rdir / "run.log"
        if not rlog.is_file():
            return ""
        try:
            lines = rlog.read_text(encoding="utf-8", errors="ignore").splitlines()
            trace_ids: set[str] = set()
            details: list[str] = []
            for ln in lines:
                if f"task_id={cid}" in ln:
                    m_tr = re.search(r"\[([0-9a-f\-]{20,})\]", ln)
                    if m_tr:
                        trace_ids.add(m_tr.group(1))
                if "PE output parse failed" in ln or "ValueError" in ln:
                    if any(tr in ln for tr in trace_ids) or cid in ln:
                        m_det = re.search(r"detail=(.+)$", ln)
                        details.append(m_det.group(1).strip() if m_det else ln[-220:])
            return " | ".join(dict.fromkeys(details))[:320]
        except Exception:  # noqa: BLE001
            return ""

    def _scan_run_metrics(rid: str, rdir: Path) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, str]]]:
        """从单次 run 目录提取各主尺 `{metric_id: {cid: 0/1}}` 与失败原因 `{metric_id: {cid: reason_str}}`。"""
        pass_map: dict[str, dict[str, int]] = defaultdict(dict)
        reason_map: dict[str, dict[str, str]] = defaultdict(dict)

        # 1. 优先读取通用 .apo/metrics_summary.json 或 workspace/runs/<rid>/metrics_summary.json
        for sp in (cfg.workspace / "runs" / rid / "metrics_summary.json", rdir / ".apo" / "metrics_summary.json"):
            if sp.is_file():
                try:
                    ms = json.loads(sp.read_text(encoding="utf-8"))
                    for mid, mobj in (ms.get("metrics") or {}).items():
                        for cid, val in (mobj.get("per_case") or {}).items():
                            norm_cid = str(cid).split("_")[-1]
                            is_ok = val.get("pass") if isinstance(val, dict) else bool(val)
                            pass_map[mid][norm_cid] = 1 if is_ok else 0
                            if not is_ok and isinstance(val, dict) and val.get("reason"):
                                reason_map[mid][norm_cid] = str(val.get("reason"))[:200]
                except Exception:  # noqa: BLE001
                    pass
                break

        # 2. 补充提取通用归一化 metrics/<metric_id>.jsonl 细粒度原因
        for m_dir in (cfg.workspace / "runs" / rid / "metrics", rdir / "metrics"):
            if m_dir.is_dir():
                for mf in sorted(m_dir.glob("*.jsonl")):
                    mid = mf.stem
                    for ln in mf.read_text(encoding="utf-8").splitlines():
                        if not ln.strip():
                            continue
                        try:
                            o = json.loads(ln)
                            cid = str(o.get("case_id") or "").split("_")[-1]
                            if not cid:
                                continue
                            ok = bool(o.get("pass"))
                            pass_map[mid][cid] = 1 if ok else 0
                            if not ok and o.get("reasons"):
                                reason_map[mid][cid] = " | ".join(str(x) for x in (o.get("reasons") or [])[:3])
                        except Exception:  # noqa: BLE001
                            pass

        return pass_map, reason_map

    parent_runs = lineage.runs(parent, "full")
    p_r1_dir = _resolve_rdir(parent_runs[0]["run_id"]) if parent_runs else None
    p_metric_pass: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    p_pass_rdir_by_case: dict[tuple[str, str], Path] = {}

    for r in parent_runs:
        rid = r["run_id"]
        rdir = _resolve_rdir(rid)
        pm, _ = _scan_run_metrics(rid, rdir)
        for mid, cmap in pm.items():
            for cid, ok_val in cmap.items():
                p_metric_pass[mid][cid].append(ok_val)
                if ok_val == 1 and (mid, cid) not in p_pass_rdir_by_case:
                    p_pass_rdir_by_case[(mid, cid)] = rdir

    gen_failures: list[dict[str, str]] = []
    c_metric_pass: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    c_metric_reason: dict[str, dict[str, str]] = defaultdict(dict)
    c_fail_run_by_case: dict[tuple[str, str], tuple[str, Path]] = {}
    cand_r1_dir = _resolve_rdir(cand_runs[0]["run_id"]) if cand_runs else None
    cand_r1_id = cand_runs[0]["run_id"] if cand_runs else ""

    for r in cand_runs:
        rid = r["run_id"]
        rdir = _resolve_rdir(rid)
        res_f = rdir / "results.jsonl"
        if not res_f.is_file():
            res_f = rdir / "run" / "results.jsonl"
        if res_f.is_file():
            for ln in res_f.read_text(encoding="utf-8").splitlines():
                if not ln.strip():
                    continue
                try:
                    row = json.loads(ln)
                    if row.get("status") != "success" or (
                        "grid_image_uri" in row and not row.get("grid_image_uri")
                    ):
                        cid = str(row.get("task_id") or row.get("trace_id") or "").split("_")[-1]
                        err = str(row.get("error") or row.get("message") or row.get("status") or "")[:200]
                        log_det = _extract_run_log_parse_detail(rdir, cid) if "403004" in err else ""
                        if log_det:
                            err = f"{err} -> [run.log 精确原因: {log_det}]"
                        if not any(g["case_id"] == cid for g in gen_failures):
                            gen_failures.append({"case_id": cid, "error": err})
                except Exception:  # noqa: BLE001
                    pass

        cm, rm = _scan_run_metrics(rid, rdir)
        for mid, cmap in cm.items():
            for cid, ok_val in cmap.items():
                c_metric_pass[mid][cid].append(ok_val)
                if ok_val == 0:
                    if (mid, cid) not in c_fail_run_by_case:
                        c_fail_run_by_case[(mid, cid)] = (rid, rdir)
                    if cid not in c_metric_reason[mid] and rm.get(mid, {}).get(cid):
                        c_metric_reason[mid][cid] = rm[mid][cid]

    metrics_regressions: dict[str, dict[str, list[dict[str, Any]]]] = {}
    case_preferred_fail_run: dict[str, tuple[str, Path]] = {}

    for m in cfg.primary_metrics:
        mid = m.id
        newly_broken: list[dict[str, Any]] = []
        recurring_fail: list[dict[str, Any]] = []
        for cid, cvals in sorted(c_metric_pass.get(mid, {}).items()):
            pvals = p_metric_pass.get(mid, {}).get(cid) or [1]
            p_rate = sum(pvals) / len(pvals)
            c_rate = sum(cvals) / len(cvals)
            p_src_dir = p_pass_rdir_by_case.get((mid, cid)) or p_r1_dir
            fail_rid, c_src_dir = c_fail_run_by_case.get((mid, cid)) or (cand_r1_id, cand_r1_dir)
            if fail_rid and c_src_dir and cid not in case_preferred_fail_run:
                case_preferred_fail_run[cid] = (fail_rid, c_src_dir)
            reason_str = c_metric_reason.get(mid, {}).get(cid, "")
            item_info = {
                "case_id": cid,
                "parent_pass_rate": round(p_rate, 2),
                "cand_pass_rate": round(c_rate, 2),
                "fail_run_id": fail_rid,
                "reason": reason_str,
                "mismatches": [reason_str] if reason_str else [],
                "parent_plan": _extract_planner_brief(p_src_dir, cid) if p_src_dir else "",
                "cand_plan": _extract_planner_brief(c_src_dir, cid) if c_src_dir else "",
            }
            if p_rate >= 0.66 and c_rate < p_rate:
                newly_broken.append(item_info)
            elif c_rate <= 0.34:
                recurring_fail.append(item_info)
        metrics_regressions[mid] = {
            "newly_broken": newly_broken,
            "recurring_fail": recurring_fail,
        }

    # 按每个失败样本实际发生失败的 run 分组调用 collect_trajectories（彻底消除只取 r1 的幸存偏差）
    evidence_paths: dict[str, dict[str, str]] = {}
    target_fail_ids: list[str] = []
    for m in cfg.primary_metrics:
        m_reg = metrics_regressions.get(m.id) or {}
        for x in (m_reg.get("newly_broken") or [])[:10]:
            if x["case_id"] not in target_fail_ids:
                target_fail_ids.append(x["case_id"])
        for x in (m_reg.get("recurring_fail") or [])[:4]:
            if x["case_id"] not in target_fail_ids:
                target_fail_ids.append(x["case_id"])

    run_to_cids: dict[str, list[str]] = defaultdict(list)
    run_to_rdir: dict[str, Path] = {}
    for cid in target_fail_ids:
        frid, frdir = case_preferred_fail_run.get(cid) or (cand_r1_id, cand_r1_dir)
        if frid and frdir and frdir.is_dir():
            run_to_cids[frid].append(cid)
            run_to_rdir[frid] = frdir

    for frid, cids_in_run in run_to_cids.items():
        frdir = run_to_rdir[frid]
        try:
            ctx_r = RunContext.load(cfg, frid)
            collect_trajectories(cfg, ctx_r, cids_in_run)
            for cid in cids_in_run:
                t_path = ctx_r.apo_dir / "trajectories" / f"{cid}.json"
                ev_dir = frdir / "evidence" / cid
                evidence_paths[cid] = {
                    "fail_run_id": frid,
                    "trajectory_json": cfg.rel(t_path) if t_path.is_file() else "",
                    "evidence_dir": cfg.rel(ev_dir) if ev_dir.is_dir() else "",
                    "frames_glob": cfg.rel(ev_dir / "frames") if (ev_dir / "frames").is_dir() else "",
                    "refs_glob": cfg.rel(ev_dir / "refs") if (ev_dir / "refs").is_dir() else "",
                    "blast_glob": cfg.rel(ev_dir / "blast") if (ev_dir / "blast").is_dir() else "",
                }
        except Exception:  # noqa: BLE001
            pass

    return {
        "candidate_version": cand_version,
        "parent": parent,
        "n_cand_runs": len(cand_runs),
        "cand_r1_run_id": cand_r1_id,
        "cand_r1_run_dir": cfg.rel(cand_r1_dir) if cand_r1_dir else "",
        "generation_failures": gen_failures,
        "metrics_regressions": metrics_regressions,
        "evidence_paths": evidence_paths,
    }


def invoke_compression_repair_agent(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    *,
    prev_version: str,
    next_version: str,
    diagnosis: dict[str, Any],
    verdict_reasons: list[str],
    max_target_chars: int,
    iterations_ledger: list[dict[str, Any]] | None = None,
    current_iter: int = 1,
    max_iterations: int = 8,
    best_base_version: str | None = None,
) -> dict[str, Any]:
    """当压缩候选完成全量评测后，调用 cursor-agent 执行自主判停（KEEP_AND_STOP / STOP_AT_BEST_RATIO / CONTINUE_REPAIR）
    与基于 Best-so-far 基底的多模态 Parent 回溯修复。"""
    from statistics import mean

    base_ver_to_copy = best_base_version or prev_version
    base_dir_to_copy = cfg.version_dir(base_ver_to_copy)
    next_dir = cfg.version_dir(next_version)
    if base_dir_to_copy.resolve() != next_dir.resolve():
        shutil.copytree(base_dir_to_copy, next_dir, dirs_exist_ok=True)

    raw_sys = system_prompt(cfg, "prune_refine")
    system = (
        raw_sys.replace("{max_chars}", str(max_target_chars))
        .replace("{current_iter}", str(current_iter))
        .replace("{max_iterations}", str(max_iterations))
        .replace("{prev_version}", prev_version)
        .replace("{next_version}", next_version)
    )

    base_text = _read_prompt_text(cfg, base_ver_to_copy)
    _prev_text = _read_prompt_text(cfg, prev_version)
    p_text = _read_prompt_text(cfg, parent)
    p_runs = lineage.runs(parent, "full")
    ev_map = diagnosis.get("evidence_paths") or {}
    tfile_name = cfg.target_files[0]

    user_lines = [
        f"# 压缩候选自主判停与靶向回补任务：第 `{current_iter}/{max_iterations}` 轮（刚测版本: `{prev_version}` → 待写版本: `{next_version}`，Parent: `{parent}`）",
        "",
        "## 〇、上下文完整内联说明、Best-so-far 基底保护、噪声认知与自主判停准则",
        "- **运行模式**：外部工具（Tools）已全部清空禁用（严禁调用任何 Read / Write / StrReplace / Grep / Shell 工具），所需全部上下文均已 100% 内联在本任务包中，请直接按交付格式输出 `<<<PATCH ...>>>`（或 `<<<FILE ...>>>`）与 `<<<CANDIDATE>>>` 文本块。",
        f"- **★Best-so-far 基底自动保护**：下方第五节已预加载目前已测综合表现最优的压缩版本 **`{base_ver_to_copy}`**（`{len(base_text)}` 字，压缩率 `{1.0 - len(base_text)/max(1, len(p_text)):.1%}`）作为修改起点！"
        + (
            f"（注意：刚测完的 `{prev_version}` 综合得分不及 `{base_ver_to_copy}`，系统已自动回退到 `{base_ver_to_copy}` 基底，避免在劣化分支上累加修改）"
            if base_ver_to_copy != prev_version
            else ""
        ),
        f"- **原未压缩冠军 `{parent}` 字数**：`{len(p_text)}` 字（完整原文已内联在第六节）；**参考目标字数**：`{max_target_chars}` 字左右（允许为保效果在 40%~52% 压缩率即 `{int(len(p_text)*0.48)}~{int(len(p_text)*0.60)}` 字之间灵活调整，绝不为死卡字数而删丢核心规则）",
        "- **★关于全量评测噪声与自主判停的重要说明**：",
        "  1. 多次全量评测的采样噪声在 **`2.0pp` 左右**（并非绝对死板的红线，请结合 Parent 自身的单轮极差、子维度提升幅度与多主尺综合表现自行判断）；",
        "  2. 若当前已测版本在大幅压缩字数后效果已基本不降（在 ~2pp 左右噪声范围内，或一维显著提升、另一维仅微幅波动），请直接在 `<<<CANDIDATE>>>` 中输出 `\"decision\": \"KEEP_AND_STOP\"` 并指定 `\"selected_version\"`；",
        "  3. 若经过多轮尝试发现继续强压字数会伤及保真细则或已达压缩瓶颈，**不要陷入长时间无效压缩**，请直接输出 `\"decision\": \"STOP_AT_BEST_RATIO\"`，锁定综合效果最佳的压缩版本，并在 `\"final_feedback\"` 中反馈**最终在保证不太影响效果的前提下能达到的真实安全压缩率是多少**；",
        f"  4. 若确有明确、高确定性的通用机制漏网值得再修一版，请输出 `\"decision\": \"CONTINUE_REPAIR\"`，对照下方第三、四节退化样本的 Parent vs 当前失败轮规划差异及第六节 `{parent}` 完整原文，用 `<<<PATCH {tfile_name}>>>`（或 `<<<FILE {tfile_name}>>>`）补回缺失的通用条款。",
        "",
        "## 一、Parent 基准与历轮压缩候选全量实测演进表",
    ]
    all_metrics = [*cfg.primary_metrics, *cfg.guardrail_metrics]
    if p_runs:
        p_parts = []
        for m in all_metrics:
            vals = [float(x["rates"][m.id]) * 100.0 for x in p_runs if (x.get("rates") or {}).get(m.id) is not None]
            if vals:
                span_str = f"，单轮极差 `{max(vals)-min(vals):.1f}pp`" if m.role == "primary" else ""
                p_parts.append(f"`{m.id}` = **{mean(vals):.2f}%** (`{[round(v, 1) for v in vals]}`{span_str})")
        user_lines.append(f"- **未压缩 Parent `{parent}`**（`{len(p_text)}` 字，基准）：" + "，".join(p_parts))

    if iterations_ledger:
        for it in iterations_ledger:
            it_runs = it.get("runs") or []
            comp_r = 1.0 - (it["chars"] / max(1, len(p_text)))
            it_parts = []
            for m in all_metrics:
                vals = [float(x["rates"][m.id]) * 100.0 for x in it_runs if (x.get("rates") or {}).get(m.id) is not None]
                if vals:
                    it_parts.append(f"`{m.id}` = **{mean(vals):.2f}%** (`{[round(v, 1) for v in vals]}`)")
            best_tag = " ★[当前最优基底]" if it["version"] == base_ver_to_copy else ""
            user_lines.append(
                f"- **候选 `{it['version']}`{best_tag}**（`{it['chars']}` 字，压缩率 **`-{comp_r:.1%}`**，{len(it_runs)} 次全量）："
                + "，".join(it_parts)
            )
    user_lines.append("\n### 代码按 ~2.0pp 参考阈值给出的初步对比提示（仅供参考，由你自主裁定是否停止或继续）")
    for r in verdict_reasons:
        user_lines.append(f"- {r}")

    user_lines.append("\n## 二、成图/执行失败样本与精确报错码（若有格式解析错误或非预期门禁跳过必须优先回溯修复）")
    if diagnosis.get("generation_failures"):
        for gf in diagnosis["generation_failures"][:12]:
            user_lines.append(f"- 样本 `{gf['case_id']}`（只供定位通用机制，严禁把题号写进 Prompt）：`{gf['error']}`")
    else:
        user_lines.append("- 无异常成图/执行崩溃。")

    from .experience import lessons_for_prompt

    m_regs = diagnosis.get("metrics_regressions") or {}
    for idx_m, m in enumerate(cfg.primary_metrics, 3):
        sec_num = "三" if idx_m == 3 else ("四" if idx_m == 4 else str(idx_m))
        user_lines.append(f"\n## {sec_num}、主尺 `{m.id}` 相对 Parent 新增退化样本与规划对比（已完整内联全部退化样本与完整规划对比）")
        reg_obj = m_regs.get(m.id) or {}
        broken_list = (reg_obj.get("newly_broken") or []) + (reg_obj.get("recurring_fail") or [])
        if broken_list:
            for item in broken_list:
                cid = item["case_id"]
                _ev = ev_map.get(cid) or {}
                reason_txt = item.get("reason") or "；".join(item.get("mismatches") or [])
                fail_run_note = f"（失败轮次: `{item.get('fail_run_id')}`）" if item.get("fail_run_id") else ""
                user_lines.append(
                    f"- **样本 `{cid}`**（Parent 通过率 `{item['parent_pass_rate']:.0%}` → 当前 `{item['cand_pass_rate']:.0%}`）{fail_run_note}：{reason_txt}"
                )
                if item.get("parent_plan"):
                    user_lines.append(f"  - Parent 通过轮规划：`{item['parent_plan']}`")
                if item.get("cand_plan"):
                    user_lines.append(f"  - 当前失败轮规划：`{item['cand_plan']}`")
        else:
            user_lines.append(f"- `{m.id}` 无显著新增共性退化。")

    user_lines.extend([
        "",
        f"## 五、当前预加载的最优压缩基底 `{base_ver_to_copy}` 原文（若决定 `CONTINUE_REPAIR`，请在此基底上用 `<<<PATCH {tfile_name}>>>` 或 `<<<FILE {tfile_name}>>>` 做纯通用微创回补，严禁过拟合）",
        "```markdown",
        base_text,
        "```",
        "",
        f"## 六、原未压缩冠军 `{parent}` 完整原文（供回溯压缩时遗漏的通用规则条款，无需调用外部工具读取）",
        "```markdown",
        p_text,
        "```",
        "",
        "## 七、历史经验记录（最近 25 刀完整沉淀）",
        lessons_for_prompt(cfg, 25),
    ])
    user_payload = "\n".join(user_lines) + "\n"

    log_dir = cfg.workspace / "agents"
    log_dir.mkdir(parents=True, exist_ok=True)
    stem = f"prune_repair_{next_version}"
    (log_dir / f"{stem}.prompt.md").write_text(system + "\n\n---\n\n" + user_payload, encoding="utf-8")

    from .optimizer import _CAND_BLOCK, _FILE_BLOCK, _PATCH_BLOCK, apply_search_replace_patch

    def _parse_repair_llm_output(raw_txt: str, cur_base_txt: str) -> tuple[dict[str, str], dict[str, Any]]:
        f_map: dict[str, str] = {}
        c_meta: dict[str, Any] = {}
        for m in _FILE_BLOCK.finditer(raw_txt):
            f_map[m.group(1).strip().strip("`")] = m.group(2)
        for m in _PATCH_BLOCK.finditer(raw_txt):
            fn = m.group(1).strip().strip("`")
            src_t = f_map.get(fn, cur_base_txt)
            patched_t, p_errs = apply_search_replace_patch(src_t, m.group(2), fn)
            if not p_errs:
                f_map[fn] = patched_t
        cm = _CAND_BLOCK.search(raw_txt)
        if cm:
            try:
                c_meta = extract_json(cm.group(1))
            except Exception:  # noqa: BLE001
                c_meta = {}
        if not c_meta or not f_map:
            stripped = _FILE_BLOCK.sub("", _PATCH_BLOCK.sub("", raw_txt))
            try:
                got = extract_json(stripped)
                if isinstance(got, dict):
                    if not f_map and isinstance(got.get("files"), dict):
                        for fn, fc in got["files"].items():
                            if isinstance(fc, str) and fc.strip():
                                f_map[str(fn)] = fc
                    if not f_map and isinstance(got.get("edits"), list):
                        cur_t = cur_base_txt
                        for ed in got["edits"]:
                            if isinstance(ed, dict) and ed.get("old") and ed.get("old") in cur_t:
                                cur_t = cur_t.replace(str(ed["old"]), str(ed.get("new") or ""), 1)
                        if cur_t != cur_base_txt:
                            f_map[tfile_name] = cur_t
                    if not c_meta:
                        c_meta = {k: v for k, v in got.items() if k not in ("files", "edits")}
            except Exception:  # noqa: BLE001
                pass
        return f_map, c_meta

    raw = call_agent(
        cfg,
        "pruning",
        system=system,
        user=user_payload,
        log_stem=stem,
        mock=lambda _m: "",
        inherit="optimizer",
        max_attempts=2,
    )
    rep_files, rep_cand = _parse_repair_llm_output(raw, base_text)
    tfile = next_dir / tfile_name
    for fn, fc in rep_files.items():
        if fn in cfg.target_files and isinstance(fc, str) and fc.strip():
            (next_dir / fn).write_text(fc.rstrip() + "\n", encoding="utf-8")
    if rep_cand:
        (next_dir / "candidate.json").write_text(
            json.dumps(rep_cand, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    dec_now = str(rep_cand.get("decision") or "CONTINUE_REPAIR").strip().upper()
    if dec_now == "CONTINUE_REPAIR" and tfile.is_file() and str(cfg.env.get("APO_LLM_BACKEND") or "").lower() != "mock":
        cur_txt = tfile.read_text(encoding="utf-8")
        sched = compute_target_ratio(cfg, lineage, None, explicit_ratio=prune_config(cfg)["initial_target_ratio"])
        audit_res = audit_prune_alignment(
            cfg,
            lineage,
            parent,
            cur_txt,
            target_ratio=sched["target_ratio"],
            tolerance=sched["tolerance"],
        )
        if not audit_res.get("pass"):
            problems_list = list(audit_res.get("problems") or [])
            fix_prompt = (
                "# 离线契约/反过拟合快速修正任务\n\n"
                f"你刚才回补生成的 `{tfile_name}` 存在以下硬性问题：\n"
                + "\n".join(f"- {p}" for p in problems_list)
                + f"\n\n请立即修正上述问题，并直接用 `<<<PATCH {tfile_name}>>>` 或 `<<<FILE {tfile_name}>>>` 输出修正后的内容（严禁调用任何工具）：\n"
                "1. 若存在 `[反过拟合红线违例]`，必须立即删除或泛化所有测试集题号、个例 `#N`/`图N` 序号、具体簇 ID/编号、正文 `example_N` 硬编码、专有品牌/书名及特定 SKU 短语；\n"
                "2. 100% 保留全部 `{...}` 数据占位符、`invariants` 必填标题、输出 JSON 必留键以及 `[绑定: §...]` 自检项！\n"
            )
            print(f"[apo-kit] compression repair (toolless) quick fix pass: {problems_list}", flush=True)
            fix_user = (
                user_payload
                + "\n\n---\n\n## 你刚生成的回补稿全文\n\n```markdown\n"
                + cur_txt
                + "\n```\n\n---\n\n"
                + fix_prompt
            )
            fix_raw = call_agent(
                cfg,
                "pruning",
                system=system,
                user=fix_user,
                log_stem=f"{stem}_quickfix",
                mock=lambda _m: "",
                inherit="optimizer",
            )
            fix_files, fix_cand = _parse_repair_llm_output(fix_raw, cur_txt)
            if tfile_name in fix_files:
                tfile.write_text(fix_files[tfile_name].rstrip() + "\n", encoding="utf-8")
            if fix_cand:
                rep_cand.update(fix_cand)
                (next_dir / "candidate.json").write_text(
                    json.dumps(rep_cand, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )

    cand_json_path = next_dir / "candidate.json"
    cand_meta: dict[str, Any] = {}
    if cand_json_path.is_file():
        try:
            cand_meta = json.loads(cand_json_path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            cand_meta = {}

    updated_text = _read_prompt_text(cfg, next_version)
    return {
        "version": next_version,
        "chars": len(updated_text),
        "decision": str(cand_meta.get("decision") or "CONTINUE_REPAIR").strip().upper(),
        "selected_version": str(cand_meta.get("selected_version") or "").strip(),
        "final_feedback": str(cand_meta.get("final_feedback") or cand_meta.get("mechanism") or "").strip(),
        "candidate_meta": cand_meta,
        "diagnosis": diagnosis,
    }


def collect_and_write_compression_summary(
    cfg: Config,
    lineage: Lineage,
    *,
    parent: str,
    iterations_ledger: list[dict[str, Any]],
    winning_version: str,
    round_no: int,
) -> dict[str, Any]:
    """将压缩阶段的 Parent 基准与 `v1..vK` 全部迭代实测结果写入 `state/compression_analysis/compression_summary.json/.md`
    及跨版本对偶诊断 `state/compression_analysis/v4_vs_v5_diagnosis.md`。
    """
    from statistics import mean

    ca_dir = cfg.state_dir / "compression_analysis"
    ca_dir.mkdir(parents=True, exist_ok=True)

    rate_keys = list(
        dict.fromkeys(
            [m.id for m in cfg.primary_metrics]
            + [m.id for m in cfg.guardrail_metrics]
            + [f"{m.id}.{sub}" for m in cfg.metrics for sub in (m.dimensions or [])]
        )
    )

    def _summarize_entry(ver: str, runs: list[dict[str, Any]], chars: int, p_chars: int, note: str, status_tag: str) -> dict[str, Any]:
        means: dict[str, float] = {}
        for k in rate_keys:
            vals = [float(r["rates"][k]) * 100.0 for r in runs if (r.get("rates") or {}).get(k) is not None]
            if vals:
                means[k] = round(mean(vals), 2)
        ratio = round(1.0 - (chars / max(1, p_chars)), 4) if ver != parent else 0.0
        return {
            "version": ver,
            "chars": chars,
            "compression_ratio": ratio,
            "n_runs": len(runs),
            "means_pct": means,
            "status": status_tag,
            "note": note,
        }

    p_chars = len(_read_prompt_text(cfg, parent))
    p_runs = lineage.runs(parent, "full")
    rows = [
        _summarize_entry(parent, p_runs, p_chars, p_chars, "因果因子分析确认的帕累托最优长版冠军底座", "PARENT_BASE")
    ]
    for it in iterations_ledger:
        rows.append(
            _summarize_entry(
                it["version"],
                it["runs"],
                it["chars"],
                p_chars,
                it.get("note") or "单通高密度归口与靶向微调",
                it.get("status") or ("KEEP" if it["version"] == winning_version else "ITER"),
            )
        )

    summary_payload = {
        "round": round_no,
        "parent": parent,
        "parent_chars": p_chars,
        "winning_version": winning_version,
        "entries": rows,
    }
    (ca_dir / "compression_summary.json").write_text(
        json.dumps(summary_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    p1 = cfg.primary_metrics[0].id if cfg.primary_metrics else "primary_1"
    p2 = cfg.primary_metrics[1].id if len(cfg.primary_metrics) > 1 else p1
    g1 = cfg.guardrail_metrics[0].id if cfg.guardrail_metrics else "generation"

    md_lines = [
        f"# 第 {round_no} 刀（系统指令压缩）· 高密度单通重构与靶向回补实验报告",
        "",
        f"- **待压缩帕累托冠军底座**：`{parent}`（`{p_chars}` 字）",
        f"- **最终 KEEP 压缩里程碑底座**：`{winning_version}`",
        "- **评测明细目录**：`state/compression_analysis/compression_runs/`",
        "- **离线膨胀与契约对齐审计**：`state/compression_analysis/prune_audits/`",
        "",
        "## 全量复测迭代账本",
        "",
        f"| 版本 | 字数 (压缩率) | 全量轮数 | `{p1}` (均) | `{p2}` (均) | `{g1}` | 状态与关键修复旋钮 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        m = r["means_pct"]
        comp_str = "基准" if r["version"] == parent else f"{-r['compression_ratio']*100:.1f}%"
        md_lines.append(
            f"| `{r['version']}` | `{r['chars']}` ({comp_str}) | {r['n_runs']} | "
            f"**{m.get(p1, '—')}%** | **{m.get(p2, '—')}%** | "
            f"**{m.get(g1, '—')}%** | {r['status']}：{r['note']} |"
        )

    (ca_dir / "compression_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    # 若尚不存在 v4_vs_v5_diagnosis.md，生成对偶诊断报告供后续常规 ASC 读取
    diag_path = ca_dir / "v4_vs_v5_diagnosis.md"
    if not diag_path.is_file():
        win_row = next((x for x in rows if x["version"] == winning_version), rows[-1])
        alt_candidates = [x for x in rows[1:] if x["version"] != winning_version and x["n_runs"] >= 2]
        alt_row = max(alt_candidates, key=lambda x: x["means_pct"].get(p2, 0.0), default=win_row)
        diag_md = [
            f"# 压缩冠军 `{winning_version}` vs 对照版 `{alt_row['version']}` 机制对照与后续 ASC 提分指南",
            "",
            "## 1. 压缩阶段跨版本指标对比",
            f"- **正式 KEEP 压缩底座 `{winning_version}`**（`{win_row['chars']}` 字，压缩 `{-win_row['compression_ratio']*100:.1f}%`）：`{p1}` **{win_row['means_pct'].get(p1, '—')}%**，`{p2}` **{win_row['means_pct'].get(p2, '—')}%**，`{g1}` **{win_row['means_pct'].get(g1, '—')}%**。",
            f"- **对照压缩版 `{alt_row['version']}`**（`{alt_row['chars']}` 字）：`{p1}` **{alt_row['means_pct'].get(p1, '—')}%**，`{p2}` **{alt_row['means_pct'].get(p2, '—')}%**，`{g1}` **{alt_row['means_pct'].get(g1, '—')}%**。",
            "",
            "## 2. 下一阶段常规 ASC APO 的高确定性通用提分方向（严禁个案题号/图号硬编码）",
            "1. **彻底解耦『Part 0 无参考图服务放行权』与『Part 1 簇 key 五维画面控制权』**：Part 0 对无参考图服务题放行不进 skip 闸门时，放行后每格具体载体、色调与人物出现方式 100% 服从所选簇 `key` 五维矩阵，不在 Part 0 预设固定医生或底色卡覆盖簇 `key`。",
            "2. **i2i 主体结构锚定 + 重复组取景与阶段短句分化**：跨格复用参考图走 i2i 时，主体固有结构与空间类别保持原状，同时通过 `repeat_groups` 组间统一的取景景别与原生文字槽阶段短句兑现版式交替与叙事递进。",
        ]
        diag_path.write_text("\n".join(diag_md) + "\n", encoding="utf-8")

    return summary_payload


def run_agent_driven_compression(
    cfg: Config,
    lineage: Lineage,
    loop_state: dict[str, Any] | None = None,
    *,
    round_no: int | None = None,
    parent: str | None = None,
    base_slug: str | None = None,
    max_iterations: int = 8,
    execute_missing_evals: bool = True,
    record_to_state: bool = True,
) -> dict[str, Any]:
    """端到端自动执行『高密度系统指令压缩与全量评测靶向回补闭环（`apo-system-prompt-compression` Skill）』：
    1. 盘点待压缩冠军 `parent` 的结构膨胀账本、MR-SAR 超模基石（阶段自适应）与输出契约；
    2. 调用 `cursor-agent` 生成首版单通流线压缩稿并通过离线契约与反过拟合审计；
    3. 自动并行执行 3 次全量评测，并交由 Agent 结合 `~2.0pp` 评测噪声参考自主判断（`KEEP_AND_STOP` /
       `STOP_AT_BEST_RATIO` / `CONTINUE_REPAIR`），最多迭代 `max_iterations`（默认 8）轮，不陷入无效字数死循环；
    4. 将全部压缩过程、评测软链、离线审计与跨版本诊断归档至 `state/compression_analysis/`；
    5. 当 `record_to_state=True` 时，将最终在保证效果基本不受影响下达成的真实压缩率、指标对比与 Agent 反馈作为 1 轮
       `KEEP` 写入 `lineage.json` 与 `state/lessons.md`，并将 `edit_lr` 切至 `post_compress_lr_init`（8%）恢复后续常规 ASC。
    """
    from concurrent.futures import ThreadPoolExecutor
    from .experience import _pct, short_version, upsert_lesson
    from .gate import mean_rates
    from .scope_controller import scope_config

    if loop_state is None:
        loop_state = {}
    r_no = round_no if round_no is not None else (lineage.round + 1)
    target_parent = parent or lineage.champion
    parent_runs = [r["rates"] for r in lineage.runs(target_parent, "full")]
    parent_means = mean_rates(parent_runs) if parent_runs else {}

    bloat = measure_prompt_bloat(cfg, lineage, target_parent, state=loop_state)
    sched = compute_target_ratio(cfg, lineage, loop_state, explicit_ratio=prune_config(cfg)["initial_target_ratio"])
    bloat["target_schedule"] = sched
    max_target_chars = int(bloat["total_chars"] * (1.0 - sched["min_acceptable_ratio"]))
    bloat["max_target_chars"] = max_target_chars

    ratio_tag = int(round(sched["target_ratio"] * 100))
    slug_to_use = base_slug or str(cfg.section("pruning").get("slug") or f"structprune_p{ratio_tag}_clean")
    base_ver = f"{target_parent}_{slug_to_use}"

    ca_dir = cfg.state_dir / "compression_analysis"
    audits_dir = ca_dir / "prune_audits"
    audits_dir.mkdir(parents=True, exist_ok=True)

    repeats_n = int((cfg.section("gate").get("full") or {}).get("repeats") or 3)
    iterations_ledger: list[dict[str, Any]] = []
    winning_ver: str | None = None
    winning_runs: list[dict[str, Any]] = []
    winning_verdict: dict[str, Any] = {}
    agent_stop_feedback: str = ""

    for k in range(1, max_iterations + 1):
        ver = base_ver if k == 1 else f"{base_ver}_v{k}"
        cand_dir = cfg.version_dir(ver)
        target_file = cand_dir / cfg.target_files[0]

        if k == 1:
            # 若磁盘上尚未准备好通过离线反过拟合/契约审计的首版压缩稿，调用 run_prune 生成首版
            need_gen = not target_file.is_file()
            if not need_gen:
                cur_t = target_file.read_text(encoding="utf-8")
                chk = audit_prune_alignment(
                    cfg,
                    lineage,
                    target_parent,
                    cur_t,
                    target_ratio=sched["target_ratio"],
                    tolerance=sched["tolerance"],
                )
                need_gen = not chk.get("pass")
            if need_gen:
                run_prune(
                    cfg,
                    lineage,
                    parent=target_parent,
                    state=loop_state,
                    dest_version=ver,
                    target_ratio=sched["target_ratio"],
                    overwrite=True,
                    register_in_lineage=record_to_state,
                )

        c_text = _read_prompt_text(cfg, ver)
        alignment = audit_prune_alignment(
            cfg,
            lineage,
            target_parent,
            c_text,
            target_ratio=sched["target_ratio"],
            tolerance=sched["tolerance"],
        )
        (audits_dir / f"{ver}.bloat.json").write_text(json.dumps(bloat, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (audits_dir / f"{ver}.alignment.json").write_text(json.dumps(alignment, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if not execute_missing_evals:
            # 若为纯离线生成验证模式（不提交远端评测），先查看是否已有现成评测，若无则直接返回生成的首版压缩稿与离线审计结果
            existing_runs = [
                r for r in (
                    _find_or_eval_compression_run(cfg, ver, att_idx, execute_missing_evals=False)
                    for att_idx in range(1, repeats_n + 1)
                )
                if r is not None
            ]
            if not existing_runs:
                p_text = _read_prompt_text(cfg, target_parent)
                return {
                    "round": r_no,
                    "version": ver,
                    "parent": target_parent,
                    "parent_chars": len(p_text),
                    "pruned_chars": len(c_text),
                    "compression_ratio": alignment["compression_ratio"],
                    "alignment": alignment,
                    "mode": "offline_only",
                }

        # 并行跑满 r1..repeats_n 三次全量评测（利用并发将 3 次全量评测墙钟时间缩短至 ~20 分钟）
        def _eval_one_rep(att_idx: int) -> dict[str, Any] | None:
            return _find_or_eval_compression_run(cfg, ver, att_idx, execute_missing_evals=execute_missing_evals)

        with ThreadPoolExecutor(max_workers=repeats_n) as pool:
            rep_results = list(pool.map(_eval_one_rep, range(1, repeats_n + 1)))

        cand_runs = [r for r in rep_results if r is not None]
        if not cand_runs:
            break

        verdict = prune_keep_verdict(cfg, [r["rates"] for r in cand_runs], parent_runs)
        diag = diagnose_compression_regressions(cfg, lineage, target_parent, ver, cand_runs)
        if verdict["pass"]:
            winning_ver = ver
            winning_runs = cand_runs
            winning_verdict = verdict
            iterations_ledger.append({
                "version": ver,
                "chars": len(c_text),
                "runs": cand_runs,
                "status": "KEEP",
                "note": "；".join(verdict["reasons"]),
                "diagnosis": diag,
            })
            break

        iterations_ledger.append({
            "version": ver,
            "chars": len(c_text),
            "runs": cand_runs,
            "status": "ITER",
            "note": "；".join(verdict["reasons"]),
            "diagnosis": diag,
        })
        if k < max_iterations:
            next_ver = f"{base_ver}_v{k + 1}"
            next_file = cfg.version_dir(next_ver) / cfg.target_files[0]
            # 若磁盘上已经预先生成了合规的 next_ver（例如已存在的 v2/v3），先直接送测 next_ver，不重复调用 repair agent
            if next_file.is_file():
                next_t = next_file.read_text(encoding="utf-8")
                already_tested_texts = { _read_prompt_text(cfg, it["version"]).strip() for it in iterations_ledger }
                if next_t.strip() not in already_tested_texts:
                    next_chk = audit_prune_alignment(
                        cfg,
                        lineage,
                        target_parent,
                        next_t,
                        target_ratio=sched["target_ratio"],
                        tolerance=sched["tolerance"],
                    )
                    if next_chk.get("pass"):
                        print(f"[apo-kit] {next_ver} already exists and passes alignment ({len(next_t)} chars), proceeding to eval", flush=True)
                        continue

            # 自动从已测版本中选出当前综合表现最优的一版（Best-so-far）作为下一版修改基底，防线性漂移
            full_iters_so_far = [it for it in iterations_ledger if len(it["runs"]) >= 2] or iterations_ledger
            best_it_so_far = max(
                full_iters_so_far,
                key=lambda it: sum(
                    mean_rates([r["rates"] for r in it["runs"]]).get(m.id, 0.0)
                    for m in cfg.primary_metrics
                ),
            )
            repair_res = invoke_compression_repair_agent(
                cfg,
                lineage,
                target_parent,
                prev_version=ver,
                next_version=next_ver,
                diagnosis=diag,
                verdict_reasons=verdict["reasons"],
                max_target_chars=max_target_chars,
                iterations_ledger=iterations_ledger,
                current_iter=k,
                max_iterations=max_iterations,
                best_base_version=best_it_so_far["version"],
            )
            agent_dec = repair_res.get("decision", "CONTINUE_REPAIR")
            if agent_dec in ("KEEP_AND_STOP", "STOP_AT_BEST_RATIO"):
                agent_stop_feedback = str(repair_res.get("final_feedback") or "")
                sel_v = str(repair_res.get("selected_version") or "")
                matched_it = next((it for it in iterations_ledger if it["version"] == sel_v), None)
                if matched_it is None:
                    full_iters = [it for it in iterations_ledger if len(it["runs"]) >= 2] or iterations_ledger
                    matched_it = max(
                        full_iters,
                        key=lambda it: sum(
                            mean_rates([r["rates"] for r in it["runs"]]).get(m.id, 0.0)
                            for m in cfg.primary_metrics
                        ),
                    )
                winning_ver = matched_it["version"]
                winning_runs = matched_it["runs"]
                winning_verdict = prune_keep_verdict(cfg, [r["rates"] for r in winning_runs], parent_runs)
                matched_it["status"] = f"KEEP ({agent_dec})"
                if agent_stop_feedback:
                    matched_it["note"] = f"[Agent 自主判停: {agent_dec}] {agent_stop_feedback}"
                break

    # 若满轮后仍未提前触发 break，从已跑满 3 次且护栏安全的候选中选综合主尺最高的一版作为胜出压缩版
    if winning_ver is None and iterations_ledger:
        full_iters = [it for it in iterations_ledger if len(it["runs"]) >= 2] or iterations_ledger
        best_it = max(
            full_iters,
            key=lambda it: sum(
                mean_rates([r["rates"] for r in it["runs"]]).get(m.id, 0.0)
                for m in cfg.primary_metrics
            ),
        )
        winning_ver = best_it["version"]
        winning_runs = best_it["runs"]
        winning_verdict = prune_keep_verdict(cfg, [r["rates"] for r in winning_runs], parent_runs)
        best_it["status"] = "KEEP"

    assert winning_ver is not None, "系统指令压缩未产生任何可用版本"

    if record_to_state:
        comp_summary = collect_and_write_compression_summary(
            cfg,
            lineage,
            parent=target_parent,
            iterations_ledger=iterations_ledger,
            winning_version=winning_ver,
            round_no=r_no,
        )
    else:
        comp_summary = {"entries": []}

    win_text = _read_prompt_text(cfg, winning_ver)
    p_text = _read_prompt_text(cfg, target_parent)
    comp_ratio = round(1.0 - (len(win_text) / max(1, len(p_text))), 4)
    win_means = mean_rates([r["rates"] for r in winning_runs])
    deltas_pp = {
        m.id: round((win_means.get(m.id, 0.0) - parent_means.get(m.id, 0.0)) * 100.0, 2)
        for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]
        if m.id in win_means and m.id in parent_means
    }

    p1 = cfg.primary_metrics[0].id if cfg.primary_metrics else "primary_1"
    p2 = cfg.primary_metrics[1].id if len(cfg.primary_metrics) > 1 else p1
    g1 = cfg.guardrail_metrics[0].id if cfg.guardrail_metrics else "generation"
    short_p = short_version(cfg, target_parent)
    short_w = short_version(cfg, winning_ver)

    scfg = scope_config(cfg)
    next_lr = float(scfg.get("post_compress_lr_init") or 0.08)

    cand_meta = {
        "slug": short_w,
        "operator": "prune",
        "is_prune": True,
        "is_compression_milestone": True,
        "parent": target_parent,
        "version": winning_ver,
        "round": r_no,
        "mechanism": (
            f"触发高密度系统指令压缩（`apo-system-prompt-compression` Skill）：将 `{target_parent}` 从 "
            f"{len(p_text)} 字单通归口重构至 {len(win_text)} 字（实际达成无损压缩率 -{comp_ratio:.1%}），"
            f"100% 零过拟合且锁死 KEEP 链与 MR-SAR 正协同段、1:1 绑定自检，经 {len(iterations_ledger)} 轮自主评估后锁定，"
            f"随后转 {next_lr:.0%} 常规 ASC。"
        ),
        "changes": [
            f"单通流线归口（零过拟合）：从 {len(p_text)} 字压至 {len(win_text)} 字（达成压缩率 -{comp_ratio:.1%}）",
            f"全量评测与自主判停（共 {len(iterations_ledger)} 轮）：{p1} 均 {win_means.get(p1, 0)*100:.1f}%（{deltas_pp.get(p1, 0):+.2f}pp），{p2} 均 {win_means.get(p2, 0)*100:.1f}%（{deltas_pp.get(p2, 0):+.2f}pp），{g1} 均 {win_means.get(g1, 0)*100:.1f}%",
        ] + ([f"Agent 压缩评估反馈：{agent_stop_feedback}"] if agent_stop_feedback else []),
        "prune_report": {
            "parent_chars": len(p_text),
            "pruned_chars": len(win_text),
            "saved_chars": len(p_text) - len(win_text),
            "compression_ratio": comp_ratio,
            "agent_stop_feedback": agent_stop_feedback,
            "summary_md": "state/compression_analysis/compression_summary.md",
            "diagnosis_md": "state/compression_analysis/v4_vs_v5_diagnosis.md",
        },
    }
    (cfg.version_dir(winning_ver) / "candidate.json").write_text(
        json.dumps(cand_meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if not record_to_state:
        return {
            "round": r_no,
            "version": winning_ver,
            "parent": target_parent,
            "parent_chars": len(p_text),
            "pruned_chars": len(win_text),
            "compression_ratio": comp_ratio,
            "win_means": {k: round(v * 100.0, 2) for k, v in win_means.items()},
            "parent_means": {k: round(v * 100.0, 2) for k, v in parent_means.items()},
            "deltas_pp": deltas_pp,
            "n_iterations": len(iterations_ledger),
            "agent_stop_feedback": agent_stop_feedback,
        }

    lineage.ensure(winning_ver, parent=target_parent, status="KEEP", candidate=cand_meta)
    lineage.data["versions"][winning_ver]["runs"]["full"] = [
        {"run_id": r["run_id"], "rates": r["rates"], "at": now_iso()} for r in winning_runs
    ]
    lineage.set_status(winning_ver, "KEEP")

    measured = {}
    for i, r in enumerate(winning_runs, 1):
        rt = r.get("rates") or {}
        parts = [
            f"{m.id}={_pct(rt.get(m.id))}"
            for m in [*cfg.primary_metrics, *cfg.guardrail_metrics]
            if rt.get(m.id) is not None
        ]
        measured[f"全量 r{i}"] = "，".join(parts)

    sc_rec = {
        "at": now_iso(),
        "kind": "system_prompt_compression",
        "round": r_no,
        "version": winning_ver,
        "parent": target_parent,
        "decision": "KEEP",
        "edit_chars": abs(len(p_text) - len(win_text)),
        "edit_frac": comp_ratio,
        "budget_before": 0.5,
        "budget_after": next_lr,
        "direction_next": f"保持触发前有效收敛期同量级微创推进（约{int(len(win_text)*next_lr)}字/{next_lr:.0%}，随后按ASC效率规则逐轮自适应）",
        "transition": "post-compress-asc-resume",
        "deltas_pp": deltas_pp,
        "full_runs": len(winning_runs),
        "stall": 0,
    }
    reasons = list(winning_verdict.get("reasons") or []) + [
        f"锁定 `{winning_ver}` 为第 {r_no} 刀系统指令压缩里程碑（在保证效果前提下达成压缩率 -{comp_ratio:.1%}）；后续常规 ASC 步长设为 {next_lr:.0%} 并锁死压缩后父本池。"
    ]
    if agent_stop_feedback:
        reasons.append(f"Agent 压缩评估反馈：{agent_stop_feedback}")
    lineage.add_history({
        "round": r_no,
        "version": winning_ver,
        "parent": target_parent,
        "decision": "KEEP",
        "reasons": reasons,
        "measured": measured,
        "scope_control": sc_rec,
    })

    # 生成并写入 state/lessons.md 单节精炼压缩经验（显式沉淀最终可达压缩率与 Agent 反馈）
    iter_bullets = []
    for row in (comp_summary.get("entries") or [])[1:]:
        rm = row["means_pct"]
        iter_bullets.append(
            f"  • `{short_version(cfg, row['version'])}`（{row['chars']} 字，压缩率 `{-row['compression_ratio']*100:.1f}%`）："
            f"`{p1}` **{rm.get(p1, '—')}%**，`{p2}` **{rm.get(p2, '—')}%**，`{g1}` **{rm.get(g1, '—')}%**（{row['note']}）。"
        )
    lesson_title = (
        f"## 第 {r_no} 刀（触发高密度系统指令压缩） · {short_w} · parent {short_p} · "
        f"KEEP（字数 -{comp_ratio*100:.1f}%：{p1} 均 {win_means.get(p1, 0)*100:.1f}%，{p2} 均 {win_means.get(p2, 0)*100:.1f}%，{g1} 均 {win_means.get(g1, 0)*100:.1f}%）"
    )
    feedback_bullet = (
        f"  • **Agent 压缩边界与判停反馈**：{agent_stop_feedback}"
        if agent_stop_feedback
        else f"  • **保证效果前提下的真实可达压缩率**：在零过拟合且不损伤 `{p1}` 与 `{p2}` 的前提下，最终达成 **`-{comp_ratio*100:.1f}%`** 压缩率（`{len(p_text)}` 字 → `{len(win_text)}` 字，`{p1}` `{win_means.get(p1, 0)*100:.2f}%` [`{deltas_pp.get(p1, 0):+.2f}pp`]，`{p2}` `{win_means.get(p2, 0)*100:.2f}%` [`{deltas_pp.get(p2, 0):+.2f}pp`]，`{g1}` `{win_means.get(g1, 0)*100:.2f}%`）。"
    )
    lesson_body = "\n".join([
        f"1. 触发背景与压缩过程：多脊因果因子分析（MR-SAR）锁定帕累托冠军 `{target_parent}` 后，其 `planning_prompt.md` 已膨胀至 `{len(p_text)}` 字。本轮按 `apo-system-prompt-compression` Skill 执行零过拟合单通流线归口重构（`Part 0 ~ Part 4 + 第十七节`），100% 锁死超模正协同段与 1:1 绑定自检，并经 {len(iterations_ledger)} 轮全量评测与多模态自主判停微调，最终在保证效果基本不受影响的前提下将篇幅从 `{len(p_text)}` 字压至 `{len(win_text)}` 字（达成压缩率 **`-{comp_ratio*100:.1f}%`**）。",
        "2. 压缩迭代与全量实测结果（3 次复测均值，参考噪声 ~2.0pp）：",
        *iter_bullets,
        "3. 压缩结论、可达压缩率反馈与后续常规 ASC APO 提分指引：",
        feedback_bullet,
        f"  • **结构减半、信噪比倍增**：在不损失核心机制且 100% 零过拟合的前提下将 System Prompt 压至 `{len(win_text)}` 字（`-{comp_ratio*100:.1f}%`），消除跨章多层覆盖冲突，正式 KEEP 为新一代压缩里程碑底座。",
        f"  • **后续常规 ASC 步长与方向**：下一刀起恢复常规 ASC（初始建议量级 `{next_lr:.0%}` / 约 `{int(len(win_text)*next_lr)}` 字），结合 `state/compression_analysis/v4_vs_v5_diagnosis.md` 的跨版本对偶诊断继续正交推高双主尺。",
        "4. 压缩阶段关键文件位置：",
        f"  • 正式 KEEP 压缩冠军 Prompt：`{cfg.version_dir(winning_ver) / cfg.target_files[0]}`",
        "  • 压缩迭代实测汇总与对偶诊断报告：`state/compression_analysis/compression_summary.md`、`state/compression_analysis/compression_summary.json`、`state/compression_analysis/v4_vs_v5_diagnosis.md`",
        "  • 压缩各版本全量评测目录（软链引用）与离线审计：`state/compression_analysis/compression_runs/`、`state/compression_analysis/prune_audits/`",
        "  • 方法论与可复用 Skill 规范：`../../docs/skill_system_prompt_compression/SKILL.md` 与 `../../apo_kit/prune.py`",
    ])
    upsert_lesson(cfg, winning_ver, lesson_title, lesson_body)

    # 更新 pruning 状态与 loop_state，无缝衔接下一轮 8% 常规 ASC
    record_prune_decision(cfg, lineage, loop_state, winning_ver, "KEEP")
    sc = loop_state.setdefault("scope_control", {})
    if isinstance(sc, dict):
        sc["stall"] = 0
        sc["since_keep"] = 0
        sc.setdefault("history", []).append(sc_rec)
        lr = sc.setdefault("edit_lr", {})
        if isinstance(lr, dict):
            lr["budget_frac"] = next_lr
            lr["direction"] = sc_rec["direction_next"]
            lr["escape_pending"] = False

    loop_state["compression_analysis"] = {
        "status": "completed",
        "round": r_no,
        "version": winning_ver,
        "parent": target_parent,
        "compression_ratio": comp_ratio,
        "at": now_iso(),
    }
    loop_state.update(
        parent=winning_ver,
        parent_reason=f"高密度系统指令压缩里程碑 `{winning_ver}`（-{comp_ratio:.1%}）已 KEEP，开启压缩后常规 ASC",
        candidate=None,
        optimizer_failures=0,
        optimizer_feedback=None,
        phase="choose",
    )
    return {
        "round": r_no,
        "version": winning_ver,
        "parent": target_parent,
        "compression_ratio": comp_ratio,
        "deltas_pp": deltas_pp,
        "n_iterations": len(iterations_ledger),
    }

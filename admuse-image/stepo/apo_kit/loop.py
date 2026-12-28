"""APO 外循环（状态机，每步落盘，可中断续跑，集成 ASC 自适应编辑步幅控制、MR-SAR 多脊因果归因与系统指令高密度压缩）。

    baseline  → 出厂基线全量跑满 repeats 次（+ 小样本 1 次）
    choose    → 检查是否触发多脊段级因果归因（MR-SAR）与高密度系统指令压缩（Prune）：
                因果分析与压缩插在选基准之前。压缩 KEEP 写入谱系后，后续实验一律直接用该稿开跑常规 APO；
                压缩后不再二次因果，连续 REVERT 达 post_compress_stop_reverts（默认 8）则 STOP。
                否则选基准员从「出厂 + 历次 KEEP」里选本刀 parent，定好用 parent 的哪次 run 组包
    analyze   → 该 run 还没分析过时：失败集 → 收轨迹 → 逐案审查 → 失败清单 → 机制聚类
    optimize  → 用 parent 的分析结果 + ASC 编辑距离步幅建议组包 → 元优化器（内嵌结构重组）出候选并执行静态校验
    pilot     → 候选跑小样本，过闸门才上全量
    full      → 全量复测（r1.mode=always 时多路并跑）；跑满后按均值或交判决员
    judge     → 可选：LLM/插件读数字与历史经验判 KEEP / REVERT
    （判决）  → 写谱系 + 按净收益与逐案误伤比更新 ASC 步幅状态（含小步幅连败逃逸重置步幅）+ 写代码事实节
    record    → 校验员对照改造预期与实测，整节重写这一刀的历史经验 → 回到 choose
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .catalog import build_catalog
from .chooser import analysis_run_for, choose_parent
from .cluster import cluster_run
from .config import Config, ConfigError
from .gate import final_gate, full_r1_gate, guardrail_veto, pilot_gate, uses_keep_judge
from .judge import run_keep_judge
from .lineage import Lineage, now_iso
from .metrics import evaluate_run, load_fail_set, load_summary
from .optimizer import OptimizerError, run_optimizer
from .review import review_run
from .runner import RunContext, RunError, run_pipeline, run_shell
from .scope_controller import (
    amplitude_mode,
    consecutive_reverts_since_keep,
    ensure_scope_state,
    has_compression_milestone,
    scope_config,
    scope_enabled,
    update_scope_after_decision,
)
from .templating import fill, unfilled
from .trajectory import collect_trajectories
from .verifier import verify_lesson, write_decided_facts, write_pending


def split_for(cfg: Config, role: str) -> str | None:
    if role == "pilot" and not cfg.pilot_enabled():
        return None
    return (cfg.section("gate").get(role) or {}).get("split")


def repeats(cfg: Config) -> int:
    return int((cfg.section("gate").get("full") or {}).get("repeats") or 3)


def baseline_repeats(cfg: Config) -> int:
    full = cfg.section("gate").get("full") or {}
    if full.get("baseline_repeats") is None:
        return repeats(cfg)
    return max(1, int(full["baseline_repeats"]))


def parallel_repeats_enabled(cfg: Config) -> bool:
    """三次全量是否并跑。默认：r1.mode=always 时并跑（反正不会 r1 早停）。"""
    full = cfg.section("gate").get("full") or {}
    if full.get("parallel_repeats") is not None:
        return bool(full["parallel_repeats"])
    r1 = full.get("r1") or {}
    return str(r1.get("mode") or "").strip().lower() == "always"


def run_eval(
    cfg: Config, version: str, role: str, attempt: int, *, force: bool = False
) -> tuple[str, dict[str, Any]]:
    """跑一次评测并返回 summary，不写 lineage（并发时由主线程串行 record_run）。"""
    split = split_for(cfg, role)
    if not split:
        raise ConfigError(f"gate.{role}.split 未配置")
    run_id = f"{version}__{split}__r{attempt}"
    ctx = RunContext(cfg, run_id, version, split, cfg.split_ids(split))
    summary_path = ctx.apo_dir / "metrics_summary.json"
    if summary_path.is_file() and not force:
        summary = load_summary(ctx)
    else:
        run_pipeline(cfg, ctx, force=force)
        summary = evaluate_run(cfg, ctx)
    return run_id, summary


def eval_version(
    cfg: Config, lineage: Lineage, version: str, role: str, attempt: int, *, force: bool = False
) -> tuple[str, dict[str, Any]]:
    run_id, summary = run_eval(cfg, version, role, attempt, force=force)
    lineage.record_run(version, role, run_id, summary["rates"])
    return run_id, summary


def eval_repeats_parallel(
    cfg: Config,
    lineage: Lineage,
    version: str,
    role: str,
    attempts: list[int],
    *,
    force: bool = False,
) -> list[tuple[int, str, dict[str, Any]]]:
    if not attempts:
        return []
    print(
        f"[apo-kit] {role} eval `{version}` parallel repeats {attempts}",
        flush=True,
    )
    ordered: dict[int, tuple[str, dict[str, Any]]] = {}
    errors: list[str] = []
    with ThreadPoolExecutor(max_workers=max(1, len(attempts))) as pool:
        futs = {
            pool.submit(run_eval, cfg, version, role, att, force=force): att
            for att in attempts
        }
        for fut in as_completed(futs):
            att = futs[fut]
            try:
                ordered[att] = fut.result()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"r{att}: {type(exc).__name__}: {exc}")
    if errors:
        raise RunError(f"{role} 并行复测失败：{' | '.join(errors)}")
    rows = []
    for att in sorted(ordered):
        run_id, summary = ordered[att]
        lineage.record_run(version, role, run_id, summary["rates"])
        rows.append((att, run_id, summary))
    return rows


def analyze(cfg: Config, run_id: str, *, force: bool = False) -> dict[str, Any]:
    ctx = RunContext.load(cfg, run_id)
    marker = ctx.apo_dir / "analysis_done.json"
    if marker.is_file() and not force:
        return json.loads(marker.read_text(encoding="utf-8"))
    fails = load_fail_set(ctx)
    report: dict[str, Any] = {"run_id": run_id, "n_fail": len(fails)}
    report["trajectories"] = collect_trajectories(cfg, ctx, list(fails))
    report["reviews"] = review_run(cfg, ctx, list(fails), force=force)
    problems = (report["reviews"].get("problems") or {}) if isinstance(report["reviews"], dict) else {}
    n_rev_target = int((report["reviews"].get("n") or len(fails)) if isinstance(report["reviews"], dict) else len(fails))
    if n_rev_target > 0 and len(problems) >= n_rev_target:
        sample = next(iter(problems.values()), [])
        raise RunError(f"逐案审查全部失败（{n_rev_target} 案），停止聚类。样例：{sample}")
    report["catalog"] = build_catalog(cfg, ctx)
    report["clusters"] = cluster_run(cfg, ctx)
    report["at"] = now_iso()
    marker.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def _brief(cfg: Config, rates: dict[str, Any]) -> str:
    parts = []
    for metric in cfg.metrics:
        if metric.role == "observe":
            continue
        value = rates.get(metric.id)
        parts.append(f"{metric.id}={'—' if value is None else f'{float(value):.1%}'}")
    return "，".join(parts)


class Loop:
    def __init__(self, cfg: Config, *, local_only: bool = False):
        self.cfg = cfg
        self.local_only = local_only
        self.path = cfg.workspace / "loop_state.json"
        self.reload()

    def reload(self) -> None:
        """从磁盘重读谱系与断点（远端 step 会改写它们）。"""
        self.lineage = Lineage(self.cfg)
        if self.path.is_file():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.state = {"phase": "baseline", "candidate": None, "fail_signal_run": None, "optimizer_failures": 0}
        if self.cfg._env_flag("APO_SKIP_PILOT"):
            self.state["skip_pilot"] = True
        if scope_enabled(self.cfg):
            ensure_scope_state(self.cfg, self.state)

    def remote_phases(self) -> set[str]:
        if self.local_only or self.cfg._env_flag("APO_EXECUTOR_LOCAL"):
            return set()
        raw = self.cfg.section("executor").get("remote_phases") or []
        return {str(p) for p in ([raw] if isinstance(raw, str) else raw)}

    def uses_pilot(self) -> bool:
        if self.state.get("skip_pilot"):
            return False
        return self.cfg.pilot_enabled()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.state["updated_at"] = now_iso()
        self.state["seq"] = int(self.state.get("seq") or 0) + 1
        self.path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @property
    def stop_requested(self) -> bool:
        p = self.cfg.workspace / "STOP"
        if not p.exists():
            return False
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore").strip().lower()
        except OSError:
            return True
        return txt not in {"0", "false", "no", "off"}

    def _baseline(self) -> str:
        champ = self.lineage.champion
        have = len(self.lineage.runs(champ, "full"))
        need = baseline_repeats(self.cfg)
        if have < need:
            if parallel_repeats_enabled(self.cfg):
                rows = eval_repeats_parallel(
                    self.cfg, self.lineage, champ, "full", list(range(have + 1, need + 1))
                )
                parts = [f"r{att} {_brief(self.cfg, summary['rates'])}" for att, _rid, summary in rows]
                return f"baseline `{champ}` 全量并行 {len(rows)} 次：" + "；".join(parts)
            run_id, summary = eval_version(self.cfg, self.lineage, champ, "full", have + 1)
            return f"baseline `{champ}` 全量第 {have + 1} 次：{_brief(self.cfg, summary['rates'])}"
        if self.uses_pilot() and not self.lineage.runs(champ, "pilot"):
            run_id, summary = eval_version(self.cfg, self.lineage, champ, "pilot", 1)
            return f"baseline `{champ}` 小样本：{_brief(self.cfg, summary['rates'])}"
        self.state["phase"] = "choose"
        return f"baseline `{champ}` 就绪"

    def _choose(self) -> str:
        round_no = self.lineage.round + 1
        exclude_parent: str | None = None

        if scope_enabled(self.cfg):
            ensure_scope_state(self.cfg, self.state)
            from .multi_ridge import (
                detect_multi_ridge_stall,
                has_completed_factor_analysis,
                multi_ridge_config,
                run_agent_driven_factor_analysis,
            )
            from .prune import run_agent_driven_compression, should_prune

            post_comp = has_compression_milestone(self.lineage)
            if post_comp:
                stop_n = int(scope_config(self.cfg).get("post_compress_stop_reverts") or 8)
                n_rev = consecutive_reverts_since_keep(self.lineage)
                if n_rev >= stop_n:
                    msg = (
                        f"压缩后常规 APO 连续 {n_rev} 刀 REVERT 且未再触发因果分析，"
                        f"锁定最佳稿 `{self.lineage.champion}` 并停止"
                    )
                    (self.cfg.workspace / "STOP").write_text(msg + "\n", encoding="utf-8")
                    return msg + "，写入 STOP"

            mcfg = multi_ridge_config(self.cfg)
            mr_stall = (
                detect_multi_ridge_stall(self.cfg, self.lineage)
                if (mcfg["enabled"] and not post_comp)
                else {"triggered": False}
            )
            if mr_stall.get("triggered") and not has_completed_factor_analysis(self.lineage, self.state):
                fa_res = run_agent_driven_factor_analysis(
                    self.cfg,
                    self.lineage,
                    self.state,
                    round_no=round_no,
                )
                return (
                    f"第 {round_no} 刀 [MR-SAR Agent 帕累托因果分析与正交消融] `{fa_res['version']}` → KEEP"
                    f"（锁定冠军底座 `{fa_res['champion']}`，归档于 `state/factor_analysis/`）"
                )

            pcfg = self.cfg.section("pruning")
            prune_on = bool(pcfg.get("enabled")) and str(pcfg.get("mode") or "off").strip().lower() not in (
                "off",
                "false",
                "disabled",
                "manual",
            )
            last_hist = (self.lineage.data.get("history") or [{}])[-1]
            mrsar_just_locked = (
                prune_on
                and (last_hist.get("scope_control") or {}).get("kind") == "multi_ridge_factor_analysis"
                and not has_compression_milestone(self.lineage)
            )
            do_prune, prune_reason = should_prune(self.cfg, self.lineage, self.state)
            if mrsar_just_locked or do_prune:
                parent = self.lineage.champion
                reason = prune_reason or f"MR-SAR 因子分析锁定帕累托冠军 `{parent}` 后，自动触发高密度系统指令压缩"
                comp_res = run_agent_driven_compression(
                    self.cfg,
                    self.lineage,
                    self.state,
                    round_no=round_no,
                    parent=parent,
                )
                return (
                    f"第 {round_no} 刀 [因子分析后 → Agent 高密度系统指令压缩] `{comp_res['version']}` → KEEP"
                    f"（parent `{parent}`，压缩 -{comp_res['compression_ratio']:.1%}，共迭代 {comp_res['n_iterations']} 轮，"
                    f"归档于 `state/compression_analysis/`）：{reason}"
                )

        pick = choose_parent(self.cfg, self.lineage, round_no=round_no, exclude=exclude_parent)
        parent = pick["parent"]
        run_id = analysis_run_for(self.cfg, self.lineage, parent)
        self.state.update(parent=parent, parent_reason=pick["reason"], fail_signal_run=run_id)
        is_train_perfect = False
        try:
            ctx_check = RunContext.load(self.cfg, run_id)
            is_train_perfect = not load_fail_set(ctx_check)
        except Exception:  # noqa: BLE001
            is_train_perfect = False

        if is_train_perfect:
            # Train-perfect early stop: if champion bloated by stacking train-only rules,
            # run generalization-preserving compression BEFORE writing STOP.
            if scope_enabled(self.cfg):
                from .prune import run_agent_driven_compression, should_ceiling_compress

                do_cc, cc_reason = should_ceiling_compress(self.cfg, self.lineage, self.state)
                if do_cc and not has_compression_milestone(self.lineage):
                    champ_before = self.lineage.champion
                    comp_res = run_agent_driven_compression(
                        self.cfg,
                        self.lineage,
                        self.state,
                        round_no=round_no,
                        parent=champ_before,
                    )
                    self.state["ceiling_compress_done_for"] = champ_before
                    self.save()
                    return (
                        f"第 {round_no} 刀 [训练集满分触顶 → 保真压缩] `{comp_res['version']}` → KEEP"
                        f"（parent `{comp_res['parent']}`，压缩 -{comp_res['compression_ratio']:.1%}，"
                        f"共迭代 {comp_res['n_iterations']} 轮）：{cc_reason}"
                    )
            msg = (
                f"parent `{parent}`（`{run_id}`）在训练集已达 100% 满分（失败 0 案），"
                f"锁定最佳稿 `{self.lineage.champion}` 并提前结束迭代"
            )
            (self.cfg.workspace / "STOP").write_text(msg + "\n", encoding="utf-8")
            return msg + "，写入 STOP"
        analyzed = (self.cfg.workspace / "runs" / run_id / "analysis_done.json").is_file()
        self.state["phase"] = "optimize" if analyzed else "analyze"
        tail = "，已有分析，直接组包" if analyzed else "，先分析该 run"
        tr_note = ""
        if scope_enabled(self.cfg):
            sc = ensure_scope_state(self.cfg, self.state)
            lr_b = (sc.get("edit_lr") or {}).get("budget_frac")
            tr_note = f" [ASC stall={sc.get('stall')} budget={lr_b}]"
        return f"第 {round_no} 刀 parent `{parent}`（{pick['how']}：{pick['reason']}）{tr_note}，组包用 `{run_id}`{tail}"

    def _analyze(self) -> str:
        run_id = self.state["fail_signal_run"]
        report = analyze(self.cfg, run_id)
        self.state["phase"] = "optimize"
        return f"分析 `{run_id}`：失败 {report['n_fail']} 案，聚类 {report['clusters']['n_clusters']} 类"

    def _optimize(self) -> str:
        parent = self.state.get("parent") or self.lineage.champion
        analysis = RunContext.load(self.cfg, self.state["fail_signal_run"])
        parent_run_ids = {r.get("run_id") for r in self.lineage.runs(parent, "full")}
        if analysis.version != parent and analysis.run_id not in parent_run_ids:
            self.state["phase"] = "choose"
            return f"组包 run `{analysis.run_id}` 属于 `{analysis.version}`，不是 parent `{parent}`，重新选基准"
        if analysis.version != parent:
            analysis.version = parent
        round_no = self.lineage.round + 1
        try:
            version, cand = run_optimizer(
                self.cfg,
                self.lineage,
                analysis,
                round_no=round_no,
                parent=parent,
                parent_reason=self.state.get("parent_reason"),
                feedback=self.state.get("optimizer_feedback"),
            )
        except OptimizerError as exc:
            self.state["optimizer_failures"] = int(self.state.get("optimizer_failures") or 0) + 1
            self.state["optimizer_feedback"] = str(exc)[:600]
            limit = int(self.cfg.section("optimizer").get("max_failures") or 3)
            if self.state["optimizer_failures"] >= limit:
                self.save()
                raise
            return f"优化器第 {self.state['optimizer_failures']} 次失败，下一步重试：{exc}"
        self.state["optimizer_failures"] = 0
        self.state["optimizer_feedback"] = None
        self.state["candidate"] = version
        self.state["phase"] = "pilot" if self.uses_pilot() else "full"
        ed = cand.get("edit_delta") or {}
        ed_note = ""
        if amplitude_mode(self.cfg) != "none" and ed:
            ed_note = f"（δ_atom={ed.get('atom_delta')}，k={ed.get('n_mechanisms')}，Δchar={ed.get('char_delta', 0):+d}）"
        return f"第 {round_no} 刀候选 `{version}`（parent `{parent}`）{ed_note}：{cand.get('mechanism', '')}"

    def _pilot(self) -> str:
        cand = self.state["candidate"]
        parent = self.lineage.version(cand).get("parent") or self.lineage.champion
        if not self.lineage.runs(parent, "pilot"):
            eval_version(self.cfg, self.lineage, parent, "pilot", 1)
        _, summary = eval_version(self.cfg, self.lineage, cand, "pilot", 1)
        parent_rates = self.lineage.runs(parent, "pilot")[-1]["rates"]
        verdict = pilot_gate(self.cfg, summary["rates"], parent_rates)
        if not verdict["pass"]:
            return self._decide("REVERT", verdict["reasons"], {"小样本": _brief(self.cfg, summary["rates"])})
        self.state["phase"] = "full"
        return "小样本过闸：" + "；".join(verdict["reasons"])

    def _full(self) -> str:
        from .prune import is_prune_candidate, prune_keep_verdict

        cand = self.state["candidate"]
        parent = self.lineage.version(cand).get("parent") or self.lineage.champion
        parent_runs = [r["rates"] for r in self.lineage.runs(parent, "full")]
        done = self.lineage.runs(cand, "full")
        is_prune = is_prune_candidate(self.lineage, cand)
        n_rep = repeats(self.cfg)
        if parallel_repeats_enabled(self.cfg) and len(done) < n_rep:
            eval_repeats_parallel(
                self.cfg,
                self.lineage,
                cand,
                "full",
                list(range(len(done) + 1, n_rep + 1)),
            )
            done = self.lineage.runs(cand, "full")
        if not done:
            _, summary = eval_version(self.cfg, self.lineage, cand, "full", 1)
            measured = {"全量 r1": _brief(self.cfg, summary["rates"])}
            if is_prune:
                veto = guardrail_veto(self.cfg, [summary["rates"]], parent_runs)
                if veto:
                    return self._decide("REVERT", veto, measured)
                write_pending(self.cfg, self.lineage, cand, repeats=repeats(self.cfg))
                return "压缩候选全量 r1：通过护栏，继续复测至满次后按 2.0pp 噪声闸判决"
            if uses_keep_judge(self.cfg, "r1"):
                veto = guardrail_veto(self.cfg, [summary["rates"]], parent_runs)
                if veto:
                    return self._decide("REVERT", veto, measured)
                verdict = run_keep_judge(self.cfg, self.lineage, cand, parent, stage="r1")
                if not verdict["pass"]:
                    return self._decide("REVERT", verdict["reasons"], measured)
                write_pending(self.cfg, self.lineage, cand, repeats=repeats(self.cfg))
                return "全量 r1 判决员：继续复测：" + "；".join(verdict.get("reasons") or [])
            verdict = full_r1_gate(self.cfg, summary["rates"], parent_runs)
            if not verdict["pass"]:
                return self._decide("REVERT", verdict["reasons"], measured)
            write_pending(self.cfg, self.lineage, cand, repeats=repeats(self.cfg))
            return "全量 r1 过闸：" + "；".join(verdict["reasons"])
        if len(done) < n_rep:
            _, summary = eval_version(self.cfg, self.lineage, cand, "full", len(done) + 1)
            write_pending(self.cfg, self.lineage, cand, repeats=repeats(self.cfg))
            return f"全量 r{len(done) + 1}：{_brief(self.cfg, summary['rates'])}"
        cand_runs = [r["rates"] for r in done]
        if is_prune:
            veto = guardrail_veto(self.cfg, cand_runs, parent_runs)
            if veto:
                return self._decide("REVERT", veto, {f"全量 r{i + 1}": _brief(self.cfg, r) for i, r in enumerate(cand_runs)})
            p_verdict = prune_keep_verdict(self.cfg, cand_runs, parent_runs)
            if p_verdict is not None:
                measured = {f"全量 r{i + 1}": _brief(self.cfg, r) for i, r in enumerate(cand_runs)}
                return self._decide("KEEP" if p_verdict["pass"] else "REVERT", p_verdict["reasons"], measured)
        if uses_keep_judge(self.cfg, "final"):
            self.state["phase"] = "judge"
            return "全量跑满，交判决员"
        verdict = final_gate(self.cfg, cand_runs, parent_runs)
        measured = {f"全量 r{i + 1}": _brief(self.cfg, r) for i, r in enumerate(cand_runs)}
        return self._decide("KEEP" if verdict["pass"] else "REVERT", verdict["reasons"], measured)

    def _judge(self) -> str:
        cand = self.state["candidate"]
        parent = self.lineage.version(cand).get("parent") or self.lineage.champion
        cand_runs = [r["rates"] for r in self.lineage.runs(cand, "full")]
        parent_runs = [r["rates"] for r in self.lineage.runs(parent, "full")]
        measured = {f"全量 r{i + 1}": _brief(self.cfg, r) for i, r in enumerate(cand_runs)}
        veto = guardrail_veto(self.cfg, cand_runs, parent_runs)
        if veto:
            return self._decide("REVERT", veto, measured)
        verdict = run_keep_judge(self.cfg, self.lineage, cand, parent)
        return self._decide("KEEP" if verdict["pass"] else "REVERT", verdict["reasons"], measured)

    def _decide(self, decision: str, reasons: list[str], measured: dict[str, str]) -> str:
        cand = self.state["candidate"]
        row = self.lineage.version(cand)
        parent = row.get("parent")
        round_no = self.lineage.round + 1
        self.lineage.set_status(cand, decision)
        entry: dict[str, Any] = {
            "round": round_no,
            "version": cand,
            "parent": parent,
            "decision": decision,
            "reasons": reasons,
            "measured": measured,
            "candidate": row.get("candidate") or {},
        }
        tr_msg = ""
        if scope_enabled(self.cfg):
            sc_rec = update_scope_after_decision(self.cfg, self.lineage, self.state, cand, decision)
            entry["scope_control"] = sc_rec
            tr_msg = (
                f" | 编辑距离学习率：本刀编辑 {sc_rec.get('edit_chars')} 字（{sc_rec.get('edit_frac', 0):.0%}），"
                f"净收益 {sc_rec.get('net_pp')}pp，η={sc_rec.get('eta_pp_per_pct')}，"
                f"预算 {sc_rec.get('budget_before', 0):.0%}→{sc_rec.get('budget_after', 0):.0%}（{sc_rec.get('direction_next')}，{sc_rec.get('transition')}），stall={sc_rec['stall']}"
            )
        self.lineage.add_history({k: v for k, v in entry.items() if k != "candidate"})
        write_decided_facts(self.cfg, self.lineage, cand, note="（校验员待写）")
        self.state["candidate"] = None
        self.state["record_version"] = cand
        self.state["phase"] = "record"
        stop_note = ""
        if decision == "REVERT" and has_compression_milestone(self.lineage):
            stop_n = int(scope_config(self.cfg).get("post_compress_stop_reverts") or 8)
            n_rev = consecutive_reverts_since_keep(self.lineage)
            if n_rev >= stop_n:
                msg = (
                    f"压缩后常规 APO 连续 {n_rev} 刀 REVERT 且未再触发因果分析，"
                    f"锁定最佳稿 `{self.lineage.champion}` 并停止"
                )
                (self.cfg.workspace / "STOP").write_text(msg + "\n", encoding="utf-8")
                stop_note = " | " + msg + "，写入 STOP"
        return f"第 {round_no} 刀 `{cand}` → {decision}：" + "；".join(reasons) + tr_msg + stop_note

    def _record(self) -> str:
        version = self.state.get("record_version")
        self.state["phase"] = "choose"
        self.state["record_version"] = None
        if not version:
            return "没有待沉淀的版本"
        res = verify_lesson(self.cfg, self.lineage, version)
        how = {
            "verifier": "校验员已写",
            "verifier_llm_fallback": "校验员主通道失败，已由 LLM 兜底写完",
            "facts_fallback": "校验员与 LLM 均未交卷，已用代码兜底写齐剖析与建议（待 record 复核）",
            "facts": "校验员未交卷，保留代码事实节",
        }.get(res["how"], res["how"])
        return f"历史经验 `{version}`：{how}（{res['attempts']} 次）"

    def step(self) -> str:
        phase = self.state.get("phase") or "baseline"
        handler = {
            "baseline": self._baseline,
            "choose": self._choose,
            "analyze": self._analyze,
            "optimize": self._optimize,
            "pilot": self._pilot,
            "full": self._full,
            "judge": self._judge,
            "record": self._record,
        }.get(phase)
        if handler is None:
            raise ConfigError(f"loop_state.phase={phase} 不认识")
        msg = handler()
        self.save()
        print(f"[apo-kit] [{phase}] {msg}", flush=True)
        return msg

    def step_remote(self, phase: str) -> str:
        ecfg = self.cfg.section("executor")
        template = ecfg.get("remote_step")
        if not template:
            raise ConfigError(f"阶段 `{phase}` 在 executor.remote_phases 里，但没写 executor.remote_step")
        command = fill(
            str(template),
            {
                "config": str(self.cfg.path),
                "project_root": str(self.cfg.root),
                "phase": phase,
                "python": sys.executable,
            },
        )
        left = unfilled(command)
        if left:
            raise ConfigError(f"executor.remote_step 有无法填充的占位符 {left}")
        before = (self.state.get("seq"), self.state.get("updated_at"))
        timeout = float(ecfg.get("timeout_s") or 0) or None
        run_shell(self.cfg, command, ctx=None, timeout_s=timeout, what=f"remote step [{phase}]")
        self.reload()
        if (self.state.get("seq"), self.state.get("updated_at")) == before:
            raise RunError(f"远端 step [{phase}] 退出了，但 loop_state 没有更新（远端没真正走完这一步）")
        msg = f"远端完成，下一阶段 {self.state.get('phase')}"
        print(f"[apo-kit] [{phase}] {msg}", flush=True)
        return msg

    def _acquire_run_lock(self) -> bool:
        import atexit
        import os

        lock = self.cfg.workspace / "loop.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.is_file():
            try:
                pid = int((lock.read_text(encoding="utf-8") or "").strip() or 0)
            except ValueError:
                pid = 0
            if pid and pid != os.getpid():
                try:
                    os.kill(pid, 0)
                    print(f"[apo-kit] 已有 loop 驱动在跑（pid={pid}，锁 {lock}），本进程退出，避免双驱动抢状态", flush=True)
                    return False
                except OSError:
                    pass
        lock.write_text(f"{os.getpid()}\n", encoding="utf-8")
        atexit.register(lambda: lock.write_text("0\n", encoding="utf-8") if lock.parent.is_dir() else None)
        return True

    def run(self, max_rounds: int = 1, max_steps: int | None = None) -> None:
        if not self._acquire_run_lock():
            return
        lcfg = self.cfg.section("loop")
        max_errors = int(lcfg.get("max_consecutive_errors") or 20)
        retry_sleep = float(lcfg.get("retry_sleep_s") if lcfg.get("retry_sleep_s") is not None else 30)
        if max_rounds <= 0:
            target = None
        elif max_rounds > 1 and self.lineage.round < max_rounds:
            target = max_rounds
        else:
            target = self.lineage.round + max_rounds
        errors, steps = 0, 0
        while max_steps is None or steps < max_steps:
            self.reload()
            if self.stop_requested:
                print("[apo-kit] 检测到 workspace/STOP，停止", flush=True)
                return
            phase = self.state.get("phase") or "baseline"
            if target is not None and self.lineage.round >= target and phase not in {"record", "judge"}:
                print(f"[apo-kit] 已完成 {max_rounds} 轮判决并沉淀，停止", flush=True)
                return
            steps += 1
            try:
                if phase in self.remote_phases():
                    self.step_remote(phase)
                else:
                    self.step()
                errors = 0
                self.reload()
                if isinstance(self.state.get("last_error"), dict) and not self.state["last_error"].get("recovered"):
                    self.state["last_error"]["recovered"] = True
                    self.state["last_error"]["consecutive"] = 0
                    self.save()
            except ConfigError:
                raise
            except Exception as exc:  # noqa: BLE001
                errors += 1
                self.reload()
                self.state["last_error"] = {
                    "phase": phase,
                    "error": f"{type(exc).__name__}: {exc}"[:2000],
                    "at": now_iso(),
                    "consecutive": errors,
                }
                self.save()
                print(f"[apo-kit] [{phase}] 第 {errors}/{max_errors} 次连续出错：{type(exc).__name__}: {exc}", flush=True)
                if errors >= max_errors:
                    raise
                time.sleep(retry_sleep)

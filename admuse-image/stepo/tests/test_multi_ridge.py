"""多脊连败段级归因与正交重组（MR-SAR）单元测试（含四重触发判据与 M 维多冠军帕累托前沿识别）。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from apo_kit.config import Config
from apo_kit.lineage import Lineage
from apo_kit.multi_ridge import (
    apply_selected_hunks,
    compute_pareto_frontier,
    detect_multi_ridge_stall,
    evaluate_recombination_outcome,
    extract_diff_hunks,
    extract_lineage_steiner_edges,
    has_completed_factor_analysis,
    run_agent_driven_factor_analysis,
)


class TestMultiRidgeAttribution(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for v in ("v0", "v1", "v2", "v3"):
            (self.root / "prompts" / v).mkdir(parents=True)
        (self.root / "data").mkdir(parents=True)
        (self.root / "data" / "full.txt").write_text("c1\nc2\n", encoding="utf-8")

        base_lines = [f"line {i}" for i in range(10)]
        v1_lines = list(base_lines)
        v1_lines[2] = "line 2 ridge1_primary_a_boost"
        v1_lines[6] = "line 6 ridge1_layout_harm"
        v2_lines = list(v1_lines)
        v2_lines[8] = "line 8 ridge2_narrative_boost"

        (self.root / "prompts" / "v0" / "planning_prompt.md").write_text("\n".join(base_lines) + "\n", encoding="utf-8")
        (self.root / "prompts" / "v1" / "planning_prompt.md").write_text("\n".join(v1_lines) + "\n", encoding="utf-8")
        (self.root / "prompts" / "v2" / "planning_prompt.md").write_text("\n".join(v2_lines) + "\n", encoding="utf-8")
        (self.root / "prompts" / "v3" / "planning_prompt.md").write_text("\n".join(v2_lines) + "\n", encoding="utf-8")

        apo_yaml = {
            "project": {"name": "test_mr", "workspace": "./workspace", "state": "./state"},
            "target": {"versions_dir": "./prompts", "baseline_version": "v0", "files": ["planning_prompt.md"]},
            "dataset": {"splits": {"full": "./data/full.txt"}},
            "runner": {"type": "command", "command": "true", "output_dir": "./runs/{run_id}"},
            "metrics": [
                {"id": "metric_a", "role": "primary", "evaluator": "e1"},
                {"id": "metric_b", "role": "primary", "evaluator": "e2"},
                {"id": "generation", "role": "guardrail", "evaluator": "e3", "veto_below": 0.5, "full_max_drop_pp": 5},
            ],
            "evaluators": {
                "e1": {"type": "jsonl", "path": "a.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
                "e2": {"type": "jsonl", "path": "b.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
                "e3": {"type": "jsonl", "path": "c.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
            },
        }
        import yaml

        (self.root / "apo.yaml").write_text(yaml.safe_dump(apo_yaml), encoding="utf-8")
        self.cfg = Config(self.root / "apo.yaml")
        self.lin = Lineage(self.cfg)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_detect_multi_ridge_stall_requires_reverts_budget_and_parent_switch(self) -> None:
        self.lin.set_status("v0", "baseline")
        self.lin.record_run("v0", "full", "v0_r1", {"metric_a": 0.86, "metric_b": 0.52, "generation": 0.96})
        self.lin.ensure("v1", parent="v0", status="KEEP")
        self.lin.record_run("v1", "full", "v1_r1", {"metric_a": 0.913, "metric_b": 0.507, "generation": 0.92})
        self.lin.ensure("v2", parent="v1", status="KEEP")
        self.lin.record_run("v2", "full", "v2_r1", {"metric_a": 0.900, "metric_b": 0.579, "generation": 0.933})

        # 只有同一 parent 连败 4 次（哪怕已经收紧到 0.03）：未切换过第二个 KEEP parent，不触发
        for i in range(4):
            self.lin.add_history({
                "round": i + 1,
                "version": f"r_{i}",
                "parent": "v2",
                "decision": "REVERT",
                "scope_control": {"budget_before": 0.03, "budget_after": 0.03, "transition": "harm-shrink"},
            })
        st1 = detect_multi_ridge_stall(self.cfg, self.lin)
        self.assertFalse(st1["triggered"])

        # 第 5 次连败切换到另一座帕累托冠军 v1：满足 5 连败 + 预算已收敛 + 2 个 parent + 2 座帕累托冠军，触发！
        self.lin.add_history({
            "round": 5,
            "version": "r_4",
            "parent": "v1",
            "decision": "REVERT",
            "scope_control": {"budget_before": 0.60, "budget_after": 0.30, "transition": "harm-shrink"},
        })
        st2 = detect_multi_ridge_stall(self.cfg, self.lin)
        self.assertTrue(st2["triggered"])
        self.assertEqual(st2["consecutive_reverts"], 5)
        self.assertEqual(st2["distinct_parents_in_stall"], ["v2", "v1"])
        self.assertEqual(st2["pareto_ridges"]["metric_a"], "v1")
        self.assertEqual(st2["pareto_ridges"]["metric_b"], "v2")
        self.assertEqual(set(st2["pareto_frontier"]), {"v1", "v2"})

    def test_m_dimensional_pareto_frontier_and_steiner_tree_for_many_metrics(self) -> None:
        # 模拟 4 个指标维度（m1, m2, m3, m4）下的 4 座 KEEP 版本：
        # v0 被全面支配；v1(m1冠军)、v2(m2冠军)、v3(m3冠军且m4高)、v4(四维均衡非支配冠军，但没有任何单维拿第一！)
        means = {
            "v0": {"m1": 70.0, "m2": 40.0, "m3": 60.0, "m4": 80.0},
            "v1": {"m1": 92.0, "m2": 48.0, "m3": 65.0, "m4": 85.0},  # m1 专精冠军
            "v2": {"m1": 86.0, "m2": 62.0, "m3": 66.0, "m4": 84.0},  # m2 专精冠军
            "v3": {"m1": 85.0, "m2": 50.0, "m3": 78.0, "m4": 91.0},  # m3, m4 专精冠军
            "v4": {"m1": 90.0, "m2": 59.0, "m3": 75.0, "m4": 89.5},  # 均衡型帕累托冠军（无单维第一，但互不支配）
        }
        pinfo = compute_pareto_frontier(
            ["v0", "v1", "v2", "v3", "v4"],
            means,
            ["m1", "m2", "m3", "m4"],
            epsilon_pp=0.5,
        )
        # v0 被支配淘汰；v1, v2, v3, v4 全部被识别为非支配帕累托冠军（共 4 座冠军！）
        self.assertEqual(pinfo["frontier"], ["v1", "v2", "v3", "v4"])
        self.assertIn("v0", pinfo["dominated_by"])

        # 测试分叉谱系树（v0 -> v1 -> v2 且 v1 -> v3）的 Steiner 演化边提取
        self.lin.set_status("v0", "baseline")
        self.lin.ensure("v1", parent="v0", status="KEEP")
        self.lin.ensure("v2", parent="v1", status="KEEP")
        self.lin.ensure("v3", parent="v1", status="KEEP")
        edges = extract_lineage_steiner_edges(self.lin, ["v1", "v2", "v3"])
        self.assertIn(("v1", "v2"), edges)
        self.assertIn(("v1", "v3"), edges)

    def test_extract_and_apply_selected_hunks(self) -> None:
        hunks = extract_diff_hunks(self.cfg, "v0", "v2", prefix="H")
        self.assertEqual(len(hunks), 3)
        base_lines = (self.root / "prompts" / "v0" / "planning_prompt.md").read_text(encoding="utf-8").splitlines()
        merged = apply_selected_hunks(base_lines, hunks, {"H1", "H3"})
        self.assertIn("line 2 ridge1_primary_a_boost", merged)
        self.assertNotIn("line 6 ridge1_layout_harm", merged)
        self.assertIn("line 6", merged)
        self.assertIn("line 8 ridge2_narrative_boost", merged)

    def test_evaluate_recombination_outcome_noise_floor(self) -> None:
        self.lin.ensure("v1", parent="v0", status="KEEP")
        self.lin.record_run("v1", "full", "v1_r1", {"metric_a": 0.9129, "metric_b": 0.5069, "generation": 0.92})
        self.lin.ensure("v2", parent="v1", status="KEEP")
        self.lin.record_run("v2", "full", "v2_r1", {"metric_a": 0.9001, "metric_b": 0.5787, "generation": 0.9333})

        self.lin.ensure("vc", parent="v2", status="candidate")
        self.lin.record_run("vc", "full", "vc_r1", {"metric_a": 0.910, "metric_b": 0.585, "generation": 0.94})
        res = evaluate_recombination_outcome(self.cfg, self.lin, "vc", ["v1", "v2"], noise_floor_pp=2.0, min_lift_pp=2.0)
        self.assertTrue(res["success"])
        self.assertIn("v1", res["qualifies_against"])

    def test_autonomous_agent_driven_factor_analysis_in_loop(self) -> None:
        import os
        from apo_kit.loop import Loop

        # 构造带章节标题的多段差异（确保切出 >= 2 个章节组以生成 2x2 + LOO 消融计划）
        base_doc = "# Sec 1\nline a\nline b\n# Sec 2\nline c\nline d\n# Sec 3\nline e\nline f\n"
        v1_doc = "# Sec 1\nline a_v1\nline b\n# Sec 2\nline c\nline d\n# Sec 3\nline e\nline f\n"
        v2_doc = "# Sec 1\nline a_v1\nline b\n# Sec 2\nline c_v2\nline d\n# Sec 3\nline e_v2\nline f\n"
        (self.root / "prompts" / "v0" / "planning_prompt.md").write_text(base_doc, encoding="utf-8")
        (self.root / "prompts" / "v1" / "planning_prompt.md").write_text(v1_doc, encoding="utf-8")
        (self.root / "prompts" / "v2" / "planning_prompt.md").write_text(v2_doc, encoding="utf-8")

        # 开启 scope_control + mock LLM backend
        import yaml

        raw_cfg = yaml.safe_load((self.root / "apo.yaml").read_text(encoding="utf-8"))
        raw_cfg["scope_control"] = {"enabled": True, "mode": "edit_lr", "lr_escape_stall": 4}
        raw_cfg["pruning"] = {"enabled": True, "mode": "auto", "slug": "structprune_p50"}
        (self.root / "apo.yaml").write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

        old_mock = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            cfg = Config(self.root / "apo.yaml")
            lin = Lineage(cfg)
            lin.set_status("v0", "baseline")
            lin.record_run("v0", "full", "v0_r1", {"metric_a": 0.865, "metric_b": 0.528, "generation": 0.953})
            lin.ensure("v1", parent="v0", status="KEEP")
            lin.record_run("v1", "full", "v1_r1", {"metric_a": 0.913, "metric_b": 0.507, "generation": 0.920})
            lin.ensure("v2", parent="v1", status="KEEP")
            lin.record_run("v2", "full", "v2_r1", {"metric_a": 0.900, "metric_b": 0.579, "generation": 0.933})

            # 模拟 5 刀连败且切换过 v2 与 v1 两个 parent（满足四重触发条件）
            for i in range(4):
                lin.add_history({
                    "round": i + 1,
                    "version": f"rev_{i}",
                    "parent": "v2",
                    "decision": "REVERT",
                    "scope_control": {"budget_before": 0.03, "budget_after": 0.03, "transition": "harm-shrink"},
                })
            lin.add_history({
                "round": 5,
                "version": "rev_4",
                "parent": "v1",
                "decision": "REVERT",
                "scope_control": {"budget_before": 0.60, "budget_after": 0.30, "transition": "escape-reset"},
            })

            # 预先为消融组写入 mock 评测结果以模拟管线输出
            for k_name in ("keep_h1", "keep_h2"):
                ver = f"apo_mrsar_{k_name}"
                for att in (1, 2, 3):
                    r_id = f"{ver}__full__r{att}"
                    apo_d = cfg.workspace / "runs" / r_id
                    apo_d.mkdir(parents=True, exist_ok=True)
                    (apo_d / "metrics_summary.json").write_text(
                        '{"rates": {"metric_a": 0.85, "metric_b": 0.50, "generation": 0.93}}',
                        encoding="utf-8",
                    )

            lp = Loop(cfg, local_only=True)
            lp.state["phase"] = "choose"
            lp.save()

            # 在因子分析完成前，即使 pruning.enabled=True 且连败，也绝不能抢跑压缩
            from apo_kit.prune import should_prune
            from apo_kit.scope_controller import has_compression_milestone

            self.assertFalse(should_prune(cfg, lp.lineage, lp.state)[0])

            msg = lp.step()
            self.assertIn("MR-SAR Agent 帕累托因果分析与正交消融", msg)
            self.assertTrue(has_completed_factor_analysis(lp.lineage, lp.state))
            self.assertEqual(lp.lineage.champion, "v2")

            # 验证归档文件与单节 lessons.md 均已生成
            fa_dir = cfg.state_dir / "factor_analysis"
            self.assertTrue((fa_dir / "multi_ridge_attribution.md").is_file())
            self.assertTrue((fa_dir / "ablation_summary.md").is_file())
            self.assertTrue((fa_dir / "agent_causal_plan.json").is_file())
            self.assertTrue((fa_dir / "agent_causal_conclusion.json").is_file())
            lessons_txt = (cfg.state_dir / "lessons.md").read_text(encoding="utf-8")
            self.assertIn("触发多脊因子分析 MR-SAR", lessons_txt)
            self.assertIn("state/factor_analysis/multi_ridge_attribution.md", lessons_txt)

            # 验证紧接着下一步自动触发 Agent 驱动的高密度系统指令压缩闭环
            do_p, p_reason = should_prune(cfg, lp.lineage, lp.state)
            self.assertTrue(do_p)
            self.assertIn("紧接触发高密度系统指令压缩", p_reason)

            # 准备首版压缩候选文件与 3 次全量评测结果以验证完整闭环（兼容 structprune_p50 与 structprune_p50_clean）
            for comp_ver in ("v2_structprune_p50", "v2_structprune_p50_clean"):
                comp_dir = cfg.version_dir(comp_ver)
                comp_dir.mkdir(parents=True, exist_ok=True)
                (comp_dir / "planning_prompt.md").write_text(
                    "# Part 1\n- rule_a1\n- rule_b1\n- [ ] check [绑定: §Part 1]\n",
                    encoding="utf-8",
                )
                for att in (1, 2, 3):
                    r_id = f"{comp_ver}__full__r{att}"
                    apo_d = cfg.workspace / "runs" / r_id
                    apo_d.mkdir(parents=True, exist_ok=True)
                    (apo_d / "metrics_summary.json").write_text(
                        '{"rates": {"metric_a": 0.897, "metric_b": 0.588, "generation": 0.920}}',
                        encoding="utf-8",
                    )

            msg_comp = lp.step()
            self.assertIn("Agent 高密度系统指令压缩", msg_comp)
            self.assertIn(lp.lineage.champion, ("v2_structprune_p50", "v2_structprune_p50_clean"))
            self.assertTrue(has_compression_milestone(lp.lineage))
            self.assertFalse(should_prune(cfg, lp.lineage, lp.state)[0])
            self.assertAlmostEqual(lp.state["scope_control"]["edit_lr"]["budget_frac"], 0.08)

            ca_dir = cfg.state_dir / "compression_analysis"
            self.assertTrue((ca_dir / "compression_summary.md").is_file())
            self.assertTrue((ca_dir / "v4_vs_v5_diagnosis.md").is_file())
            lessons_txt2 = (cfg.state_dir / "lessons.md").read_text(encoding="utf-8")
            self.assertIn("触发高密度系统指令压缩", lessons_txt2)
            self.assertIn("state/compression_analysis/compression_summary.md", lessons_txt2)
        finally:
            if old_mock is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old_mock

    def test_multi_round_compression_repair_loop(self) -> None:
        """验证压缩闭环：v1 因 r1 成图护栏未过自动触发 Agent 靶向修补 -> v2 跑满 3 次但主尺 A 差 >2pp 继续修补 -> v3 跑满 3 次全面达标 KEEP。"""
        import os
        import yaml
        from apo_kit.prune import run_agent_driven_compression

        long_doc = "# Sec 1\n" + "\n".join(f"- rule line {i} for bloat" for i in range(40)) + "\n"
        (self.root / "prompts" / "v2" / "planning_prompt.md").write_text(long_doc, encoding="utf-8")

        raw_cfg = yaml.safe_load((self.root / "apo.yaml").read_text(encoding="utf-8"))
        raw_cfg["scope_control"] = {"enabled": True, "mode": "edit_lr", "post_compress_lr_init": 0.08}
        raw_cfg["pruning"] = {"enabled": True, "mode": "auto"}
        (self.root / "apo.yaml").write_text(yaml.safe_dump(raw_cfg), encoding="utf-8")

        old_mock = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            cfg = Config(self.root / "apo.yaml")
            lin = Lineage(cfg)
            lin.set_status("v0", "baseline")
            lin.ensure("v2", parent="v0", status="KEEP")
            for att in (1, 2, 3):
                lin.record_run("v2", "full", f"v2_r{att}", {"metric_a": 0.900, "metric_b": 0.580, "generation": 0.933})

            # v1: r1 generation=0.80 (护栏未过，直接触发靶向修补 v2)
            for pfx_v in ("v2_structprune_p50", "v2_structprune_p50_clean"):
                for att in (1, 2, 3):
                    d1 = cfg.workspace / "runs" / f"{pfx_v}__full__r{att}"
                    d1.mkdir(parents=True, exist_ok=True)
                    (d1 / "metrics_summary.json").write_text(
                        '{"rates": {"metric_a": 0.825, "metric_b": 0.740, "generation": 0.800}}',
                        encoding="utf-8",
                    )
                for att in (1, 2, 3):
                    d2 = cfg.workspace / "runs" / f"{pfx_v}_v2__full__r{att}"
                    d2.mkdir(parents=True, exist_ok=True)
                    (d2 / "metrics_summary.json").write_text(
                        '{"rates": {"metric_a": 0.874, "metric_b": 0.658, "generation": 0.913}}',
                        encoding="utf-8",
                    )
                for att in (1, 2, 3):
                    d3 = cfg.workspace / "runs" / f"{pfx_v}_v3__full__r{att}"
                    d3.mkdir(parents=True, exist_ok=True)
                    (d3 / "metrics_summary.json").write_text(
                        '{"rates": {"metric_a": 0.897, "metric_b": 0.588, "generation": 0.907}}',
                        encoding="utf-8",
                    )

            state: dict = {}
            res = run_agent_driven_compression(cfg, lin, state, round_no=19, parent="v2", max_iterations=5)
            self.assertIn(res["version"], ("v2_structprune_p50_v3", "v2_structprune_p50_clean_v3"))
            self.assertEqual(res["n_iterations"], 3)
            self.assertEqual(lin.champion, res["version"])
            self.assertAlmostEqual(state["scope_control"]["edit_lr"]["budget_frac"], 0.08)

            summary_md = (cfg.state_dir / "compression_analysis" / "compression_summary.md").read_text(encoding="utf-8")
            self.assertIn(res["version"], summary_md)
        finally:
            if old_mock is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old_mock

    def test_cross_task_and_multi_stage_generality_with_noise_floor_guard(self) -> None:
        """验证跨任务通用性（自定义指标：code_acc + latency_score + compile_ok）、重组突破选取以及 APO 多阶段二次触发。"""
        import os
        import yaml
        from apo_kit.multi_ridge import _select_pareto_optimal_winner

        # 1. 配置一个完全不同的代码优化任务（自定义主指标、子维度、护栏与版本前缀 codeopt_）
        custom_yaml = {
            "project": {"name": "code_opt_task", "workspace": "./workspace_code", "state": "./state_code"},
            "target": {"versions_dir": "./prompts", "baseline_version": "v0", "files": ["planning_prompt.md"]},
            "dataset": {"splits": {"full": "./data/full.txt"}},
            "runner": {"type": "command", "command": "true", "output_dir": "./runs_code/{run_id}"},
            "optimizer": {"version_name": "codeopt_{slug}"},
            "metrics": [
                {"id": "code_acc", "role": "primary", "evaluator": "e1", "dimensions": ["syntax", "edge_cases"]},
                {"id": "latency_score", "role": "primary", "evaluator": "e2"},
                {"id": "compile_ok", "role": "guardrail", "evaluator": "e3", "veto_below": 0.8, "full_max_drop_pp": 5},
            ],
            "evaluators": {
                "e1": {"type": "jsonl", "path": "a.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
                "e2": {"type": "jsonl", "path": "b.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
                "e3": {"type": "jsonl", "path": "c.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
            },
            "scope_control": {"enabled": True, "mode": "edit_lr", "lr_escape_stall": 4},
        }
        cfg_path = self.root / "apo_code.yaml"
        cfg_path.write_text(yaml.safe_dump(custom_yaml), encoding="utf-8")

        base_doc = "# Sec 1\nstep 1\n# Sec 2\nstep 2\n# Sec 3\nstep 3\n"
        v1_doc = "# Sec 1\nstep 1_v1\n# Sec 2\nstep 2\n# Sec 3\nstep 3\n"
        v2_doc = "# Sec 1\nstep 1_v1\n# Sec 2\nstep 2_v2_good\n# Sec 3\nstep 3_v2_collateral\n"
        (self.root / "prompts" / "v0" / "planning_prompt.md").write_text(base_doc, encoding="utf-8")
        (self.root / "prompts" / "v1" / "planning_prompt.md").write_text(v1_doc, encoding="utf-8")
        (self.root / "prompts" / "v2" / "planning_prompt.md").write_text(v2_doc, encoding="utf-8")

        old_mock = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            cfg = Config(cfg_path)
            lin = Lineage(cfg)
            lin.set_status("v0", "baseline")
            lin.record_run("v0", "full", "v0_r1", {"code_acc": 0.75, "latency_score": 0.60, "compile_ok": 0.98})
            lin.ensure("v1", parent="v0", status="KEEP")
            lin.record_run("v1", "full", "v1_r1", {"code_acc": 0.88, "latency_score": 0.62, "compile_ok": 0.96})
            lin.ensure("v2", parent="v1", status="KEEP")
            lin.record_run("v2", "full", "v2_r1", {"code_acc": 0.865, "latency_score": 0.72, "compile_ok": 0.95})

            # 预置消融评测结果：keep_h1 剥离了 H2 负向干扰，在 code_acc 升至 89.5%（比 v1 和 v2 都高），latency_score 74.5%（大涨 +2.5pp）
            for att in (1, 2, 3):
                d_h1 = cfg.workspace / "runs" / f"codeopt_mrsar_keep_h1__full__r{att}"
                d_h1.mkdir(parents=True, exist_ok=True)
                (d_h1 / "metrics_summary.json").write_text(
                    '{"rates": {"code_acc": 0.895, "code_acc.syntax": 0.95, "code_acc.edge_cases": 0.895, "latency_score": 0.745, "compile_ok": 0.97}}',
                    encoding="utf-8",
                )
                d_h2 = cfg.workspace / "runs" / f"codeopt_mrsar_keep_h2__full__r{att}"
                d_h2.mkdir(parents=True, exist_ok=True)
                (d_h2 / "metrics_summary.json").write_text(
                    '{"rates": {"code_acc": 0.810, "latency_score": 0.610, "compile_ok": 0.94}}',
                    encoding="utf-8",
                )

            for i in range(4):
                lin.add_history({"round": i + 1, "version": f"rev_{i}", "parent": "v2", "decision": "REVERT",
                                 "scope_control": {"budget_before": 0.03, "budget_after": 0.03}})
            lin.add_history({"round": 5, "version": "rev_4", "parent": "v1", "decision": "REVERT",
                             "scope_control": {"budget_before": 0.03, "budget_after": 0.03}})

            state: dict = {}
            res = run_agent_driven_factor_analysis(cfg, lin, state, round_no=6)
            # 确认自动选出消融重组突破版本 codeopt_mrsar_keep_h1，且各项指标相对 v1/v2 均不降反升
            self.assertEqual(res["winning_base_version"], "codeopt_mrsar_keep_h1")
            self.assertTrue(has_completed_factor_analysis(lin, state))

            # 验证若某个候选严重掉点（超出 2.0pp 噪声带），_select_pareto_optimal_winner 绝不选它
            ab_sum = {
                "experiments": [
                    {"version": "v1", "means_pct": {"code_acc": 88.0, "latency_score": 62.0, "compile_ok": 96.0}},
                    {"version": "v2", "means_pct": {"code_acc": 86.5, "latency_score": 72.0, "compile_ok": 95.0}},
                    {"version": "bad_cand", "means_pct": {"code_acc": 82.0, "latency_score": 78.0, "compile_ok": 95.0}},
                ]
            }
            win_v, res_t, _ = _select_pareto_optimal_winner(cfg, ab_sum, ancestor="v0", ridge_a="v1", ridge_b="v2")
            self.assertEqual(win_v, "v2")
            self.assertEqual(res_t, "supermodular_pareto_lock")

            # 2. 模拟进入下一 APO 阶段：新增两座新的 KEEP 冠军 v3 与 v4，并再次出现跨新冠军的 5 连败
            (self.root / "prompts" / "v4").mkdir(parents=True, exist_ok=True)
            (self.root / "prompts" / "v3" / "planning_prompt.md").write_text(v2_doc + "# Sec 4\ns4_v3\n", encoding="utf-8")
            (self.root / "prompts" / "v4" / "planning_prompt.md").write_text(v2_doc + "# Sec 4\ns4_v4\n", encoding="utf-8")
            lin.ensure("v3", parent=lin.champion, status="KEEP")
            lin.record_run("v3", "full", "v3_r1", {"code_acc": 0.92, "latency_score": 0.73, "compile_ok": 0.96})
            lin.add_history({"round": 7, "version": "v3", "parent": lin.champion, "decision": "KEEP"})
            lin.ensure("v4", parent="v3", status="KEEP")
            lin.record_run("v4", "full", "v4_r1", {"code_acc": 0.905, "latency_score": 0.80, "compile_ok": 0.96})
            lin.add_history({"round": 8, "version": "v4", "parent": "v3", "decision": "KEEP"})

            for i in range(4):
                lin.add_history({"round": 9 + i, "version": f"s2_rev_{i}", "parent": "v4", "decision": "REVERT",
                                 "scope_control": {"budget_before": 0.04, "budget_after": 0.04}})
            lin.add_history({"round": 13, "version": "s2_rev_4", "parent": "v3", "decision": "REVERT",
                             "scope_control": {"budget_before": 0.04, "budget_after": 0.04}})

            # 新代际产生 >=2 座新 KEEP 且进入新多脊连败时，允许再次触发因子分析
            self.assertFalse(has_completed_factor_analysis(lin, state))
            st_stage2 = detect_multi_ridge_stall(cfg, lin)
            self.assertTrue(st_stage2["triggered"])
            self.assertIn("v3", st_stage2["pareto_frontier"])
            self.assertIn("v4", st_stage2["pareto_frontier"])
        finally:
            if old_mock is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old_mock


class TestSingleRidgeStall(unittest.TestCase):
    """Single-primary tasks must still trigger causal analysis after prolonged REVERT."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for v in ("v0", "v1"):
            (self.root / "prompts" / v).mkdir(parents=True)
            (self.root / "prompts" / v / "prompt.md").write_text("Let's solve the problem.\n", encoding="utf-8")
        (self.root / "data").mkdir(parents=True)
        (self.root / "data" / "full.txt").write_text("c1\nc2\n", encoding="utf-8")
        import yaml

        apo_yaml = {
            "project": {"name": "test_sr", "workspace": "./workspace", "state": "./state"},
            "target": {"versions_dir": "./prompts", "baseline_version": "v0", "files": ["prompt.md"]},
            "dataset": {"splits": {"full": "./data/full.txt"}},
            "runner": {"type": "command", "command": "true", "output_dir": "./runs/{run_id}"},
            "metrics": [
                {"id": "accuracy", "role": "primary", "evaluator": "e1"},
                {"id": "non_empty", "role": "guardrail", "evaluator": "e2", "veto_below": 0.5},
            ],
            "evaluators": {
                "e1": {"type": "jsonl", "path": "a.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
                "e2": {"type": "jsonl", "path": "b.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
            },
            "scope_control": {"enabled": True, "mr_allow_single_ridge_stall": True},
        }
        (self.root / "apo.yaml").write_text(yaml.safe_dump(apo_yaml), encoding="utf-8")
        self.cfg = Config(self.root / "apo.yaml")
        self.lin = Lineage(self.cfg)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_single_primary_stall_triggers_without_multi_champion(self) -> None:
        self.lin.set_status("v0", "baseline")
        self.lin.record_run("v0", "full", "v0_r1", {"accuracy": 0.74, "non_empty": 1.0})
        self.lin.ensure("v1", parent="v0", status="KEEP")
        self.lin.record_run("v1", "full", "v1_r1", {"accuracy": 0.96, "non_empty": 1.0})
        self.lin.add_history({"round": 1, "version": "v1", "parent": "v0", "decision": "KEEP"})

        # 5 consecutive REVERTs on the same champion + converged budget — classic single-metric pattern.
        for i in range(5):
            self.lin.add_history(
                {
                    "round": i + 2,
                    "version": f"r{i}",
                    "parent": "v1",
                    "decision": "REVERT",
                    "scope_control": {"budget_before": 0.03, "budget_after": 0.03, "transition": "harm-shrink"},
                }
            )
        stall = detect_multi_ridge_stall(self.cfg, self.lin)
        self.assertTrue(stall["single_ridge_mode"])
        self.assertEqual(stall["stall_mode"], "single_ridge")
        self.assertFalse(stall["multi_champion_exists"])
        self.assertEqual(stall["distinct_parents_in_stall"], ["v1"])
        self.assertTrue(stall["triggered"])


class TestPruneTriggers(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "prompts" / "v0").mkdir(parents=True)
        (self.root / "prompts" / "v0" / "prompt.md").write_text("short\n", encoding="utf-8")
        (self.root / "prompts" / "v1").mkdir(parents=True)
        (self.root / "prompts" / "v1" / "prompt.md").write_text(("rule line\n" * 400), encoding="utf-8")
        (self.root / "data").mkdir(parents=True)
        (self.root / "data" / "full.txt").write_text("c1\n", encoding="utf-8")
        import yaml
        from apo_kit.prune import _normalize_prune_mode, should_ceiling_compress, is_prompt_bloated

        self._normalize_prune_mode = _normalize_prune_mode
        self._should_ceiling_compress = should_ceiling_compress
        self._is_prompt_bloated = is_prompt_bloated
        apo_yaml = {
            "project": {"name": "test_prune", "workspace": "./workspace", "state": "./state"},
            "target": {"versions_dir": "./prompts", "baseline_version": "v0", "files": ["prompt.md"]},
            "dataset": {"splits": {"full": "./data/full.txt"}},
            "runner": {"type": "command", "command": "true", "output_dir": "./runs/{run_id}"},
            "metrics": [{"id": "accuracy", "role": "primary", "evaluator": "e1"}],
            "evaluators": {
                "e1": {"type": "jsonl", "path": "a.jsonl", "case_id": "id", "pass": {"expr": "ok", "equals": True}},
            },
            "pruning": {
                "enabled": True,
                "mode": "post_factor_analysis",
                "trigger_bloat_ratio": 8.0,
                "ceiling_bloat_ratio": 3.0,
                "ceiling_min_chars": 500,
                "ceiling_compress_on_perfect": True,
            },
        }
        (self.root / "apo.yaml").write_text(yaml.safe_dump(apo_yaml), encoding="utf-8")
        self.cfg = Config(self.root / "apo.yaml")
        self.lin = Lineage(self.cfg)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_post_factor_analysis_alias(self) -> None:
        self.assertEqual(self._normalize_prune_mode("post_factor_analysis"), "after_factor_analysis")
        from apo_kit.prune import prune_config

        self.assertEqual(prune_config(self.cfg)["mode"], "after_factor_analysis")

    def test_relative_bloat_and_ceiling(self) -> None:
        self.lin.set_status("v0", "baseline")
        self.lin.ensure("v1", parent="v0", status="KEEP")
        self.lin.data["champion"] = "v1"
        bloated, reason = self._is_prompt_bloated(self.cfg, self.lin, "v1")
        self.assertTrue(bloated, reason)
        do_cc, cc_reason = self._should_ceiling_compress(self.cfg, self.lin, {})
        self.assertTrue(do_cc, cc_reason)


if __name__ == "__main__":
    unittest.main()

"""方向三 ASC（edit_lr）：状态特征、步幅校验、事后更新、压缩后基准池锁定及单通纯文本/Patch 解析测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from apo_kit.agent import _enforce_toolless_cursor_agent
from apo_kit.chooser import choose_parent, parent_pool
from apo_kit.config import Config
from apo_kit.lineage import Lineage
from apo_kit.optimizer import _parse_llm_optimizer_output
from apo_kit.scaffold import init_project
from apo_kit.scope_controller import (
    compute_state_features,
    consecutive_reverts_since_keep,
    decide_edit_lr,
    ensure_scope_state,
    update_scope_after_decision,
    validate_scope,
)


class ScopeControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "demo"
        init_project(self.root, template="toy_slogan")
        yaml_path = self.root / "apo.yaml"
        text = yaml_path.read_text(encoding="utf-8")
        text += (
            "\nedit_amplitude:\n"
            "  mode: edit_lr\n"
            "\nscope_control:\n"
            "  enabled: true\n"
            "  mode: edit_lr\n"
            "  enforce: hard\n"
            "  lr_init: 0.60\n"
            "  lr_min: 0.03\n"
            "  lr_max: 0.85\n"
            "  lr_escape_stall: 4\n"
        )
        yaml_path.write_text(text, encoding="utf-8")
        self.cfg = Config(yaml_path)
        self.lin = Lineage(self.cfg)
        self.base = self.cfg.baseline_version

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _set_baseline(self, quality: float) -> None:
        for i in range(1, 4):
            self.lin.record_run(self.base, "full", f"b{i}", {"quality": quality, "no_absolute": 1.0, "generated": 0.95})

    def _analysis_dir(self, clusters: list[dict]) -> Path:
        d = self.root / "analysis_fake"
        d.mkdir(exist_ok=True)
        (d / "clusters.json").write_text(json.dumps({"clusters": clusters}, ensure_ascii=False), encoding="utf-8")
        (d / "fail_set.json").write_text(json.dumps({f"c{i}": ["quality"] for i in range(10)}), encoding="utf-8")
        return d

    def test_initial_decide_edit_lr_uses_lr_init(self) -> None:
        self._set_baseline(0.30)
        d = self._analysis_dir([{"id": "c1", "primary_cases": ["1", "2"]}, {"id": "c2", "primary_cases": ["3"]}])
        state: dict = {}
        sc = ensure_scope_state(self.cfg, state)
        dec = decide_edit_lr(self.cfg, self.lin, self.base, d, sc, seed_key="r1", parent_chars=10000)
        self.assertEqual(dec["kind"], "edit_lr")
        self.assertEqual(dec["budget_frac"], 0.60)
        self.assertEqual(dec["budget_chars"], 6000)

    def test_stage_uses_mean_not_worst_for_dual_primary(self) -> None:
        yaml_path = self.root / "apo.yaml"
        text = yaml_path.read_text(encoding="utf-8")
        text = text.replace(
            "- id: no_absolute\n    title: 无绝对化用语\n    role: guardrail",
            "- id: no_absolute\n    title: 无绝对化用语\n    role: primary",
        )
        yaml_path.write_text(text, encoding="utf-8")
        cfg2 = Config(yaml_path)
        lin2 = Lineage(cfg2)
        for i in range(1, 3):
            lin2.record_run(self.base, "full", f"d{i}", {"quality": 0.90, "no_absolute": 0.10, "generated": 0.95})
        feats = compute_state_features(cfg2, lin2, self.base, None)
        self.assertLess(feats["worst_primary"], 0.5)
        self.assertNotEqual(feats["stage"], "naive")

    def test_validate_scope_edit_lr_hard_cap(self) -> None:
        self._set_baseline(0.80)
        cand_dir = self.cfg.version_dir("cand_over")
        cand_dir.mkdir(parents=True, exist_ok=True)
        base_text = (self.cfg.version_dir(self.base) / "prompt.md").read_text(encoding="utf-8")
        (cand_dir / "prompt.md").write_text(base_text + "\n\n## new\n" + ("- 长规则填充。\n" * 300), encoding="utf-8")
        decision = {"kind": "edit_lr", "budget_frac": 0.05, "budget_chars": 200, "tolerance": 1.15}
        problems, _stats = validate_scope(
            self.cfg, self.base, cand_dir,
            {"slug": "x", "changes": ["m1"]}, decision,
        )
        self.assertTrue(any("超出本刀预算" in p for p in problems))

    def test_update_scope_after_decision_tracks_stall_and_escape_reset(self) -> None:
        self._set_baseline(0.80)
        state: dict = {}
        sc = ensure_scope_state(self.cfg, state)
        sc["edit_lr"]["budget_frac"] = 0.06
        sc["stall"] = 3
        ver = "cand_r4"
        self.lin.ensure(ver, parent=self.base, status="REVERT", candidate={"edit_delta": {"budget_frac": 0.06, "edit_frac": 0.05, "edit_chars": 500}})
        for i in range(1, 4):
            self.lin.record_run(ver, "full", f"c{i}", {"quality": 0.78, "no_absolute": 1.0, "generated": 0.95})
        rec = update_scope_after_decision(self.cfg, self.lin, state, ver, "REVERT")
        self.assertEqual(rec["transition"], "escape-reset")
        self.assertEqual(rec["budget_after"], 0.60)
        self.assertEqual(rec["stall"], 0)

    def test_post_compress_revert_count_and_parent_lock(self) -> None:
        self.lin.ensure("comp_structprune_p50_clean", parent=self.base, status="KEEP")
        self.lin.record_run(
            "comp_structprune_p50_clean",
            "full",
            "comp_r1",
            {"quality": 0.85, "no_absolute": 1.0, "generated": 0.99},
        )
        self.lin.add_history({"round": 1, "decision": "KEEP", "version": "comp_structprune_p50_clean"})
        for i in range(8):
            self.lin.add_history({"round": 2 + i, "decision": "REVERT", "parent": "comp_structprune_p50_clean"})
        self.assertEqual(consecutive_reverts_since_keep(self.lin), 8)
        pool = parent_pool(self.cfg, self.lin, exclude="comp_structprune_p50_clean")
        self.assertIn("comp_structprune_p50_clean", pool)
        pick = choose_parent(self.cfg, self.lin, round_no=10)
        self.assertEqual(pick["parent"], "comp_structprune_p50_clean")
        self.assertEqual(pick["how"], "post_compress_lock")

    def test_compression_keep_enters_pool_even_if_status_lagged(self) -> None:
        ver = "lagged_structprune_p50_clean"
        self.lin.ensure(ver, parent=self.base, status="candidate", candidate={"operator": "prune", "is_prune": True})
        self.lin.record_run(ver, "full", "lag_r1", {"quality": 0.84, "no_absolute": 1.0, "generated": 0.99})
        self.lin.data["champion"] = ver
        self.lin.add_history({
            "round": 9,
            "decision": "KEEP",
            "version": ver,
            "scope_control": {"kind": "system_prompt_compression"},
        })
        pool = parent_pool(self.cfg, self.lin)
        self.assertIn(ver, pool)
        self.assertEqual(self.lin.version(ver).get("status"), "KEEP")

    def test_toolless_cursor_agent_and_patch_parser(self) -> None:
        cmd, sandbox = _enforce_toolless_cursor_agent(
            self.cfg, "cursor-agent -p --force --model gpt-4o --output-format text"
        )
        self.assertIn("--mode ask", cmd)
        self.assertIn('--allowed-tools ""', cmd)
        self.assertNotIn("--force", cmd)
        self.assertIsNotNone(sandbox)

        parent_text = (self.cfg.version_dir(self.base) / "prompt.md").read_text(encoding="utf-8")
        first_line = parent_text.splitlines()[0]
        raw_out = (
            "<<<PATCH prompt.md>>>\n"
            "<<<<<<< SEARCH\n"
            f"{first_line}\n"
            "=======\n"
            f"{first_line}\n- 新增一条通用规则。\n"
            ">>>>>>> REPLACE\n"
            "<<<END>>>\n"
            "<<<CANDIDATE>>>\n"
            '{"slug": "patch_test", "changes": ["add generic rule"]}\n'
            "<<<END>>>\n"
        )
        files, cand, parse_errs = _parse_llm_optimizer_output(
            self.cfg, self.base, raw_out
        )
        self.assertEqual(parse_errs, [])
        self.assertIn("prompt.md", files)
        self.assertIn("- 新增一条通用规则。", files["prompt.md"])
        self.assertEqual(cand.get("slug"), "patch_test")


if __name__ == "__main__":
    unittest.main()

"""edit_lr（编辑距离学习率）控制器：转移函数 + 编辑距离度量 + 宽松上限。"""
import unittest

from apo_kit.scope_controller import compute_edit_delta, edit_lr_transition, scope_config


def _scfg(**over):
    raw = {
        "lr_init": 0.50, "lr_min": 0.03, "lr_max": 0.85, "lr_tolerance": 1.15,
        "lr_expand": 1.25, "lr_shrink": 0.5, "lr_deadband_pp": 1.0,
        "lr_escape_stall": 4, "lr_churn_weight": 2.0, "churn_shrink_ratio": 1.35,
    }
    raw.update(over)
    return scope_config.__wrapped__(raw) if hasattr(scope_config, "__wrapped__") else _manual(raw)


def _manual(raw):
    return {
        "lr_init": raw["lr_init"], "lr_min": raw["lr_min"], "lr_max": raw["lr_max"],
        "lr_expand": raw["lr_expand"], "lr_shrink": raw["lr_shrink"],
        "lr_deadband_pp": raw["lr_deadband_pp"], "lr_escape_stall": raw["lr_escape_stall"],
        "churn_shrink_ratio": raw["churn_shrink_ratio"],
    }


SCFG = _manual({
    "lr_init": 0.50, "lr_min": 0.03, "lr_max": 0.85,
    "lr_expand": 1.25, "lr_shrink": 0.5, "lr_deadband_pp": 1.0,
    "lr_escape_stall": 4, "churn_shrink_ratio": 1.35,
})


def step(budget, **kw):
    kw.setdefault("churn_ratio", 0.3)
    kw.setdefault("guard_drop", 0.0)
    kw.setdefault("reliable", True)
    kw.setdefault("stall_after", 1)
    return edit_lr_transition(SCFG, budget_used=budget, **kw)


class TestTransition(unittest.TestCase):
    def test_early_keep_used_budget_expands(self):
        nxt, direction, trans, esc = step(0.50, d_frac=0.48, net_pp=12.0, decision="KEEP")
        self.assertEqual(nxt, 0.625)
        self.assertEqual(direction, "更大")
        self.assertFalse(esc)

    def test_keep_efficient_small_shrinks_to_scale(self):
        # 预算 50%，只改 10% 就赚到：下一刀收向 15%，后期变小修
        nxt, direction, trans, esc = step(0.50, d_frac=0.10, net_pp=5.0, decision="KEEP")
        self.assertEqual(nxt, 0.15)
        self.assertEqual(direction, "更小")

    def test_harm_halves(self):
        nxt, direction, trans, esc = step(0.50, d_frac=0.45, net_pp=-6.0, decision="REVERT")
        self.assertEqual(nxt, 0.25)
        self.assertEqual(direction, "更小")

    def test_high_churn_shrinks_even_if_mean_positive(self):
        nxt, *_ = step(0.40, d_frac=0.30, net_pp=0.5, churn_ratio=2.0, decision="REVERT")
        self.assertEqual(nxt, 0.20)

    def test_flat_large_shrinks_flat_small_expands(self):
        nxt, *_ = step(0.40, d_frac=0.35, net_pp=0.2, decision="REVERT")
        self.assertEqual(nxt, 0.28)
        nxt2, *_ = step(0.40, d_frac=0.05, net_pp=0.2, decision="REVERT")
        self.assertAlmostEqual(nxt2, 0.52)

    def test_unreliable_r1_does_not_halve(self):
        nxt, _, trans, _ = step(0.50, d_frac=0.45, net_pp=-8.0, decision="REVERT", reliable=False)
        self.assertEqual(nxt, 0.50)
        self.assertEqual(trans, "unreliable-hold")

    def test_escape_reset_after_small_stall(self):
        nxt, direction, trans, esc = step(0.06, d_frac=0.05, net_pp=-2.0, decision="REVERT", stall_after=4)
        self.assertTrue(esc)
        self.assertEqual(nxt, 0.50)
        self.assertIn("大改探针", direction)

    def test_late_sequence_converges_small(self):
        # 模拟后期：连着几刀小改赚钱，预算应收敛到小修量级且不反弹到大改
        budget = 0.50
        for _ in range(3):
            budget, *_ = step(budget, d_frac=budget * 0.3, net_pp=3.0, decision="KEEP")
        self.assertLess(budget, 0.10)

    def test_keep_moderate_edit_shrinks_instead_of_sticking_at_max(self):
        # 预算 60%，实测改了 42%（< 80% 预算）：旧公式 min(0.60, 0.42*1.5=0.63) 会卡在 60% 不降；新公式应至少收窄至 45%
        nxt, direction, trans, esc = step(0.60, d_frac=0.42, net_pp=8.0, decision="KEEP")
        self.assertEqual(nxt, 0.45)
        self.assertEqual(direction, "更小")
        self.assertEqual(trans, "keep-efficient-shrink-to-scale")
        self.assertFalse(esc)

    def test_seesaw_or_bundling_revert_shrinks_instead_of_expanding(self):
        # 一升一降跷跷板（mean_delta 在死区内 net_pp=+0.2，但某主尺跌 -2.5pp）或捆绑 8 个机制 REVERT：必须收窄而非误判为 flat-small-expand 放大
        nxt1, dir1, trans1, _ = step(0.40, d_frac=0.15, net_pp=0.2, decision="REVERT", worst_delta_pp=-2.5)
        self.assertEqual(nxt1, 0.20)
        self.assertTrue(dir1.startswith("更小"))
        self.assertEqual(trans1, "seesaw-or-bundling-shrink")

        nxt2, dir2, trans2, _ = step(0.40, d_frac=0.15, net_pp=0.2, decision="REVERT", n_mechanisms=8)
        self.assertEqual(nxt2, 0.20)
        self.assertTrue(dir2.startswith("更小"))
        self.assertEqual(trans2, "seesaw-or-bundling-shrink")

    def test_non_baseline_escape_resets_to_controlled_probe(self):
        # 已脱离基线的成熟 parent 连败触发 escape-reset 时，重置到 25% 受控中幅探针，避免 60% 全文重写拆毁成熟底座
        nxt, direction, trans, esc = step(
            0.06, d_frac=0.05, net_pp=-2.0, decision="REVERT", stall_after=4, parent_is_baseline=False
        )
        self.assertTrue(esc)
        self.assertEqual(nxt, 0.25)
        self.assertIn("受控中幅探针", direction)


class TestAntiOverfitting(unittest.TestCase):
    def test_clean3_alignment(self):
        from apo_kit.prune import audit_anti_overfitting

        # 开源版核心包不内置任何业务专有词表；任务专属词由调用方按配置注入。
        brands, skus = ("BrandAlpha",), ("SKU-BETA",)
        base = "基础规则：参考图 #0 与 #1，输出 图0 与 图1。\n"
        # 通用行业词 + 图1..图9 + #0/#1 完全合法
        ok_cand = base + "对于通用品类，图1 至 图9 的视觉叙事应与 #0 保持一致。\n"
        res_ok = audit_anti_overfitting(base, base, ok_cand, brands, skus)
        self.assertTrue(res_ok["pass"], res_ok["violations"])

        # 题号 / 簇 hex / 注入的专有词 / 特定 SKU / 个例 #3 或 图8/11 均须拦截
        bad_cand = (
            base
            + "针对样本 701563488 与簇 -003-1943f6ea，BrandAlpha 的 SKU-BETA 在 #3 与 图8/11 中严禁出现。\n"
        )
        res_bad = audit_anti_overfitting(base, base, bad_cand, brands, skus)
        self.assertFalse(res_bad["pass"])
        self.assertTrue(res_bad["new_case_ids"])
        self.assertTrue(res_bad["cluster_hits"])
        self.assertTrue(res_bad["brand_hits"])
        self.assertTrue(res_bad["sku_hits"])
        self.assertTrue(res_bad["new_ref_hashes"])
        self.assertTrue(res_bad["new_fig_nums"])


class TestEditDistance(unittest.TestCase):
    def test_net_zero_rewrite_still_large(self):
        parent = "\n".join(f"line {i} aaaa" for i in range(100))
        cand = "\n".join(f"line {i} bbbb" for i in range(100))
        stats = compute_edit_delta(parent, cand, {"changes": ["x"]})
        self.assertEqual(stats["char_delta"], 0)          # 净字数看不见
        self.assertGreater(stats["edit_frac"], 0.9)       # 编辑距离看得见

    def test_small_fix_small_frac(self):
        parent = "\n".join(f"line {i} aaaa" for i in range(100))
        cand = parent.replace("line 5 aaaa", "line 5 cccc")
        stats = compute_edit_delta(parent, cand, {"changes": ["x"]})
        self.assertLess(stats["edit_frac"], 0.05)
        self.assertGreater(stats["edit_chars"], 0)


class TestR5HardBudgetCap(unittest.TestCase):
    def test_default_tolerance_matches_r5(self):
        class _Cfg:
            def section(self, name):
                return {} if name == "scope_control" else {}

        from apo_kit.scope_controller import scope_config
        scfg = scope_config(_Cfg())
        self.assertAlmostEqual(scfg["lr_tolerance"], 1.15)
        budget_chars = 2000
        cap = int(budget_chars * scfg["lr_tolerance"])
        self.assertEqual(cap, 2300)
        under = 800
        slight_over = 2200
        self.assertLess(under, budget_chars)
        self.assertLess(slight_over, cap)

    def test_named_profile_overrides_top_level(self):
        class _Cfg:
            def section(self, name):
                if name != "scope_control":
                    return {}
                return {
                    "profile": "tight",
                    "lr_init": 0.85,
                    "lr_min": 0.35,
                    "profiles": {
                        "tight": {"lr_init": 0.45, "lr_min": 0.05, "lr_shrink": 0.5},
                    },
                }

        from apo_kit.scope_controller import scope_config
        scfg = scope_config(_Cfg())
        self.assertAlmostEqual(scfg["lr_init"], 0.45)
        self.assertAlmostEqual(scfg["lr_min"], 0.05)
        self.assertAlmostEqual(scfg["lr_shrink"], 0.5)


if __name__ == "__main__":
    unittest.main()

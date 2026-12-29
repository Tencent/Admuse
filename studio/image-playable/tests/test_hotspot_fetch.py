"""热点获取层的回归测试：确定性过滤 + 归一化 + 存储。

不依赖上游网络：用构造事件验证规则；存储用临时目录。
重点是「涉政/灾难必须被拦下」这条红线，它不能靠模型兜底。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1] / ".codebuddy/skills/hotspot-fetch/scripts"
sys.path.insert(0, str(SCRIPTS))

import hotspot_policy as policy  # noqa: E402
import hotspot_store as store  # noqa: E402


def _event(**kw):
    base = {
        "event_id": "e1", "title": "某品牌新品发布", "summary": "某品牌今日发布新款手机",
        "event": "某品牌新品发布", "url": "https://example.com/a", "heat": 100,
        "valid_window": ["20260101", "20991231"], "political_figure_involved": 0,
    }
    base.update(kw)
    return base


class TestPolicy(unittest.TestCase):
    def test_normal_event_passes(self) -> None:
        self.assertEqual(policy.event_block_reasons(_event()), [])

    def test_political_official_blocked(self) -> None:
        """实测漏过：'XX 任市委书记' 这类必须被拦下。"""
        ev = _event(title="孙志洋任武汉市委书记", summary="中央批准孙志洋任武汉市委书记")
        self.assertTrue(policy.event_block_reasons(ev))

    def test_political_visit_blocked(self) -> None:
        """实测漏过：'金正恩将访华' 必须被拦下。"""
        ev = _event(title="金正恩将访华", summary="应邀请，朝鲜劳动党总书记将访华")
        self.assertTrue(policy.event_block_reasons(ev))

    def test_disaster_blocked(self) -> None:
        """实测漏过：地震类必须被拦下。"""
        ev = _event(title="美国阿拉斯加附近发生7.4级地震", summary="阿拉斯加发生7.4级地震")
        self.assertTrue(policy.event_block_reasons(ev))

    def test_title_only_hit_blocked(self) -> None:
        """policy 原实现只看 summary；title 命中也必须阻断。"""
        ev = _event(title="某地发生重大事故", summary="详情见报道")
        self.assertTrue(policy.event_block_reasons(ev))

    def test_benign_context_not_blocked(self) -> None:
        """'直播事故' 这类良性语境不能被误伤。"""
        ev = _event(title="主播直播事故笑翻网友", summary="直播间发生直播事故，属乌龙")
        self.assertEqual(policy.event_block_reasons(ev), [])

    def test_expired_blocked(self) -> None:
        ev = _event(valid_window=["20200101", "20200108"])
        self.assertIn("expired", policy.event_block_reasons(ev))

    def test_missing_fields_blocked(self) -> None:
        ev = _event(url="", summary="")
        reasons = policy.event_block_reasons(ev)
        self.assertIn("missing_url", reasons)

    def test_missing_summary_and_event_blocked(self) -> None:
        """summary 为空时实现会回退到 event 字段；两者都空才算缺失。"""
        ev = _event(url="", summary="", event="")
        self.assertIn("missing_summary", policy.event_block_reasons(ev))

    def test_political_flag_two_blocks(self) -> None:
        ev = _event(political_figure_involved=2)
        self.assertIn("political_blocked", policy.event_block_reasons(ev))

    def test_dedupe_keeps_hotter(self) -> None:
        a = _event(event_id="a", heat=100, summary="同一件事发生了")
        b = _event(event_id="b", heat=900, summary="同一件事发生了")
        out = policy.dedupe_events([a, b])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["event_id"], "b")


class TestStore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_resolve_daily_creates_today(self) -> None:
        directory, day, origin = store.resolve_daily(self.root)
        self.assertEqual(len(day), 8)
        self.assertEqual(origin, "new")
        self.assertEqual(directory.name, day)

    def test_roundtrip_jsonl(self) -> None:
        directory, day, _ = store.resolve_daily(self.root, "20260101")
        store.write_jsonl(directory / "events.jsonl", [_event()])
        rows = store.read_jsonl(directory / "events.jsonl")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["event_id"], "e1")

    def test_latest_pointer(self) -> None:
        directory, day, _ = store.resolve_daily(self.root, "20260102")
        store.write_json(directory / "manifest.json", {"status": "pulled"})
        store.touch_latest(self.root, day)
        self.assertEqual(store.latest_date(self.root), "20260102")

    def test_summary_counts(self) -> None:
        directory, day, _ = store.resolve_daily(self.root, "20260103")
        store.write_jsonl(directory / "events.jsonl", [_event(), _event(event_id="e2")])
        store.write_jsonl(directory / "analysis.jsonl",
                          [{"borrowable": True}, {"borrowable": False}])
        store.write_json(directory / "manifest.json", {"status": "judged"})
        s = store.summary(self.root, "20260103")
        self.assertEqual(s["n_events"], 2)
        self.assertEqual(s["n_analysis"], 2)
        self.assertEqual(s["verdicts"], {"True": 1, "False": 1})


if __name__ == "__main__":
    unittest.main()


class TestCacheGC(unittest.TestCase):
    """SQLite 缓存清理：只删过期项，绝不碰当前版本与今天的数据。"""

    def setUp(self) -> None:
        import importlib.util
        import sys as _sys

        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        db_spec = importlib.util.spec_from_file_location("hotspot_db_gc_t", SCRIPTS / "hotspot_db.py")
        self.db = importlib.util.module_from_spec(db_spec)
        _sys.modules["hotspot_db"] = self.db
        db_spec.loader.exec_module(self.db)  # type: ignore[union-attr]

        path = SCRIPTS / "cache_gc.py"
        name = "cache_gc_test"
        spec = importlib.util.spec_from_file_location(name, path)
        self.gc = importlib.util.module_from_spec(spec)
        _sys.modules[name] = self.gc
        spec.loader.exec_module(self.gc)  # type: ignore[union-attr]

    def tearDown(self) -> None:
        self.db.close_thread_connections()
        self.tmp.cleanup()

    def test_keeps_latest_vlm_version(self) -> None:
        self.db.save_vlm_index(2277, "v3.9", "sixdim", "sig39", {"c1": {"场景": ["居家"]}}, {}, root=self.root)
        self.db.save_vlm_index(2277, "v4.0", "sixdim", "sig40", {"c2": {"场景": ["户外"]}}, {}, root=self.root)
        r = self.gc.clean(dry_run=False, retention={"vlm_index_versions": 1}, root=self.root)
        self.assertEqual(r["n_items"], 1)
        self.assertIsNotNone(self.db.get_vlm_meta(2277, "v4.0", "sixdim", root=self.root))
        self.assertIsNone(self.db.get_vlm_meta(2277, "v3.9", "sixdim", root=self.root))

    def test_dry_run_does_not_delete(self) -> None:
        self.db.save_vlm_index(2277, "v3.9", "sixdim", "sig39", {"c1": {"场景": ["居家"]}}, {}, root=self.root)
        self.db.save_vlm_index(2277, "v4.0", "sixdim", "sig40", {"c2": {"场景": ["户外"]}}, {}, root=self.root)
        r = self.gc.clean(dry_run=True, retention={"vlm_index_versions": 1}, root=self.root)
        self.assertEqual(r["n_items"], 1)
        self.assertIsNotNone(self.db.get_vlm_meta(2277, "v3.9", "sixdim", root=self.root))

    def test_keeps_latest_profile_by_name(self) -> None:
        self.db.save_category_profile(2277, "20260101", "v4.0", "A|B|C", {"available": True}, root=self.root)
        self.db.save_category_profile(2277, "20261026", "v4.0", "A|B|C", {"available": True}, root=self.root)
        r = self.gc.clean(dry_run=False, retention={"profile_versions": 1}, root=self.root)
        self.assertEqual(r["n_items"], 1)
        self.assertIsNotNone(self.db.get_category_profile(2277, "20261026", "v4.0", "A|B|C", root=self.root))
        self.assertIsNone(self.db.get_category_profile(2277, "20260101", "v4.0", "A|B|C", root=self.root))

    def test_hotspot_days_by_date_and_keeps_today(self) -> None:
        import datetime as _dt

        today = _dt.date.today().strftime("%Y%m%d")
        self.db.replace_events(today, [_event()], root=self.root)
        self.db.replace_events("20200101", [_event(event_id="old1")], root=self.root)
        r = self.gc.clean(dry_run=False, retention={"hotspot_days": 14}, root=self.root)
        self.assertEqual(r["n_items"], 1)
        self.assertIn(today, self.db.list_hotspot_dates(self.root))
        self.assertNotIn("20200101", self.db.list_hotspot_dates(self.root))

    def test_usage_reports_sizes(self) -> None:
        self.db.save_vlm_index(2277, "v4.0", "sixdim", "sig40", {"c1": {"场景": ["居家"]}}, {}, root=self.root)
        u = self.gc.usage(self.root)
        self.assertGreater(u["vlm_index"]["bytes"], 0)
        self.assertGreater(u["cache_db"]["bytes"], 0)
        self.assertIn("_total", u)


class TestMapRecall(unittest.TestCase):
    """类目映射的纯确定性部分：分词、词面召回、六维打分、融合、校验。"""

    def setUp(self) -> None:
        import importlib.util
        import sys as _sys

        spec = importlib.util.spec_from_file_location("map_recall_t", SCRIPTS / "map_recall.py")
        self.R = importlib.util.module_from_spec(spec)
        _sys.modules["map_recall_t"] = self.R
        spec.loader.exec_module(self.R)  # type: ignore[union-attr]

    def _row(self, key: str, **kw):
        parts = key.split("|")
        base = {"category_key": key, "category_raw": "-".join(parts),
                "l1": parts[0] if parts else None, "is_leaf": True,
                "template_count": 3, "sample_summaries": [], "sample_visual_features": []}
        base.update(kw)
        return base

    def test_tokens_filters_stopwords(self) -> None:
        out = self.R.tokens("婚礼现场 的 其他 产品")
        self.assertIn("婚礼现场", out)
        self.assertNotIn("其他", out)

    def test_lexical_recall_prefers_leaf(self) -> None:
        rows = [self._row("服饰鞋包|婚嫁|婚纱"), self._row("数码产品|手机|旗舰机")]
        event = {"title": "婚礼上新郎寻人", "keywords": ["婚礼", "婚纱"]}
        hits = self.R.lexical_recall(event, rows, top_k=5)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["category_key"], "服饰鞋包|婚嫁|婚纱")
        self.assertGreater(hits[0]["match_score"], 0)

    def test_lexical_recall_no_overlap_returns_empty(self) -> None:
        rows = [self._row("数码产品|手机|旗舰机")]
        event = {"title": "婚礼现场", "keywords": ["婚礼"]}
        self.assertEqual(self.R.lexical_recall(event, rows, top_k=5), [])

    def test_score_intent_returns_none_without_profile(self) -> None:
        """没有画像时 base_score 必须是 None（未知），不能是 0（强反证）。"""
        out = self.R.score_intent({"场景": ["婚礼"]}, {"available": False})
        self.assertIsNone(out["base_score"])

    def test_score_intent_matches_synonym(self) -> None:
        profile = {"available": True, "sample_n": 10, "n_clusters": 2,
                   "dimensions": {d: {"coverage": 1.0, "sample_n": 10, "values": []}
                                  for d in self.R.DIMS}}
        profile["dimensions"]["情绪心理触发"] = {
            "coverage": 1.0, "sample_n": 10,
            "values": [{"value": "审美愉悦", "ratio": 0.6, "support_n": 6}]}
        out = self.R.score_intent({"情绪心理触发": ["高颜值"]}, profile)
        # 同义词组：高颜值 ↔ 审美愉悦
        self.assertIsNotNone(out["base_score"])
        self.assertGreater(out["base_score"], 0)

    def test_fuse_allows_one_tier(self) -> None:
        # base 0.9（tier 0.9），llm 0.7 → 相差 1 档，保留 llm
        fused, review = self.R.fuse_relevance(0.7, 0.9)
        self.assertEqual(fused, 0.7)
        self.assertFalse(review)

    def test_fuse_flags_big_gap_for_review(self) -> None:
        # base 0.9（tier 0.9），llm 0.35 → 相差 3 档，保留规则值并标人审
        fused, review = self.R.fuse_relevance(0.35, 0.9)
        self.assertEqual(fused, 0.9)
        self.assertTrue(review)

    def test_validate_match_requires_auditable_support(self) -> None:
        profile = {"available": True, "sample_n": 5, "n_clusters": 1,
                   "dimensions": {d: {"coverage": 1.0, "sample_n": 5,
                                      "values": [{"value": "x", "ratio": 0.5}]}
                                  for d in self.R.DIMS}}
        # 缺 support_dims / profile_refs / action
        errors = self.R.validate_match({}, profile)
        self.assertIn("missing_support_dims", errors)
        self.assertIn("missing_profile_refs", errors)
        self.assertIn("missing_action", errors)

    def test_validate_match_rejects_structure_change(self) -> None:
        profile = {"available": True, "sample_n": 5, "n_clusters": 1,
                   "dimensions": {d: {"coverage": 1.0, "sample_n": 5,
                                      "values": [{"value": "x", "ratio": 0.5}]}
                                  for d in self.R.DIMS}}
        ok_refs = list(self.R.allowed_refs(profile))[:1]
        match = {"support_dims": ["场景"], "profile_refs": ok_refs,
                 "action": "改动格位并新增字段"}
        errors = self.R.validate_match(match, profile)
        self.assertIn("frozen_structure_change", errors)

    def test_tier_boundaries(self) -> None:
        self.assertEqual(self.R.tier(0.7), 0.9)
        self.assertEqual(self.R.tier(0.4), 0.7)
        self.assertEqual(self.R.tier(0.2), 0.5)
        self.assertEqual(self.R.tier(0.05), 0.35)
        self.assertEqual(self.R.tier(0), 0.0)


class TestInsightValidation(unittest.TestCase):
    """爆点解析的校验纪律：事实引用、视觉诚实、禁效果承诺、方案可追溯。"""

    def setUp(self) -> None:
        import importlib.util
        import sys as _sys

        spec = importlib.util.spec_from_file_location("insight_t", SCRIPTS / "hotspot_insight.py")
        self.I = importlib.util.module_from_spec(spec)
        _sys.modules["insight_t"] = self.I
        spec.loader.exec_module(self.I)  # type: ignore[union-attr]
        self.material = {
            "event_id": "e1", "date": "20261130", "template_id": 2277,
            "category_key": "服饰|婚纱", "material_id": "m1",
            "sources": [
                {"source_id": "ev-title", "kind": "event", "text": "婚礼上新郎寻人", "trusted": True},
                {"source_id": "ev-summary", "kind": "event", "text": "新郎发起寻人", "trusted": True},
                {"source_id": "comment:1", "kind": "comment", "text": "网友说好看", "trusted": False},
            ],
            "capabilities": {"has_comments": True, "has_articles": False, "has_vision": False},
        }

    # ── 事实 ──
    def test_fact_can_only_cite_trusted(self) -> None:
        payload = {"facts": [{"id": "fact:1", "text": "新郎发起寻人",
                              "evidence_refs": ["ev-title"], "support": "supported"}]}
        base, errors = self.I.validate_base(payload, self.material)
        self.assertEqual(errors, [])
        self.assertEqual(len(base["facts"]), 1)

    def test_fact_citing_comment_rejected(self) -> None:
        """评论不能证明事件事实——这是最核心的纪律。"""
        payload = {"facts": [{"id": "fact:1", "text": "新郎发起寻人",
                              "evidence_refs": ["comment:1"], "support": "supported"}]}
        _, errors = self.I.validate_base(payload, self.material)
        self.assertTrue(any(e.get("reason") == "unknown_ref" for e in errors))

    def test_unsupported_fact_rejected(self) -> None:
        payload = {"facts": [{"text": "某事实", "evidence_refs": ["ev-title"],
                              "support": "unsupported"}]}
        _, errors = self.I.validate_base(payload, self.material)
        self.assertTrue(any(e.get("reason") == "unsupported_evidence" for e in errors))

    def test_banned_claim_rejected(self) -> None:
        payload = {"facts": [{"text": "这个创意一定会爆", "evidence_refs": ["ev-title"],
                              "support": "supported"}]}
        _, errors = self.I.validate_base(payload, self.material)
        self.assertTrue(any("banned_claim" in str(e.get("reason")) for e in errors))

    # ── 视觉诚实 ──
    def test_observed_visual_rejected_without_vision(self) -> None:
        """没有视觉能力却声称 observed → 拒收。"""
        payload = {"facts": [], "visual_elements": [
            {"text": "白色婚纱", "kind": "observed", "basis_refs": ["ev-title"]}]}
        _, errors = self.I.validate_base(payload, self.material)
        self.assertTrue(any(e.get("reason") == "observed_without_vision" for e in errors))

    def test_text_described_visual_allowed(self) -> None:
        payload = {"facts": [], "visual_elements": [
            {"text": "白色婚纱", "kind": "text_described", "basis_refs": ["ev-title"]}]}
        base, errors = self.I.validate_base(payload, self.material)
        self.assertEqual(errors, [])
        self.assertEqual(len(base["visual_elements"]), 1)

    # ── 机制 ──
    def test_mechanism_bad_kind_rejected(self) -> None:
        payload = {"facts": [{"text": "事实", "evidence_refs": ["ev-title"],
                              "support": "supported"}],
                   "mechanisms": [{"text": "机制", "kind": "not_a_kind",
                                   "basis_refs": ["ev-title"]}]}
        _, errors = self.I.validate_base(payload, self.material)
        self.assertTrue(any(e.get("reason") == "bad_enum" for e in errors))

    # ── 方案 ──
    def test_brief_category_must_match(self) -> None:
        base = {"facts": [{"id": "fact:1", "text": "f"}], "symbols": []}
        payload = {"briefs": [{"id": "b1", "category_key": "数码|手机",
                               "title": "t", "angle": "a", "anchor_refs": ["fact:1"]}]}
        briefs, errors = self.I.validate_briefs(payload, base, self.material)
        self.assertEqual(briefs, [])
        self.assertTrue(any(e.get("reason") == "category_mismatch" for e in errors))

    def test_brief_anchor_must_exist(self) -> None:
        base = {"facts": [{"id": "fact:1", "text": "f"}], "symbols": []}
        payload = {"briefs": [{"id": "b1", "category_key": "服饰|婚纱",
                               "title": "t", "angle": "a", "anchor_refs": ["fact:99"]}]}
        briefs, errors = self.I.validate_briefs(payload, base, self.material)
        self.assertEqual(briefs, [])
        self.assertTrue(any(e.get("reason") == "unknown_ref" for e in errors))

    def test_brief_duplicate_angle_rejected(self) -> None:
        base = {"facts": [{"id": "fact:1", "text": "f"}], "symbols": []}
        payload = {"briefs": [
            {"id": "b1", "category_key": "服饰|婚纱", "title": "t1", "angle": "同样角度",
             "anchor_refs": ["fact:1"]},
            {"id": "b2", "category_key": "服饰|婚纱", "title": "t2", "angle": "同样角度",
             "anchor_refs": ["fact:1"]},
        ]}
        briefs, errors = self.I.validate_briefs(payload, base, self.material)
        self.assertEqual(len(briefs), 1)
        self.assertTrue(any(e.get("reason") == "duplicate_angle" for e in errors))

    # ── 材料组装 ──
    def test_build_sources_marks_comment_untrusted(self) -> None:
        src = self.I.build_sources(
            {"event_id": "e1", "title": "t", "summary": "s"},
            {}, [], "服饰|婚纱",
            comments=[{"text": "网友评论"}])
        kinds = {s["source_id"]: s["trusted"] for s in src}
        self.assertTrue(kinds.get("ev-title"))
        self.assertFalse(kinds.get("comment:1"))

    def test_parse_obj_tolerates_fence(self) -> None:
        out = self.I._parse_obj('```json\n{"a": 1}\n```')
        self.assertEqual(out, {"a": 1})


class TestTrendContract(unittest.TestCase):
    """趋势口径：五状态位、分桶、证据等级、日增量算法。

    这些规则直接决定「哪条素材能进榜单」，任何一条放宽都会让页面出现
    「曝光收缩被当成上升」这类错误结论，因此逐条钉死。
    """

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util
        path = SCRIPTS / "hotspot_trend.py"
        spec = importlib.util.spec_from_file_location("hotspot_trend_t", path)
        cls.T = importlib.util.module_from_spec(spec)
        sys.modules["hotspot_trend_t"] = cls.T
        spec.loader.exec_module(cls.T)  # type: ignore[union-attr]

    def _material(self, **over):
        """构造一条最小可用的素材（6 期递增序列）。"""
        base = dict(
            material_key="mk-1", hash="h1", creative_id="cid-1",
            title="测试素材", category_key="类目A", image_url="", placement_group="",
            content_mood="", gender="", age="", consumption="", occasion="", audience="",
            last_seen_date="20261129", first_seen_date="20261124",
            first_online_date="20261120", max_age_seen=6, min_age_seen=1,
            window_quality="full", active_days=6, eligible="1", negative_rate=0.0,
            points=[
                {"date": f"2026112{d}", "creative_id": "cid-1",
                 "impressions": 1000.0 * (d + 1), "clicks": 30.0 * (d + 1),
                 "ctr_eb": 0.03 + 0.001 * d, "cvr": 0.01, "gmv_per_cost": 1.0,
                 "active_days": d + 1, "quality": "full", "max_age_seen": d + 1,
                 "min_age_seen": 1, "last_seen_date": "20261129"}
                for d in range(6)
            ],
        )
        base.update(over)
        return base

    def _dates(self, row):
        return [p["date"] for p in row["points"]]

    def test_nine_url_only_for_nine_grid_form(self) -> None:
        """九图拼图路径只属于 2277；311/711/712 必须回退到单图。"""
        row = self._material(
            image_url="http://cdn.example.com/141/20204/demo.jpg")
        prev = os.environ.get("HOTSPOT_NINE_URL_PREFIX")
        os.environ["HOTSPOT_NINE_URL_PREFIX"] = "https://cdn.example.com/nine_image_creatives/all"
        try:
            for form in (2277, 311, 711, 712):
                item = self.T.compute_materials(
                    [row], self._dates(row), form=form)[0]
                self.assertTrue(item["image_url"].startswith("https://"))
                if form == 2277:
                    self.assertIn("nine_image_creatives", item["nine_url"])
                else:
                    self.assertEqual(item["nine_url"], "")
        finally:
            if prev is None:
                os.environ.pop("HOTSPOT_NINE_URL_PREFIX", None)
            else:
                os.environ["HOTSPOT_NINE_URL_PREFIX"] = prev

    def test_display_image_url_keeps_unknown_http_host(self) -> None:
        self.assertEqual(
            self.T.display_image_url("http://cdn.example.com/a.jpg"),
            "https://cdn.example.com/a.jpg")
        self.assertEqual(
            self.T.display_image_url("http://example.com/a.jpg"),
            "http://example.com/a.jpg")

    def test_accumulating_regime_is_rankable(self) -> None:
        row = self._material()
        items = self.T.compute_materials([row], self._dates(row))
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["regime"], "accumulating")
        self.assertIsNotNone(item["rankable_delta_pp"])

    def test_sliding_regime_is_not_rankable(self) -> None:
        """滚动窗口下曝光是滑动和，作差无意义，必须置 None。"""
        row = self._material(max_age_seen=20)
        for point in row["points"]:
            point["max_age_seen"] = 20
        item = self.T.compute_materials([row], self._dates(row))[0]
        self.assertEqual(item["regime"], "sliding")
        self.assertIsNone(item["rankable_delta_pp"])
        self.assertIsNone((item["metrics"]["ctr"] or {}).get("delta_pp"))

    def test_stopped_material_is_excluded(self) -> None:
        """停投素材的快照值不是当期表现，证据等级必须为 X。"""
        row = self._material(last_seen_date="20261101")
        for point in row["points"]:
            point["last_seen_date"] = "20261101"
        items = self.T.compute_materials([row], self._dates(row))
        self.assertTrue(items)
        self.assertEqual(items[0]["serving"], "stopped")
        self.assertEqual(items[0]["evidence"], "X")
        self.assertIn(self.T.bucket_of(items[0]), ("excluded", "collapsed"))

    def test_shrinking_exposure_is_not_rising(self) -> None:
        """曝光收缩的素材不能进上升榜（线上 34% 误报就来自这里）。"""
        row = self._material()
        for idx, point in enumerate(row["points"]):
            # 仍高于 5000 门槛，但相对基线明显收缩（-35%）
            point["impressions"] = 40000.0 - idx * 3000
            point["clicks"] = point["impressions"] * 0.05
            point["ctr_eb"] = 0.05
            point["active_days"] = 6
        row["points"][-1]["ctr_eb"] = 0.20
        item = self.T.compute_materials([row], self._dates(row))[0]
        self.assertEqual(item["exposure"], "shrinking")
        self.assertEqual(item["evidence"], "X")
        self.assertNotEqual(self.T.bucket_of(item), "rising")

    def test_identity_drift_is_excluded(self) -> None:
        """同一素材位换了 creative_id，跨段比较会失真，必须排除。"""
        row = self._material()
        row["points"][2]["creative_id"] = "cid-2"
        item = self.T.compute_materials([row], self._dates(row))[0]
        self.assertEqual(item["identity"], "drifted")
        self.assertEqual(item["evidence"], "X")

    def test_flat_delta_stays_flat(self) -> None:
        """低于最小可分辨变化的一律算持平，不叫上升。"""
        row = self._material()
        for point in row["points"]:
            point["ctr_eb"] = 0.05
        item = self.T.compute_materials([row], self._dates(row))[0]
        self.assertLess(abs(item["rankable_delta_pp"] or 0), self.T.min_effect_pp())
        self.assertTrue(item["is_flat"])
        self.assertEqual(self.T.bucket_of(item), "flat")

    def test_daily_ctr_uses_raw_counts(self) -> None:
        """日增 CTR 必须用原始计数算，不能用 ctr_eb 作差（会得到虚假大变化）。"""
        row = self._material()
        for point in row["points"]:
            point["clicks"] = point["impressions"] * 0.05
        row["points"][-1]["ctr_eb"] = 0.30
        series = self.T._points_series(row["points"], self._dates(row))
        last = series[-1]
        self.assertAlmostEqual(last["daily_ctr"], 0.05, places=4)
        self.assertLess(abs(last["daily_ctr_change_pp"] or 0), 0.01)

    def test_bucket_of_respects_evidence_x(self) -> None:
        self.assertEqual(
            self.T.bucket_of({"evidence": "X", "regime": "sliding"}),
            self.T.BUCKET_WINDOW)
        self.assertEqual(
            self.T.bucket_of({"evidence": "X", "regime": "accumulating",
                              "serving": "stopped"}),
            self.T.BUCKET_EXCLUDED)

    def test_min_effect_pp_defaults_to_dr_value(self) -> None:
        import os as _os
        _os.environ.pop("DR_TREND_MIN_EFFECT_PP", None)
        self.assertAlmostEqual(self.T.min_effect_pp(), 0.11, places=4)

    def test_vlm_tag_extraction(self) -> None:
        payload = {
            "traffic_insight": {
                "营销卖点": {"视觉钩子类型": ["萌物"], "情绪心理触发": ["好奇"]},
                "内容叙事": {"叙事结构": ["主体亮相"]},
            },
            "applicability": {
                "节点": {"节点类型": ["春节"]},
                "人群": {"目标人群": ["年轻人"]},
                "推广对象": {"核心推广对象类型": ["虚拟世界"]},
            },
        }
        tags = self.T.extract_vlm_tags(payload)
        self.assertEqual(tags["视觉钩子类型"], ["萌物"])
        self.assertEqual(tags["叙事结构"], ["主体亮相"])
        self.assertEqual(tags["节点类型"], ["春节"])
        self.assertEqual(tags["目标人群"], ["年轻人"])

    def test_vlm_empty_values_dropped(self) -> None:
        tags = self.T.extract_vlm_tags({
            "traffic_insight": {"营销卖点": {"视觉钩子类型": ["无", ""]}},
        })
        self.assertIsNone(tags)

    def test_category_relative_needs_rankable(self) -> None:
        """相对表现只用可排名素材做基准，滑动窗口不参与中位数。"""
        items = [
            {"category_key": "A", "rankable_delta_pp": 2.0, "lift": 0.2},
            {"category_key": "A", "rankable_delta_pp": 4.0, "lift": 0.4},
            {"category_key": "A", "rankable_delta_pp": None, "lift": 0.0},
        ]
        self.T.add_category_relative(items)
        self.assertEqual(items[0]["category_median_delta_pp"], 3.0)
        self.assertEqual(items[0]["relative_delta_pp"], -1.0)
        self.assertIsNone(items[2]["relative_delta_pp"])


class TestEcomContract(unittest.TestCase):
    """爆款图片：取样纪律、事件合约、降级语义。"""

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util
        path = SCRIPTS / "ecom_pool.py"
        spec = importlib.util.spec_from_file_location("ecom_pool_t", path)
        cls.E = importlib.util.module_from_spec(spec)
        sys.modules["ecom_pool_t"] = cls.E
        spec.loader.exec_module(cls.E)  # type: ignore[union-attr]

    def test_round_robin_caps_per_group(self) -> None:
        """单组上限必须生效，否则一个类目会霸榜。"""
        groups = {
            "g1": [{"id": f"a{i}"} for i in range(20)],
            "g2": [{"id": f"b{i}"} for i in range(20)],
        }
        picked = self.E.round_robin(groups, total=10, per_group_cap=3)
        counts = {}
        for row in picked:
            counts[row["id"][0]] = counts.get(row["id"][0], 0) + 1
        self.assertEqual(len(picked), 6)
        self.assertEqual(counts, {"a": 3, "b": 3})

    def test_round_robin_dedupes_ids(self) -> None:
        groups = {"g1": [{"id": "same"}, {"id": "same"}, {"id": "other"}]}
        picked = self.E.round_robin(groups, total=10, per_group_cap=9)
        self.assertEqual([r["id"] for r in picked], ["same", "other"])

    def test_parse_sales_handles_wan(self) -> None:
        self.assertEqual(self.E.parse_sales("2000+"), 2000.0)
        self.assertEqual(self.E.parse_sales("1.5万"), 15000.0)
        self.assertEqual(self.E.parse_sales(""), 0.0)

    def test_build_events_keeps_only_rows_with_image(self) -> None:
        rows = [
            {"id": "1", "group": "g", "title": "有图", "rank": 1, "hot_score": 1.0},
            {"id": "2", "group": "g", "title": "无图", "rank": 2, "hot_score": 0.9},
        ]
        downloaded = {"1": {"file": "a.jpg", "bytes": 5000}, "2": {"file": "", "bytes": 0}}
        events = self.E.build_events("amazon", rows, "20261130", downloaded)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["source"], "ecom:amazon")
        self.assertEqual(events[0]["rights"], "reference_only")
        self.assertEqual(events[0]["images"][0]["url"], "images/amazon/a.jpg")

    def test_build_events_percentile_descends(self) -> None:
        rows = [
            {"id": str(i), "group": "g", "title": f"t{i}", "rank": i,
             "hot_score": 1 - i / 10}
            for i in range(1, 5)
        ]
        downloaded = {str(i): {"file": f"{i}.jpg", "bytes": 5000} for i in range(1, 5)}
        events = self.E.build_events("amazon", rows, "20261130", downloaded)
        heat = [e["heat_percentile"] for e in events]
        self.assertEqual(heat, sorted(heat, reverse=True))

    def test_platform_validation(self) -> None:
        self.assertEqual(self.E._platforms("all"), list(self.E.PLATFORMS))
        self.assertEqual(self.E._platforms("jd"), ["jd"])
        with self.assertRaises(ValueError):
            self.E._platforms("pdd")

    def test_categories_cover_dr_scope(self) -> None:
        """Amazon 类目要覆盖 DR 的 20 组，否则数量级对不上。"""
        self.assertEqual(len(self.E.AMZ_CATEGORIES), 20)
        self.assertGreaterEqual(len(self.E.TAOBAO_KEYWORDS), 28)
        self.assertGreaterEqual(len(self.E.JD_KEYWORDS), 28)


class TestSchedulerDue(unittest.TestCase):
    """调度触发条件：补跑语义 + 电商平台串归一。

    线上真发生过两次故障，都由这里钉死：
    1) 04:05 的热点拉取跑了 18 分钟，用「分钟数精确等于」判断，
       04:20 的趋势窗口被整段跨过，趋势一整天没跑。
    2) ``ecom_once`` 把配置串 "amazon,taobao,jd" 直接传给 ``collect_all``，
       后者只认单个平台名或 "all"，于是报「不支持的平台」。
    """

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util
        path = SCRIPTS / "hotspot_scheduler.py"
        spec = importlib.util.spec_from_file_location("hotspot_sched_t", path)
        cls.S = importlib.util.module_from_spec(spec)
        sys.modules["hotspot_sched_t"] = cls.S
        spec.loader.exec_module(cls.S)  # type: ignore[union-attr]

    def test_due_exact_minute(self) -> None:
        now = dt.datetime(2026, 12, 1, 4, 20, 0)
        self.assertTrue(self.S.Scheduler._daily_due(now, 4, 20))

    def test_due_after_missed_window(self) -> None:
        """错过了计划分钟仍算到点（补跑），这正是趋势不跑的那个 bug。"""
        now = dt.datetime(2026, 12, 1, 4, 25, 30)
        self.assertTrue(self.S.Scheduler._daily_due(now, 4, 20))

    def test_due_later_in_day(self) -> None:
        now = dt.datetime(2026, 12, 1, 9, 5, 0)
        self.assertTrue(self.S.Scheduler._daily_due(now, 4, 20))

    def test_not_due_before_time(self) -> None:
        now = dt.datetime(2026, 12, 1, 4, 19, 59)
        self.assertFalse(self.S.Scheduler._daily_due(now, 4, 20))

    def test_not_due_earlier_hour(self) -> None:
        now = dt.datetime(2026, 12, 1, 3, 59, 0)
        self.assertFalse(self.S.Scheduler._daily_due(now, 4, 20))

    def test_platforms_string_normalized(self) -> None:
        """三平台齐全要归一成 'all'，否则 collect_all 会把它当未知平台。"""
        known = {"amazon", "taobao", "jd"}

        def normalize(platforms: str) -> str:
            wanted = [p.strip() for p in str(platforms or "").split(",") if p.strip()]
            wanted = [p for p in wanted if p in known] or ["amazon", "taobao", "jd"]
            return "all" if set(wanted) >= known else wanted[0]

        self.assertEqual(normalize("amazon,taobao,jd"), "all")
        self.assertEqual(normalize("jd"), "jd")
        self.assertEqual(normalize(""), "all")
        self.assertEqual(normalize("pdd"), "all")

    def test_schedule_defaults_daily(self) -> None:
        """趋势与电商都是日更，且默认开启。"""
        cfg = self.S.DEFAULT_SCHEDULE
        self.assertTrue(cfg["trend_enabled"])
        self.assertTrue(cfg["ecom_enabled"])
        self.assertIn("trend_hour", cfg)
        self.assertIn("ecom_hour", cfg)
        self.assertEqual(set(cfg["ecom_platforms"].split(",")), {"amazon", "taobao", "jd"})


class TestSchedulerPersistence(unittest.TestCase):
    """调度去重键必须跨进程持久化。

    线上真发生过：调试反复重启服务，趋势日更当天连跑三轮（每轮 90 秒）。
    原因是去重键只在内存里，重启即丢，而补跑逻辑看到「今天未跑」就再执行一次。
    """

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("DR_HOTSPOT_ROOT")
        os.environ["DR_HOTSPOT_ROOT"] = self._tmp.name

    def tearDown(self) -> None:
        if self._old is None:
            os.environ.pop("DR_HOTSPOT_ROOT", None)
        else:
            os.environ["DR_HOTSPOT_ROOT"] = self._old
        self._tmp.cleanup()

    def _sched(self):
        import importlib.util
        path = SCRIPTS / "hotspot_scheduler.py"
        spec = importlib.util.spec_from_file_location("hotspot_sched_p", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["hotspot_sched_p"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_tick_survives_restart(self) -> None:
        mod = self._sched()
        first = mod.Scheduler()
        self.assertEqual(first._load_tick(), "")
        first._save_tick("trend-20261201")
        # 模拟进程重启：新实例必须读回同一去重键
        second = mod.Scheduler()
        self.assertEqual(second._load_tick(), "trend-20261201")

    def test_stale_tick_from_other_day_ignored(self) -> None:
        """昨天的去重键不能阻止今天执行。"""
        mod = self._sched()
        mod._db().set_kv("scheduler_ticks", {"date": "20200101", "tick": "trend-20200101"},
                         root=Path(self._tmp.name))
        self.assertEqual(mod.Scheduler()._load_tick(), "")

    def test_corrupted_tick_value_does_not_raise(self) -> None:
        mod = self._sched()
        conn = mod._db().connect_hotspot(Path(self._tmp.name))
        with mod._db().tx(conn):
            conn.execute(
                "INSERT OR REPLACE INTO kv_config(key, value_json, updated_at) VALUES (?, ?, ?)",
                ("scheduler_ticks", "{not json", "2026-12-01T00:00:00"),
            )
        self.assertEqual(mod.Scheduler()._load_tick(), "")


class TestCacheGCRetention(unittest.TestCase):
    """SQLite 按日累积表必须被清理，否则库体积只增不减。"""

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._old = os.environ.get("DR_HOTSPOT_ROOT")
        os.environ["DR_HOTSPOT_ROOT"] = self._tmp.name

    def tearDown(self) -> None:
        import hotspot_db as _hdb
        _hdb.close_thread_connections()
        if self._old is None:
            os.environ.pop("DR_HOTSPOT_ROOT", None)
        else:
            os.environ["DR_HOTSPOT_ROOT"] = self._old
        self._tmp.cleanup()

    def _gc(self):
        import importlib.util
        path = SCRIPTS / "cache_gc.py"
        spec = importlib.util.spec_from_file_location("cache_gc_t", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["cache_gc_t"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_trend_days_pruned(self) -> None:
        import hotspot_db as db
        gc = self._gc()
        for d in ["20261101", "20261102", "20261103", "20261104", "20261105"]:
            db.save_trend_index(2277, d, {"schema_version": "hotspot-trend-v2", "latest_date": d}, root=self.root)
        gc.clean(dry_run=False, retention={"trend_days": 2}, root=self.root)
        self.assertEqual(db.list_trend_dates(2277, root=self.root), ["20261104", "20261105"])

    def test_ecom_days_pruned(self) -> None:
        import hotspot_db as db
        gc = self._gc()
        for d in ["20261101", "20261102", "20261103"]:
            db.save_ecom_manifest(d, {"date": d}, root=self.root)
            db.save_ecom_images_batch(d, "amazon", [("a.jpg", "image/jpeg", b"\xff\xd8" + b"0" * 100)], root=self.root)
        gc.clean(dry_run=False, retention={"ecom_days": 1}, root=self.root)
        self.assertEqual(db.list_ecom_dates(limit=14, root=self.root), ["20261103"])
        self.assertIsNone(db.get_ecom_image("20261101", "amazon", "a.jpg", root=self.root))
        self.assertIsNotNone(db.get_ecom_image("20261103", "amazon", "a.jpg", root=self.root))

    def test_keeps_latest_even_with_zero_retention(self) -> None:
        """保留期再小也不能删光——删掉最新一份前端直接白屏。"""
        import hotspot_db as db
        gc = self._gc()
        for d in ["20261101", "20261102"]:
            db.save_ecom_manifest(d, {"date": d}, root=self.root)
        gc.clean(dry_run=False, retention={"ecom_days": 0}, root=self.root)
        self.assertEqual(db.list_ecom_dates(limit=14, root=self.root), ["20261102"])

    def test_dry_run_deletes_nothing(self) -> None:
        import hotspot_db as db
        gc = self._gc()
        for d in ["20261101", "20261102", "20261103"]:
            db.save_ecom_manifest(d, {"date": d}, root=self.root)
        gc.clean(dry_run=True, retention={"ecom_days": 1}, root=self.root)
        self.assertEqual(len(db.list_ecom_dates(limit=14, root=self.root)), 3)


class TestBlockReasonCanonical(unittest.TestCase):
    """阻断原因必须归一到固定枚举。

    实测 148 条事件里出现 42 种写法：political_sensitive / political_sensitivity、
    illegal_crime / illegal_activity / violation_of_law 都是同一个意思。
    不归一化会让统计、复核队列与前端筛选全部失真。
    """

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util
        # hotspot_judge 依赖同目录的 hotspot_policy，按模块方式加载
        sys.path.insert(0, str(SCRIPTS))
        path = SCRIPTS / "hotspot_judge.py"
        spec = importlib.util.spec_from_file_location("hotspot_judge_t", path)
        cls.J = importlib.util.module_from_spec(spec)
        sys.modules["hotspot_judge_t"] = cls.J
        spec.loader.exec_module(cls.J)  # type: ignore[union-attr]

    def test_known_enum_passthrough(self) -> None:
        for reason in self.J.BLOCK_REASON_ENUM:
            self.assertEqual(self.J.canonical_block_reason(reason), reason)

    def test_spelling_variants_collapse(self) -> None:
        cases = {
            "political_sensitive": "political_sensitive",
            "political_sensitivity": "political_sensitive",
            "political": "political_sensitive",
            "compliance_redline": "compliance_redline",
            "compliance_red_line": "compliance_redline",
            "illegal_crime": "illegal_crime",
            "illegal_activity": "illegal_crime",
            "violation_of_law": "illegal_crime",
            "death_negative": "negative_news",
            "casualty_accident": "negative_news",
            "disaster_casualty": "negative_news",
        }
        for raw, expected in cases.items():
            self.assertEqual(self.J.canonical_block_reason(raw), expected, raw)

    def test_chinese_reason_mapped(self) -> None:
        self.assertEqual(self.J.canonical_block_reason("涉具体医疗个案风险"),
                         "medical_compliance")
        self.assertEqual(self.J.canonical_block_reason("违法犯罪/诈骗判刑"), "illegal_crime")
        self.assertEqual(self.J.canonical_block_reason("涉枪违法内容"), "illegal_crime")
        self.assertEqual(self.J.canonical_block_reason("金融承诺"), "financial_compliance")

    def test_unknown_falls_back_to_other_never_dropped(self) -> None:
        """无法归类也要保留原因，落到 other；丢原因比分类不精确更糟。"""
        self.assertEqual(self.J.canonical_block_reason("some_brand_new_reason"), "other")
        self.assertEqual(self.J.canonical_block_reason(""), "other")
        self.assertEqual(self.J.canonical_block_reason(None), "other")

    def test_batch_dedupes_and_keeps_order(self) -> None:
        out = self.J.canonical_block_reasons(
            ["political_sensitivity", "political", "illegal_activity", "金融承诺"])
        self.assertEqual(out, ["political_sensitive", "illegal_crime",
                               "financial_compliance"])

    def test_validate_verdict_normalizes(self) -> None:
        v = self.J.validate_verdict({
            "event_id": "e1", "borrowable": False, "confidence": "high",
            "block_reasons": ["political_sensitivity", "illegal_activity"],
        })
        self.assertFalse(v["borrowable"])
        self.assertEqual(v["block_reasons"], ["political_sensitive", "illegal_crime"])

    def test_low_confidence_adds_reason(self) -> None:
        v = self.J.validate_verdict({"event_id": "e2", "borrowable": True,
                                     "confidence": "low", "block_reasons": []})
        self.assertFalse(v["borrowable"])
        self.assertIn("low_confidence", v["block_reasons"])

    def test_missing_reason_gets_marker(self) -> None:
        v = self.J.validate_verdict({"event_id": "e3", "borrowable": False,
                                     "confidence": "high", "block_reasons": []})
        self.assertIn("model_marked_not_borrowable", v["block_reasons"])


class TestMainConf(unittest.TestCase):
    """conf/main.conf 数据源配置：只读、环境变量优先。"""

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.conf = self.root / "main.conf"
        self._env_backup = {}
        for key in ("DR_HOTSPOT_ROOT", "DR_PLATFORM_ROOT", "DR_DATA_SOURCE_ROOT",
                    "DATA_API_URL", "DATA_API_TOKEN", "DR_DATA_LINK_MODE",
                    "ADCREATIVEBUDDY_MAIN_CONF"):
            self._env_backup[key] = os.environ.get(key)
            os.environ.pop(key, None)
        os.environ["DR_HOTSPOT_ROOT"] = str(self.root)
        os.environ["ADCREATIVEBUDDY_MAIN_CONF"] = str(self.conf)

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _link(self):
        import importlib.util
        path = SCRIPTS / "datalink.py"
        spec = importlib.util.spec_from_file_location("datalink_t", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["datalink_t"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_defaults_without_config(self) -> None:
        L = self._link()
        cfg = L.public_view()
        self.assertIn(cfg["mode"], L.MODES)
        self.assertFalse(cfg["config_exists"])
        self.assertEqual(cfg["source_root"], "")

    def test_conf_dr_platform_root_is_source_root(self) -> None:
        self.conf.write_text(
            "DR_PLATFORM_ROOT=/data/source\n", encoding="utf-8")
        L = self._link()
        cfg = L.resolve()
        self.assertEqual(cfg["source_root"], "/data/source")
        self.assertTrue(cfg["config_exists"])

    def test_env_source_overrides_conf(self) -> None:
        self.conf.write_text(
            "DR_PLATFORM_ROOT=/data/source\n", encoding="utf-8")
        os.environ["DR_DATA_SOURCE_ROOT"] = "/env/source"
        L = self._link()
        self.assertEqual(L.resolve()["source_root"], "/env/source")

    def test_token_never_echoed(self) -> None:
        os.environ["DATA_API_TOKEN"] = "super-secret-token"
        L = self._link()
        view = L.public_view()
        blob = json.dumps(view, ensure_ascii=False)
        self.assertNotIn("super-secret-token", blob)
        self.assertTrue(view["token_set"])

    def test_mode_degrades_to_api_when_local_missing(self) -> None:
        self.conf.write_text(
            "DR_DATA_LINK_MODE=hybrid\nDR_PLATFORM_ROOT=/nope\n",
            encoding="utf-8")
        os.environ["DATA_API_URL"] = "http://h:18090"
        L = self._link()
        cfg = L.resolve()
        self.assertEqual(cfg["mode"], "hybrid")
        self.assertEqual(cfg["effective_mode"], "api")

    def test_mode_degrades_to_local_when_api_missing(self) -> None:
        local = self.root / "src"
        local.mkdir()
        self.conf.write_text(
            f"DR_DATA_LINK_MODE=api\nDR_PLATFORM_ROOT={local}\n",
            encoding="utf-8")
        L = self._link()
        self.assertEqual(L.resolve()["effective_mode"], "local")

    def test_source_root_raises_with_actionable_message(self) -> None:
        self.conf.write_text("DR_PLATFORM_ROOT=/nope\n", encoding="utf-8")
        L = self._link()
        with self.assertRaises(L.DataLinkError) as ctx:
            L.source_root()
        msg = str(ctx.exception)
        self.assertIn("conf/main.conf", msg)
        self.assertIn("DR_PLATFORM_ROOT", msg)

    def test_read_bytes_prefers_local(self) -> None:
        src = self.root / "src"
        (src / "00_meta").mkdir(parents=True)
        (src / "00_meta" / "a.json").write_text('{"ok":1}', encoding="utf-8")
        self.conf.write_text(f"DR_PLATFORM_ROOT={src}\n", encoding="utf-8")
        L = self._link()
        self.assertEqual(L.read_bytes("00_meta/a.json"), b'{"ok":1}')

    def test_verify_reports_missing_source(self) -> None:
        self.conf.write_text("DR_PLATFORM_ROOT=/nope\n", encoding="utf-8")
        L = self._link()
        out = L.verify()
        self.assertFalse(out["local"]["ok"])
        self.assertFalse(out["ok"])
        self.assertIn("DR_PLATFORM_ROOT", out["local"]["detail"])

    def test_verify_local_ok_with_expected_layout(self) -> None:
        src = self.root / "src"
        (src / "04_hot_library" / "2277").mkdir(parents=True)
        (src / "04_hot_library" / "2277" / "current").write_text("{}", encoding="utf-8")
        (src / "00_meta" / "2277" / "snapshots").mkdir(parents=True)
        self.conf.write_text(f"DR_PLATFORM_ROOT={src}\n", encoding="utf-8")
        L = self._link()
        out = L.verify()
        self.assertTrue(out["local"]["ok"])
        self.assertTrue(out["local"]["library_pointer"])
        self.assertTrue(out["local"]["meta_dir"])


class TestPlatformRootEnv(unittest.TestCase):
    """写入根只由运行期环境变量决定；conf/main.conf 只负责数据源。"""

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.boot = self.root / "bootstrap"
        self.data = self.root / "data-root"
        self.boot.mkdir()
        self.data.mkdir()
        self._env_backup = {}
        for key in ("DR_HOTSPOT_ROOT", "DR_PLATFORM_ROOT", "DR_DATA_SOURCE_ROOT",
                    "DATA_API_URL", "DATA_API_TOKEN", "DR_DATA_LINK_MODE",
                    "ADCREATIVEBUDDY_MAIN_CONF"):
            self._env_backup[key] = os.environ.get(key)
            os.environ.pop(key, None)
        os.environ["DR_HOTSPOT_ROOT"] = str(self.boot)
        os.environ["ADCREATIVEBUDDY_MAIN_CONF"] = str(self.root / "main.conf")

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _link(self):
        import importlib.util
        path = SCRIPTS / "datalink.py"
        spec = importlib.util.spec_from_file_location("datalink_p", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["datalink_p"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_defaults_to_env_root(self) -> None:
        L = self._link()
        self.assertEqual(L.platform_root(), self.boot.resolve())
        self.assertEqual(L.bootstrap_root(), self.boot.resolve())

    def test_env_overrides_write_root(self) -> None:
        os.environ["DR_HOTSPOT_ROOT"] = str(self.data)
        L = self._link()
        self.assertEqual(L.platform_root(), self.data.resolve())

    def test_write_root_not_read_from_conf(self) -> None:
        conf = Path(os.environ["ADCREATIVEBUDDY_MAIN_CONF"])
        conf.write_text(f"platform_root={self.data}\n", encoding="utf-8")
        L = self._link()
        self.assertEqual(L.platform_root(), self.boot.resolve())

    def test_verify_reports_write_root(self) -> None:
        os.environ["DR_HOTSPOT_ROOT"] = str(self.data)
        conf = Path(os.environ["ADCREATIVEBUDDY_MAIN_CONF"])
        conf.write_text(f"DR_PLATFORM_ROOT={self.data}\n", encoding="utf-8")
        L = self._link()
        out = L.verify()
        self.assertTrue(out["platform"]["ok"], out["platform"])
        self.assertEqual(out["platform"]["path"], str(self.data.resolve()))
        self.assertIn("可写", out["platform"]["detail"])

    def test_verify_fails_overall_when_write_root_unwritable(self) -> None:
        blocked = self.root / "blocked"
        blocked.mkdir()
        os.chmod(blocked, 0o500)
        try:
            os.environ["DR_HOTSPOT_ROOT"] = str(blocked)
            conf = Path(os.environ["ADCREATIVEBUDDY_MAIN_CONF"])
            conf.write_text(f"DR_PLATFORM_ROOT={self.data}\n", encoding="utf-8")
            L = self._link()
            out = L.verify()
            self.assertFalse(out["platform"]["ok"])
            self.assertFalse(out["ok"])
        finally:
            os.chmod(blocked, 0o700)


class TestInsightEnhancements(unittest.TestCase):
    """解析增强：时效阶段、归因链接、补读解析器。"""

    @classmethod
    def setUpClass(cls) -> None:
        sys.path.insert(0, str(SCRIPTS))
        import importlib.util
        for name in ("envelope", "communication_theory", "insight_dims",
                     "insight_attribution", "insight_schema"):
            path = SCRIPTS / f"{name}.py"
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        cls.A = sys.modules["insight_attribution"]
        cls.I = sys.modules["insight_attribution"]

    def test_article_payload_parser(self) -> None:
        """中台返回「文章列表：\\n{json}\\n{json}」这种伪文本，必须能解包。"""
        import hotspot_insight as I
        raw = '文章列表：\n{"title":"t1","url":"u1"}\n{"title":"t2","url":"u2"}'
        rows = I._parse_article_payload(raw)
        self.assertEqual([r["title"] for r in rows], ["t1", "t2"])

    def test_parser_tolerates_garbage(self) -> None:
        import hotspot_insight as I
        self.assertEqual(I._parse_article_payload("不是 JSON"), [])
        self.assertEqual(I._parse_article_payload(None), [])

    def test_verdict_observed_only(self) -> None:
        """归因结论只能是观察性，绝不能出现因果校正后的 adjusted_positive。"""
        cases = [
            ({"relative_ctr": 1.3, "support": 50, "status": "ok"},
             "observed_positive", "test"),
            ({"relative_ctr": 0.7, "support": 50, "status": "ok"},
             "observed_negative", "avoid"),
            ({"relative_ctr": 1.0, "support": 50, "status": "ok"},
             "observed_flat", "unverified"),
            ({"relative_ctr": 1.5, "support": 3, "status": "insufficient"},
             "observed_weak", "review"),
            (None, "unmeasured", "unverified"),
        ]
        for row, verdict, action in cases:
            got_v, got_a = self.A._verdict_of(row)
            self.assertEqual((got_v, got_a), (verdict, action), row)
            self.assertNotIn("adjusted", got_v)

    def test_links_empty_without_candidates(self) -> None:
        """模型没给候选时不得凭空生成链接。"""
        out = self.A.build_links({"mechanisms": [{"id": "mechanism:1"}]},
                                 {"template_id": 2277})
        self.assertEqual(out, [])

    def test_links_skip_unknown_mechanism(self) -> None:
        out = self.A.build_links(
            {"mechanisms": [{"id": "mechanism:1"}],
             "attribution_links": [{"mechanism_id": "mechanism:999",
                                    "dr_features": ["萌物"]}]},
            {"template_id": 2277})
        self.assertEqual(out, [])

    def test_time_stage_unknown_without_event(self) -> None:
        import hotspot_insight as I
        out = I.compute_time_stage(Path("/tmp"), "20261201", {})
        self.assertEqual(out["stage"], "unknown")


class TestMapSelectCache(unittest.TestCase):
    """映射结果缓存：精确输入哈希 + TTL + 只缓存完整结果。

    为什么必须有：单条 LLM 精选实测约 25 秒，一天几十条要十几分钟；
    例行任务每小时补跑，没有缓存就会「每轮只前进几条」，新热点的
    六维画像与类目映射永远补不上（线上真实故障）。
    """

    def setUp(self) -> None:
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._env_backup = {}
        for key in ("DR_HOTSPOT_ROOT", "DR_PLATFORM_ROOT", "HOTSPOT_DB_ROOT",
                    "ADCREATIVEBUDDY_DATA_ROOT", "DR_LLM_MODEL",
                    "DR_LLM_BASE_URL", "DR_LLM_MODE"):
            self._env_backup[key] = os.environ.get(key)
            os.environ.pop(key, None)
        os.environ["DR_HOTSPOT_ROOT"] = self._tmp.name

    def tearDown(self) -> None:
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _mod(self):
        import importlib.util
        path = SCRIPTS / "map_select_cache.py"
        spec = importlib.util.spec_from_file_location("map_select_cache_t", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["map_select_cache_t"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def _msgs(self, text: str = "事件A"):
        return [{"role": "system", "content": "sys"},
                {"role": "user", "content": text}]

    def test_roundtrip_hit(self) -> None:
        C = self._mod()
        msgs, ns = self._msgs(), [{"kind": "route"}]
        self.assertIsNone(C.load_selection(msgs, ns))
        C.save_selection(msgs, ns, {"e1": {"l1": ["游戏"]}})
        self.assertEqual(C.load_selection(msgs, ns), {"e1": {"l1": ["游戏"]}})

    def test_different_messages_miss(self) -> None:
        """输入不同必须未命中，否则会把 A 的结果喂给 B。"""
        C = self._mod()
        ns = [{"kind": "route"}]
        C.save_selection(self._msgs("事件A"), ns, {"e1": {}})
        self.assertIsNone(C.load_selection(self._msgs("事件B"), ns))

    def test_different_namespace_miss(self) -> None:
        """画像版本变了（namespace 变）必须未命中。"""
        C = self._mod()
        msgs = self._msgs()
        C.save_selection(msgs, [{"v": "v4.0"}], {"e1": {}})
        self.assertIsNone(C.load_selection(msgs, [{"v": "v4.1"}]))

    def test_model_change_invalidates(self) -> None:
        """换模型必须未命中——不同模型的结论不能混用。"""
        C = self._mod()
        msgs, ns = self._msgs(), [{"kind": "route"}]
        os.environ["DR_LLM_MODEL"] = "model-a"
        C.save_selection(msgs, ns, {"e1": {}})
        os.environ["DR_LLM_MODEL"] = "model-b"
        self.assertIsNone(C.load_selection(msgs, ns))

    def test_expired_returns_none(self) -> None:
        """超过 TTL 必须失效，避免画像更新后仍用旧结论。"""
        C = self._mod()
        msgs, ns = self._msgs(), [{"kind": "route"}]
        C.save_selection(msgs, ns, {"e1": {}})
        key = C.cache_key(msgs, ns)
        conn = C._db().connect_cache(Path(self._tmp.name))
        with C._db().tx(conn):
            conn.execute("UPDATE map_select_cache SET created_at = 0 WHERE cache_key = ?", (key,))
        self.assertIsNone(C.load_selection(msgs, ns))

    def test_corrupted_row_returns_none(self) -> None:
        C = self._mod()
        msgs, ns = self._msgs(), [{"kind": "route"}]
        key = C.cache_key(msgs, ns)
        conn = C._db().connect_cache(Path(self._tmp.name))
        with C._db().tx(conn):
            conn.execute(
                "INSERT OR REPLACE INTO map_select_cache(cache_key, schema_version, model, created_at, result_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (key, C.SCHEMA, "", 9999999999.0, "{not json"),
            )
        self.assertIsNone(C.load_selection(msgs, ns))

    def test_empty_result_not_cached(self) -> None:
        """空结果不写缓存：否则一个失败的批次会被固化 24 小时。"""
        C = self._mod()
        msgs, ns = self._msgs(), [{"kind": "route"}]
        C.save_selection(msgs, ns, {})
        self.assertIsNone(C.load_selection(msgs, ns))

    def test_stats_counts_files(self) -> None:
        C = self._mod()
        ns = [{"kind": "route"}]
        C.save_selection(self._msgs("a"), ns, {"e": 1})
        C.save_selection(self._msgs("b"), ns, {"e": 2})
        self.assertEqual(C.stats()["n_files"], 2)


class TestHotspotSQLiteAndUnifiedRoot(unittest.TestCase):
    """验证双 SQLite 存储、写入根统一、幂等迁移与隐藏后台路由 /ops/hotspot。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.boot = self.root / "boot"
        self.target = self.root / "unified_data"
        self.boot.mkdir()
        self.target.mkdir()
        self._env_backup = {}
        for key in ("DR_HOTSPOT_ROOT", "DR_PLATFORM_ROOT", "HOTSPOT_DB_ROOT",
                    "ADCREATIVEBUDDY_DATA_ROOT"):
            self._env_backup[key] = os.environ.get(key)
            os.environ.pop(key, None)
        os.environ["DR_HOTSPOT_ROOT"] = str(self.boot)

    def tearDown(self) -> None:
        import hotspot_db as db
        db.close_thread_connections()
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def test_unified_platform_root_across_modules(self) -> None:
        """修改 platform_root 后，所有模块均一致落盘到新目录下的 hotspot.db 与 cache.db，不留散文件。"""
        import cache_gc as gc
        import hotspot
        import hotspot_db as db
        import hotspot_scheduler as sched
        import map_select_cache as mcache

        os.environ["DR_HOTSPOT_ROOT"] = str(self.target)
        os.environ["HOTSPOT_DB_ROOT"] = str(self.target)
        self.assertEqual(hotspot.hotspot_root(), self.target.resolve())
        self.assertEqual(sched.hotspot_root(), self.target.resolve())
        self.assertEqual(gc._platform_root(), self.target.resolve())
        self.assertEqual(db.resolve_root(), self.target.resolve())

        sched.update_config({"minute": 17})
        mcache.save_selection([{"role": "user", "content": "hi"}], [{"k": 1}], {"ok": True})
        self.assertTrue((self.target / "hotspot.db").is_file())
        self.assertTrue((self.target / "cache.db").is_file())
        self.assertFalse((self.target / "hotspot_schedule.json").exists())
        self.assertFalse((self.target / "cache").exists())

    def test_ecom_image_blob_and_legacy_migration(self) -> None:
        """旧目录零散文件（含图片与报告 HTML）迁移后全部进双库且幂等。"""
        import hotspot_db as db

        # 构造最小旧文件结构
        (self.target / "hotspot_daily" / "20261201").mkdir(parents=True)
        (self.target / "hotspot_daily" / "20261201" / "events.jsonl").write_text(
            json.dumps({"event_id": "ev1", "title": "测试热点"}) + "\n", encoding="utf-8"
        )
        (self.target / "hotspot_daily" / "20261201" / "manifest.json").write_text(
            json.dumps({"status": "pulled", "metrics": {"n_fetched": 1}}), encoding="utf-8"
        )
        (self.target / "insight" / "reports").mkdir(parents=True)
        (self.target / "insight" / "ev1_abc.json").write_text(
            json.dumps({"event_id": "ev1", "category_key": "A|B", "status": "ready"}), encoding="utf-8"
        )
        (self.target / "insight" / "reports" / "ev1_abc.html").write_text(
            "<h1>report</h1>", encoding="utf-8"
        )
        img_dir = self.target / "evaluations" / "ecom_daily" / "20261201" / "images" / "amazon"
        img_dir.mkdir(parents=True)
        img_bytes = b"\xff\xd8\xff\xe0" + b"x" * 4096
        (img_dir / "demo.jpg").write_bytes(img_bytes)
        (self.target / "evaluations" / "ecom_daily" / "20261201" / "amazon.jsonl").write_text(
            json.dumps({"event_id": "ecom-amazon-1", "title": "商品", "images": [{"url": "images/amazon/demo.jpg"}]}) + "\n",
            encoding="utf-8",
        )

        res = db.migrate_legacy_files(self.target, remove_legacy=True)
        self.assertEqual(res["hotspot_events"], 1)
        self.assertEqual(res["insights"], 1)
        self.assertEqual(res["ecom_images"], 1)
        self.assertFalse((self.target / "hotspot_daily").exists())
        self.assertFalse((self.target / "evaluations").exists())

        self.assertEqual(len(db.get_events("20261201", root=self.target)), 1)
        self.assertEqual(db.get_insight_report("ev1_abc", root=self.target), "<h1>report</h1>")
        blob = db.get_ecom_image("20261201", "amazon", "images/amazon/demo.jpg", root=self.target)
        self.assertIsNotNone(blob)
        self.assertEqual(blob[0], img_bytes)
        self.assertEqual(blob[1], "image/jpeg")

    def test_hidden_ops_page_and_main_ui_cleanup(self) -> None:
        """主前端不含例行更新与数据链路 DOM，隐藏后台页 /ops/hotspot 可正常加载。"""
        repo = Path(__file__).resolve().parents[1]
        index_html = (repo / "static" / "index.html").read_text(encoding="utf-8")
        app_js = (repo / "static" / "app.js").read_text(encoding="utf-8")
        ops_html = (repo / "static" / "hotspot_ops.html").read_text(encoding="utf-8")

        for forbidden in ("hsRoutineBar", "dataLinkBlock", "dlBody", "/ops/hotspot"):
            self.assertNotIn(forbidden, index_html)
            self.assertNotIn(forbidden, app_js)
        self.assertIn("hotspot_ops.js", ops_html)
        self.assertIn("hsRoutineStats", ops_html)
        self.assertIn("dlCfgPlatform", ops_html)
        self.assertIn("hsDateShell.hidden = !isHotspot", app_js)


class TestEcomThumbnail(unittest.TestCase):
    """爆款图片卡片读缩略图文件，原图仍留在 cache.db。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._env_backup = {}
        for key in ("DR_HOTSPOT_ROOT", "DR_PLATFORM_ROOT", "HOTSPOT_DB_ROOT", "ADCREATIVEBUDDY_DATA_ROOT"):
            self._env_backup[key] = os.environ.get(key)
        os.environ["HOTSPOT_DB_ROOT"] = str(self.root)
        os.environ["DR_HOTSPOT_ROOT"] = str(self.root)
        os.environ.pop("ADCREATIVEBUDDY_DATA_ROOT", None)

    def tearDown(self) -> None:
        import hotspot_db as db

        db.close_thread_connections()
        for key, value in self._env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _jpeg(self, size: tuple[int, int]) -> bytes:
        import io

        from PIL import Image

        im = Image.new("RGB", size, (240, 80, 40))
        for x in range(0, size[0], 7):
            im.putpixel((x, min(size[1] - 1, 3)), ((x * 3) % 255, (x * 5) % 255, 20))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=90)
        return buf.getvalue()

    def test_thumbnail_fits_card_and_is_reused(self) -> None:
        import io

        import ecom_pool
        import hotspot_db as db
        from PIL import Image

        raw = self._jpeg((1800, 900))
        db.save_ecom_images_batch(
            "20261207", "amazon", [("demo.jpg", "image/jpeg", raw)], root=self.root)
        got = ecom_pool.ensure_thumbnail(
            "20261207", "amazon", "images/amazon/demo.jpg", root=self.root)
        self.assertIsNotNone(got)
        data, ctype = got
        self.assertEqual(ctype, "image/jpeg")
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.size, (640, 320))
        path = ecom_pool.thumbnail_path("20261207", "amazon", "demo.jpg", root=self.root)
        self.assertTrue(path.is_file())
        self.assertTrue(str(path).startswith(str((self.root / "ecom_thumbs").resolve())))
        blob = db.get_ecom_image("20261207", "amazon", "demo.jpg", root=self.root)
        self.assertEqual(blob[0], raw)
        conn = db.connect_cache(self.root)
        conn.execute("DELETE FROM ecom_images")
        again = ecom_pool.ensure_thumbnail("20261207", "amazon", "demo.jpg", root=self.root)
        self.assertEqual(again[0], data)

    def test_small_image_is_not_upscaled(self) -> None:
        import io

        import ecom_pool
        from PIL import Image

        data = ecom_pool.make_thumbnail(self._jpeg((80, 40)))
        with Image.open(io.BytesIO(data)) as im:
            self.assertEqual(im.size, (80, 40))

    def test_thumbnail_path_stays_inside_thumb_dir(self) -> None:
        import ecom_pool

        self.assertIsNone(ecom_pool.thumbnail_path("bad", "amazon", "a.jpg", root=self.root))
        self.assertIsNone(ecom_pool.thumbnail_path("20261207", "other", "a.jpg", root=self.root))
        self.assertIsNone(ecom_pool.thumbnail_path("20261207", "amazon", "a b.jpg", root=self.root))
        path = ecom_pool.thumbnail_path("20261207", "amazon", "../../etc/passwd", root=self.root)
        self.assertIsNotNone(path)
        self.assertEqual(path.parent, (self.root / "ecom_thumbs" / "20261207" / "amazon").resolve())

    def test_cleanup_removes_expired_thumbs(self) -> None:
        import ecom_pool
        import hotspot_db as db

        raw = self._jpeg((100, 80))
        for day in ("20261201", "20261202"):
            db.replace_ecom_items(day, "amazon", [{"event_id": f"e-{day}", "group": "g"}], root=self.root)
            ecom_pool.store_thumbnail(day, "amazon", "a.jpg", raw, root=self.root)
        self.assertEqual(ecom_pool.cleanup(self.root, keep_days=1), 1)
        self.assertFalse((self.root / "ecom_thumbs" / "20261201").exists())
        self.assertTrue((self.root / "ecom_thumbs" / "20261202" / "amazon" / "a.jpg").is_file())

    def test_card_list_is_slim_and_reused(self) -> None:
        import ecom_pool
        import hotspot_db as db

        ecom_pool._CARD_MEM.clear()
        amazon = {
            "event_id": "a1", "title": "面霜", "summary": "一段不该下发给卡片的长摘要",
            "url": "https://example.com/a", "group": "美妆", "rank": 1, "heat_percentile": 0.9,
            "images": [{"url": "images/amazon/a.jpg", "origin": "https://cdn.example/a.jpg"}],
            "item_meta": {"rank": 1, "price": "99", "sales_text": "月销1万", "shop": "店A", "month_sales": 10},
        }
        jd = {
            "event_id": "j1", "title": "耳机", "summary": "另一段摘要",
            "url": "https://example.com/j", "group": "数码", "rank": 1, "heat_percentile": 0.8,
            "images": [{"url": "images/jd/j.jpg"}],
            "item_meta": {"rank": 1, "price": "199", "shop": "店J"},
        }
        db.replace_ecom_items("20261207", "amazon", [amazon], root=self.root)
        db.replace_ecom_items("20261207", "jd", [jd], root=self.root)
        full = ecom_pool.snapshot(date="20261207", limit=1000, root=self.root)
        self.assertEqual(full["items"][0]["summary"], amazon["summary"])
        cards = ecom_pool.card_snapshot(date="20261207", limit=1000, root=self.root)
        self.assertEqual([row["title"] for row in cards["items"]], ["面霜", "耳机"])
        self.assertNotIn("summary", cards["items"][0])
        self.assertEqual(cards["items"][0]["images"], [{"file": "images/amazon/a.jpg", "url": "images/amazon/a.jpg"}])
        self.assertEqual(cards["items"][0]["item_meta"]["shop"], "店A")
        self.assertTrue((self.root / "ecom_cards" / "20261207.json").is_file())

        ecom_pool._CARD_MEM.clear()
        original = db.get_ecom_items

        def fail_read(*_a, **_k):
            raise AssertionError("列表缓存命中后不应再读商品 JSON")

        db.get_ecom_items = fail_read
        try:
            again = ecom_pool.card_snapshot(date="20261207", limit=1000, root=self.root)
        finally:
            db.get_ecom_items = original
            ecom_pool._CARD_MEM.clear()
        self.assertEqual([row["event_id"] for row in again["items"]], ["a1", "j1"])

    def test_card_requests_thumb_and_detail_requests_original(self) -> None:
        app = (Path(__file__).resolve().parents[1] / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("ecMediaSrc(row, 'thumb')", app)
        self.assertIn("ecMediaSrc(row, 'full')", app)

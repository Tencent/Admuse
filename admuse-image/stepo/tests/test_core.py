from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from apo_kit.config import Config, ConfigError, expand_vars
from apo_kit.extract import check_predicate, get_path
from apo_kit.gate import final_gate, full_r1_gate, pilot_gate
from apo_kit.metrics import records_from_mapping
from apo_kit.scaffold import init_project
from apo_kit.templating import fill, render_slots


class ExtractTest(unittest.TestCase):
    def test_paths_filters(self):
        obj = {
            "stages": [
                {"name": "a", "out": 1},
                {"name": "plan", "out": json.dumps({"steps": [{"prompt": "P"}]})},
            ],
            "d": {"x": 1, "y": 2},
        }
        self.assertEqual(get_path(obj, "stages[name=plan].out|json|steps.0.prompt"), "P")
        self.assertEqual(get_path(obj, "stages.*.name"), ["a", "plan"])
        self.assertEqual(get_path(obj, "d|keys"), ["x", "y"])
        self.assertEqual(get_path(obj, "d|items"), ["x: 1", "y: 2"])
        self.assertIsNone(get_path(obj, "stages[name=zzz].out"))

    def test_predicates(self):
        self.assertTrue(check_predicate("pass", {"equals": "PASS"}))
        self.assertTrue(check_predicate(None, {"not_in": [0]}))
        self.assertFalse(check_predicate(3, {"not_in": [0, None, 3]}))
        self.assertTrue(check_predicate(0.9, {"gte": 0.5}))


class TemplatingTest(unittest.TestCase):
    def test_slots_and_placeholders(self):
        self.assertEqual(render_slots("a {{x}} b", {"x": 1}), "a 1 b")
        with self.assertRaises(Exception):
            render_slots("{{missing}}", {})
        self.assertEqual(fill('run {run_dir} {"k": 1}', {"run_dir": "/r"}), 'run /r {"k": 1}')

    def test_env_expansion(self):
        env = {"A": "1"}
        self.assertEqual(expand_vars("${A}/${B:-x}", env), "1/x")
        with self.assertRaises(ConfigError):
            expand_vars("${NOPE}", env)


class MetricsMappingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        self.cfg = Config(self.tmp / "p" / "apo.yaml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_dims_units_skip(self):
        rows = [
            {"cid": "csv_online_1", "status": "ok", "verdicts": {"a": "match", "b": "mismatch"}},
            {"cid": "csv_online_2", "status": "ok", "verdicts": {"a": "match", "b": "not_evaluable"}},
            {"cid": "csv_online_3", "status": "error"},
            {"cid": "csv_online_4", "status": "ok", "resp": {"verdict": "REJECT", "reasons": [{"index": 2, "detail": "x"}]}},
        ]
        mapping = {
            "case_id": "cid",
            "case_id_normalize": {"regex": r"(\d+)$"},
            "skip_if": [{"expr": "status", "not_in": ["ok"]}],
            "dims": {"expr": "verdicts", "pass_values": ["match"], "fail_values": ["mismatch"]},
            "pass": "from_dims",
        }
        recs = {r["case_id"]: r for r in records_from_mapping(self.cfg, rows, mapping)}
        self.assertFalse(recs["1"]["pass"])
        self.assertIsNone(recs["2"]["pass"])
        self.assertNotIn("3", recs)
        units = records_from_mapping(
            self.cfg,
            rows[3:],
            {"case_id": "cid", "case_id_normalize": {"regex": r"(\d+)$"}, "pass": {"expr": "resp.verdict", "equals": "PASS"},
             "units": {"expr": "resp.reasons", "id": "index", "reason": "detail"}},
        )
        self.assertEqual(units[0]["units"], [{"id": "2", "pass": False, "reason": "x"}])
        self.assertFalse(units[0]["pass"])


class PilotSwitchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        self.yaml = self.tmp / "p" / "apo.yaml"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_default_off_without_enabled(self):
        text = self.yaml.read_text(encoding="utf-8").replace("enabled: true", "")
        self.yaml.write_text(text, encoding="utf-8")
        cfg = Config(self.yaml)
        self.assertFalse(cfg.pilot_enabled())

    def test_enabled_true(self):
        self.assertTrue(Config(self.yaml).pilot_enabled())

    def test_env_overrides(self):
        old = os.environ.get("APO_SKIP_PILOT")
        os.environ["APO_SKIP_PILOT"] = "1"
        try:
            self.assertFalse(Config(self.yaml).pilot_enabled())
        finally:
            if old is None:
                os.environ.pop("APO_SKIP_PILOT", None)
            else:
                os.environ["APO_SKIP_PILOT"] = old


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        init_project(self.tmp / "p", template="toy_slogan")
        self.cfg = Config(self.tmp / "p" / "apo.yaml")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_pilot(self):
        parent = {"quality": 0.5, "quality.short": 0.5, "no_absolute": 1.0, "generated": 1.0}
        self.assertTrue(pilot_gate(self.cfg, {**parent, "quality.short": 0.6}, parent)["pass"])
        self.assertFalse(pilot_gate(self.cfg, parent, parent)["pass"])
        self.assertFalse(pilot_gate(self.cfg, {**parent, "quality": 0.7, "no_absolute": 0.8}, parent)["pass"])

    def test_full(self):
        parents = [{"quality": 0.50}, {"quality": 0.56}]
        self.assertFalse(full_r1_gate(self.cfg, {"quality": 0.55}, parents)["pass"])
        self.assertTrue(full_r1_gate(self.cfg, {"quality": 0.60}, parents)["pass"])
        self.assertTrue(final_gate(self.cfg, [{"quality": 0.60}, {"quality": 0.52}], parents)["pass"])
        self.assertFalse(final_gate(self.cfg, [{"quality": 0.60}, {"quality": 0.45}], parents)["pass"])

    def test_r1_vs_parent_mean(self):
        self.cfg.raw.setdefault("gate", {}).setdefault("full", {})["r1"] = {"metric": "quality", "vs": "mean"}
        parents = [{"quality": 0.50}, {"quality": 0.56}]  # 均值 0.53
        self.assertTrue(full_r1_gate(self.cfg, {"quality": 0.54}, parents)["pass"])
        self.assertFalse(full_r1_gate(self.cfg, {"quality": 0.53}, parents)["pass"])


class ToyLoopTest(unittest.TestCase):
    def test_end_to_end(self):
        tmp = Path(tempfile.mkdtemp())
        old = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            init_project(tmp / "p", template="toy_slogan")
            cfg = Config(tmp / "p" / "apo.yaml")
            self.assertEqual(cfg.check(), [])
            from apo_kit.loop import Loop

            Loop(cfg).run(max_rounds=1)
            lineage = json.loads((tmp / "p" / "state" / "lineage.json").read_text(encoding="utf-8"))
            self.assertEqual(lineage["history"][0]["decision"], "KEEP")
            self.assertNotEqual(lineage["champion"], "v0")
            traj = json.loads((tmp / "p" / "workspace" / "runs" / "v0__full__r1" / "trajectories" / "1.json").read_text(encoding="utf-8"))
            self.assertTrue(traj["steps"][0]["editable"])
            self.assertIn("商品：山泉水", traj["steps"][0]["input"])
            self.assertTrue((tmp / "p" / "state" / "lessons.md").is_file())
        finally:
            if old is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old
            shutil.rmtree(tmp, ignore_errors=True)

    def test_remote_executor_runs_unattended(self):
        """评测类阶段经 remote_step 在另一个进程执行；远端首次失败也能自动重试。

        玩具任务第 1 轮即训练满分，loop 按满分停规则写 STOP 后结束，
        因此历史为 1 轮（旧断言要求连跑 2 轮，已与满分停行为冲突）。
        """
        import shlex

        tmp = Path(tempfile.mkdtemp())
        old = os.environ.get("APO_LLM_BACKEND")
        os.environ["APO_LLM_BACKEND"] = "mock"
        try:
            init_project(tmp / "p", template="toy_slogan")
            kit = Path(__file__).resolve().parents[1]
            marker = tmp / "first_remote_failed"
            remote = (
                f"if [ ! -f {shlex.quote(str(marker))} ]; then touch {shlex.quote(str(marker))}; exit 1; fi; "
                f"PYTHONPATH={shlex.quote(str(kit))} {{python}} -m apo_kit.cli --config {{config}} step"
            )
            with (tmp / "p" / "apo.yaml").open("a", encoding="utf-8") as fh:
                fh.write(
                    "\nexecutor:\n  remote_phases: [baseline, analyze, pilot, full]\n"
                    f"  remote_step: {json.dumps(remote)}\n"
                    "loop:\n  retry_sleep_s: 0\n  max_consecutive_errors: 2\n"
                )
            cfg = Config(tmp / "p" / "apo.yaml")
            from apo_kit.loop import Loop

            Loop(cfg).run(max_rounds=2)
            lineage = json.loads((tmp / "p" / "state" / "lineage.json").read_text(encoding="utf-8"))
            self.assertEqual(len(lineage["history"]), 1)
            self.assertEqual(lineage["history"][0]["decision"], "KEEP")
            self.assertTrue(marker.is_file())
            state = json.loads((tmp / "p" / "workspace" / "loop_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["last_error"]["phase"], "baseline")
        finally:
            if old is None:
                os.environ.pop("APO_LLM_BACKEND", None)
            else:
                os.environ["APO_LLM_BACKEND"] = old
            shutil.rmtree(tmp, ignore_errors=True)


class _MockEnv:
    def __init__(self, **extra: str):
        self.values = {"APO_LLM_BACKEND": "mock", **extra}
        self.old: dict[str, str | None] = {}

    def __enter__(self):
        for k, v in self.values.items():
            self.old[k] = os.environ.get(k)
            os.environ[k] = v

    def __exit__(self, *exc):
        for k, v in self.old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _toy(tmp: Path) -> Config:
    init_project(tmp / "p", template="toy_slogan")
    return Config(tmp / "p" / "apo.yaml")


class ExperienceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.cfg = _toy(self.tmp)
        from apo_kit.experience import load_schema

        self.schema = load_schema(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _body(self, check_tail: str = "quality 符合；no_absolute 符合；generated 符合") -> str:
        fa = []
        for m in ("quality", "no_absolute", "generated"):
            fa.append(f"  • {m}：为何未升是卖点与语气顺序仍冲突；历史采取的机制是否能解决该问题为部分能，断点在于未隔离语气约束。")
        return "\n".join([
            "1. 本刀改造机制：把卖点前置",
            "2. 改造时预期：",
            "  • 当前问题核查：无（首刀）",
            "  • 改造方案：先写卖点再写语气",
            "  • 该方案如何兼顾所有指标：无取舍",
            "  • 预期效果：quality +5pp；no_absolute 持平；generated 持平",
            "3. 本刀实际结果：r1 quality 100.0%。判定：KEEP",
            f"4. 是否符合预期：{check_tail}",
            "5. 现有失败原因剖析：",
            *fa,
            "6. 后续改造建议：针对卖点与语气顺序冲突问题，重排写作顺序并把卖点写成先行合同，同时隔离语气修饰作用域以免误伤已通过样本。",
        ])

    def test_lesson_check(self):
        from apo_kit.experience import check_lesson, clean_lesson_output

        self.assertEqual(check_lesson(self.schema, self._body()), [])
        missing = check_lesson(self.schema, self._body("quality 符合"))
        self.assertTrue(any("no_absolute" in p for p in missing))
        self.assertTrue(any("缺第 6 条" in p for p in check_lesson(self.schema, self._body().rsplit("\n", 1)[0])))
        self.assertTrue(any("超过上限" in p for p in check_lesson(self.schema, self._body() + "很长" * 4000)))
        superficial = check_lesson(self.schema, self._body().replace("为何未升是卖点与语气顺序仍冲突；历史采取的机制是否能解决该问题为部分能，断点在于未隔离语气约束。", "无效，禁止再做。"))
        self.assertTrue(any("为何未升" in p for p in superficial))
        wrapped = "好的，下面是本节：\n```markdown\n## 第 1 刀\n" + self._body() + "\n```"
        self.assertEqual(check_lesson(self.schema, clean_lesson_output(wrapped)), [])

    def test_expected_may_predict_primary_drop(self):
        """预期如实写某主尺回退不再被代码硬打回（最终由实测与判决决定）。"""
        from apo_kit.experience import check_expectation, proposal_shape

        cand = {"expectation": proposal_shape(self.schema)}
        exp_field = next(f for f in self.schema.proposal if f.key == "expected")
        cand["expectation"][exp_field.key] = {m.id: "-3pp：如实预估代价" for m in self.schema.metrics}
        problems = check_expectation(self.schema, cand)
        self.assertFalse(any("回退" in p or "牺牲" in p for p in problems), problems)

    def test_upsert_overwrites_one_section(self):
        from apo_kit.experience import lesson_blocks, lessons_path, upsert_lesson

        upsert_lesson(self.cfg, "vA", "## 第 1 刀 · vA · 待判定", "1. 本刀改造机制：a")
        upsert_lesson(self.cfg, "vB", "## 第 2 刀 · vB · 待判定", "1. 本刀改造机制：b")
        path = lessons_path(self.cfg)
        path.write_text(path.read_text(encoding="utf-8") + "\n手工备注\n", encoding="utf-8")
        upsert_lesson(self.cfg, "vA", "## 第 1 刀 · vA · KEEP", "1. 本刀改造机制：a2")
        blocks = lesson_blocks(self.cfg)
        self.assertEqual([k for k, _ in blocks], ["vA", "vB"])
        self.assertIn("KEEP", blocks[0][1])
        self.assertNotIn("待判定", blocks[0][1])
        self.assertIn("手工备注", path.read_text(encoding="utf-8"))

    def test_expectation_check(self):
        from apo_kit.experience import check_expectation

        good = {"expectation": {"diagnosis": "无", "approach": "x", "conflict": "无", "expected": {"quality": "+3pp", "no_absolute": "0", "generated": "0"}}}
        self.assertEqual(check_expectation(self.schema, good), [])
        bad = {"expectation": {"diagnosis": "无", "expected": {"quality": "+3pp"}}}
        problems = check_expectation(self.schema, bad)
        self.assertTrue(any("approach" in p for p in problems))
        self.assertTrue(any("no_absolute" in p for p in problems))
        self.assertTrue(check_expectation(self.schema, {"predicted_effect": {"quality": "+3pp"}}))


class BaseDriftTest(unittest.TestCase):
    def test_candidate_copied_from_other_version(self):
        from apo_kit.lineage import Lineage
        from apo_kit.optimizer import base_drift

        tmp = Path(tempfile.mkdtemp())
        try:
            cfg = _toy(tmp)
            lin = Lineage(cfg)
            parent_text = "\n".join(f"父版本第 {i} 行 广告语" for i in range(40))
            other_text = "\n".join(f"另一版第 {i} 行 广告语" for i in range(40))
            (cfg.version_dir("v0") / "prompt.md").write_text(parent_text, encoding="utf-8")
            (cfg.version_dir("vX") / "prompt.md").parent.mkdir(parents=True)
            (cfg.version_dir("vX") / "prompt.md").write_text(other_text, encoding="utf-8")
            lin.ensure("vX", parent="v0", status="REVERT")
            cand = tmp / "cand"
            cand.mkdir()
            (cand / "prompt.md").write_text(other_text + "\n新增一行", encoding="utf-8")
            self.assertIn("换了底座", base_drift(cfg, lin, "v0", cand) or "")
            (cand / "prompt.md").write_text(parent_text + "\n新增一行", encoding="utf-8")
            self.assertIsNone(base_drift(cfg, lin, "v0", cand))
            (cand / "prompt.md").write_text("\n".join(f"重写第 {i} 行" for i in range(40)), encoding="utf-8")
            self.assertIsNone(base_drift(cfg, lin, "v0", cand))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_repeated_rejection_does_not_crash(self):
        from unittest import mock

        from apo_kit.lineage import Lineage
        from apo_kit.loop import analyze, eval_version
        from apo_kit.optimizer import OptimizerError, run_optimizer
        from apo_kit.runner import RunContext

        tmp = Path(tempfile.mkdtemp())
        try:
            with _MockEnv():
                cfg = _toy(tmp)
                lin = Lineage(cfg)
                run_id, _ = eval_version(cfg, lin, "v0", "full", 1)
                analyze(cfg, run_id)
                with mock.patch("apo_kit.optimizer.validate_candidate", return_value=["测试拒收"]):
                    for _ in range(2):
                        with self.assertRaises(OptimizerError):
                            run_optimizer(cfg, lin, RunContext.load(cfg, run_id), round_no=1, parent="v0")
            self.assertEqual(len(list((cfg.versions_dir / "_rejected").iterdir())), 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ParentChoiceLoopTest(unittest.TestCase):
    def test_choose_older_parent_and_record(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from apo_kit.experience import lesson_blocks, lessons_path
            from apo_kit.loop import Loop

            with _MockEnv():
                cfg = _toy(tmp)
                Loop(cfg).run(max_rounds=1)
            with _MockEnv(APO_MOCK_PARENT="v0"):
                Loop(cfg).run(max_rounds=1)
            ws = tmp / "p" / "workspace"
            state = json.loads((ws / "loop_state.json").read_text(encoding="utf-8"))
            lineage = json.loads((tmp / "p" / "state" / "lineage.json").read_text(encoding="utf-8"))
            second = lineage["history"][1]
            self.assertEqual(second["parent"], "v0")
            self.assertIn("0.0% → 100.0%", second["reasons"][0])
            self.assertEqual(lineage["versions"][second["version"]]["parent"], "v0")
            packet = (ws / "packets" / "round_002.user.md").read_text(encoding="utf-8")
            self.assertIn("parent 版本：`v0`", packet)
            self.assertIn("来自 parent 的 run：`v0__full__r1`", packet)
            self.assertEqual(state["phase"], "choose")
            self.assertIsNone(state.get("record_version"))
            blocks = lesson_blocks(cfg)
            self.assertEqual([k for k, _ in blocks], [h["version"] for h in lineage["history"]])
            self.assertFalse(any("待判定" in body for _, body in blocks))
            self.assertEqual(lessons_path(cfg).read_text(encoding="utf-8").count("<!-- lesson:"), len(blocks))
            self.assertIn("parent v0", blocks[1][1].splitlines()[0])
            self.assertIn("5. 现有失败原因剖析", blocks[1][1])
            self.assertIn("6. 后续改造建议", blocks[1][1])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_bad_verifier_keeps_facts_and_moves_on(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            from unittest import mock

            from apo_kit.experience import lesson_blocks
            from apo_kit.loop import Loop

            with _MockEnv(), mock.patch("apo_kit.verifier.call_agent", return_value="随便写写"):
                cfg = _toy(tmp)
                Loop(cfg).run(max_rounds=1)
            body = dict(lesson_blocks(cfg))["apo_r001_mock1"]
            self.assertIn("5. 现有失败原因剖析", body)
            self.assertIn("6. 后续改造建议", body)
            self.assertIn("为何未升", body)
            self.assertNotIn("（待补）", body)
            self.assertIn("3. 本刀实际结果：", body)
            state = json.loads((tmp / "p" / "workspace" / "loop_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["phase"], "choose")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ReviewAndClusterCommandBackendTest(unittest.TestCase):
    def test_review_and_cluster_omit_lessons_and_support_command_backend(self):
        import sys
        import yaml
        from apo_kit.catalog import build_catalog
        from apo_kit.cluster import cluster_run
        from apo_kit.experience import upsert_lesson
        from apo_kit.lineage import Lineage
        from apo_kit.loop import eval_version
        from apo_kit.review import review_run
        from apo_kit.runner import RunContext
        from apo_kit.trajectory import collect_trajectories

        tmp = Path(tempfile.mkdtemp())
        try:
            with _MockEnv():
                cfg = _toy(tmp)
                lin = Lineage(cfg)
                upsert_lesson(cfg, "v_dummy", "## 第 1 刀 · dummy", "1. 改造机制：UNIQUE_LESSON_SENTINEL_XYZ")
                run_id, _ = eval_version(cfg, lin, "v0", "full", 1)
                ctx = RunContext.load(cfg, run_id)
                collect_trajectories(cfg, ctx, ["1", "2"])
                review_run(cfg, ctx, ["1", "2"], force=True)
                rev_prompt = (ctx.apo_dir / "reviews" / "1.prompt.md").read_text(encoding="utf-8")
                self.assertNotIn("UNIQUE_LESSON_SENTINEL_XYZ", rev_prompt)
                self.assertNotIn("最近二十刀的历史经验全文", rev_prompt)
                build_catalog(cfg, ctx)

            # Test real command backend on cluster_run (attempt 1 partial -> attempt 2 full coverage)
            script = tmp / "fake_cluster_agent.py"
            script.write_text(
                "import json, sys\n"
                "inp = sys.stdin.read()\n"
                "assert 'UNIQUE_LESSON_SENTINEL_XYZ' not in inp\n"
                "assert '最近二十刀的历史经验全文' not in inp\n"
                "if '上一版输出漏了失败样本' not in inp:\n"
                "    print(json.dumps({'clusters': [{'id': 'c1', 'title': 't1', 'mechanism': 'm1', 'primary_cases': ['1'], 'secondary_cases': [], 'metrics_affected': ['quality'], 'dimension_portrait': {}, 'fixes': {}}], 'notes': 'partial'}))\n"
                "else:\n"
                "    # cover all 1..10\n"
                "    all_ids = [str(i) for i in range(1, 11)]\n"
                "    print(json.dumps({'clusters': [{'id': 'c1', 'title': 't1', 'mechanism': 'm1', 'primary_cases': all_ids, 'secondary_cases': [], 'metrics_affected': ['quality'], 'dimension_portrait': {}, 'fixes': {}}], 'notes': 'full'}))\n",
                encoding="utf-8",
            )
            apo_path = tmp / "p" / "apo.yaml"
            raw_yaml = yaml.safe_load(apo_path.read_text(encoding="utf-8"))
            raw_yaml["cluster"] = {
                "backend": "command",
                "model": "example-model",
                "command": f'"{sys.executable}" "{script}"',
                "timeout_s": 30,
                "max_attempts": 2,
            }
            apo_path.write_text(yaml.safe_dump(raw_yaml, allow_unicode=True), encoding="utf-8")
            old_env = os.environ.pop("APO_LLM_BACKEND", None)
            try:
                cfg_cmd = Config(apo_path)
                ctx_cmd = RunContext.load(cfg_cmd, run_id)
                rep = cluster_run(cfg_cmd, ctx_cmd)
                self.assertEqual(rep["uncovered"], [])
                self.assertEqual(rep["n_clusters"], 1)
                cjson = json.loads((ctx_cmd.apo_dir / "clusters.json").read_text(encoding="utf-8"))
                self.assertEqual(cjson["notes"], "full")
                self.assertEqual(cjson["_meta"]["backend"], "command")
                self.assertEqual(cjson["_meta"]["model"], "example-model")
            finally:
                if old_env is not None:
                    os.environ["APO_LLM_BACKEND"] = old_env
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

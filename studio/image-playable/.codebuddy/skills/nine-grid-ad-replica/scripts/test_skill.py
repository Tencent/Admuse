#!/usr/bin/env python3
"""九图复刻技能包自检。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
GRID_PY = ROOT / "scripts" / "grid_image.py"

_spec = importlib.util.spec_from_file_location("grid_helper", GRID_PY)
grid_helper = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(grid_helper)


def run_grid(*args: str) -> tuple[int, dict]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = grid_helper.main([str(arg) for arg in args])
    text = buffer.getvalue().strip()
    return code, json.loads(text) if text else {}


def run_grid_cwd(cwd: Path, *args: str) -> tuple[int, dict]:
    previous = Path.cwd()
    buffer = io.StringIO()
    try:
        os.chdir(cwd)
        with contextlib.redirect_stdout(buffer):
            code = grid_helper.main([str(arg) for arg in args])
    finally:
        os.chdir(previous)
    text = buffer.getvalue().strip()
    return code, json.loads(text) if text else {}


def parse_frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n"), "SKILL.md 必须以 YAML frontmatter 开头"
    block = text.split("---\n", 2)[1]
    fields: dict[str, str] = {}
    lines = block.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("version:"):
            fields["version"] = line.split(":", 1)[1].strip().strip("'\"")
        elif line.startswith("name:"):
            fields["name"] = line.split(":", 1)[1].strip().strip("'\"")
        elif line.startswith("description:"):
            value = line.split(":", 1)[1].strip()
            if value in {">-", ">", "|", "|-"}:
                value = " ".join(follow.strip() for follow in lines[index + 1:] if follow.startswith("  "))
            fields["description"] = value
    return fields


def make_panel(index: int, size: int = 1024) -> Image.Image:
    palette = [(198, 60, 52), (32, 96, 160), (214, 158, 46), (58, 132, 92),
               (120, 72, 150), (26, 26, 26), (232, 120, 40), (40, 150, 148), (170, 60, 96)]
    image = Image.new("RGB", (size, size), palette[(index - 1) % len(palette)])
    for offset in range(0, size, max(8, size // (index + 10)) * 2):
        step = max(8, size // (index + 10))
        image.paste((245, 245, 240), (offset, offset, min(offset + step, size), min(offset + step, size)))
    return image


PRODUCT_BLOCK = {
    "photos": ["uploads/front.png", "uploads/side.png"],
    "confirmed_views": ["正面", "左前三分之四"],
    "invariants": {
        "silhouette": "矩形机身 18x9x6，12 毫米圆角，平顶",
        "colors": "哑光黑机身，拉丝钢前面板",
        "controls": "一个触控面板，四个图标横向排列，前下方出水口",
        "branding": "下中部 8 毫米银色 AQUA 字样"
    },
    "unconfirmed": ["背面", "底部"],
}


def display_rows(canvas_reuse=True) -> list[list[dict[str, str]]]:
    rows = [
        [{"path": f"outputs/nine-grid-ad-replica/G{row * 3 + col + 1}.png", "kind": "image"} for col in range(3)]
        for row in range(3)
    ]
    if canvas_reuse:
        rows[1][1]["path"] = "outputs/nine-grid-ad-replica/G1.png"
        rows[2][2]["path"] = "outputs/nine-grid-ad-replica/G1.png"
    return rows


def base_plan() -> dict:
    return {
        "ref_image": "uploads/reference-grid.png",
        "anchor_cell": 1,
        "product": PRODUCT_BLOCK,
        "cells": [
            {
                "cell": i,
                "role": "主视觉" if i == 1 else "卖点",
                "function": "承接主商品曝光" if i == 1 else "说明第 %d 个卖点" % i,
                "ref_cell": f"r{(i-1)//3+1}c{(i-1)%3+1}",
                "structure_basis": "重复组首格或副本" if i in (1, 5, 9) else "切图组或独立格",
            }
            for i in range(1, 10)
        ],
        "groups": [
            {"id": "D1", "type": "duplicate", "cells": [1, 5, 9], "shared_path": "outputs/nine-grid-ad-replica/G1.png", "rationale": "同一标题模板与商品姿势，可互换"},
            {"id": "S1", "type": "span", "cells": [7, 8], "rationale": "背景与道具在横向两格连续"},
        ],
        "structure_review": {
            "reviewed": True,
            "interchangeable_sets": [[1, 5, 9]],
            "continuous_spans": [[7, 8]],
            "no_duplicate_reason": "",
            "no_span_reason": ""
        },
        "show_media": {
            "tool": "mcp__adcreativebuddy-tools__show_media",
            "runtime_alias": "mcp__adcreativebuddy-tools__show_media",
            "rows": display_rows(True),
        }
    }


def write_plan(path: Path, plan: dict | None = None) -> Path:
    path.write_text(json.dumps(plan or base_plan(), ensure_ascii=False), encoding="utf-8")
    return path


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.skill = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.frontmatter = parse_frontmatter(self.skill)
        self.references_text = "\n".join(
            (ROOT / name).read_text(encoding="utf-8")
            for name in (
                "references/product-identity-lock.md",
                "references/prompt-patterns.md",
                "references/local-processing.md",
            )
        )

    def test_frontmatter_and_versions(self):
        self.assertRegex(self.frontmatter["name"], r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
        self.assertTrue(self.frontmatter["description"])
        self.assertRegex(self.frontmatter["description"], r"[\u4e00-\u9fff]")
        self.assertEqual(self.frontmatter["version"], "3.5.4")
        meta = json.loads((ROOT / "_meta.json").read_text(encoding="utf-8"))
        evals = json.loads((ROOT / "evals.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["version"], "3.5.4")
        self.assertEqual(evals["skill_version"], "3.5.4")

    def test_skill_is_best_practice_shaped(self):
        self.assertLess(len(self.skill.splitlines()), 180)
        self.assertIn("用于", self.frontmatter["description"])
        self.assertIn("不用于", self.frontmatter["description"])
        for heading in ("# 九图爆款复刻", "## 固定规则", "## 进度播报", "## 工作流", "## 一层参考", "## 停止条件"):
            self.assertIn(heading, self.skill)
        references = set(re.findall(r"references/[a-z0-9-]+\.md", self.skill))
        self.assertEqual(len(references), 3)
        for relative in references:
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_runtime_contract(self):
        for token in (
            "mcp__adcreativebuddy-tools__image_generate", "mcp__adcreativebuddy-tools__show_media",
            "mcp__adcreativebuddy-tools__run_skill_script", "锚点 1 次", "input_images",
            "任务 = 单格 | 重复组 | 切图组", "reference_applied",
            "交付完成", "预览视觉结果", "画布展示",
            "磁盘 `/workspace/outputs/nine-grid-ad-replica/` 恰好有", "副本路径不得进入", "逐格字节复制",
            "按行优先顺序", "互不重复", "/workspace/work/nine-grid-ad-replica/nine-grid-preview.png",
            "不生成用户可见的 `nine-grid.png`",
        ):
            self.assertIn(token, self.skill)
        self.assertNotIn("不要求九个格位各自对应一个物理文件", self.skill)
        self.assertNotIn("不得把共用图复制成多张文件", self.skill)
        self.assertNotIn("九个文件（G1–G9）+ 一张拼图。", self.skill)

    def test_progress_updates_and_canvas_delivery(self):
        for label in ("输入已确认", "拆解完成", "锚点提交", "锚点结果", "批量提交", "等待中", "物化完成", "预览视觉结果", "画布展示", "交付完成", "定向重生成"):
            self.assertIn(label, self.skill)
        self.assertIn("定向重生成", self.skill)

    def test_eval_cases_are_complete(self):
        evals = json.loads((ROOT / "evals.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(evals["evals"]), 10)
        for case in evals["evals"]:
            self.assertTrue(case["prompt"] and case["expected_output"])
            for relative in case.get("files", []):
                self.assertTrue((ROOT / relative).is_file(), relative)

    def test_cli_entrypoint(self):
        result = subprocess.run([sys.executable, str(GRID_PY), "--help"], capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stderr)
        for command in ("plan", "regen", "normalize", "copy", "preview", "show", "slice"):
            self.assertIn(command, result.stdout)
        self.assertNotIn("compose", result.stdout)


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_plan_separates_delivery_and_canvas_paths(self):
        path = write_plan(self.dir / "plan.json")
        code, payload = run_grid("plan", "--spec", str(path), "--strict")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["generation_task_count"], 6)
        self.assertEqual(payload["mcp_phase_1_variants"], 1)
        self.assertEqual(payload["mcp_phase_2_variants"], 5)
        self.assertEqual(payload["delivery_paths"], [f"outputs/nine-grid-ad-replica/G{i}.png" for i in range(1, 10)])
        rows = payload["show_media_rows"]
        self.assertEqual(rows[0][0]["path"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(rows[1][1]["path"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(rows[2][2]["path"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(rows[2][0]["path"], "outputs/nine-grid-ad-replica/G7.png")
        self.assertEqual(rows[2][1]["path"], "outputs/nine-grid-ad-replica/G8.png")
        self.assertEqual(payload["copy_plan"][0]["src"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(payload["copy_plan"][0]["out"], ["outputs/nine-grid-ad-replica/G5.png", "outputs/nine-grid-ad-replica/G9.png"])
        self.assertEqual(payload["slice_plan"][0]["out"], ["outputs/nine-grid-ad-replica/G7.png", "outputs/nine-grid-ad-replica/G8.png"])
        canvas_paths = [cell["path"] for row in rows for cell in row]
        self.assertNotIn("outputs/nine-grid-ad-replica/G5.png", canvas_paths)
        self.assertNotIn("outputs/nine-grid-ad-replica/G9.png", canvas_paths)

    def test_duplicate_copy_path_must_not_enter_canvas(self):
        plan = base_plan()
        plan["show_media"]["rows"][1][1]["path"] = "outputs/nine-grid-ad-replica/G5.png"
        code, payload = run_grid("plan", "--spec", str(write_plan(self.dir / "bad-reuse.json", plan)), "--strict")
        self.assertEqual(code, 1)
        self.assertTrue(any("show_media.rows" in error or "副本路径" in error for error in payload["errors"]))

    def test_shared_path_must_be_first_cell(self):
        plan = base_plan()
        plan["groups"][0]["shared_path"] = "outputs/nine-grid-ad-replica/G5.png"
        code, payload = run_grid("plan", "--spec", str(write_plan(self.dir / "bad-shared.json", plan)), "--strict")
        self.assertEqual(code, 1)
        self.assertTrue(any("首格路径" in error for error in payload["errors"]))

    def test_whole_image_reference_and_mandatory_structure_fields(self):
        plan = base_plan()
        plan["ref_image"] = "work/nine-grid-ad-replica/ref-cells/ref-1.png"
        code, payload = run_grid("plan", "--spec", str(write_plan(self.dir / "cropped.json", plan)), "--strict")
        self.assertEqual(code, 1)
        self.assertTrue(any("裁切路径" in error for error in payload["errors"]))
        for field in ("function", "structure_basis"):
            invalid = base_plan()
            del invalid["cells"][0][field]
            code, payload = run_grid("plan", "--spec", str(write_plan(self.dir / f"missing-{field}.json", invalid)), "--strict")
            self.assertEqual(code, 1)
            self.assertTrue(any(field in error for error in payload["errors"]))

    def test_structure_review_must_be_explicit(self):
        for key in ("reviewed", "no_duplicate_reason", "no_span_reason"):
            plan = base_plan()
            plan["structure_review"]["interchangeable_sets"] = []
            plan["structure_review"]["continuous_spans"] = []
            plan["groups"] = []
            plan["show_media"]["rows"] = display_rows(False)
            if key == "reviewed":
                plan["structure_review"]["reviewed"] = False
            else:
                plan["structure_review"][key] = ""
            code, payload = run_grid("plan", "--spec", str(write_plan(self.dir / f"review-{key}.json", plan)), "--strict")
            self.assertEqual(code, 1, key)
            self.assertTrue(any(key in error for error in payload["errors"]), (key, payload))


class RegenTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.plan = write_plan(self.dir / "plan.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_targeted_regeneration_is_partial(self):
        code, payload = run_grid("regen", "--spec", str(self.plan), "--cells", "3,7", "--confirm-group-scope")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["requested_cells"], [3, 7])
        self.assertEqual(payload["affected_cells"], [3, 7, 8])
        self.assertIn("outputs/nine-grid-ad-replica/G3.png", payload["affected_paths"])
        self.assertIn("outputs/nine-grid-ad-replica/G7.png", payload["affected_paths"])
        self.assertIn("outputs/nine-grid-ad-replica/G8.png", payload["affected_paths"])
        self.assertFalse(payload["anchor_asset_regenerated"])

    def test_duplicate_regen_includes_copy_plan(self):
        code, payload = run_grid("regen", "--spec", str(self.plan), "--cells", "5", "--confirm-group-scope", "--strict")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["affected_cells"], [1, 5, 9])
        self.assertEqual(payload["shared_paths"], ["outputs/nine-grid-ad-replica/G1.png"])
        self.assertEqual(payload["copy_plan"][0]["out"], ["outputs/nine-grid-ad-replica/G5.png", "outputs/nine-grid-ad-replica/G9.png"])

    def test_group_scope_requires_explicit_confirmation(self):
        code, payload = run_grid("regen", "--spec", str(self.plan), "--cells", "7")
        self.assertEqual(code, 0, payload)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["impact_requires_confirmation"])
        code, payload = run_grid("regen", "--spec", str(self.plan), "--cells", "7", "--confirm-group-scope", "--strict")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["affected_cells"], [7, 8])

    def test_full_grid_and_empty_selection_rejected(self):
        for cells in ("", "1,2,3,4,5,6,7,8,9"):
            code, payload = run_grid("regen", "--spec", str(self.plan), "--cells", cells, "--strict")
            self.assertEqual(code, 1, cells)
            self.assertFalse(payload["ok"])


class ImageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.outputs = self.dir / "outputs" / "nine-grid-ad-replica"
        self.work = self.dir / "work" / "nine-grid-ad-replica"
        self.outputs.mkdir(parents=True)
        self.work.mkdir(parents=True)
        self.plan_path = write_plan(self.dir / "plan.json")
        for index in range(1, 10):
            make_panel(index).save(self.outputs / f"G{index}.png")

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_and_show_use_nine_delivery_files(self):
        preview_path = self.work / "nine-grid-preview.png"
        code, payload = run_grid_cwd(
            self.dir, "preview", "--spec", "plan.json", "--dir", "outputs/nine-grid-ad-replica", "--out", "work/nine-grid-ad-replica/nine-grid-preview.png"
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["size"], [3072, 3072])
        self.assertFalse(payload["deliverable"])
        with Image.open(preview_path) as handle:
            self.assertEqual(handle.size, (3072, 3072))

        code, payload = run_grid_cwd(self.dir, "show", "--spec", "plan.json", "--dir", "outputs/nine-grid-ad-replica")
        self.assertEqual(code, 0, payload)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["tool"], "mcp__adcreativebuddy-tools__show_media")
        self.assertEqual(payload["rows"][1][1]["path"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(payload["rows"][2][2]["path"], "outputs/nine-grid-ad-replica/G1.png")
        self.assertEqual(payload["delivery_paths"], [f"outputs/nine-grid-ad-replica/G{i}.png" for i in range(1, 10)])
        self.assertFalse((self.outputs / "nine-grid.png").exists())

    def test_copy_creates_disk_copies_and_rejects_wrong_group(self):
        code, payload = run_grid_cwd(
            self.dir, "copy", "--spec", "plan.json", "--group", "D1", "--src", "outputs/nine-grid-ad-replica/G1.png",
            "--out", "outputs/nine-grid-ad-replica/G5.png", "--out", "outputs/nine-grid-ad-replica/G9.png",
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["canvas_paths"], ["outputs/nine-grid-ad-replica/G1.png"])
        self.assertTrue((self.outputs / "G5.png").is_file())
        self.assertTrue((self.outputs / "G9.png").is_file())
        code, payload = run_grid_cwd(
            self.dir, "copy", "--spec", "plan.json", "--group", "S1", "--src", "outputs/nine-grid-ad-replica/G1.png",
            "--out", "outputs/nine-grid-ad-replica/G7.png", "--out", "outputs/nine-grid-ad-replica/G8.png",
        )
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])

    def test_slice_outputs_independent_paths_and_rejects_wrong_aspect(self):
        span = self.work / "span-r1.png"
        Image.new("RGB", (900, 450), "white").save(span)
        code, payload = run_grid_cwd(
            self.dir, "slice", "--spec", "plan.json", "--group", "S1", "--image", "work/nine-grid-ad-replica/span-r1.png",
            "--cells", "7,8", "--out", "outputs/nine-grid-ad-replica/G7.png", "--out", "outputs/nine-grid-ad-replica/G8.png",
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["files"], ["outputs/nine-grid-ad-replica/G7.png", "outputs/nine-grid-ad-replica/G8.png"])
        Image.new("RGB", (900, 600), "white").save(span)
        code, payload = run_grid_cwd(
            self.dir, "slice", "--spec", "plan.json", "--group", "S1", "--image", "work/nine-grid-ad-replica/span-r1.png",
            "--cells", "7,8", "--out", "outputs/nine-grid-ad-replica/G7.png", "--out", "outputs/nine-grid-ad-replica/G8.png",
        )
        self.assertEqual(code, 1)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Offline unit tests for admuse-image tokenhub_image.py, grid_image.py, and persona_nine.py."""
from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import os
import struct
import tempfile
import unittest
import urllib.error
import zlib
from pathlib import Path
from typing import Any
from unittest import mock

BUNDLE_ROOT = Path(__file__).resolve().parent.parent
TOKENHUB_PY = BUNDLE_ROOT / "scripts" / "tokenhub_image.py"
GRID_PY = BUNDLE_ROOT / "skills" / "nine-grid-ad-replica" / "scripts" / "grid_image.py"


def _load_module(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tokenhub_image = _load_module("tokenhub_image", TOKENHUB_PY)
grid_image = _load_module("grid_image", GRID_PY)


def _make_tiny_png(width: int = 8, height: int = 6, color: tuple[int, int, int] = (200, 80, 40)) -> bytes:
    """Create a valid minimal RGB PNG using pure stdlib (no Pillow required)."""
    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    row = b"\x00" + bytes(color) * width
    raw = zlib.compress(row * height)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", raw) + _chunk(b"IEND", b"")


class _FakeHTTPResponse:
    def __init__(self, body: bytes | dict[str, Any], headers: dict[str, str] | None = None) -> None:
        self._body = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHTTPResponse:  # noqa: PYI034
        return self

    def __exit__(self, *exc: object) -> bool:
        return False


def _http_error(url: str, code: int, body: dict[str, Any] | str, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    raw = json.dumps(body).encode("utf-8") if isinstance(body, dict) else body.encode("utf-8")
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs=headers or {}, fp=io.BytesIO(raw))


class TokenHubImageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.png_bytes = _make_tiny_png(32, 24)
        self.b64_png = base64.b64encode(self.png_bytes).decode("ascii")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_aspect_ratio_normalization(self) -> None:
        self.assertEqual(tokenhub_image.normalize_image_size("1:1", "hy-image-v3.5-preview"), "1536x1536")
        self.assertEqual(tokenhub_image.normalize_image_size("3:4", "hy-image-v3.5-preview"), "1344x1792")
        self.assertEqual(tokenhub_image.normalize_image_size("4:3", "hy-image-v3.5-preview"), "1792x1344")
        self.assertEqual(tokenhub_image.normalize_image_size("16:9", "hy-image-v3.5-preview"), "1920x1080")
        self.assertEqual(tokenhub_image.normalize_image_size("9:16", "hy-image-v3.5-preview"), "1080x1920")
        self.assertEqual(tokenhub_image.normalize_image_size("2:1", "hy-image-v3.5-preview"), "2176x1088")
        self.assertEqual(tokenhub_image.normalize_image_size("3:4", "hidream-image-o1-1.5"), "1728x2304")
        self.assertEqual(tokenhub_image.normalize_image_size("16:9", "gpt-image-1"), "1536x1024")
        self.assertEqual(tokenhub_image.normalize_image_size("9:16", "gpt-image-1"), "1024x1536")
        self.assertEqual(tokenhub_image.normalize_image_size("1:1", "gpt-image-1"), "1024x1024")

    def test_probe_image_dimensions_stdlib(self) -> None:
        self.assertEqual(tokenhub_image.probe_image_dimensions(self.png_bytes), (32, 24))
        # Minimal SOF0 JPEG header (width=640, height=480)
        sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 480, 640, 3) + b"\x00" * 3
        fake_jpg = b"\xff\xd8" + sof0 + b"\xff\xd9"
        self.assertEqual(tokenhub_image.probe_image_dimensions(fake_jpg), (640, 480))
        # Minimal VP8X WebP header (width=300, height=200)
        vp8x_payload = b"\x00\x00\x00\x00" + (299).to_bytes(3, "little") + (199).to_bytes(3, "little")
        fake_webp = b"RIFF" + struct.pack("<I", 22) + b"WEBP" + b"VP8X" + struct.pack("<I", 10) + vp8x_payload
        self.assertEqual(tokenhub_image.probe_image_dimensions(fake_webp), (300, 200))

    def test_tokenhub_t2i_hy_image(self) -> None:
        captured: list[tuple[str, dict[str, Any]]] = []

        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            captured.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeHTTPResponse({"choices": [{"delta": {"image": {"b64_json": self.b64_png}}}]})

        out_path = self.dir / "out" / "t2i.png"
        env = {"TOKENHUB_API_KEY": "th-test-key"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            receipt = tokenhub_image.generate_image(
                prompt="studio perfume bottle",
                output=out_path,
                aspect_ratio="3:4",
                retries=0,
            )

        self.assertTrue(receipt["ok"])
        self.assertTrue(receipt["image_valid"])
        self.assertEqual(receipt["provider"], "tokenhub")
        self.assertEqual(receipt["model"], "hy-image-v3.5-preview")
        self.assertEqual(receipt["size"], "1344x1792")
        self.assertEqual(receipt["actual_width"], 32)
        self.assertEqual(receipt["actual_height"], 24)
        self.assertEqual(receipt["reference_count"], 0)
        self.assertFalse(receipt["reference_applied"])
        self.assertTrue(out_path.is_file())
        self.assertEqual(len(captured), 1)
        url, body = captured[0]
        self.assertTrue(url.endswith("/wand/hunyuan-image/v35-generation"))
        self.assertEqual(body["size"], "1344x1792")
        self.assertEqual(len(body["messages"][0]["content"]), 1)

    def test_tokenhub_1ref_and_multiref_i2i(self) -> None:
        ref1 = self.dir / "product.png"
        ref2 = self.dir / "reference.png"
        ref1.write_bytes(_make_tiny_png(10, 10, (10, 20, 30)))
        ref2.write_bytes(_make_tiny_png(12, 12, (40, 50, 60)))

        captured: list[dict[str, Any]] = []

        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            captured.append(json.loads(req.data.decode("utf-8")))
            return _FakeHTTPResponse({"choices": [{"delta": {"images": [{"source": "generate", "b64_json": self.b64_png}]}}]})

        env = {"TOKENHUB_API_KEY": "th-test-key"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r1 = tokenhub_image.generate_image(
                prompt="anchor product",
                output=self.dir / "anchor.png",
                aspect_ratio="1:1",
                refs=[str(ref1)],
                retries=0,
            )
            r2 = tokenhub_image.generate_image(
                prompt="replicate grid cell",
                output=self.dir / "cell.png",
                aspect_ratio="1:1",
                refs=[str(ref1), str(ref2), "https://example.com/extra.png"],
                retries=0,
            )

        self.assertEqual(r1["reference_count"], 1)
        self.assertTrue(r1["reference_applied"])
        self.assertEqual(r1["mode"], "image_edit")
        self.assertEqual(len(captured[0]["messages"][0]["content"]), 2)
        self.assertTrue(captured[0]["messages"][0]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))

        self.assertEqual(r2["reference_count"], 3)
        self.assertTrue(r2["reference_applied"])
        self.assertEqual(len(captured[1]["messages"][0]["content"]), 4)
        self.assertEqual(captured[1]["messages"][0]["content"][3]["image_url"]["url"], "https://example.com/extra.png")

    def test_tokenhub_other_families_hidream_seedream_minimax(self) -> None:
        ref1 = self.dir / "ref.png"
        ref1.write_bytes(self.png_bytes)
        calls: list[tuple[str, dict[str, Any]]] = []

        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            if req.full_url.startswith("https://cdn.example.com/"):
                return _FakeHTTPResponse(self.png_bytes)
            calls.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeHTTPResponse({"data": [{"url": "https://cdn.example.com/gen.png"}]})

        env = {"TOKENHUB_API_KEY": "th-test-key"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r_hi = tokenhub_image.generate_image(
                prompt="edit hi", output=self.dir / "hi.png", aspect_ratio="3:4", refs=[str(ref1)], model="hidream-image-o1-1.5", retries=0
            )
            r_sd = tokenhub_image.generate_image(
                prompt="edit sd", output=self.dir / "sd.png", aspect_ratio="16:9", refs=[str(ref1)], model="seedream-image-v5.5", retries=0
            )
            r_mm = tokenhub_image.generate_image(
                prompt="edit mm", output=self.dir / "mm.png", aspect_ratio="4:3", refs=[str(ref1)], model="minimax-image-h3", retries=0
            )

        self.assertEqual(r_hi["model"], "hidream-image-o1-1.5-edit")
        self.assertTrue(calls[0][0].endswith("/wand/hidream-image/images/edits"))
        self.assertEqual(calls[0][1]["size"], "1728x2304")

        self.assertTrue(calls[1][0].endswith("/wand/si-image/generation"))
        self.assertEqual(calls[1][1]["size"], "2560x1440")
        self.assertTrue(r_sd["reference_applied"])

        self.assertTrue(calls[2][0].endswith("/wand/minimax-image/edits"))
        self.assertEqual(calls[2][1]["aspect_ratio"], "4:3")
        self.assertEqual(calls[2][1]["area"], "2K")
        self.assertNotIn("size", calls[2][1])
        self.assertTrue(r_mm["reference_applied"])

    def test_http_402_and_429_handling(self) -> None:
        env = {"TOKENHUB_API_KEY": "th-test-key"}
        err_402 = _http_error(
            "https://tokenhub.tencentmaas.com/v1/wand/hunyuan-image/v35-generation",
            402,
            {"error": {"code": "ModelNotActivated", "message": "model not enabled"}},
        )
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("urllib.request.urlopen", side_effect=err_402),
            self.assertRaises(tokenhub_image.ImageAPIError) as ctx,
        ):
            tokenhub_image.generate_image(prompt="x", output=self.dir / "a.png", retries=0)
        self.assertEqual(ctx.exception.status_code, 402)
        self.assertIn("https://console.cloud.tencent.com/tokenhub", str(ctx.exception))

        # HTTP 429 succeeds on retry after one rate-limit response
        attempts = {"n": 0}

        def flaky_429(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise _http_error(req.full_url, 429, {"error": {"message": "too many requests"}}, headers={"Retry-After": "1"})
            return _FakeHTTPResponse({"choices": [{"delta": {"image": {"b64_json": self.b64_png}}}]})

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("urllib.request.urlopen", side_effect=flaky_429),
            mock.patch("time.sleep") as sleep_mock,
        ):
            receipt = tokenhub_image.generate_image(prompt="retry me", output=self.dir / "b.png", retries=1)
        self.assertTrue(receipt["ok"])
        self.assertEqual(attempts["n"], 2)
        sleep_mock.assert_called_once()

    def test_openai_fallback_t2i_and_multiref_edit_and_404_fallback(self) -> None:
        ref1 = self.dir / "r1.png"
        ref2 = self.dir / "r2.png"
        ref1.write_bytes(self.png_bytes)
        ref2.write_bytes(self.png_bytes)

        seen_urls: list[str] = []
        seen_bodies: list[bytes] = []

        def fake_openai(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            seen_urls.append(req.full_url)
            seen_bodies.append(req.data)
            return _FakeHTTPResponse({"data": [{"b64_json": self.b64_png}]})

        env = {"OPENAI_API_KEY": "test-openai-placeholder"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", side_effect=fake_openai):
            r_t2i = tokenhub_image.generate_image(prompt="bottle", output=self.dir / "o1.png", aspect_ratio="1:1", retries=0)
            r_edit = tokenhub_image.generate_image(
                prompt="merge refs", output=self.dir / "o2.png", aspect_ratio="16:9", refs=[str(ref1), str(ref2)], retries=0
            )

        self.assertEqual(r_t2i["provider"], "openai")
        self.assertEqual(r_t2i["model"], "gpt-image-1")
        self.assertTrue(seen_urls[0].endswith("/images/generations"))

        self.assertTrue(seen_urls[1].endswith("/images/edits"))
        self.assertTrue(r_edit["reference_applied"])
        self.assertFalse(r_edit["fallback_used"])
        self.assertIn(b'name="image[]"', seen_bodies[1])

        # When /images/edits returns 404, gracefully fall back to /images/generations
        def fake_openai_no_edit(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del timeout
            if req.full_url.endswith("/images/edits"):
                raise _http_error(req.full_url, 404, {"error": {"message": "endpoint not found"}})
            return _FakeHTTPResponse({"data": [{"b64_json": self.b64_png}]})

        with mock.patch.dict(os.environ, env, clear=True), mock.patch("urllib.request.urlopen", side_effect=fake_openai_no_edit):
            r_fb = tokenhub_image.generate_image(
                prompt="fallback", output=self.dir / "o3.png", refs=[str(ref1)], retries=0
            )
        self.assertTrue(r_fb["ok"])
        self.assertFalse(r_fb["reference_applied"])
        self.assertTrue(r_fb["fallback_used"])
        self.assertEqual(r_fb["mode"], "prompt_only")

    def test_cli_json_output_success_and_error(self) -> None:
        buf = io.StringIO()
        out_path = self.dir / "cli.png"
        env = {"TOKENHUB_API_KEY": "th-test-key"}

        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHTTPResponse:
            del req, timeout
            return _FakeHTTPResponse({"choices": [{"delta": {"image": {"b64_json": self.b64_png}}}]})

        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("urllib.request.urlopen", side_effect=fake_urlopen),
            contextlib.redirect_stdout(buf),
        ):
            code = tokenhub_image.main(["--prompt", "hello", "--output", str(out_path), "--aspect-ratio", "1:1", "--json"])
        self.assertEqual(code, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["actual_width"], 32)

        buf_err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(buf_err):
            code_err = tokenhub_image.main(["--prompt", "hello", "--output", str(out_path), "--json"])
        self.assertEqual(code_err, 1)
        parsed_err = json.loads(buf_err.getvalue())
        self.assertFalse(parsed_err["ok"])
        self.assertIn("TOKENHUB_API_KEY", parsed_err["error"])


class GridImageStandaloneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _plan(self, tool: str | None = "local") -> dict[str, Any]:
        rows = [
            [{"path": f"outputs/nine-grid-ad-replica/G{r * 3 + c + 1}.png", "kind": "image"} for c in range(3)]
            for r in range(3)
        ]
        rows[1][1]["path"] = "outputs/nine-grid-ad-replica/G1.png"
        rows[2][2]["path"] = "outputs/nine-grid-ad-replica/G1.png"
        show_media: dict[str, Any] = {"rows": rows}
        if tool is not None:
            show_media["tool"] = tool
        return {
            "ref_image": "inputs/ref-grid.png",
            "anchor_cell": 1,
            "product": {
                "photos": ["inputs/front.png"],
                "confirmed_views": ["正面"],
                "invariants": {
                    "silhouette": "圆柱瓶身",
                    "colors": "奶白磨砂瓶身与金色瓶盖",
                    "controls": "按压泵头",
                    "branding": "瓶身居中 LUMI 字样",
                },
            },
            "cells": [
                {
                    "cell": i,
                    "role": "主视觉" if i == 1 else "卖点展示",
                    "function": f"格位 {i} 展示",
                    "ref_cell": f"r{(i - 1) // 3 + 1}c{(i - 1) % 3 + 1}",
                    "structure_basis": "重复组" if i in (1, 5, 9) else "切图或独立格",
                }
                for i in range(1, 10)
            ],
            "groups": [
                {
                    "id": "D1",
                    "type": "duplicate",
                    "cells": [1, 5, 9],
                    "shared_path": "outputs/nine-grid-ad-replica/G1.png",
                    "rationale": "相同构图模板",
                },
                {
                    "id": "S1",
                    "type": "span",
                    "cells": [7, 8],
                    "rationale": "横向两格连续",
                },
            ],
            "structure_review": {
                "reviewed": True,
                "interchangeable_sets": [[1, 5, 9]],
                "continuous_spans": [[7, 8]],
                "no_duplicate_reason": "",
                "no_span_reason": "",
            },
            "show_media": show_media,
        }

    def test_validate_plan_accepts_standalone_and_mcp_tools(self) -> None:
        for tool in ("local", "host_native", "tokenhub_cli", "", None, "mcp__adcreativebuddy-tools__show_media"):
            res = grid_image.validate_plan(self._plan(tool))
            self.assertTrue(res["ok"], (tool, res["errors"]))

        bad = grid_image.validate_plan(self._plan("unknown_custom_tool"))
        self.assertFalse(bad["ok"])
        self.assertTrue(any("plan.show_media.tool" in err for err in bad["errors"]))

    def test_end_to_end_normalize_copy_slice_preview_show(self) -> None:
        from PIL import Image

        plan_path = self.dir / "work" / "nine-grid-ad-replica" / "plan.json"
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(self._plan("local"), ensure_ascii=False), encoding="utf-8")

        raw_sq = self.dir / "work" / "nine-grid-ad-replica" / "raw-sq.png"
        Image.new("RGB", (512, 512), (220, 140, 90)).save(raw_sq)
        raw_span = self.dir / "work" / "nine-grid-ad-replica" / "raw-span.png"
        Image.new("RGB", (1024, 512), (90, 160, 210)).save(raw_span)

        prev_cwd = Path.cwd()
        try:
            os.chdir(self.dir)
            for cell in (1, 2, 3, 4, 6):
                res = grid_image.normalize(raw_sq, [Path(f"outputs/nine-grid-ad-replica/G{cell}.png")])
                self.assertTrue(res["ok"])
            res_copy = grid_image.copy_group(
                plan_path,
                "D1",
                "outputs/nine-grid-ad-replica/G1.png",
                [Path("outputs/nine-grid-ad-replica/G5.png"), Path("outputs/nine-grid-ad-replica/G9.png")],
            )
            self.assertTrue(res_copy["ok"])
            res_slice = grid_image.slice_span(
                plan_path,
                "S1",
                raw_span,
                [7, 8],
                [Path("outputs/nine-grid-ad-replica/G7.png"), Path("outputs/nine-grid-ad-replica/G8.png")],
            )
            self.assertTrue(res_slice["ok"])
            res_prev = grid_image.preview(
                plan_path,
                "outputs/nine-grid-ad-replica",
                "work/nine-grid-ad-replica/nine-grid-preview.png",
            )
            self.assertEqual(res_prev["size"], [3072, 3072])
            res_show = grid_image.show(plan_path, "outputs/nine-grid-ad-replica")
            self.assertTrue(res_show["ok"])
            self.assertEqual(res_show["tool"], "local")
        finally:
            os.chdir(prev_cwd)


class ImageBundleAndPersonaNineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_bundle_and_five_subskills_frontmatter(self) -> None:
        root_skill = (BUNDLE_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(root_skill.startswith("---\n"))
        self.assertIn("name: admuse-image\n", root_skill)

        expected_subskills = [
            "nine-grid-ad-replica",
            "ad-image-replica",
            "ad-ecommerce-set",
            "ad-multi-ratio",
            "persona-nine",
        ]
        for slug in expected_subskills:
            skill_md = BUNDLE_ROOT / "skills" / slug / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"Missing {skill_md}")
            text = skill_md.read_text(encoding="utf-8")
            self.assertTrue(text.startswith("---\n"), f"{slug} missing frontmatter")
            self.assertIn(f"name: {slug}\n", text)
            self.assertIn(f"skills/{slug}/SKILL.md", root_skill)

    def test_persona_nine_standalone_strategy_plan_preview_show(self) -> None:
        from PIL import Image

        persona_py = BUNDLE_ROOT / "skills" / "persona-nine" / "scripts" / "persona_nine.py"
        persona_mod = _load_module("persona_nine", persona_py)

        strategy = {
            "source": "user",
            "product_summary": "冷萃黑咖啡浓缩液，零糖低卡，便携杯装",
            "signals": [{"type": "规格与包装", "quote": "便携小杯装", "implies": "通勤即饮"}],
            "candidates": [],
            "persona_count_reason": "用户指定 1 个主力人群",
            "personas": [
                {
                    "persona_id": "persona_1",
                    "name": "早起通勤的咖啡党",
                    "role": "主力",
                    "confidence": "高",
                    "purchase_reason": "早晨赶时间也能十秒冲出冰美式",
                    "evidence": [{"source": "规格", "quote": "便携小杯装"}],
                    "profile": "25-35岁都市上班族，每天早起需要提神",
                    "motives_pain_points": ["早高峰没空排队买咖啡"],
                    "selling_points": [
                        {"point": "冷萃便携杯装", "pitch": "撕开倒进冰水十秒出品"},
                        {"point": "零糖配方", "pitch": "日常饮用无负担"},
                        {"point": "浓醇风味", "pitch": "像现磨冰美式一样顺滑"},
                    ],
                    "hook": {"headline_direction": "十秒自制冰美式", "visual_impact": "早高峰手握冰杯特写"},
                    "scenes_people": {"scenes": ["清晨餐桌", "办公工位"], "people": "28岁短发女白领，米色衬衫"},
                    "visual_tone": "通透晨光与冷色调冰咖质感",
                    "copy_tone": {"style": "利落轻快", "example": "十秒自制冰美式"},
                    "purchase_concerns": [{"concern": "担心溶解慢", "resolve": "冷水即溶特写"}],
                    "trust_evidence": [],
                    "buyer_vs_user": {"differs": False, "buyer": "上班族", "user": "上班族"},
                    "taboos": ["不要出现熬夜疲惫或医院场景"],
                    "visual_signature": {
                        "people": "28岁短发女白领，米色衬衫",
                        "setting": "清晨阳光斜照的简洁办公桌",
                        "props": ["透明玻璃冰杯", "笔记本电脑"],
                        "palette": "冷白、琥珀咖与原木浅棕",
                    },
                    "differentiator": "主打早起通勤十秒冰美式场景与清爽办公视觉",
                    "price_hook": {"angle": "品质日常感", "note": "随时随地拥有咖啡馆风味"},
                }
            ],
        }
        strat_res = persona_mod.check_strategy(strategy, personas_count=1)
        self.assertTrue(strat_res["ok"], strat_res["issues"])

        cells = []
        for idx in range(1, 10):
            has_copy = idx in (1, 2, 3)
            main_copy = {1: "十秒自制冰美式", 2: "冷水即溶不结块", 3: "零糖畅饮无负担"}.get(idx, "")
            prompt_tail = f"画面排版主文案「{main_copy}」" if has_copy else "画面不添加任何排版文字"
            cells.append(
                {
                    "cell": idx,
                    "role": "钩子首图" if idx == 1 else f"卖点展开{idx}",
                    "person": "28岁短发女白领，米色衬衫" if idx <= 5 else "无",
                    "scene": "清晨阳光斜照的简洁办公桌",
                    "copy": {"main": main_copy, "sub": ""},
                    "refs": ["inputs/coffee.png"],
                    "prompt": f"独立方形商品摄影，冷萃咖啡小杯与冰杯置于办公桌，{prompt_tail}。",
                }
            )
        plan = {
            "persona_id": "persona_1",
            "persona_name": "早起通勤的咖啡党",
            "product_images": ["inputs/coffee.png"],
            "layout_reference": "",
            "adjustments": ["首图突出早晨办公桌冰杯冲调动作"],
            "cells": cells,
        }
        plan_res = persona_mod.check_plan(plan)
        self.assertTrue(plan_res["ok"], plan_res["issues"])

        prev_cwd = Path.cwd()
        try:
            os.chdir(self.dir)
            out_dir = Path("outputs/persona-nine/persona_1")
            out_dir.mkdir(parents=True, exist_ok=True)
            for idx in range(1, 10):
                Image.new("RGB", (256, 256), (40 + idx * 15, 110, 170)).save(out_dir / f"G{idx}.png")
            prev_res = persona_mod.cmd_preview("outputs/persona-nine/persona_1", "work/persona-nine/persona_1/preview.png")
            self.assertTrue(prev_res["ok"])
            self.assertTrue(Path("work/persona-nine/persona_1/preview.png").is_file())
            show_res = persona_mod.cmd_show("outputs/persona-nine/persona_1")
            self.assertTrue(show_res["ok"])
            self.assertEqual(show_res["missing_cells"], [])
            self.assertEqual(len(show_res["rows"]), 3)
        finally:
            os.chdir(prev_cwd)


if __name__ == "__main__":
    unittest.main(verbosity=2)

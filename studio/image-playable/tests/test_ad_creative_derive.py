"""ad-creative-derive 统一重构 Skill 完整单元测试。"""
from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / ".codebuddy" / "skills" / "ad-creative-derive"
SCRIPT = SKILL_DIR / "scripts" / "creative.py"
LIB_DIR = SKILL_DIR / "scripts" / "_lib"

if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))

try:
    from PIL import Image, ImageDraw  # noqa: F401
    HAS_PIL = True
except ImportError:
    HAS_PIL = False


def _run_cli(cmd: str, args: dict, env: dict[str, str]) -> tuple[int, dict, list[dict]]:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), cmd, json.dumps(args, ensure_ascii=False)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    events: list[dict] = []
    result: dict = {}
    for line in (proc.stdout or "").splitlines():
        if line.startswith("@@EVENT "):
            events.append(json.loads(line[len("@@EVENT "):]))
        elif line.startswith("{"):
            result = json.loads(line)
    return proc.returncode, result, events


def _make_sample_docx(target: Path, png_bytes: bytes) -> None:
    doc_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"
            xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
            xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">
  <w:body>
    <w:p><w:r><w:t>圣诞巧克力礼盒投放需求</w:t></w:r></w:p>
    <w:tbl>
      <w:tr>
        <w:tc><w:p><w:r><w:t>品类</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>巧克力礼盒</w:t></w:r></w:p></w:tc>
      </w:tr>
    </w:tbl>
    <w:p><w:r><w:drawing><a:blip r:embed="rId1"/></w:drawing></w:r></w:p>
  </w:body>
</w:document>"""
    rels_xml = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/image1.png"/>
</Relationships>"""
    with zipfile.ZipFile(target, "w") as zf:
        zf.writestr("word/document.xml", doc_xml)
        zf.writestr("word/_rels/document.xml.rels", rels_xml)
        zf.writestr("word/media/image1.png", png_bytes)


def _make_mock_hot_library(source_root: Path) -> None:
    for form in (2277, 711):
        base = source_root / "04_hot_library" / str(form)
        (base / "base" / "20261201").mkdir(parents=True, exist_ok=True)
        (base / "current").write_text(json.dumps({"base_date": "20261201"}), encoding="utf-8")
        clustered = {
            "食品饮料|休闲零食|巧克力": {
                "understand_topN": [
                    {
                        "cluster_id": f"cl_{form}_01",
                        "cluster_label": "礼盒主视觉居中结构",
                        "sample_n": 18,
                        "avg_ctr_eb": 0.032,
                        "micro_ctr_lift_vs_category": 1.15,
                        "visual_signature": "商业摄影暖光特写",
                        "summary_struct": {
                            "主体展示方式": "居中俯拍礼盒特写",
                            "促销强度": "短句利益点标牌",
                            "视觉动线": "中心辐射",
                        },
                        "grid_struct": {"pattern": "九宫格拼版型" if form == 2277 else "横版单图"},
                        "resource_url": {"original": ["https://example.com/ref1.png"]},
                    }
                ]
            }
        }
        (base / "base" / "20261201" / "clustered.json").write_text(
            json.dumps(clustered, ensure_ascii=False), encoding="utf-8"
        )


class TestValidateRules(unittest.TestCase):
    def test_palette_warmth_rebalance_and_ratio(self) -> None:
        from validate import normalize_palette

        pal, notes = normalize_palette({
            "main": "#c41e3a",
            "background": "#fff5e6",
            "cool": {
                "#164B43": "墨绿",
                "#FFF5E6": "奶油白",
                "#C41E3A": "误放的圣诞红",
                "#D4AF37": "误放的金色",
            },
            "warm": {},
            "ratio": {"cool": 0.45, "warm": 0.55},
        })
        self.assertEqual(pal["main"], "#C41E3A")
        self.assertIn("#164B43", pal["cool"])
        self.assertIn("#FFF5E6", pal["cool"])  # 高亮度奶油白保留
        self.assertNotIn("#C41E3A", pal["cool"])
        self.assertIn("#C41E3A", pal["warm"])
        self.assertIn("#D4AF37", pal["warm"])
        self.assertEqual(pal["ratio"], {"cool": 45, "warm": 55})
        self.assertTrue(notes)

    def test_banned_claims_and_negation(self) -> None:
        from validate import check_banned_text

        self.assertTrue(check_banned_text("这款巧克力绝对必爆，销量翻倍"))
        self.assertEqual(check_banned_text("本方案不承诺销量，禁止出现必爆表述"), [])

    def test_template_struct_guards(self) -> None:
        from validate import validate_template_struct

        # 单图不允许九宫格表述、不允许残留变量、无品牌模板不允许写具体品牌
        errs = validate_template_struct(
            {
                "生成任务": "给 {product} 做一张九宫格广告",
                "元素-品牌标识-名称": "暖时光",
            },
            form=711,
            output_mode="template_library",
            allow_brand=False,
        )
        self.assertTrue(any("未绑定变量" in e for e in errs))
        self.assertTrue(any("九宫格" in e for e in errs))
        self.assertTrue(any("品牌标识" in e for e in errs))

    def test_copy_fields_reject_internal_notes(self) -> None:
        """方案说明混进图内文案必须在 save-plan 阶段报错。

        真实环境复现过：说明被写进 bullets 后，prompt 要求逐字照排，
        图上就出现了「参考来源：库内同类目」这种内部文字。
        """
        from validate import _validate_copy_fields

        self.assertEqual(_validate_copy_fields({
            "title": "把甜蜜，送进圣诞",
            "subtitle": "一份巧克力，一份暖心意",
            "cta": "送出圣诞心意",
            "bullets": ["72%纯可可脂", "节日礼盒装"],
        }), [])

        problems = _validate_copy_fields({
            "title": "方案说明",
            "subtitle": "切口：节日礼赠场景。",
            "bullets": ["参考来源：库内同类目。"],
        })
        self.assertTrue(any("方案" in p for p in problems))
        self.assertTrue(any("切口" in p for p in problems))
        self.assertTrue(any("参考来源" in p for p in problems))

    def test_form_inference(self) -> None:
        """形态不能永远是 2277：用户指定优先，其次按诉求词推导。"""
        from validate import infer_form

        self.assertEqual(infer_form({"form": 311})[0], 311)
        self.assertEqual(infer_form({"form": "712"})[0], 712)
        self.assertEqual(infer_form({"quantity": 1, "categories": ["a"], "note": "做一张竖屏信息流"})[0], 712)
        self.assertEqual(infer_form({"quantity": 1, "categories": ["a"], "note": "横版 banner"})[0], 711)
        self.assertEqual(infer_form({"quantity": 1, "categories": ["a"], "note": "方图主图"})[0], 311)
        # 批量默认九图，并给出推导说明
        form, note = infer_form({"quantity": 3, "categories": ["a", "b"]})
        self.assertEqual(form, 2277)
        self.assertIn("推导", note)

    def test_build_plan_html_empty_and_multi_items(self) -> None:
        # Isolate ad-creative-derive's `_lib` imports so `datalink` doesn't collide
        # with hotspot-fetch's `datalink` module when pytest collects all tests.
        isolated = ("datalink", "store", "retrieve", "template")
        saved_modules = {name: sys.modules.pop(name, None) for name in isolated}
        saved_path = list(sys.path)
        try:
            sys.path.insert(0, str(LIB_DIR))
            build_plan_html = importlib.import_module("template").build_plan_html
        finally:
            sys.path[:] = saved_path
            for name, mod in saved_modules.items():
                if mod is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = mod

        brief = {
            "theme": "冬日暖饮推广",
            "output_mode": "ad_deliverable",
            "palette": {"main": "#C41E3A", "background": "#FFF5E6"},
        }

        empty_html = build_plan_html("cr20261215-00000000", brief, {"items": []})
        self.assertIsInstance(empty_html, str)
        self.assertTrue(empty_html.startswith("<!doctype html>"))
        self.assertTrue(empty_html.endswith("</html>"))
        self.assertIn("共 0 条", empty_html)
        self.assertEqual(empty_html.count("<div class='card'>"), 0)
        self.assertIn("<div class='chips'>", empty_html)

        multi_plan = {
            "items": [
                {
                    "item_id": "item_01",
                    "category_key": "食品饮料|热饮",
                    "form": 711,
                    "title": "第一张方案标题",
                    "subtitle": "副标题一",
                    "angle": "冬日场景",
                    "subject": "热饮特写",
                    "bullets": ["浓醇顺滑"],
                },
                {
                    "item_id": "item_02",
                    "category_key": "食品饮料|礼盒",
                    "form": 2277,
                    "title": "第二张方案标题",
                    "subtitle": "副标题二",
                    "angle": "节日礼赠",
                    "subject": "礼盒九宫格",
                    "bullets": ["限定包装", "送礼体面"],
                },
            ]
        }
        multi_html = build_plan_html("cr20261215-00000001", brief, multi_plan)
        self.assertIsInstance(multi_html, str)
        self.assertTrue(multi_html.startswith("<!doctype html>"))
        self.assertTrue(multi_html.endswith("</html>"))
        self.assertIn("共 2 条", multi_html)
        self.assertEqual(multi_html.count("<div class='card'>"), 2)
        self.assertIn("#1 · item_01", multi_html)
        self.assertIn("#2 · item_02", multi_html)
        self.assertIn("第一张方案标题", multi_html)
        self.assertIn("第二张方案标题", multi_html)
        self.assertIn("<div class='chips'>", multi_html)


class TestCreativeEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.platform = self.root / "platform"
        self.source = self.root / "source"
        _make_mock_hot_library(self.source)
        self.env = dict(os.environ)
        self.env["DR_PLATFORM_ROOT"] = str(self.platform)
        self.env["DR_HOTSPOT_ROOT"] = str(self.platform)
        self.env["DR_DATA_SOURCE_ROOT"] = str(self.source)
        self.env.pop("DR_MIRROR_ROOT", None)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_docx_and_hotspot_parsing(self) -> None:
        code, res, events = _run_cli("init", {}, self.env)
        self.assertEqual(code, 0)
        run_id = res["data"]["run_id"]
        self.assertRegex(run_id, r"^cr\d{8}-[0-9a-f]{8}$")
        self.assertTrue(events)

        # docx 解析（含内嵌图）
        docx_path = self.root / "brief.docx"
        _make_sample_docx(docx_path, b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
        _, dres, _ = _run_cli("parse-docx", {"run_id": run_id, "path": str(docx_path)}, self.env)
        self.assertTrue(dres["ok"])
        self.assertEqual(dres["data"]["n_paragraphs"], 1)
        self.assertEqual(dres["data"]["n_tables"], 1)
        self.assertEqual(dres["data"]["n_images"], 1)
        self.assertIn("圣诞巧克力礼盒", dres["data"]["text"])

        # 热点事件解析：可借势 + 不可借势阻断
        day_dir = self.platform / "hotspot_daily" / "20261201"
        day_dir.mkdir(parents=True, exist_ok=True)
        (day_dir / "events.jsonl").write_text(
            json.dumps({"event_id": "evt_ok", "title": "冬日热红酒流行", "summary": "热红酒升温"}, ensure_ascii=False) + "\n"
            + json.dumps({"event_id": "evt_bad", "title": "敏感事件", "summary": "不可借势"}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        (day_dir / "analysis.jsonl").write_text(
            json.dumps({"event_id": "evt_ok", "borrowable": True}, ensure_ascii=False) + "\n"
            + json.dumps({"event_id": "evt_bad", "borrowable": False, "block_reasons": ["敏感"]}, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        _, h_ok, _ = _run_cli("parse-hotspot", {"run_id": run_id, "event_id": "evt_ok", "date": "20261201"}, self.env)
        self.assertTrue(h_ok["ok"])
        self.assertEqual(h_ok["data"]["title"], "冬日热红酒流行")

        _, h_bad, _ = _run_cli("parse-hotspot", {"run_id": run_id, "event_id": "evt_bad", "date": "20261201"}, self.env)
        self.assertFalse(h_bad["ok"])
        self.assertEqual(h_bad["code"], "E02")

    def test_hotspot_manual_fallback_without_upstream(self) -> None:
        """目标环境没有 hotspot-fetch 时，手工热点信息必须能继续，而不是 E05/E04。"""
        _, init_res, _ = _run_cli("init", {}, self.env)
        run_id = init_res["data"]["run_id"]

        # 已经部署了兄弟目录时，用不存在的日期让它走文件分支失败
        _, res, _ = _run_cli("parse-hotspot", {
            "run_id": run_id,
            "event_id": "evt_manual_only",
            "date": "20990101",
            "manual": {
                "title": "某地非遗申遗成功",
                "summary": "用户口述的热点背景，未经核实",
                "category_key": "食品饮料|休闲零食|巧克力",
            },
        }, self.env)
        self.assertTrue(res["ok"], res)
        data = res["data"]
        self.assertEqual(data["source"], "manual")
        self.assertFalse(data["facts_verified"])
        self.assertEqual(data["title"], "某地非遗申遗成功")
        self.assertTrue(any("未核实" in w for w in (data.get("warnings") or [])))

    def test_parse_hotspot_requires_some_input(self) -> None:
        """三者都不给才是 E01；不再因为缺上游而 E05。"""
        _, init_res, _ = _run_cli("init", {}, self.env)
        run_id = init_res["data"]["run_id"]
        _, res, _ = _run_cli("parse-hotspot", {"run_id": run_id}, self.env)
        self.assertFalse(res["ok"])
        self.assertEqual(res["code"], "E01")

    def test_compile_returns_struct_and_form(self) -> None:
        """compile-template 必须在返回值里带回 struct 与 form。

        真实宿主环境验证时踩过：落盘模板完整（55+ 键），但 CLI 只回了 prompt，
        调用方拿不到 struct，也就无法自查「是否与爆款库同构」。
        """
        _, init_res, _ = _run_cli("init", {}, self.env)
        run_id = init_res["data"]["run_id"]
        _run_cli("save-brief", {"run_id": run_id, "brief": {
            "categories": ["食品饮料|休闲零食|巧克力"], "quantity": 1, "form": 311,
        }}, self.env)
        _run_cli("retrieve", {
            "run_id": run_id, "form": 311, "categories": ["食品饮料|休闲零食|巧克力"],
        }, self.env)
        _run_cli("save-plan", {"run_id": run_id, "plan": {"items": [{
            "item_id": "item_01", "title": "甜蜜", "subtitle": "一份心意",
            "angle": "礼赠", "subject": "礼盒", "bullets": ["纯可可脂"], "cta": "选购",
        }]}}, self.env)

        _, res, _ = _run_cli("compile-template", {"run_id": run_id, "item_id": "item_01"}, self.env)
        self.assertTrue(res["ok"], res)
        data = res["data"]
        self.assertEqual(data["form"], 311)
        self.assertGreater(len(data["struct"]), 40, "struct 应与爆款库键序对齐")
        self.assertEqual(data["image_params"]["size"], "1024x1024")
        self.assertTrue(data["skeleton_source"])

    def test_ad_deliverable_i2i_flow_and_711_size(self) -> None:
        _, init_res, _ = _run_cli("init", {}, self.env)
        run_id = init_res["data"]["run_id"]

        # 构造真实商品图
        prod_img = self.root / "product.png"
        prod_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)

        _, brief_res, _ = _run_cli("save-brief", {
            "run_id": run_id,
            "brief": {
                "theme": "圣诞礼盒推广",
                "form": 711,
                "categories": ["食品饮料|休闲零食|巧克力"],
                "quantity": 1,
                "atmosphere": "温暖精致",
                "palette": {"main": "#C41E3A", "background": "#FFF5E6", "accent": "#D4AF37"},
                "product": {
                    "name": "72%黑巧礼盒",
                    "brand": "可可工坊",
                    "images": [str(prod_img)],
                    "visual_identity": "墨绿烫金礼盒配金色丝带",
                    "selling_points": ["72%纯可可脂", "圣诞限定装"],
                },
            },
        }, self.env)
        self.assertTrue(brief_res["ok"])
        self.assertEqual(brief_res["data"]["output_mode"], "ad_deliverable")

        # 检索（命中爆款库）
        _, ret_res, _ = _run_cli("retrieve", {
            "run_id": run_id, "form": 711, "categories": ["食品饮料|休闲零食|巧克力"],
        }, self.env)
        self.assertTrue(ret_res["ok"])
        self.assertEqual(ret_res["data"]["groups"][0]["source_mode"], "reference")

        # 保存方案
        _, plan_res, _ = _run_cli("save-plan", {
            "run_id": run_id,
            "plan": {
                "items": [{
                    "item_id": "item_01",
                    "title": "圣诞浓醇黑巧礼盒",
                    "subtitle": "72%纯可可脂 仪式感送礼",
                    "angle": "节日礼赠场景",
                    "subject": "墨绿烫金黑巧礼盒居中特写",
                    "bullets": ["72%纯可可脂", "限定礼盒装"],
                    "cta": "立即选购",
                }]
            },
        }, self.env)
        self.assertTrue(plan_res["ok"])
        self.assertTrue(Path(plan_res["data"]["plan_html"]).is_file())

        # 编译模板：校验 711 尺寸为 1536x864 且含 input_images
        _, tpl_res, _ = _run_cli("compile-template", {"run_id": run_id, "item_id": "item_01"}, self.env)
        self.assertTrue(tpl_res["ok"])
        self.assertEqual(tpl_res["data"]["image_params"]["size"], "1536x864")
        self.assertEqual(tpl_res["data"]["input_images"], [str(prod_img)])
        prompt = tpl_res["data"]["image_prompt"]

        # 模拟生成图（若无 PIL 则用非空伪 PNG 测试 record-image 校验）
        gen_img = self.root / "gen_711.png"
        if HAS_PIL:
            Image.new("RGB", (1536, 864), "#C41E3A").save(gen_img, format="PNG")
        else:
            gen_img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 128)

        # ad_deliverable 拒绝 prompt_only 静默退化
        _, bad_mode, _ = _run_cli("record-image", {
            "run_id": run_id, "item_id": "item_01", "image_path": str(gen_img),
            "prompt_echo": prompt, "image_mode": "prompt_only",
        }, self.env)
        self.assertFalse(bad_mode["ok"])
        self.assertEqual(bad_mode["code"], "E01")

        # 正常 image_edit 登记 + 质检 + 导出 manifest
        _, rec_res, rec_events = _run_cli("record-image", {
            "run_id": run_id, "item_id": "item_01", "image_path": str(gen_img),
            "prompt_echo": prompt, "image_mode": "image_edit",
        }, self.env)
        self.assertTrue(rec_res["ok"])
        self.assertTrue(rec_events)

        _, rev_res, _ = _run_cli("record-review", {
            "run_id": run_id, "item_id": "item_01",
            "review": {"dimensions": {"structure_fit": 4.5, "subject_fidelity": 4.8,
                                      "copy_legibility": 4.2, "color_atmosphere": 4.6, "compliance": 5.0}},
        }, self.env)
        self.assertTrue(rev_res["ok"])
        self.assertTrue(rev_res["data"]["all_finished"])

        _, exp_res, _ = _run_cli("export", {"run_id": run_id, "mode": "preview"}, self.env)
        self.assertTrue(exp_res["ok"])
        self.assertEqual(exp_res["data"]["output_mode"], "ad_deliverable")
        self.assertTrue(Path(exp_res["data"]["file"]).name == "manifest.preview.json")

    @unittest.skipUnless(HAS_PIL, "2277 九图切分需要 Pillow")
    def test_template_library_2277_slice_and_clustered_export(self) -> None:
        _, init_res, _ = _run_cli("init", {}, self.env)
        run_id = init_res["data"]["run_id"]

        _, brief_res, _ = _run_cli("save-brief", {
            "run_id": run_id,
            "brief": {
                "theme": "元旦暖冬模板",
                "form": 2277,
                "categories": ["未知新类目"],
                "quantity": 1,
                "atmosphere": "温暖喜庆",
                "palette": {"main": "#D4AF37", "background": "#FFF5E6"},
            },
        }, self.env)
        self.assertTrue(brief_res["ok"])
        self.assertEqual(brief_res["data"]["output_mode"], "template_library")

        # 未命中类目自动切 from_zero，不报错
        _, ret_res, _ = _run_cli("retrieve", {
            "run_id": run_id, "form": 2277, "categories": ["未知新类目"],
        }, self.env)
        self.assertTrue(ret_res["ok"])
        self.assertEqual(ret_res["data"]["groups"][0]["source_mode"], "from_zero")

        _run_cli("save-plan", {
            "run_id": run_id,
            "plan": {"items": [{
                "item_id": "item_01",
                "title": "暖冬好礼九图模板",
                "angle": "节日礼赠九宫格",
                "subject": "冬季礼盒场景九宫格",
            }]},
        }, self.env)
        _, tpl_res, _ = _run_cli("compile-template", {"run_id": run_id, "item_id": "item_01"}, self.env)
        self.assertTrue(tpl_res["ok"])

        # 生成带清晰白色分隔线的 3x3 合成测试图
        grid_img = self.root / "grid_2277.png"
        img = Image.new("RGB", (900, 900), "#336655")
        draw = ImageDraw.Draw(img)
        for pos in (300, 600):
            draw.rectangle([0, pos - 4, 900, pos + 4], fill="#FFFFFF")
            draw.rectangle([pos - 4, 0, pos + 4, 900], fill="#FFFFFF")
        img.save(grid_img, format="PNG")

        _, rec_res, _ = _run_cli("record-image", {
            "run_id": run_id, "item_id": "item_01", "image_path": str(grid_img),
            "prompt_echo": tpl_res["data"]["image_prompt"], "image_mode": "prompt_only",
        }, self.env)
        self.assertTrue(rec_res["ok"])
        self.assertEqual(len(rec_res["data"]["delivery_paths"]), 9)
        self.assertTrue(rec_res["data"]["grid_report"]["detected_gutters"])

        _, exp_res, _ = _run_cli("export", {"run_id": run_id, "mode": "preview"}, self.env)
        self.assertTrue(exp_res["ok"])
        clustered = json.loads(Path(exp_res["data"]["file"]).read_text(encoding="utf-8"))
        entry = clustered["未知新类目"]["understand_topN"][0]
        self.assertEqual(entry["cluster_type"], "derived")
        self.assertEqual(entry["score"], 0)
        self.assertEqual(entry["micro_ctr_lift_vs_category_l4"], 0)
        self.assertEqual(len(entry["resource_url"]["generated"]), 9)


if __name__ == "__main__":
    unittest.main()

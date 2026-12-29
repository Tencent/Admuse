"""Regression: persona-nine skill 的本平台确定性脚本（persona_nine.py）。

覆盖：策略卡校验、单人群九格规划校验（文案字数 / 首图钩子 / 有字格 / 人物格 /
价格与绝对化用语 / 提示词上下文泄露 / refs 范围）、show_media rows、预览拼图、
skill frontmatter 声明 entry-scripts。

Run:  python tests/test_persona_nine_skill.py
Exit code 0 = pass.
"""
from __future__ import annotations

import contextlib
import copy
import importlib.util
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / ".codebuddy" / "skills" / "persona-nine"
sys.path.insert(0, str(ROOT))

_spec = importlib.util.spec_from_file_location("persona_nine", SKILL_DIR / "scripts" / "persona_nine.py")
pn = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(pn)

FAILURES: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
        print(f"PASS {name}")
    except AssertionError as exc:
        FAILURES.append(name)
        print(f"FAIL {name}: {exc}")


def run(*args: str) -> tuple[int, dict]:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = pn.main(list(args))
    return code, json.loads(buffer.getvalue())


def persona(index: int, people: str, setting: str, palette: str) -> dict:
    return {
        "persona_id": f"persona_{index}", "name": f"人群{index}", "role": "主力" if index == 1 else "拓展",
        "purchase_reason": f"理由{index}", "profile": "画像", "selling_points": [{"point": "a", "pitch": "b"}] * 3,
        "hook": {"headline_direction": "钩子", "visual_impact": "冲击"},
        "scenes_people": {"scenes": ["s"], "people": people}, "visual_tone": "暖",
        "copy_tone": {"style": "亲切", "example": "全家都爱用"}, "taboos": ["无"],
        "visual_signature": {"people": people, "setting": setting, "props": ["碗"], "palette": palette},
        "differentiator": "画面不同", "price_hook": {"angle": "性价比", "note": "说明"},
    }


STRATEGY = {"source": "auto", "personas": [
    persona(1, "30岁妈妈", "家庭餐桌", "暖黄"),
    persona(2, "25岁男生", "办公室工位", "冷灰蓝"),
]}

PHOTOS = ["uploads/front.png", "uploads/side.png"]


def cell(n: int, main: str = "", person: str = "无", refs: list[str] | None = None) -> dict:
    copy_text = f"画面上方大字「{main}」排版文字" if main else "画面不添加任何排版文字"
    return {"cell": n, "role": f"角色{n}", "person": person, "scene": "傍晚家庭餐桌",
            "copy": {"main": main, "sub": ""}, "refs": refs if refs is not None else [PHOTOS[n % 2]],
            "prompt": f"白色纯钛筷子摆在傍晚家庭餐桌上，{copy_text}"}


def good_plan() -> dict:
    mains = {1: "全家一起换", 3: "不发霉更安心", 5: "耐高温不变形"}
    cells = [cell(n, mains.get(n, ""), "30岁短发妈妈" if n in (1, 2, 3, 4) else "无") for n in range(1, 10)]
    return {"persona_id": "persona_1", "product_images": PHOTOS, "cells": cells}


def write_tmp(data: dict) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8")
    json.dump(data, handle, ensure_ascii=False)
    handle.close()
    return handle.name


def case_copy_length_matches_legacy() -> None:
    assert pn.copy_length("全家一起换！") == 5
    assert pn.copy_length("USB-C 充电 8 小时") == 6  # USB / C / 充 / 电 / 8 / 小时→2
    assert pn.copy_length("") == 0


def case_strategy_ok() -> None:
    code, out = run("check-strategy", "--spec", write_tmp(STRATEGY), "--strict")
    assert code == 0 and out["ok"], out
    assert out["persona_count"] == 2


def case_strategy_count_and_signature() -> None:
    bad = copy.deepcopy(STRATEGY)
    bad["personas"][1]["visual_signature"] = dict(bad["personas"][0]["visual_signature"])
    bad["personas"][1]["persona_id"] = "p2"
    code, out = run("check-strategy", "--spec", write_tmp(bad), "--personas-count", "3", "--strict")
    text = "\n".join(out["issues"])
    assert code == 1 and not out["ok"]
    assert "用户指定了 3 个人群" in text
    assert "visual_signature 只有 0 项不同" in text
    assert "persona_id 应为 persona_2" in text


def case_strategy_rejects_price_in_hook() -> None:
    bad = copy.deepcopy(STRATEGY)
    bad["personas"][0]["hook"]["headline_direction"] = "到手价 19.9 元"
    _, out = run("check-strategy", "--spec", write_tmp(bad))
    assert any("价格" in i for i in out["issues"]), out


def case_plan_ok() -> None:
    code, out = run("check-plan", "--spec", write_tmp(good_plan()), "--strict")
    assert code == 0 and out["ok"], out
    assert out["person_cells"] == [1, 2, 3, 4]
    assert out["texted_cells"] == [1, 3, 5]


def case_plan_copy_rules() -> None:
    plan = good_plan()
    plan["cells"][0] = cell(1, "", "30岁短发妈妈")                   # 首图无字
    plan["cells"][2] = cell(3, "这是一句明显超过十个字的主文案", "30岁短发妈妈")
    plan["cells"][4] = cell(5, "行业第一", "无")
    _, out = run("check-plan", "--spec", write_tmp(plan))
    text = "\n".join(out["issues"])
    assert "首图主文案为空" in text
    assert "主文案 15 字 > 10" in text
    assert "绝对化用语" in text
    assert "有字格只有 2 个" in text


def case_plan_rejects_disclaimer_copy() -> None:
    plan = good_plan()
    plan["cells"][2]["copy"]["sub"] = "不作零噪音承诺"
    plan["cells"][2]["prompt"] += "副文案「不作零噪音承诺」"
    _, out = run("check-plan", "--spec", write_tmp(plan))
    assert any("免责声明" in i for i in out["issues"]), out


def case_plan_persona_visual_minimums() -> None:
    plan = good_plan()
    for n in (0, 1, 2):
        plan["cells"][n]["person"] = "无"
    _, out = run("check-plan", "--spec", write_tmp(plan))
    text = "\n".join(out["issues"])
    assert "首图必须出现本组人群人物" in text
    assert "出现本组人物的格只有 1 个" in text


def case_plan_prompt_and_refs() -> None:
    plan = good_plan()
    plan["cells"][1]["prompt"] = "九宫格第2格，商品特写"
    plan["cells"][2]["prompt"] = "商品在餐桌上"                       # 漏写主文案
    plan["cells"][3]["refs"] = ["uploads/other.png"]
    plan["cells"][4]["refs"] = []
    del plan["cells"][8]
    _, out = run("check-plan", "--spec", write_tmp(plan))
    text = "\n".join(out["issues"])
    assert "泄露宫格上下文" in text
    assert "未逐字写出主文案「不发霉更安心」" in text
    assert "refs 不在 product_images" in text
    assert "cell 5: refs 应为 1–2 张商品照" in text
    assert "缺少格位：[9]" in text


def case_plan_without_photos_warns() -> None:
    plan = good_plan()
    plan["product_images"] = []
    for entry in plan["cells"]:
        entry["refs"] = []
    _, out = run("check-plan", "--spec", write_tmp(plan), "--strict")
    assert out["ok"], out
    assert any("没有商品照" in w for w in out["warnings"])


def case_show_and_preview() -> None:
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp) / "persona_1"
        directory.mkdir()
        for n in range(1, 9):
            Image.new("RGB", (64, 48), (n * 20, 0, 0)).save(directory / f"G{n}.png")
        _, out = run("show", "--dir", str(directory))
        assert out["missing_cells"] == [9] and not out["ok"]
        assert out["rows"][0][0] == {"path": str(directory / "G1.png"), "kind": "image"}
        code, out = run("preview", "--dir", str(directory), "--out", str(Path(tmp) / "p.png"))
        assert code == 1 and out["missing_cells"] == [9]
        Image.new("RGB", (48, 64)).save(directory / "G9.png")
        code, out = run("preview", "--dir", str(directory), "--out", str(Path(tmp) / "p.png"))
        assert code == 0 and out["ok"]
        assert Image.open(Path(tmp) / "p.png").size == (512 * 3 + 16, 512 * 3 + 16)


def case_show_uses_workspace_relative_paths() -> None:
    _, out = run("show", "--dir", "/workspace/outputs/persona-nine/persona_2")
    assert out["rows"][2][2]["path"] == "outputs/persona-nine/persona_2/G9.png", out


def case_skill_frontmatter() -> None:
    from server.skills_registry import loader as skill_loader

    skill_loader._SKILLS_CACHE.update(ts=0.0, data=None)
    skill = {s.name: s for s in skill_loader.load_skills()}["persona-nine"]
    assert skill.studio == "image"
    assert skill.entry_scripts == ["persona_nine.py"], skill.entry_scripts
    assert skill.media_scripts == []
    body = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert "references/nine-plan.md" in body and "image_generate" in body


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("case_") and callable(fn):
            check(name, fn)
    if FAILURES:
        print(f"\n{len(FAILURES)} failed: {FAILURES}")
        sys.exit(1)
    print("\nall passed")

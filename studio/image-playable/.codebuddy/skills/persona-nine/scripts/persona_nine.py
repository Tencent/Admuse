#!/usr/bin/env python3
"""人群个性化九图的确定性校验与展示脚本。

直接运行，不要把源码读入上下文。结果以 JSON 打印到 stdout。

子命令：
  check-strategy --spec strategy.json [--personas-count N] [--strict]
      校验人群策略卡（数量、必填字段、画面标识、人群之间是否拉开、文案事实边界）。
  check-plan --spec persona_1/plan.json [--strict]
      校验单个人群的九格规划（格位、参考图、文案字数、人群画面最低要求、提示词）。
  preview --dir /workspace/outputs/persona-nine/persona_1 --out <png>
      把 G1–G9 拼成一张内部预览图，只用于 vision_analyze 查看一次。
  show --dir /workspace/outputs/persona-nine/persona_1
      输出 show_media 的 3×3 rows 与缺失格位。

核心校验口径包括 copy_length / check_cell_copy / MAX_PERSONAS 等确定性规则。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any

MAX_PERSONAS = 5
MAIN_COPY_LIMIT = 10
SUB_COPY_LIMIT = 12
MIN_TEXTED_UNITS = 3
MIN_PERSON_CELLS = 4
MAX_REFS_PER_CELL = 2
CELLS = list(range(1, 10))
PANEL_NAMES = [f"G{i}.png" for i in CELLS]
NO_PERSON = {"", "无", "无人", "无人物", "none", "no"}

_COPY_IGNORED = re.compile(r"[\s　，。！？、；：,.!?;:“”\"'‘’（）()《》<>【】\[\]…—\-·~～]")
_COPY_TOKEN = re.compile(r"[A-Za-z]+|\d+(?:\.\d+)?|.")
# 价格 / 促销 / 运营数字与绝对化用语：一律不得进入画面文案。
_FORBIDDEN_COPY = [
    (re.compile(r"[¥￥]|\d+(?:\.\d+)?\s*(?:元|块)|\d+(?:\.\d+)?\s*折|折扣|秒杀|限时|包邮|到手价|券后"),
     "价格/促销信息不得入画"),
    (re.compile(r"销量|好评率|库存|仅剩|倒计时"), "运营数据不得入画"),
    (re.compile(r"最佳|最好|最强|最高级|第一|顶级|国家级|极品|万能|100%"), "绝对化用语"),
    (re.compile(r"承诺|按实物|以实物为准|仅供参考|仅展示|不代表|免责"), "免责声明/内部说明不得印在图上"),
]
# 提示词不得泄露宫格上下文：每张图是独立的 1:1 投放图。
_PROMPT_LEAK = re.compile(r"九宫格|3\s*[×xX*]\s*3|第\s*[1-9一二三四五六七八九]\s*格|格\s*[1-9]\b|拼图|合并区|通栏|同上")
_PERSONA_FIELDS = [
    "persona_id", "name", "role", "purchase_reason", "profile", "selling_points",
    "hook", "scenes_people", "visual_tone", "copy_tone", "taboos",
    "visual_signature", "differentiator",
]
_SIGNATURE_KEYS = ["people", "setting", "props", "palette"]


def emit(payload: dict[str, Any], strict: bool = False) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 1 if strict and not payload.get("ok", True) else 0


def actual_path(path: str | Path) -> Path:
    """把 /workspace 逻辑路径映射到当前 session 的真实目录（无 env 时原样返回）。"""
    value = str(path)
    root = os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE")
    if value.startswith("/workspace/") and root:
        return Path(root) / value[len("/workspace/"):]
    return Path(value)


def logical_path(path: str) -> str:
    """show_media 用 workspace 相对路径（与 nine-grid-ad-replica 一致）。"""
    value = str(path).strip()
    return value[len("/workspace/"):] if value.startswith("/workspace/") else value


def load_json(path: str) -> Any:
    try:
        return json.loads(actual_path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise SystemExit(emit({"ok": False, "issues": [f"文件不存在：{path}"]}) or 2) from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(emit({"ok": False, "issues": [f"JSON 解析失败：{path}: {exc}"]}) or 2) from exc


def copy_length(text: str) -> int:
    """字数按字符计，不含标点和空格；英文单词和连续数字各按 1 个字计。"""
    return len(_COPY_TOKEN.findall(_COPY_IGNORED.sub("", text or "")))


def forbidden_copy(text: str) -> list[str]:
    return [reason for pattern, reason in _FORBIDDEN_COPY if pattern.search(text or "")]


def _text(value: Any) -> str:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value or "").strip()


# ── check-strategy ─────────────────────────────────────────────


def check_strategy(spec: dict[str, Any], personas_count: int | None) -> dict[str, Any]:
    issues: list[str] = []
    warnings: list[str] = []
    personas = [p for p in (spec.get("personas") or []) if isinstance(p, dict)]
    if not 1 <= len(personas) <= MAX_PERSONAS:
        issues.append(f"人群数量 {len(personas)} 不在 1–{MAX_PERSONAS} 之间")
    if personas_count is not None and personas_count != len(personas):
        issues.append(f"用户指定了 {personas_count} 个人群，策略卡有 {len(personas)} 张；必须一一对应、不增不减")
    for index, persona in enumerate(personas, 1):
        label = f"persona_{index}"
        if persona.get("persona_id") != label:
            issues.append(f"第 {index} 张卡 persona_id 应为 {label}，实际 {persona.get('persona_id')!r}")
        for key in _PERSONA_FIELDS:
            if not _text(persona.get(key)):
                issues.append(f"{label}: 缺少 {key}")
        signature = persona.get("visual_signature")
        if isinstance(signature, dict):
            for key in _SIGNATURE_KEYS:
                if not _text(signature.get(key)):
                    issues.append(f"{label}: visual_signature.{key} 为空（遮住文字后要能认出人群）")
        selling = persona.get("selling_points")
        if isinstance(selling, list) and not 1 <= len(selling) <= 5:
            warnings.append(f"{label}: selling_points 建议 3–5 条，实际 {len(selling)}")
        example = _text((persona.get("copy_tone") or {}).get("example")) if isinstance(persona.get("copy_tone"), dict) else ""
        if example and copy_length(example) > MAIN_COPY_LIMIT:
            issues.append(f"{label}: copy_tone.example {copy_length(example)} 字 > {MAIN_COPY_LIMIT}：{example}")
        for key in ("hook", "copy_tone", "price_hook"):
            for reason in forbidden_copy(_text(persona.get(key))):
                issues.append(f"{label}: {key} 含{reason}")
    names = [_text(p.get("name")) for p in personas]
    if len(set(names)) != len(names):
        issues.append("人群名称有重复")
    # 人群之间先在画面上拉开：visual_signature 四项至少两项不同。
    for i in range(len(personas)):
        for j in range(i + 1, len(personas)):
            a, b = personas[i].get("visual_signature"), personas[j].get("visual_signature")
            if not (isinstance(a, dict) and isinstance(b, dict)):
                continue
            differ = sum(_text(a.get(k)) != _text(b.get(k)) for k in _SIGNATURE_KEYS)
            if differ < 2:
                issues.append(f"persona_{i + 1} 与 persona_{j + 1} 的 visual_signature 只有 {differ} 项不同（至少 2 项）")
            if _text(personas[i].get("purchase_reason")) == _text(personas[j].get("purchase_reason")):
                issues.append(f"persona_{i + 1} 与 persona_{j + 1} 的 purchase_reason 相同")
    return {
        "ok": not issues,
        "persona_count": len(personas),
        "personas": [{"persona_id": p.get("persona_id"), "name": p.get("name"), "role": p.get("role")}
                     for p in personas],
        "issues": issues,
        "warnings": warnings,
    }


# ── check-plan ─────────────────────────────────────────────────


def check_cell_copy(cells: dict[int, dict[str, Any]]) -> list[str]:
    """与旧 core.check_cell_copy 同口径：无字格允许；首图必须有钩子；有字格 ≥3。"""
    issues = []
    texted = 0
    for cell in CELLS:
        entry = cells.get(cell)
        if entry is None:
            continue
        copy = entry.get("copy") if isinstance(entry.get("copy"), dict) else {}
        main, sub = _text(copy.get("main")), _text(copy.get("sub"))
        if not main:
            if cell == 1:
                issues.append("cell 1: 首图主文案为空（必须落实人群钩子）")
            if sub:
                issues.append(f"cell {cell}: 有副文案但没有主文案")
            continue
        texted += 1
        if copy_length(main) > MAIN_COPY_LIMIT:
            issues.append(f"cell {cell}: 主文案 {copy_length(main)} 字 > {MAIN_COPY_LIMIT}：{main}")
        if copy_length(sub) > SUB_COPY_LIMIT:
            issues.append(f"cell {cell}: 副文案 {copy_length(sub)} 字 > {SUB_COPY_LIMIT}：{sub}")
        for reason in forbidden_copy(main + " " + sub):
            issues.append(f"cell {cell}: 文案含{reason}：{main} {sub}".rstrip())
    if texted < MIN_TEXTED_UNITS:
        issues.append(f"有字格只有 {texted} 个，少于 {MIN_TEXTED_UNITS}")
    mains = [_text((cells[c].get("copy") or {}).get("main")) for c in cells if isinstance(cells[c].get("copy"), dict)]
    mains = [m for m in mains if m]
    if len(set(mains)) != len(mains):
        issues.append("各格主文案有重复")
    return issues


def check_plan(spec: dict[str, Any]) -> dict[str, Any]:
    issues: list[str] = []
    warnings: list[str] = []
    product_images = [str(x) for x in (spec.get("product_images") or []) if str(x).strip()]
    allowed_refs = set(product_images)
    if spec.get("layout_reference"):
        allowed_refs.add(str(spec["layout_reference"]))
    if not _text(spec.get("persona_id")):
        issues.append("缺少 persona_id")
    if not product_images:
        warnings.append("没有商品照：只能按文字描述设计商品外观，交付时必须说明非实物复刻")

    raw_cells = [c for c in (spec.get("cells") or []) if isinstance(c, dict)]
    cells: dict[int, dict[str, Any]] = {}
    for entry in raw_cells:
        cell = entry.get("cell")
        if not isinstance(cell, int) or isinstance(cell, bool) or cell not in CELLS:
            issues.append(f"非法格位：{cell!r}")
        elif cell in cells:
            issues.append(f"格位 {cell} 重复")
        else:
            cells[cell] = entry
    missing = [c for c in CELLS if c not in cells]
    if missing:
        issues.append(f"缺少格位：{missing}")

    person_cells = []
    for cell in CELLS:
        entry = cells.get(cell)
        if entry is None:
            continue
        if not _text(entry.get("role")):
            issues.append(f"cell {cell}: 缺少 role（格子分工）")
        person = _text(entry.get("person"))
        if person.lower() not in NO_PERSON:
            person_cells.append(cell)
        if not _text(entry.get("scene")):
            issues.append(f"cell {cell}: 缺少 scene（本组人群的场景，不用纯色棚拍背景）")
        refs = [str(x) for x in (entry.get("refs") or [])]
        if product_images and not 1 <= len(refs) <= MAX_REFS_PER_CELL:
            issues.append(f"cell {cell}: refs 应为 1–{MAX_REFS_PER_CELL} 张商品照，实际 {len(refs)}")
        if not product_images and len(refs) > MAX_REFS_PER_CELL:
            issues.append(f"cell {cell}: refs 超过 {MAX_REFS_PER_CELL} 张")
        stray = [r for r in refs if r not in allowed_refs]
        if stray:
            issues.append(f"cell {cell}: refs 不在 product_images/layout_reference 中：{stray}")
        prompt = _text(entry.get("prompt"))
        if not prompt:
            issues.append(f"cell {cell}: prompt 为空")
            continue
        leak = _PROMPT_LEAK.search(prompt)
        if leak:
            issues.append(f"cell {cell}: prompt 泄露宫格上下文「{leak.group(0)}」，每张都是独立 1:1 图")
        copy = entry.get("copy") if isinstance(entry.get("copy"), dict) else {}
        for key in ("main", "sub"):
            text = _text(copy.get(key))
            if text and text not in prompt:
                issues.append(f"cell {cell}: prompt 未逐字写出{'主' if key == 'main' else '副'}文案「{text}」")
        if not _text(copy.get("main")) and "不添加任何排版文字" not in prompt:
            warnings.append(f"cell {cell}: 无字格建议在 prompt 写明「画面不添加任何排版文字」")

    if 1 in cells and 1 not in person_cells:
        issues.append("cell 1: 首图必须出现本组人群人物（或人物局部）在标志场景中使用/展示商品")
    if len(person_cells) < MIN_PERSON_CELLS:
        issues.append(f"出现本组人物的格只有 {len(person_cells)} 个，少于 {MIN_PERSON_CELLS}")
    issues.extend(check_cell_copy(cells))
    return {
        "ok": not issues,
        "persona_id": spec.get("persona_id"),
        "person_cells": person_cells,
        "texted_cells": [c for c in CELLS if c in cells
                         and _text((cells[c].get("copy") or {}).get("main") if isinstance(cells[c].get("copy"), dict) else "")],
        "issues": issues,
        "warnings": warnings,
    }


# ── preview / show ─────────────────────────────────────────────


def panel_paths(directory: str) -> tuple[list[str], list[int]]:
    paths, missing = [], []
    for index, name in enumerate(PANEL_NAMES, 1):
        path = f"{directory.rstrip('/')}/{name}"
        paths.append(path)
        if not actual_path(path).is_file():
            missing.append(index)
    return paths, missing


def cmd_show(directory: str) -> dict[str, Any]:
    paths, missing = panel_paths(directory)
    rows = [[{"path": logical_path(paths[r * 3 + c]), "kind": "image"} for c in range(3)] for r in range(3)]
    return {"ok": not missing, "rows": rows, "missing_cells": missing}


def cmd_preview(directory: str, out: str, cell: int = 512) -> dict[str, Any]:
    from PIL import Image  # 只在预览时需要

    paths, missing = panel_paths(directory)
    if missing:
        return {"ok": False, "missing_cells": missing, "issues": [f"缺少格位 {missing}，无法拼预览"]}
    gap = 8
    canvas = Image.new("RGB", (cell * 3 + gap * 2, cell * 3 + gap * 2), "white")
    for index, path in enumerate(paths):
        with Image.open(actual_path(path)) as image:
            tile = image.convert("RGB")
            side = min(tile.size)
            left, top = (tile.width - side) // 2, (tile.height - side) // 2
            tile = tile.crop((left, top, left + side, top + side)).resize((cell, cell))
        row, col = divmod(index, 3)
        canvas.paste(tile, (col * (cell + gap), row * (cell + gap)))
    target = actual_path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target)
    return {"ok": True, "preview": out}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check-strategy")
    p.add_argument("--spec", required=True)
    p.add_argument("--personas-count", type=int, default=None)
    p.add_argument("--strict", action="store_true")
    p = sub.add_parser("check-plan")
    p.add_argument("--spec", required=True)
    p.add_argument("--strict", action="store_true")
    p = sub.add_parser("preview")
    p.add_argument("--dir", required=True)
    p.add_argument("--out", required=True)
    p = sub.add_parser("show")
    p.add_argument("--dir", required=True)
    args = parser.parse_args(argv)

    if args.command == "check-strategy":
        return emit(check_strategy(load_json(args.spec), args.personas_count), args.strict)
    if args.command == "check-plan":
        return emit(check_plan(load_json(args.spec)), args.strict)
    if args.command == "preview":
        return emit(cmd_preview(args.dir, args.out), strict=True)
    return emit(cmd_show(args.dir))


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""九图复刻技能的确定性本地处理脚本。

直接运行，不要把源码读入上下文。脚本负责计划校验、定向重生成范围计算、
单格归一化、重复组字节复制、跨格切片、按九个磁盘投放文件生成内部预览图和展示参数。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from PIL import Image

CELL = 1024
GRID = 3
SKILL_SLUG = "nine-grid-ad-replica"
OUTPUT_DIR = f"outputs/{SKILL_SLUG}"
WORK_DIR = f"work/{SKILL_SLUG}"


def canonical_path(path: str) -> str:
    value = str(path or "").strip()
    if value.startswith("/workspace/"):
        return value[len("/workspace/"):]
    if value.startswith("./"):
        return value[2:]
    return value


def actual_path(path: str | Path) -> Path:
    """把 /workspace 逻辑路径映射到当前 session 真实目录（无 env 时原样返回）。"""
    value = str(path)
    root = os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE")
    if value.startswith("/workspace/") and root:
        return Path(root) / value[len("/workspace/"):]
    return Path(path)
PANEL_NAMES = [f"G{i}.png" for i in range(1, 10)]
ALL_CELLS = set(range(1, 10))
REF_CELL_PATTERN = re.compile(r"^r[1-3]c[1-3]$")
FORBIDDEN_CROP_PATTERN = re.compile(r"ref-cells|/ref-[1-9]\.png|ref-<格位>")
SHOW_MEDIA_TOOLS = {
    "mcp__adcreativebuddy-tools__show_media",
    "mcp__adcreativebuddy_tools__show_media",
    "mcp__media_tools__show_media",
    "mcp__media-tools__show_media",
    "local",
    "host_native",
    "tokenhub_cli",
}


def emit(payload: dict[str, Any], strict: bool = False) -> int:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if strict and not payload.get("ok", True):
        return 1
    return 0


def cell_rc(cell: int) -> tuple[int, int]:
    if not isinstance(cell, int) or isinstance(cell, bool) or cell not in ALL_CELLS:
        raise ValueError(f"格位编号必须属于 1..9：{cell!r}")
    return (cell - 1) // GRID, (cell - 1) % GRID


def is_rectangle(cells: list[int]) -> bool:
    if len(set(cells)) != len(cells):
        return False
    positions = [cell_rc(cell) for cell in cells]
    rows = [row for row, _ in positions]
    cols = [col for _, col in positions]
    return len(cells) == (max(rows) - min(rows) + 1) * (max(cols) - min(cols) + 1)


def group_geometry(cells: list[int]) -> tuple[int, int]:
    positions = [cell_rc(cell) for cell in cells]
    rows = max(row for row, _ in positions) - min(row for row, _ in positions) + 1
    cols = max(col for _, col in positions) - min(col for _, col in positions) + 1
    return rows, cols


def default_panel_path(cell: int) -> str:
    return f"{OUTPUT_DIR}/G{cell}.png"


def delivery_paths() -> list[str]:
    return [default_panel_path(cell) for cell in range(1, 10)]


def display_rows_from_tasks(tasks: list[dict[str, Any]]) -> list[list[dict[str, str]]]:
    cell_paths = {
        int(cell): path
        for task in tasks
        for cell, path in task.get("canvas_paths", {}).items()
    }
    return [
        [
            {"path": cell_paths.get(row * GRID + col + 1, default_panel_path(row * GRID + col + 1)), "kind": "image"}
            for col in range(GRID)
        ]
        for row in range(GRID)
    ]


def validate_show_media(spec: dict[str, Any], expected_rows: list[list[dict[str, str]]], errors: list[str]) -> None:
    config = spec.get("show_media")
    if not isinstance(config, dict):
        errors.append("plan.show_media 必须是对象")
        return
    tool_name = str(config.get("tool") or "").strip()
    if tool_name and tool_name not in SHOW_MEDIA_TOOLS:
        errors.append(
            "plan.show_media.tool 必须是受支持的 show_media 工具名，或独立模式标识（local / host_native / tokenhub_cli / 留空）"
        )
    actual_rows = config.get("rows")
    if isinstance(actual_rows, list):
        actual_rows = [
            [
                {**cell, "path": canonical_path(cell.get("path", ""))}
                if isinstance(cell, dict) else cell
                for cell in row
            ] if isinstance(row, list) else row
            for row in actual_rows
        ]
    if actual_rows != expected_rows:
        errors.append("plan.show_media.rows 必须由分组推导：重复组复用首格路径，副本路径不得进入画布，切图组逐格引用切片路径")


def validate_product(spec: dict[str, Any], errors: list[str]) -> None:
    product = spec.get("product")
    if not isinstance(product, dict):
        errors.append("plan.product 缺失或不是对象")
        return
    photos = product.get("photos")
    views = product.get("confirmed_views")
    invariants = product.get("invariants")
    if not isinstance(photos, list) or not photos:
        errors.append("plan.product.photos 必须是非空数组")
    if not isinstance(views, list) or not views:
        errors.append("plan.product.confirmed_views 必须是非空数组")
    if not isinstance(invariants, dict):
        errors.append("plan.product.invariants 必须是对象")
        return
    for key in ("silhouette", "colors", "controls", "branding"):
        value = str(invariants.get(key) or "").strip()
        if not value or value == "UNCONFIRMED":
            errors.append(f"plan.product.invariants.{key} 必须是已确认的非空字符串")
    risks = product.get("at_risk_cells") or []
    if not isinstance(risks, list) or any(cell not in ALL_CELLS for cell in risks):
        errors.append("plan.product.at_risk_cells 只能包含 1..9 格位")


def validate_reference(spec: dict[str, Any], errors: list[str]) -> None:
    ref_image = str(spec.get("ref_image") or "").strip()
    if not ref_image:
        errors.append("plan.ref_image 必须指向一张整图参考合图")
    elif "://" in ref_image:
        errors.append("plan.ref_image 必须是本地文件路径，不能是 URL")
    serialized = json.dumps(spec, ensure_ascii=False)
    if FORBIDDEN_CROP_PATTERN.search(serialized):
        errors.append("计划包含参考九图裁切路径；参考合图必须作为一张整图使用")


def checked_sets(review: dict[str, Any], key: str, errors: list[str]) -> list[tuple[int, ...]]:
    raw = review.get(key) or []
    if not isinstance(raw, list):
        errors.append(f"structure_review.{key} 必须是数组")
        return []
    result: list[tuple[int, ...]] = []
    for item in raw:
        if not isinstance(item, list) or len(item) < 2 or any(cell not in ALL_CELLS for cell in item):
            errors.append(f"structure_review.{key} 包含无效格位集合：{item}")
            continue
        result.append(tuple(sorted(int(cell) for cell in item)))
    return result


def validate_structure_review(spec: dict[str, Any], groups: list[dict[str, Any]], errors: list[str]) -> None:
    review = spec.get("structure_review") or {}
    if not isinstance(review, dict):
        errors.append("structure_review 必须是对象")
        return
    if review.get("reviewed") is not True:
        errors.append("structure_review.reviewed 必须为 true")
    duplicates = {tuple(sorted(group["cells"])) for group in groups if group.get("type") == "duplicate"}
    spans = {tuple(sorted(group["cells"])) for group in groups if group.get("type") == "span"}
    interchangeable = checked_sets(review, "interchangeable_sets", errors)
    continuous = checked_sets(review, "continuous_spans", errors)
    for item in interchangeable:
        if item not in duplicates:
            errors.append(f"structure_review.interchangeable_sets {list(item)} 没有匹配的 duplicate组")
    for item in continuous:
        if item not in spans:
            errors.append(f"structure_review.continuous_spans {list(item)} 没有匹配的 span组")
    for item in duplicates:
        if item not in set(interchangeable):
            errors.append(f"duplicate组 {list(item)} 未记录在 structure_review.interchangeable_sets")
    for item in spans:
        if item not in set(continuous):
            errors.append(f"span组 {list(item)} 未记录在 structure_review.continuous_spans")
    if not interchangeable and not str(review.get("no_duplicate_reason") or "").strip():
        errors.append("没有重复组时，no_duplicate_reason 必须写明理由")
    if not continuous and not str(review.get("no_span_reason") or "").strip():
        errors.append("没有切图组时，no_span_reason 必须写明理由")


def build_tasks(spec: dict[str, Any], errors: list[str]) -> list[dict[str, Any]]:
    raw_cells = spec.get("cells")
    if not isinstance(raw_cells, list) or len(raw_cells) != 9:
        errors.append("plan.cells 必须恰好包含九个格位")
        return []
    seen: set[int] = set()
    for entry in raw_cells:
        if not isinstance(entry, dict):
            errors.append("plan.cells 的每一项都必须是对象")
            continue
        cell = entry.get("cell", entry.get("id"))
        if not isinstance(cell, int) or isinstance(cell, bool) or cell not in ALL_CELLS:
            errors.append(f"无效格位编号：{cell!r}")
            continue
        if cell in seen:
            errors.append(f"格位编号重复：{cell}")
            continue
        seen.add(cell)
        for field in ("role", "function", "structure_basis"):
            if not str(entry.get(field) or "").strip():
                errors.append(f"cell {cell} 缺少 {field}")
        if not REF_CELL_PATTERN.fullmatch(str(entry.get("ref_cell") or "").strip()):
            errors.append(f"cell {cell} 的 ref_cell 必须是 r1c1..r3c3")
    missing = sorted(ALL_CELLS - seen)
    if missing:
        errors.append(f"plan.cells 缺少格位：{missing}")

    anchor = spec.get("anchor_cell", 1)
    if anchor not in ALL_CELLS:
        errors.append(f"anchor_cell 必须属于 1..9：{anchor!r}")

    raw_groups = spec.get("groups") or []
    if not isinstance(raw_groups, list):
        errors.append("plan.groups 必须是数组")
        raw_groups = []
    grouped: set[int] = set()
    group_ids: set[str] = set()
    tasks: list[dict[str, Any]] = []
    counters = {"duplicate": 0, "span": 0}
    for raw in raw_groups:
        if not isinstance(raw, dict):
            errors.append("每个分组都必须是对象")
            continue
        gtype = str(raw.get("type") or "").strip()
        if gtype not in {"duplicate", "span"}:
            errors.append(f"group.type 必须是 duplicate 或 span：{gtype!r}")
            continue
        if not str(raw.get("rationale") or "").strip():
            errors.append(f"{gtype} 组缺少非空 rationale")
        gcells = raw.get("cells")
        if not isinstance(gcells, list) or len(gcells) < 2:
            errors.append(f"{gtype} 组至少需要两个格位")
            continue
        if any(cell not in ALL_CELLS for cell in gcells) or len(set(gcells)) != len(gcells):
            errors.append(f"{gtype} 组包含无效或重复格位：{gcells}")
            continue
        if any(cell in grouped for cell in gcells):
            errors.append(f"格位出现在多个分组中：{gcells}")
            continue
        if gtype == "span" and not is_rectangle(gcells):
            errors.append(f"span组必须是相邻矩形：{gcells}")
            continue
        counters[gtype] += 1
        gid = str(raw.get("id") or f"{'D' if gtype == 'duplicate' else 'S'}{counters[gtype]}")
        if gid in group_ids:
            errors.append(f"分组编号重复：{gid}")
            continue
        group_ids.add(gid)
        rows, cols = group_geometry(gcells)
        grouped.update(gcells)
        ordered = sorted(gcells)
        task = {
            "task_id": gid,
            "kind": gtype,
            "cells": ordered,
            "aspect": "1:1" if gtype == "duplicate" else f"{cols}:{rows}",
            "panels_produced": len(gcells),
        }
        if gtype == "duplicate":
            first = ordered[0]
            shared_path = default_panel_path(first)
            if canonical_path(str(raw.get("shared_path") or "").strip()) != shared_path:
                errors.append(f"duplicate组 {ordered} 的 shared_path 必须是首格路径 {shared_path}")
            task.update({
                "shared_path": shared_path,
                "source_path": shared_path,
                "copy_paths": [default_panel_path(cell) for cell in ordered[1:]],
                "canvas_paths": {str(cell): shared_path for cell in ordered},
                "delivery_paths": {str(cell): default_panel_path(cell) for cell in ordered},
            })
        else:
            paths = {str(cell): default_panel_path(cell) for cell in ordered}
            task.update({
                "canvas_paths": paths,
                "delivery_paths": paths,
                "slice_paths": [paths[str(cell)] for cell in ordered],
            })
        tasks.append(task)

    for cell in sorted(seen):
        if cell in grouped:
            continue
        path = default_panel_path(cell)
        tasks.append({
            "task_id": f"T{cell}",
            "kind": "single",
            "cells": [cell],
            "aspect": "1:1",
            "panels_produced": 1,
            "canvas_paths": {str(cell): path},
            "delivery_paths": {str(cell): path},
        })
    return tasks


def validate_plan(spec: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    validate_reference(spec, errors)
    validate_product(spec, errors)
    tasks = build_tasks(spec, errors)
    rows = display_rows_from_tasks(tasks)
    validate_show_media(spec, rows, errors)
    validate_structure_review(spec, [
        {"type": task["kind"], "cells": task["cells"]}
        for task in tasks if task["kind"] in {"duplicate", "span"}
    ], errors)

    all_delivery = {
        int(cell): path for task in tasks for cell, path in task.get("delivery_paths", {}).items()
    }
    if all_delivery and sorted(all_delivery) != list(range(1, 10)):
        errors.append("磁盘投放路径必须覆盖 G1..G9")
    if all_delivery and [all_delivery[i] for i in range(1, 10)] != delivery_paths():
        errors.append("磁盘投放路径必须逐格为 outputs/nine-grid-ad-replica/G<n>.png")
    canvas_paths = [cell["path"] for row in rows for cell in row]
    copy_paths = sorted({path for task in tasks for path in task.get("copy_paths", [])})
    if any(path in canvas_paths for path in copy_paths):
        errors.append("重复组副本路径不得进入 show_media.rows")

    anchor = spec.get("anchor_cell", 1)
    anchor_task = next((task["task_id"] for task in tasks if anchor in task["cells"]), None)
    if not anchor_task and not errors:
        errors.append("anchor_cell 未被任何任务覆盖")
    task_count = len(tasks)
    return {
        "ok": not errors,
        "errors": errors,
        "anchor_cell": anchor,
        "anchor_task": anchor_task,
        "generation_task_count": task_count,
        "mcp_phase_1_calls": 1 if task_count else 0,
        "mcp_phase_1_variants": 1 if task_count else 0,
        "mcp_phase_2_calls": 1 if task_count > 1 else 0,
        "mcp_phase_2_variants": max(0, task_count - 1),
        "show_media_rows": rows,
        "delivery_paths": delivery_paths(),
        "copy_plan": [
            {"task_id": task["task_id"], "src": task["source_path"], "out": task["copy_paths"]}
            for task in tasks if task["kind"] == "duplicate"
        ],
        "slice_plan": [
            {"task_id": task["task_id"], "cells": task["cells"], "out": task["slice_paths"]}
            for task in tasks if task["kind"] == "span"
        ],
        "tasks": tasks,
    }


def regenerate(spec: dict[str, Any], raw_cells: str, confirm_group_scope: bool) -> dict[str, Any]:
    errors: list[str] = []
    requested: list[int] = []
    for part in raw_cells.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            requested.append(int(text))
        except ValueError:
            errors.append(f"无效格位：{part!r}")
    requested = sorted(set(requested))
    if not requested:
        errors.append("定向重生成必须提供至少一个获批格位")
    elif any(cell not in ALL_CELLS for cell in requested):
        errors.append("获批格位必须属于 1..9")
    elif set(requested) == ALL_CELLS:
        errors.append("拒绝全九格重生成")

    validated = validate_plan(spec)
    if not validated["ok"]:
        errors.extend(f"plan 校验失败：{message}" for message in validated["errors"])
    if errors:
        return {"ok": False, "errors": errors, "requested_cells": requested}

    tasks = [task for task in validated["tasks"] if set(task["cells"]) & set(requested)]
    affected_cells = sorted({cell for task in tasks for cell in task["cells"]})
    affected_paths = sorted({
        path for task in tasks for path in (
            [task.get("source_path")] if task["kind"] == "duplicate" else []
        ) + task.get("copy_paths", []) + task.get("slice_paths", []) + list(task.get("delivery_paths", {}).values())
        if path
    })
    shared_paths = sorted({task["shared_path"] for task in tasks if task["kind"] == "duplicate"})
    group_impacted = affected_cells != requested
    if group_impacted and not confirm_group_scope:
        return {
            "ok": False,
            "errors": ["获批格位命中重复组或切图组；先确认整组影响范围，再添加 --confirm-group-scope"],
            "requested_cells": requested,
            "affected_cells": affected_cells,
            "affected_paths": affected_paths,
            "shared_paths": shared_paths,
            "impact_requires_confirmation": True,
        }
    return {
        "ok": True,
        "errors": [],
        "requested_cells": requested,
        "affected_cells": affected_cells,
        "affected_paths": affected_paths,
        "shared_paths": shared_paths,
        "copy_plan": [item for item in validated["copy_plan"] if item["task_id"] in {task["task_id"] for task in tasks}],
        "slice_plan": [item for item in validated["slice_plan"] if item["task_id"] in {task["task_id"] for task in tasks}],
        "regeneration_task_count": len(tasks),
        "tasks": tasks,
        "impact_requires_confirmation": group_impacted,
        "confirm_group_scope": bool(confirm_group_scope),
        "anchor_asset_regenerated": False,
        "show_media_rows": validated["show_media_rows"],
        "delivery_paths": validated["delivery_paths"],
    }


def normalize(src: str | Path, outs: list[Path], size: int = CELL) -> dict[str, Any]:
    with Image.open(actual_path(src)) as handle:
        image = handle.convert("RGB")
        if image.size != (size, size):
            image = image.resize((size, size), Image.LANCZOS)
        written = []
        for target in outs:
            target_path = actual_path(target)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            image.save(target_path, "PNG", optimize=True)
            written.append(str(target))
    return {"ok": True, "out": written, "size": [size, size]}


def load_validated_plan(spec_path: str | Path) -> dict[str, Any]:
    spec = json.loads(actual_path(spec_path).read_text(encoding="utf-8"))
    validated = validate_plan(spec)
    if not validated["ok"]:
        raise ValueError("；".join(validated["errors"]))
    return validated


def copy_group(spec_path: str | Path, group: str, src: str | Path, outs: list[Path]) -> dict[str, Any]:
    validated = load_validated_plan(spec_path)
    plan = next((item for item in validated["copy_plan"] if item["task_id"] == group), None)
    if plan is None:
        raise ValueError(f"--group 必须指向 duplicate 组：{group}")
    if canonical_path(str(src)) != plan["src"] or [canonical_path(str(path)) for path in outs] != plan["out"]:
        raise ValueError(f"copy 参数必须与 copy_plan 一致：{plan}")
    source = actual_path(src)
    if not source.is_file():
        raise FileNotFoundError(f"缺少来源文件：{source}")
    written = []
    for target in outs:
        target_path = actual_path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target_path)
        written.append(str(target))
    return {"ok": True, "group": group, "src": str(src), "out": written, "canvas_paths": [str(src)]}


def slice_span(spec_path: str | Path, group: str, image_path: str | Path, cells: list[int], outs: list[Path]) -> dict[str, Any]:
    validated = load_validated_plan(spec_path)
    plan = next((item for item in validated["slice_plan"] if item["task_id"] == group), None)
    if plan is None:
        raise ValueError(f"--group 必须指向 span 组：{group}")
    cells = sorted(int(cell) for cell in cells)
    if cells != plan["cells"] or [canonical_path(str(path)) for path in outs] != plan["out"]:
        raise ValueError(f"slice 参数必须与 slice_plan 一致：{plan}")
    if len({str(path) for path in outs}) != len(outs):
        raise ValueError("切图组 --out 必须逐格独立且互不重复")
    rows, cols = group_geometry(cells)
    with Image.open(actual_path(image_path)) as handle:
        image = handle.convert("RGB")
    width, height = image.size
    target_ratio = cols / rows
    deviation = abs(width / height - target_ratio) / target_ratio
    if deviation > 0.05:
        raise ValueError(f"切图比例偏差 {deviation * 100:.1f}% > 5%")
    scale = max(cols * CELL / width, rows * CELL / height)
    resized = image.resize((max(cols * CELL, round(width * scale)), max(rows * CELL, round(height * scale))), Image.LANCZOS)
    left = (resized.width - cols * CELL) // 2
    top = (resized.height - rows * CELL) // 2
    block = resized.crop((left, top, left + cols * CELL, top + rows * CELL))
    origin_row = min(cell_rc(cell)[0] for cell in cells)
    origin_col = min(cell_rc(cell)[1] for cell in cells)
    written = []
    for cell, target in zip(cells, outs):
        row, col = cell_rc(cell)
        box = ((col - origin_col) * CELL, (row - origin_row) * CELL,
               (col - origin_col + 1) * CELL, (row - origin_row + 1) * CELL)
        target_path = actual_path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        block.crop(box).save(target_path, "PNG", optimize=True)
        written.append(str(target))
    return {"ok": True, "group": group, "cells": cells, "files": written, "size": [CELL, CELL]}


def preview(spec_path: str | Path, panel_dir: str | Path, out: str | Path) -> dict[str, Any]:
    load_validated_plan(spec_path)
    folder = actual_path(panel_dir)
    missing = [name for name in PANEL_NAMES if not (folder / name).is_file()]
    if missing:
        raise FileNotFoundError(f"缺少投放单图：{missing}")
    canvas = Image.new("RGB", (CELL * GRID, CELL * GRID), "white")
    for index, name in enumerate(PANEL_NAMES):
        with Image.open(folder / name) as handle:
            panel = handle.convert("RGB")
        if panel.size != (CELL, CELL):
            raise ValueError(f"{name} 尺寸为 {panel.size}，应为 {(CELL, CELL)}")
        row, col = divmod(index, GRID)
        canvas.paste(panel, (col * CELL, row * CELL))
    target = actual_path(out)
    target.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(target, "PNG", optimize=True)
    return {"ok": True, "out": str(out), "size": [CELL * GRID, CELL * GRID], "deliverable": False}


def show(spec_path: str | Path, panel_dir: str | Path) -> dict[str, Any]:
    spec = json.loads(actual_path(spec_path).read_text(encoding="utf-8"))
    validated = validate_plan(spec)
    if not validated["ok"]:
        raise ValueError("；".join(validated["errors"]))
    folder = actual_path(panel_dir)
    missing = [name for name in PANEL_NAMES if not (folder / name).is_file()]
    if missing:
        raise FileNotFoundError(f"缺少投放单图：{missing}")
    declared_tool = str((spec.get("show_media") or {}).get("tool") or "").strip()
    tool_name = declared_tool or "local"
    return {
        "ok": True,
        "tool": tool_name,
        "runtime_alias": tool_name,
        "rows": validated["show_media_rows"],
        "delivery_paths": validated["delivery_paths"],
        "copy_plan": validated["copy_plan"],
        "slice_plan": validated["slice_plan"],
        "deliverable": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="九图复刻确定性本地处理")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="校验整图参考、结构化计划、磁盘路径与画布展示参数")
    plan.add_argument("--spec", type=Path, required=True)
    plan.add_argument("--strict", action="store_true")

    regen = sub.add_parser("regen", help="计算获批格位的定向重生成范围")
    regen.add_argument("--spec", type=Path, required=True)
    regen.add_argument("--cells", required=True)
    regen.add_argument("--confirm-group-scope", action="store_true")
    regen.add_argument("--strict", action="store_true")

    norm = sub.add_parser("normalize", help="把单图归一化为 1024×1024 PNG")
    norm.add_argument("--src", type=Path, required=True)
    norm.add_argument("--out", type=Path, action="append", required=True)
    norm.add_argument("--size", type=int, default=CELL)

    copy = sub.add_parser("copy", help="按 copy_plan 为重复组逐格复制磁盘副本")
    copy.add_argument("--spec", type=Path, required=True)
    copy.add_argument("--group", required=True)
    copy.add_argument("--src", type=Path, required=True)
    copy.add_argument("--out", type=Path, action="append", required=True)

    comp = sub.add_parser("preview", help="按磁盘 G1..G9 生成仅供一次视觉校验的内部预览图")
    comp.add_argument("--spec", type=Path, required=True)
    comp.add_argument("--dir", type=Path, required=True)
    comp.add_argument("--out", type=Path, required=True)

    show_cmd = sub.add_parser("show", help="输出 show_media 的 3×3 只读展示参数")
    show_cmd.add_argument("--spec", type=Path, required=True)
    show_cmd.add_argument("--dir", type=Path, required=True)

    cut = sub.add_parser("slice", help="按 slice_plan 把跨格图切成逐格独立单图")
    cut.add_argument("--spec", type=Path, required=True)
    cut.add_argument("--group", required=True)
    cut.add_argument("--image", type=Path, required=True)
    cut.add_argument("--cells", required=True)
    cut.add_argument("--out", type=Path, action="append", required=True)

    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            payload = validate_plan(json.loads(actual_path(args.spec).read_text(encoding="utf-8")))
            return emit(payload, args.strict)
        if args.command == "regen":
            spec = json.loads(actual_path(args.spec).read_text(encoding="utf-8"))
            payload = regenerate(spec, args.cells, args.confirm_group_scope)
            return emit(payload, args.strict)
        if args.command == "normalize":
            return emit(normalize(args.src, args.out, args.size))
        if args.command == "copy":
            return emit(copy_group(args.spec, args.group, args.src, args.out))
        if args.command == "preview":
            return emit(preview(args.spec, args.dir, args.out))
        if args.command == "show":
            return emit(show(args.spec, args.dir))
        cells = [int(value) for value in args.cells.split(",") if value.strip()]
        return emit(slice_span(args.spec, args.group, args.image, cells, args.out))
    except (OSError, ValueError, json.JSONDecodeError) as error:
        return emit({"ok": False, "errors": [str(error)]}, True)


if __name__ == "__main__":
    sys.exit(main())

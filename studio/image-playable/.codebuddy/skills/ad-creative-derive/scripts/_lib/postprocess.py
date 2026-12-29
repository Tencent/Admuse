"""Step 6：生图落盘校验、2277 九图自动切分与五维质检规整。"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

from store import CreativeError, E01, E04, E05, register_asset, run_dir

#: 五维质检维度（ad_deliverable 侧重主体保真，template_library 侧重结构贴合）
QA_DIMENSIONS: tuple[tuple[str, str], ...] = (
    ("structure_fit", "版式与骨架贴合度"),
    ("subject_fidelity", "主体清晰度与商品保真"),
    ("copy_legibility", "文案准确性与无乱码"),
    ("color_atmosphere", "配色与氛围一致性"),
    ("compliance", "合规与无无关品牌/水印"),
)

MAX_REVIEW_ATTEMPTS = 2  # 最多重修 1 轮（首图 1 次 + 重修 1 次）


def _require_pil():
    try:
        from PIL import Image  # noqa: PLC0415
    except ImportError as exc:
        raise CreativeError(
            E05,
            "当前 Python 环境缺少 Pillow（PIL），无法执行图片校验与 2277 九图切分；"
            "请确保运行环境已安装 Pillow（pip install Pillow）。",
        ) from exc
    return Image


def _find_gutters(gray_img, axis: int) -> tuple[list[int], bool]:
    """在 1/3 与 2/3 附近搜索低方差高亮/单色分隔线（支持白/浅灰/深色缝）。"""
    width, height = gray_img.size
    length = height if axis == 0 else width
    span = width if axis == 0 else height
    px = gray_img.load()

    def _line_variance(pos: int) -> float:
        step = max(1, span // 160)
        vals = [px[x, pos] if axis == 0 else px[pos, x] for x in range(0, span, step)]
        mean = sum(vals) / len(vals)
        return sum((v - mean) ** 2 for v in vals) / len(vals)

    found: list[int] = []
    window = max(8, int(length * 0.06))
    for ratio in (1 / 3, 2 / 3):
        center = int(round(length * ratio))
        lo = max(2, center - window)
        hi = min(length - 3, center + window)
        best_pos = min(range(lo, hi + 1), key=_line_variance)
        best_var = _line_variance(best_pos)
        # 均匀分隔带的灰度方差显著低于内容行（经验阈值 < 120）
        if best_var < 120.0:
            found.append(best_pos)
        else:
            return [int(round(length / 3)), int(round(2 * length / 3))], False
    return found, True


def cut_nine_grid(source: Path, out_dir: Path, *, square: bool = True) -> dict[str, Any]:
    """将 3×3 九宫格大图切分为 G1.png–G9.png，返回几何报告与文件路径列表。"""
    Image = _require_pil()
    out_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as raw_img:
        img = raw_img.convert("RGB")
        width, height = img.size
        gray = img.convert("L")
        y_cuts, y_ok = _find_gutters(gray, axis=0)
        x_cuts, x_ok = _find_gutters(gray, axis=1)
        detected = y_ok and x_ok
        ys = [0, y_cuts[0], y_cuts[1], height]
        xs = [0, x_cuts[0], x_cuts[1], width]

        cells: list[Path] = []
        cell_sizes: list[list[int]] = []
        idx = 0
        for r in range(3):
            for c in range(3):
                idx += 1
                box = (xs[c], ys[r], xs[c + 1], ys[r + 1])
                cell = img.crop(box)
                if square and cell.size[0] != cell.size[1]:
                    side = max(cell.size)
                    canvas = Image.new("RGB", (side, side), "#FFFFFF")
                    canvas.paste(cell, ((side - cell.size[0]) // 2, (side - cell.size[1]) // 2))
                    cell = canvas
                out_path = out_dir / f"G{idx}.png"
                cell.save(out_path, format="PNG")
                cells.append(out_path)
                cell_sizes.append(list(cell.size))

    return {
        "source_size": [width, height],
        "detected_gutters": detected,
        "fallback_equal_thirds": not detected,
        "x_bounds": xs,
        "y_bounds": ys,
        "cells": [{"file": p.name, "path": str(p), "size": sz} for p, sz in zip(cells, cell_sizes)],
    }


def land_and_postprocess(
    run_id: str,
    *,
    item_id: str,
    image_path: str,
    form: int,
    attempt: int = 1,
) -> dict[str, Any]:
    """将原生生图落盘文件复制到运行目录、校验尺寸，2277 自动切分 9 张并全部登记资产。"""
    src = Path(str(image_path or "").strip()).expanduser()
    if not src.is_file():
        raise CreativeError(E04, f"生图文件不存在：{src}（请先用 download_url 落盘）")

    folder = run_dir(run_id)
    item_dir = folder / "images" / item_id
    item_dir.mkdir(parents=True, exist_ok=True)

    ext = src.suffix.lower() if src.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
    master_path = item_dir / f"master_v{attempt}{ext}"
    if src.resolve() != master_path.resolve():
        shutil.copy2(src, master_path)

    # 读取真实宽高（尽量用 PIL；非 2277 时若无 PIL 仅校验非空文件）
    width = height = 0
    if int(form) == 2277:
        Image = _require_pil()
        with Image.open(master_path) as opened:
            width, height = opened.size
    else:
        try:
            Image = _require_pil()
            with Image.open(master_path) as opened:
                width, height = opened.size
        except CreativeError:
            if master_path.stat().st_size == 0:
                raise CreativeError(E01, f"生图文件为空：{master_path}")

    master_asset = register_asset(
        run_id,
        path=master_path,
        kind="master_image",
        item_id=item_id,
        label=f"{item_id}_master_v{attempt}",
    )

    delivery_assets: list[dict[str, Any]] = []
    grid_report: dict[str, Any] | None = None
    if int(form) == 2277:
        slice_dir = item_dir / f"slices_v{attempt}"
        grid_report = cut_nine_grid(master_path, slice_dir, square=True)
        for cell in grid_report["cells"]:
            a = register_asset(
                run_id,
                path=Path(cell["path"]),
                kind="delivery_slice",
                item_id=item_id,
                label=f"{item_id}_{cell['file']}",
            )
            delivery_assets.append(a)
    else:
        delivery_assets.append(master_asset)

    return {
        "item_id": item_id,
        "form": int(form),
        "attempt": attempt,
        "size": [width, height],
        "master": master_asset,
        "delivery": delivery_assets,
        "delivery_paths": [a["path"] for a in delivery_assets],
        "delivery_urls": [a["url"] for a in delivery_assets],
        "grid_report": grid_report,
    }


def normalize_review(raw: dict[str, Any], *, attempt: int = 1) -> dict[str, Any]:
    """规整 vision_analyze 五维质检结果，决定是否通过或需要重修。"""
    dims_in = raw.get("dimensions") if isinstance(raw.get("dimensions"), dict) else raw
    dimensions: dict[str, dict[str, Any]] = {}
    scores: list[float] = []
    issues: list[str] = []

    for key, label in QA_DIMENSIONS:
        entry = dims_in.get(key) if isinstance(dims_in, dict) else None
        if isinstance(entry, dict):
            score = float(entry.get("score") if entry.get("score") is not None else 4.0)
            passed = bool(entry.get("pass", score >= 3.5))
            note = str(entry.get("note") or "").strip()
        elif isinstance(entry, (int, float)):
            score = float(entry)
            passed = score >= 3.5
            note = ""
        else:
            score = 4.0
            passed = True
            note = ""
        score = max(1.0, min(5.0, score))
        dimensions[key] = {"label": label, "score": score, "pass": passed, "note": note}
        scores.append(score)
        if not passed:
            issues.append(f"{label}（{score:.1f}分）：{note or '未达标'}")

    avg_score = round(sum(scores) / len(scores), 2) if scores else 0.0
    explicit_pass = raw.get("passed")
    passed_all = bool(explicit_pass) if isinstance(explicit_pass, bool) else (not issues and avg_score >= 3.8)
    needs_retry = (not passed_all) and int(attempt) < MAX_REVIEW_ATTEMPTS
    retry_hint = "；".join(issues) if issues else str(raw.get("retry_hint") or "")

    return {
        "attempt": int(attempt),
        "avg_score": avg_score,
        "passed": passed_all,
        "needs_retry": needs_retry,
        "issues": issues,
        "retry_hint": retry_hint,
        "dimensions": dimensions,
    }

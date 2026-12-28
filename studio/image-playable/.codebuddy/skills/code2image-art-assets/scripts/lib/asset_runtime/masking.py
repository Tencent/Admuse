"""Derive matching records from actual sheet pixels, never from guesses.

The plan requires `matches/<sheet>.json` with a pixel bbox per item, and the
documented way to get them was "compute connected components yourself". Without a
tool, callers eyeballed boxes and paid for a re-cut when the box was off, or
scored the subject with a colour key that deleted purple bodywork along with the
background.

This module samples the sheet's real background colour, separates the subject
from it, and writes a matching record with a real bbox per item. It deliberately
does not claim semantic approval: `decision` is approved only for geometry
(a box that provably contains a distinct subject), and the record tells the
reviewer to confirm identity with one look.
"""
from __future__ import annotations

import math
from collections import deque
from pathlib import Path

from PIL import Image

from ..common import ArtError, digest_file, write_json
from .contracts import asset_key

MAX_SHEET_PIXELS = 16 * 1024 * 1024


def _load(image_path: Path):
    try:
        with Image.open(image_path) as image:
            image.load()
            rgba = image.convert("RGBA")
    except (OSError, ValueError) as exc:
        raise ArtError("sheet_invalid", f"Cannot read sheet image: {exc}")
    if rgba.width * rgba.height > MAX_SHEET_PIXELS:
        raise ArtError("sheet_invalid", "Sheet exceeds the pixel limit")
    return rgba


def _background_sample(image: Image.Image, tolerance: int, border: int = 3):
    """Pick the dominant border colour instead of assuming a corner.

    A single corner pixel is often a stray shadow; the mode of the whole border
    band is far more stable and is what a human would call "the background".
    """
    width, height = image.size
    votes = {}
    for y in range(height):
        for x in range(width):
            if border <= x < width - border and border <= y < height - border:
                continue
            pixel = image.getpixel((x, y))
            if pixel[3] < 8:
                key = ("alpha",)
            else:
                key = (pixel[0] // 8, pixel[1] // 8, pixel[2] // 8)
            votes[key] = votes.get(key, 0) + 1
    if not votes:
        return None
    key = max(votes, key=votes.get)
    if key == ("alpha",):
        return {"kind": "alpha", "rgb": None, "coverage": votes[key] / (2 * (width + height) * border)}
    buckets = (key[0] * 8 + 4, key[1] * 8 + 4, key[2] * 8 + 4)
    return {"kind": "opaque", "rgb": list(buckets),
            "coverage": votes[key] / (2 * (width + height) * border)}


def _foreground(image: Image.Image, background, tolerance: int):
    """Boolean grid: True where the pixel belongs to a subject."""
    width, height = image.size
    pixels = image.load()
    if background["kind"] == "alpha":
        return [[pixels[x, y][3] > 16 for x in range(width)] for y in range(height)]
    bg = background["rgb"]
    return [[max(abs(pixels[x, y][c] - bg[c]) for c in range(3)) > tolerance
             for x in range(width)] for y in range(height)]


def _background_connected(image: Image.Image, background, tolerance: int, reach: int = 1):
    """Mark only the background that is reachable from the border.

    A global colour test deletes every pixel close to the background colour,
    including parts inside the subject (purple bodywork against a magenta sheet
    became a hole). Flooding inward from the border keeps interior regions that
    merely resemble the background, which is the difference between removing a
    backdrop and perforating the art.
    """
    width, height = image.size
    pixels = image.load()
    if background["kind"] == "alpha":
        is_bg = lambda x, y: pixels[x, y][3] <= 16
    else:
        bg = background["rgb"]
        is_bg = lambda x, y: max(abs(pixels[x, y][c] - bg[c]) for c in range(3)) <= tolerance
    # `reach` softens anti-aliased edges: a border-adjacent pixel is background if
    # it is within `reach * tolerance` of the sampled colour.
    bg = background["rgb"]
    def near_edge(x, y):
        if background["kind"] == "alpha":
            return pixels[x, y][3] <= 16 + reach * 8
        return max(abs(pixels[x, y][c] - bg[c]) for c in range(3)) <= tolerance + reach * 4

    background_mask = [[False] * width for _ in range(height)]
    queue = deque()
    for x in range(width):
        for y in (0, height - 1):
            if near_edge(x, y) and not background_mask[y][x]:
                background_mask[y][x] = True
                queue.append((x, y))
    for y in range(height):
        for x in (0, width - 1):
            if near_edge(x, y) and not background_mask[y][x]:
                background_mask[y][x] = True
                queue.append((x, y))
    while queue:
        cx, cy = queue.popleft()
        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
            if 0 <= nx < width and 0 <= ny < height and not background_mask[ny][nx] and near_edge(nx, ny):
                background_mask[ny][nx] = True
                queue.append((nx, ny))
    return background_mask


def foreground_from_border(image: Image.Image, background, tolerance: int):
    """Subject mask = anything the border-connected background did not reach."""
    background_mask = _background_connected(image, background, tolerance)
    height = len(background_mask)
    width = len(background_mask[0]) if height else 0
    return [[not background_mask[y][x] for x in range(width)] for y in range(height)]


def _component_grid(foreground, min_pixels: int, scale: int = 1):
    """Connected components (4-neighbour) as bounding boxes in sheet space.

    `scale` > 1 means the grid was downsampled; boxes are scaled back up, so a
    small subject still gets a box in the original coordinate space.
    """
    height = len(foreground)
    width = len(foreground[0]) if height else 0
    seen = [[False] * width for _ in range(height)]
    boxes = []
    for y in range(height):
        for x in range(width):
            if not foreground[y][x] or seen[y][x]:
                continue
            queue = deque([(x, y)])
            seen[y][x] = True
            x0 = x1 = x
            y0 = y1 = y
            count = 0
            while queue:
                cx, cy = queue.popleft()
                count += 1
                x0, x1, y0, y1 = min(x0, cx), max(x1, cx), min(y0, cy), max(y1, cy)
                for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                    if 0 <= nx < width and 0 <= ny < height and foreground[ny][nx] and not seen[ny][nx]:
                        seen[ny][nx] = True
                        queue.append((nx, ny))
            if count >= min_pixels:
                boxes.append([x0 * scale, y0 * scale, (x1 + 1) * scale, (y1 + 1) * scale])
    return boxes


def _order_slots(boxes, columns, rows, sheet_size):
    """Assign boxes to grid slots by reading order.

    Row-major order is what the sheet prompt asked for. Sorting by (row, column)
    derived from the box centre keeps that promise even when subjects are not
    perfectly aligned, instead of sorting by raw pixel position.
    """
    cell_w = sheet_size[0] / max(1, columns)
    cell_h = sheet_size[1] / max(1, rows)
    decorated = []
    for box in boxes:
        cx = (box[0] + box[2]) / 2
        cy = (box[1] + box[3]) / 2
        row = min(rows - 1, int(cy // cell_h))
        col = min(columns - 1, int(cx // cell_w))
        decorated.append((row, col, box))
    decorated.sort(key=lambda item: (item[0], item[1]))
    return [(row, col, box) for row, col, box in decorated]


def _pad(box, sheet_size, pad_ratio=0.04):
    width, height = sheet_size
    pad_x = max(2, int((box[2] - box[0]) * pad_ratio))
    pad_y = max(2, int((box[3] - box[1]) * pad_ratio))
    return [max(0, box[0] - pad_x), max(0, box[1] - pad_y),
            min(width, box[2] + pad_x), min(height, box[3] + pad_y)]


def derive_matching(sheet, image_path: Path, run_dir: Path, *, reviewer="algorithm",
                    tolerance=18, write_masks=False) -> dict:
    """Write a matching record whose boxes come from real pixels.

    Fails loudly when the number of detected subjects does not match the sheet, so
    a paid generation is never silently cut into the wrong number of assets.
    """
    image = _load(image_path)
    width, height = image.size
    background = _background_sample(image, tolerance)
    if background is None:
        raise ArtError("sheet_invalid", "Could not sample a background colour")

    expected = len(sheet["items"])
    # Downsample first: a 1536px sheet has 2.3M pixels and a pure-Python flood fill
    # over that is far too slow for an interactive step.
    scale = max(1, math.ceil(max(width, height) / 512))
    if scale > 1:
        small = image.resize((max(1, width // scale), max(1, height // scale)), Image.Resampling.NEAREST)
        background_small = _background_sample(small, tolerance)
        # Border flood fill, not a global colour test: interior pixels that happen
        # to resemble the backdrop must stay part of the subject.
        foreground = foreground_from_border(small, background_small, tolerance)
        work_size = small.size
    else:
        foreground = foreground_from_border(image, background, tolerance)
        work_size = image.size
    boxes = _component_grid(foreground, min_pixels=max(12, (work_size[0] * work_size[1]) // 20000), scale=scale)
    if not boxes:
        raise ArtError("sheet_mask_invalid",
                       "No subject separated from the background. Regenerate with a flat contrasting "
                       "background, or provide masks manually.")
    if len(boxes) != expected:
        # Report the discrepancy instead of guessing an assignment.
        raise ArtError(
            "sheet_subject_count_mismatch",
            f"Detected {len(boxes)} separate subjects but the sheet declares {expected}. "
            f"Boxes: {boxes}. Regenerate the sheet, or write matches/<sheet>.json by hand after "
            f"confirming which box is which.")

    ordered = _order_slots(boxes, sheet["columns"], sheet["rows"], (width, height))

    # Every declared slot must receive exactly one subject. Filling a collision
    # or an empty slot by guessing an index silently mislabels paid art, so this
    # refuses and reports instead.
    slots = {}
    for slot_row, slot_col, box in ordered:
        slots.setdefault((slot_row, slot_col), []).append(box)
    expected_slots = [(r, c) for r in range(sheet["rows"]) for c in range(sheet["columns"])]
    collisions = {f"{r},{c}": len(v) for (r, c), v in slots.items() if len(v) > 1}
    occupied = set(slots)
    empty = [f"{r},{c}" for r, c in expected_slots if (r, c) not in occupied]
    declared_slots = max(1, len(sheet["items"]))
    if collisions or (expected == len(expected_slots) and empty):
        raise ArtError(
            "sheet_slot_conflict",
            f"Cannot map subjects to slots one-to-one: collisions={collisions or 'none'}, "
            f"empty={empty or 'none'}. Sheet declares {expected} item(s) over "
            f"{sheet['columns']}x{sheet['rows']} cells. Nothing was written. "
            f"Regenerate with clearer separation, or author matches/<sheet>.json by hand "
            f"after confirming which box is which.")

    # A pixel-level foreground map lets --write-masks emit a real alpha mask
    # rather than a copy of the crop, which would still be fully opaque and fail
    # the alpha boundary check when cut. Border flood fill keeps interior regions
    # that merely resemble the background colour.
    full_foreground = foreground_from_border(image, background, tolerance) if write_masks else None
    items = []
    # Masks live beside the matching file because `extract_sheet` resolves
    # `mask_file` relative to the matching record's own directory.
    masks_dir = run_dir / "matches" / "masks"
    # Slot identity follows the compiled sheet order, which is what the prompt
    # numbered. Sorting by key here earlier made prompt slot N and cut slot N
    # refer to different assets whenever keys were not alphabetical.
    ordered_items = list(sheet["items"])
    for (slot_row, slot_col, box) in ordered:
        index = slot_row * sheet["columns"] + slot_col
        if index >= len(ordered_items):
            raise ArtError(
                "sheet_slot_conflict",
                f"Slot {slot_row},{slot_col} is outside the declared item list; nothing was written.")
        item = ordered_items[index]
        padded = _pad(box, (width, height))
        record = {"key": item["key"], "state": item["state"],
                  "bbox": padded, "confidence": 0.95}
        if write_masks:
            mask_name = f"{item['key']}__{item['state']}.png"
            target = masks_dir / mask_name
            target.parent.mkdir(parents=True, exist_ok=True)
            _write_mask(full_foreground, padded, target)
            record["mask_file"] = str(Path("masks") / mask_name)
            record["mask_sha256"] = digest_file(target)
            record["mask_space"] = "crop"
        items.append(record)

    matching = {
        "sheet_sha256": digest_file(image_path),
        "reviewer": reviewer,
        "decision": "geometry_approved" if reviewer == "algorithm" else "approved",
        "method": "border_flood_fill_connected_components",
        "background": background,
        "tolerance": tolerance,
        "note": ("Boxes were derived from real pixels with a border-flood background test. This "
                 "approves geometry only: confirm with one look that each slot holds the intended "
                 "subject before treating it as art approval."),
        "items": items,
    }
    matches_dir = run_dir / "matches"
    matches_dir.mkdir(parents=True, exist_ok=True)
    path = matches_dir / f"{sheet['id']}.json"
    write_json(path, matching)
    # Coverage is expressed over the same expanded identity the cut produces.
    covered = {asset_key(item) for item in items}
    declared = {asset_key(item): item for item in sheet["items"]}
    missing = [key for key in declared if key not in covered]
    return {
        "ok": not missing,
        "sheet_id": sheet["id"],
        "matching_path": str(path),
        "subjects_detected": len(boxes),
        "items_written": len(items),
        "background": background,
        "missing_pairs": missing,
        "next": "Re-run `run --sheet` with the same image to cut these boxes.",
    }


def _write_mask(foreground, box, target: Path):
    """Write a real alpha mask for the subject inside `box`.

    Sized exactly to the crop, because `extract_sheet` validates mask dimensions
    against the declared `mask_space` and refuses a resize. A plain crop copy
    would also be fully opaque and fail the alpha boundary check.
    """
    x0, y0, x1, y1 = box
    mask = Image.new("L", (x1 - x0, y1 - y0), 0)
    pixels = mask.load()
    for y in range(y0, y1):
        row = foreground[y]
        for x in range(x0, x1):
            if row[x]:
                pixels[x - x0, y - y0] = 255
    mask.save(target, "PNG")

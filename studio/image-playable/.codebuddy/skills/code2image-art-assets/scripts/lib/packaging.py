"""Atlas packing for engine delivery.

The schema-3.0 runtime only needs deterministic shelf packing with padding and
extrude. Manifest validation lives in `asset_runtime.delivery`.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image

from .common import ArtError, write_json


def build_atlas(
    entries: list[dict],
    out_dir: Path,
    *,
    max_size: int = 2048,
    padding: int = 2,
    extrude: int = 0,
) -> dict:
    if not entries:
        raise ArtError("atlas_empty", "Cannot build an atlas without assets")

    def sort_key(entry):
        w, h = entry["pixel_size"]
        return (-h, -w, entry["key"])

    ordered = sorted(entries, key=sort_key)
    pages: list[dict] = []
    page_frames: dict[str, dict] = {}
    images: list[Image.Image] = []

    canvas = Image.new("RGBA", (max_size, max_size), (0, 0, 0, 0))
    x = y = 0
    shelf_h = 0
    used_h = 0
    page_index = 1

    def new_page():
        nonlocal canvas, x, y, shelf_h, used_h, page_index, page_frames
        pages.append({
            "file": f"atlas-{page_index}.png",
            "size": [max_size, max(1, used_h)],
            "frames": page_frames,
        })
        images.append(canvas.crop((0, 0, max_size, max(1, used_h))))
        page_index += 1
        canvas = Image.new("RGBA", (max_size, max_size), (0, 0, 0, 0))
        page_frames = {}
        x = y = 0
        shelf_h = 0
        used_h = 0

    for entry in ordered:
        source = out_dir / entry["file"]
        with Image.open(source) as im:
            im = im.convert("RGBA")
            w, h = im.size
            if w + 2 * extrude > max_size or h + 2 * extrude > max_size:
                raise ArtError(
                    "atlas_too_small",
                    f"{entry['key']} is {w}x{h}; exceeds atlas.max_size={max_size}",
                )
            cell_w, cell_h = w + 2 * extrude, h + 2 * extrude
            if x + cell_w > max_size:
                x = 0
                y += shelf_h + padding
                shelf_h = 0
            if y + cell_h > max_size:
                new_page()

            ox, oy = x + extrude, y + extrude
            canvas.paste(im, (ox, oy))
            if extrude:
                _extrude_edges(canvas, ox, oy, w, h, extrude)

            page_frames[entry["key"]] = {
                "frame": [ox, oy, w, h],
                "source_size": [w, h],
                "sprite_source": [w, h, 0, 0],
                "rotated": False,
            }
            x += cell_w + padding
            shelf_h = max(shelf_h, cell_h)
            used_h = max(used_h, y + cell_h)

    pages.append({
        "file": f"atlas-{page_index}.png",
        "size": [max_size, max(1, used_h)],
        "frames": page_frames,
    })
    images.append(canvas.crop((0, 0, max_size, max(1, used_h))))

    if len(images) == 1:
        images[0].save(out_dir / "atlas.png", "PNG", optimize=True)
        pages[0]["file"] = "atlas.png"
    else:
        for page, image in zip(pages, images):
            image.save(out_dir / page["file"], "PNG", optimize=True)

    atlas = {
        "schema_version": "1.0",
        "padding": padding,
        "extrude": extrude,
        "max_size": max_size,
        "pages": pages,
    }
    write_json(out_dir / "atlas.json", atlas)
    return atlas


def _extrude_edges(canvas: Image.Image, ox: int, oy: int, w: int, h: int, e: int) -> None:
    region = canvas.crop((ox, oy, ox + w, oy + h))
    for i in range(1, e + 1):
        canvas.paste(region.crop((0, 0, w, 1)).resize((w, 1)), (ox, oy - i))
        canvas.paste(region.crop((0, h - 1, w, h)).resize((w, 1)), (ox, oy + h + i - 1))
        canvas.paste(region.crop((0, 0, 1, h)).resize((1, h)), (ox - i, oy))
        canvas.paste(region.crop((w - 1, 0, w, h)).resize((1, h)), (ox + w + i - 1, oy))
    canvas.paste(region.crop((0, 0, 1, 1)).resize((e, e)), (ox - e, oy - e))
    canvas.paste(region.crop((w - 1, 0, w, 1)).resize((e, e)), (ox + w, oy - e))
    canvas.paste(region.crop((0, h - 1, 1, h)).resize((e, e)), (ox - e, oy + h))
    canvas.paste(region.crop((w - 1, h - 1, w, h)).resize((e, e)), (ox + w, oy + h))

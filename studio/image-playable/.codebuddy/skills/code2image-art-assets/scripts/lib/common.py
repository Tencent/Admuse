"""Shared helpers for the asset generator."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parents[2]
TEMPLATE_VERSION = "2"
FONT_STACK = "DejaVu Sans, Arial, Helvetica, sans-serif"


class ArtError(Exception):
    """A deterministic, user-facing failure."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def digest_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise ArtError("file_missing", f"File not found: {path}")
    except json.JSONDecodeError as exc:
        raise ArtError("json_invalid", f"Invalid JSON in {path}: {exc}")


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def write_json(path: Path, value) -> None:
    atomic_write(path, (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def atomic_copy(source: Path, destination: Path) -> None:
    """Copy through a sibling temp file before publishing to readers."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(destination.parent), prefix=".tmp-")
    os.close(fd)
    try:
        with open(source, "rb") as src, open(tmp, "wb") as dst:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    break
                dst.write(chunk)
        os.replace(tmp, destination)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


# ---------- colour helpers ----------

_HEX = re.compile(r"^#([0-9a-fA-F]{6})$")


def hex_to_rgb(value: str) -> tuple[int, int, int]:
    m = _HEX.match(value or "")
    if not m:
        raise ArtError("color_invalid", f"Expected #RRGGBB, got: {value!r}")
    h = m.group(1)
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    return "#%02X%02X%02X" % tuple(max(0, min(255, int(round(c)))) for c in rgb)


def alpha(hex_color: str, a: float) -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"rgba({r},{g},{b},{max(0.0, min(1.0, a)):.3f})"


def mix(a: str, b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ra, ga, ba = hex_to_rgb(a)
    rb, gb, bb = hex_to_rgb(b)
    return rgb_to_hex((ra + (rb - ra) * t, ga + (gb - ga) * t, ba + (bb - ba) * t))


def shade(color: str, amount: float) -> str:
    """Positive lightens toward white, negative darkens toward black."""
    target = "#FFFFFF" if amount >= 0 else "#000000"
    return mix(color, target, abs(amount))


def luminance(color: str) -> float:
    r, g, b = hex_to_rgb(color)
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0


def readable_on(color: str) -> str:
    return "#1D2433" if luminance(color) > 0.62 else "#FFFFFF"

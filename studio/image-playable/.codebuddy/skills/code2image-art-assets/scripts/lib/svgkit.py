"""Small SVG builder used by every template.

Only a restricted vocabulary is emitted: shapes, gradients, clip paths,
patterns, drop shadows and text. No scripts, styles or external references.
All caller-supplied attribute values are escaped; the assembled document is
also checked by `spec.check_svg_document` before rasterization.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from .common import FONT_STACK, alpha, hex_to_rgb


def num(value: float) -> str:
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text or "0"


def esc(text: str) -> str:
    return escape(str(text), {'"': "&quot;", "'": "&apos;"})


class Doc:
    def __init__(self) -> None:
        self._defs: list[str] = []
        self._n = 0

    def uid(self, base: str) -> str:
        self._n += 1
        return f"{base}{self._n}"

    def add(self, markup: str) -> str:
        self._defs.append(markup)
        return markup

    def defs(self) -> str:
        return "".join(self._defs)


def linear(doc: Doc, stops: list[tuple[float, str, float]], x1=0, y1=0, x2=0, y2=1) -> str:
    gid = doc.uid("lg")
    body = "".join(
        f'<stop offset="{num(off * 100)}%" stop-color="{esc(color)}" stop-opacity="{num(op)}"/>'
        for off, color, op in stops
    )
    doc.add(
        f'<linearGradient id="{esc(gid)}" x1="{num(x1)}" y1="{num(y1)}" '
        f'x2="{num(x2)}" y2="{num(y2)}">{body}</linearGradient>'
    )
    return gid


def radial(doc: Doc, stops: list[tuple[float, str, float]], cx=0.5, cy=0.5, r=0.5, fx=None, fy=None) -> str:
    gid = doc.uid("rg")
    body = "".join(
        f'<stop offset="{num(off * 100)}%" stop-color="{esc(color)}" stop-opacity="{num(op)}"/>'
        for off, color, op in stops
    )
    fx = cx if fx is None else fx
    fy = cy if fy is None else fy
    doc.add(
        f'<radialGradient id="{esc(gid)}" cx="{num(cx)}" cy="{num(cy)}" r="{num(r)}" '
        f'fx="{num(fx)}" fy="{num(fy)}">{body}</radialGradient>'
    )
    return gid


def shadow(doc: Doc, color: str, opacity: float, blur: float, dx: float = 0, dy: float = 4) -> str:
    fid = doc.uid("sh")
    doc.add(
        f'<filter id="{esc(fid)}" x="-40%" y="-40%" width="180%" height="180%">'
        f'<feDropShadow dx="{num(dx)}" dy="{num(dy)}" stdDeviation="{num(max(0.01, blur / 2))}" '
        f'flood-color="{esc(color)}" flood-opacity="{num(opacity)}"/>'
        f"</filter>"
    )
    return fid


def clip_rect(doc: Doc, w: float, h: float, r: float) -> str:
    cid = doc.uid("cp")
    doc.add(
        f'<clipPath id="{esc(cid)}"><rect x="0" y="0" width="{num(w)}" height="{num(h)}" rx="{num(r)}"/></clipPath>'
    )
    return cid


def clip_path(doc: Doc, d: str) -> str:
    cid = doc.uid("cp")
    doc.add(f'<clipPath id="{esc(cid)}"><path d="{esc(d)}"/></clipPath>')
    return cid


def rect(
    x, y, w, h, r=0, fill="none", stroke=None, sw=0, opacity=1.0,
    filter_id=None, extra="",
) -> str:
    parts = [
        f'x="{num(x)}"', f'y="{num(y)}"', f'width="{num(w)}"', f'height="{num(h)}"',
    ]
    if r:
        parts.append(f'rx="{num(r)}"')
    parts.append(f'fill="{esc(fill)}"')
    if stroke:
        parts.append(f'stroke="{esc(stroke)}"')
        parts.append(f'stroke-width="{num(sw)}"')
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    if filter_id:
        parts.append(f'filter="url(#{esc(filter_id)})"')
    if extra:
        parts.append(extra)
    return f"<rect {' '.join(parts)}/>"


def circle(cx, cy, r, fill="none", stroke=None, sw=0, opacity=1.0, extra="", filter_id=None) -> str:
    parts = [f'cx="{num(cx)}"', f'cy="{num(cy)}"', f'r="{num(r)}"', f'fill="{esc(fill)}"']
    if stroke:
        parts += [f'stroke="{esc(stroke)}"', f'stroke-width="{num(sw)}"']
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    if filter_id:
        parts.append(f'filter="url(#{esc(filter_id)})"')
    if extra:
        parts.append(extra)
    return f"<circle {' '.join(parts)}/>"


def ellipse(cx, cy, rx, ry, fill="none", opacity=1.0, extra="", filter_id=None) -> str:
    parts = [f'cx="{num(cx)}"', f'cy="{num(cy)}"', f'rx="{num(rx)}"', f'ry="{num(ry)}"', f'fill="{esc(fill)}"']
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    if filter_id:
        parts.append(f'filter="url(#{esc(filter_id)})"')
    if extra:
        parts.append(extra)
    return f"<ellipse {' '.join(parts)}/>"


def path(d, fill="none", stroke=None, sw=0, opacity=1.0, extra="") -> str:
    parts = [f'd="{esc(d)}"', f'fill="{esc(fill)}"']
    if stroke:
        parts += [f'stroke="{esc(stroke)}"', f'stroke-width="{num(sw)}"',
                  'stroke-linecap="round"', 'stroke-linejoin="round"']
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    if extra:
        parts.append(extra)
    return f"<path {' '.join(parts)}/>"


def polygon(points: list[tuple[float, float]], fill="none", stroke=None, sw=0, opacity=1.0) -> str:
    pts = " ".join(f"{num(x)},{num(y)}" for x, y in points)
    parts = [f'points="{pts}"', f'fill="{esc(fill)}"']
    if stroke:
        parts += [f'stroke="{esc(stroke)}"', f'stroke-width="{num(sw)}"', 'stroke-linejoin="round"']
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    return f"<polygon {' '.join(parts)}/>"


def text(x, y, value, size, fill, weight="700", anchor="middle", opacity=1.0, letter_spacing=None) -> str:
    parts = [
        f'x="{num(x)}"', f'y="{num(y)}"', f'font-family="{esc(FONT_STACK)}"',
        f'font-size="{num(size)}"', f'font-weight="{esc(weight)}"', f'text-anchor="{esc(anchor)}"',
        f'fill="{esc(fill)}"',
    ]
    if opacity != 1.0:
        parts.append(f'opacity="{num(opacity)}"')
    if letter_spacing is not None:
        parts.append(f'letter-spacing="{num(letter_spacing)}"')
    return f"<text {' '.join(parts)}>{esc(value)}</text>"


def group(content: str, transform: str | None = None, opacity: float = 1.0,
          clip: str | None = None, extra: str = "") -> str:
    attrs = []
    if transform:
        attrs.append(f'transform="{esc(transform)}"')
    if opacity != 1.0:
        attrs.append(f'opacity="{num(opacity)}"')
    if clip:
        attrs.append(f'clip-path="url(#{esc(clip)})"')
    if extra:
        attrs.append(extra)
    joined = (" " + " ".join(attrs)) if attrs else ""
    return f"<g{joined}>{content}</g>"


def gradient_stops(color: str, strength: float, reverse: bool = False) -> list[tuple[float, str, float]]:
    """A subtle top-light gradient derived from one colour."""
    from .common import shade

    top = shade(color, strength)
    bottom = shade(color, -strength * 0.6)
    if reverse:
        return [(0.0, bottom, 1.0), (1.0, top, 1.0)]
    return [(0.0, top, 1.0), (1.0, bottom, 1.0)]


def rgba(color: str, value: float) -> str:
    return alpha(color, value)


def rgb_tuple(color: str) -> tuple[int, int, int]:
    return hex_to_rgb(color)

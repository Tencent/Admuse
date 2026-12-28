"""Asset variant record and SVG safety validation.

The schema-3.0 runtime only needs `Variant` (the renderer's input record),
`pixel_size`, and the SVG allowlist. The old request/brief contracts and
schema-driven request validation are no longer part of the public API.
"""
from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

from .common import ArtError

SVG_NS = "http://www.w3.org/2000/svg"

ALLOWED_TAGS = {
    "g", "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
    "defs", "linearGradient", "radialGradient", "stop", "clipPath", "pattern",
    "filter", "feDropShadow", "feGaussianBlur", "feOffset", "feBlend",
    "feColorMatrix", "feComposite", "feFlood", "text", "tspan", "title", "desc",
    "use", "mask",
}

FORBIDDEN_TAGS = {
    "script", "foreignObject", "image", "iframe", "object", "embed",
    "audio", "video", "animate", "animateTransform", "animateMotion", "set",
    "style", "font-face", "cursor", "handler",
}

MAX_SVG_BYTES = 200_000
MAX_NODES = 6000
MAX_DEPTH = 48


@dataclass
class Variant:
    key: str
    asset_id: str
    variant: str | None
    template: str
    size: tuple[int, int]
    params: dict
    state: str
    theme: str
    pivot: tuple[float, float]
    padding: float
    scale: float
    svg: str | None
    notes: str | None
    palette: dict = field(default_factory=dict)
    tokens: dict = field(default_factory=dict)


def pixel_size(item: Variant) -> tuple[int, int]:
    w, h = item.size
    return max(1, int(round(w * item.scale))), max(1, int(round(h * item.scale)))


# ---------- SVG safety ----------

_RAW_FORBIDDEN = (
    "<!doctype", "<!entity", "<?xml-stylesheet", "javascript:", "@import",
    "url(http", "url(//", "url('http", 'url("http',
)


def check_svg_node(root) -> None:
    """Validate generated or user-supplied SVG nodes with the same allowlist."""
    nodes = 0
    stack = [(child, 1) for child in list(root)]
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            raise ArtError("svg_too_complex", f"SVG exceeds {MAX_NODES} nodes")
        if depth > MAX_DEPTH:
            raise ArtError("svg_too_deep", f"SVG nesting exceeds {MAX_DEPTH}")
        tag = node.tag.split("}")[-1]
        if tag in FORBIDDEN_TAGS:
            raise ArtError("svg_forbidden", f"Forbidden SVG element: <{tag}>")
        if tag not in ALLOWED_TAGS:
            raise ArtError("svg_forbidden", f"Unsupported SVG element: <{tag}>")
        for attr, value in node.attrib.items():
            name = attr.split("}")[-1].lower()
            if name.startswith("on"):
                raise ArtError("svg_forbidden", f"Event handler attribute not allowed: {attr}")
            if name == "href" and not value.startswith("#"):
                raise ArtError("svg_external", f"External reference not allowed: {value[:64]}")
            if name == "style" and ("url(" in value.lower() or "expression" in value.lower()):
                raise ArtError("svg_forbidden", "Unsafe inline style")
            lowered = value.lower()
            if "javascript:" in lowered or "url(http" in lowered or "url(//" in lowered:
                raise ArtError("svg_forbidden", f"Unsafe SVG attribute value: {name}")
        for child in list(node):
            stack.append((child, depth + 1))


def check_svg_document(svg: str) -> None:
    """Run the safety allowlist over the complete assembled SVG document."""
    if len(svg.encode("utf-8")) > MAX_SVG_BYTES:
        raise ArtError("svg_too_large", f"SVG document exceeds {MAX_SVG_BYTES} bytes")
    low = svg.lower()
    for token in _RAW_FORBIDDEN:
        if token in low:
            raise ArtError("svg_forbidden", f"SVG contains forbidden token: {token}")
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise ArtError("svg_invalid", f"SVG document does not parse: {exc}")
    if root.tag != f"{{{SVG_NS}}}svg":
        raise ArtError("svg_invalid", "SVG document root must be <svg>")
    check_svg_node(root)


def check_svg_fragment(fragment: str) -> None:
    if len(fragment.encode("utf-8")) > MAX_SVG_BYTES:
        raise ArtError("svg_too_large", f"SVG fragment exceeds {MAX_SVG_BYTES} bytes")
    low = fragment.lower()
    for token in _RAW_FORBIDDEN:
        if token in low:
            raise ArtError("svg_forbidden", f"SVG contains forbidden token: {token}")

    try:
        root = ET.fromstring(f'<root xmlns="{SVG_NS}">{fragment}</root>')
    except ET.ParseError as exc:
        raise ArtError("svg_invalid", f"SVG fragment does not parse: {exc}")
    check_svg_node(root)

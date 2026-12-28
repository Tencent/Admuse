"""SVG assembly for trusted templates and validated user fragments.

Only the schema-3.0 path uses this module: assemble one SVG document from a
template or fragment. Rasterization lives in `asset_runtime.code_backend`.
"""
from __future__ import annotations

from . import svgkit as S
from .common import ArtError
from .spec import Variant, check_svg_document, check_svg_fragment, pixel_size
from .templates import TEMPLATES


def build_svg(item: Variant) -> str:
    w, h = item.size
    pw, ph = pixel_size(item)
    pad = max(0.0, min(0.24, item.padding))
    sx = 1.0 - pad * 2
    sy = 1.0 - pad * 2

    if item.svg is not None:
        check_svg_fragment(item.svg)
        inner = item.svg
        defs = ""
    else:
        fn = TEMPLATES.get(item.template)
        if fn is None:
            raise ArtError(
                "template_unknown",
                f"Unknown template '{item.template}' for asset '{item.key}'. "
                f"Available: {', '.join(sorted(TEMPLATES))}",
            )
        doc = S.Doc()
        inner = fn(doc, w, h, item.params, item.palette, item.tokens, item.state)
        defs = doc.defs()

    if pad:
        content = (
            f'<g transform="translate({S.num(w * pad)},{S.num(h * pad)}) '
            f'scale({S.num(sx)},{S.num(sy)})">{inner}</g>'
        )
    else:
        content = inner

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{pw}" height="{ph}" '
        f'viewBox="0 0 {w} {h}" shape-rendering="geometricPrecision">'
        f"<defs>{defs}</defs>{content}</svg>"
    )
    check_svg_document(svg)
    return svg

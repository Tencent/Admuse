"""Parametric vector templates for playable-demo art.

Every template is a pure function of (canvas, params, palette, tokens, state) and
returns an SVG fragment. Coordinates are in logical units, so the same template
renders at any pixel size without quality loss.
"""
from __future__ import annotations

import math

from . import svgkit as S
from .common import ArtError, alpha, mix, readable_on, shade

TEMPLATE_VERSION = "2"

TEMPLATES: dict[str, callable] = {}

TEMPLATE_INFO = {
    "tile_face": "Mahjong / match tile with plate, inset face and abstract glyph",
    "sort_ball": "Glossy sphere for colour-sort puzzles",
    "sort_tube": "Glass tube or bottle with fill level and liquid",
    "sort_screw": "Hex nut or bolt for screw-sort puzzles",
    "block": "Numbered or dotted block for merge / blast puzzles",
    "arrow": "Chevron or solid arrow for escape puzzles",
    "slot": "Dashed board slot or socket",
    "card_face": "Playing-card face with rank and suit",
    "card_back": "Playing-card back with pattern",
    "ui_button": "Button with normal / pressed / disabled states",
    "ui_panel": "Panel with optional header band",
    "ui_progress": "Progress track with fill ratio",
    "ui_hand": "Tap gesture hint with ripple rings",
    "crate": "Isometric crate for 2.5D scenes",
    "cart": "Side-view cart for parking / escape puzzles",
}


def template(name: str):
    def register(fn):
        TEMPLATES[name] = fn
        return fn
    return register


def _k(w: float, h: float) -> float:
    return min(w, h) / 200.0


def _corner(tok: dict, w: float, h: float) -> float:
    return max(1.0, float(tok["corner"]) * _k(w, h))


def _stroke(tok: dict, w: float, h: float) -> float:
    return max(0.0, float(tok["stroke"]) * _k(w, h))


def _color(p: dict, pal: dict, key: str, default: str) -> str:
    value = p.get(key)
    return value if isinstance(value, str) and value.startswith("#") else pal[default]


def _state_fill(color: str, state: str, pal: dict) -> str:
    if state == "disabled":
        return mix(color, pal["bg"], 0.5)
    if state == "pressed":
        return shade(color, -0.08)
    if state == "hover":
        return shade(color, 0.05)
    return color


def _press(state: str, k: float) -> float:
    return 2.4 * k if state == "pressed" else 0.0


def _outline(pal: dict, tok: dict, w: float, h: float) -> tuple[str | None, float]:
    sw = _stroke(tok, w, h)
    if sw <= 0:
        return None, 0.0
    return pal["outline"], sw


# ---------------------------------------------------------------- glyphs

def _glyph(kind: str, color: str, secondary: str, stroke: float) -> str:
    """Abstract glyphs drawn in a 100x100 box."""
    out = []
    if kind == "dot":
        for cx, cy in ((30, 26), (70, 26), (50, 50), (30, 74), (70, 74)):
            out.append(S.circle(cx, cy, 10, fill=color))
    elif kind == "bamboo":
        for x in (22, 50, 78):
            out.append(S.rect(x - 6.5, 14, 13, 72, 6.5, fill=color))
            out.append(S.rect(x - 8, 38, 16, 3.2, 1.6, fill=secondary, opacity=0.55))
            out.append(S.rect(x - 8, 60, 16, 3.2, 1.6, fill=secondary, opacity=0.55))
    elif kind == "flower":
        for i in range(6):
            a = math.radians(i * 60 - 90)
            out.append(S.circle(50 + 26 * math.cos(a), 50 + 26 * math.sin(a), 15, fill=color, opacity=0.92))
        out.append(S.circle(50, 50, 13, fill=secondary))
    elif kind == "wave":
        for i, y in enumerate((30, 50, 70)):
            d = f"M 12 {y} Q 27 {y - 15} 42 {y} T 72 {y} T 88 {y}"
            out.append(S.path(d, stroke=color, sw=max(3.0, stroke * 0.9), opacity=1.0 - i * 0.12))
    elif kind == "coin":
        out.append(S.circle(50, 50, 35, fill="none", stroke=color, sw=max(4.0, stroke)))
        out.append(S.rect(37, 37, 26, 26, 5, fill=secondary))
    elif kind == "star":
        pts = []
        for i in range(10):
            a = math.radians(i * 36 - 90)
            r = 40 if i % 2 == 0 else 17
            pts.append((50 + r * math.cos(a), 52 + r * math.sin(a)))
        out.append(S.polygon(pts, fill=color, stroke=secondary, sw=1.5))
    elif kind == "heart":
        out.append(S.path(
            "M50 86 C24 68 10 50 10 34 C10 20 21 10 34 10 C42 10 47 14 50 19 "
            "C53 14 58 10 66 10 C79 10 90 20 90 34 C90 50 76 68 50 86 Z",
            fill=color,
        ))
    else:
        raise ArtError("glyph_unknown", f"Unknown glyph: {kind}")
    return "".join(out)


SUITS = {
    "heart": "M50 86 C24 68 10 50 10 34 C10 20 21 10 34 10 C42 10 47 14 50 19 "
             "C53 14 58 10 66 10 C79 10 90 20 90 34 C90 50 76 68 50 86 Z",
    "diamond": "M50 5 L93 50 L50 95 L7 50 Z",
    "spade": "M50 8 C50 8 88 40 88 60 C88 74 78 84 66 84 C58 84 52 80 50 76 "
             "C48 80 42 84 34 84 C22 84 12 74 12 60 C12 40 50 8 50 8 Z",
    "club": "",
}


def _suit(kind: str, color: str, size: float, cx: float, cy: float) -> str:
    if kind == "club":
        body = (
            S.circle(50, 30, 19, fill=color)
            + S.circle(31, 56, 19, fill=color)
            + S.circle(69, 56, 19, fill=color)
            + S.path("M50 66 L63 96 H37 Z", fill=color)
        )
        content = body
    elif kind in SUITS:
        content = S.path(SUITS[kind], fill=color)
        if kind == "spade":
            content += S.path("M50 74 L63 96 H37 Z", fill=color)
    else:
        raise ArtError("suit_unknown", f"Unknown suit: {kind}")
    scale = size / 100.0
    return S.group(content, transform=f"translate({S.num(cx - size / 2)},{S.num(cy - size / 2)}) scale({S.num(scale)})")


# ---------------------------------------------------------------- tile

@template("tile_face")
def tile_face(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    stroke, sw = _outline(pal, tok, w, h)
    face = _state_fill(_color(p, pal, "color", "surface"), state, pal)
    press = _press(state, k)

    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * (0.4 if state == "pressed" else 0.85),
                      tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k + press)
    plate_grad = S.linear(doc, S.gradient_stops(face, tok["gradient"]))
    edge = shade(face, -0.18)

    parts = []
    parts.append(S.rect(0, press, w, h - press, corner, fill=f"url(#{plate_grad})",
                        stroke=stroke, sw=sw, filter_id=shadow))

    margin = min(w, h) * 0.085
    inner = S.rect(margin, margin + press, w - margin * 2, h - margin * 2, corner * 0.72,
                   fill=shade(face, 0.11 if state != "disabled" else 0.04),
                   stroke=alpha(pal["ink"], 0.16), sw=max(1.0, 1.4 * k))
    parts.append(inner)

    glyph_area = min(w, h) * 0.62
    gx = (w - glyph_area) / 2
    gy = (h - glyph_area) / 2 + press + k * 2
    glyph_color = _color(p, pal, "glyph_color", "warm")
    glyph = _glyph(str(p.get("glyph", "dot")), glyph_color, shade(glyph_color, -0.35),
                   tok["glyph_stroke"] * k * 0.6)
    parts.append(S.group(glyph, transform=f"translate({S.num(gx)},{S.num(gy)}) scale({S.num(glyph_area / 100)})"))

    # top gloss
    gloss = S.linear(doc, [(0.0, pal["highlight"], 0.34), (1.0, pal["highlight"], 0.0)])
    clip = S.clip_rect(doc, w, h, corner)
    parts.append(S.group(
        S.rect(0, press, w, h * 0.46, corner, fill=f"url(#{gloss})"),
        clip=clip, opacity=0.9 if state != "disabled" else 0.4,
    ))
    return "".join(parts)


# ---------------------------------------------------------------- sort props

@template("sort_ball")
def sort_ball(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    color = _state_fill(_color(p, pal, "color", "accent"), state, pal)
    r = min(w, h) * float(p.get("radius", 0.44))
    cx, cy = w / 2, h / 2
    grad = S.radial(doc, [
        (0.0, shade(color, 0.55), 1.0),
        (0.42, color, 1.0),
        (1.0, shade(color, -0.38), 1.0),
    ], 0.38, 0.32, 0.72, 0.32, 0.26)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.5, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k * 0.7)
    parts = [S.circle(cx, cy, r, fill=f"url(#{grad})", filter_id=shadow)]
    parts.append(S.circle(cx, cy, r * 0.97, fill="none", stroke=shade(color, -0.3), sw=max(1.0, r * 0.045), opacity=0.45))
    parts.append(S.ellipse(cx - r * 0.3, cy - r * 0.36, r * 0.31, r * 0.2, fill=pal["highlight"], opacity=0.62,
                           extra=f'transform="rotate(-28 {S.num(cx - r * 0.3)} {S.num(cy - r * 0.36)})"'))
    parts.append(S.path(
        f"M {S.num(cx - r * 0.48)} {S.num(cy + r * 0.56)} A {S.num(r * 0.62)} {S.num(r * 0.62)} 0 0 0 {S.num(cx + r * 0.48)} {S.num(cy + r * 0.56)}",
        stroke=pal["highlight"], sw=max(1.0, r * 0.05), opacity=0.16,
    ))
    return "".join(parts)


@template("sort_tube")
def sort_tube(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    shape = str(p.get("shape", "tube"))
    liquid = _state_fill(_color(p, pal, "liquid", "accent_2"), state, pal)
    level = max(0.0, min(1.0, float(p.get("fill", 0.55))))
    # Near-white glass: a saturated preset surface would read as a second liquid.
    glass = mix(pal["highlight"], pal["bg"], 0.18)
    stroke = alpha(pal["ink"], 0.35)
    sw = max(1.0, 2.0 * k)
    body_x, body_w = w * 0.18, w * 0.64

    if shape == "bottle":
        body_y, body_h = h * 0.28, h * 0.64
        neck_w = w * 0.26
        neck_x = (w - neck_w) / 2
        cap = S.rect(neck_x - w * 0.03, h * 0.05, neck_w + w * 0.06, h * 0.1, h * 0.045,
                     fill=shade(liquid, -0.05), stroke=stroke, sw=sw)
        neck = S.rect(neck_x, h * 0.13, neck_w, h * 0.18, w * 0.03, fill=glass, stroke=stroke, sw=sw)
        body = S.rect(body_x, body_y, body_w, body_h, min(body_w, body_h) * 0.22, fill=glass, stroke=stroke, sw=sw)
        body_d = (f"M {S.num(body_x + min(body_w, body_h) * 0.22)} {S.num(body_y)} "
                  f"H {S.num(body_x + body_w - min(body_w, body_h) * 0.22)} "
                  f"Q {S.num(body_x + body_w)} {S.num(body_y)} {S.num(body_x + body_w)} {S.num(body_y + min(body_w, body_h) * 0.22)} "
                  f"V {S.num(body_y + body_h - min(body_w, body_h) * 0.22)} "
                  f"Q {S.num(body_x + body_w)} {S.num(body_y + body_h)} {S.num(body_x + body_w - min(body_w, body_h) * 0.22)} {S.num(body_y + body_h)} "
                  f"H {S.num(body_x + min(body_w, body_h) * 0.22)} "
                  f"Q {S.num(body_x)} {S.num(body_y + body_h)} {S.num(body_x)} {S.num(body_y + body_h - min(body_w, body_h) * 0.22)} "
                  f"V {S.num(body_y + min(body_w, body_h) * 0.22)} "
                  f"Q {S.num(body_x)} {S.num(body_y)} {S.num(body_x + min(body_w, body_h) * 0.22)} {S.num(body_y)} Z")
        parts = [cap, neck, body]
    else:
        body_y, body_h = h * 0.12, h * 0.8
        body = S.rect(body_x, body_y, body_w, body_h, w * 0.3, fill=glass, stroke=stroke, sw=sw)
        body_d = (f"M {S.num(body_x + w * 0.3)} {S.num(body_y)} "
                  f"H {S.num(body_x + body_w - w * 0.3)} "
                  f"Q {S.num(body_x + body_w)} {S.num(body_y)} {S.num(body_x + body_w)} {S.num(body_y + w * 0.3)} "
                  f"V {S.num(body_y + body_h - w * 0.3)} "
                  f"Q {S.num(body_x + body_w)} {S.num(body_y + body_h)} {S.num(body_x + body_w - w * 0.3)} {S.num(body_y + body_h)} "
                  f"H {S.num(body_x + w * 0.3)} "
                  f"Q {S.num(body_x)} {S.num(body_y + body_h)} {S.num(body_x)} {S.num(body_y + body_h - w * 0.3)} "
                  f"V {S.num(body_y + w * 0.3)} "
                  f"Q {S.num(body_x)} {S.num(body_y)} {S.num(body_x + w * 0.3)} {S.num(body_y)} Z")
        parts = [body]

    clip = S.clip_path(doc, body_d)
    top = body_y + body_h * (1.0 - level)
    if level > 0.0:
        liquid_grad = S.linear(doc, [
            (0.0, shade(liquid, 0.18), 1.0),
            (1.0, shade(liquid, -0.22), 1.0),
        ])
        parts.append(S.group(
            S.rect(body_x, top, body_w, max(0.0, body_y + body_h - top), 0,
                   fill=f"url(#{S.esc(liquid_grad)})")
            + S.ellipse(body_x + body_w / 2, top, body_w / 2, max(1.5, body_w * 0.07),
                        fill=shade(liquid, 0.3), opacity=0.85),
            clip=S.esc(clip),
        ))
    # glass highlights
    parts.append(S.group(
        S.rect(body_x + body_w * 0.14, body_y + body_h * 0.1, body_w * 0.09, body_h * 0.7,
               body_w * 0.05, fill=pal["highlight"], opacity=0.5)
        + S.circle(body_x + body_w * 0.2, body_y + body_h * 0.86, body_w * 0.035,
                   fill=pal["highlight"], opacity=0.35),
        clip=clip,
    ))
    if shape != "bottle":
        rim = S.ellipse(w / 2, body_y, body_w / 2, w * 0.055, fill=glass,
                        extra=f'stroke="{stroke}" stroke-width="{S.num(sw)}"')
        parts.append(rim)
    return "".join(parts)


@template("sort_screw")
def sort_screw(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    kind = str(p.get("type", "nut"))
    color = _state_fill(_color(p, pal, "color", "surface_2"), state, pal)
    grad = S.linear(doc, S.gradient_stops(color, tok["gradient"] * 1.4), 0, 0, 1, 1)
    stroke = alpha(pal["ink"], 0.55) if tok["stroke"] else alpha(pal["ink"], 0.2)
    sw = max(1.0, 2.2 * k)
    cx, cy = w / 2, h / 2
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.6, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k)

    if kind == "bolt":
        head_r = min(w, h) * 0.3
        shaft_w = head_r * 1.15
        shaft_top = cy - head_r * 0.1
        shaft_h = h * 0.42
        parts = [
            S.rect(cx - shaft_w / 2, shaft_top, shaft_w, shaft_h, shaft_w * 0.12,
                   fill=f"url(#{grad})", stroke=stroke, sw=sw, filter_id=shadow),
        ]
        for i in range(4):
            y = shaft_top + shaft_h * (0.25 + i * 0.18)
            parts.append(S.path(f"M {S.num(cx - shaft_w / 2)} {S.num(y)} L {S.num(cx + shaft_w / 2)} {S.num(y - shaft_w * 0.1)}",
                                stroke=alpha(pal["ink"], 0.28), sw=max(1.0, 1.6 * k)))
        pts = _hexagon(cx, cy - head_r * 0.55, head_r)
        parts.append(S.polygon(pts, fill=f"url(#{grad})", stroke=stroke, sw=sw))
        parts.append(S.circle(cx, cy - head_r * 0.55, head_r * 0.34, fill=shade(color, -0.3), stroke=stroke, sw=sw))
        head_clip = S.clip_path(doc, _hex_path(cx, cy - head_r * 0.55, head_r * 0.97))
        parts.append(S.group(
            S.path(f"M {S.num(cx - head_r * 0.52)} {S.num(cy - head_r * 0.95)} "
                   f"L {S.num(cx - head_r * 0.18)} {S.num(cy - head_r * 1.42)}",
                   stroke=pal["highlight"], sw=max(1.0, 3.4 * k), opacity=0.5),
            clip=head_clip,
        ))
        return "".join(parts)

    r = min(w, h) * 0.42
    pts = _hexagon(cx, cy, r)
    parts = [S.polygon(pts, fill=f"url(#{grad})", stroke=stroke, sw=sw, opacity=1.0)]
    parts.append(S.circle(cx, cy, r * 0.46, fill=shade(color, -0.32), stroke=stroke, sw=sw))
    parts.append(S.circle(cx, cy, r * 0.46, fill="none", stroke=pal["highlight"], sw=max(1.0, 2.0 * k), opacity=0.25))
    clip = S.clip_path(doc, _hex_path(cx, cy, r * 0.97))
    parts.append(S.group(
        S.path(
            f"M {S.num(cx - r * 0.66)} {S.num(cy - r * 0.62)} L {S.num(cx - r * 0.18)} {S.num(cy - r * 1.05)}",
            stroke=pal["highlight"], sw=max(1.0, 4.0 * k), opacity=0.45,
        ),
        clip=clip,
    ))
    return "".join(parts)


def _hex_path(cx: float, cy: float, r: float) -> str:
    pts = _hexagon(cx, cy, r)
    return "M " + " L ".join(f"{S.num(x)} {S.num(y)}" for x, y in pts) + " Z"


def _hexagon(cx: float, cy: float, r: float) -> list[tuple[float, float]]:
    return [(cx + r * math.cos(math.radians(60 * i - 30)),
             cy + r * math.sin(math.radians(60 * i - 30))) for i in range(6)]


# ---------------------------------------------------------------- blocks

@template("block")
def block(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    stroke, sw = _outline(pal, tok, w, h)
    color = _state_fill(_color(p, pal, "color", "accent"), state, pal)
    press = _press(state, k)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.7, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k)
    grad = S.linear(doc, S.gradient_stops(color, tok["gradient"] * 1.3))
    parts = [S.rect(0, press, w, h - press, corner, fill=f"url(#{grad})", stroke=stroke, sw=sw, filter_id=shadow)]
    # inner bevel
    inset = max(2.0, w * 0.05)
    parts.append(S.rect(inset, inset + press, w - inset * 2, h - inset * 2, corner * 0.8,
                        fill="none", stroke=pal["highlight"], sw=max(1.0, 2.0 * k), opacity=0.28))
    label = p.get("label")
    ink = readable_on(color)
    if label is None and p.get("value") is not None:
        label = str(p["value"])
    if label is not None and str(label) != "":
        size = min(w, h) * float(p.get("font_scale", 0.42))
        parts.append(S.text(w / 2, h / 2 + press + size * 0.35, str(label), size, ink,
                            weight=str(p.get("weight", "700"))))
    else:
        pips = max(1, min(9, int(p.get("pips", 1))))
        r = min(w, h) * 0.07
        cols = 3 if pips > 1 else 1
        rows = math.ceil(pips / cols)
        gap = r * 2.6
        start_x = w / 2 - (cols - 1) * gap / 2
        start_y = h / 2 - (rows - 1) * gap / 2 + press
        for i in range(pips):
            cx = start_x + (i % cols) * gap
            cy = start_y + (i // cols) * gap
            parts.append(S.circle(cx, cy, r, fill=ink, opacity=0.9))
    return "".join(parts)


@template("arrow")
def arrow(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    color = _state_fill(_color(p, pal, "color", "accent_2"), state, pal)
    direction = str(p.get("direction", "up"))
    # The base chevron points right. Rotate around the canvas centre after
    # uniformly fitting its 100x100 design box to the asset's logical size.
    angle = {"right": 0, "down": 90, "left": 180, "up": 270}.get(direction)
    if angle is None:
        raise ArtError("direction_invalid", f"Unknown arrow direction: {direction}")
    style = str(p.get("style", "chevron"))
    stroke, sw = _outline(pal, tok, w, h)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.5, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k * 0.6)
    box = min(w, h)
    ox, oy = (w - box) / 2, (h - box) / 2
    if style == "solid":
        body = S.path("M 18 40 H 58 V 18 L 92 50 L 58 82 V 60 H 18 Z",
                      fill=color, stroke=stroke, sw=sw)
    else:
        body = S.path("M 28 16 L 58 50 L 28 84", stroke=color, sw=max(6.0, box * 0.17))
        body = S.group(body, extra='stroke-linecap="round" stroke-linejoin="round"')
        if stroke:
            body = S.path("M 28 16 L 58 50 L 28 84", stroke=stroke, sw=max(6.0, box * 0.17) + sw)
            body += S.path("M 28 16 L 58 50 L 28 84", stroke=color, sw=max(6.0, box * 0.17))
    fitted = S.group(body, transform=f"translate({S.num(ox)},{S.num(oy)}) scale({S.num(box / 100)})")
    content = S.group(fitted, transform=f"rotate({angle} {S.num(w / 2)} {S.num(h / 2)})",
                      extra=f'filter="url(#{S.esc(shadow)})"')
    return content


@template("slot")
def slot(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    filled = bool(p.get("filled", False))
    color = _color(p, pal, "color", "surface_2")
    if filled:
        return S.rect(0, 0, w, h, corner, fill=color, stroke=alpha(pal["ink"], 0.25), sw=max(1.0, 2 * k))
    return S.rect(
        max(1.0, 2 * k), max(1.0, 2 * k), w - max(2.0, 4 * k), h - max(2.0, 4 * k), corner,
        fill=alpha(pal["surface"], 0.55),
        stroke=alpha(pal["ink_soft"], 0.72), sw=max(1.5, 2.4 * k),
        extra=f'stroke-dasharray="{S.num(max(4.0, 9 * k))} {S.num(max(3.0, 7 * k))}"',
    )


# ---------------------------------------------------------------- cards

@template("card_face")
def card_face(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    rank = str(p.get("rank", "A"))
    suit = str(p.get("suit", "spade"))
    face = p.get("face") if isinstance(p.get("face"), str) else "#FFFFFF"
    if suit in ("heart", "diamond"):
        color = _color(p, pal, "suit_color", "danger")
    else:
        color = _color(p, pal, "suit_color", "ink")
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.5, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k * 0.6)
    parts = [S.rect(0, 0, w, h, corner, fill=face, stroke=alpha(pal["outline"], 0.85),
                    sw=max(1.0, 1.8 * k), filter_id=shadow)]
    parts.append(S.rect(w * 0.045, h * 0.03, w * 0.91, h * 0.94, corner * 0.8,
                        fill="none", stroke=alpha(pal["ink"], 0.16), sw=max(1.0, 1.2 * k)))
    size = min(w, h) * 0.2
    parts.append(S.text(w * 0.13, h * 0.17, rank, size, color, anchor="middle"))
    parts.append(_suit(suit, color, min(w, h) * 0.1, w * 0.13, h * 0.27))
    parts.append(_suit(suit, color, min(w, h) * 0.5, w / 2, h * 0.56))
    mirrored = S.group(
        S.text(w * 0.13, h * 0.17, rank, size, color, anchor="middle")
        + _suit(suit, color, min(w, h) * 0.1, w * 0.13, h * 0.27),
        transform=f"translate({S.num(w)},{S.num(h)}) rotate(180)",
    )
    parts.append(mirrored)
    return "".join(parts)


@template("card_back")
def card_back(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    base = _state_fill(_color(p, pal, "color", "accent"), state, pal)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.5, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k * 0.6)
    pid = doc.uid("pat")
    doc.add(
        f'<pattern id="{S.esc(pid)}" width="26" height="26" patternUnits="userSpaceOnUse" '
        f'patternTransform="rotate(45)">'
        f'<rect width="26" height="26" fill="{S.esc(base)}"/>'
        f'<path d="M 13 3 L 23 13 L 13 23 L 3 13 Z" fill="{S.esc(alpha(pal["highlight"], 0.16))}"/>'
        f"</pattern>"
    )
    parts = [S.rect(0, 0, w, h, corner, fill=f"url(#{S.esc(pid)})", stroke=alpha(pal["outline"], 0.85),
                    sw=max(1.0, 1.8 * k), filter_id=shadow)]
    parts.append(S.rect(w * 0.07, h * 0.05, w * 0.86, h * 0.9, corner * 0.7,
                        fill="none", stroke=alpha(pal["highlight"], 0.55), sw=max(1.0, 2.0 * k)))
    parts.append(S.circle(w / 2, h / 2, min(w, h) * 0.17, fill=alpha(pal["highlight"], 0.18),
                          stroke=alpha(pal["highlight"], 0.5), sw=max(1.0, 1.6 * k)))
    parts.append(S.text(w / 2, h / 2 + min(w, h) * 0.055, str(p.get("label", "★")),
                        min(w, h) * 0.16, alpha(pal["highlight"], 0.85)))
    return "".join(parts)


# ---------------------------------------------------------------- UI

@template("ui_button")
def ui_button(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = min(_corner(tok, w, h), h * 0.32)
    stroke, sw = _outline(pal, tok, w, h)
    color = _state_fill(_color(p, pal, "color", "accent"), state, pal)
    lip = h * float(p.get("lip", 0.14))
    if state == "pressed":
        face_y = lip * 0.6
        face_h = h - lip * 0.9
    else:
        face_y = 0.0
        face_h = h - lip
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.6, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k * 0.5)
    grad = S.linear(doc, S.gradient_stops(color, tok["gradient"] * 1.2))
    parts = [S.rect(0, 0, w, h, corner, fill=shade(color, -0.34),
                    stroke=stroke, sw=sw, filter_id=shadow)]
    parts.append(S.rect(0, face_y, w, face_h, corner, fill=f"url(#{grad})"))
    parts.append(S.rect(w * 0.05, face_y + face_h * 0.1, w * 0.9, face_h * 0.3, corner * 0.6,
                        fill=pal["highlight"], opacity=0.18))
    label = str(p.get("label") or "")
    if label:
        size = min(h * 0.4, w * 0.9 / max(3.2, len(label) * 0.62))
        parts.append(S.text(w / 2, face_y + face_h * 0.63, label, size,
                            readable_on(color), weight="700", opacity=1.0 if state != "disabled" else 0.7))
    return "".join(parts)


@template("ui_panel")
def ui_panel(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    corner = _corner(tok, w, h)
    stroke, sw = _outline(pal, tok, w, h)
    color = _state_fill(_color(p, pal, "color", "surface"), state, pal)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.7, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k)
    parts = [S.rect(0, 0, w, h, corner, fill=color, stroke=stroke, sw=sw, filter_id=shadow)]
    header = p.get("title")
    if header:
        head_h = h * float(p.get("header", 0.22))
        clip = S.clip_rect(doc, w, h, corner)
        parts.append(S.group(S.rect(0, 0, w, head_h, 0, fill=pal["accent"]), clip=clip))
        parts.append(S.text(w / 2, head_h * 0.68, str(header), min(head_h * 0.55, w * 0.1),
                            readable_on(pal["accent"])))
    parts.append(S.rect(w * 0.05, h * 0.05, w * 0.9, h * 0.9, corner * 0.7,
                        fill="none", stroke=alpha(pal["ink"], 0.1), sw=max(1.0, 1.2 * k)))
    if stroke:
        parts.append(S.rect(0, 0, w, h, corner, fill="none", stroke=stroke, sw=sw))
    return "".join(parts)


@template("ui_progress")
def ui_progress(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    value = max(0.0, min(1.0, float(p.get("value", 0.5))))
    radius = h / 2
    track = _color(p, pal, "track", "surface_2")
    fill = _state_fill(_color(p, pal, "color", "success"), state, pal)
    parts = [S.rect(0, 0, w, h, radius, fill=track, stroke=alpha(pal["ink"], 0.18), sw=max(1.0, 1.4 * k))]
    inner_w = max(0.0, (w - 4 * k) * value)
    if inner_w > 0:
        pill_w = min(inner_w, w - 4 * k)
        grad = S.linear(doc, [(0.0, shade(fill, 0.22), 1.0), (1.0, shade(fill, -0.12), 1.0)], 0, 0, 1, 0)
        parts.append(S.rect(2 * k, 2 * k, pill_w, h - 4 * k, (h - 4 * k) / 2,
                            fill=f"url(#{S.esc(grad)})"))
        gloss_w = max(0.0, pill_w - 12 * k)
        if gloss_w > 0:
            parts.append(S.rect(6 * k, 5 * k, gloss_w, (h - 4 * k) * 0.26,
                                (h - 4 * k) * 0.13, fill=pal["highlight"], opacity=0.22))
    return "".join(parts)


@template("ui_hand")
def ui_hand(doc, w, h, p, pal, tok, state):
    size = min(w, h) * 0.72
    ox = (w - size) / 2
    oy = (h - size) / 2
    color = _color(p, pal, "color", "surface")
    stroke = alpha(pal["ink"], 0.45)
    body = (
        S.rect(34, 44, 38, 44, 13, fill=color, stroke=stroke, sw=2.5)
        + S.rect(33, 22, 10, 34, 5, fill=color, stroke=stroke, sw=2.5)
        + S.rect(45, 14, 10, 40, 5, fill=color, stroke=stroke, sw=2.5)
        + S.rect(57, 18, 10, 36, 5, fill=color, stroke=stroke, sw=2.5)
        + S.rect(68, 28, 10, 28, 5, fill=color, stroke=stroke, sw=2.5)
        + S.path("M 34 62 Q 18 56 15 48 Q 13 41 20 40 Q 25 39 30 46 L 34 52 Z",
                 fill=color, stroke=stroke, sw=2.5)
    )
    rings = (
        S.path("M 18 8 A 24 24 0 0 0 18 40", stroke=pal["accent"], sw=4, opacity=0.35)
        + S.path("M 8 4 A 34 34 0 0 0 8 52", stroke=pal["accent"], sw=4, opacity=0.18)
    )
    return S.group(rings + body, transform=f"translate({S.num(ox)},{S.num(oy)}) scale({S.num(size / 100)})")


# ---------------------------------------------------------------- 2.5D props

@template("crate")
def crate(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    base = _state_fill(_color(p, pal, "color", "warm"), state, pal)
    stroke, sw = _outline(pal, tok, w, h)
    top = shade(base, 0.18)
    left = shade(base, -0.04)
    right = shade(base, -0.24)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.6, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k)
    parts = []
    parts.append(S.polygon([(w / 2, 0), (w * 0.96, h * 0.2), (w / 2, h * 0.4), (w * 0.04, h * 0.2)],
                           fill=top, stroke=stroke, sw=sw))
    parts.append(S.polygon([(w * 0.04, h * 0.2), (w / 2, h * 0.4), (w / 2, h), (w * 0.04, h * 0.8)],
                           fill=left, stroke=stroke, sw=sw))
    parts.append(S.polygon([(w * 0.96, h * 0.2), (w / 2, h * 0.4), (w / 2, h), (w * 0.96, h * 0.8)],
                           fill=right, stroke=stroke, sw=sw))
    # slats
    for frac in (0.35, 0.55, 0.75):
        y1 = h * (0.2 + 0.2 * frac)
        y2 = h * (0.4 + 0.2 * frac)
        parts.append(S.path(f"M {S.num(w * 0.06)} {S.num(y1)} L {S.num(w * 0.46)} {S.num(y2)}",
                            stroke=alpha(pal["ink"], 0.24), sw=max(1.0, 2.0 * k)))
        parts.append(S.path(f"M {S.num(w * 0.54)} {S.num(y2)} L {S.num(w * 0.94)} {S.num(y1)}",
                            stroke=alpha(pal["ink"], 0.24), sw=max(1.0, 2.0 * k)))
    parts.append(S.path(f"M {S.num(w * 0.5)} 0 V {S.num(h)}", stroke=alpha(pal["ink"], 0.18),
                        sw=max(1.0, 1.6 * k), opacity=0.6))
    return S.group("".join(parts), extra=f'filter="url(#{shadow})"')


@template("cart")
def cart(doc, w, h, p, pal, tok, state):
    k = _k(w, h)
    color = _state_fill(_color(p, pal, "color", "accent_2"), state, pal)
    stroke, sw = _outline(pal, tok, w, h)
    shadow = S.shadow(doc, pal["shadow"], tok["shadow_opacity"] * 0.6, tok["shadow_blur"] * k, 0, tok["shadow_dy"] * k)
    body = (
        S.path(
            f"M {S.num(w * 0.12)} {S.num(h * 0.62)} "
            f"L {S.num(w * 0.16)} {S.num(h * 0.4)} "
            f"Q {S.num(w * 0.18)} {S.num(h * 0.34)} {S.num(w * 0.26)} {S.num(h * 0.34)} "
            f"L {S.num(w * 0.46)} {S.num(h * 0.2)} "
            f"Q {S.num(w * 0.5)} {S.num(h * 0.17)} {S.num(w * 0.56)} {S.num(h * 0.2)} "
            f"L {S.num(w * 0.74)} {S.num(h * 0.34)} "
            f"L {S.num(w * 0.86)} {S.num(h * 0.34)} "
            f"Q {S.num(w * 0.9)} {S.num(h * 0.36)} {S.num(w * 0.9)} {S.num(h * 0.44)} "
            f"L {S.num(w * 0.88)} {S.num(h * 0.62)} Z",
            fill=color, stroke=stroke, sw=sw,
        )
        + S.path(
            f"M {S.num(w * 0.3)} {S.num(h * 0.34)} L {S.num(w * 0.46)} {S.num(h * 0.24)} "
            f"L {S.num(w * 0.56)} {S.num(h * 0.24)} L {S.num(w * 0.56)} {S.num(h * 0.34)} Z",
            fill=shade(color, 0.45), stroke=stroke, sw=max(0.0, sw * 0.6),
        )
    )
    wheels = ""
    for cx in (w * 0.28, w * 0.73):
        wheels += S.circle(cx, h * 0.64, min(w, h) * 0.13, fill=pal["ink"], stroke=stroke, sw=sw)
        wheels += S.circle(cx, h * 0.64, min(w, h) * 0.055, fill=pal["surface_2"])
    return S.group(body + wheels, extra=f'filter="url(#{shadow})"')

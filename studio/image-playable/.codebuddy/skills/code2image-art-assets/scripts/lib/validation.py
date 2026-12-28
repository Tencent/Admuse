"""Template parameter validation for code-rendered assets.

The request schema can only say `params` is an object. This module owns the
per-template contract so bad values fail before SVG construction instead of
turning into a TypeError, invalid SVG or unsafe attribute.
"""
from __future__ import annotations

import math
import re

from .common import ArtError
from .templates import TEMPLATES

COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")
RANK_RE = re.compile(r"^[A-Za-z0-9]{1,3}$")
WEIGHT_RE = re.compile(r"^[0-9]{3}$")
SAFE_TEXT_RE = re.compile(r"^[^\x00-\x1f<>\"'\\]+$", re.UNICODE)


def _num(low: float, high: float) -> dict:
    return {"type": "number", "min": low, "max": high}


def _int(low: int, high: int) -> dict:
    return {"type": "int", "min": low, "max": high}


def _text(max_len: int, pattern: re.Pattern | None = None, allow_empty: bool = False) -> dict:
    return {"type": "text", "max_len": max_len, "pattern": pattern, "allow_empty": allow_empty}


def _enum(*values) -> dict:
    return {"type": "enum", "values": tuple(values)}


_COLOR = {"type": "color"}
_BOOL = {"type": "bool"}

PARAM_RULES: dict[str, dict[str, dict]] = {
    "tile_face": {
        "glyph": _enum("dot", "bamboo", "flower", "wave", "coin", "star", "heart"),
        "glyph_color": _COLOR,
        "color": _COLOR,
    },
    "sort_ball": {
        "color": _COLOR,
        "radius": _num(0.05, 0.5),
    },
    "sort_tube": {
        "shape": _enum("tube", "bottle"),
        "fill": _num(0.0, 1.0),
        "liquid": _COLOR,
    },
    "sort_screw": {
        "type": _enum("nut", "bolt"),
        "color": _COLOR,
    },
    "block": {
        "value": _int(0, 999999),
        "label": _text(16),
        "pips": _int(1, 9),
        "color": _COLOR,
        "font_scale": _num(0.1, 1.0),
        "weight": _text(3, WEIGHT_RE),
    },
    "arrow": {
        "direction": _enum("up", "right", "down", "left"),
        "style": _enum("chevron", "solid"),
        "color": _COLOR,
    },
    "slot": {
        "filled": _BOOL,
        "color": _COLOR,
    },
    "card_face": {
        "rank": _text(3, RANK_RE),
        "suit": _enum("heart", "diamond", "spade", "club"),
        "face": _COLOR,
        "suit_color": _COLOR,
    },
    "card_back": {
        "label": _text(16),
        "color": _COLOR,
    },
    "ui_button": {
        "label": _text(32, allow_empty=True),
        "color": _COLOR,
        "lip": _num(0.0, 0.3),
    },
    "ui_panel": {
        "title": _text(64),
        "header": _num(0.0, 0.6),
        "color": _COLOR,
    },
    "ui_progress": {
        "value": _num(0.0, 1.0),
        "color": _COLOR,
        "track": _COLOR,
    },
    "ui_hand": {
        "color": _COLOR,
    },
    "crate": {
        "color": _COLOR,
    },
    "cart": {
        "color": _COLOR,
    },
}


def validate_template_params(template: str, params: dict, where: str) -> None:
    """Validate one expanded asset's merged params against its template."""
    if template not in TEMPLATES:
        raise ArtError(
            "template_unknown",
            f"{where}: unknown template '{template}'. Available: {', '.join(sorted(TEMPLATES))}",
        )
    if not isinstance(params, dict):
        raise ArtError("param_invalid", f"{where}: params must be an object")
    rules = PARAM_RULES.get(template)
    if rules is None:
        raise ArtError("param_invalid", f"{where}: no parameter contract for '{template}'")
    for name, value in params.items():
        if name not in rules:
            raise ArtError(
                "param_invalid",
                f"{where}: unknown param '{name}'. Allowed: {', '.join(sorted(rules))}",
            )
        _validate_value(rules[name], value, f"{where}.params.{name}")


def _validate_value(rule: dict, value, where: str) -> None:
    kind = rule["type"]
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ArtError("param_invalid", f"{where}: expected a number")
        number = float(value)
        if not math.isfinite(number) or not (rule["min"] <= number <= rule["max"]):
            raise ArtError(
                "param_invalid",
                f"{where}: must be finite and within [{rule['min']}, {rule['max']}]",
            )
        return
    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ArtError("param_invalid", f"{where}: expected an integer")
        if not (rule["min"] <= value <= rule["max"]):
            raise ArtError(
                "param_invalid",
                f"{where}: must be within [{rule['min']}, {rule['max']}]",
            )
        return
    if kind == "color":
        if not isinstance(value, str) or not COLOR_RE.match(value):
            raise ArtError("param_invalid", f"{where}: expected #RRGGBB")
        return
    if kind == "bool":
        if not isinstance(value, bool):
            raise ArtError("param_invalid", f"{where}: expected a boolean")
        return
    if kind == "enum":
        if value not in rule["values"]:
            raise ArtError(
                "param_invalid",
                f"{where}: expected one of {', '.join(rule['values'])}",
            )
        return
    if kind == "text":
        if not isinstance(value, str):
            raise ArtError("param_invalid", f"{where}: expected a string")
        if not value:
            # An empty label is meaningful: it renders a plain plate with no
            # text, which is what icon buttons need.
            if rule.get("allow_empty"):
                return
            raise ArtError("param_invalid", f"{where}: expected a non-empty string")
        if len(value) > rule["max_len"]:
            raise ArtError("param_invalid", f"{where}: exceeds {rule['max_len']} characters")
        if not SAFE_TEXT_RE.match(value):
            raise ArtError("param_invalid", f"{where}: contains unsafe characters")
        pattern = rule.get("pattern")
        if pattern is not None and not pattern.match(value):
            raise ArtError("param_invalid", f"{where}: does not match {pattern.pattern}")
        return
    raise ArtError("param_invalid", f"{where}: unsupported parameter rule '{kind}'")

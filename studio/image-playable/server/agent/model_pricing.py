"""Model cost calculation from `config/model_pricing.json` (CNY / USD configurable)."""
from __future__ import annotations

import json
import logging
from typing import Any

from server.config import REPO_ROOT

logger = logging.getLogger("adcreativebuddy.model_pricing")

_CACHE: dict[str, Any] = {"mtime": None, "data": None}
_CONFIG_PATH = REPO_ROOT / "config" / "model_pricing.json"


def load_pricing(force: bool = False) -> dict[str, Any]:
    """Read pricing config; auto-reload when file mtime changes."""
    try:
        mtime = _CONFIG_PATH.stat().st_mtime
        if force or _CACHE["data"] is None or _CACHE["mtime"] != mtime:
            _CACHE["data"] = json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
            _CACHE["mtime"] = mtime
        return _CACHE["data"]
    except Exception:
        logger.exception("model_pricing.load_fail · path=%s", _CONFIG_PATH)
        return {"models": {}, "currency": "CNY", "version": ""}


def _number(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        return v if v == v and abs(v) != float("inf") else default
    except (TypeError, ValueError):
        return default


def _int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _image_token_breakdown(usage: dict[str, Any]) -> dict[str, int] | None:
    """Return image/text token breakdown for token-billed image models, or None."""
    in_details = usage.get("input_tokens_details")
    out_details = usage.get("output_tokens_details")
    if not isinstance(in_details, dict) or not isinstance(out_details, dict):
        return None
    return {
        "text_input_tokens": _int(in_details.get("text_tokens")),
        "image_input_tokens": _int(in_details.get("image_tokens")),
        "text_output_tokens": _int(out_details.get("text_tokens")),
        "image_output_tokens": _int(out_details.get("image_tokens")),
    }


def calculate(
    kind: str,
    model: str,
    usage: dict[str, Any] | None,
    at: float | None = None,
    image_count: int = 1,
    quality: str = "",
) -> dict[str, Any]:
    """Return {available, cost, cost_cny, currency, breakdown, pricing_version, reason}.

    `cost` is always denominated in `currency`; `cost_cny` mirrors `cost` for
    legacy session_index column compatibility when currency is CNY (or configured default).
    """
    del at, quality  # kept for signature compatibility
    cfg_all = load_pricing()
    default_currency = str(cfg_all.get("currency") or "CNY")
    model_name = (model or "").strip()
    model_cfg = (cfg_all.get("models") or {}).get(model_name)
    if not isinstance(model_cfg, dict):
        for key, value in (cfg_all.get("models") or {}).items():
            if key.lower() == model_name.lower():
                model_cfg, model_name = value, key
                break
    if not isinstance(model_cfg, dict):
        return {
            "available": False,
            "cost": None,
            "cost_cny": None,
            "currency": default_currency,
            "pricing_version": cfg_all.get("version", ""),
            "pricing_model": model_name,
            "reason": "no_price_config",
        }

    usage = usage if isinstance(usage, dict) else {}
    pricing = str(model_cfg.get("pricing") or "")
    currency = str(model_cfg.get("currency") or default_currency)

    if pricing == "per_image":
        price = _number(model_cfg.get("price_per_image"))
        count = max(1, _int(image_count or usage.get("generated_images") or 1))
        total = round(price * count, 8)
        return {
            "available": True,
            "cost": total,
            "cost_cny": total,
            "currency": currency,
            "pricing_version": cfg_all.get("version", ""),
            "pricing_model": model_name,
            "reason": "",
            "breakdown": {"price_per_image": price, "images": count},
        }

    if pricing != "per_million_tokens":
        return {
            "available": False,
            "cost": None,
            "cost_cny": None,
            "currency": currency,
            "pricing_version": cfg_all.get("version", ""),
            "pricing_model": model_name,
            "reason": "unsupported_pricing",
        }

    input_tokens = _int(usage.get("input_tokens") or usage.get("prompt_tokens"))
    output_tokens = _int(usage.get("output_tokens") or usage.get("completion_tokens"))
    prompt_details = usage.get("prompt_tokens_details")
    nested_cached = (
        prompt_details.get("cached_tokens") if isinstance(prompt_details, dict) else 0
    )
    cached_input = _int(
        usage.get("cache_read_input_tokens")
        or usage.get("cache_read_tokens")
        or usage.get("cached_tokens")
        or nested_cached
    )
    if kind == "image":
        parts = _image_token_breakdown(usage)
        if parts is None:
            return {
                "available": False,
                "cost": None,
                "cost_cny": None,
                "currency": currency,
                "pricing_version": cfg_all.get("version", ""),
                "pricing_model": model_name,
                "reason": "missing_image_token_details",
            }
        text_in = parts["text_input_tokens"]
        image_in = parts["image_input_tokens"]
        text_out = parts["text_output_tokens"]
        image_out = parts["image_output_tokens"]
        cost = round(
            (
                text_in * _number(model_cfg.get("input_per_million"))
                + max(0, image_in - cached_input)
                * _number(model_cfg.get("image_input_per_million"))
                + cached_input * _number(model_cfg.get("image_cached_input_per_million"))
                + text_out * _number(model_cfg.get("output_per_million"))
                + image_out * _number(model_cfg.get("image_output_per_million"))
            )
            / 1_000_000,
            8,
        )
        return {
            "available": True,
            "cost": cost,
            "cost_cny": cost,
            "currency": currency,
            "pricing_version": cfg_all.get("version", ""),
            "pricing_model": model_name,
            "reason": "",
            "breakdown": {
                "text_input_tokens": text_in,
                "image_input_tokens": image_in,
                "cached_input_tokens": cached_input,
                "text_output_tokens": text_out,
                "image_output_tokens": image_out,
                "input_per_million": _number(model_cfg.get("input_per_million")),
                "cached_input_per_million": _number(model_cfg.get("cached_input_per_million")),
                "output_per_million": _number(model_cfg.get("output_per_million")),
                "image_input_per_million": _number(model_cfg.get("image_input_per_million")),
                "image_cached_input_per_million": _number(
                    model_cfg.get("image_cached_input_per_million")
                ),
                "image_output_per_million": _number(model_cfg.get("image_output_per_million")),
            },
        }

    uncached_input = max(0, input_tokens - cached_input)
    cost = round(
        (
            uncached_input * _number(model_cfg.get("input_per_million"))
            + cached_input * _number(model_cfg.get("cached_input_per_million"))
            + output_tokens * _number(model_cfg.get("output_per_million"))
        )
        / 1_000_000,
        8,
    )
    return {
        "available": True,
        "cost": cost,
        "cost_cny": cost,
        "currency": currency,
        "pricing_version": cfg_all.get("version", ""),
        "pricing_model": model_name,
        "reason": "",
        "breakdown": {
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input,
            "uncached_input_tokens": uncached_input,
            "output_tokens": output_tokens,
            "input_per_million": _number(model_cfg.get("input_per_million")),
            "cached_input_per_million": _number(model_cfg.get("cached_input_per_million")),
            "output_per_million": _number(model_cfg.get("output_per_million")),
        },
    }

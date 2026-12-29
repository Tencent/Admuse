"""Unified image generation & multi-reference editing client.

Supports:
  1. Tencent Cloud TokenHub multi-family `/v1/wand/...` endpoints (single `TOKENHUB_API_KEY`):
     - `hy-image-*` (`hy-image-v3.5-preview`): sync JSON `POST /wand/hunyuan-image/v35-generation`
       (text + up to 20 reference `image_url` parts, up to 4K)
     - `hidream-image-*` (`hidream-image-o1-1.5` / `hidream-image-o1-1.5-edit`):
       sync `POST /wand/hidream-image/images/generations` & `/wand/hidream-image/images/edits` (1–6 refs)
     - `seedream-image-*` (`seedream-image-v5.5`, `v5.0-pro`, `v5.0-flash`):
       sync `POST /wand/si-image/generation` (0–10 refs)
     - `minimax-image-*` (`minimax-image-h3`, `minimax-image-h3-highspeed`):
       sync `POST /wand/minimax-image/generation` & `/wand/minimax-image/edits` (1–16 refs)
  2. Standard OpenAI-compatible fallback (`gpt-image-*`, `dall-e-*`, or custom gateways):
     `OpenAI.images.generate` (`/images/generations`) and `OpenAI.images.edit` (`/images/edits`).

Entry point `generate_image_with_refs()` routes automatically and returns
`(tmp_path, source_url_or_marker, mode)` where `mode` is `"image_edit"` or `"prompt_only"`.
"""
from __future__ import annotations

import base64
import logging
import os
import re
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from openai import OpenAI

from server.config import (
    DEFAULT_IMAGE_MODEL,
    TOKENHUB_CONSOLE_URL,
    env,
    resolve_role_api_key,
    resolve_role_base_url,
)

logger = logging.getLogger("adcreativebuddy.image")

_edit_unsupported: dict[str, float] = {}

_RATIO_RE = re.compile(r"^\s*(\d+)\s*[:/]\s*(\d+)\s*$")
_WXH_RE = re.compile(r"^\s*(\d+)\s*[xX×*]\s*(\d+)\s*$")

_HIDREAM_PRESETS: dict[str, str] = {
    "1:1": "2048x2048",
    "4:3": "2304x1728",
    "3:4": "1728x2304",
    "16:9": "2560x1440",
    "9:16": "1440x2560",
    "3:2": "2496x1664",
    "2:3": "1664x2496",
    "21:9": "2560x1440",
    "4:5": "1728x2304",
    "5:4": "2304x1728",
}
_HIDREAM_ALLOWED_WXH: tuple[tuple[int, int], ...] = (
    (2048, 2048),
    (2304, 1728),
    (1728, 2304),
    (2560, 1440),
    (1440, 2560),
    (2496, 1664),
    (1664, 2496),
)

_HY_RATIOS: dict[str, str] = {
    "1:1": "1536x1536",
    "4:3": "1792x1344",
    "3:4": "1344x1792",
    "16:9": "1920x1080",
    "9:16": "1080x1920",
    "3:2": "1920x1280",
    "2:3": "1280x1920",
    "21:9": "2016x864",
    "4:5": "1280x1600",
    "5:4": "1600x1280",
}

_SEEDREAM_RATIOS: dict[str, str] = {
    "1:1": "2048x2048",
    "4:3": "2304x1728",
    "3:4": "1728x2304",
    "16:9": "2560x1440",
    "9:16": "1440x2560",
    "3:2": "2496x1664",
    "2:3": "1664x2496",
    "21:9": "2688x1152",
    "4:5": "1792x2240",
    "5:4": "2240x1792",
}

_MINIMAX_RATIOS: dict[str, str] = {
    "1:1": "2048x2048",
    "4:3": "2304x1728",
    "3:4": "1728x2304",
    "16:9": "2560x1440",
    "9:16": "1440x2560",
    "3:2": "2496x1664",
    "2:3": "1664x2496",
    "21:9": "2688x1152",
    "4:5": "1792x2240",
    "5:4": "2240x1792",
}


def _image_timeout() -> float:
    raw = env("TOKENHUB_IMAGE_TIMEOUT") or env("OPENAI_IMAGE_TIMEOUT") or "300"
    try:
        return max(30.0, float(raw))
    except ValueError:
        return 300.0


def _default_image_model() -> str:
    return (
        env("TOKENHUB_IMAGE_MODEL")
        or env("OPENAI_IMAGE_MODEL")
        or DEFAULT_IMAGE_MODEL
    ).strip()


def _default_image_size() -> str:
    return (env("TOKENHUB_IMAGE_SIZE") or env("OPENAI_IMAGE_SIZE") or "").strip()


def _is_hy_model(model: str | None) -> bool:
    return (model or "").strip().lower().startswith("hy-image")


def _is_hidream_model(model: str | None) -> bool:
    return (model or "").strip().lower().startswith("hidream-image")


def _is_seedream_model(model: str | None) -> bool:
    return (model or "").strip().lower().startswith("seedream-image")


def _is_minimax_model(model: str | None) -> bool:
    return (model or "").strip().lower().startswith("minimax-image")


def model_supports_reference(model: str | None) -> bool:
    """Return True if the given image model supports reference-image editing (I2I)."""
    m = (model or "").strip().lower()
    return any(
        m.startswith(prefix)
        for prefix in (
            "hy-image",
            "hidream-image",
            "seedream-image",
            "minimax-image",
            "gpt-image",
            "wand-vega-image",
            "vidu-image",
            "kling-image",
        )
    )


def _snap_hidream_size(w: int, h: int) -> str:
    if (w, h) in _HIDREAM_ALLOWED_WXH:
        return f"{w}x{h}"
    if w <= 0 or h <= 0:
        return "auto"
    target = w / h
    best_w, best_h = min(
        _HIDREAM_ALLOWED_WXH,
        key=lambda pair: abs((pair[0] / pair[1]) - target),
    )
    return f"{best_w}x{best_h}"


def _ratio_to_canonical(raw: str) -> str | None:
    m = _RATIO_RE.match(raw)
    if not m:
        return None
    w, h = int(m.group(1)), int(m.group(2))
    if w <= 0 or h <= 0:
        return None
    return f"{w}:{h}"


def normalize_image_size(size_or_ratio: str | None, model: str = "") -> str:
    """Normalize an aspect ratio (`1:1`, `3:4`, `16:9`) or `WxH` string for `model`.

    Returns `""` when input is empty, `"auto"` when requested, or a model-appropriate
    `"WxH"` string (or `"1K"`/`"1.5K"`/`"2K"` for Seedream).
    """
    raw = (size_or_ratio or "").strip()
    if not raw:
        return ""
    low = raw.lower()
    m_low = (model or "").strip().lower()

    if low == "auto":
        return "auto"

    if low in ("1k", "1.5k", "2k"):
        if _is_seedream_model(m_low):
            return raw.upper()
        if _is_hidream_model(m_low):
            return "2048x2048"
        if m_low.startswith(("gpt-image", "dall-e")):
            return "1024x1024"
        return {"1k": "1024x1024", "1.5k": "1536x1536", "2k": "2048x2048"}[low]

    wxh = _WXH_RE.match(raw)
    if wxh:
        w, h = int(wxh.group(1)), int(wxh.group(2))
        if _is_hidream_model(m_low):
            return _snap_hidream_size(w, h)
        if m_low.startswith("gpt-image"):
            if w == h:
                return "1024x1024"
            return "1536x1024" if w > h else "1024x1536"
        if m_low.startswith("dall-e-3"):
            if w == h:
                return "1024x1024"
            return "1792x1024" if w > h else "1024x1792"
        return f"{w}x{h}"

    ratio = _ratio_to_canonical(raw)
    if ratio:
        rw, rh = (int(x) for x in ratio.split(":"))
        if _is_hidream_model(m_low):
            return _HIDREAM_PRESETS.get(ratio) or _snap_hidream_size(rw, rh)
        if _is_hy_model(m_low):
            if ratio in _HY_RATIOS:
                return _HY_RATIOS[ratio]
            scale = (1536 * 1536 / (rw * rh)) ** 0.5
            w = max(256, min(4096, int(round(rw * scale / 64.0) * 64)))
            h = max(256, min(4096, int(round(rh * scale / 64.0) * 64)))
            return f"{w}x{h}"
        if _is_seedream_model(m_low):
            if ratio in _SEEDREAM_RATIOS:
                return _SEEDREAM_RATIOS[ratio]
            scale = (2048 * 2048 / (rw * rh)) ** 0.5
            w = max(512, int(round(rw * scale / 64.0) * 64))
            h = max(512, int(round(rh * scale / 64.0) * 64))
            return f"{w}x{h}"
        if _is_minimax_model(m_low):
            if ratio in _MINIMAX_RATIOS:
                return _MINIMAX_RATIOS[ratio]
            scale = (2048 * 2048 / (rw * rh)) ** 0.5
            w = max(512, int(round(rw * scale / 64.0) * 64))
            h = max(512, int(round(rh * scale / 64.0) * 64))
            return f"{w}x{h}"
        if m_low.startswith("dall-e-3"):
            if rw == rh:
                return "1024x1024"
            return "1792x1024" if rw > rh else "1024x1792"
        # Default OpenAI gpt-image-* / generic OpenAI-compatible
        if rw == rh:
            return "1024x1024"
        return "1536x1024" if rw > rh else "1024x1536"

    return raw


def _mk_client() -> OpenAI:
    api_key = resolve_role_api_key("image")
    if not api_key:
        raise RuntimeError(
            "Image generation requires an API key. Set TOKENHUB_API_KEY "
            "(or OPENAI_API_KEY / TOKENHUB_IMAGE_API_KEY / OPENAI_IMAGE_API_KEY)."
        )
    return OpenAI(
        api_key=api_key,
        base_url=resolve_role_base_url("image"),
        timeout=_image_timeout(),
    )


def _require_image_creds() -> tuple[str, str]:
    api_key = resolve_role_api_key("image")
    if not api_key:
        raise RuntimeError(
            "Image generation requires an API key. Set TOKENHUB_API_KEY "
            "(or OPENAI_API_KEY / TOKENHUB_IMAGE_API_KEY / OPENAI_IMAGE_API_KEY)."
        )
    base_url = resolve_role_base_url("image").rstrip("/")
    return api_key, base_url


def _download_to_tmp(url: str, timeout: float) -> Path:
    rsp = requests.get(url, timeout=timeout)
    rsp.raise_for_status()
    content_type = (rsp.headers.get("Content-Type") or "").split(";", 1)[0].lower()
    suffixes = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
    suffix = suffixes.get(content_type)
    if not suffix:
        suffix = Path(urlparse(url).path).suffix.lower()
        if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
            suffix = ".png"
    fd, tmp_path = tempfile.mkstemp(prefix="acb_img_", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(rsp.content)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return Path(tmp_path)


def _b64_to_tmp(b64: str) -> Path:
    cleaned = b64.strip()
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1]
    data = base64.b64decode(cleaned)
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        suffix = ".png"
    elif data[:3] == b"\xff\xd8\xff":
        suffix = ".jpg"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        suffix = ".webp"
    else:
        suffix = ".png"
    fd, tmp_path = tempfile.mkstemp(prefix="acb_img_", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return Path(tmp_path)


def _file_to_data_uri(path: Path) -> str:
    data = path.read_bytes()
    suffix = path.suffix.lower()
    mime = (
        "image/jpeg" if suffix in (".jpg", ".jpeg")
        else "image/webp" if suffix == ".webp"
        else "image/png"
    )
    return f"data:{mime};base64,{base64.b64encode(data).decode()}"


def _b64_image_part(path: Path) -> dict[str, Any]:
    return {
        "type": "image_url",
        "image_url": {"url": _file_to_data_uri(path)},
    }


def _capture_json_usage(payload: Any, usage_out: dict[str, Any] | None, source: str) -> None:
    if usage_out is None or not isinstance(payload, dict):
        return
    usage = payload.get("usage") or payload.get("tokenhub_usage")
    if isinstance(usage, dict):
        usage_out["usage"] = usage
    for key in ("total_cost_usd", "cost_usd", "cost"):
        val = payload.get(key)
        if val is not None:
            usage_out.setdefault("cost_usd", val)
            usage_out.setdefault("cost_source", f"{source}.{key}")
            break


def _capture_resp_usage(resp: Any, usage_out: dict[str, Any] | None) -> None:
    if usage_out is None:
        return
    raw_usage = getattr(resp, "usage", None)
    if raw_usage is not None:
        if hasattr(raw_usage, "model_dump"):
            raw_usage = raw_usage.model_dump()
        if isinstance(raw_usage, dict):
            usage_out["usage"] = raw_usage
    for key in ("total_cost_usd", "cost_usd", "cost"):
        val = getattr(resp, key, None)
        if val is not None:
            usage_out.setdefault("cost_usd", val)
            usage_out.setdefault("cost_source", f"images.{key}")
            break


def _raise_http_error(resp: requests.Response, label: str, model: str) -> None:
    status = resp.status_code
    err_detail = ""
    err_code = ""
    try:
        parsed = resp.json()
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                err_code = str(err.get("code") or "")
                err_detail = str(err.get("message") or err.get("message_zh") or "")
            elif err:
                err_detail = str(err)
            elif parsed.get("message"):
                err_detail = str(parsed.get("message"))
    except Exception:
        pass
    if not err_detail:
        err_detail = (resp.text or "")[:300]
    hint = ""
    if status == 402:
        hint = (
            f" Model '{model}' may not be activated or lacks quota in Tencent Cloud TokenHub "
            f"Console ({TOKENHUB_CONSOLE_URL})."
        )
    elif status == 429:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            hint = f" Retry-After: {retry_after}s."
    code_part = f" code={err_code}" if err_code else ""
    raise RuntimeError(f"{label} failed (HTTP {status}{code_part}): {err_detail}{hint}")


def _extract_image_from_payload(
    payload: dict[str, Any],
    timeout: float,
    label: str,
) -> tuple[Path, str]:
    """Extract first generated image (url or b64_json) from TokenHub/OpenAI JSON payload."""
    if payload.get("error"):
        err = payload["error"]
        raise RuntimeError(f"{label} returned error: {err}")

    # 1. Hy-Image-3.5 sync format: choices[0].delta.image.{url|b64_json} (or delta.images[])
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        single_img = delta.get("image")
        if isinstance(single_img, dict):
            if single_img.get("b64_json"):
                return _b64_to_tmp(str(single_img["b64_json"])), "inline:b64_json"
            if single_img.get("url"):
                url = str(single_img["url"])
                return _download_to_tmp(url, timeout=timeout), url
        images = delta.get("images")
        if isinstance(images, list):
            preferred = [
                img for img in images
                if isinstance(img, dict) and img.get("source") == "generate"
            ]
            for img in preferred + [i for i in images if isinstance(i, dict)]:
                if img.get("b64_json"):
                    return _b64_to_tmp(str(img["b64_json"])), "inline:b64_json"
                if img.get("url"):
                    url = str(img["url"])
                    return _download_to_tmp(url, timeout=timeout), url

    # 2. Standard data[] list (HiDream, Seedream, MiniMax, OpenAI)
    items = payload.get("data")
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        if first.get("b64_json"):
            return _b64_to_tmp(str(first["b64_json"])), "inline:b64_json"
        if first.get("url"):
            url = str(first["url"])
            return _download_to_tmp(url, timeout=timeout), url

    # 3. Top-level b64_json / url fallback
    if payload.get("b64_json"):
        return _b64_to_tmp(str(payload["b64_json"])), "inline:b64_json"
    if payload.get("url"):
        url = str(payload["url"])
        return _download_to_tmp(url, timeout=timeout), url

    raise RuntimeError(f"{label} response contained no image url or b64_json: {str(payload)[:300]}")


def _resp_to_tmp(resp: Any, usage_out: dict[str, Any] | None = None) -> tuple[Path, str]:
    _capture_resp_usage(resp, usage_out)
    items = getattr(resp, "data", None) or []
    if not items:
        raise RuntimeError(f"Image response returned empty data: {resp!r}")
    item = items[0]
    b64 = getattr(item, "b64_json", None)
    if b64:
        tmp_path = _b64_to_tmp(b64)
        logger.info("image.b64_decode.ok · tmp=%s size=%d", tmp_path, tmp_path.stat().st_size)
        return tmp_path, "inline:b64_json"
    url = getattr(item, "url", None)
    if url:
        tmp_path = _download_to_tmp(url, timeout=_image_timeout())
        logger.info(
            "image.download.ok · tmp=%s size=%d url=%s",
            tmp_path,
            tmp_path.stat().st_size,
            url[:120],
        )
        return tmp_path, url
    raise RuntimeError(f"Image response missing both b64_json and url: {item!r}")


# ── 1. TokenHub Hy-Image-3.5-preview (sync JSON) ─────────────

def _generate_tokenhub_hy_image(
    prompt: str,
    image_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """TokenHub Hy-Image-3.5 sync endpoint: POST {base}/wand/hunyuan-image/v35-generation."""
    api_key, base_url = _require_image_creds()
    resolved_model = (model or _default_image_model()).strip()
    timeout = _image_timeout()

    content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for p in (image_paths or [])[:20]:
        content.append(_b64_image_part(p))
    payload: dict[str, Any] = {
        "model": resolved_model,
        "messages": [{"role": "user", "content": content}],
    }
    raw_size = (size or _default_image_size()).strip()
    norm_size = normalize_image_size(raw_size, resolved_model)
    if norm_size and norm_size.lower() != "auto":
        payload["size"] = norm_size

    endpoint = f"{base_url}/wand/hunyuan-image/v35-generation"
    logger.info(
        "image.tokenhub_hy.start · model=%s refs=%d size=%s endpoint=%s",
        resolved_model,
        len(image_paths or []),
        norm_size or "(auto)",
        endpoint,
    )
    resp = requests.post(
        endpoint,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        _raise_http_error(resp, "TokenHub Hy-Image generation", resolved_model)
    data = resp.json()
    _capture_json_usage(data, usage_out, "tokenhub_hy")
    return _extract_image_from_payload(data, timeout, "TokenHub Hy-Image")


# ── 2. TokenHub HiDream-O1 1.5 (T2I + auto -edit I2I) ───────

def _generate_tokenhub_hidream(
    prompt: str,
    image_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """TokenHub HiDream-O1 1.5 sync T2I (/images/generations) and I2I (/images/edits)."""
    api_key, base_url = _require_image_creds()
    base_model = (model or "hidream-image-o1-1.5").strip()
    timeout = _image_timeout()

    has_refs = bool(image_paths)
    if has_refs:
        effective_model = (
            base_model if base_model.lower().endswith("-edit") else f"{base_model}-edit"
        )
        endpoint = f"{base_url}/wand/hidream-image/images/edits"
        payload: dict[str, Any] = {
            "model": effective_model,
            "prompt": prompt,
            "images": [_file_to_data_uri(p) for p in (image_paths or [])[:6]],
        }
    else:
        effective_model = (
            base_model[:-5] if base_model.lower().endswith("-edit") else base_model
        )
        endpoint = f"{base_url}/wand/hidream-image/images/generations"
        payload = {
            "model": effective_model,
            "prompt": prompt,
        }

    raw_size = (size or _default_image_size()).strip()
    norm_size = normalize_image_size(raw_size, effective_model)
    if norm_size:
        payload["size"] = norm_size

    logger.info(
        "image.tokenhub_hidream.start · model=%s refs=%d size=%s endpoint=%s",
        effective_model,
        len(image_paths or []),
        norm_size or "(auto)",
        endpoint,
    )
    resp = requests.post(
        endpoint,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        _raise_http_error(resp, "TokenHub HiDream image generation", effective_model)
    data = resp.json()
    _capture_json_usage(data, usage_out, "tokenhub_hidream")
    return _extract_image_from_payload(data, timeout, "TokenHub HiDream")


# ── 3. TokenHub Seedream 5.x (single sync endpoint) ──────────

def _generate_tokenhub_seedream(
    prompt: str,
    image_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """TokenHub Seedream sync endpoint: POST {base}/wand/si-image/generation (0-10 refs)."""
    api_key, base_url = _require_image_creds()
    resolved_model = (model or "seedream-image-v5.5").strip()
    timeout = _image_timeout()

    payload: dict[str, Any] = {
        "model": resolved_model,
        "prompt": prompt,
        "response_format": "url",
    }
    if image_paths:
        payload["images"] = [_file_to_data_uri(p) for p in image_paths[:10]]
    raw_size = (size or _default_image_size()).strip()
    norm_size = normalize_image_size(raw_size, resolved_model)
    if norm_size and norm_size.lower() != "auto":
        payload["size"] = norm_size

    endpoint = f"{base_url}/wand/si-image/generation"
    logger.info(
        "image.tokenhub_seedream.start · model=%s refs=%d size=%s endpoint=%s",
        resolved_model,
        len(image_paths or []),
        norm_size or "(default)",
        endpoint,
    )
    resp = requests.post(
        endpoint,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        _raise_http_error(resp, "TokenHub Seedream image generation", resolved_model)
    data = resp.json()
    _capture_json_usage(data, usage_out, "tokenhub_seedream")
    return _extract_image_from_payload(data, timeout, "TokenHub Seedream")


# ── 4. TokenHub MiniMax H3-Image (T2I + I2I) ─────────────────

def _generate_tokenhub_minimax(
    prompt: str,
    image_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """TokenHub MiniMax H3-Image sync T2I (/generation) and I2I (/edits, 1-16 refs)."""
    api_key, base_url = _require_image_creds()
    resolved_model = (model or "minimax-image-h3").strip()
    timeout = _image_timeout()

    if image_paths:
        endpoint = f"{base_url}/wand/minimax-image/edits"
        payload: dict[str, Any] = {
            "model": resolved_model,
            "prompt": prompt,
            "images": [{"image_url": _file_to_data_uri(p)} for p in image_paths[:16]],
            "response_format": "url",
        }
    else:
        endpoint = f"{base_url}/wand/minimax-image/generation"
        payload = {
            "model": resolved_model,
            "prompt": prompt,
            "response_format": "url",
        }

    # MiniMax: `aspect_ratio` + `area` and `size` are mutually exclusive.
    raw_size = (size or _default_image_size()).strip()
    ratio = _ratio_to_canonical(raw_size) if raw_size else None
    if ratio:
        payload["aspect_ratio"] = ratio
        payload["area"] = "2K"
    elif raw_size:
        norm_size = normalize_image_size(raw_size, resolved_model)
        if norm_size:
            payload["size"] = norm_size

    logger.info(
        "image.tokenhub_minimax.start · model=%s refs=%d size=%s endpoint=%s",
        resolved_model,
        len(image_paths or []),
        raw_size or "(default)",
        endpoint,
    )
    resp = requests.post(
        endpoint,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        timeout=timeout,
    )
    if resp.status_code != 200:
        _raise_http_error(resp, "TokenHub MiniMax image generation", resolved_model)
    data = resp.json()
    _capture_json_usage(data, usage_out, "tokenhub_minimax")
    return _extract_image_from_payload(data, timeout, "TokenHub MiniMax")


# ── 5. Standard OpenAI-Compatible Fallback ───────────────────

def generate_image(
    prompt: str,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """Call OpenAI-compatible `images.generate` and write result to a temp file."""
    client = _mk_client()
    resolved_model = (model or _default_image_model()).strip()
    raw_size = (size or _default_image_size()).strip()
    norm_size = normalize_image_size(raw_size, resolved_model)

    kwargs: dict[str, Any] = {"model": resolved_model, "prompt": prompt, "n": 1}
    if norm_size:
        kwargs["size"] = norm_size

    logger.info(
        "image.generate.start · model=%s size=%s prompt=%r",
        resolved_model,
        norm_size or "(default)",
        prompt[:120],
    )
    try:
        resp = client.images.generate(**kwargs)
    except Exception:
        logger.exception("image.generate.fail")
        raise
    return _resp_to_tmp(resp, usage_out)


def _looks_edit_unsupported(exc: Exception) -> bool:
    """Return True only when the endpoint/model truly does not support images.edit.

    Must NOT match generic `invalid_request_error` or content-moderation 400s,
    otherwise a single transient bad input would permanently disable editing.
    """
    status = getattr(exc, "status_code", None)
    if status in (404, 405):
        return True
    msg = str(exc).lower()
    return any(
        k in msg
        for k in (
            "no such endpoint",
            "unknown route",
            "route not found",
            "endpoint not found",
            "method not allowed",
            "does not support image edit",
            "does not support edits",
            "images.edit is not supported",
            "unsupported endpoint",
            "not implemented",
        )
    )


def edit_image(
    prompt: str,
    image_paths: list[Path],
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """OpenAI-compatible `images.edit` for image-to-image generation with references."""
    client = _mk_client()
    resolved_model = (model or _default_image_model()).strip()
    if resolved_model in _edit_unsupported:
        raise RuntimeError(f"Model {resolved_model} does not support images.edit (cached)")
    raw_size = (size or _default_image_size()).strip()
    norm_size = normalize_image_size(raw_size, resolved_model)
    kwargs: dict[str, Any] = {"model": resolved_model, "prompt": prompt, "n": 1}
    if norm_size:
        kwargs["size"] = norm_size

    logger.info(
        "image.edit.start · model=%s refs=%d size=%s prompt=%r",
        resolved_model,
        len(image_paths),
        norm_size or "(default)",
        prompt[:120],
    )
    handles = []
    try:
        handles = [open(p, "rb") for p in image_paths]
        kwargs["image"] = handles if len(handles) != 1 else handles[0]
        try:
            resp = client.images.edit(**kwargs)
        except Exception as exc:
            if _looks_edit_unsupported(exc):
                _edit_unsupported[resolved_model] = time.time()
                logger.warning(
                    "image.edit.unsupported · model=%s err=%s",
                    resolved_model,
                    str(exc)[:200],
                )
            raise
        return _resp_to_tmp(resp, usage_out)
    finally:
        for h in handles:
            try:
                h.close()
            except Exception:
                pass


def generate_image_with_refs(
    prompt: str,
    image_paths: list[Path] | None = None,
    size: str | None = None,
    model: str | None = None,
    usage_out: dict[str, Any] | None = None,
) -> tuple[Path, str, str]:
    """Unified image generation entrypoint returning `(tmp_path, source_url, mode)`."""
    resolved_model = (model or _default_image_model()).strip()
    mode_if_refs = "image_edit" if image_paths else "prompt_only"

    if _is_hy_model(resolved_model):
        tmp_path, source_url = _generate_tokenhub_hy_image(
            prompt,
            image_paths=image_paths,
            size=size,
            model=resolved_model,
            usage_out=usage_out,
        )
        return tmp_path, source_url, mode_if_refs

    if _is_hidream_model(resolved_model):
        tmp_path, source_url = _generate_tokenhub_hidream(
            prompt,
            image_paths=image_paths,
            size=size,
            model=resolved_model,
            usage_out=usage_out,
        )
        return tmp_path, source_url, mode_if_refs

    if _is_seedream_model(resolved_model):
        tmp_path, source_url = _generate_tokenhub_seedream(
            prompt,
            image_paths=image_paths,
            size=size,
            model=resolved_model,
            usage_out=usage_out,
        )
        return tmp_path, source_url, mode_if_refs

    if _is_minimax_model(resolved_model):
        tmp_path, source_url = _generate_tokenhub_minimax(
            prompt,
            image_paths=image_paths,
            size=size,
            model=resolved_model,
            usage_out=usage_out,
        )
        return tmp_path, source_url, mode_if_refs

    # OpenAI-compatible fallback
    if image_paths:
        try:
            tmp_path, source_url = edit_image(
                prompt,
                image_paths,
                size=size,
                model=resolved_model,
                usage_out=usage_out,
            )
            return tmp_path, source_url, "image_edit"
        except Exception as exc:
            logger.warning("image.edit.fallback_prompt_only · err=%s", str(exc)[:300])
    tmp_path, source_url = generate_image(
        prompt,
        size=size,
        model=resolved_model,
        usage_out=usage_out,
    )
    return tmp_path, source_url, "prompt_only"

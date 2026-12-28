#!/usr/bin/env python3
"""Standalone pure-stdlib TokenHub & OpenAI-compatible image generation / editing CLI.

Supports:
  1. Tencent Cloud TokenHub `/v1/wand/...` endpoints (single `TOKENHUB_API_KEY`):
     - `hy-image-*` (`hy-image-v3.5-preview`): POST /wand/hunyuan-image/v35-generation (T2I + up to 20 refs)
     - `hidream-image-*`: POST /wand/hidream-image/images/generations & /images/edits (1-6 refs)
     - `seedream-image-*`: POST /wand/si-image/generation (0-10 refs)
     - `minimax-image-*`: POST /wand/minimax-image/generation & /edits (1-16 refs)
  2. OpenAI-compatible fallback (`OPENAI_API_KEY`):
     - POST /images/generations (T2I) and POST /images/edits (multipart I2I with 1+ refs)

Zero third-party dependencies required (pure Python 3.10+ stdlib).
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_TOKENHUB_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_TOKENHUB_IMAGE_MODEL = "hy-image-v3.5-preview"
DEFAULT_OPENAI_IMAGE_MODEL = "gpt-image-1"
TOKENHUB_CONSOLE_URL = "https://console.cloud.tencent.com/tokenhub"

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


class ImageAPIError(RuntimeError):
    """Structured API error carrying HTTP status and retryability metadata."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retry_after = retry_after


def is_tokenhub_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low:
        return False
    host = (urlparse(low).hostname or low).lower()
    return any(
        tok in host
        for tok in (
            "tencentmaas.com",
            "tencentmaas.cn",
            "tencentcloudmaas.com",
            "tencentcloudmaas.tech",
            "tokenhub",
        )
    )


def _is_hy_model(model: str) -> bool:
    return model.strip().lower().startswith("hy-image")


def _is_hidream_model(model: str) -> bool:
    return model.strip().lower().startswith("hidream-image")


def _is_seedream_model(model: str) -> bool:
    return model.strip().lower().startswith("seedream-image")


def _is_minimax_model(model: str) -> bool:
    return model.strip().lower().startswith("minimax-image")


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
    """Normalize an aspect ratio (`1:1`, `3:4`, `16:9`, `2:1`) or `WxH` string for `model`."""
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
        if rw == rh:
            return "1024x1024"
        return "1536x1024" if rw > rh else "1024x1536"

    return raw


def resolve_credentials(requested_model: str = "") -> tuple[str, str, str, str]:
    """Resolve `(api_key, base_url, model, provider)` from environment and optional CLI model."""
    th_key = (
        os.environ.get("TOKENHUB_IMAGE_API_KEY")
        or os.environ.get("TOKENHUB_API_KEY")
        or ""
    ).strip()
    oa_key = (
        os.environ.get("OPENAI_IMAGE_API_KEY")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_API_KEY")
        or os.environ.get("OPENAI_API_KEY")
        or ""
    ).strip()
    api_key = th_key or oa_key
    if not api_key:
        raise RuntimeError(
            "Image generation requires an API key. Set TOKENHUB_API_KEY "
            "(recommended, https://console.cloud.tencent.com/tokenhub/apikey) "
            "or OPENAI_API_KEY."
        )

    explicit_base = (
        os.environ.get("TOKENHUB_IMAGE_BASE_URL")
        or os.environ.get("OPENAI_IMAGE_BASE_URL")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_BASE_URL")
        or os.environ.get("TOKENHUB_BASE_URL")
        or os.environ.get("OPENAI_BASE_URL")
        or ""
    ).strip()
    if explicit_base:
        base_url = explicit_base.rstrip("/")
    elif th_key:
        base_url = DEFAULT_TOKENHUB_BASE_URL
    else:
        base_url = DEFAULT_OPENAI_BASE_URL

    use_tokenhub = bool(th_key) or is_tokenhub_url(base_url)
    model = (
        requested_model.strip()
        or os.environ.get("TOKENHUB_IMAGE_MODEL")
        or os.environ.get("OPENAI_IMAGE_MODEL")
        or os.environ.get("ADCREATIVEBUDDY_IMAGE_MODEL")
        or (DEFAULT_TOKENHUB_IMAGE_MODEL if use_tokenhub else DEFAULT_OPENAI_IMAGE_MODEL)
    ).strip()

    is_th_family = (
        _is_hy_model(model)
        or _is_hidream_model(model)
        or _is_seedream_model(model)
        or _is_minimax_model(model)
    )
    provider = "tokenhub" if (is_th_family or use_tokenhub) else "openai"
    return api_key, base_url, model, provider


def _detect_mime(raw: bytes, path_or_name: str = "") -> str:
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    guessed, _ = mimetypes.guess_type(path_or_name)
    if guessed and guessed.startswith("image/"):
        return guessed
    return "image/png"


def _ref_to_uri(ref: str) -> str:
    value = ref.strip()
    if value.startswith(("http://", "https://", "data:")):
        return value
    path = Path(value).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Reference image not found: {ref}")
    raw = path.read_bytes()
    mime = _detect_mime(raw, path.name)
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def _ref_to_bytes_and_name(ref: str, timeout: float) -> tuple[bytes, str, str]:
    value = ref.strip()
    if value.startswith("data:") and "," in value:
        header, b64_part = value.split(",", 1)
        raw = base64.b64decode(b64_part)
        mime = header[5:].split(";", 1)[0] or _detect_mime(raw)
        ext = ".jpg" if "jpeg" in mime else ".webp" if "webp" in mime else ".png"
        return raw, f"ref{ext}", mime
    if value.startswith(("http://", "https://")):
        req = urllib.request.Request(value, headers={"User-Agent": "admuse-image-cli/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
        name = Path(urlparse(value).path).name or "ref.png"
        mime = _detect_mime(raw, name)
        return raw, name, mime
    path = Path(value).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"Reference image not found: {ref}")
    raw = path.read_bytes()
    mime = _detect_mime(raw, path.name)
    return raw, path.name, mime


def probe_image_dimensions(raw: bytes) -> tuple[int | None, int | None]:
    """Read `(width, height)` from PNG, JPEG, or WebP bytes using pure stdlib (Pillow fallback)."""
    # PNG: 8-byte signature + 4-byte len + b"IHDR" + 4-byte width + 4-byte height
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n" and raw[12:16] == b"IHDR":
        w, h = struct.unpack(">II", raw[16:24])
        return int(w), int(h)

    # WebP: RIFF....WEBP + VP8 / VP8L / VP8X
    if len(raw) >= 30 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        chunk = raw[12:16]
        if chunk == b"VP8X":
            w = 1 + int.from_bytes(raw[24:27], "little")
            h = 1 + int.from_bytes(raw[27:30], "little")
            return w, h
        if chunk == b"VP8 " and len(raw) >= 30 and raw[23:26] == b"\x9d\x01\x2a":
            w, h = struct.unpack("<HH", raw[26:30])
            return w & 0x3FFF, h & 0x3FFF
        if chunk == b"VP8L" and len(raw) >= 25 and raw[20] == 0x2F:
            bits = int.from_bytes(raw[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1

    # JPEG: walk markers to SOF0..SOF15 (excluding DHT/DAC/JPG)
    if len(raw) >= 4 and raw[:2] == b"\xff\xd8":
        i = 2
        n = len(raw)
        sof_markers = {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }
        while i + 1 < n:
            if raw[i] != 0xFF:
                i += 1
                continue
            while i < n and raw[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = raw[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", raw[i : i + 2])[0]
            if marker in sof_markers and i + 7 <= n:
                h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
                return int(w), int(h)
            i += max(2, seg_len)

    # Optional Pillow fallback for uncommon formats (BMP, TIFF, GIF, etc.)
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            return int(im.width), int(im.height)
    except (ImportError, OSError, ValueError):
        return None, None


def _format_http_error(
    status: int,
    raw_body: str,
    headers: Any,
    label: str,
    model: str,
) -> ImageAPIError:
    err_detail = ""
    err_code = ""
    try:
        parsed = json.loads(raw_body)
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                err_code = str(err.get("code") or "")
                err_detail = str(err.get("message") or err.get("message_zh") or "")
            elif err:
                err_detail = str(err)
            elif parsed.get("message"):
                err_detail = str(parsed.get("message"))
    except (json.JSONDecodeError, ValueError, TypeError):
        err_detail = ""
    if not err_detail:
        err_detail = raw_body.strip()[:300]

    hint = ""
    retry_after: float | None = None
    if status == 402:
        hint = (
            f" Model '{model}' may not be activated or lacks quota in Tencent Cloud TokenHub "
            f"Console ({TOKENHUB_CONSOLE_URL})."
        )
    elif status == 429:
        ra_raw = headers.get("Retry-After") if headers else None
        if ra_raw:
            hint = f" Retry-After: {ra_raw}s."
            try:
                retry_after = float(ra_raw)
            except ValueError:
                retry_after = None
        else:
            hint = " Rate limit exceeded; retry shortly."

    code_part = f" code={err_code}" if err_code else ""
    msg = f"{label} failed (HTTP {status}{code_part}): {err_detail}{hint}"
    return ImageAPIError(msg, status_code=status, retry_after=retry_after)


def _http_post(
    url: str,
    body: bytes,
    headers: dict[str, str],
    *,
    timeout: float,
    label: str,
    model: str,
    retries: int,
) -> dict[str, Any]:
    attempts = max(1, retries + 1)
    for attempt in range(attempts):
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                raise ImageAPIError(f"{label} returned non-object JSON response")
            return parsed
        except urllib.error.HTTPError as exc:
            try:
                raw_err = exc.read().decode("utf-8", errors="replace")
            except OSError:
                raw_err = str(exc)
            api_err = _format_http_error(exc.code, raw_err, exc.headers, label, model)
            if exc.code == 429 and attempt + 1 < attempts:
                delay = api_err.retry_after if api_err.retry_after is not None else float(2 * (attempt + 1))
                time.sleep(min(max(delay, 0.5), 15.0))
                continue
            raise api_err from exc
        except urllib.error.URLError as exc:
            raise ImageAPIError(f"{label} network error: {exc.reason}") from exc
    raise ImageAPIError(f"{label} failed after {attempts} attempts")


def _post_json(
    url: str,
    payload: dict[str, Any],
    api_key: str,
    *,
    timeout: float,
    label: str,
    model: str,
    retries: int,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    return _http_post(url, body, headers, timeout=timeout, label=label, model=model, retries=retries)


def _build_multipart_form(
    fields: list[tuple[str, str]],
    files: list[tuple[str, str, bytes, str]],
) -> tuple[bytes, str]:
    boundary = f"----admuse-{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for name, value in fields:
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode()
        )
    for field_name, filename, data, mime in files:
        safe_name = filename.replace('"', "_")
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'
            f"Content-Type: {mime}\r\n\r\n".encode()
        )
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def _download_bytes(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "admuse-image-cli/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _decode_b64_image(b64_str: str) -> bytes:
    cleaned = b64_str.strip()
    if cleaned.startswith("data:") and "," in cleaned:
        cleaned = cleaned.split(",", 1)[1]
    return base64.b64decode(cleaned)


def extract_image_bytes(payload: dict[str, Any], timeout: float, label: str) -> tuple[bytes, str]:
    """Extract first generated image bytes and source marker from TokenHub/OpenAI JSON payload."""
    if payload.get("error"):
        raise ImageAPIError(f"{label} returned error: {payload['error']}")

    # 1. TokenHub Hy-Image-3.5 sync format: choices[0].delta.image / delta.images[]
    for choice in payload.get("choices") or []:
        if not isinstance(choice, dict):
            continue
        delta = choice.get("delta") if isinstance(choice.get("delta"), dict) else {}
        single_img = delta.get("image")
        if isinstance(single_img, dict):
            if single_img.get("b64_json"):
                return _decode_b64_image(str(single_img["b64_json"])), "inline:b64_json"
            if single_img.get("url"):
                url = str(single_img["url"])
                return _download_bytes(url, timeout), url
        images = delta.get("images")
        if isinstance(images, list):
            preferred = [
                img for img in images
                if isinstance(img, dict) and img.get("source") == "generate"
            ]
            for img in preferred + [i for i in images if isinstance(i, dict)]:
                if img.get("b64_json"):
                    return _decode_b64_image(str(img["b64_json"])), "inline:b64_json"
                if img.get("url"):
                    url = str(img["url"])
                    return _download_bytes(url, timeout), url

    # 2. Standard data[] list (HiDream, Seedream, MiniMax, OpenAI)
    items = payload.get("data")
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        if first.get("b64_json"):
            return _decode_b64_image(str(first["b64_json"])), "inline:b64_json"
        if first.get("url"):
            url = str(first["url"])
            return _download_bytes(url, timeout), url

    # 3. Top-level b64_json / url fallback
    if payload.get("b64_json"):
        return _decode_b64_image(str(payload["b64_json"])), "inline:b64_json"
    if payload.get("url"):
        url = str(payload["url"])
        return _download_bytes(url, timeout), url

    raise ImageAPIError(f"{label} response contained no image url or b64_json: {str(payload)[:300]}")


def _looks_edit_unsupported(exc: Exception) -> bool:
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


def generate_image(
    *,
    prompt: str,
    output: Path,
    aspect_ratio: str = "",
    refs: list[str] | None = None,
    model: str = "",
    timeout: float = 300.0,
    retries: int = 2,
) -> dict[str, Any]:
    """Generate or edit a single image and save it to `output`, returning a structured receipt."""
    ref_list = [r.strip() for r in (refs or []) if r and r.strip()]
    api_key, base_url, resolved_model, provider = resolve_credentials(model)
    raw_size = (
        aspect_ratio.strip()
        or os.environ.get("TOKENHUB_IMAGE_SIZE")
        or os.environ.get("OPENAI_IMAGE_SIZE")
        or ""
    ).strip()

    effective_model = resolved_model
    effective_size = ""
    reference_applied = False
    fallback_used = False

    if _is_hy_model(resolved_model):
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        for ref in ref_list[:20]:
            content.append({"type": "image_url", "image_url": {"url": _ref_to_uri(ref)}})
        payload: dict[str, Any] = {
            "model": resolved_model,
            "messages": [{"role": "user", "content": content}],
        }
        norm_size = normalize_image_size(raw_size, resolved_model)
        if norm_size and norm_size.lower() != "auto":
            payload["size"] = norm_size
            effective_size = norm_size
        resp = _post_json(
            f"{base_url}/wand/hunyuan-image/v35-generation",
            payload,
            api_key,
            timeout=timeout,
            label="TokenHub Hy-Image generation",
            model=resolved_model,
            retries=retries,
        )
        img_bytes, source_url = extract_image_bytes(resp, timeout, "TokenHub Hy-Image")
        reference_applied = bool(ref_list)

    elif _is_hidream_model(resolved_model):
        if ref_list:
            effective_model = (
                resolved_model if resolved_model.lower().endswith("-edit") else f"{resolved_model}-edit"
            )
            endpoint = f"{base_url}/wand/hidream-image/images/edits"
            payload = {
                "model": effective_model,
                "prompt": prompt,
                "images": [_ref_to_uri(r) for r in ref_list[:6]],
            }
        else:
            effective_model = (
                resolved_model[:-5] if resolved_model.lower().endswith("-edit") else resolved_model
            )
            endpoint = f"{base_url}/wand/hidream-image/images/generations"
            payload = {"model": effective_model, "prompt": prompt}
        norm_size = normalize_image_size(raw_size, effective_model)
        if norm_size:
            payload["size"] = norm_size
            effective_size = norm_size
        resp = _post_json(
            endpoint,
            payload,
            api_key,
            timeout=timeout,
            label="TokenHub HiDream image generation",
            model=effective_model,
            retries=retries,
        )
        img_bytes, source_url = extract_image_bytes(resp, timeout, "TokenHub HiDream")
        reference_applied = bool(ref_list)

    elif _is_seedream_model(resolved_model):
        payload = {
            "model": resolved_model,
            "prompt": prompt,
            "response_format": "url",
        }
        if ref_list:
            payload["images"] = [_ref_to_uri(r) for r in ref_list[:10]]
        norm_size = normalize_image_size(raw_size, resolved_model)
        if norm_size and norm_size.lower() != "auto":
            payload["size"] = norm_size
            effective_size = norm_size
        resp = _post_json(
            f"{base_url}/wand/si-image/generation",
            payload,
            api_key,
            timeout=timeout,
            label="TokenHub Seedream image generation",
            model=resolved_model,
            retries=retries,
        )
        img_bytes, source_url = extract_image_bytes(resp, timeout, "TokenHub Seedream")
        reference_applied = bool(ref_list)

    elif _is_minimax_model(resolved_model):
        if ref_list:
            endpoint = f"{base_url}/wand/minimax-image/edits"
            payload = {
                "model": resolved_model,
                "prompt": prompt,
                "images": [{"image_url": _ref_to_uri(r)} for r in ref_list[:16]],
                "response_format": "url",
            }
        else:
            endpoint = f"{base_url}/wand/minimax-image/generation"
            payload = {
                "model": resolved_model,
                "prompt": prompt,
                "response_format": "url",
            }
        ratio = _ratio_to_canonical(raw_size) if raw_size else None
        if ratio:
            payload["aspect_ratio"] = ratio
            payload["area"] = "2K"
            effective_size = ratio
        elif raw_size:
            norm_size = normalize_image_size(raw_size, resolved_model)
            if norm_size:
                payload["size"] = norm_size
                effective_size = norm_size
        resp = _post_json(
            endpoint,
            payload,
            api_key,
            timeout=timeout,
            label="TokenHub MiniMax image generation",
            model=resolved_model,
            retries=retries,
        )
        img_bytes, source_url = extract_image_bytes(resp, timeout, "TokenHub MiniMax")
        reference_applied = bool(ref_list)

    else:
        # OpenAI-compatible /images/edits (with refs) or /images/generations (T2I)
        norm_size = normalize_image_size(raw_size, resolved_model)
        if norm_size and norm_size.lower() != "auto":
            effective_size = norm_size
        resp = None
        if ref_list:
            fields: list[tuple[str, str]] = [
                ("model", resolved_model),
                ("prompt", prompt),
                ("n", "1"),
            ]
            if effective_size:
                fields.append(("size", effective_size))
            file_field = "image" if len(ref_list) == 1 else "image[]"
            files = []
            for ref in ref_list:
                raw_ref, fname, mime = _ref_to_bytes_and_name(ref, timeout)
                files.append((file_field, fname, raw_ref, mime))
            body, content_type = _build_multipart_form(fields, files)
            try:
                resp = _http_post(
                    f"{base_url}/images/edits",
                    body,
                    {
                        "Authorization": f"Bearer {api_key}",
                        "Content-Type": content_type,
                    },
                    timeout=timeout,
                    label="OpenAI-compatible image edit",
                    model=resolved_model,
                    retries=retries,
                )
                reference_applied = True
            except ImageAPIError as exc:
                if _looks_edit_unsupported(exc):
                    fallback_used = True
                    reference_applied = False
                else:
                    raise

        if resp is None:
            payload = {
                "model": resolved_model,
                "prompt": prompt,
                "n": 1,
            }
            if effective_size:
                payload["size"] = effective_size
            if not resolved_model.lower().startswith("gpt-image"):
                payload["response_format"] = "b64_json"
            resp = _post_json(
                f"{base_url}/images/generations",
                payload,
                api_key,
                timeout=timeout,
                label="OpenAI-compatible image generation",
                model=resolved_model,
                retries=retries,
            )
        img_bytes, source_url = extract_image_bytes(resp, timeout, "OpenAI-compatible image")

    width, height = probe_image_dimensions(img_bytes)
    image_valid = bool(img_bytes) and (width is None or (width > 0 and height and height > 0))
    out_path = output.expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(img_bytes)

    return {
        "ok": True,
        "image_valid": image_valid,
        "output_path": str(out_path),
        "model": effective_model,
        "provider": provider,
        "mode": "image_edit" if reference_applied else "prompt_only",
        "size": effective_size,
        "actual_width": width,
        "actual_height": height,
        "bytes": len(img_bytes),
        "reference_count": len(ref_list),
        "reference_applied": reference_applied,
        "fallback_used": fallback_used,
        "source_url": source_url,
        "error": None,
    }


def _default_timeout() -> float:
    raw = os.environ.get("TOKENHUB_IMAGE_TIMEOUT") or os.environ.get("OPENAI_IMAGE_TIMEOUT") or "300"
    try:
        return max(30.0, float(raw))
    except ValueError:
        return 300.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="AdMuse Image & Playable standalone CLI for TokenHub and OpenAI-compatible T2I / multi-ref I2I."
    )
    parser.add_argument("--prompt", required=True, help="Image generation or editing prompt")
    parser.add_argument("-o", "--output", type=Path, required=True, help="Output image file path")
    parser.add_argument(
        "--aspect-ratio",
        "--size",
        dest="aspect_ratio",
        default="",
        help="Aspect ratio (e.g. 1:1, 3:4, 4:3, 16:9, 9:16, 2:1) or WxH size",
    )
    parser.add_argument(
        "--ref",
        action="append",
        default=[],
        help="Reference image local file path or URL (repeatable for multi-ref I2I)",
    )
    parser.add_argument(
        "--model",
        default="",
        help="Image model ID (defaults to TOKENHUB_IMAGE_MODEL or hy-image-v3.5-preview / gpt-image-1)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=_default_timeout(),
        help="HTTP timeout in seconds (default: 300)",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=2,
        help="Automatic retry count on HTTP 429 rate limits (default: 2)",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Emit structured JSON receipt to stdout",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        receipt = generate_image(
            prompt=args.prompt,
            output=args.output,
            aspect_ratio=args.aspect_ratio,
            refs=args.ref,
            model=args.model,
            timeout=args.timeout,
            retries=args.retries,
        )
        if args.as_json:
            print(json.dumps(receipt, ensure_ascii=False, indent=2))
        else:
            dims = (
                f"{receipt['actual_width']}x{receipt['actual_height']}"
                if receipt["actual_width"] and receipt["actual_height"]
                else "unknown"
            )
            print(
                f"[tokenhub_image] OK -> {receipt['output_path']} "
                f"({dims}, model={receipt['model']}, provider={receipt['provider']}, "
                f"refs={receipt['reference_count']}, applied={receipt['reference_applied']})"
            )
        return 0
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "ok": False,
            "image_valid": False,
            "output_path": str(args.output.expanduser().resolve()),
            "model": args.model or "",
            "provider": "",
            "mode": "prompt_only",
            "size": args.aspect_ratio or "",
            "actual_width": None,
            "actual_height": None,
            "bytes": 0,
            "reference_count": len(args.ref or []),
            "reference_applied": False,
            "fallback_used": False,
            "source_url": "",
            "error": str(exc),
        }
        if args.as_json:
            print(json.dumps(err_payload, ensure_ascii=False, indent=2))
        else:
            print(f"[tokenhub_image] ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

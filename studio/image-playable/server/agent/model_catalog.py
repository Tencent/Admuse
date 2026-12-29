"""OpenAI-compatible model catalog fetched from `/v1/models` with 5-min cache."""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

from openai import OpenAI

from server.config import (
    DEFAULT_IMAGE_MODEL,
    DEFAULT_LLM_MODEL,
    env,
    resolve_openai_api_key,
    resolve_openai_base_url,
)

logger = logging.getLogger("adcreativebuddy.model_catalog")

_CACHE_TTL = 300.0
_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"ts": 0.0, "data": None}


_IMAGE_PATTERNS = (
    re.compile(r"image|dall-e|hidream|seedream|wand-vega", re.IGNORECASE),
    re.compile(r"\bmj\b|midjourney|flux|\bsd\b|stable[- ]?diffusion", re.IGNORECASE),
    re.compile(r"\bimg\b", re.IGNORECASE),
)
_LLM_PATTERNS = (
    re.compile(r"gemini(?!.*image)", re.IGNORECASE),
    re.compile(r"gpt-(?!image)", re.IGNORECASE),
    re.compile(r"claude", re.IGNORECASE),
    re.compile(r"hunyuan|^hy[0-9]|hy[- ]?llm|hy[- ]?chat|hy[- ]?vision", re.IGNORECASE),
    re.compile(r"deepseek|glm-|kimi-|minimax-m|mimo-|step-|qwen|llama|mistral|yi-|baichuan", re.IGNORECASE),
    re.compile(r"flash|turbo|chat|instruct|pro\b|opus|sonnet|haiku|mini\b", re.IGNORECASE),
)
_VIDEO_PATTERNS = (re.compile(r"video|v2v|t2v|sora", re.IGNORECASE),)
_AUDIO_PATTERNS = (re.compile(r"speech|tts|voice|music|asr|simulmt|whisper", re.IGNORECASE),)
_EMBED_PATTERNS = (re.compile(r"embed|rerank", re.IGNORECASE),)


def _classify(model_id: str) -> str:
    for p in _IMAGE_PATTERNS:
        if p.search(model_id):
            return "image"
    for p in _VIDEO_PATTERNS:
        if p.search(model_id):
            return "video"
    for p in _AUDIO_PATTERNS:
        if p.search(model_id):
            return "audio"
    for p in _EMBED_PATTERNS:
        if p.search(model_id):
            return "embedding"
    for p in _LLM_PATTERNS:
        if p.search(model_id):
            return "llm"
    return "other"


def _fetch_from_gateway() -> list[dict[str, Any]]:
    api_key = resolve_openai_api_key()
    if not api_key:
        logger.warning("model_catalog.no_api_key")
        return []
    client = OpenAI(
        api_key=api_key,
        base_url=resolve_openai_base_url(),
        timeout=15.0,
    )
    try:
        resp = client.models.list()
    except Exception:
        logger.exception("model_catalog.list_fail")
        return []
    out: list[dict[str, Any]] = []
    for m in resp.data:
        out.append({"id": m.id, "category": _classify(m.id)})
    out.sort(key=lambda x: (x["category"], x["id"].lower()))
    return out


def list_models(force_refresh: bool = False) -> dict[str, Any]:
    now = time.time()
    with _cache_lock:
        cached = _cache["data"]
        if (not force_refresh) and cached and (now - _cache["ts"] < _CACHE_TTL):
            return cached

    models = _fetch_from_gateway()
    data = {
        "models": models,
        "defaults": {
            "llm": (
                env("TOKENHUB_MODEL")
                or env("OPENAI_MODEL")
                or env("CODEBUDDY_MODEL")
                or DEFAULT_LLM_MODEL
            ),
            "image": (
                env("TOKENHUB_IMAGE_MODEL")
                or env("OPENAI_IMAGE_MODEL")
                or DEFAULT_IMAGE_MODEL
            ),
        },
        "ts": now,
    }
    with _cache_lock:
        _cache["ts"] = now
        _cache["data"] = data
    return data


def validate_model(model_id: str, category: str | None = None) -> bool:
    data = list_models()
    models = data.get("models") or []
    if not models:
        return True
    for m in models:
        if m["id"] == model_id and (category is None or m["category"] == category):
            return True
    return False

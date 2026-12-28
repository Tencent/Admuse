"""Server-configurable model catalog per role (agent / image / video / vision).

Config file: `config/models.json` (overridable via ADCREATIVEBUDDY_MODEL_CONFIG).
Defaults to Tencent Cloud TokenHub models (`hy4` / `hy4-flash` / `hy-image-v3.5-preview`),
with per-role env var overrides (`TOKENHUB_*` and OpenAI-compatible `OPENAI_*`).
"""
from __future__ import annotations

import json
import logging
import re
import threading
from pathlib import Path
from typing import Any

from server.config import (
    DEFAULT_FAST_LLM_MODEL,
    DEFAULT_IMAGE_MODEL,
    DEFAULT_LLM_MODEL,
    DEFAULT_VISION_MODEL,
    REPO_ROOT,
    env,
)

logger = logging.getLogger("adcreativebuddy.model_config")

_DEFAULT_ROLES: dict[str, dict[str, Any]] = {
    "agent": {
        "label": "主 Agent（LLM）",
        "description": "负责理解需求、调用工具、组织最终回复的对话模型",
        "models": [DEFAULT_LLM_MODEL, "auto", DEFAULT_FAST_LLM_MODEL],
        "default": DEFAULT_LLM_MODEL,
    },
    "image": {
        "label": "生图",
        "description": "skill 生成与编辑图片时使用的图像模型",
        "models": [
            DEFAULT_IMAGE_MODEL,
            "hidream-image-o1-1.5",
            "seedream-image-v5.5",
            "minimax-image-h3",
        ],
        "default": DEFAULT_IMAGE_MODEL,
    },
    "video": {
        "label": "生视频",
        "description": "视频生成能力暂未启用（预留扩展位）",
        "models": [],
        "default": "",
    },
    "vision": {
        "label": "多模态理解",
        "description": "视觉分析（参考图/商品图理解）使用的多模态模型",
        "models": [DEFAULT_VISION_MODEL, "hy-vision-2.0-instruct"],
        "default": DEFAULT_VISION_MODEL,
    },
}

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {"mtime": None, "path": None, "data": None}


def config_path() -> Path:
    return Path(env("ADCREATIVEBUDDY_MODEL_CONFIG") or str(REPO_ROOT / "config" / "models.json"))


def _normalize(data: Any) -> dict[str, Any]:
    roles_in = (data or {}).get("roles") if isinstance(data, dict) else None
    if not isinstance(roles_in, dict):
        roles_in = {}
    roles_out: dict[str, dict[str, Any]] = {}
    for role, fallback in _DEFAULT_ROLES.items():
        raw = roles_in.get(role) if isinstance(roles_in.get(role), dict) else {}
        if "models" in raw and isinstance(raw.get("models"), list):
            models = [str(m).strip() for m in raw["models"] if str(m).strip()]
        else:
            models = list(fallback["models"])
        default = str(raw.get("default") or "").strip()
        if models and default not in models:
            default = models[0]
        elif not models:
            default = ""
        roles_out[role] = {
            "label": str(raw.get("label") or fallback["label"]),
            "description": str(raw.get("description") or fallback["description"]),
            "models": models,
            "default": default,
        }
    confirm = (data or {}).get("confirm_before_use", True) if isinstance(data, dict) else True
    return {"roles": roles_out, "confirm_before_use": bool(confirm)}


def load_model_config() -> dict[str, Any]:
    path = config_path()
    try:
        mtime = path.stat().st_mtime if path.exists() else None
    except OSError:
        mtime = None
    with _cache_lock:
        if _cache["data"] is not None and _cache["mtime"] == mtime and _cache["path"] == str(path):
            return _cache["data"]
    data: Any = {}
    if mtime is not None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            logger.exception("model_config.load_fail · path=%s", path)
    normalized = _normalize(data)
    with _cache_lock:
        _cache.update(mtime=mtime, path=str(path), data=normalized)
    return normalized


def roles() -> dict[str, dict[str, Any]]:
    return load_model_config()["roles"]


def confirm_before_use() -> bool:
    return bool(load_model_config().get("confirm_before_use", True))


def role_models(role: str) -> list[str]:
    return list((roles().get(role) or {}).get("models") or [])


def role_default(role: str) -> str:
    env_override = {
        "agent": env("TOKENHUB_MODEL") or env("OPENAI_MODEL") or env("CODEBUDDY_MODEL"),
        "image": env("TOKENHUB_IMAGE_MODEL") or env("OPENAI_IMAGE_MODEL"),
        "vision": env("TOKENHUB_VISION_MODEL") or env("OPENAI_VISION_MODEL"),
    }.get(role, "")
    if env_override:
        return env_override
    return str((roles().get(role) or {}).get("default") or "")


def resolve_model(role: str, requested: str = "") -> str:
    """Resolve requested model against config; allow explicit env overrides."""
    models = role_models(role)
    req = (requested or "").strip()
    if req and (not models or req in models):
        return req
    default = role_default(role)
    if default:
        return default
    return models[0] if models else req


# ── Main Agent auto routing ───────────────────────────────────
AUTO_MODEL_VALUES = {"auto", "自动", "自动路由"}
_COMPLEX_RE = re.compile(
    r"(代码|实现|重构|架构|编写|生成.{0,8}(页面|html|游戏|脚本)|"
    r"html|css|javascript|typescript|python|unity|luna|解包|逆向|调试|bug|debug|"
    r"算法|接口|函数|组件|迁移|改造|试玩|playable|steering|交互)",
    re.I,
)
_SIMPLE_RE = re.compile(
    r"(查一下|看一下|读一下|列出|统计|下载|执行|运行|告诉我|帮我查|搜索|找一个|"
    r"\b(echo|ls|cat|curl|grep|find)\b)",
    re.I,
)


def _strong_and_fast_models(models: list[str]) -> tuple[str, str]:
    concrete = [m for m in models if m not in AUTO_MODEL_VALUES]
    override = (
        env("TOKENHUB_MODEL") or env("OPENAI_MODEL") or env("CODEBUDDY_MODEL") or ""
    ).strip()
    if override and override not in AUTO_MODEL_VALUES:
        strong = override
    else:
        strong = concrete[0] if concrete else DEFAULT_LLM_MODEL
    fast = next((m for m in concrete if "flash" in m.lower() or "mini" in m.lower()), strong)
    return strong, fast


def route_agent_model(
    requested: str,
    user_text: str = "",
    last_tool_count: int = 0,
) -> tuple[str, str]:
    """Return (resolved_model, route_reason)."""
    models = role_models("agent")
    req = (requested or "").strip()
    if req and req not in AUTO_MODEL_VALUES:
        return resolve_model("agent", req), "explicit"
    if not req:
        default = role_default("agent")
        if default and default not in AUTO_MODEL_VALUES:
            return default, "default"
    if "auto" not in models and req not in AUTO_MODEL_VALUES:
        return resolve_model("agent", req), "auto-not-configured"

    strong, fast = _strong_and_fast_models(models)
    text = user_text or ""
    chosen, reason = strong, "auto:default"
    if _COMPLEX_RE.search(text) or len(text) >= 200:
        chosen, reason = strong, "auto:complex"
    elif last_tool_count >= 20:
        chosen, reason = fast, f"auto:tool-heavy({last_tool_count})"
    elif len(text) <= 80 and _SIMPLE_RE.search(text):
        chosen, reason = fast, "auto:simple"
    return chosen, reason

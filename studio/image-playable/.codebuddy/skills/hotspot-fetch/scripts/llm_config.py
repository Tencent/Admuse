"""LLM 接入配置：判定、类目映射、爆点解析共用同一份凭据解析。

解析顺序（高 → 低）
-------------------
1. ``DR_LLM_BASE_URL`` / ``DR_LLM_API_KEY`` 环境变量
2. ``~/.config/adcreative/llm.env``（后台页写入，600 权限，不入库）
3. ``TOKENHUB_API_KEY`` / ``TOKENHUB_BASE_URL``（默认 ``https://tokenhub.tencentmaas.com/v1``）
4. ``OPENAI_API_KEY`` / ``OPENAI_BASE_URL``（OpenAI 兼容回退）
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

ENV_BASE = "DR_LLM_BASE_URL"
ENV_KEY = "DR_LLM_API_KEY"
ENV_MODEL = "DR_LLM_MODEL"
DEFAULT_TOKENHUB_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "hy4-flash"

#: 后台页可写的用户级配置文件（600 权限），内容是 KEY=VALUE 三行
USER_ENV_FILE = Path.home() / ".config" / "adcreative" / "llm.env"
#: 可选扩展 env 文件（默认不指向系统固定路径）
PLATFORM_ENV_FILE: Path | None = (
    Path(os.environ["ADCREATIVEBUDDY_LLM_ENV_FILE"])
    if os.environ.get("ADCREATIVEBUDDY_LLM_ENV_FILE")
    else None
)

_KEYS = (ENV_BASE, ENV_KEY, ENV_MODEL)


def _parse_env_file(path: Path | None) -> dict[str, str]:
    """读 ``KEY=VALUE`` 文件，容忍引号、行尾空白与注释。"""
    out: dict[str, str] = {}
    if path is None:
        return out
    try:
        if not path.is_file():
            return out
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            if key in _KEYS:
                out[key] = value.strip().strip("\"'").rstrip("\r")
    except OSError:
        return {}
    return out


def _env_model_override() -> str:
    for name in (ENV_MODEL, "TOKENHUB_HOTSPOT_MODEL", "TOKENHUB_MODEL"):
        val = (os.environ.get(name) or "").strip()
        if val:
            return val
    return ""


def resolve() -> tuple[str, str, str, str]:
    """返回 ``(base_url, api_key, model, source)``；缺失的项为空串。"""
    base = (os.environ.get(ENV_BASE) or "").strip().rstrip("/")
    key = (os.environ.get(ENV_KEY) or "").strip()
    model = _env_model_override()
    source = ""
    if base and key:
        source = "env"
    else:
        for path, label in ((USER_ENV_FILE, "user_file"), (PLATFORM_ENV_FILE, "platform_env")):
            if base and key:
                break
            values = _parse_env_file(path)
            if not values:
                continue
            if not base:
                base = (values.get(ENV_BASE) or "").strip().rstrip("/")
            if not key:
                key = (values.get(ENV_KEY) or "").strip()
            if not model:
                model = (values.get(ENV_MODEL) or "").strip()
            if base and key and not source:
                source = label

    if not key:
        th_key = (os.environ.get("TOKENHUB_API_KEY") or "").strip()
        if th_key:
            key = th_key
            if not base:
                base = (
                    os.environ.get("TOKENHUB_BASE_URL")
                    or os.environ.get("OPENAI_BASE_URL")
                    or DEFAULT_TOKENHUB_BASE_URL
                ).strip().rstrip("/")
            if not source:
                source = "tokenhub_env"

    if not key:
        openai_key = (os.environ.get("OPENAI_API_KEY") or "").strip()
        if openai_key:
            key = openai_key
            if not base:
                base = (
                    os.environ.get("TOKENHUB_BASE_URL")
                    or os.environ.get("OPENAI_BASE_URL")
                    or DEFAULT_OPENAI_BASE_URL
                ).strip().rstrip("/")
            if not model:
                model = (os.environ.get("OPENAI_MODEL") or "").strip()
            if not source:
                source = "openai_env"

    return base, key, model or DEFAULT_MODEL, source


def base_url() -> str:
    return resolve()[0]


def api_key() -> str:
    return resolve()[1]


def model_name(default: str = "") -> str:
    """模型名：专用变量 > 解析结果 > 调用方默认值 > hy4-flash。"""
    explicit = _env_model_override()
    if explicit:
        return explicit
    resolved = resolve()[2]
    if resolved and resolved != DEFAULT_MODEL:
        return resolved
    return (default or "").strip() or DEFAULT_MODEL


def require() -> tuple[str, str]:
    """判定/映射入口用：缺配置时抛出**可指导修复**的错误。"""
    base, key, _model, _source = resolve()
    if not (base and key):
        raise RuntimeError(
            "未配置 LLM：请设置 TOKENHUB_API_KEY（或 OPENAI_API_KEY / DR_LLM_API_KEY），"
            f"或在 /ops/hotspot 的「LLM 接入」里填写（写入 {USER_ENV_FILE}）。"
        )
    return base, key


def status() -> dict[str, Any]:
    """对外展示用：只回是否已配置、来源与地址，**绝不回显 API Key**。"""
    base, key, model, source = resolve()
    return {
        "configured": bool(base and key),
        "source": source,
        "base_url": base,
        "model": model,
        "key_set": bool(key),
        "user_env_file": str(USER_ENV_FILE),
        "user_env_file_exists": USER_ENV_FILE.is_file(),
        "platform_env_file": str(PLATFORM_ENV_FILE) if PLATFORM_ENV_FILE else "",
        "platform_env_file_exists": bool(PLATFORM_ENV_FILE and PLATFORM_ENV_FILE.is_file()),
    }


def save(base: str = "", key: str = "", model: str = "") -> dict[str, Any]:
    """写入用户级配置文件（600 权限），并刷新当前进程的环境变量。

    空字符串表示「沿用现有值」；要清除整份配置请用 :func:`clear`。
    """
    current = _parse_env_file(USER_ENV_FILE)
    merged = {
        ENV_BASE: (base or current.get(ENV_BASE) or "").strip().rstrip("/"),
        ENV_KEY: (key or current.get(ENV_KEY) or "").strip(),
        ENV_MODEL: (model or current.get(ENV_MODEL) or "").strip(),
    }
    if not merged[ENV_BASE]:
        merged[ENV_BASE] = (os.environ.get(ENV_BASE) or "").strip().rstrip("/")
    if not merged[ENV_KEY]:
        merged[ENV_KEY] = (os.environ.get(ENV_KEY) or "").strip()
    if not merged[ENV_MODEL]:
        merged[ENV_MODEL] = (os.environ.get(ENV_MODEL) or "").strip()

    target = USER_ENV_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    lines = ["# ad-creative-agent · LLM 接入配置（600，勿入库）"]
    lines += [f"{k}={merged[k]}" for k in _KEYS if merged[k]]
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
    os.replace(tmp, target)

    for k in _KEYS:
        if merged[k]:
            os.environ[k] = merged[k]
    return status()


def clear() -> dict[str, Any]:
    """删除用户级配置文件与进程内环境变量（TOKENHUB/OPENAI 环境变量仍作为兜底）。"""
    try:
        USER_ENV_FILE.unlink(missing_ok=True)
    except OSError:
        pass
    for k in _KEYS:
        os.environ.pop(k, None)
    return status()

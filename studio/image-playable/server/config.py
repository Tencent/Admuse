"""Centralized configuration driven by environment variables and safe defaults.

Environment variable conventions:
  - TOKENHUB_*         Primary Tencent Cloud TokenHub single-key configuration
  - OPENAI_*           OpenAI-compatible fallback & per-capability overrides
  - ADCREATIVEBUDDY_*  Platform paths, server settings, and feature switches
  - SANDBOX_MODE       "local" (default, per-session isolated workspace + process group)
                       or "ags" (remote Tencent Cloud AGS / E2B sandbox)
  - E2B_* / AGS_*      Optional remote sandbox configuration (required only when SANDBOX_MODE=ags)
  - COS_*              Optional Tencent Cloud COS object storage (local disk fallback by default)
"""
from __future__ import annotations

import os
import socket
from pathlib import Path
from urllib.parse import urlparse


def env(key: str, default: str = "") -> str:
    return (os.environ.get(key) or default).strip()


def env_first(keys: tuple[str, ...], default: str = "") -> str:
    for key in keys:
        val = (os.environ.get(key) or "").strip()
        if val:
            return val
    return default


REPO_ROOT = Path(__file__).resolve().parents[1]
STATIC_DIR = REPO_ROOT / "static"
SKILLS_DIR = REPO_ROOT / ".codebuddy" / "skills"
SUBAGENTS_DIR = REPO_ROOT / ".codebuddy" / "agents"
LOGS_DIR = REPO_ROOT / "logs"

_DATA_ROOT_RAW = env("ADCREATIVEBUDDY_DATA_ROOT")
DATA_ROOT = Path(_DATA_ROOT_RAW).expanduser().resolve() if _DATA_ROOT_RAW else None


def data_root() -> Path | None:
    raw = env("ADCREATIVEBUDDY_DATA_ROOT")
    return Path(raw).expanduser().resolve() if raw else None


def data_path(name: str, default: Path) -> Path:
    """Resolve a subpath under ADCREATIVEBUDDY_DATA_ROOT, or fallback to default."""
    root = data_root()
    return (root / name) if root else default


SESSIONS_DIR = Path(
    env("ADCREATIVEBUDDY_SESSIONS_DIR")
    or str(data_path("sessions", REPO_ROOT / "var" / "sessions"))
)
UPLOADS_DIR = Path(
    env("ADCREATIVEBUDDY_UPLOADS_DIR")
    or str(data_path("uploads", REPO_ROOT / "var" / "uploads"))
)
USERS_DB_PATH = Path(
    env("AUTH_USERS_DB")
    or str(data_path("state/users.db", REPO_ROOT / "var" / "users.db"))
)

COS_DEFAULTS = {
    "bucket": env("COS_BUCKET", ""),
    "region": env("COS_REGION", ""),
    "key_prefix": env("COS_KEY_PREFIX", "adcreativebuddy/outputs"),
}

AGENT_KERNEL = "codebuddy"
SKILL_PROMPT_MAX_CHARS = int(env("ADCREATIVEBUDDY_SKILL_PROMPT_MAX_CHARS", "60000"))

DEFAULT_TOKENHUB_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
DEFAULT_TOKENHUB_INTL_BASE_URL = "https://tokenhub-intl.tencentmaas.com/v1"
DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"

DEFAULT_LLM_MODEL = "hy4"
DEFAULT_FAST_LLM_MODEL = "hy4-flash"
DEFAULT_IMAGE_MODEL = "hy-image-v3.5-preview"
DEFAULT_VISION_MODEL = "hy4"
DEFAULT_HOTSPOT_MODEL = "hy4-flash"
DEFAULT_MEMORY_WRITER_MODEL = "hy4-flash"
DEFAULT_TTS_MODEL = "minimax-speech-2.8-turbo"

TOKENHUB_CONSOLE_URL = "https://console.cloud.tencent.com/tokenhub"
TOKENHUB_APIKEY_URL = "https://console.cloud.tencent.com/tokenhub/apikey"


def is_tokenhub_base_url(base_url: str) -> bool:
    """Return True if base_url points to Tencent Cloud TokenHub (China or Intl)."""
    raw = (base_url or "").strip().lower()
    if not raw:
        return False
    host = (urlparse(raw).hostname or raw).lower()
    return any(
        token in host
        for token in (
            "tencentmaas.com",
            "tencentmaas.cn",
            "tencentcloudmaas.com",
            "tencentcloudmaas.tech",
            "tokenhub",
        )
    )


def _read_env_file_map(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    out: dict[str, str] = {}
    try:
        for raw in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            out[k.strip().lower()] = v.strip().strip("'").strip('"')
    except OSError:
        return {}
    return out


def _read_env_file_key(path: Path, keys: tuple[str, ...]) -> str:
    values = _read_env_file_map(path)
    if not values:
        return ""
    for k in keys:
        val = values.get(k.lower(), "")
        if val:
            return val
    return ""


def _resolve_var(key: str, default: str = "") -> str:
    val = env(key)
    if val:
        return val
    val = _read_env_file_key(REPO_ROOT / ".env", (key,))
    return val or default


def _resolve_first(keys: tuple[str, ...]) -> str:
    for k in keys:
        val = env(k)
        if val:
            return val
    return _read_env_file_key(REPO_ROOT / ".env", keys)


def resolve_api_key(*override_envs: str) -> str:
    """Resolve unified API key: per-role override > TOKENHUB_API_KEY > OPENAI_API_KEY."""
    keys = tuple([k for k in override_envs if k] + ["TOKENHUB_API_KEY", "OPENAI_API_KEY"])
    return _resolve_first(keys)


def resolve_base_url(*override_envs: str) -> str:
    """Resolve unified base URL with TokenHub default and seamless OpenAI fallback.

    Order:
      1. Explicit per-role override env(s)
      2. TOKENHUB_BASE_URL
      3. OPENAI_BASE_URL
      4. Default: TokenHub (`https://tokenhub.tencentmaas.com/v1`) whenever
         TOKENHUB_API_KEY is set or no OPENAI_API_KEY is set; otherwise OpenAI
         (`https://api.openai.com/v1`) when user configured only OPENAI_API_KEY.
    """
    keys = tuple([k for k in override_envs if k] + ["TOKENHUB_BASE_URL", "OPENAI_BASE_URL"])
    explicit = _resolve_first(keys)
    if explicit:
        return explicit.rstrip("/")
    has_tokenhub_key = bool(_resolve_first(("TOKENHUB_API_KEY",)))
    has_openai_key = bool(_resolve_first(("OPENAI_API_KEY",)))
    if has_openai_key and not has_tokenhub_key:
        return DEFAULT_OPENAI_BASE_URL
    return DEFAULT_TOKENHUB_BASE_URL


def resolve_role_api_key(role: str = "agent") -> str:
    """Resolve API key for a capability role (agent | vision | image | tts)."""
    overrides = {
        "vision": ("TOKENHUB_VISION_API_KEY", "OPENAI_VISION_API_KEY"),
        "image": (
            "TOKENHUB_IMAGE_API_KEY",
            "OPENAI_IMAGE_API_KEY",
            "ADCREATIVEBUDDY_IMAGE_API_KEY",
        ),
        "tts": (
            "TOKENHUB_TTS_API_KEY",
            "ADCREATIVEBUDDY_TTS_API_KEY",
            "FORGE_TTS_API_KEY",
        ),
    }.get(role, ())
    return resolve_api_key(*overrides)


def resolve_role_base_url(role: str = "agent") -> str:
    """Resolve base URL for a capability role (agent | vision | image | tts)."""
    overrides = {
        "vision": ("TOKENHUB_VISION_BASE_URL", "OPENAI_VISION_BASE_URL"),
        "image": (
            "TOKENHUB_IMAGE_BASE_URL",
            "OPENAI_IMAGE_BASE_URL",
            "ADCREATIVEBUDDY_IMAGE_BASE_URL",
        ),
        "tts": ("TOKENHUB_TTS_BASE_URL",),
    }.get(role, ())
    return resolve_base_url(*overrides)


def resolve_openai_api_key(override_env: str = "") -> str:
    """Backward-compatible wrapper around resolve_api_key()."""
    if override_env == "OPENAI_IMAGE_API_KEY":
        return resolve_role_api_key("image")
    if override_env == "OPENAI_VISION_API_KEY":
        return resolve_role_api_key("vision")
    return resolve_api_key(override_env) if override_env else resolve_api_key()


def resolve_openai_base_url(override_env: str = "") -> str:
    """Backward-compatible wrapper around resolve_base_url()."""
    if override_env == "OPENAI_IMAGE_BASE_URL":
        return resolve_role_base_url("image")
    if override_env == "OPENAI_VISION_BASE_URL":
        return resolve_role_base_url("vision")
    return resolve_base_url(override_env) if override_env else resolve_base_url()


def cos_ready() -> bool:
    return bool(env("COS_SECRET_ID") and env("COS_SECRET_KEY") and env("COS_BUCKET"))


# ── Deployment Mode: SANDBOX_MODE = local (default) | ags ─────

def sandbox_mode() -> str:
    """Return active sandbox mode: 'local' (default) or 'ags'."""
    raw = _resolve_var("SANDBOX_MODE", "local").strip().lower()
    if raw in ("ags", "e2b", "remote"):
        return "ags"
    return "local"


def is_local_mode() -> bool:
    return sandbox_mode() == "local"


def is_ags_mode() -> bool:
    return sandbox_mode() == "ags"


def _server_port() -> str:
    explicit_port = env("ADCREATIVEBUDDY_PORT") or env("PORT")
    if explicit_port and explicit_port.isdigit():
        return explicit_port
    event_base = env("ADCREATIVEBUDDY_EVENT_BASE", "http://127.0.0.1:8080")
    tail = event_base.rsplit("/", 1)[-1]
    if ":" in tail:
        candidate = tail.rsplit(":", 1)[-1].split("/", 1)[0]
        if candidate.isdigit():
            return candidate
    return "8080"


def _detect_host_ip() -> str:
    """Best-effort LAN IP detection for remote AGS sandbox callbacks."""
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.connect(("8.8.8.8", 80))
            ip = sock.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
        finally:
            sock.close()
    except OSError:
        pass
    return "127.0.0.1"


def callback_base() -> str:
    """Host FastAPI base URL for MCP / LLM proxy callbacks.

    In local mode, always defaults to http://127.0.0.1:<port> without network probing.
    In AGS mode, uses AGS_CALLBACK_BASE if set, otherwise detects host LAN IP.
    """
    explicit = _resolve_var("AGS_CALLBACK_BASE")
    if explicit:
        return explicit.rstrip("/")
    port = _server_port()
    if is_local_mode():
        return f"http://127.0.0.1:{port}"
    return f"http://{_detect_host_ip()}:{port}"


# Keep backward-compatible name for internal callers
ags_callback_base = callback_base


def ags_cli_bundle() -> str:
    """Optional host path to a single-file codebuddy-headless.js bundle for AGS upload."""
    explicit = _resolve_var("AGS_CLI_BUNDLE")
    if explicit and Path(explicit).is_file():
        return explicit
    return ""


def ags_transcript_dir() -> Path:
    """Host directory for persisted CLI transcripts (.jsonl)."""
    d = Path(
        env("AGS_TRANSCRIPT_DIR")
        or str(data_path("state/ags_transcripts", REPO_ROOT / "var" / "ags_transcripts"))
    )
    d.mkdir(parents=True, exist_ok=True)
    return d


def ags_config() -> dict:
    timeout_raw = _resolve_var("AGS_TIMEOUT", "1800")
    try:
        timeout = max(60, int(timeout_raw))
    except ValueError:
        timeout = 1800
    llm_proxy_raw = _resolve_var("AGS_LLM_PROXY", "1").lower()
    return {
        "mode": sandbox_mode(),
        "domain": _resolve_var("E2B_DOMAIN", ""),
        "api_key": _resolve_var("E2B_API_KEY", ""),
        "template": _resolve_var("E2B_TEMPLATE", ""),
        "timeout": timeout,
        "cli_bundle": ags_cli_bundle(),
        "callback_base": callback_base(),
        "llm_proxy": llm_proxy_raw not in ("0", "false", "no", "off"),
    }


def ags_ready() -> bool:
    cfg = ags_config()
    return bool(cfg["api_key"].startswith("e2b_") and cfg["template"])


def require_ags_config() -> None:
    """Validate remote AGS/E2B configuration (only invoked when SANDBOX_MODE=ags)."""
    cfg = ags_config()
    if not cfg["api_key"].startswith("e2b_"):
        raise RuntimeError(
            "AGS/E2B 未配置：E2B_API_KEY 必须存在且以 e2b_ 开头"
            "（请在环境变量或 .env 中配置 E2B_API_KEY / E2B_TEMPLATE，或切换 SANDBOX_MODE=local）"
        )
    if not cfg["template"]:
        raise RuntimeError(
            "AGS/E2B 未配置：缺少 E2B_TEMPLATE（沙箱模板 ID）"
        )

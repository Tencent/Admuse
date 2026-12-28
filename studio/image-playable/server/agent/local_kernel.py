"""Local CodeBuddy CLI kernel adapter with per-session workspace and process-group isolation.

Active by default when SANDBOX_MODE=local (the default).
Provides:
  - Per-session workspace directory under `$ADCREATIVEBUDDY_DATA_ROOT/workspaces/<uid>/<sid>/{work,outputs,downloads,tmp}`
    with strict `.resolve().relative_to()` path-traversal guards.
  - Public `@tencent-ai/codebuddy-code` CLI discovery (ADCREATIVEBUDDY_CLI_BIN / CODEBUDDY_BIN /
    PATH `codebuddy` / node + `codebuddy-headless.js` in local or global node_modules).
  - Dedicated POSIX process group (`start_new_session=True`) and `kill_process_group()` via `os.killpg()`.
  - Host secret stripping so raw API keys stay on the host and CLI calls go through the per-turn LLM proxy.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from server.config import REPO_ROOT, data_path, env, is_local_mode

REMOTE_WORKSPACE = "/workspace"
REMOTE_MCP_JSON = "/workspace/.codebuddy/mcp.json"

#: Sensitive host environment variables stripped from every local CLI/script subprocess.
SENSITIVE_HOST_ENV_KEYS = (
    "TOKENHUB_API_KEY",
    "TOKENHUB_VISION_API_KEY",
    "TOKENHUB_IMAGE_API_KEY",
    "TOKENHUB_TTS_API_KEY",
    "OPENAI_API_KEY",
    "OPENAI_VISION_API_KEY",
    "OPENAI_IMAGE_API_KEY",
    "CODEBUDDY_API_KEY",
    "ADCREATIVEBUDDY_IMAGE_API_KEY",
    "ADCREATIVEBUDDY_TTS_API_KEY",
    "FORGE_TTS_API_KEY",
    "ANTHROPIC_API_KEY",
    "DR_LLM_API_KEY",
    "COS_SECRET_ID",
    "COS_SECRET_KEY",
    "E2B_API_KEY",
    "DATA_API_TOKEN",
    "DEEP_RESEARCH_HOTPAT_TOKEN",
    "AUTH_BOOTSTRAP_PASSWORD",
)


def local_enabled() -> bool:
    return is_local_mode()


def _node_bin() -> str:
    return shutil.which("node") or "node"


def _npm_global_roots() -> list[Path]:
    roots: list[Path] = []
    npm_bin = shutil.which("npm")
    if npm_bin:
        try:
            res = subprocess.run(
                [npm_bin, "root", "-g"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                roots.append(Path(res.stdout.strip()))
        except Exception:
            pass
    for fallback in (
        Path("/usr/local/lib/node_modules"),
        Path("/usr/lib/node_modules"),
        Path.home() / ".npm-global" / "lib" / "node_modules",
    ):
        if fallback not in roots:
            roots.append(fallback)
    return roots


def _headless_candidates() -> list[Path]:
    rel_paths = (
        Path("@tencent-ai/codebuddy-code/dist/codebuddy-headless.js"),
        Path("@tencent-ai/agent-sdk/cli/dist/codebuddy-headless.js"),
    )
    roots = [
        REPO_ROOT / "node_modules",
        Path.cwd() / "node_modules",
        *_npm_global_roots(),
    ]
    seen: set[Path] = set()
    out: list[Path] = []
    for root in roots:
        for rel in rel_paths:
            cand = root / rel
            if cand not in seen:
                seen.add(cand)
                out.append(cand)
    return out


def find_cli() -> list[str]:
    """Locate the local CodeBuddy CLI command prefix.

    Discovery order:
      1. `ADCREATIVEBUDDY_CLI_BIN` or `CODEBUDDY_BIN` env var
      2. `codebuddy` binary on PATH
      3. `node <path>/codebuddy-headless.js` from local/global `node_modules`
         (`@tencent-ai/codebuddy-code` or `@tencent-ai/agent-sdk`)
      4. `~/.local/share/codebuddy/versions/*/codebuddy`

    Raises RuntimeError with install instructions if unavailable.
    """
    explicit = env("ADCREATIVEBUDDY_CLI_BIN") or env("CODEBUDDY_BIN")
    if explicit:
        p = Path(explicit).expanduser()
        if p.is_file():
            if p.suffix.lower() in (".js", ".mjs", ".cjs"):
                return [_node_bin(), str(p)]
            return [str(p)]
        found_explicit = shutil.which(explicit)
        if found_explicit:
            return [found_explicit]

    found = shutil.which("codebuddy")
    if found:
        return [found]

    for cand in _headless_candidates():
        if cand.is_file():
            return [_node_bin(), str(cand)]

    home = Path.home()
    candidates = sorted(
        (home / ".local" / "share" / "codebuddy" / "versions").glob("*/codebuddy")
    )
    if candidates:
        return [str(candidates[-1])]

    raise RuntimeError(
        "CodeBuddy CLI not found. Install it globally with:\n"
        "  npm install -g @tencent-ai/codebuddy-code\n"
        "Or set ADCREATIVEBUDDY_CLI_BIN=/path/to/codebuddy (or codebuddy-headless.js)."
    )


def _workspaces_root() -> Path:
    custom = env("ADCREATIVEBUDDY_WORKSPACE")
    if custom:
        return Path(custom).expanduser().resolve()
    return data_path("workspaces", REPO_ROOT / "var" / "workspaces").resolve()


def _validate_segment(part: str, label: str) -> str:
    cleaned = (part or "").strip()
    if (
        not cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or cleaned in (".", "..")
    ):
        raise ValueError(f"Invalid {label}: {part!r}")
    return cleaned


def session_workspace(user_id: str, session_id: str) -> Path:
    """Return isolated per-session workspace directory with strict containment check."""
    uid = _validate_segment(user_id or "default", "user_id")
    sid = _validate_segment(session_id or "unknown-session", "session_id")
    base = _workspaces_root()
    target = (base / uid / sid).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"Workspace path traversal rejected: {target}") from exc
    for sub in ("work", "outputs", "downloads", "tmp"):
        (target / sub).mkdir(parents=True, exist_ok=True)
    return target


def sanitized_subprocess_env(overrides: dict[str, str] | None = None) -> dict[str, str]:
    """Build subprocess environment with raw host API keys stripped."""
    clean = {
        k: v
        for k, v in os.environ.items()
        if k not in SENSITIVE_HOST_ENV_KEYS
    }
    if overrides:
        for k, v in overrides.items():
            if v is None:
                clean.pop(k, None)
            else:
                clean[k] = str(v)
    return clean


def prepare_assets(ws: Path, *, allowed_skills: list[str]) -> dict[str, Any]:
    """Populate session workspace with CODEBUDDY.md, agents, settings, and allowed skills."""
    ws.mkdir(parents=True, exist_ok=True)
    src_md = Path(REPO_ROOT) / "CODEBUDDY.md"
    if src_md.is_file():
        (ws / "CODEBUDDY.md").write_text(src_md.read_text(encoding="utf-8"), encoding="utf-8")

    dot = ws / ".codebuddy"
    dot.mkdir(exist_ok=True)
    src_settings = Path(REPO_ROOT) / ".codebuddy" / "settings.json"
    if src_settings.is_file():
        (dot / "settings.json").write_text(
            src_settings.read_text(encoding="utf-8"), encoding="utf-8"
        )

    src_agents = Path(REPO_ROOT) / ".codebuddy" / "agents"
    dst_agents = dot / "agents"
    if src_agents.is_dir():
        shutil.copytree(src_agents, dst_agents, dirs_exist_ok=True)

    src_skills = Path(REPO_ROOT) / ".codebuddy" / "skills"
    dst_skills = dot / "skills"
    dst_skills.mkdir(exist_ok=True)
    wanted = [s.strip() for s in (allowed_skills or []) if s.strip()]
    if wanted:
        for name in wanted:
            src = src_skills / name
            if not src.is_dir():
                continue
            dst = dst_skills / name
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(
                src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
            )
    else:
        for src in src_skills.iterdir():
            if not src.is_dir() or src.name.startswith("."):
                continue
            dst = dst_skills / src.name
            if dst.is_dir():
                shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(
                src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
            )
    return {"workspace": str(ws), "skills": wanted or "all"}


def write_mcp_config(ws: Path, *, mcp_url: str) -> Path:
    """Write session-scoped HTTP MCP config containing only the ephemeral turn URL."""
    target = ws / ".codebuddy" / "mcp.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"mcpServers": {"adcreativebuddy-tools": {"type": "http", "url": mcp_url}}}
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return target


def kill_process_group(proc: subprocess.Popen, grace_s: float = 0.5) -> None:
    """Terminate an entire POSIX process group (SIGTERM -> SIGKILL) with no orphans."""
    pid = getattr(proc, "pid", None)
    if not pid:
        return
    try:
        pgid = os.getpgid(pid)
    except (ProcessLookupError, PermissionError, OSError):
        pgid = None

    if pgid is not None:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    else:
        try:
            proc.terminate()
        except Exception:
            pass

    deadline = time.monotonic() + max(0.05, grace_s)
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.05)

    if proc.poll() is None:
        if pgid is not None:
            try:
                os.killpg(pgid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
        else:
            try:
                proc.kill()
            except Exception:
                pass


def spawn_cli(
    *,
    ws: Path,
    cli_flags: list[str],
    envs: dict[str, str],
) -> subprocess.Popen:
    """Spawn CodeBuddy CLI in its own process group with stripped host secrets."""
    cli_cmd = find_cli()
    flags = list(cli_flags)
    for i, flag in enumerate(flags):
        if flag == "--mcp-config" and i + 1 < len(flags):
            if flags[i + 1] == REMOTE_MCP_JSON:
                flags[i + 1] = str(ws / ".codebuddy" / "mcp.json")

    for sub in ("work", "outputs", "downloads", "tmp"):
        (ws / sub).mkdir(parents=True, exist_ok=True)

    merged = dict(envs or {})
    merged["ADCREATIVEBUDDY_SESSION_WORKSPACE"] = str(ws)
    merged["ADCREATIVEBUDDY_SKILL_OUTPUT_DIR"] = str(ws / "outputs")
    merged["ADCREATIVEBUDDY_SKILL_WORK_DIR"] = str(ws / "work")
    merged["ADCREATIVEBUDDY_SKILL_DOWNLOAD_DIR"] = str(ws / "downloads")
    merged["ADCREATIVEBUDDY_SCRATCH_DIR"] = str(ws / "tmp")
    merged["TMPDIR"] = str(ws / "tmp")
    merged.setdefault("PYTHONUNBUFFERED", "1")
    # Only pass CODEBUDDY_INTERNET_ENVIRONMENT when explicitly configured
    if not merged.get("CODEBUDDY_INTERNET_ENVIRONMENT"):
        merged.pop("CODEBUDDY_INTERNET_ENVIRONMENT", None)

    full_env = sanitized_subprocess_env(merged)
    full_env.pop("CODEBUDDY_INTERNET_ENVIRONMENT", None)
    if merged.get("CODEBUDDY_INTERNET_ENVIRONMENT"):
        full_env["CODEBUDDY_INTERNET_ENVIRONMENT"] = merged["CODEBUDDY_INTERNET_ENVIRONMENT"]

    return subprocess.Popen(
        [*cli_cmd, *flags],
        cwd=str(ws),
        env=full_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=True,
    )


def normalize_transcript_dir(ws: Path) -> Path:
    base = Path.home() / ".codebuddy" / "projects"
    escaped = str(ws).replace("/", "-")
    return base / escaped

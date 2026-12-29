"""Local skill script runner with per-session workspace & process-group isolation.

Active by default when SANDBOX_MODE=local.
Enforces:
  - Strict `.resolve().relative_to()` path mapping for `/workspace` and `/workspace/.codebuddy/skills/...`.
  - Dedicated POSIX process group (`start_new_session=True`) terminated via `os.killpg()` on cancel/timeout.
  - Host secret stripping so raw API keys stay on the host.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from server.agent.local_kernel import (
    kill_process_group,
    sanitized_subprocess_env,
    session_workspace,
)
from server.config import REPO_ROOT, is_local_mode

REMOTE_WORKSPACE = "/workspace"
REMOTE_SKILLS = "/workspace/.codebuddy/skills"


def local_enabled() -> bool:
    return is_local_mode()


def _session_workspace(session_id: str, user_id: str) -> Path:
    return session_workspace(user_id=user_id, session_id=session_id)


def map_remote_path(remote: str, *, session_id: str, user_id: str) -> Path:
    """Translate sandbox logical paths into isolated host paths with anti-traversal checks."""
    raw = (remote or "").rstrip("/")
    if raw == REMOTE_WORKSPACE:
        return _session_workspace(session_id, user_id)
    if raw.startswith(REMOTE_SKILLS + "/"):
        rel = raw[len(REMOTE_SKILLS) + 1:]
        base = (Path(REPO_ROOT) / ".codebuddy" / "skills").resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
        return target
    if raw.startswith(REMOTE_WORKSPACE + "/"):
        rel = raw[len(REMOTE_WORKSPACE) + 1:]
        base = _session_workspace(session_id, user_id).resolve()
        target = (base / rel).resolve()
        target.relative_to(base)
        return target
    raise ValueError(f"本地执行只支持 /workspace 与技能目录，拒绝：{remote}")


def run_local(
    argv: list[str],
    *,
    cwd: str,
    envs: dict[str, str],
    timeout: int,
    on_stdout_line: Callable[[str], None] | None = None,
    cancel_event: Any = None,
    session_id: str,
    user_id: str,
) -> tuple[int, str, str, bool]:
    """Run a skill script locally in an isolated process group."""
    ws = _session_workspace(session_id, user_id)
    workdir = map_remote_path(cwd, session_id=session_id, user_id=user_id)
    workdir.mkdir(parents=True, exist_ok=True)
    mapped_argv = list(argv)

    script_idx = next(
        (i for i, a in enumerate(mapped_argv[1:], start=1) if a.startswith(REMOTE_WORKSPACE)),
        None,
    )
    if script_idx is not None:
        mapped_argv[script_idx] = str(
            map_remote_path(mapped_argv[script_idx], session_id=session_id, user_id=user_id)
        )
    for i, arg in enumerate(mapped_argv):
        if i == script_idx or not arg.startswith(REMOTE_WORKSPACE):
            continue
        try:
            mapped_argv[i] = str(map_remote_path(arg, session_id=session_id, user_id=user_id))
        except ValueError:
            pass

    merged_env = dict(envs or {})
    merged_env["ADCREATIVEBUDDY_SESSION_WORKSPACE"] = str(ws)
    merged_env["ADCREATIVEBUDDY_SKILL_OUTPUT_DIR"] = str(ws / "outputs")
    merged_env["ADCREATIVEBUDDY_SKILL_WORK_DIR"] = str(ws / "work")
    merged_env["ADCREATIVEBUDDY_SKILL_DOWNLOAD_DIR"] = str(ws / "downloads")
    merged_env["ADCREATIVEBUDDY_SCRATCH_DIR"] = str(ws / "tmp")
    merged_env.setdefault("PYTHONUNBUFFERED", "1")

    full_env = sanitized_subprocess_env(merged_env)
    script_dir = (
        str(Path(mapped_argv[script_idx]).parent) if script_idx is not None else str(workdir)
    )
    lib_dir = str(Path(script_dir) / "_lib")
    existing = full_env.get("PYTHONPATH") or ""
    parts = [script_dir, lib_dir] + [p for p in existing.split(os.pathsep) if p]
    full_env["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(parts))

    session_tmp = ws / "tmp"
    session_tmp.mkdir(parents=True, exist_ok=True)
    for key in ("TMPDIR", "TMP", "TEMP"):
        tmp = (full_env.get(key) or "").strip()
        if not tmp or tmp.startswith("/tmp/.runtime"):
            full_env[key] = str(session_tmp)
        elif tmp.startswith("/"):
            try:
                Path(tmp).mkdir(parents=True, exist_ok=True)
            except OSError:
                full_env[key] = tempfile.gettempdir()

    out_lines: list[str] = []
    err_lines: list[str] = []
    timeout_box = {"v": False}

    proc = subprocess.Popen(
        mapped_argv,
        cwd=str(workdir),
        env=full_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        start_new_session=True,
    )

    def _pump_stdout() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            out_lines.append(line)
            if on_stdout_line is not None:
                try:
                    on_stdout_line(line)
                except Exception:
                    pass

    def _pump_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            err_lines.append(line)

    t_out = threading.Thread(target=_pump_stdout, daemon=True)
    t_err = threading.Thread(target=_pump_stderr, daemon=True)
    t_out.start()
    t_err.start()

    started = time.monotonic()
    try:
        while proc.poll() is None:
            if time.monotonic() - started > timeout:
                timeout_box["v"] = True
                kill_process_group(proc)
                break
            if cancel_event is not None and cancel_event.is_set():
                kill_process_group(proc)
                break
            time.sleep(0.05)
    finally:
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            kill_process_group(proc)
        t_out.join(timeout=3)
        t_err.join(timeout=3)

    rc = proc.returncode if proc.returncode is not None else -1
    return rc, "".join(out_lines), "".join(err_lines), timeout_box["v"]

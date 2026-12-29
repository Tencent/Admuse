"""session workspace 路径工具 + 宿主侧路径别名层。

单独成一个模块是为了掐断循环导入。宿主侧平台工具都从这里拿路径语义。

执行面固定为远端 AGS 沙箱：脚本/CLI 看到的 `/workspace` 是沙箱内真实目录，
由 `server/agent/ags_sandbox.py` 负责与宿主 session workspace 同步。
本模块的别名解析只服务宿主进程：把 `/workspace/**`、`/root/.codebuddy/skills/**`
翻译回本仓真实位置。
"""
from __future__ import annotations

from pathlib import Path

from server.agent.sandbox import SandboxSession
from server.config import REPO_ROOT, SKILLS_DIR, data_path, env

# tcs 沙箱内的固定路径约定（CodeBuddy CLI 生态 skill 按这些路径写）
CODEBUDDY_SKILLS_ALIAS = "/root/.codebuddy/skills"
WORKSPACE_ALIAS = "/workspace"

# 只读放行但拒绝内容的敏感文件（密钥）
_READ_DENY_FILES = {REPO_ROOT / ".env"}


def _workspace_global_root() -> Path:
    custom = env("ADCREATIVEBUDDY_WORKSPACE")
    return (Path(custom).expanduser() if custom else data_path(
        "workspaces", REPO_ROOT / "var" / "workspaces")).resolve()


def _session_workspace(sandbox: SandboxSession) -> Path:
    """Return isolated per-session workspace `<root>/<user_id>/<session_id>`."""
    user_id = (sandbox.user_id or "default").strip() or "default"
    sid = sandbox.chat_session_id or "unknown-session"
    for part in (user_id, sid):
        if "/" in part or "\\" in part or ".." in part:
            raise RuntimeError(f"非法的 user_id/session_id 片段：{part!r}")
    base = _workspace_global_root()
    root = (base / user_id / sid).resolve()
    try:
        root.relative_to(base)
    except ValueError as exc:
        raise RuntimeError(f"工作区路径越界：{root}") from exc
    root.mkdir(parents=True, exist_ok=True)
    return root


def _session_scratch(sandbox: SandboxSession) -> Path:
    """Per-session writable scratch root, inside that session's workspace.

    Keeping it under ``workspace/users/<user>/sessions/<sid>/tmp`` means every
    skill/agent write for a turn is auditable in one session directory (and the
    write guard only needs to expose the session workspace + its tmp).
    """
    root = _session_workspace(sandbox) / "tmp"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _resolve_under(base: Path, rel: str) -> Path:
    """Resolve `rel` under `base`, rejecting `..` escapes."""
    p = Path(rel) if rel else Path(".")
    full = (base / p if not p.is_absolute() else p).resolve()
    try:
        full.relative_to(base.resolve())
    except ValueError as exc:
        raise RuntimeError(f"路径越界：{rel} 不在 {base} 内") from exc
    return full


def _resolve_in_workspace(rel: str, sandbox: SandboxSession) -> Path:
    """把用户给的路径限制在当前 session workspace 内，返回绝对 Path。越界 raise。"""
    # /tmp is the process-local scratch view; resolve it inside this session.
    if rel == "/tmp" or rel.startswith("/tmp/"):
        return _resolve_under(_session_scratch(sandbox), rel[5:].lstrip("/"))
    root = _session_workspace(sandbox)
    p = Path(rel) if rel else Path(".")
    full = (root / p if not p.is_absolute() else p).resolve()
    try:
        full.relative_to(root)
    except ValueError as exc:
        raise RuntimeError(
            f"路径越界：{rel} 不在 session workspace({root}) 内") from exc
    return full


def _skills_root() -> Path:
    return Path(SKILLS_DIR).resolve()


def _apply_legacy_data_roots(raw: str) -> str:
    """Map absolute paths recorded before an ADCREATIVEBUDDY_DATA_ROOT migration.

    Format: ``old=>new;old2=>new2``. Only a path boundary match is rewritten;
    unrelated history and user-provided text are left untouched.
    """
    spec = env("ADCREATIVEBUDDY_LEGACY_DATA_ROOTS")
    if not spec or not raw.startswith("/"):
        return raw
    for pair in spec.split(";"):
        old, sep, new = pair.partition("=>")
        old, new = old.strip().rstrip("/"), new.strip().rstrip("/")
        if not sep or not old or not new:
            continue
        if raw == old:
            return new
        if raw.startswith(old + "/"):
            return new + raw[len(old):]
    return raw


def resolve_host_path(path: str, sandbox: SandboxSession,
                      for_write: bool = False) -> Path:
    """tcs 沙箱路径语义的进程内别名解析（服务进程侧工具用）。

    别名翻译（脚本进程侧由 unshare mount namespace 提供真实路径，这里是工具侧等价物）：
      /root/.codebuddy/skills/**  →  <repo>/skills/**
      /workspace/**               →  <session_workspace>/**

    作用域：
      读（for_write=False）：session workspace（含别名）、/tmp、
        **整个项目目录 <repo>**（用户要求：允许读到项目下全部文件；.env 除外）；
      写（for_write=True）：只允许 session workspace、per-session scratch
        （`$ADCREATIVEBUDDY_DATA_ROOT/scratch/<user>/<sid>`）；`/tmp/**` 会映射到 scratch，
        其他绝对路径一律拒绝。skill 包与项目文件对 agent 只读。

    相对路径按 session workspace 解析（原语义不变）。
    """
    raw = (path or "").strip()
    raw = _apply_legacy_data_roots(raw)
    ws = _session_workspace(sandbox)
    scratch = _session_scratch(sandbox)

    # 别名翻译
    if raw == WORKSPACE_ALIAS or raw.startswith(WORKSPACE_ALIAS + "/"):
        rest = raw[len(WORKSPACE_ALIAS):].lstrip("/")
        return _resolve_in_workspace(rest or ".", sandbox)
    if raw == CODEBUDDY_SKILLS_ALIAS or raw.startswith(CODEBUDDY_SKILLS_ALIAS + "/"):
        rest = raw[len(CODEBUDDY_SKILLS_ALIAS):].lstrip("/")
        candidate = (_skills_root() / rest).resolve() if rest else _skills_root()
        try:
            candidate.relative_to(_skills_root())
        except ValueError as exc:
            raise RuntimeError(f"路径越界：{raw} 不在 skills 目录内") from exc
        if for_write:
            raise RuntimeError(
                f"skill 包是只读的（tcs guard-skill-dir 写保护语义）：{raw}")
        return candidate

    p = Path(raw) if raw else Path(".")
    if not p.is_absolute():
        return _resolve_in_workspace(raw or ".", sandbox)

    # 写入 /tmp 不再直接落到宿主：映射到 per-session scratch。
    if for_write and (raw == "/tmp" or raw.startswith("/tmp/")):
        return _resolve_under(scratch, raw[5:].lstrip("/"))

    full = p.resolve()

    def _under(base: Path) -> bool:
        try:
            full.relative_to(base)
            return True
        except ValueError:
            return False

    if _under(ws) or _under(scratch):
        return full
    # Host /tmp is read-only for the agent; writes were mapped to scratch above.
    if not for_write and _under(Path("/tmp")):
        return full
    if not for_write:
        if full in _READ_DENY_FILES:
            raise RuntimeError(f"拒绝读取敏感文件：{raw}")
        if _under(REPO_ROOT.resolve()):
            return full
        # 平台运行产物只读：技能生成的图片/模板落在 DR_PLATFORM_ROOT 下
        # （批次目录），不在会话 workspace 里。交付工具（open_result_view）
        # 必须能读到它们，否则「生成成功但交付失败」。
        # 仅读、且只开放本服务自己管理的运行根，不改写。
        platform_root = env("DR_PLATFORM_ROOT")
        if platform_root:
            try:
                if _under(Path(platform_root).expanduser().resolve()):
                    return full
            except OSError:
                pass
    raise RuntimeError(
        f"路径越界：{raw} 不在允许范围（session workspace / scratch"
        f"{' / 项目目录(只读) / tmp(只读) / 平台产物(只读)' if not for_write else ''}）内")

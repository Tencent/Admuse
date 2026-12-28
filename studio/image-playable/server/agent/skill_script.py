"""脚本型 skill 的宿主侧校验与事件/确认逻辑（远端 AGS 执行）。

本地沙箱执行栈已移除：脚本真正的进程由 `server/routes/ags_mcp.py` 投递到
AGS 沙箱内运行。本模块只保留宿主侧需要的治理函数：

  - `_skill_dir`  / `_resolve_script`：skill 与脚本路径校验（防穿越、入口治理）；
  - `_validate_args` / `_validate_extra_env`：argv 与额外环境变量白名单；
  - `_maybe_confirm`：带 media: 的 skill 执行前弹确认卡；
  - `_emit_marker`：解析脚本 stdout 的 `@@EVENT {json}` 阶段事件。

安全边界（只限制"跑哪个脚本"，不是 OS 级沙箱）：
  - skill 必须在当前会话 allowed_skills 内（空=全部），目录内必须有 SKILL.md；
  - script resolve 后必须仍在 skills/<slug>/scripts/ 内（防 ../、绝对路径、symlink 逃逸）；
  - 只允许 .py/.js/.mjs/.cjs；argv 列表传参、shell=False。
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from server.agent.model_config import role_default
from server.agent.sandbox import SandboxSession
from server.agent.tool_confirm import confirm_media_use
from server.config import SKILLS_DIR
from server.skills_registry.loader import load_skills

logger = logging.getLogger("adcreativebuddy.skill_script")

_SCRIPT_SUFFIXES = {".py", ".js", ".mjs", ".cjs"}
_MAX_ARGS = 50
_MAX_ARG_CHARS = 8192
_EVENT_PREFIX = "@@EVENT "
_SKILL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_RESERVED_ENV_KEYS = {
    "PATH", "HOME", "USER", "SHELL", "PWD", "TMPDIR", "LD_LIBRARY_PATH",
    "LD_PRELOAD", "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV",
}
_RESERVED_ENV_PREFIXES = ("LD_", "PYTHON", "CODEBUDDY_", "ADCREATIVEBUDDY_",
                          "OPENAI_", "COS_", "E2B_")


def _skill_dir(skill_name: str, sandbox: SandboxSession) -> tuple[Path, Any]:
    if not _SKILL_NAME_RE.match(skill_name or ""):
        raise ValueError(f"非法 skill 名称：{skill_name!r}")
    allowed = list(getattr(sandbox, "allowed_skills", []) or [])
    if allowed and skill_name not in allowed:
        raise ValueError(
            f"当前会话未授权 skill：{skill_name}；本会话只允许：{', '.join(allowed)}"
            "。请改用授权 skill 的流程完成当前任务，不要借用其它 skill 的脚本。")
    skill = next((s for s in load_skills() if s.name == skill_name), None)
    if skill is None or skill.path is None:
        raise ValueError(f"skill 不存在：{skill_name}")
    skill_dir = Path(skill.path).resolve()
    base = Path(SKILLS_DIR).resolve()
    skill_dir.relative_to(base)  # 防 symlink 逃逸出 skills/
    if not (skill_dir / "SKILL.md").is_file():
        raise ValueError(f"skill 目录缺少 SKILL.md：{skill_dir}")
    return skill_dir, skill


def _resolve_script(skill_dir: Path, script: str) -> Path:
    raw = (script or "").strip()
    if not raw:
        raise ValueError("缺 script")
    scripts_root = (skill_dir / "scripts").resolve()
    if not scripts_root.is_dir():
        raise ValueError(f"skill 没有 scripts/ 目录：{skill_dir.name}")
    # 宽容处理 LLM 把 "scripts/foo.py" 整个写进 script 的情况
    if raw.startswith("scripts/"):
        raw = raw[len("scripts/"):]
    candidate = (scripts_root / raw).resolve()
    candidate.relative_to(scripts_root)
    if not candidate.is_file():
        raise ValueError(f"脚本不存在：{script}")
    if candidate.suffix.lower() not in _SCRIPT_SUFFIXES:
        raise ValueError(f"不支持的脚本类型：{candidate.suffix}")
    return candidate


def _validate_args(raw: Any) -> list[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list):
        raise ValueError("args 必须是字符串列表")
    if len(raw) > _MAX_ARGS:
        raise ValueError(f"args 数量超过上限 {_MAX_ARGS}")
    out: list[str] = []
    total = 0
    for item in raw:
        if not isinstance(item, str):
            raise ValueError("args 里每一项都必须是字符串")
        if "\x00" in item:
            raise ValueError("args 不允许包含 NUL")
        total += len(item)
        out.append(item)
    if total > _MAX_ARG_CHARS:
        raise ValueError(f"args 总长度超过上限 {_MAX_ARG_CHARS}")
    return out


def _validate_extra_env(raw: Any) -> dict[str, str]:
    """校验 run_skill_script 的 env 参数：只允许安全的业务变量，禁止覆盖运行时保留项。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("env 必须是对象 {NAME: VALUE}")
    if len(raw) > 32:
        raise ValueError("env 最多 32 项")
    out: dict[str, str] = {}
    for k, v in raw.items():
        key = str(k or "").strip()
        if not re.fullmatch(r"[A-Z_][A-Z0-9_]{0,63}", key):
            raise ValueError(f"env 变量名不合法：{key!r}")
        if key in _RESERVED_ENV_KEYS or key.startswith(_RESERVED_ENV_PREFIXES):
            raise ValueError(f"env 不允许覆盖保留变量：{key}")
        out[key] = str(v)[:4096]
    return out


def _maybe_confirm(skill: Any, skill_name: str, script: Path,
                   sandbox: SandboxSession, args: list[str]) -> dict[str, Any] | None:
    """带 media: 的 skill 执行前弹确认卡；返回 None=放行，dict=取消结果。

    media-scripts 声明了精确清单时只对清单内脚本弹卡（空列表 = 全不弹，
    生图确认由 image_generate 工具级确认卡承担，对齐 tcs「hook 只拦 edit_image」）。
    """
    category = (getattr(skill, "media", "") or "").strip().lower()
    if category not in ("image", "video"):
        return None
    media_scripts = getattr(skill, "media_scripts", None)
    if media_scripts is not None and script.name not in media_scripts:
        return None
    cancel_event = getattr(sandbox, "cancel_event", None)
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "error": "用户中断了任务",
                "skill": skill_name, "script": script.name}
    role = category
    model = (getattr(sandbox, f"preferred_{role}_model", "") or "").strip() \
        or role_default(role)
    approved, feedback = confirm_media_use(
        sandbox, category=category, model=model, title=skill_name,
        args={"argv": args}, skill=skill_name, script=script.name,
        tool="run_skill_script",
    )
    if cancel_event is not None and cancel_event.is_set():
        return {"ok": False, "cancelled": True, "error": "用户中断了任务",
                "skill": skill_name, "script": script.name, "model": model}
    if approved:
        return None
    return {"ok": False, "cancelled": True,
            "error": feedback or "用户取消了本次生成",
            "skill": skill_name, "script": script.name, "model": model}


def _emit_marker(line: str, sandbox: SandboxSession) -> bool:
    """解析 `@@EVENT {json}` 行并外显；返回是否消费了该行。

    ``detail`` 有两种写法，都要保住：

    - 字符串：脚本给用户看的进度明细（如「完成 0 · 已用 83s · 当前条目生图中」）；
    - 对象：额外的结构化字段。

    之前把字符串形式直接丢掉、拿整个 payload 顶替，导致前端任务行只有标题，
    生成几分钟期间明细一片空白，看起来像卡死。
    """
    if not line.startswith(_EVENT_PREFIX):
        return False
    raw = line[len(_EVENT_PREFIX):].strip()
    try:
        payload = json.loads(raw)
    except Exception:
        return False
    if not isinstance(payload, dict):
        return False
    raw_detail = payload.pop("detail", None)
    etype = payload.pop("type", "skill_stage") or "skill_stage"
    label = payload.pop("label", "")
    if isinstance(raw_detail, dict):
        detail = raw_detail
    elif isinstance(raw_detail, str) and raw_detail.strip():
        detail = payload
        detail["detail"] = raw_detail.strip()
    else:
        detail = payload
    try:
        sandbox.emit(etype, label, **detail)
    except Exception:
        logger.warning("skill_script.event_emit_fail · %s", raw[:200])
    return True

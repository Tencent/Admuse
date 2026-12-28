"""宿主侧 Streamable HTTP MCP 与 LLM 透明代理（沙箱/子进程内零永久密钥）。

挂载：
  POST   /api/ags-mcp/{token}              Streamable HTTP MCP（JSON-RPC 2.0）
  GET    /api/ags-mcp/{token}              405（按 MCP Streamable HTTP 规范告知无独立 SSE 下行流）
  DELETE /api/ags-mcp/{token}              200（会话结束确认）
  *      /api/ags-llm/{token}/v1/{path}    OpenAI 兼容网关透明流式代理（密钥不出宿主）

安全模型：
  - {token} 是当前活跃 turn 的 SandboxSession.webhook_token（turn 结束即失效）
  - 所有需要永久密钥的能力（LLM 代理 / 生图 / 视觉理解 / COS 上传下载）都在宿主执行
  - 确认卡与向用户提问直接在宿主内存队列完成，无需跨机回调
  - 涉及工作区文件读写时，在 AGS 模式下通过 ags_manager 按需同步文件
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import secrets
import time
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from server.agent.ags_sandbox import (
    REMOTE_SKILLS,
    REMOTE_WORKSPACE,
    ags_manager,
    normalize_sandbox_path,
)
from server.agent.sandbox import SandboxSession, sandboxes
from server.agent.tool_confirm import confirm_media_use
from server.config import (
    ags_config,
    env,
)
from server.skills_registry.workspace import _session_scratch, _session_workspace

logger = logging.getLogger("adcreativebuddy.ags_mcp")

router = APIRouter()

_MAX_SCRIPT_STDOUT = 16_384
_MAX_SCRIPT_STDERR = 4_096


def _skill_python() -> list[str]:
    """Return the Python interpreter command used for skill scripts.

    In AGS sandbox mode, always uses the container's `python3`.
    In local mode, respects `ADCREATIVEBUDDY_SKILL_PYTHON` (or `sys.executable` fallback).
    """
    from server.agent.local_script import local_enabled as _local
    if _local():
        raw = (env("ADCREATIVEBUDDY_SKILL_PYTHON") or "").strip()
        if raw:
            return raw.split()
    return ["python3"]


#: 依赖缺失时脚本里的典型报错特征 -> 提示文本。
_MISSING_MODULE_RE = re.compile(r"No module named '([^']+)'")
_DEP_MARKERS = (
    ("Executable doesn't exist", "Chromium"),
    ("playwright install", "Chromium"),
    ("ffprobe not found", "ffprobe"),
    ("libatomic.so.1", "libatomic"),
)


def _dependency_hint(output: str, skill_name: str, script: Path) -> str:
    """Translate missing runtime dependency errors into actionable install steps."""
    from server.agent.local_script import local_enabled as _local
    if not _local():
        return ""
    interpreter = " ".join(_skill_python())
    modules = sorted(set(_MISSING_MODULE_RE.findall(output)))
    hits = {what for marker, what in _DEP_MARKERS if marker in output}
    if not modules and not hits:
        return ""
    parts = [f"本地通道执行 {skill_name}/{script.name} 时缺少运行依赖："
             f"{', '.join(modules + sorted(hits))}"]
    if modules:
        parts.append(f"{interpreter} -m pip install -r "
                     f".codebuddy/skills/{skill_name}/requirements.txt")
    if "Chromium" in hits:
        parts.append(f"{interpreter} -m playwright install chromium")
    if "ffprobe" in hits:
        parts.append("安装 ffprobe（发行版包管理器），或用 FFPROBE_BIN 指向它")
    if "libatomic" in hits:
        parts.append("yum install -y libatomic")
    parts.append("装好后用 ADCREATIVEBUDDY_SKILL_PYTHON 指向该解释器并重启服务。")
    return "；".join(parts)


def _require_sandbox(token: str) -> SandboxSession:
    sbx = sandboxes.get_by_token(token)
    if sbx is None:
        raise HTTPException(status_code=401, detail="invalid or expired sandbox token")
    return sbx


def _stamp(payload: Any, t0: float) -> Any:
    if isinstance(payload, dict):
        payload.setdefault("elapsed_ms", int((time.time() - t0) * 1000))
    return payload


def _json_text(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False)


def _is_remote_url_or_cos_key(ref: str) -> bool:
    s = (ref or "").strip()
    if not s:
        return True
    if s.startswith(("http://", "https://", "data:")):
        return True
    if s.startswith("aigc/") and not s.startswith("/"):
        return True
    return False


def _host_path_for_sandbox_path(remote_path: str, sandbox: SandboxSession) -> Path:
    """将沙箱内绝对路径映射到宿主 session workspace/scratch 对应路径。"""
    if remote_path == REMOTE_WORKSPACE or remote_path.startswith(REMOTE_WORKSPACE + "/"):
        rel = remote_path[len(REMOTE_WORKSPACE):].lstrip("/")
        return _session_workspace(sandbox) / rel
    if remote_path == "/tmp" or remote_path.startswith("/tmp/"):
        rel = remote_path[len("/tmp"):].lstrip("/")
        return _session_scratch(sandbox) / rel
    raise ValueError(f"不支持同步该沙箱路径：{remote_path}")


def _pull_sandbox_ref_if_needed(ref: str, sandbox: SandboxSession) -> str:
    """若 ref 指向沙箱本地文件，将其拉回宿主 session workspace 并返回原 ref。

    本地内核模式下 ``/workspace`` 本来就是宿主会话目录，无需「拉回」；
    此时若仍去连 AGS 会打出 401 并反复重试（实测日志里一串 connect 失败）。
    """
    s = (ref or "").strip()
    from server.agent.local_kernel import local_enabled as _kernel_local
    if _is_remote_url_or_cos_key(s) or not sandbox.ags_sandbox_id or _kernel_local():
        return s
    try:
        remote = normalize_sandbox_path(s)
        host_target = _host_path_for_sandbox_path(remote, sandbox)
        ags_manager.sync_file_to_host(sandbox.ags_sandbox_id, remote, host_target)
        return s
    except Exception as exc:
        logger.warning("ags_mcp.pull_ref_fail · ref=%s · %s", s, exc)
        return s


# ── MCP 工具定义与分派 ───────────────────────────────────────

_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "run_skill_script",
        "description": (
            "执行本仓 skill 自带脚本（skills/<slug>/scripts/，入口由 SKILL.md 的 "
            "entry-scripts 声明，测试脚本被排除）。脚本在 AGS 沙箱的 /workspace 内运行，"
            "stdout 的 @@EVENT 行为阶段进度。返回 JSON：ok/exit_code/stdout/stderr/result。"
            "env: 可选，额外注入脚本进程的业务环境变量。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "skill": {"type": "string", "description": "skill 名称"},
                "script": {"type": "string", "description": "相对 scripts/ 的脚本路径"},
                "args": {"type": "array", "items": {"type": "string"}, "description": "命令行参数列表"},
                "timeout": {"type": "integer", "default": 120, "description": "超时秒数（1-300）"},
                "cwd": {"type": "string", "default": ".", "description": "相对 /workspace 的工作目录"},
                "env": {"type": "object", "additionalProperties": {"type": "string"}, "description": "额外业务环境变量"},
            },
            "required": ["skill", "script"],
        },
    },
    {
        "name": "image_generate",
        "description": (
            "生成或编辑图片并保存（支持腾讯云 TokenHub 多家族生图及 OpenAI 兼容回退；配置 COS 时转存 COS，否则本地返回），"
            "返回 {ok,image_url,cos_key,mode,...}。"
            "支持 input_images（1-8 张参考图：/workspace 路径 / URL / COS fileKey）。"
            "所有生图都走本工具，不要用内置 ImageGen。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "生图提示词"},
                "input_images": {"type": "array", "items": {"type": "string"}, "description": "可选参考图列表"},
                "model": {"type": "string", "description": "可选生图模型覆盖"},
                "size": {"type": "string", "description": "可选尺寸/比例覆盖，如 1024x1024、1:1、16:9"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "vision_analyze",
        "description": (
            "用视觉模型理解 1-8 张图片（支持 /workspace 路径或 URL），"
            "返回自然语言分析。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "images": {"type": "array", "items": {"type": "string"}, "description": "图片路径或 URL 列表"},
                "prompt": {"type": "string", "description": "分析要求"},
            },
            "required": ["images", "prompt"],
        },
    },
    {
        "name": "download_url",
        "description": (
            "下载 URL / COS fileKey 到沙箱 /workspace（默认 downloads/，可用 dest_dir 指定 "
            "workspace 子目录或 /tmp）。返回 {ok,path,absolute_path,size_bytes,...}。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {"type": "string"},
                "file_key": {"type": "string"},
                "filename": {"type": "string"},
                "dest_dir": {"type": "string", "default": "downloads"},
            },
        },
    },
    {
        "name": "ask_user_question",
        "description": (
            "向用户提问并等待回答（对话中途澄清需求时用）。"
            "返回 {ok, answer, selected, ...}。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string"},
                "options": {"type": "array", "items": {"type": "string"}},
                "allow_multiple": {"type": "boolean", "default": False},
                "allow_free_text": {"type": "boolean", "default": True},
                "timeout_s": {
                    "type": "integer",
                    "description": "忽略。提问会一直等到用户回答或停止，上限为沙箱寿命。",
                },
                "auto_select_on_timeout": {"type": "boolean", "default": False},
            },
            "required": ["question"],
        },
    },
    {
        "name": "open_result_view",
        "description": (
            "交付终版产物（产物完成后必须调用）。target_file 支持 /workspace/** 或相对路径。"
            "图片/视频返回 image_url/video_url；HTML 返回 html_url；ZIP 返回 archive_url；"
            "Markdown 返回 markdown_url + content。全部自动上画布/可分享。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "target_file": {"type": "string"},
            },
            "required": ["target_file"],
        },
    },
    {
        "name": "show_media",
        "description": (
            "九图展示（只读）：把 3×3 九宫格放到画布展示，返回 display_id 与逐格状态。"
            "rows 固定三行三列，每格 {\"path\": \"outputs/G1.png\", \"kind\": \"image\"}。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "rows": {"type": "array", "items": {"type": "array", "items": {"type": "object"}}},
                "title": {"type": "string"},
            },
            "required": ["rows"],
        },
    },
    {
        "name": "media_model_params",
        "description": "查询生图模型参数支持（比例/分辨率/参考图张数）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tool": {"type": "string"},
                "model": {"type": "string"},
                "reference_image_count": {"type": "integer"},
            },
        },
    },
    {
        "name": "memory_recall",
        "description": (
            "按需检索系统长期记忆（用户偏好 / 项目状态）。"
            "query 为检索词；scope=all|user|session；limit 默认 5（最大 20）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "scope": {"type": "string", "enum": ["all", "user", "session"]},
                "limit": {"type": "integer", "default": 5},
            },
            "required": ["query"],
        },
    },
]


def _exec_run_skill_script(args: dict[str, Any], sandbox: SandboxSession) -> str:
    """宿主校验入口治理与安全参数，实际执行投递到 AGS 沙箱。"""
    from server.agent.skill_script import (
        _emit_marker,
        _maybe_confirm,
        _resolve_script,
        _skill_dir,
        _validate_args,
        _validate_extra_env,
    )
    from server.skills_registry.loader import is_executable_script

    t0 = time.time()
    skill_name = (args.get("skill") or "").strip()
    script_arg = (args.get("script") or "").strip()
    timeout = max(1, min(300, int(args.get("timeout") or 120)))
    cwd_rel = (args.get("cwd") or ".").strip() or "."

    try:
        argv_args = _validate_args(args.get("args"))
        extra_env = _validate_extra_env(args.get("env"))
        skill_dir, skill = _skill_dir(skill_name, sandbox)
        script = _resolve_script(skill_dir, script_arg)
        if not is_executable_script(skill, script.name):
            raise ValueError(
                f"该脚本不是可执行入口（测试脚本或未在 entry-scripts 声明）：{script.name}")
        remote_cwd = normalize_sandbox_path(cwd_rel, default_root=REMOTE_WORKSPACE)
    except Exception as exc:
        return _json_text({"ok": False, "error": str(exc)})

    if sandbox.cancel_event is not None and sandbox.cancel_event.is_set():
        return _json_text({"ok": False, "cancelled": True, "error": "用户中断了任务",
                           "skill": skill_name, "script": script.name})

    cancelled = _maybe_confirm(skill, skill_name, script, sandbox, argv_args)
    if cancelled is not None:
        return _json_text(cancelled)

    rel_script = script.relative_to(skill_dir / "scripts").as_posix()
    # 必须以沙箱内 user 可读的 /workspace 路径执行：/root 是 0700，
    # 以 user 身份打开 /root/.codebuddy/skills/... 会 EACCES（Permission denied）。
    remote_script = f"{REMOTE_SKILLS}/{skill_name}/scripts/{rel_script}"
    interp = _skill_python() if script.suffix.lower() == ".py" else ["node"]
    cmd_argv = [*interp, remote_script, *argv_args]

    # 标准工作区环境变量（不传入 COS/OPENAI 永久密钥）
    proc_env = {
        "ADCREATIVEBUDDY_SESSION_WORKSPACE": REMOTE_WORKSPACE,
        "ADCREATIVEBUDDY_SKILL_OUTPUT_DIR": f"{REMOTE_WORKSPACE}/outputs",
        "ADCREATIVEBUDDY_SKILL_WORK_DIR": f"{REMOTE_WORKSPACE}/work",
        "ADCREATIVEBUDDY_SKILL_DOWNLOAD_DIR": f"{REMOTE_WORKSPACE}/downloads",
        "ADCREATIVEBUDDY_SCRATCH_DIR": "/tmp",
        "ADCREATIVEBUDDY_SKILL_CACHE_DIR": f"/tmp/.runtime/{skill_name}-cache",
        "TMPDIR": "/tmp/.runtime",
        "TMP": "/tmp/.runtime",
        "TEMP": "/tmp/.runtime",
        "ADCREATIVEBUDDY_CHAT_SESSION_ID": sandbox.chat_session_id,
        "ADCREATIVEBUDDY_USER_ID": sandbox.user_id,
        **extra_env,
    }
    # 仅给脚本暴露本轮临时 LLM 代理（真实 TOKENHUB_API_KEY / OPENAI_API_KEY 永远留在宿主）
    cfg = ags_config()
    if cfg["llm_proxy"] and sandbox.webhook_token:
        proxy_base = f"{cfg['callback_base']}/api/ags-llm/{sandbox.webhook_token}/v1"
        proc_env["TOKENHUB_BASE_URL"] = proxy_base
        proc_env["TOKENHUB_API_KEY"] = sandbox.webhook_token
        proc_env["OPENAI_BASE_URL"] = proxy_base
        proc_env["OPENAI_API_KEY"] = sandbox.webhook_token

    # 通用数据通道（所有技能共享）：脚本沙箱看不到宿主的数据目录，
    # 因此把「数据接口地址 + 令牌」注入环境，技能脚本据此按需取数。
    # 只在宿主配置了 DATA_API_URL 时注入；未配置时脚本会自己报缺。
    data_api = (env("DATA_API_URL") or "").strip()
    if data_api:
        proc_env["DATA_API_URL"] = data_api
        data_token = (env("DATA_API_TOKEN") or "").strip()
        if data_token:
            proc_env["DATA_API_TOKEN"] = data_token
        for key in ("DATA_API_ROOT_NAME", "DR_MIRROR_ROOT"):
            val = (env(key) or "").strip()
            if val:
                proc_env[key] = val

    sandbox.emit("skill_stage", f"运行脚本 {skill_name}/{script.name}",
                 skill=skill_name, stage=0, total=1, title=f"运行 {script.name}",
                 status="start", script=remote_script, args=argv_args, cwd=remote_cwd)

    kept_stdout: list[str] = []

    def _on_line(line: str) -> None:
        if _emit_marker(line, sandbox):
            return
        kept_stdout.append(line)

    try:
        from server.agent.local_script import local_enabled, run_local
        if local_enabled():
            rc, _raw_out, raw_err, timed_out = run_local(
                cmd_argv,
                cwd=remote_cwd,
                envs=proc_env,
                timeout=timeout,
                on_stdout_line=_on_line,
                cancel_event=sandbox.cancel_event,
                session_id=sandbox.chat_session_id or "unknown-session",
                user_id=sandbox.user_id or "default",
            )
        else:
            rc, _raw_out, raw_err, timed_out = ags_manager.run_command(
                sandbox.ags_sandbox_id,
                cmd_argv,
                cwd=remote_cwd,
                envs=proc_env,
                timeout=timeout,
                on_stdout_line=_on_line,
                cancel_event=sandbox.cancel_event,
            )
    except Exception as exc:
        import traceback as _tb

        from server.agent.local_script import local_enabled as _local
        logger.error("skill_script.fail · local=%s · %s", _local(), _tb.format_exc()[-1200:])
        where = "本地执行" if _local() else "AGS 执行"
        return _json_text(_stamp({
            "ok": False, "error": f"{where}脚本失败：{exc}",
            "skill": skill_name, "script": script.name,
            "hint": ("当前为本地模式（SANDBOX_MODE=local）；请检查脚本依赖与路径" if _local()
                     else "当前为 AGS 沙箱模式（SANDBOX_MODE=ags）；请检查沙箱状态"),
        }, t0))

    stdout_text = "".join(kept_stdout)
    truncated = len(stdout_text) > _MAX_SCRIPT_STDOUT
    if truncated:
        stdout_text = stdout_text[:_MAX_SCRIPT_STDOUT] + "\n…（stdout 已截断）"
    stderr_text = raw_err[:_MAX_SCRIPT_STDERR]
    ok = (rc == 0) and not timed_out
    payload: dict[str, Any] = {
        "ok": ok,
        "exit_code": rc,
        "timed_out": timed_out,
        "truncated": truncated,
        "skill": skill_name,
        "script": script.name,
        "stdout": stdout_text,
        "stderr": stderr_text,
    }
    if not ok:
        hint = _dependency_hint(stderr_text + stdout_text, skill_name, script)
        if hint:
            payload["hint"] = hint
    # 尝试解析 stdout 尾部 JSON 作为结构化 result（兼容原本地脚本执行约定）
    for line in reversed(stdout_text.splitlines()):
        s = line.strip()
        if s.startswith("{") and s.endswith("}"):
            try:
                payload["result"] = json.loads(s)
                break
            except Exception:
                pass
    sandbox.emit("skill_stage", f"脚本结束 {skill_name}/{script.name}",
                 skill=skill_name, stage=1, total=1, title=f"运行 {script.name}",
                 status="done" if ok else "error", exit_code=rc)
    return _json_text(_stamp(payload, t0))


def _exec_image_generate(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_image_generate

    t0 = time.time()
    prompt = (args.get("prompt") or "").strip()
    model = (args.get("model") or "").strip()
    raw_refs = [str(x) for x in (args.get("input_images") or []) if x]
    refs = [_pull_sandbox_ref_if_needed(r, sandbox) for r in raw_refs]

    approved, feedback = confirm_media_use(
        sandbox,
        category="image",
        model=model or sandbox.preferred_image_model or "",
        title=prompt[:60],
        prompt=prompt,
        reference_images=refs,
        tool="image_generate",
    )
    if not approved:
        return _json_text(_stamp({
            "ok": False, "cancelled": True,
            "error": feedback or "用户取消了本次生成",
        }, t0))

    prev_auto = sandbox.auto_mode
    sandbox.auto_mode = True
    try:
        payload = handle_image_generate(
            {"prompt": prompt, "input_images": refs, "model": model,
             "size": (args.get("size") or "").strip()},
            sandbox,
        )
    finally:
        sandbox.auto_mode = prev_auto
    return _json_text(_stamp(payload, t0))


def _exec_vision_analyze(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_vision_analyze

    t0 = time.time()
    raw_imgs = [str(x) for x in (args.get("images") or []) if x]
    imgs = [_pull_sandbox_ref_if_needed(r, sandbox) for r in raw_imgs]
    payload = handle_vision_analyze(
        {"images": imgs, "prompt": args.get("prompt") or ""},
        sandbox,
    )
    return _json_text(_stamp(payload, t0))


def _exec_download_url(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_download_url

    t0 = time.time()
    dest_dir = (args.get("dest_dir") or "downloads").strip() or "downloads"
    payload = handle_download_url(
        {
            "url": args.get("url") or "",
            "file_key": args.get("file_key") or "",
            "filename": args.get("filename") or "",
            "dest_dir": dest_dir,
        },
        sandbox,
    )
    from server.agent.local_kernel import local_enabled as _kernel_local
    if payload.get("ok") and sandbox.ags_sandbox_id and not _kernel_local():
        host_abs = Path(str(payload.get("absolute_path") or ""))
        if host_abs.is_file():
            ws = _session_workspace(sandbox).resolve()
            scratch = _session_scratch(sandbox).resolve()
            try:
                rel = host_abs.resolve().relative_to(ws).as_posix()
                remote_path = f"{REMOTE_WORKSPACE}/{rel}"
            except ValueError:
                try:
                    rel = host_abs.resolve().relative_to(scratch).as_posix()
                    remote_path = f"/tmp/{rel}"
                except ValueError:
                    remote_path = f"{REMOTE_WORKSPACE}/downloads/{host_abs.name}"
            ags_manager.sync_file_to_sandbox(sandbox.ags_sandbox_id, host_abs, remote_path)
            payload["absolute_path"] = remote_path
            payload["sandbox_path"] = remote_path
    return _json_text(_stamp(payload, t0))


def _exec_ask_user_question(args: dict[str, Any], sandbox: SandboxSession) -> str:
    """宿主内存直通版 ask_user_question（免跨机 HTTP 轮询）。"""
    from server.routes import chat as chat_mod

    t0 = time.time()
    q = (args.get("question") or "").strip()
    options = [str(o)[:120] for o in (args.get("options") or [])][:6]
    allow_multiple = bool(args.get("allow_multiple", False))
    allow_free_text = bool(args.get("allow_free_text", True))
    auto_select_on_timeout = bool(args.get("auto_select_on_timeout", False))

    if not q:
        return _json_text({"ok": False, "error": "question 不能为空"})
    if not allow_free_text and not options:
        return _json_text({"ok": False, "error": "既不允许自由输入又没有 options，用户无法回答"})

    # 用户没回答就继续等，不在 60 秒报失败。上限跟沙箱寿命对齐，留 60 秒收尾。
    try:
        from server.config import ags_config
        sandbox_budget = max(120, int(ags_config().get("timeout") or 1800))
    except Exception:
        sandbox_budget = 1800
    timeout_s = max(60, sandbox_budget - 60)

    sid = sandbox.chat_session_id
    request_id = f"ask-{secrets.token_hex(8)}"
    with chat_mod._pending_lock:
        chat_mod._pending_questions[sid] = {
            "request_id": request_id,
            "question": q,
            "options": options,
            "allow_multiple": allow_multiple,
            "allow_free_text": allow_free_text,
            "timeout_s": timeout_s,
            "asked_at": time.time(),
            "answered": False,
        }
    sandbox.emit(
        "user_question",
        "向你提一个问题",
        request_id=request_id,
        question=q,
        options=options,
        allow_multiple=allow_multiple,
        allow_free_text=allow_free_text,
        timeout_s=timeout_s,
    )

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if sandbox.cancel_event is not None and sandbox.cancel_event.is_set():
            return _json_text(_stamp({
                "ok": False, "cancelled": True, "question": q,
                "error": "用户中断了任务",
            }, t0))
        with chat_mod._event_cbs_lock:
            ans = chat_mod._question_answers.get((sid, request_id))
            if ans is None:
                # 兜底：按会话取（历史上出现过前端 POST 的 request_id 与轮询不一致）。
                # **必须校验 request_id**：同一轮里连续两次提问时，会话级槽位里
                # 还留着上一次的答案，不校验就会「第二次提问立刻拿到上次的答案」，
                # 表现为 agent 问了却等于没问（实测 elapsed_ms=0 秒返回旧选项）。
                fb = chat_mod._question_pending.get(sid)
                if fb is not None and str(fb.get("request_id") or "") == request_id:
                    ans = {"answer": fb.get("answer", ""), "selected": fb.get("selected") or []}
                    # 消费掉，避免下一次提问又命中同一条
                    chat_mod._question_pending.pop(sid, None)
        if ans is not None:
            # 取走即删：同一 request_id 不会被二次消费，也避免字典无限增长
            with chat_mod._event_cbs_lock:
                chat_mod._question_answers.pop((sid, request_id), None)
            return _json_text(_stamp({
                "ok": True,
                "answer": ans.get("answer") or "",
                "selected": ans.get("selected") or [],
                "question": q,
            }, t0))
        time.sleep(0.3)

    if options and auto_select_on_timeout:
        sandbox.emit(
            "note",
            "提问超时，已自动采用第一个选项",
            request_id=request_id,
            picked=options[0],
            timeout_s=timeout_s,
        )
        return _json_text(_stamp({
            "ok": True,
            "answer": options[0],
            "selected": [options[0]],
            "question": q,
            "auto_default": True,
            "timed_out": True,
            "note": f"用户 {timeout_s}s 内未回答，已自动采用第一个选项继续",
        }, t0))
    return _json_text(_stamp({
        "ok": False, "timeout": True, "timed_out": True,
        "question": q, "answer": None, "selected": [], "auto_default": False,
        "error": f"等待约 {timeout_s}s 仍没有回答，沙箱即将到期",
    }, t0))


def _exec_open_result_view(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_open_result_view

    t0 = time.time()
    target = (args.get("target_file") or "").strip()
    if target:
        _pull_sandbox_ref_if_needed(target, sandbox)
    payload = handle_open_result_view({"target_file": target}, sandbox)
    return _json_text(_stamp(payload, t0))


def _exec_show_media(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_show_media

    t0 = time.time()
    rows = args.get("rows") or []
    for row in rows:
        if isinstance(row, list):
            for cell in row:
                if isinstance(cell, dict) and cell.get("path"):
                    _pull_sandbox_ref_if_needed(str(cell["path"]), sandbox)
    payload = handle_show_media({"rows": rows, "title": args.get("title") or ""}, sandbox)
    out = _json_text(_stamp(payload, t0))
    art = payload.get("artifact")
    if art:
        try:
            out += "\n@@NINE_GRID " + base64.b64encode(
                json.dumps(art, ensure_ascii=False).encode()
            ).decode()
        except Exception:
            pass
    return out


def _exec_media_model_params(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_media_model_params

    t0 = time.time()
    payload = handle_media_model_params(
        {
            "tool": args.get("tool") or "",
            "model": args.get("model") or "",
            "reference_image_count": args.get("reference_image_count"),
        },
        sandbox,
    )
    return _json_text(_stamp(payload, t0))


def _exec_memory_recall(args: dict[str, Any], sandbox: SandboxSession) -> str:
    from server.agent.platform_tools import handle_memory_recall

    t0 = time.time()
    payload = handle_memory_recall(
        {
            "query": args.get("query") or "",
            "scope": args.get("scope") or "all",
            "limit": args.get("limit") or 5,
        },
        sandbox,
    )
    return _json_text(_stamp(payload, t0))


_TOOL_DISPATCH = {
    "run_skill_script": _exec_run_skill_script,
    "image_generate": _exec_image_generate,
    "vision_analyze": _exec_vision_analyze,
    "download_url": _exec_download_url,
    "ask_user_question": _exec_ask_user_question,
    "open_result_view": _exec_open_result_view,
    "show_media": _exec_show_media,
    "media_model_params": _exec_media_model_params,
    "memory_recall": _exec_memory_recall,
}


async def _handle_rpc_message(msg: dict[str, Any], sandbox: SandboxSession) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = msg.get("method")
    rpc_id = msg.get("id")
    params = msg.get("params") or {}

    # Notifications（无 id）不返回 JSON-RPC 响应
    if rpc_id is None and method in ("notifications/initialized", "notifications/cancelled"):
        return None

    if method == "initialize":
        proto = str(params.get("protocolVersion") or "2025-03-26")
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "adcreativebuddy-tools", "version": "1.0.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": _TOOLS_SPEC}}

    if method == "tools/call":
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        fn = _TOOL_DISPATCH.get(name)
        if fn is None:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32601, "message": f"Unknown tool: {name}"},
            }
        try:
            text_out = await asyncio.to_thread(fn, arguments, sandbox)
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": text_out}],
                    "isError": False,
                },
            }
        except Exception as exc:
            logger.exception("ags_mcp.tool_fail · tool=%s sid=%s", name, sandbox.chat_session_id)
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [{"type": "text", "text": _json_text({"ok": False, "error": str(exc)})}],
                    "isError": True,
                },
            }

    if rpc_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


@router.post("/api/ags-mcp/{token}")
async def ags_mcp_post(token: str, request: Request) -> Response:
    sandbox = _require_sandbox(token)
    try:
        body = await request.json()
    except Exception:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
            status_code=400,
        )
    headers = {"Mcp-Session-Id": token}
    if isinstance(body, list):
        responses = []
        for item in body:
            res = await _handle_rpc_message(item, sandbox)
            if res is not None:
                responses.append(res)
        if not responses:
            return Response(status_code=202, headers=headers)
        return JSONResponse(responses, headers=headers)

    res = await _handle_rpc_message(body, sandbox)
    if res is None:
        return Response(status_code=202, headers=headers)
    return JSONResponse(res, headers=headers)


@router.get("/api/ags-mcp/{token}")
async def ags_mcp_get(token: str) -> Response:
    _require_sandbox(token)
    return Response(status_code=405, headers={"Allow": "POST, DELETE"})


@router.delete("/api/ags-mcp/{token}")
async def ags_mcp_delete(token: str) -> Response:
    _require_sandbox(token)
    return Response(status_code=200)



# ── LLM 调用探针：透明转发的同时记录 TTFT / usage / tok per s ──
def _llm_request_meta(body: bytes) -> dict[str, Any]:
    """只保留模型调用元信息，不落 prompt / 用户内容。"""
    meta: dict[str, Any] = {}
    try:
        data = json.loads(body.decode("utf-8", errors="replace"))
    except Exception:
        return meta
    if not isinstance(data, dict):
        return meta
    if data.get("model"):
        meta["model"] = str(data.get("model"))[:120]
    meta["stream"] = bool(data.get("stream"))
    msgs = data.get("messages")
    if isinstance(msgs, list):
        meta["message_count"] = len(msgs)
    tools = data.get("tools")
    if isinstance(tools, list):
        meta["tool_count"] = len(tools)
    for key in ("max_tokens", "max_completion_tokens", "temperature"):
        if data.get(key) is not None:
            meta[key] = data.get(key)
    return meta


def _usage_int(usage: dict[str, Any], *keys: str) -> int:
    for key in keys:
        try:
            value = usage.get(key)
            if value is not None and str(value).strip() != "":
                return max(0, int(value))
        except (TypeError, ValueError):
            continue
    return 0


class _LLMStreamProbe:
    """旁路读取 SSE/JSON，不改变上游字节，也不阻塞转发。"""

    def __init__(self, sandbox: SandboxSession, path: str,
                 request_meta: dict[str, Any], started_at: float) -> None:
        self.sandbox = sandbox
        self.path = path
        self.request_meta = request_meta or {}
        self.started_at = started_at
        self.headers_at = 0.0
        self.first_byte_at = 0.0
        self.first_content_at = 0.0
        self.first_reasoning_at = 0.0
        self.last_content_at = 0.0
        self.ended_at = 0.0
        self.http_status = 0
        self.content_type = ""
        self.is_sse = False
        self.sse_buf = ""
        self.json_buf = bytearray()
        self.usage: dict[str, Any] = {}
        self.model = str(self.request_meta.get("model") or "")
        self.finish_reason = ""
        self.output_chars = 0
        self.reasoning_chars = 0
        self.error = ""
        self.finished = False
        self.status = "ok"

    def set_response(self, status_code: int, content_type: str = "") -> None:
        self.http_status = int(status_code or 0)
        self.content_type = (content_type or "").lower()
        self.is_sse = "text/event-stream" in self.content_type
        self.headers_at = time.time()

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        now = time.time()
        if not self.first_byte_at:
            self.first_byte_at = now
        if self.is_sse or "event-stream" in self.content_type:
            self._feed_sse(chunk)
        else:
            # 非流式响应通常是一次 JSON；保留到结束再解析
            if len(self.json_buf) < 2 * 1024 * 1024:
                self.json_buf.extend(chunk[: 2 * 1024 * 1024 - len(self.json_buf)])

    def _feed_sse(self, chunk: bytes) -> None:
        self.sse_buf += chunk.decode("utf-8", errors="replace")
        while "\n" in self.sse_buf:
            line, self.sse_buf = self.sse_buf.split("\n", 1)
            line = line.rstrip("\r").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload or payload == "[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except Exception:
                continue
            if isinstance(obj, dict):
                self._consume_obj(obj)

    def _consume_obj(self, obj: dict[str, Any]) -> None:
        if obj.get("model"):
            self.model = str(obj.get("model"))[:120]
        err = obj.get("error")
        if err:
            if isinstance(err, dict):
                code = str(err.get("code") or "")
                msg = str(err.get("message") or err.get("message_zh") or err)
                self.error = f"{code}: {msg}"[:500] if code else msg[:500]
            else:
                self.error = str(err)[:500]
            self.status = "error"
        usage = obj.get("usage")
        if isinstance(usage, dict):
            self.usage.update(usage)
        choices = obj.get("choices")
        if not isinstance(choices, list):
            # 某些网关把 usage 放在顶层；也兼容直接 message 形态
            choices = []
        for choice in choices:
            if not isinstance(choice, dict):
                continue
            finish = choice.get("finish_reason")
            if finish:
                self.finish_reason = str(finish)
            delta = choice.get("delta")
            if not isinstance(delta, dict):
                delta = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            self._consume_delta(delta)
        # 少数模型把 reasoning_content 放在顶层
        self._consume_reasoning(obj)

    def _consume_reasoning(self, obj: dict[str, Any]) -> None:
        for key in ("reasoning_content", "reasoning"):
            value = obj.get(key)
            if isinstance(value, str) and value:
                now = time.time()
                if not self.first_reasoning_at:
                    self.first_reasoning_at = now
                self.reasoning_chars += len(value)

    def _consume_delta(self, delta: dict[str, Any]) -> None:
        for key in ("reasoning_content", "reasoning"):
            value = delta.get(key)
            if isinstance(value, str) and value:
                now = time.time()
                if not self.first_reasoning_at:
                    self.first_reasoning_at = now
                self.reasoning_chars += len(value)
        content = delta.get("content")
        text = ""
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "".join(
                str(part.get("text") or "")
                for part in content
                if isinstance(part, dict) and part.get("type") in ("text", "output_text")
            )
        if text:
            now = time.time()
            if not self.first_content_at:
                self.first_content_at = now
            self.last_content_at = now
            self.output_chars += len(text)

    def fail(self, exc: Any, status_code: int = 0) -> None:
        self.status = "error"
        self.error = str(exc)[:500]
        if status_code:
            self.http_status = int(status_code)

    def finish(self, status: str = "") -> None:
        if self.finished:
            return
        self.finished = True
        self.ended_at = time.time()
        if status and self.status != "error":
            self.status = status
        if not self.is_sse and self.json_buf:
            try:
                obj = json.loads(bytes(self.json_buf).decode("utf-8", errors="replace"))
                if isinstance(obj, dict):
                    self._consume_obj(obj)
            except Exception:
                pass
        if self.http_status >= 400 and self.status == "ok":
            self.status = "error"
        usage = self.usage if isinstance(self.usage, dict) else {}
        if (self.status == "ok" and not self.finish_reason
                and self.http_status == 200 and not (usage or self.output_chars)):
            self.status = "partial"
        input_tokens = _usage_int(usage, "prompt_tokens", "input_tokens")
        output_tokens = _usage_int(usage, "completion_tokens", "output_tokens")
        reasoning_tokens = _usage_int(usage, "reasoning_tokens")
        details = usage.get("completion_tokens_details")
        if isinstance(details, dict):
            reasoning_tokens = max(reasoning_tokens,
                                   _usage_int(details, "reasoning_tokens"))
        prompt_details = usage.get("prompt_tokens_details")
        cache_read = _usage_int(usage, "cache_read_input_tokens", "cached_tokens")
        if isinstance(prompt_details, dict):
            cache_read = max(cache_read,
                             _usage_int(prompt_details, "cached_tokens",
                                        "cache_read_tokens"))
        total_tokens = _usage_int(usage, "total_tokens")
        if not total_tokens:
            total_tokens = input_tokens + output_tokens
        first_token_at = self.first_content_at or self.first_reasoning_at or self.first_byte_at
        ttft_ms = int(max(0.0, (first_token_at - self.started_at) * 1000)) if first_token_at else 0
        duration_ms = int(max(0.0, (self.ended_at - self.started_at) * 1000))
        generation_ms = int(max(0.0, (self.last_content_at - (self.first_content_at or self.last_content_at)) * 1000)) if self.last_content_at else 0
        if generation_ms <= 0 and duration_ms > ttft_ms:
            generation_ms = max(0, duration_ms - ttft_ms)
        reasoning_ms = (int(max(0.0, (self.first_content_at - self.first_reasoning_at) * 1000))
                        if self.first_reasoning_at and self.first_content_at else 0)
        output_rate = 0.0
        rate_unit = "tok/s"
        if generation_ms > 0:
            if output_tokens:
                output_rate = round(output_tokens / (generation_ms / 1000.0), 2)
            elif self.output_chars:
                output_rate = round(self.output_chars / (generation_ms / 1000.0), 2)
                rate_unit = "char/s"
        metric = {
            "path": self.path,
            "model": self.model or "unknown",
            "stream": bool(self.is_sse or self.request_meta.get("stream")),
            "http_status": self.http_status,
            "status": self.status,
            "error": self.error,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "ttft_ms": ttft_ms,
            "duration_ms": duration_ms,
            "generation_ms": generation_ms,
            "reasoning_ms": reasoning_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "reasoning_tokens": reasoning_tokens,
            "cache_read_tokens": cache_read,
            "total_tokens": total_tokens,
            "output_chars": self.output_chars,
            "reasoning_chars": self.reasoning_chars,
            "tok_per_s": output_rate,
            "rate_unit": rate_unit,
            "finish_reason": self.finish_reason,
            "message_count": self.request_meta.get("message_count"),
            "tool_count": self.request_meta.get("tool_count"),
            "max_tokens": self.request_meta.get("max_tokens"),
        }
        try:
            self.sandbox.record_llm_call(metric)
        except Exception:
            logger.exception("llm_probe.record_fail · sid=%s",
                             getattr(self.sandbox, "chat_session_id", ""))


# ── TokenHub / OpenAI 兼容 LLM 透明流式代理（密钥不出宿主机）─────

_HOP_BY_HOP = {
    "host", "content-length", "connection", "keep-alive",
    "proxy-authenticate", "proxy-authorization", "te",
    "trailers", "transfer-encoding", "upgrade",
    "authorization", "x-api-key", "accept-encoding",
}

#: CodeBuddy CLI proprietary / sensitive headers that must never be forwarded upstream
#: (notably `x-user-id` carries `anonymous_<webhook_token>`).
_STRIPPED_PROXY_HEADERS = {
    "x-user-id",
    "x-codebuddy-request",
    "x-ide-type",
    "x-ide-name",
    "x-ide-version",
    "x-product",
    "x-private-data",
    "x-requested-with",
    "x-feature-module",
    "x-root-request-id",
    "x-conversation-id",
    "x-conversation-message-id",
    "x-conversation-request-id",
}
_STRIPPED_PROXY_HEADER_PREFIXES = (
    "x-agent-",
    "x-codebuddy-",
)

#: CodeBuddy CLI proprietary JSON keys rejected by strict OpenAI / TokenHub gateways.
_STRIPPED_TOP_LEVEL_BODY_KEYS = frozenset({
    "extra_vars",
    "cache_retention",
})
_STRIPPED_MESSAGE_KEYS = frozenset({
    "agent",
    "conversationRequestId",
})


def _sanitize_llm_proxy_headers(
    headers: Any,
    api_key: str,
) -> dict[str, str]:
    """Filter hop-by-hop and CodeBuddy-internal headers and inject upstream Bearer auth."""
    out: dict[str, str] = {}
    items = headers.items() if hasattr(headers, "items") else []
    for k, v in items:
        kl = k.lower()
        if kl in _HOP_BY_HOP or kl in _STRIPPED_PROXY_HEADERS:
            continue
        if any(kl.startswith(p) for p in _STRIPPED_PROXY_HEADER_PREFIXES):
            continue
        out[k] = v
    if api_key:
        out["Authorization"] = f"Bearer {api_key}"
    return out


def _sanitize_llm_proxy_body(path: str, body: bytes) -> bytes:
    """Strip CodeBuddy CLI proprietary fields from JSON `/chat/completions` payloads."""
    if not body or "chat/completions" not in (path or ""):
        return body
    try:
        obj = json.loads(body.decode("utf-8"))
    except Exception:
        return body
    if not isinstance(obj, dict):
        return body

    changed = False
    for k in list(obj.keys()):
        if k in _STRIPPED_TOP_LEVEL_BODY_KEYS:
            obj.pop(k, None)
            changed = True

    messages = obj.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            for mk in list(msg.keys()):
                if mk in _STRIPPED_MESSAGE_KEYS:
                    msg.pop(mk, None)
                    changed = True

    if not changed:
        return body
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _proxy_role_for_path(path: str) -> str:
    low = (path or "").lstrip("/").lower()
    if low.startswith("images/") or ("wand/" in low and "image" in low):
        return "image"
    if low.startswith("audio/") or ("wand/" in low and "tts" in low) or "ttsproxy/" in low:
        return "tts"
    return "agent"


def _normalize_upstream_error(status_code: int, raw_body: bytes, model: str = "") -> bytes | None:
    """Normalize integer error.code (e.g. TokenHub 429001) and add 402 activation hint."""
    from server.config import TOKENHUB_CONSOLE_URL

    try:
        parsed = json.loads(raw_body.decode("utf-8", errors="replace"))
    except Exception:
        parsed = None

    if status_code == 402:
        hint = (
            f"请前往腾讯云 TokenHub 控制台（{TOKENHUB_CONSOLE_URL}）开通模型"
            + (f" '{model}'" if model else "")
            + " 或检查账户额度。"
        )
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                if err.get("code") is not None:
                    err["code"] = str(err["code"])
                msg = str(err.get("message") or err.get("message_zh") or "Payment Required")
                if TOKENHUB_CONSOLE_URL not in msg:
                    err["message"] = f"{msg} — {hint}"
                return json.dumps(parsed, ensure_ascii=False).encode("utf-8")
        return json.dumps(
            {
                "error": {
                    "code": "402",
                    "type": "model_not_activated",
                    "message": f"{raw_body.decode('utf-8', errors='replace')[:300]} — {hint}",
                }
            },
            ensure_ascii=False,
        ).encode("utf-8")

    if isinstance(parsed, dict) and isinstance(parsed.get("error"), dict):
        err = parsed["error"]
        if isinstance(err.get("code"), int):
            err["code"] = str(err["code"])
            return json.dumps(parsed, ensure_ascii=False).encode("utf-8")
    return None


@router.api_route(
    "/api/ags-llm/{token}/v1/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE"],
)
async def ags_llm_proxy(token: str, path: str, request: Request) -> Response:
    from server.config import resolve_role_api_key, resolve_role_base_url

    sandbox = _require_sandbox(token)
    role = _proxy_role_for_path(path)
    upstream_base = resolve_role_base_url(role).rstrip("/")
    target_url = f"{upstream_base}/{path.lstrip('/')}"
    if request.url.query:
        target_url = f"{target_url}?{request.url.query}"

    api_key = resolve_role_api_key(role)
    fwd_headers = _sanitize_llm_proxy_headers(request.headers, api_key)

    raw_body = await request.body()
    body = _sanitize_llm_proxy_body(path, raw_body)
    request_meta = _llm_request_meta(body)
    # 只对 chat completions 做逐次模型打点，/models 等管理接口不生成伪调用
    probe = (_LLMStreamProbe(sandbox, path, request_meta, time.time())
             if "chat/completions" in path else None)
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=15.0, read=300.0, write=60.0, pool=30.0),
        trust_env=True,
    )
    try:
        req = client.build_request(
            method=request.method,
            url=target_url,
            headers=fwd_headers,
            content=body,
        )
        upstream = await client.send(req, stream=True)
    except Exception as exc:
        await client.aclose()
        if probe is not None:
            probe.fail(exc, 502)
            probe.finish("error")
        logger.warning("ags_llm_proxy.upstream_fail · path=%s · %s", path, exc)
        return JSONResponse({"error": f"LLM 上游不可达：{exc}"}, status_code=502)

    if probe is not None:
        probe.set_response(upstream.status_code, upstream.headers.get("content-type", ""))
    resp_headers = {
        k: v for k, v in upstream.headers.items()
        if k.lower() not in ("content-length", "transfer-encoding", "connection", "content-encoding")
    }

    # For non-2xx JSON errors (especially 402 model-not-activated and 429 integer code),
    # normalize body cleanly while preserving Retry-After and other response headers.
    if upstream.status_code >= 400:
        err_bytes = await upstream.aread()
        await upstream.aclose()
        await client.aclose()
        normalized = _normalize_upstream_error(
            upstream.status_code, err_bytes, model=str(request_meta.get("model") or "")
        )
        final_bytes = normalized if normalized is not None else err_bytes
        if probe is not None:
            probe.feed(final_bytes)
            probe.finish("error")
        return Response(
            content=final_bytes,
            status_code=upstream.status_code,
            headers=resp_headers,
            media_type="application/json" if normalized is not None else upstream.headers.get("content-type"),
        )

    async def _stream():
        completed = False
        try:
            async for chunk in upstream.aiter_bytes():
                if probe is not None:
                    probe.feed(chunk)
                yield chunk
            completed = True
        except Exception as exc:
            if probe is not None:
                probe.fail(exc)
            raise
        finally:
            if probe is not None:
                probe.finish("" if completed else "partial")
            await upstream.aclose()
            await client.aclose()

    return StreamingResponse(
        _stream(),
        status_code=upstream.status_code,
        headers=resp_headers,
        media_type=upstream.headers.get("content-type"),
    )

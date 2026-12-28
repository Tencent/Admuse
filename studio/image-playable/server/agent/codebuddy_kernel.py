"""CodeBuddyKernel · 用 codebuddy CLI 当 agent 内核。

支持双运行模式（SANDBOX_MODE=local|ags，默认 local）：
  - local 模式：在宿主机每会话隔离工作区（`$ADCREATIVEBUDDY_DATA_ROOT/workspaces/<uid>/<sid>`）
    以独立进程组启动 `@tencent-ai/codebuddy-code` CLI，模型调用走宿主临时 LLM 代理，真实 key 不出宿主。
  - ags 模式：在远端 AGS / E2B 沙箱内启动 codebuddy CLI，每轮结束后拉回 transcript 与 outputs/。
  - 事件：stream-json（system/assistant/tool_use/tool_result/result）
        → 转译成现有 NDJSON 事件流（前端零改动）。
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from typing import Any

from server.config import (
    DEFAULT_LLM_MODEL,
    DEFAULT_OPENAI_BASE_URL,
    ags_config,
    env,
    resolve_openai_api_key,
    resolve_openai_base_url,
    sandbox_mode,
)

logger = logging.getLogger("adcreativebuddy.codebuddy")

DEFAULT_CODEBUDDY_MODEL = env("CODEBUDDY_MODEL", DEFAULT_LLM_MODEL)
_STREAM_TIMEOUT = float(env("CODEBUDDY_STREAM_TIMEOUT", "1800"))   # 单轮整体上限 30min

# ── 内置工具白名单（--tools）──────────────────────────────────
# 背景：codebuddy CLI 默认带 69 个内置工具，schema 约 131KB（≈33k tokens）/次请求。
# `--disallowedTools` 只挡执行、**不删 schema**；`--tools` 白名单才会真正把它们
# 从请求里去掉（实测 49→43 个工具，工具 schema 129KB→81.5KB）。
# 这里只去掉本宿主用不到的 6 个重型工具（多 agent 工作流/团队/监视/定时/计划模式），
# 其余全部保留（含 Agent 子代理）。可用 CODEBUDDY_TOOLS 覆盖（逗号分隔；空=不限制）。
_DEFAULT_ALLOWED_TOOLS = [
    "Agent", "Read", "Write", "Edit", "Bash", "PowerShell", "Glob", "Grep",
    "ExitPlanMode", "TaskCreate", "TaskGet", "TaskUpdate", "TaskList",
    "WebFetch", "WebSearch", "TaskStop", "TaskOutput", "Skill",
    "Component", "Mods", "AskUserQuestion", "AskUserForStructuredInput",
    "StructuredOutput", "ToolSearch", "DeferExecuteTool",
    "SendUserMessage", "TeamDelete", "NotebookEdit", "LSP",
    "ImageGen", "ViewImage", "LibraryUpload", "ImageEdit",
    "Artifact", "ArtifactControl", "VideoGen", "AudioTranscribe",
    "EnterWorktree", "LeaveWorktree",
    "CronDelete", "CronList", "WeChatReply", "WeComReply",
    "PushNotification", "ReportFindings", "ComputerUse",
    "ListMcpResources", "ReadMcpResource", "WaitForMcpServers",
    "REPL", "A2AGetAgentCard", "A2ASendMessage", "A2AGetTask", "A2ACancelTask",
    "MessageColleague", "SpeakInChannel", "ChannelTasks", "CreateColleague",
    "CreateChannel", "ListColleagues", "ManageChannel", "DeleteColleague",
    "ManageColleague",
]
# 未设置 = 用默认白名单；显式设为空串 = 不限制（保留 CLI 全部工具）
_ALLOWED_RAW = os.environ.get("CODEBUDDY_TOOLS")
ALLOWED_TOOLS = (",".join(_DEFAULT_ALLOWED_TOOLS)
                 if _ALLOWED_RAW is None else _ALLOWED_RAW.strip())
_ALLOWED_SET = {x.strip() for x in ALLOWED_TOOLS.split(",") if x.strip()}

# 有意不放进白名单的工具（--tools 隐藏 schema）。init 列表里出现这些不算「漂移」。
_DROPPED_TOOLS = {"Workflow", "TeamCreate", "SendMessage",
                  "Monitor", "CronCreate", "EnterPlanMode"}

# CLI 升级后新增的内置工具（init 事件 tools − 白名单 − 有意移除），供 /healthz 展示
TOOL_DRIFT: dict[str, Any] = {"checked": False, "new": []}

# 每会话上一轮统计（自动路由：工具密集的续轮走快模型）
_LAST_TURN: dict[str, dict[str, Any]] = {}

# 单轮工具调用数告警阈值（到达时给前端发 note，提醒合并独立操作）
try:
    _TOOL_WARN_STEPS = sorted({int(x) for x in
                               os.environ.get("CODEBUDDY_TOOL_WARN", "25,50,100").split(",")
                               if x.strip().isdigit()})
except Exception:
    _TOOL_WARN_STEPS = [25, 50, 100]

# 模型调用了不在白名单里的工具 → CLI 返回这类错误；捕获后给前端发 tool_warning
_TOOL_UNAVAILABLE_RE = re.compile(
    r'tool\s*["\'`]?([A-Za-z0-9_.:-]{2,40})["\'`]?\s*'
    r'(?:does\s+not\s+exist|is\s+not\s+available|was\s+not\s+found|'
    r'not\s+found|is\s+not\s+allowed|is\s+disabled)',
    re.I)


# ── 会话环境装配（workspace 内的 .codebuddy 生态）──────────

_MAX_CONTEXT_RETRIES = 3      # 400 超上下文（prompt 被环境垃圾灌爆）自动清理后重试次数
# 网关/CLI 在不同模型上的措辞不统一，三种都要认：
#   "Input tokens exceed the model context limit."（DeepSeek 旧文案）
#   "Input exceeds the context limit (1048568 tokens). Please shorten the input."（新文案）
#   "context_length_exceeded"（OpenAI 风格）
_CONTEXT_LIMIT_RE = re.compile(
    r"input\s+(tokens?\s+)?exceed|exceeds?\s+the\s+(model\s+)?context\s+limit"
    r"|context[_ ]length[_ ]exceeded|please\s+shorten\s+the\s+input",
    re.I)
_MAX_429_RETRIES = 3          # 429 自动重试次数（每次按网关建议等待）
_RATE_LIMIT_RE = re.compile(r"429[^\n]*Rate limit|Rate limit exceeded", re.I)
_RATE_WAIT_RE = re.compile(r"Try again in (\d+)\s*s", re.I)


_BASH_EXIT_RE = re.compile(r"Exit Code:\s*(\d+|\(none\))")
_BASH_SIGNAL_RE = re.compile(r"Signal:\s*([A-Za-z0-9_]+|\(none\))")
_TOOL_ERROR_MARK_RE = re.compile(r"<tool_use_error>", re.IGNORECASE)
# MCP 工具返回的是转义后的 JSON（\"ok\": false），两种形态都认
_MCP_FAIL_RE = re.compile(r'\\?"ok\\?"\s*:\s*false')
_MCP_EXIT_CODE_RE = re.compile(r'\\?"exit_code\\?"\s*:\s*(-?\d+)')


def _bash_terminal_state(tool: str, text: str) -> tuple[bool, int | None, str | None]:
    """解析 codebuddy Bash 工具输出里的终态。

    返回 (是否有终态标记, exit_code, signal)。只有 Bash/PowerShell 且输出里
    带 `Exit Code:` / `Signal:` 时才算有标记；信号退出或退出码非 0 都必须判失败
    （此前只按文本里有没有 "error" 判断，SIGTERM 被杀仍显示 ok:true）。
    """
    if (tool or "") not in ("Bash", "PowerShell"):
        return False, None, None
    m_exit = _BASH_EXIT_RE.search(text or "")
    m_sig = _BASH_SIGNAL_RE.search(text or "")
    if not (m_exit or m_sig):
        return False, None, None
    exit_code = None
    if m_exit:
        g = m_exit.group(1)
        exit_code = None if g == "(none)" else int(g)
    signal_name = None
    if m_sig and m_sig.group(1) != "(none)":
        signal_name = m_sig.group(1).upper()
    return True, exit_code, signal_name


def _tool_result_state(tool: str, text: str,
                       explicit_error: bool = False
                       ) -> tuple[bool, bool, int | None, str | None]:
    """判定工具结果是否成功：返回 (has_terminal, ok, exit_code, signal)。

    只认结构化失败信号，不再匹配任意 "error" 子串——Read/Grep 的内容本身可能
    含 console.error / onerror / TypeError，之前会把成功的读取标成 ❌
    （sess-8931b0fd805d40c1 里 2 个 Read + 2 个 Grep 就是这么误判的）：
      - CLI 显式 is_error 或输出 `<tool_use_error>…</tool_use_error>`；
      - Bash/PowerShell 的 Exit Code / Signal 终态；
      - MCP 工具返回 JSON 里的 "ok": false 或非 0 exit_code。
    """
    has_term, exit_code, term_signal = _bash_terminal_state(tool, text or "")
    if has_term:
        return True, (exit_code == 0 and term_signal is None), exit_code, term_signal
    if explicit_error or _TOOL_ERROR_MARK_RE.search(text or ""):
        return False, False, None, None
    if str(tool or "").startswith("mcp__"):
        head = (text or "")[:4000]
        if _MCP_FAIL_RE.search(head):
            return False, False, None, None
        m_exit = _MCP_EXIT_CODE_RE.search(head)
        if m_exit and int(m_exit.group(1)) != 0:
            return False, False, None, None
    return False, True, None, None


# CLI 在 Bash 工具里 spawn /bin/sh 失败时只写日志、不返回 tool_result（CLI 缺陷），
# 主流程只能等到 watchdog。扫 CLI 会话日志可以几秒内识别（sess-19f36c5ab7b246f1）。
def _payload_from_tool_text(text: str) -> dict[str, Any] | None:
    """MCP tool result 常见形态：JSON 字符串，或 [{"type":"text","text":"<json>"}]。"""
    try:
        value = json.loads((text or "").strip())
    except Exception:
        return None
    if isinstance(value, dict):
        if isinstance(value.get("text"), str) and len(value) <= 3:
            try:
                nested = json.loads(value["text"])
                return nested if isinstance(nested, dict) else None
            except Exception:
                return None
        return value
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                try:
                    nested = json.loads(item["text"])
                    if isinstance(nested, dict):
                        return nested
                except Exception:
                    continue
    return None


def _record_mcp_usage(chat_session: Any, tool_name: str, text: str) -> dict[str, Any] | None:
    """Record image/vision usage from the tool payload in the main server process.

    MCP server 是独立进程，session_index 的可靠写入点在主进程；因此这里从
    tool_result 的 JSON 回执里取 usage/cost。没有 provider 返回的字段时不猜费用。
    """
    payload = _payload_from_tool_text(text)
    if not isinstance(payload, dict):
        return None
    success = payload.get("ok")
    if success is None:
        success = payload.get("success")
    if success is False:
        return None
    kind = ""
    model = ""
    if tool_name in (
        "mcp__adcreativebuddy-tools__image_generate",
        "mcp__adcreativebuddy_tools__image_generate",
        "mcp__image-tools__image_gen",
        "mcp__image-tools__edit_image",
    ):
        kind = "image"
        model = str(payload.get("image_model") or payload.get("model") or "").strip()
    elif tool_name in (
        "mcp__adcreativebuddy-tools__vision_analyze",
        "mcp__adcreativebuddy_tools__vision_analyze",
    ):
        kind = "vision"
        model = str(payload.get("vision_model") or "vision").strip()
    else:
        return None
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else None
    cost = payload.get("cost_usd") if isinstance(payload.get("cost_usd"), (int, float)) else None
    try:
        from server.agent.session_index import get_index
        get_index().record_usage(
            session_id=str(getattr(chat_session, "id", "") or ""),
            user_id=getattr(chat_session, "user_id", "default") or "default",
            kind=kind,
            model=model or "unknown",
            usage=usage,
            cost_usd=cost,
            cost_source=str(payload.get("cost_source") or ""),
            raw=payload,
        )
    except Exception:
        logger.exception("codebuddy.tool_usage_record_fail · tool=%s", tool_name)
    return {"kind": kind, "model": model, "usage": usage, "cost_usd": cost}


def _terminate_proc(proc: Any) -> None:
    """Terminate either a local POSIX process group or an AGS remote stream handle."""
    if isinstance(proc, subprocess.Popen):
        from server.agent.local_kernel import kill_process_group
        kill_process_group(proc)
        return
    try:
        proc.kill()
    except Exception:
        pass


class CodeBuddyKernel:
    """codebuddy CLI 内核。send() = 一次 headless 轮次（--resume 续会话）。"""

    def __init__(self) -> None:
        logger.info("codebuddy_kernel.init · runtime=%s · model=%s",
                    sandbox_mode(), DEFAULT_CODEBUDDY_MODEL)

    # ── 对外接口（chat.py 统一使用）─────

    def send(self, chat_session: Any, user_text: str, sandbox: Any,
             model_override: str = "", on_event: Any = None,
             cancel_event: Any = None, _retry: int = 0,
             _retry_ctx: int = 0) -> Any:
        from server.agent.kernel import AgentReply
        from server.agent.model_config import route_agent_model
        sid = chat_session.id
        requested_model = (model_override or chat_session.preferred_llm_model or "").strip()
        _last = _LAST_TURN.get(sid) or {}
        model, route_reason = route_agent_model(
            requested_model, user_text, int(_last.get("tool_count") or 0))
        model = model or DEFAULT_CODEBUDDY_MODEL
        mode = sandbox_mode()
        logger.info("codebuddy.route · sid=%s · runtime=%s · requested=%s → model=%s (%s)",
                    sid, mode, requested_model or "(default)", model, route_reason)

        from server.skills_registry.workspace import _session_workspace
        ws = _session_workspace(sandbox)

        events: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        tool_calls_out: list[dict[str, Any]] = []
        final_text = ""
        actual_model = model
        interrupted = {"sent": False}

        def _emit(etype: str, label: str, **detail: Any) -> None:
            evt = {"ts": time.time(), "type": etype, "label": label,
                   "detail": detail}
            events.append(evt)
            if on_event:
                try:
                    on_event(evt)
                except Exception:
                    logger.exception("codebuddy on_event error")

        # 绑定宿主侧 emitter（宿主 HTTP MCP 的确认卡/提问/阶段事件直接走这里进前端流）
        sandbox._emitter = lambda etype, label="", detail=None: _emit(
            etype, label, **(detail if isinstance(detail, dict) else {}))

        _emit("init", f"codebuddy 启动 · model={model}",
              model=model, requested_model=requested_model or "(default)",
              route=route_reason, session_id=sid, workspace=str(ws),
              kernel="codebuddy", runtime=mode)

        from server.agent import local_kernel
        from server.agent.ags_sandbox import REMOTE_MCP_JSON, REMOTE_WORKSPACE, ags_manager
        cfg = ags_config()
        mcp_url = f"{cfg['callback_base']}/api/ags-mcp/{sandbox.webhook_token}"

        if local_kernel.local_enabled():
            # 本地模式：跳过 AGS，在宿主隔离工作区准备资产并直接跑 CLI。
            try:
                local_kernel.prepare_assets(
                    ws, allowed_skills=list(getattr(sandbox, "allowed_skills", []) or []))
                local_kernel.write_mcp_config(ws, mcp_url=mcp_url)
            except Exception as exc:
                logger.exception("codebuddy.local_prepare_fail · sid=%s", sid)
                return AgentReply(
                    text=f"本地内核准备失败：{exc}",
                    artifacts=[], tool_calls=[], events=events, model=model,
                    turns=[], openai_assistant_dump={}, tool_result_messages=[],
                )
            sandbox.ags_sandbox_id = f"local-{sid}"
            _emit("note", f"本地内核已就绪（{ws.name}）",
                  workspace=str(ws), local=True)
            ensured = None
        else:
            try:
                ensured = ags_manager.ensure(
                    session_id=sid,
                    existing_sandbox_id=str(getattr(chat_session, "ags_sandbox_id", "") or ""),
                    allowed_skills=list(getattr(sandbox, "allowed_skills", []) or []),
                    mcp_url=mcp_url,
                    host_ws=ws,
                )
            except Exception as exc:
                logger.exception("codebuddy.ags_ensure_fail · sid=%s", sid)
                return AgentReply(
                    text=f"AGS 沙箱准备失败：{exc}",
                    artifacts=[], tool_calls=[], events=events, model=model,
                    turns=[], openai_assistant_dump={}, tool_result_messages=[],
                )
            sandbox.ags_sandbox_id = ensured.sandbox_id
        if ensured is not None:
            if getattr(chat_session, "ags_sandbox_id", "") != ensured.sandbox_id:
                chat_session.ags_sandbox_id = ensured.sandbox_id
            _emit(
                "note",
                f"AGS 沙箱已就绪（{'复用' if ensured.reused else '新建'} · {ensured.sandbox_id[:12]}）",
                sandbox_id=ensured.sandbox_id,
                reused=ensured.reused,
                prewarmed=ensured.prewarmed,
                cli_uploaded=ensured.cli_uploaded,
                assets_synced=ensured.assets_synced,
                transcript_restored=ensured.transcript_restored,
            )
        on_change = getattr(chat_session, "_on_change", None)
        if callable(on_change):
            try:
                on_change()
            except Exception:
                logger.exception("codebuddy.save_sandbox_id_fail · sid=%s", sid)

        # 仅 AGS 模式需要沙箱回连宿主探活；local 模式本机直连 127.0.0.1，跳过 curl 探活。
        if ensured is not None:
            _cb = str(cfg["callback_base"]).rstrip("/")
            _probe_url = f"{_cb}/healthz"
            try:
                _rc, _out, _err, _to = ags_manager.run_command(
                    ensured.sandbox_id,
                    ["curl", "-sS", "-m", "5", "-o", "/dev/null", "-w", "%{http_code}",
                     _probe_url],
                    timeout=10,
                )
            except Exception as exc:
                _rc, _out, _err, _to = 1, "", str(exc), False
            if _rc != 0 or not (_out or "").strip().endswith("200"):
                _detail = ((_err or "").strip() or (_out or "").strip() or f"exit={_rc}")[:300]
                _emit("note", "AGS 沙箱无法回连宿主，已终止本轮",
                      callback_base=_cb, error=_detail)
                return AgentReply(
                    text=(f"AGS 沙箱无法回连宿主 {_cb}（{_detail}）。\n"
                          "MCP 工具与 LLM 代理都依赖该地址，CLI 会一直等待导致会话卡住。\n"
                          "请把 AGS_CALLBACK_BASE 设置为 AGS 沙箱可访问的宿主地址/域名，"
                          "或在 AGS 网络策略中放通宿主 IP 与端口后重试。"),
                    artifacts=[], tool_calls=[], events=events, model=model,
                    turns=[], openai_assistant_dump={}, tool_result_messages=[],
                )

        cli_flags = [
            "-p",
            "--resume", sid,
            "--resume-create-missing",
            "--autocompact", "auto",
            "--output-format", "stream-json",
            "--model", model,
            "--permission-mode", "bypassPermissions",
            "--mcp-config", REMOTE_MCP_JSON,
            "--disallowedTools", "ImageGen,ViewImage",
        ]
        # 注意：--tools 必须作为独立选项放在 --setting-sources 之前；
        # 以前插到 --setting-sources 与 project 之间，新 CLI 会把工具列表当成 prompt 前缀。
        if ALLOWED_TOOLS:
            cli_flags += ["--tools", ALLOWED_TOOLS]
        cli_flags += ["--setting-sources", "project"]
        cli_flags.append(user_text)

        # 默认在 local 与 ags 两种模式都走宿主临时 LLM 代理，确保真实 OPENAI_API_KEY 永不进入子进程。
        if cfg["llm_proxy"] and sandbox.webhook_token:
            llm_base = f"{cfg['callback_base']}/api/ags-llm/{sandbox.webhook_token}/v1"
            llm_key = sandbox.webhook_token
        else:
            llm_base = resolve_openai_base_url() or DEFAULT_OPENAI_BASE_URL
            llm_key = resolve_openai_api_key() or ""

        ags_env = {
            "CODEBUDDY_API_KEY": llm_key,
            "CODEBUDDY_BASE_URL": llm_base,
            "CODEBUDDY_DISABLE_SHELL_SNAPSHOT": "1",
            "CODEBUDDY_DEFER_TOOL_LOADING": "0",
            "PYTHONDONTWRITEBYTECODE": "1",
            "ADCREATIVEBUDDY_SESSION_WORKSPACE": REMOTE_WORKSPACE,
            "ADCREATIVEBUDDY_SKILL_OUTPUT_DIR": f"{REMOTE_WORKSPACE}/outputs",
            "ADCREATIVEBUDDY_SKILL_WORK_DIR": f"{REMOTE_WORKSPACE}/work",
            "ADCREATIVEBUDDY_SKILL_DOWNLOAD_DIR": f"{REMOTE_WORKSPACE}/downloads",
            "ADCREATIVEBUDDY_SCRATCH_DIR": "/tmp",
        }
        inet_env = (env("CODEBUDDY_INTERNET_ENVIRONMENT") or env("CODEBUDDY_INET_ENV") or "").strip()
        if inet_env:
            ags_env["CODEBUDDY_INTERNET_ENVIRONMENT"] = inet_env
        logger.info("codebuddy.send · sid=%s sbx=%s prompt_chars=%d local=%s",
                    sid, sandbox.ags_sandbox_id, len(user_text),
                    local_kernel.local_enabled())
        try:
            if local_kernel.local_enabled():
                proc = local_kernel.spawn_cli(ws=ws, cli_flags=cli_flags, envs=ags_env)
            else:
                proc = ags_manager.run_cli_stream(
                    ensured.sandbox_id,
                    cli_flags,
                    ags_env,
                    cwd=REMOTE_WORKSPACE,
                )
        except Exception as exc:
            logger.exception("codebuddy.spawn_fail · sid=%s", sid)
            return AgentReply(
                text=f"启动 codebuddy 失败：{exc}",
                artifacts=[], tool_calls=[], events=events, model=model,
                turns=[], openai_assistant_dump={}, tool_result_messages=[],
            )
        # 取消 watcher（kill 进程组）
        def _watch_cancel() -> None:
            if cancel_event is None:
                return
            # 轮询监听：原来是 wait(0.5) 一次，用户在 0.5s 之后点「中断」就永远收不到。
            while True:
                if cancel_event.wait(0.3):
                    break
                try:
                    if proc.poll() is not None:   # CLI 已自行结束
                        return
                except Exception:
                    pass
            interrupted["sent"] = True
            try:
                _terminate_proc(proc)
                logger.info("codebuddy.cancel · sid=%s sbx=%s pid=%s",
                            sid, sandbox.ags_sandbox_id, getattr(proc, "pid", None))
            except Exception:
                logger.exception("codebuddy.cancel_fail · sid=%s", sid)
        if cancel_event is not None:
            threading.Thread(target=_watch_cancel, daemon=True).start()

        # stderr 收集线程（不干扰 stdout 流）
        stderr_buf: list[str] = []
        def _drain_err() -> None:
            try:
                for line in proc.stderr:
                    stderr_buf.append(line)
            except Exception:
                pass
        threading.Thread(target=_drain_err, daemon=True).start()

        # 逐行解析 stream-json → 事件
        final_text = ""
        # ── 打点：工具耗时 / 模型调用次数 / token 用量（每轮汇总，日志 + result 事件）──
        turn_started = time.time()
        tool_started: dict[str, float] = {}
        tool_use_count = 0
        _warned_steps: set[int] = set()     # 已发过的工具数阈值提醒
        tool_ms_total = 0.0
        tool_intervals: list[tuple[float, float]] = []   # 工具占用时间窗（算并集，排除并行/排队重叠）
        timeout_count = 0
        warned_tools: set[str] = set()   # 本轮已告警过的「不可用工具」，避免刷屏
        slowest_tool = {"tool": "", "ms": 0}
        llm_calls = 0
        stage_turns: list[dict[str, Any]] = []   # 阶段文本独立 turn（供 _persist_reply 落盘）
        pending_text_holder: dict[str, str] = {"text": ""}

        def _flush_pending_text() -> None:
            txt = (pending_text_holder.get("text") or "").strip()
            if txt:
                # 模型在正文里说「Tool X does not exist」也算用到了白名单外工具 → 告警
                m_un = _TOOL_UNAVAILABLE_RE.search(txt[:4000])
                if m_un and m_un.group(1) not in warned_tools:
                    bad = m_un.group(1)
                    warned_tools.add(bad)
                    _emit("tool_warning", f"引用了不可用工具 {bad}",
                          tool=bad, message=txt[:300],
                          hint="该工具不在宿主白名单（--tools）中，已从模型工具集移除")
                _emit("assistant_text", "阶段输出", text=txt,
                      length=len(txt), intermediate=True)
                # 阶段文本作为独立 turn 落盘（刷新回放可见）
                stage_turns.append({
                    "openai_assistant_dump": {}, "tool_calls_front": [],
                    "text": txt, "tool_result_messages": [], "model": "",
                    "created_at": time.time(),   # 阶段文本真实产出时刻（回放显示时间用）
                })
            pending_text_holder["text"] = ""

        tool_pending: dict[str, dict[str, Any]] = {}

        # ── 工具卡死 watchdog ──
        # 实测 codebuddy CLI 偶发 Bash 工具 `spawn /bin/sh ENOENT` 后**不返回
        # tool_result**，整轮永久挂起（sess-8471df2038824715 卡 20+ 分钟）。
        # 这里兜底：某工具发出后长时间没有结果 → 发失败事件 + 杀 CLI 结束本轮，
        # 让用户能立即重试，而不是一直转圈。
        stall_bash_s = float(env("CODEBUDDY_BASH_STALL_S", "180"))
        stall_tool_s = float(env("CODEBUDDY_TOOL_STALL_S", "900"))
        stall_state = {"hit": False}

        def _watch_tool_stall() -> None:
            while True:
                time.sleep(5)
                if stall_state["hit"]:
                    return
                try:
                    if proc.poll() is not None:
                        return
                except Exception:
                    return
                now = time.time()
                stalled = []
                for tid, started_ts in list(tool_started.items()):
                    info = tool_pending.get(tid) or {}
                    name = str(info.get("tool") or "")
                    limit = stall_bash_s if name in ("Bash", "PowerShell") else stall_tool_s
                    elapsed = now - started_ts
                    if elapsed > limit:
                        stalled.append((name or "?", elapsed, limit, ""))
                if not stalled:
                    continue
                stall_state["hit"] = True
                for name, elapsed, limit, reason in stalled:
                    _emit("tool_result", "工具返回",
                          tool=name, ok=False, timed_out=True,
                          duration_ms=int(elapsed * 1000),
                          exit_code=None, signal=None,
                          exec_ms=None, queue_ms=None, batch_size=1,
                          wait_user=False,
                          content_head=(reason or
                                        f"tool stalled > {int(limit)}s without result; "
                                        "CLI turn terminated by host watchdog"))
                    _emit("note",
                          f"工具卡死已终止：{name}",
                          tool=name, elapsed_s=int(elapsed), limit_s=int(limit),
                          hint="CLI 未返回 tool_result；本轮已终止，可直接重试")
                    logger.warning(
                        "codebuddy.tool_stall · sid=%s · tool=%s elapsed=%.0fs limit=%.0fs",
                        sid, name, elapsed, limit)
                try:
                    _terminate_proc(proc)
                except Exception:
                    logger.exception("codebuddy.tool_stall.kill_fail · sid=%s", sid)
                return

        threading.Thread(target=_watch_tool_stall, daemon=True).start()

        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                frame = json.loads(line)
            except Exception:
                continue
            ftype = frame.get("type")

            # ── 白名单漂移监测：CLI 升级后新增的内置工具（init 事件里能看到全量工具）──
            if ftype == "system" and frame.get("subtype") == "init":
                _names = [str(x) for x in (frame.get("tools") or [])]
                _new = sorted(x for x in _names
                              if x not in _ALLOWED_SET and x not in _DROPPED_TOOLS
                              and not x.startswith("mcp__"))
                TOOL_DRIFT["checked"] = True
                if _new:
                    TOOL_DRIFT["new"] = _new
                    logger.warning(
                        "codebuddy.tools.drift · CLI 内置工具不在白名单（考虑加入 CODEBUDDY_TOOLS）: %s",
                        _new)
                continue

            if ftype == "result" and frame.get("is_error"):
                # CLI 级错误（如 400 超上下文）→ 取 errors[0] 透传给前端，可读可诊断
                errs = frame.get("errors") or [str(frame.get("error") or "未知错误")]
                detail = str(errs[0])[:300]
                _emit("result", "结束 · 内核错误", error=detail)
                if not final_text:
                    final_text = f"codebuddy 执行出错：{detail}"
                continue

            if ftype == "error":
                # 传输层错误帧 → 当作最终文本透传，便于前端可见
                _emit("result", "结束 · codebuddy 错误", error=str(frame)[:300])
                final_text = f"codebuddy 错误：{str(frame.get('error'))[:200]}"
                continue

            if ftype == "assistant":
                msg = frame.get("message") or {}
                # 缓冲式：一帧里的文本先攒着——若同帧/后续帧跟工具调用（skill 协议的
                # 阶段输出），在 tool_use 时外显并落成独立 turn；若这是最终回复
                # （result 帧随后），由 done 承载，避免重复展示。
                frame_texts: list[str] = []
                has_tool = False
                for c in msg.get("content") or []:
                    ctype = c.get("type")
                    if ctype == "text":
                        txt = (c.get("text") or "").strip()
                        if txt:
                            frame_texts.append(txt)
                    elif ctype == "tool_use":
                        has_tool = True
                        _flush_pending_text()   # 上一帧未落盘的叙述先成阶段
                        name = c.get("name") or ""
                        # ── 白名单外工具告警 ──
                        # CLI 的 --tools 只把工具从请求 schema 里隐藏，**并不阻止执行**：
                        # 模型按上下文/提示词仍可能直接调用（实测 Bash 被移除后依然执行成功）。
                        # 所以这里按实际 tool_use 名字判定，前端弹告警。
                        if (_ALLOWED_SET and name and name not in _ALLOWED_SET
                                and not name.startswith("mcp__")
                                and name not in warned_tools):
                            warned_tools.add(name)
                            _emit("tool_warning", f"调用了白名单外工具 {name}",
                                  tool=name,
                                  message="该工具不在 CODEBUDDY_TOOLS 白名单中；CLI 仍会执行",
                                  hint="如确需使用请把该工具加入白名单；否则应在 skill/提示词里避免调用")
                        tool_pending[c.get("id", "")] = {"tool": name,
                                                          "args": c.get("input") or {}}
                        tool_started[c.get("id", "")] = time.time()
                        tool_use_count += 1
                        for _step in _TOOL_WARN_STEPS:
                            if tool_use_count >= _step and _step not in _warned_steps:
                                _warned_steps.add(_step)
                                _emit("note", f"本轮已调用 {_step} 次工具",
                                      tool_calls=tool_use_count,
                                      hint="后续相互独立的读写/检查请合并到同一批，减少模型往返；"
                                           "大文件用 grep/分段读，避免整文件重复读取")
                        tool_calls_out.append({"id": c.get("id"),
                                               "tool": name,
                                               "args": c.get("input") or {}})
                        _emit("tool_use", f"调用 {name}", tool=name,
                              args=c.get("input") or {}, pending=True)
                if frame_texts:
                    joined = "\n\n".join(frame_texts)
                    if has_tool:
                        # 调用工具前的阶段叙述 → 立即外显并落盘
                        pending_text_holder["text"] = joined
                        _flush_pending_text()
                    else:
                        # 纯文本帧：可能是中间叙述也可能是最终回复。
                        # 若之前已有未落盘的文本（另一帧），说明是连续叙述 → 先把旧的落盘。
                        if pending_text_holder.get("text"):
                            _flush_pending_text()
                        pending_text_holder["text"] = joined
                if msg.get("model"):
                    actual_model = msg["model"]
                if msg.get("usage"):
                    llm_calls += 1

            elif ftype == "user":
                for c in (frame.get("message") or {}).get("content") or []:
                    if isinstance(c, dict) and c.get("type") == "tool_result":
                        tid = c.get("tool_use_id", "")
                        tname = tool_pending.get(tid, {}).get("tool", "?")
                        started = tool_started.pop(tid, None)
                        now_ts = time.time()
                        # 并发度：与其它工具的执行时间窗重叠的数量（同批并行/排队都能反映）
                        batch_n = 1
                        if started is not None:
                            for _a, _b in tool_intervals:
                                if _a < now_ts and _b > started:
                                    batch_n += 1
                            for _st in tool_started.values():
                                if _st < now_ts:
                                    batch_n += 1
                        dur_ms = int((now_ts - started) * 1000) if started else None
                        if dur_ms is not None:
                            tool_ms_total += dur_ms
                            tool_intervals.append((started, now_ts))
                            if dur_ms > slowest_tool["ms"]:
                                slowest_tool = {"tool": tname, "ms": dur_ms}
                        content = c.get("content")
                        text_out = ""
                        if isinstance(content, list):
                            text_out = " ".join(
                                x.get("text", "") for x in content
                                if isinstance(x, dict))
                        elif isinstance(content, str):
                            text_out = content
                        usage_meta = _record_mcp_usage(chat_session, tname, text_out) or {}
                        # 超时识别：run_skill_script 返回 timed_out / Bash 超时记录退出码 124
                        head_lc = text_out.lower()[:2000]
                        # 只认结构化超时标记：run_skill_script 的 "timed_out": true / Exit Code 124。
                        # 不能匹配任意 "timed out" 子串——Grep 命中的文件内容里也可能出现这句话
                        # （sess-e819b607cf6446cf 就因此误报过一次 timeout）。
                        timed_out = ('"timed_out": true' in head_lc or '"timed_out":true' in head_lc
                                     or 'exit code: 124' in head_lc)
                        # 只认结构化失败信号（is_error / <tool_use_error> / MCP "ok":false /
                        # Bash 终态），不要用 "error" 子串：Read/Grep 内容里可能就有
                        has_term, ok, exit_code, term_signal = _tool_result_state(
                            tname, text_out, explicit_error=bool(c.get("is_error")))
                        if has_term:
                            # 124=timeout；137/143/130=被 SIGKILL/SIGTERM/SIGINT 终止（128+sig）
                            if (term_signal in ("SIGTERM", "SIGKILL")
                                    or exit_code in (124, 130, 137, 143)):
                                timed_out = True
                        if timed_out:
                            timeout_count += 1
                        # 调用了白名单外的工具 → 前端告警（模型可能仍然"幻想"调用被移除的工具）
                        m_un = _TOOL_UNAVAILABLE_RE.search(text_out[:4000])
                        if m_un:
                            bad = m_un.group(1)
                            if bad not in warned_tools:
                                warned_tools.add(bad)
                                _emit("tool_warning", f"调用了不可用工具 {bad}",
                                      tool=bad, message=text_out[:300],
                                      hint="该工具不在宿主白名单（--tools）中，已从模型工具集移除；"
                                           "如确需使用请把它加回白名单")
                        # 脚本自己报的执行耗时（不受同批排队影响，可与 dur_ms 对比看排队时间）
                        exec_ms = None
                        # MCP 返回是转义后的 JSON（\"elapsed_ms\": N），且可能出现在较长文本里
                        m_el = re.search(r'\\?"elapsed_ms\\?"\s*:\s*(\d+)', text_out[:20000])
                        if m_el:
                            exec_ms = int(m_el.group(1))
                        if exec_ms is None and batch_n == 1 and dur_ms is not None:
                            # 独占一批：没有同批排队，总耗时就是执行耗时
                            exec_ms = dur_ms
                        queue_ms = (max(0, dur_ms - exec_ms)
                                    if (dur_ms is not None and exec_ms is not None) else None)
                        _emit("tool_result", "工具返回", duration_ms=dur_ms,
                              tool=tname,
                              media_kind=usage_meta.get("kind"),
                              model=usage_meta.get("model"),
                              usage=usage_meta.get("usage"),
                              cost_usd=usage_meta.get("cost_usd"),
                              # 提问类工具的耗时主要是「等用户回答」，单列出来避免算成计算耗时
                              wait_user=(tname in (
                                  "mcp__adcreativebuddy-tools__ask_user_question",
                                  "mcp__adcreativebuddy_tools__ask_user_question",
                              )),
                              timed_out=timed_out,
                              exit_code=exit_code,
                              signal=term_signal,
                              exec_ms=exec_ms,
                              queue_ms=queue_ms,
                              batch_size=batch_n,
                              ok=ok,
                              content_head=text_out[:200])
                        # 产物嗅探（image_generate/video/html URL）
                        self._sniff_artifacts(text_out, artifacts, _emit)

            elif ftype == "result":
                pending_text_holder["text"] = ""   # 阶段文本已外显或作废；最终文本以 result 为准
                final_text = frame.get("result") or ""
                # ── 每轮耗时汇总（日志打点 + result 事件，便于事后分析慢在哪）──
                elapsed_ms = int((time.time() - turn_started) * 1000)
                usage = frame.get("usage") or {}
                llm_metrics = list(getattr(sandbox, "llm_calls", None) or [])
                try:
                    from server.agent.session_index import get_index
                    if llm_metrics:
                        # CodeBuddy result.usage 是当前 CLI 会话累计值；多轮会重复
                        # 累计前几轮 token。有逐次 LLM 代理指标时按本轮实际调用聚合。
                        grouped: dict[str, dict[str, int]] = {}
                        for metric in llm_metrics:
                            mm = str(metric.get("model") or actual_model or model)
                            row = grouped.setdefault(mm, {
                                "input_tokens": 0, "output_tokens": 0,
                                "cache_read_input_tokens": 0, "total_tokens": 0,
                                "calls": 0,
                            })
                            in_tok = int(metric.get("input_tokens") or 0)
                            out_tok = int(metric.get("output_tokens") or 0)
                            cache_tok = int(metric.get("cache_read_tokens") or 0)
                            total_tok = int(metric.get("total_tokens") or (in_tok + out_tok))
                            row["input_tokens"] += in_tok
                            row["output_tokens"] += out_tok
                            row["cache_read_input_tokens"] += cache_tok
                            row["total_tokens"] += total_tok
                            row["calls"] += 1
                        usage = {
                            "input_tokens": sum(r["input_tokens"] for r in grouped.values()),
                            "output_tokens": sum(r["output_tokens"] for r in grouped.values()),
                            "cache_read_input_tokens": sum(r["cache_read_input_tokens"] for r in grouped.values()),
                            "total_tokens": sum(r["total_tokens"] for r in grouped.values()),
                        }
                        llm_calls = len(llm_metrics)
                        for mm, row in grouped.items():
                            get_index().record_usage(
                                session_id=sid,
                                user_id=getattr(chat_session, "user_id", "default") or "default",
                                kind="llm",
                                model=mm,
                                usage={
                                    "input_tokens": row["input_tokens"],
                                    "output_tokens": row["output_tokens"],
                                    "cache_read_input_tokens": row["cache_read_input_tokens"],
                                    "total_tokens": row["total_tokens"],
                                },
                                cost_source="llm_probe",
                                call_count=row["calls"],
                            )
                    else:
                        _cost = frame.get("total_cost_usd")
                        if _cost is None:
                            _cost = frame.get("cost_usd")
                        get_index().record_usage(
                            session_id=sid,
                            user_id=getattr(chat_session, "user_id", "default") or "default",
                            kind="llm",
                            model=actual_model or model,
                            usage=usage,
                            cost_usd=_cost,
                            cost_source="codebuddy_result" if _cost is not None else "",
                            raw=frame,
                        )
                except Exception:
                    logger.exception("codebuddy.usage_record_fail · sid=%s", sid)
                slow = {"tool": slowest_tool["tool"], "ms": slowest_tool["ms"]}
                # 工具占用并集：同批并行/排队重叠只算一次，避免 tool_ms 超过 elapsed
                _ivs = sorted(tool_intervals)
                _union = 0.0
                _le = None
                for _a, _b in _ivs:
                    if _le is None or _a > _le:
                        _union += _b - _a
                    elif _b > _le:
                        _union += _b - _le
                    _le = max(_le or 0.0, _b)
                tool_wall_ms = int(_union * 1000)
                _LAST_TURN[sid] = {"tool_count": len(tool_calls_out),
                                   "elapsed_ms": elapsed_ms,
                                   "timeouts": timeout_count}
                logger.info(
                    "codebuddy.turn · sid=%s · elapsed=%.1fs · llm_calls=%d · "
                    "tools=%d · tool_busy=%.1fs · tool_wall=%.1fs · timeouts=%d · "
                    "slowest=%s(%dms) · in=%s out=%s cache_read=%s",
                    sid, elapsed_ms / 1000.0, llm_calls,
                    len(tool_calls_out), tool_ms_total / 1000.0, tool_wall_ms / 1000.0,
                    timeout_count,
                    slow["tool"] or "-", slow["ms"],
                    usage.get("input_tokens", 0), usage.get("output_tokens", 0),
                    usage.get("cache_read_input_tokens", 0))
                if frame.get("is_error"):
                    _emit("result", "结束 · 出错", error=final_text[:200],
                          elapsed_ms=elapsed_ms)
                else:
                    _emit("result", "结束",
                          tool_count=len(tool_calls_out),
                          artifact_count=len(artifacts),
                          elapsed_ms=elapsed_ms,
                          llm_calls=llm_calls,
                          tool_ms=int(tool_ms_total),
                          tool_wall_ms=tool_wall_ms,
                          timeouts=timeout_count,
                          slowest_tool=slow["tool"],
                          slowest_ms=slow["ms"],
                          input_tokens=usage.get("input_tokens", 0),
                          output_tokens=usage.get("output_tokens", 0),
                          cache_read_tokens=usage.get("cache_read_input_tokens", 0),
                          total_cost_usd=frame.get("total_cost_usd"))

        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            _terminate_proc(proc)
        if sandbox.ags_sandbox_id and not local_kernel.local_enabled():
            # 轮结束后把 transcript 和 outputs/ 拉回宿主机持久化，保证跨沙箱续聊与画布预览
            # 本地内核的产物本来就在 ws 里，无需回传。
            try:
                from server.agent.ags_sandbox import ags_manager
                ags_manager.pull_transcript(sandbox.ags_sandbox_id, sid)
                ags_manager.pull_outputs(sandbox.ags_sandbox_id, ws)
            except Exception:
                logger.exception("codebuddy.ags_post_turn_sync_fail · sid=%s sbx=%s",
                                 sid, sandbox.ags_sandbox_id)
        if interrupted["sent"]:
            if not final_text:
                final_text = "⏹ 已中断当前任务。"
            _emit("interrupted", "已中断 · 用户取消", artifacts=len(artifacts))

        if not final_text:
            if artifacts:
                final_text = f"已生成 artifact ✅ URL：{artifacts[0].get('url')}"
            elif stderr_buf:
                final_text = "(codebuddy 未返回文本；stderr 尾部：\n" \
                             + "".join(stderr_buf[-5:])[-400:] + ")"
            else:
                final_text = "(codebuddy 未返回任何输出；请查 logs/server.log 与 " \
                             "宿主持久化的 state/ags_transcripts/ 下该会话的 transcript)"

        # 429 限流 / 400 超上下文自动重试（仅在 AGS 模式下对远端沙箱 transcript 做清理）
        if (_CONTEXT_LIMIT_RE.search(final_text or "")
                and _retry_ctx < _MAX_CONTEXT_RETRIES and not interrupted["sent"]):
            _emit("note", "上下文超限，清理后自动重试 "
                          f"（{_retry_ctx + 1}/{_MAX_CONTEXT_RETRIES}）")
            logger.warning("codebuddy.context_overflow · sid=%s · retry=%d", sid, _retry_ctx + 1)
            if not local_kernel.local_enabled() and sandbox.ags_sandbox_id:
                try:
                    from server.agent.ags_sandbox import ags_manager
                    ags_manager.trim_transcript(sandbox.ags_sandbox_id, sid)
                    ags_manager.sanitize_transcript(sandbox.ags_sandbox_id, sid)
                    ags_manager.drop_trailing_user_message(sandbox.ags_sandbox_id, sid, user_text)
                except Exception:
                    logger.exception("codebuddy.retry_transcript_clean_fail · sid=%s", sid)
            return self.send(chat_session, user_text, sandbox,
                             model_override=model_override, on_event=on_event,
                             cancel_event=cancel_event,
                             _retry=_retry, _retry_ctx=_retry_ctx + 1)

        m429 = _RATE_LIMIT_RE.search(final_text or "")
        if m429 and _retry < _MAX_429_RETRIES and not interrupted["sent"]:
            mw = _RATE_WAIT_RE.search(final_text or "")
            wait_s = min(120, max(3, int(mw.group(1)) if mw else 10))
            _emit("note", f"触发网关限流，{wait_s}s 后自动重试 "
                          f"（{_retry + 1}/{_MAX_429_RETRIES}）", wait_seconds=wait_s)
            logger.warning("codebuddy.rate_limited · sid=%s · wait=%ss · retry=%d",
                           sid, wait_s, _retry + 1)
            if cancel_event is not None:
                if cancel_event.wait(wait_s):
                    return AgentReply(text="⏹ 已中断当前任务。", artifacts=[],
                                      tool_calls=[], events=events,
                                      model=actual_model, turns=[],
                                      openai_assistant_dump={},
                                      tool_result_messages=[])
            else:
                time.sleep(wait_s)
            if not local_kernel.local_enabled() and sandbox.ags_sandbox_id:
                try:
                    from server.agent.ags_sandbox import ags_manager
                    ags_manager.drop_trailing_user_message(sandbox.ags_sandbox_id, sid, user_text)
                except Exception:
                    logger.exception("codebuddy.retry_drop_user_fail · sid=%s", sid)
            return self.send(chat_session, user_text, sandbox,
                             model_override=model_override, on_event=on_event,
                             cancel_event=cancel_event,
                             _retry=_retry + 1, _retry_ctx=_retry_ctx)

        return AgentReply(
            text=final_text, artifacts=artifacts,
            tool_calls=tool_calls_out, events=events, model=actual_model,
            # codebuddy 会话由 CLI 原生管理：不需要 openai dump / turns 回放字段
            turns=stage_turns + [{
                "openai_assistant_dump": {},
                "tool_calls_front": tool_calls_out,
                "text": final_text,
                "tool_result_messages": [],
                "model": actual_model,
                "created_at": time.time(),
            }],
            openai_assistant_dump={},
            tool_result_messages=[],
        )

    # ── 产物嗅探（MCP 工具回执里的 URL）────────────────

    @staticmethod
    def _near_sha256(text: str, pos: int) -> str:
        """取工具回执中 URL 附近的内容指纹；同一图片换 COS key 时靠它去重。"""
        import re
        window = text[max(0, pos - 1600):pos + 1600]
        m = re.search(r'\\?"content_sha256\\?"\s*:\s*\\?"([0-9a-f]{64})\\?"?', window)
        return m.group(1) if m else ""

    @staticmethod
    def _seen_sha256(artifacts: list, digest: str) -> bool:
        return bool(digest) and any(
            str(a.get("content_sha256") or "") == digest for a in artifacts)

    @staticmethod
    def _sniff_artifacts(text: str, artifacts: list, _emit: Callable) -> None:
        try:
            # tool_result 可能是多层 JSON 转义（MCP content 嵌套 text），先尽力解包一次
            probe = text
            for _ in range(3):
                if isinstance(probe, str) and probe.strip().startswith(("[", "{")):
                    try:
                        probe = json.loads(probe)
                        continue
                    except Exception:
                        break
                break
            if isinstance(probe, list):
                probe = " ".join(
                    x.get("text", "") if isinstance(x, dict) else str(x)
                    for x in probe)
            if isinstance(probe, dict):
                probe = json.dumps(probe, ensure_ascii=False)
            text = str(probe) if probe else text
            # image_generate 回执：{"ok": true, "image_url": "...", ...}
            for m in __import__("re").finditer(
                    r'\\?"image_url\\?"\s*:\s*\\?"([^"\\]+)\\?"?', text):
                url = m.group(1)
                digest = CodeBuddyKernel._near_sha256(text, m.start())
                if url.startswith("http") and not any(
                        a.get("url") == url for a in artifacts) \
                        and not CodeBuddyKernel._seen_sha256(artifacts, digest):
                    artifacts.append({"type": "image", "url": url,
                                      "content_sha256": digest,
                                      "source_tool": "image_generate"})
                    _emit("note", "产物已捕获", url=url[:120])
            for m in __import__("re").finditer(
                    r'\\?"video_url\\?"\s*:\s*\\?"([^"\\]+)\\?"?', text):
                url = m.group(1)
                digest = CodeBuddyKernel._near_sha256(text, m.start())
                if url.startswith("http") and not any(
                        a.get("url") == url for a in artifacts) \
                        and not CodeBuddyKernel._seen_sha256(artifacts, digest):
                    artifacts.append({"type": "video", "url": url,
                                      "content_sha256": digest,
                                      "source_tool": "image_generate"})
            # html 交付：本地会话文件服务（/api/...）或公网 COS（http...）都算；
            # 顺带带上设计尺寸/路径/COS 镜像，画布据此定宽高比并支持"新标签打开"
            for m in __import__("re").finditer(
                    r'\\?"html_url\\?"\s*:\s*\\?"([^"\\]+)\\?"?', text):
                url = m.group(1)
                digest = CodeBuddyKernel._near_sha256(text, m.start())
                if not url.startswith(("http", "/api/")) or any(
                        a.get("url") == url for a in artifacts) \
                        or CodeBuddyKernel._seen_sha256(artifacts, digest):
                    continue
                art: dict[str, Any] = {"type": "html", "url": url,
                                       "content_sha256": digest,
                                       "source_tool": "open_result_view"}
                for key in ("path", "mirror_url"):
                    mm = __import__("re").search(
                        rf'"{key}"\s*:\s*"([^"\\]+)"', text)
                    if mm:
                        art[key] = mm.group(1)
                for key in ("width", "height"):
                    mm = __import__("re").search(rf'"{key}"\s*:\s*(\d{{2,4}})', text)
                    if mm:
                        art[key] = int(mm.group(1))
                artifacts.append(art)
                _emit("note", "产物已捕获", url=url[:120])
            # 文件包 / Markdown 交付：archive_url / markdown_url 与 html 同一套
            # 会话文件服务 URL；Markdown 回执可能带 content（画布直接渲染，免二次抓取）
            for url_key, kind_name in (("archive_url", "archive"),
                                       ("markdown_url", "markdown")):
                for m in __import__("re").finditer(
                        rf'\\?"{url_key}\\?"\s*:\s*\\?"([^"\\]+)\\?"?', text):
                    url = m.group(1)
                    digest = CodeBuddyKernel._near_sha256(text, m.start())
                    if not url.startswith(("http", "/api/")) or any(
                            a.get("url") == url for a in artifacts) \
                            or CodeBuddyKernel._seen_sha256(artifacts, digest):
                        continue
                    art = {"type": kind_name, "url": url,
                           "content_sha256": digest,
                           "source_tool": "open_result_view"}
                    for key in ("path", "mirror_url", "content_truncated",
                                "size_bytes"):
                        mm = __import__("re").search(
                            rf'"{key}"\s*:\s*("(?:[^"\\]|\\.)*"|true|false|\d+)',
                            text)
                        if not mm:
                            continue
                        raw_val = mm.group(1)
                        if raw_val in ("true", "false"):
                            art[key] = raw_val == "true"
                        elif raw_val.isdigit():
                            art[key] = int(raw_val)
                        else:
                            try:
                                art[key] = json.loads(raw_val)
                            except Exception:
                                art[key] = raw_val.strip('"')
                    if kind_name == "markdown":
                        mm = __import__("re").search(
                            r'"content"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
                        if mm:
                            try:
                                art["content"] = json.loads('"' + mm.group(1) + '"')
                            except Exception:
                                art["content"] = mm.group(1)
                    artifacts.append(art)
                    _emit("note", "产物已捕获", url=url[:120])
            # 九图展示：MCP show_media 在结果尾部追加 @@NINE_GRID <base64(json)>
            import base64 as _b64
            for m in __import__("re").finditer(r"@@NINE_GRID ([A-Za-z0-9+/=]+)", text):
                try:
                    art = json.loads(_b64.b64decode(m.group(1)).decode())
                except Exception:
                    continue
                if not isinstance(art, dict) or art.get("type") != "nine_grid":
                    continue
                did = art.get("display_id")
                if any(a.get("display_id") == did for a in artifacts):
                    continue
                artifacts.append(art)
                _emit("note", "九图已展示", display_id=did,
                      ready=(art.get("rows") and sum(
                          1 for row in art["rows"] for c in row
                          if isinstance(c, dict) and c.get("status") == "ready")) or 0)
        except Exception:
            logger.exception("codebuddy.sniff_fail")

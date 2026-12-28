"""对话路由 · 流式 NDJSON。

端点：
  POST   /api/chat/sessions                       → 新建 session（可带模型偏好）
  POST   /api/chat/sessions/{id}/messages         → **NDJSON 流**：
     行格式：
       {"type":"start",  "user_message_idx": N, "sandbox_session_id": "sbx-..."}
       {"type":"event",  "event": {ts, type, label, detail}}
       {"type":"heartbeat", "elapsed_ms": N}      ← 工具执行期间保持链路活跃
       {"type":"done",   "assistant": {idx, role, text, artifacts, tool_calls, events, model, sandbox_session_id}}
       {"type":"error",  "message": "..."}
  GET    /api/chat/sessions/{id}/messages?after=N → 轮询（历史回放用）

多轮上下文：
  - 每条 user 消息入库前先创建 SandboxSession（HMAC token/secret）
  - 发给 kernel 后，assistant 消息入库时附带：model / openai_assistant_dump / sandbox_session_id
  - kernel 返回的 tool_result_messages 也以 role=tool 入库（保证下一轮 chat.completions
    看到完整的 user→assistant.tool_calls→tool.tool_result 回放序列）
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import shlex
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from server.agent.kernel import get_kernel
from server.agent.manifest import build_default_manifest
from server.agent.model_config import resolve_model
from server.agent.sandbox import sandboxes as _sandboxes
from server.agent.session import SessionManager
from server.agent.tool_confirm import confirmations
from server.config import SESSIONS_DIR
from server.skills_registry.loader import load_skill_refs

logger = logging.getLogger("adcreativebuddy.chat")
router = APIRouter()

_sessions = SessionManager(store_dir=SESSIONS_DIR)
_sessions.load_from_disk(lambda: build_default_manifest(load_skill_refs()))
# _sandboxes 为模块级共享单例，import 自 server.agent.sandbox
_kernel = get_kernel()

# 前端断开后仍在跑的 kernel 任务要自己保活：asyncio 对 task 只持弱引用，
# 生成器被关闭后局部变量消失，任务可能被 GC/cancel，导致结果永远落不了盘。
_background_tasks: set[asyncio.Task] = set()


def _spawn_background(coro: Any) -> asyncio.Task:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    return task


def _index_message_assets(session: Any, msg: Any) -> None:
    """把 assistant 消息里的 artifacts 写入创作资产索引（失败不影响对话）。"""
    if not getattr(msg, "artifacts", None):
        return
    try:
        from server.agent.asset_index import get_asset_index
        get_asset_index().record_message(session, msg)
    except Exception:
        logger.exception("asset.record_fail · sid=%s idx=%s",
                         getattr(session, "id", ""), getattr(msg, "idx", -1))


def _index_trace_message(session: Any, msg: Any) -> None:
    """把带 events 的 assistant turn 写入独立 trace.db（失败不影响对话）。"""
    if not getattr(msg, "events", None):
        return
    try:
        from server.agent.trace_index import get_trace_index
        get_trace_index().record_message(session, msg)
    except Exception:
        logger.exception("trace.record_hook_fail · sid=%s idx=%s",
                         getattr(session, "id", ""), getattr(msg, "idx", -1))


class _RunningTurn:
    """一个正在执行的 turn；cancel() 让 kernel/脚本/确认卡尽快停下。"""

    def __init__(self, sid: str, cancel_event: threading.Event) -> None:
        self.sid = sid
        self.cancel_event = cancel_event
        self.started_at = time.time()


_running_lock = threading.Lock()
# 列表接口的「目录扫描」节流（索引表才是列表数据源，扫描只为发现外部改动）
_LAST_REFRESH = [0.0]
_REFRESHING = [False]
_REFRESH_INTERVAL = 10.0
_running: dict[str, _RunningTurn] = {}

# ── turn 事件回调 ──────────────────────────────────────
# AGS 宿主 HTTP MCP 与 kernel 同进程，事件直接经 sandbox._emitter 进 NDJSON 队列。
_turn_event_cbs: dict[str, Any] = {}
_event_cbs_lock = threading.Lock()

# turn 广播：同一次 turn 可能被「发起它的那条 NDJSON 流」之外的人看（刷新后重新打开会话）。
# history 保存本轮已发生的事件，晚加入的订阅者先补历史再收实时，避免"点进去一片空白"。
_turn_hubs: dict[str, Any] = {}
# 待答问题（ask_user_question）：刷新/晚打开页面也要能把问题卡补出来
_pending_questions: dict[str, dict[str, Any]] = {}
_pending_lock = threading.Lock()


class _TurnHub:
    '''一次 turn 的事件广播：历史回放 + 多订阅者实时转发。

    事件同时**落盘**到 ``<data_root>/state/turn_events/<sid>.jsonl``：
    hub 是进程内对象，服务因热重载/重启而重启后 ``_turn_hubs`` 就空了，
    晚加入的前端只能拿到「本次执行结束」，生成中那几百秒的进度全部丢失
    （表现为用户看到进度停在 1/3，然后 agent 说「连接中断」）。
    落盘后 ``attach`` 仍能回放，重启不再等于丢进度。
    '''

    def __init__(self, sid: str = "") -> None:
        self.sid = sid
        self.history: list[dict[str, Any]] = []
        self.subs: list[Any] = []          # asyncio.Queue
        self.closed = False

    def _append_path(self) -> Path:
        return _turn_events_path(self.sid)

    def _persist(self, item: dict[str, Any]) -> None:
        """把一条事件追加到会话的事件日志；失败不影响实时推送。"""
        if not self.sid or item.get("kind") != "event":
            return
        try:
            path = self._append_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(item, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001 —— 落盘失败不能拖垮 turn
            logger.debug("turn_events.persist_fail · sid=%s", self.sid)

    def publish(self, item: dict[str, Any]) -> None:
        if item.get("kind") == "event":
            self.history.append(item)
            self._persist(item)
        for q in list(self.subs):
            try:
                q.put_nowait(item)
            except Exception:
                pass
        if item.get("kind") == "end":
            self.closed = True


def _turn_events_path(sid: str) -> Path:
    """会话级 turn 事件日志路径（不进 workspace，避免被当成用户产物）。"""
    from server.config import REPO_ROOT, data_path  # noqa: PLC0415 —— 避免循环导入

    root = data_path("state/turn_events", REPO_ROOT / "var" / "state" / "turn_events")
    return root / f"{sid}.jsonl"


def load_turn_events(sid: str, *, limit: int = 4000) -> list[dict[str, Any]]:
    """读取已落盘的 turn 事件（服务重启后回放用）。"""
    path = _turn_events_path(sid)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and item.get("kind") == "event":
                    rows.append(item)
    except OSError:
        return []
    return rows[-limit:]


def reset_turn_events(sid: str) -> None:
    """新一轮开始前清掉上一轮的事件日志，避免回放出旧进度。"""
    try:
        _turn_events_path(sid).unlink(missing_ok=True)
    except OSError:
        pass
# (sid, request_id) -> {"answer": str, "selected": [str]}；ask_user_question 的答复中转
_question_answers: dict[tuple[str, str], dict[str, Any]] = {}
# sid -> 当前待答问题（同一会话同一时刻只有一个；轮询侧按会话兜底，防 request_id 不一致）
_question_pending: dict[str, dict[str, Any]] = {}


class CreateSessionReq(BaseModel):
    user_id: str | None = Field(
        None, description="所属用户 id；为空=default。登录接入后由后端注入。")
    llm_model: str | None = Field(None, description="LLM 模型偏好（覆盖 .env 默认）")
    image_model: str | None = Field(None, description="图像模型偏好")
    video_model: str | None = Field(None, description="视频模型偏好")
    vision_model: str | None = Field(None, description="多模态理解模型偏好")
    allowed_skills: list[str] | None = Field(
        None, description="路由到特定 skill；为空=所有 skill 都可用")
    auto_mode: bool = Field(True, description="自动模式（默认开）：媒体工具免确认卡 + 工具循环上限放宽")
    title: str | None = Field(None, description="自定义会话标题；为空=首条消息自动截取")


class CreateSessionResp(BaseModel):
    session_id: str
    user_id: str
    manifest: dict[str, Any]
    preferred_llm_model: str
    preferred_image_model: str
    preferred_video_model: str
    preferred_vision_model: str
    allowed_skills: list[str]
    auto_mode: bool
    title: str
    workspace_path: str


def _session_workspace_path(user_id: str, session_id: str) -> str:
    """Return isolated per-session workspace path matching local_kernel & workspace.py."""
    from server.config import REPO_ROOT, data_path
    from server.config import env as _env
    custom = _env("ADCREATIVEBUDDY_WORKSPACE")
    base = Path(custom).expanduser() if custom else data_path("workspaces", REPO_ROOT / "var" / "workspaces")
    return str(base / (user_id or "default") / (session_id or "unknown-session"))


def _auth_username(request: Request) -> str:
    """Return the authenticated username for the current request."""
    user = getattr(request.state, "user", None)
    return (getattr(user, "username", "") or "").strip() or "default"


@router.post("/sessions", response_model=CreateSessionResp)
def create_session(request: Request, req: CreateSessionReq | None = None) -> CreateSessionResp:
    req = req or CreateSessionReq()
    skills = load_skill_refs()
    # 会话只授权部分技能时，manifest 也只列这些技能（与 workspace 物化/脚本执行一致）
    _allowed = set(req.allowed_skills or [])
    if _allowed:
        skills = [s for s in skills if getattr(s, "name", "") in _allowed]
    manifest = build_default_manifest(skills=skills)
    # 会话归属取当前认证用户；客户端传值一律忽略
    user_id = _auth_username(request)
    # 模型偏好收敛到服务端配置的可选集合（config/models.json），空值=服务端默认
    llm_model = resolve_model("agent", req.llm_model or "")
    image_model = resolve_model("image", req.image_model or "")
    video_model = resolve_model("video", req.video_model or "")
    vision_model = resolve_model("vision", req.vision_model or "")
    session = _sessions.create(
        manifest,
        user_id=user_id,
        preferred_llm_model=llm_model,
        preferred_image_model=image_model,
        preferred_video_model=video_model,
        preferred_vision_model=vision_model,
        allowed_skills=req.allowed_skills or [],
        auto_mode=bool(req.auto_mode),
        title=req.title or "",
    )
    session.append(
        role="assistant",
        text=(
            "你好，我是 AdCreativeBuddy。\n"
            "从爆款洞察到投放素材，只需一句话。\n\n"
            "· 爆款趋势 / 单图与九图复刻\n"
            "· 商品创意素材\n"
            "· 游戏试玩 / 互动创意\n\n"
            "例如：「把这张爆款图换成我的耳机」「生成一组朋友圈九图」"
            "「把这个玩法视频做成试玩广告」"
        ),
    )
    logger.info("chat.session.create · id=%s user=%s skills=%d llm=%s img=%s vid=%s vision=%s allow=%s",
                session.id, session.user_id, len(skills),
                session.preferred_llm_model or "(default)",
                session.preferred_image_model or "(default)",
                session.preferred_video_model or "(default)",
                session.preferred_vision_model or "(default)",
                session.allowed_skills or "(all)")
    # 仅在 SANDBOX_MODE=ags 时后台预热远端沙箱
    from server.config import is_ags_mode
    if is_ags_mode():
        try:
            from pathlib import Path

            from server.agent.ags_sandbox import ags_manager
            ws_path = Path(_session_workspace_path(session.user_id, session.id))
            threading.Thread(
                target=ags_manager.prewarm,
                args=(session, ws_path, lambda: _sessions.get(session.id) is not None),
                daemon=True,
                name=f"ags-prewarm-{session.id[:8]}",
            ).start()
        except Exception:
            logger.exception("ags.prewarm_spawn_fail · sid=%s", session.id)
    # 行为打点：新建会话（失败静默）
    try:
        from server.auth import EVENT_SESSION_CREATE, record_event
        auth_user = getattr(request.state, "user", None)
        if auth_user is not None:
            record_event(user_id=auth_user.id, event_type=EVENT_SESSION_CREATE,
                         cluster_id=session.id, extra={"title": session.title},
                         ip=request.client.host if request.client else "",
                         ua=request.headers.get("user-agent", ""))
    except Exception:
        pass

    from dataclasses import asdict
    return CreateSessionResp(
        session_id=session.id,
        user_id=session.user_id,
        manifest={
            "id": manifest.id,
            "name": manifest.name,
            "system_prompt": manifest.system_prompt,
            "skills": [asdict(s) for s in manifest.skills],
        },
        preferred_llm_model=session.preferred_llm_model,
        preferred_image_model=session.preferred_image_model,
        preferred_video_model=session.preferred_video_model,
        preferred_vision_model=session.preferred_vision_model,
        allowed_skills=session.allowed_skills,
        auto_mode=session.auto_mode,
        title=session.title,
        workspace_path=_session_workspace_path(session.user_id, session.id),
    )


@router.get("/sessions")
def list_sessions(request: Request, user_id: str = "") -> dict[str, Any]:
    """当前认证用户的会话列表（按 last_activity 倒序）。

    管理员标记为「公共」的会话对所有人可见（带 is_public 标记），
    其余会话只归属本人；user_id 参数已忽略。
    """
    user_id = _auth_username(request)
    # 热加载：脚本复制/迁移出来的会话文件、或外部改了归属的会话，不必重启服务。
    # 注意：这里做的是「目录扫描 + stat」，网络盘上也不便宜，所以做 3s 节流；
    # 真正的列表数据来自索引表（见下），扫描只负责把外部变化的会话补进内存+索引。
    try:
        import time as _time
        now = _time.time()
        if now - _LAST_REFRESH[0] >= _REFRESH_INTERVAL and not _REFRESHING[0]:
            _LAST_REFRESH[0] = now
            _REFRESHING[0] = True

            def _bg_refresh() -> None:
                """后台扫描：列表请求不等它（网络盘上 glob+stat 上百个文件要几百毫秒）。"""
                try:
                    with _running_lock:
                        skip_ids = set(_running.keys())
                    _sessions.refresh_from_disk(
                        lambda: build_default_manifest(load_skill_refs()),
                        skip=lambda sid: sid in skip_ids)
                except Exception:
                    logger.exception("session.hot_reload_fail")
                finally:
                    _REFRESHING[0] = False

            threading.Thread(target=_bg_refresh, daemon=True).start()
    except Exception:
        logger.exception("session.hot_reload_fail")
    with _running_lock:
        running_ids = set(_running.keys())

    # ★ 列表数据直接读索引表（SQLite）：不再遍历/序列化全部会话 JSON
    from server.agent.session_index import get_index
    idx = get_index()
    rows = idx.list_for_user(user_id)
    if not rows:
        # 索引库缺失/为空（首次部署、索引被删）→ 用内存里的会话重建一次
        try:
            from server.agent.session_index import row_of
            with _sessions._lock:                       # noqa: SLF001 内部重建
                idx.rebuild([row_of(x) for x in _sessions._store.values()])  # noqa: SLF001
            rows = idx.list_for_user(user_id)
        except Exception:
            logger.exception("session.index_fallback_fail")

    out: list[dict[str, Any]] = [{
        "session_id": r["session_id"],
        "user_id": r["user_id"],
        "is_public": bool(r.get("is_public")),
        "title": r.get("title") or "(未开始)",
        "preferred_llm_model": r.get("llm_model") or "",
        "preferred_image_model": r.get("image_model") or "",
        "preferred_video_model": r.get("video_model") or "",
        "preferred_vision_model": r.get("vision_model") or "",
        "allowed_skills": json.loads(r.get("allowed_skills") or "[]"),
        "auto_mode": bool(r.get("auto_mode")),
        "message_count": int(r.get("message_count") or 0),
        # 该会话是否有 turn 正在后台执行（前端刷新/切走后据此显示"执行中"）
        "running": r["session_id"] in running_ids,
        "created_at": r.get("created_at") or 0,
        "last_activity": r.get("last_activity") or 0,
        "workspace_path": _session_workspace_path(r["user_id"], r["session_id"]),
    } for r in rows]
    return {"user_id": user_id or "default", "sessions": out}


@router.delete("/sessions/{sid}")
def delete_session(sid: str, request: Request) -> dict[str, Any]:
    import shutil
    from pathlib import Path
    # 归属校验：公共会话会出现在所有人的列表里，但只有本人和管理员能删
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    username = _auth_username(request)
    auth_user = getattr(request.state, "user", None)
    if session.user_id != username and not bool(getattr(auth_user, "is_admin", False)):
        raise HTTPException(status_code=403,
                            detail="只能删除自己的会话；他人的公共会话需管理员删除")
    removed = _sessions.delete(sid)
    if not removed:
        raise HTTPException(status_code=404, detail="session not found")
    # 清理该 session 的记忆文件（session scope）
    try:
        from server.agent.memory import store as _memory_store
        _memory_store.delete_session(sid)
    except Exception:
        logger.warning("memory_cleanup_fail · sid=%s", sid)
    # 仅在 SANDBOX_MODE=ags 时销毁远端沙箱
    ags_destroyed = False
    from server.config import is_ags_mode
    if is_ags_mode():
        try:
            from server.agent.ags_sandbox import ags_manager
            res = ags_manager.destroy_for_session(
                sid, str(getattr(removed, "ags_sandbox_id", "") or ""))
            ags_destroyed = bool(res.get("ok")) and not res.get("skipped")
        except Exception as exc:
            logger.warning("ags_cleanup_fail · sid=%s sbx=%s err=%s",
                           sid, getattr(removed, "ags_sandbox_id", ""), exc)
    # 清理该 session 的 workspace 子目录
    ws = Path(_session_workspace_path(removed.user_id, removed.id))
    workspace_cleared = False
    try:
        if ws.exists():
            shutil.rmtree(ws)
            workspace_cleared = True
    except Exception as exc:
        logger.warning("workspace_cleanup_fail · sid=%s path=%s err=%s",
                       sid, ws, exc)
    return {
        "ok": True,
        "session_id": sid,
        "workspace_cleared": workspace_cleared,
        "ags_sandbox_destroyed": ags_destroyed,
    }


class PatchSessionReq(BaseModel):
    llm_model: str | None = None
    image_model: str | None = None
    video_model: str | None = None
    vision_model: str | None = None
    allowed_skills: list[str] | None = None
    auto_mode: bool | None = None
    title: str | None = None


@router.patch("/sessions/{sid}")
def patch_session(sid: str, req: PatchSessionReq) -> dict[str, Any]:
    """中途修改 session 的模型偏好 / skill 路由 / 标题（空字符串=清掉，None=不动）。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    changed: dict[str, Any] = {}
    if req.llm_model is not None:
        session.preferred_llm_model = resolve_model("agent", req.llm_model)
        changed["preferred_llm_model"] = session.preferred_llm_model
    if req.image_model is not None:
        session.preferred_image_model = resolve_model("image", req.image_model)
        changed["preferred_image_model"] = session.preferred_image_model
    if req.video_model is not None:
        session.preferred_video_model = resolve_model("video", req.video_model)
        changed["preferred_video_model"] = session.preferred_video_model
    if req.vision_model is not None:
        session.preferred_vision_model = resolve_model("vision", req.vision_model)
        changed["preferred_vision_model"] = session.preferred_vision_model
    if req.allowed_skills is not None:
        session.allowed_skills = list(req.allowed_skills)
        changed["allowed_skills"] = session.allowed_skills
    if req.auto_mode is not None:
        session.auto_mode = bool(req.auto_mode)
        changed["auto_mode"] = session.auto_mode
    if req.title is not None:
        session.title = req.title.strip()
        changed["title"] = session.title
    if changed:
        _sessions.save(session)   # 偏好改了要落盘，否则重启丢失
    return {"ok": True, "session_id": sid, "changed": changed}


class SendMessageReq(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    llm_model: str | None = Field(None, description="覆盖 session 偏好，仅本条消息生效")


_HEARTBEAT_INTERVAL = 2.0  # 秒


@router.post("/sessions/{sid}/messages")
async def send_message_stream(sid: str, req: SendMessageReq,
                              request: Request) -> StreamingResponse:
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")

    cancel_event = threading.Event()
    running = _RunningTurn(sid, cancel_event)
    with _running_lock:
        if sid in _running:
            raise HTTPException(status_code=409,
                                detail="session turn already running; cancel it first")
        _running[sid] = running

    # 行为打点：发送消息（失败静默；不带业务语义）
    try:
        from server.auth import EVENT_CHAT_SEND, record_business_hit, record_event
        auth_user = getattr(request.state, "user", None)
        if auth_user is not None:
            record_event(user_id=auth_user.id, event_type=EVENT_CHAT_SEND,
                         cluster_id=sid, extra={"chars": len(req.text)},
                         ip=request.client.host if request.client else "",
                         ua=request.headers.get("user-agent", ""))
            record_business_hit(auth_user.id)
    except Exception:
        pass

    try:
        user_msg = session.append(role="user", text=req.text)
        sandbox = _sandboxes.open(
            sid, user_msg.idx,
            user_id=session.user_id,
            preferred_image_model=session.preferred_image_model,
            preferred_video_model=session.preferred_video_model,
            preferred_vision_model=session.preferred_vision_model,
            allowed_skills=session.allowed_skills,
            auto_mode=session.auto_mode,
            ags_sandbox_id=getattr(session, "ags_sandbox_id", "") or "",
        )
    except Exception:
        with _running_lock:
            if _running.get(sid) is running:
                _running.pop(sid, None)
        raise
    sandbox.cancel_event = cancel_event
    user_msg.sandbox_session_id = sandbox.id  # 回填

    text = req.text
    model_override = (req.llm_model or "").strip()

    def _persist_reply(reply: Any) -> Any:
        """把 kernel 的 reply 展开成 session.messages，返回最终那条 assistant 消息。

        按 turn 展开（新内核约定）：
          - 每个 turn → 一条 assistant（含该 turn 的 tool_calls + openai_assistant_dump）
            紧跟零到多条 role=tool
          - 最后一个 turn 承载最终 text / events / artifacts，前端 "done" 包取它
          - turns 为空（旧 kernel 或异常）→ 走兼容字段

        注意：这一步放在 kernel 线程里、在回传 reply 之前执行。若放在 async
        生成器里，前端一断开 StreamingResponse 就被取消，append 根本不会发生，
        kernel 已经跑完的结果会丢（表现为刷新后这条 user 消息没有回复）。
        """
        if reply.turns:
            final_assistant_msg = None
            last_i = len(reply.turns) - 1
            for i, turn in enumerate(reply.turns):
                is_last = (i == last_i)
                turn_model = turn.get("model") or reply.model
                asst_msg = session.append(
                    role="assistant",
                    text=(reply.text if is_last else turn.get("text", "")),
                    artifacts=(reply.artifacts if is_last else []),
                    tool_calls=turn.get("tool_calls_front", []),
                    openai_assistant_dump=turn.get("openai_assistant_dump", {}),
                    events=(reply.events if is_last else []),
                    model=turn_model,
                    sandbox_session_id=sandbox.id,
                    # 阶段消息用「文本真实产出时刻」，而不是整轮结束的落盘时刻
                    created_at=turn.get("created_at") or None,
                )
                for tr in turn.get("tool_result_messages", []):
                    session.append(
                        role="tool",
                        text=tr.get("content", ""),
                        tool_call_id=tr.get("tool_call_id", ""),
                        model=turn_model,
                        sandbox_session_id=sandbox.id,
                    )
                _index_message_assets(session, asst_msg)
                _index_trace_message(session, asst_msg)
                final_assistant_msg = asst_msg
            return final_assistant_msg
        # 兼容：旧 kernel（stub / codebuddy）没返回 turns
        assistant_msg = session.append(
            role="assistant",
            text=reply.text,
            artifacts=reply.artifacts,
            tool_calls=reply.tool_calls,
            openai_assistant_dump=reply.openai_assistant_dump,
            events=reply.events,
            model=reply.model,
            sandbox_session_id=sandbox.id,
        )
        for tr in reply.tool_result_messages:
            session.append(
                role="tool",
                text=tr.get("content", ""),
                tool_call_id=tr.get("tool_call_id", ""),
                model=reply.model,
                sandbox_session_id=sandbox.id,
            )
        _index_message_assets(session, assistant_msg)
        _index_trace_message(session, assistant_msg)
        return assistant_msg

    async def _generate_body() -> Any:
        yield _nd({
            "type": "start",
            "user_message_idx": user_msg.idx,
            "sandbox_session_id": sandbox.id,
        })

        q: asyncio.Queue = asyncio.Queue()
        loop = asyncio.get_running_loop()
        # 新一轮开始：清掉上一轮的事件日志，避免回放出旧进度
        reset_turn_events(sid)
        hub = _TurnHub(sid)
        _turn_hubs[sid] = hub

        def _notify(item: dict[str, Any]) -> None:
            """线程 → 事件循环。服务退出时 loop 已关闭，结果已落盘，忽略即可。"""
            try:
                loop.call_soon_threadsafe(q.put_nowait, item)
            except RuntimeError:
                pass
            # 同步广播给「后来点进这个会话」的订阅者（补历史 + 实时）
            try:
                loop.call_soon_threadsafe(hub.publish, item)
            except RuntimeError:
                pass

        def _on_event(evt: dict[str, Any]) -> None:
            _notify({"kind": "event", "data": evt})

        # 注册给 MCP 子进程的事件回传端点使用（同 sid 同一时刻只有一个 turn）
        with _event_cbs_lock:
            _turn_event_cbs[sid] = _on_event

        def _run_kernel() -> None:
            try:
                reply = _kernel.send(
                    chat_session=session,
                    user_text=text,
                    sandbox=sandbox,
                    model_override=model_override,
                    on_event=_on_event,
                    cancel_event=cancel_event,
                )
                # 先落盘，再通知生成器。前端断开时生成器被取消，但这一步已执行，
                # 会话文件里仍有完整回复，刷新即可看到。
                assistant_msg = _persist_reply(reply)
                # Memory writer（对标 tcs 每轮结束的 Gate→Writer LLM→DB 管道）：
                # fire-and-forget daemon 线程，失败静默，不影响主链路。
                try:
                    from server.agent.memory import process_turn_async
                    process_turn_async(session.user_id, session.id,
                                       text, reply.text or "", model=reply.model)
                except Exception:
                    logger.exception("memory.spawn_fail · sid=%s", session.id)
                _notify({"kind": "reply", "data": reply, "assistant": assistant_msg})
            except Exception as exc:
                logger.exception("chat.kernel.fail")
                _notify({"kind": "error", "data": str(exc)})
            finally:
                # 无论成功失败、前端是否断开都回收 sandbox session
                _sandboxes.close(sandbox.id)
                with _running_lock:
                    if _running.get(sid) is running:
                        _running.pop(sid, None)
                # 本轮结束 → 清掉该会话的待答提问（轮询侧是「读取不删除」，靠这里收尾）
                with _event_cbs_lock:
                    for k in [k for k in _question_answers if k[0] == sid]:
                        _question_answers.pop(k, None)
                    _question_pending.pop(sid, None)
                with _pending_lock:
                    _pending_questions.pop(sid, None)
                _turn_hubs.pop(sid, None)
                _notify({"kind": "end"})

        started = time.time()
        task = _spawn_background(asyncio.to_thread(_run_kernel))

        reply = None
        assistant_msg = None
        error = None
        # 最近一次 skill_stage 的进度；超时无事件时用它补推，避免进度条停住
        last_stage: dict[str, Any] = {}
        try:
            while True:
                try:
                    item = await asyncio.wait_for(q.get(), timeout=_HEARTBEAT_INTERVAL)
                except TimeoutError:
                    yield _nd({
                        "type": "heartbeat",
                        "elapsed_ms": int((time.time() - started) * 1000),
                    })
                    # 兜底：一段时间没有新的 skill_stage 时，用最后一次的形态补一条。
                    # 实测「job 单次最多阻塞 240 秒、3 套九图要 6–8 分钟」，
                    # 两次调用之间前端什么事件都收不到，进度条看起来卡死。
                    if last_stage:
                        yield _nd({
                            "type": "event",
                            "event": {
                                "ts": time.time(), "type": "skill_stage",
                                "label": "", "detail": dict(last_stage),
                            },
                        })
                    continue
                kind = item["kind"]
                if kind == "event":
                    ev = item["data"]
                    if (isinstance(ev, dict) and ev.get("type") == "skill_stage"
                            and isinstance(ev.get("detail"), dict)
                            and "percent" in ev["detail"]):
                        last_stage = dict(ev["detail"])
                    yield _nd({"type": "event", "event": ev})
                elif kind == "reply":
                    reply = item["data"]
                    assistant_msg = item.get("assistant")
                elif kind == "error":
                    error = item["data"]
                elif kind == "end":
                    break
        finally:
            # 前端断开时不取消 turn（转后台继续）；确认卡改为等用户回来再点，
            # 实在没人回来就由工具自身超时收尾。
            # ⚠️ 这里**不移除** _running：流断开（刷新/切走）≠ turn 结束，
            # kernel 线程还在跑；移除会让会话列表 running=false、/cancel 也找不到 turn。
            # _running 统一在 _run_kernel 的 finally 里移除。
            with _event_cbs_lock:
                _turn_event_cbs.pop(sid, None)
                # 注意：提问答复不在这里清（流断开不代表本轮结束，清了会让 agent
                # 一直等到 300s 超时）；统一在 _run_kernel 收尾处清理。

        await task

        if error is not None:
            yield _nd({"type": "error", "message": error})
            return
        if reply is None or assistant_msg is None:
            yield _nd({"type": "error", "message": "kernel 没返回 reply"})
            return

        yield _nd({
            "type": "done",
            "assistant": _msg_dict(assistant_msg),
        })

    async def _generate() -> Any:
        # 外层包一层：即使生成器在第一个 yield 之后立刻被关闭（客户端秒断），
        # 也能保证清掉 running 注册和待确认的媒体工具。
        try:
            async for chunk in _generate_body():
                yield chunk
        finally:
            # 客户端断开（关页/刷新/切走）**只结束这条 NDJSON 流**，不取消 turn：
            # 任务继续在后台跑，用户回来还能看到进度；要停请显式点「中断」→ /cancel。
            pass

    return StreamingResponse(
        _generate(),
        media_type="application/x-ndjson",
        headers={
            "X-Accel-Buffering": "no",
            "Cache-Control": "no-cache",
        },
    )


@router.post("/sessions/{sid}/cancel")
def cancel_turn(sid: str) -> dict[str, Any]:
    """中断当前会话正在执行的任务（LLM 调用、脚本、等待确认都会被尽快终止）。"""
    if _sessions.get(sid) is None:
        raise HTTPException(status_code=404, detail="session not found")
    with _running_lock:
        running = _running.get(sid)
    cancelled = running is not None
    if running is not None:
        running.cancel_event.set()
    # 若 kernel 正卡在媒体确认卡上，立刻按取消放行
    confirmations.cancel_session(sid, reason="用户中断了任务")
    logger.info("chat.turn.cancel · sid=%s", sid)
    return {"ok": True, "session_id": sid, "cancelled": cancelled}


class ToolConfirmReq(BaseModel):
    request_id: str = Field(..., min_length=1)
    approved: bool
    feedback: str = Field("", description="取消/修改时给主 Agent 的补充要求")


@router.post("/sessions/{sid}/tool-confirm")
def respond_tool_confirm(sid: str, req: ToolConfirmReq) -> dict[str, Any]:
    """媒体生成工具确认卡的回执：放行或取消（带 feedback 时作为修改要求）。"""
    if _sessions.get(sid) is None:
        raise HTTPException(status_code=404, detail="session not found")
    if not confirmations.resolve(req.request_id, req.approved, req.feedback):
        return {"ok": False, "request_id": req.request_id,
                "error": "确认卡已过期或不存在"}
    return {"ok": True, "request_id": req.request_id, "approved": req.approved}


class QuestionAnswerReq(BaseModel):
    """用户对 agent 提问的回答。answer=自由文本，selected=选中的选项（可多选）。"""
    request_id: str = Field(..., min_length=1)
    answer: str = ""
    selected: list[str] = Field(default_factory=list)


class QuestionAnswerResp(BaseModel):
    ok: bool
    relayed: bool


@router.post("/sessions/{sid}/question-answer", response_model=QuestionAnswerResp)
def answer_question(sid: str, req: QuestionAnswerReq) -> QuestionAnswerResp:
    """前端回答 agent 的提问 → 落中转站，MCP 子进程轮询取走（ask_user_question）。

    注意：除了按 request_id 记一份，还**按会话**记一份兜底（`_question_pending[sid]`）。
    同一会话同一时刻只可能有一个待答问题；历史上出现过「前端 POST 的 request_id 与
    MCP 轮询的 request_id 不一致 → 答复被孤儿化、agent 以为用户没答、300s 后超时」
    的问题（生产 sess-52ea6ed3a6d04a39），所以轮询侧允许按会话兜底取走。
    """
    if _sessions.get(sid) is None:
        raise HTTPException(status_code=404, detail="session not found")
    answer = (req.answer or "").strip()
    selected = [str(x) for x in (req.selected or [])]
    with _pending_lock:
        if sid in _pending_questions:
            _pending_questions[sid]["answered"] = True
    with _event_cbs_lock:
        _question_answers[(sid, req.request_id)] = {"answer": answer, "selected": selected}
        _question_pending[sid] = {"request_id": req.request_id,
                                  "answer": answer, "selected": selected}
    logger.info("chat.question.answer · sid=%s · rid=%s · answer=%r · selected=%s",
                sid, req.request_id, answer[:60], selected[:3])
    return QuestionAnswerResp(ok=True, relayed=True)


@router.get("/sessions/{sid}/pending")
def get_pending(sid: str) -> dict[str, Any]:
    """该会话当前是否有「待用户回答」的提问（刷新/晚打开页面时补渲染问题卡）。"""
    if _sessions.get(sid) is None:
        raise HTTPException(status_code=404, detail="session not found")
    with _pending_lock:
        q = dict(_pending_questions.get(sid) or {})
    if not q or q.get("answered"):
        return {"question": None}
    if time.time() - q.get("asked_at", 0) > q.get("timeout_s", 60):
        return {"question": None}      # 已超时，不再弹
    return {"question": q}


def _last_assistant(session: Any) -> dict[str, Any] | None:
    """会话里最后一条 assistant 消息（挂流结束/finalize 用）。"""
    for m in reversed(getattr(session, "messages", []) or []):
        if getattr(m, "role", "") == "assistant":
            return _msg_dict(m)
    return None


@router.get("/sessions/{sid}/stream")
async def attach_turn_stream(sid: str, request: Request) -> StreamingResponse:
    """挂到「正在执行的 turn」上：先补历史事件，再实时转发，结束后给 done。

    用途：用户刷新页面、或从别的会话点回来时，仍能看到阶段输出与执行进度，
    而不是只显示一句「正在后台执行」。turn 不存在（已结束）时返回空流。
    """
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    hub = _turn_hubs.get(sid)

    async def _gen() -> Any:
        if hub is None:
            # 进程重启过：hub 已丢，但事件已落盘。回放出来，
            # 用户不会看到「进度停在 1/3 然后连接中断」。
            saved = load_turn_events(sid)
            for item in saved:
                yield _nd({"type": "event", "event": item["data"]})
            yield _nd({"type": "done", "assistant": _last_assistant(session)})
            return
        q: asyncio.Queue = asyncio.Queue()
        hub.subs.append(q)
        started = time.time()
        try:
            # 先补发本轮已发生的事件（阶段输出/工具事件），新订阅者不会错过
            for item in list(hub.history):
                yield _nd({"type": "event", "event": item["data"]})
            if hub.closed:
                pass
            else:
                while True:
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=_HEARTBEAT_INTERVAL)
                    except TimeoutError:
                        yield _nd({"type": "heartbeat",
                                   "elapsed_ms": int((time.time() - started) * 1000)})
                        continue
                    kind = item.get("kind")
                    if kind == "event":
                        yield _nd({"type": "event", "event": item["data"]})
                    elif kind == "error":
                        yield _nd({"type": "error", "message": item.get("data")})
                        break
                    elif kind == "end":
                        break
        finally:
            try:
                hub.subs.remove(q)
            except ValueError:
                pass
        # 结束时给前端最新的那条 assistant 消息（用于 finalize 气泡）
        yield _nd({"type": "done", "assistant": _last_assistant(session)})

    return StreamingResponse(
        _gen(),
        media_type="application/x-ndjson",
        headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
    )


@router.get("/sessions/{sid}/messages")
def list_messages(sid: str, after: int = -1) -> dict[str, Any]:
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    # 回放只展示 user / assistant，tool 消息对前端不可见（可通过事件时间线看到）
    visible = [
        _msg_dict(m) for m in session.messages
        if m.idx > after and m.role in ("user", "assistant")
    ]
    latest_idx = session.messages[-1].idx if session.messages else -1
    return {"session_id": sid, "latest_idx": latest_idx, "messages": visible}


@router.get("/sessions/{sid}/usage")
def get_session_usage(sid: str) -> dict[str, Any]:
    """本会话的模型 token/费用汇总；明细 JSON 来自 session_index.session_usage。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    from server.agent.session_index import get_index
    usage = get_index().get_usage(sid)
    return {"session_id": sid, "usage": usage}


@router.get("/sessions/{sid}/artifacts")
def list_artifacts(sid: str, type: str = "") -> dict[str, Any]:
    """聚合本会话全部产物（对标 tcs 产物注册表查询）。

    按消息顺序输出，url/cos_key 去重；可选 type 过滤（image / video / html / …）。
    每条带 message_idx / created_at，前端切会话重摆画布可直接用。
    """
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for m in session.messages:
        for art in (m.artifacts or []):
            key = str(art.get("url") or art.get("cos_key") or "")
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            out.append({**art, "message_idx": m.idx, "created_at": m.created_at})
    if type:
        out = [a for a in out if a.get("type") == type]
    return {"session_id": sid, "count": len(out), "artifacts": out}


_FILE_MIME = {
    ".html": "text/html", ".htm": "text/html",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
    ".json": "application/json", ".txt": "text/plain",
    ".md": "text/markdown", ".markdown": "text/markdown",
    # 交付包：画布「文件包」节点点击下载（?download=1 带 attachment）
    ".zip": "application/zip",
}


def _serve_session_file(session: Any, sid: str, path: str, download: int) -> Any:
    """会话工作区文件服务内核（session-files 端点与 share-files 端点共用）。"""
    from fastapi.responses import FileResponse

    from server.skills_registry.workspace import resolve_host_path

    class _Sbx:
        user_id = session.user_id
        chat_session_id = sid

    try:
        full = resolve_host_path(path, _Sbx())
    except Exception as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not full.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在：{path}")
    suffix = full.suffix.lower()
    if suffix not in _FILE_MIME:
        raise HTTPException(status_code=415,
                            detail=f"不支持的预览类型：{suffix}")
    if download:
        return FileResponse(str(full), media_type=_FILE_MIME[suffix],
                            filename=full.name)
    return FileResponse(str(full), media_type=_FILE_MIME[suffix])


@router.get("/sessions/{sid}/files")
def get_session_file(sid: str, path: str = "", download: int = 0) -> Any:
    """会话工作区文件服务（画布 html/video 产物预览用）。

    path 支持 /workspace/** 别名与相对路径，必须解析到**该会话**的 workspace 内
    （或其 output/downloads 子目录，均在其内）。默认内联渲染（iframe/video/img 预览）；
    ?download=1 时带 Content-Disposition: attachment 供下载。
    注意：不要默认传 filename —— FileResponse 一旦带 filename 会加
    `Content-Disposition: attachment`，iframe 将拒绝渲染（空白且不可交互）。
    """
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    return _serve_session_file(session, sid, path, download)


# ── 会话分享（只读链接）──────────────────────────────────

def _share_url(token: str) -> str:
    return f"/share/{token}"


@router.post("/sessions/{sid}/share")
def create_share(sid: str) -> dict[str, Any]:
    """生成本会话的只读分享链接。已存在令牌时原样返回；rotate=true 轮换旧令牌。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    if not session.share_token:
        session.share_token = secrets.token_urlsafe(24)
        _sessions.save(session)
        logger.info("chat.share.create · sid=%s", sid)
    return {"ok": True, "session_id": sid, "token": session.share_token,
            "share_url": _share_url(session.share_token)}


@router.post("/sessions/{sid}/share/rotate")
def rotate_share(sid: str) -> dict[str, Any]:
    """轮换分享令牌（旧链接立即失效）。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    session.share_token = secrets.token_urlsafe(24)
    _sessions.save(session)
    logger.info("chat.share.rotate · sid=%s", sid)
    return {"ok": True, "session_id": sid, "token": session.share_token,
            "share_url": _share_url(session.share_token)}


@router.delete("/sessions/{sid}/share")
def revoke_share(sid: str) -> dict[str, Any]:
    """撤销分享链接（令牌清空，链接立即 404）。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    session.share_token = ""
    _sessions.save(session)
    logger.info("chat.share.revoke · sid=%s", sid)
    return {"ok": True, "session_id": sid, "revoked": True}


@router.get("/share/{token}/messages")
def get_shared_messages(token: str) -> dict[str, Any]:
    """分享视图的只读消息（含产物；tool 消息不可见）。"""
    session = _sessions.get_by_share_token(token)
    if session is None:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
    visible = [_msg_dict(m) for m in session.messages if m.role in ("user", "assistant")]
    return {
        "session_id": session.id,
        "title": session.title or "(未命名)",
        "created_at": session.created_at,
        "share_readonly": True,
        "latest_idx": session.messages[-1].idx if session.messages else -1,
        "messages": visible,
    }


@router.get("/share/{token}/files")
def get_shared_file(token: str, path: str = "", download: int = 0) -> Any:
    """分享视图的会话文件服务（与 /sessions/{sid}/files 同一内核，token 鉴权）。"""
    session = _sessions.get_by_share_token(token)
    if session is None:
        raise HTTPException(status_code=404, detail="分享链接不存在或已失效")
    return _serve_session_file(session, session.id, path, download)


# ══════════════════════════════════════════════════════════════════
# 管理员 · 会话管理（公共会话）
# 管理页用：列出全部会话、设置/取消「公共会话」标记。
# 公共会话出现在每个用户的会话列表里（见 list_sessions 的过滤条件）。
# ══════════════════════════════════════════════════════════════════
from fastapi import Depends  # noqa: E402  (就近导入，避免顶部命名噪音)

from server.auth import User, require_admin  # noqa: E402

admin_sessions_router = APIRouter(prefix="/api/admin/sessions", tags=["admin"])


class SetPublicReq(BaseModel):
    is_public: bool = Field(..., description="true=设为公共会话；false=取消")


# ── 会话运行追踪：从落盘的 assistant.events 还原轮次/工具/模型耗时 ──
def _trace_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _trace_span_label(tool: str, args: dict[str, Any]) -> str:
    """给瀑布图一个可读的 span 名称：Read game.js / Bash npm ... / Agent ...。"""
    t = str(tool or "?")
    a = args or {}
    def _base(path: Any) -> str:
        return str(path or "").rstrip("/").split("/")[-1]
    if t in ("Read", "Write", "Edit", "NotebookEdit"):
        return f"{t} {_base(a.get('file_path') or a.get('path'))}".strip()
    if t == "Bash" or t == "PowerShell":
        desc = str(a.get("description") or "").strip()
        cmd = str(a.get("command") or "").strip().replace("\n", " ")
        return f"Bash {desc or cmd}".strip()[:90]
    if t == "Grep":
        return f"Grep {a.get('pattern') or ''}".strip()[:90]
    if t == "Glob":
        return f"Glob {a.get('pattern') or ''}".strip()[:90]
    if t == "Skill":
        return f"Skill {a.get('skill') or ''}".strip()[:90]
    if t == "Agent":
        sub = str(a.get("subagent_type") or "agent")
        desc = str(a.get("description") or "").strip()
        return f"Agent · {sub}" + (f" · {desc[:60]}" if desc else "")
    if "run_skill_script" in t:
        return f"run_skill_script {a.get('skill') or ''}/{a.get('script') or ''}".strip()
    if "vision_analyze" in t:
        imgs = a.get("images") or []
        return f"vision_analyze ({len(imgs)} 图)" if isinstance(imgs, list) else "vision_analyze"
    if "image_generate" in t:
        return f"image_generate {a.get('model') or ''}".strip()
    if "ask_user_question" in t:
        return "ask_user_question · 等待用户"
    return t


def _trace_tool_spans(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按事件顺序配对 tool_use/tool_result，给时间线提供开始/结束点。

    CLI 的 tool_use 事件目前没有 call_id，这里按工具名 FIFO 配对；
    并行同名工具可能顺序略有偏差，但 duration_ms 仍来自各自的 tool_result。
    """
    pending: dict[str, list[dict[str, Any]]] = {}
    spans: list[dict[str, Any]] = []
    for evt in events:
        etype = evt.get("type")
        detail = evt.get("detail") or {}
        if etype == "tool_use":
            tool = str(detail.get("tool") or "?")
            args = detail.get("args") if isinstance(detail.get("args"), dict) else {}
            pending.setdefault(tool, []).append({
                "ts": float(evt.get("ts") or 0),
                "args": args,
            })
            continue
        if etype != "tool_result":
            continue
        tool = str(detail.get("tool") or "?")
        end = float(evt.get("ts") or 0)
        duration_ms = _trace_int(detail.get("duration_ms"))
        use = pending[tool].pop(0) if pending.get(tool) else {}
        start = float(use.get("ts") or 0) or (end - duration_ms / 1000.0)
        args = use.get("args") or {}
        spans.append({
            "tool": tool,
            "label": _trace_span_label(tool, args),
            "started_at": start,
            "ended_at": end,
            "duration_ms": duration_ms,
            "exec_ms": detail.get("exec_ms"),
            "queue_ms": detail.get("queue_ms"),
            "ok": detail.get("ok"),
            "timed_out": bool(detail.get("timed_out")),
            "exit_code": detail.get("exit_code"),
            # 只保留 Bash 的 command/description，避免把每个工具的完整 args 再复制一遍
            "command": str(args.get("command") or "") if tool in ("Bash", "PowerShell") else "",
            "description": str(args.get("description") or "") if tool in ("Bash", "PowerShell") else "",
        })
    return spans


def _trace_tool_wall_ms(spans: list[dict[str, Any]]) -> int:
    """工具时间窗并集：并行工具只算一次，避免 tool_sum 超过轮次总耗时。"""
    intervals = sorted(
        (float(s.get("started_at") or 0), float(s.get("ended_at") or 0))
        for s in spans
        if s.get("ended_at")
    )
    if not intervals:
        return 0
    total = 0.0
    cur_start, cur_end = intervals[0]
    for start, end in intervals[1:]:
        if start > cur_end:
            total += max(0.0, cur_end - cur_start)
            cur_start, cur_end = start, end
        else:
            cur_end = max(cur_end, end)
    total += max(0.0, cur_end - cur_start)
    return int(round(total * 1000))


def _session_turns(session: Any, *, include_events: bool = True) -> list[dict[str, Any]]:
    """把 session.messages 还原成「用户轮次」。

    当前 CodeBuddy 内核把一轮的所有事件挂在最后一个 assistant 消息上；
    阶段文本消息没有 events，跳过即可。按时间顺序取前一个 user 消息作为本轮输入。
    """
    turns: list[dict[str, Any]] = []
    last_user = None
    for msg in session.messages:
        if msg.role == "user":
            last_user = msg
            continue
        if msg.role != "assistant":
            continue
        events = list(getattr(msg, "events", None) or [])
        if not events:
            continue

        result_evt = next((e for e in reversed(events) if e.get("type") == "result"), None)
        init_evt = next((e for e in events if e.get("type") == "init"), None)
        rd = (result_evt or {}).get("detail") or {}
        idet = (init_evt or {}).get("detail") or {}

        start_ts = float(events[0].get("ts") or getattr(msg, "created_at", time.time()))
        end_ts = float(events[-1].get("ts") or start_ts)
        elapsed_ms = _trace_int(rd.get("elapsed_ms")) or int(max(0.0, end_ts - start_ts) * 1000)
        spans = _trace_tool_spans(events)
        tool_count = _trace_int(rd.get("tool_count"))
        if not tool_count:
            tool_count = sum(1 for e in events if e.get("type") == "tool_use")
        tool_wall_ms = _trace_int(rd.get("tool_wall_ms")) or _trace_tool_wall_ms(spans)
        tool_ms = _trace_int(rd.get("tool_ms")) or sum(
            _trace_int(s.get("duration_ms")) for s in spans)
        timeouts = _trace_int(rd.get("timeouts")) or sum(
            1 for s in spans if s.get("timed_out"))
        slowest = max(
            spans,
            key=lambda s: _trace_int(s.get("duration_ms")),
            default={},
        )
        slowest_tool = rd.get("slowest_tool") or slowest.get("tool", "")
        slowest_ms = _trace_int(rd.get("slowest_ms")) or _trace_int(slowest.get("duration_ms"))
        llm_events = [e for e in events if e.get("type") == "llm_call"]
        wait_user_ms = sum(
            _trace_int((e.get("detail") or {}).get("duration_ms"))
            for e in events
            if e.get("type") == "tool_result" and (
                (e.get("detail") or {}).get("wait_user")
                or "ask_user_question" in str((e.get("detail") or {}).get("tool") or "")
            )
        )
        llm_call_ms = sum(_trace_int((e.get("detail") or {}).get("duration_ms"))
                          for e in llm_events)
        llm_ttft_ms = sum(_trace_int((e.get("detail") or {}).get("ttft_ms"))
                          for e in llm_events)
        if llm_events:
            # CodeBuddy 的 result.usage/llm_calls 是「当前 CLI 会话累计值」，
            # 多轮时直接用会把前几轮重复算进来；有逐次代理事件时以事件为准。
            llm_calls = len(llm_events)
            input_tokens = sum(_trace_int((e.get("detail") or {}).get("input_tokens"))
                               for e in llm_events)
            output_tokens = sum(_trace_int((e.get("detail") or {}).get("output_tokens"))
                                for e in llm_events)
            cache_read_tokens = sum(_trace_int((e.get("detail") or {}).get("cache_read_tokens"))
                                    for e in llm_events)
        else:
            llm_calls = _trace_int(rd.get("llm_calls"))
            input_tokens = _trace_int(rd.get("input_tokens"))
            output_tokens = _trace_int(rd.get("output_tokens"))
            cache_read_tokens = _trace_int(rd.get("cache_read_tokens"))
        status = "ok"
        if any(e.get("type") == "interrupted" for e in events) or rd.get("cancelled"):
            status = "cancelled"
        if rd.get("error"):
            status = "error"
        if result_evt is None:
            status = "incomplete"

        turn = {
            "turn_index": len(turns) + 1,
            "user_message_idx": getattr(last_user, "idx", None),
            "assistant_message_idx": getattr(msg, "idx", None),
            "started_at": start_ts,
            "ended_at": end_ts,
            "elapsed_ms": elapsed_ms,
            "model": rd.get("model") or idet.get("model") or getattr(msg, "model", ""),
            "route": idet.get("route", ""),
            "status": status,
            "tool_count": tool_count,
            "llm_calls": llm_calls,
            "llm_call_ms": llm_call_ms,
            "llm_ttft_ms": llm_ttft_ms,
            "tool_wall_ms": tool_wall_ms,
            "tool_ms": tool_ms,
            "wait_user_ms": wait_user_ms,
            "timeouts": timeouts,
            "slowest_tool": slowest_tool,
            "slowest_ms": slowest_ms,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cache_read_tokens": cache_read_tokens,
            "cost_usd": float(rd.get("total_cost_usd") or 0.0),
            "user_text": getattr(last_user, "text", "") if last_user else "",
            "assistant_text": getattr(msg, "text", ""),
            "event_count": len(events),
            "spans": spans,
        }
        if include_events:
            turn["events"] = events
        turns.append(turn)
    return turns


def _trace_rollup(turns: list[dict[str, Any]]) -> dict[str, Any]:
    totals = {
        "turn_count": len(turns),
        "elapsed_ms": 0,
        "tool_wall_ms": 0,
        "tool_ms": 0,
        "wait_user_ms": 0,
        "llm_calls": 0,
        "llm_call_ms": 0,
        "llm_ttft_ms": 0,
        "llm_measured_calls": 0,
        "media_input_tokens": 0,
        "media_output_tokens": 0,
        "tool_calls": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cost_usd": 0.0,
        "error_turns": 0,
        "cancelled_turns": 0,
    }
    for t in turns:
        totals["elapsed_ms"] += _trace_int(t.get("elapsed_ms"))
        totals["tool_wall_ms"] += _trace_int(t.get("tool_wall_ms"))
        totals["tool_ms"] += _trace_int(t.get("tool_ms"))
        totals["wait_user_ms"] += _trace_int(t.get("wait_user_ms"))
        totals["llm_calls"] += _trace_int(t.get("llm_calls"))
        totals["llm_call_ms"] += _trace_int(t.get("llm_call_ms"))
        totals["llm_ttft_ms"] += _trace_int(t.get("llm_ttft_ms"))
        totals["llm_measured_calls"] += sum(
            1 for e in t.get("events") or []
            if e.get("type") == "llm_call")
        for e in t.get("events") or []:
            if e.get("type") != "tool_result":
                continue
            u = (e.get("detail") or {}).get("usage")
            if not isinstance(u, dict):
                continue
            totals["media_input_tokens"] += _trace_int(
                u.get("input_tokens") or u.get("prompt_tokens"))
            totals["media_output_tokens"] += _trace_int(
                u.get("output_tokens") or u.get("completion_tokens"))
        totals["tool_calls"] += _trace_int(t.get("tool_count"))
        totals["input_tokens"] += _trace_int(t.get("input_tokens"))
        totals["output_tokens"] += _trace_int(t.get("output_tokens"))
        totals["cache_read_tokens"] += _trace_int(t.get("cache_read_tokens"))
        totals["cost_usd"] += float(t.get("cost_usd") or 0.0)
        if t.get("status") == "error":
            totals["error_turns"] += 1
        elif t.get("status") == "cancelled":
            totals["cancelled_turns"] += 1
    totals["tool_busy_ms"] = max(0, totals["tool_wall_ms"] - totals["wait_user_ms"])
    totals["model_other_ms"] = max(0, totals["elapsed_ms"] - totals["tool_wall_ms"])
    totals["other_ms"] = max(
        0, totals["elapsed_ms"] - totals["tool_wall_ms"] - totals["llm_call_ms"])
    return totals


def _trace_llm_calls(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把事件里的逐次模型调用摊平成表，供「LLM 调用明细」展示。"""
    out: list[dict[str, Any]] = []
    for turn in turns:
        for evt in turn.get("events") or []:
            if evt.get("type") != "llm_call":
                continue
            d = evt.get("detail") or {}
            out.append({
                "turn_index": turn.get("turn_index"),
                "seq": d.get("seq"),
                "model": d.get("model") or "unknown",
                "started_at": d.get("started_at") or evt.get("ts"),
                "ttft_ms": _trace_int(d.get("ttft_ms")),
                "duration_ms": _trace_int(d.get("duration_ms")),
                "generation_ms": _trace_int(d.get("generation_ms")),
                "reasoning_ms": _trace_int(d.get("reasoning_ms")),
                "input_tokens": _trace_int(d.get("input_tokens")),
                "output_tokens": _trace_int(d.get("output_tokens")),
                "reasoning_tokens": _trace_int(d.get("reasoning_tokens")),
                "cache_read_tokens": _trace_int(d.get("cache_read_tokens")),
                "output_chars": _trace_int(d.get("output_chars")),
                "reasoning_chars": _trace_int(d.get("reasoning_chars")),
                "tok_per_s": float(d.get("tok_per_s") or 0.0),
                "rate_unit": d.get("rate_unit") or "tok/s",
                "status": d.get("status") or "ok",
                "finish_reason": d.get("finish_reason") or "",
                "http_status": _trace_int(d.get("http_status")),
                "error": d.get("error") or "",
                "message_count": d.get("message_count"),
                "tool_count": d.get("tool_count"),
            })
    out.sort(key=lambda x: float(x.get("started_at") or 0))
    return out


def _trace_llm_summary(llm_calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按模型聚合逐次调用：次数、总/平均耗时、TTFT、token、tok per s。"""
    agg: dict[str, dict[str, Any]] = {}
    for call in llm_calls:
        model = str(call.get("model") or "unknown")
        row = agg.setdefault(model, {
            "model": model, "count": 0, "total_ms": 0, "ttft_sum": 0,
            "input_tokens": 0, "output_tokens": 0, "reasoning_tokens": 0,
            "generation_ms": 0, "error_count": 0,
        })
        row["count"] += 1
        row["total_ms"] += _trace_int(call.get("duration_ms"))
        row["ttft_sum"] += _trace_int(call.get("ttft_ms"))
        row["generation_ms"] += _trace_int(call.get("generation_ms"))
        row["input_tokens"] += _trace_int(call.get("input_tokens"))
        row["output_tokens"] += _trace_int(call.get("output_tokens"))
        row["reasoning_tokens"] += _trace_int(call.get("reasoning_tokens"))
        if call.get("status") == "error":
            row["error_count"] += 1
    out = []
    for row in agg.values():
        count = row["count"] or 1
        row["avg_ms"] = int(round(row["total_ms"] / count))
        row["avg_ttft_ms"] = int(round(row["ttft_sum"] / count))
        gen_s = row["generation_ms"] / 1000.0
        row["avg_tok_per_s"] = round(row["output_tokens"] / gen_s, 2) if gen_s > 0 and row["output_tokens"] else 0.0
        out.append(row)
    out.sort(key=lambda x: (-x["total_ms"], -x["count"], x["model"]))
    return out


def _trace_tool_summary(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """会话内按工具聚合：次数、总耗时、P50、最大、失败/超时。"""
    import statistics

    agg: dict[str, dict[str, Any]] = {}
    for turn in turns:
        for evt in turn.get("events") or []:
            if evt.get("type") != "tool_result":
                continue
            detail = evt.get("detail") or {}
            tool = str(detail.get("tool") or "?")
            row = agg.setdefault(tool, {
                "tool": tool, "count": 0, "total_ms": 0,
                "durations": [], "fail_count": 0, "timeout_count": 0,
            })
            row["count"] += 1
            dur = _trace_int(detail.get("duration_ms"))
            row["total_ms"] += dur
            row["durations"].append(dur)
            if detail.get("ok") is False:
                row["fail_count"] += 1
            if detail.get("timed_out"):
                row["timeout_count"] += 1
    out = []
    for row in agg.values():
        durations = sorted(row.pop("durations"))
        row["avg_ms"] = int(round(row["total_ms"] / row["count"])) if row["count"] else 0
        row["p50_ms"] = int(statistics.median(durations)) if durations else 0
        row["p90_ms"] = (durations[min(len(durations) - 1, int(round((len(durations) - 1) * .9)))]
                         if durations else 0)
        row["max_ms"] = max(durations) if durations else 0
        out.append(row)
    out.sort(key=lambda x: (-x["total_ms"], -x["count"], x["tool"]))
    return out


_BASH_WRAPPERS = {"env", "sudo", "nohup", "timeout", "time", "command", "exec"}
_BASH_NOISE = {"cd", "pushd", "popd", "export", "set", "source", "."}


def _bash_family(command: str) -> str:
    """把 Bash command 归到「主可执行命令」，用于把 Bash 总耗时拆开。

    只做静态归类，不改变/拆分实际执行；`cd ... && python ...` 会归到 python。
    """
    text = str(command or "").strip()
    if not text:
        return "unknown"
    for segment in re.split(r"&&|\|\||;|\n", text):
        segment = segment.strip()
        if not segment:
            continue
        try:
            tokens = shlex.split(segment, posix=True)
        except Exception:
            tokens = segment.split()
        while tokens:
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[0]):
                tokens.pop(0)
                continue
            exe = os.path.basename(tokens[0])
            if exe in _BASH_WRAPPERS:
                tokens.pop(0)
                if exe == "timeout" and tokens and re.match(r"^\d", tokens[0]):
                    tokens.pop(0)
                continue
            if exe in _BASH_NOISE:
                tokens = []
                break
            if exe in ("bash", "sh", "zsh", "dash"):
                return "shell"
            if exe.startswith("python"):
                return "python"
            if exe in ("node", "nodejs"):
                return "node"
            if exe in ("npm", "pnpm", "yarn"):
                return "npm"
            if exe == "npx":
                return "npx"
            if exe in ("ffmpeg", "ffprobe"):
                return "ffmpeg"
            return exe[:40] or "unknown"
    return "unknown"


def _trace_bash_summary(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把会话内 Bash 调用按主命令拆分：次数、总耗时、单次平均、P50、最大。"""
    import statistics

    agg: dict[str, dict[str, Any]] = {}
    for turn in turns:
        for span in turn.get("spans") or []:
            tool = str(span.get("tool") or "")
            if tool not in ("Bash", "PowerShell"):
                continue
            command = str(span.get("command") or "").strip()
            description = str(span.get("description") or "").strip()
            family = _bash_family(command)
            row = agg.setdefault(family, {
                "family": family, "count": 0, "total_ms": 0,
                "durations": [], "fail_count": 0, "timeout_count": 0,
                "sample": "",
            })
            row["count"] += 1
            dur = _trace_int(span.get("duration_ms"))
            row["total_ms"] += dur
            row["durations"].append(dur)
            if span.get("ok") is False:
                row["fail_count"] += 1
            if span.get("timed_out"):
                row["timeout_count"] += 1
            if not row["sample"]:
                row["sample"] = (description or command or "")[:160].replace("\n", " ")
    out = []
    for row in agg.values():
        durations = sorted(row.pop("durations"))
        row["avg_ms"] = int(round(row["total_ms"] / row["count"])) if row["count"] else 0
        row["p50_ms"] = int(statistics.median(durations)) if durations else 0
        row["max_ms"] = max(durations) if durations else 0
        out.append(row)
    out.sort(key=lambda x: (-x["total_ms"], -x["count"], x["family"]))
    return out


def _trace_human_ms(ms: Any) -> str:
    n = _trace_int(ms)
    if n < 1000:
        return f"{n}ms"
    if n < 60000:
        return f"{n / 1000:.1f}s"
    m = n // 60000
    s = int(round((n % 60000) / 1000))
    return f"{m}m {s:02d}s"


def _trace_diagnosis(summary: dict[str, Any], turns: list[dict[str, Any]],
                     tool_summary: list[dict[str, Any]],
                     llm_calls: list[dict[str, Any]]) -> dict[str, Any]:
    """规则化健康度诊断：先给结论，再解释为什么慢。

    这里只使用已落盘的事件/耗时，不做猜测；阈值是运营口径，后续可配置。
    """
    total = _trace_int(summary.get("elapsed_ms"))
    tool = _trace_int(summary.get("tool_busy_ms") or summary.get("tool_wall_ms"))
    wait = _trace_int(summary.get("wait_user_ms"))
    llm = _trace_int(summary.get("llm_call_ms"))
    other = _trace_int(summary.get("other_ms"))
    if total <= 0:
        total = max(1, tool + wait + llm + other)

    errors = sum(1 for t in turns if t.get("status") == "error")
    cancelled = sum(1 for t in turns if t.get("status") == "cancelled")
    incomplete = sum(1 for t in turns if t.get("status") == "incomplete")
    timeouts = sum(_trace_int(t.get("timeouts")) for t in turns)
    turn_count = len(turns)

    def pct(v: int) -> int:
        return int(round(max(0, v) / total * 100)) if total else 0

    tool_share, wait_share, llm_share, other_share = (
        pct(tool), pct(wait), pct(llm), pct(other))

    top_tool = tool_summary[0] if tool_summary else None
    top_turn = max(turns, key=lambda t: _trace_int(t.get("elapsed_ms")), default=None)
    measured_llm = len(llm_calls)
    measured_ttft = int(round(sum(_trace_int(c.get("ttft_ms")) for c in llm_calls)
                              / measured_llm)) if measured_llm else 0
    measured_out = sum(_trace_int(c.get("output_tokens")) for c in llm_calls)
    measured_gen = sum(_trace_int(c.get("generation_ms")) for c in llm_calls)
    measured_rate = round(measured_out / (measured_gen / 1000.0), 1) if measured_gen and measured_out else 0
    agent_tools = [t for t in tool_summary if t.get("tool") == "Agent"]

    score = 100
    if total >= 30 * 60 * 1000:
        score -= 12
    elif total >= 10 * 60 * 1000:
        score -= 6
    if tool_share >= 60:
        score -= 8
    elif tool_share >= 45:
        score -= 4
    if wait_share >= 20:
        score -= 10
    elif wait_share >= 8:
        score -= 4
    if other_share >= 50:
        score -= 10
    elif other_share >= 30:
        score -= 4
    if errors:
        score -= min(20, 8 + errors * 4)
    if cancelled:
        score -= 5
    if incomplete:
        score -= 5
    if timeouts:
        score -= 5
    if top_tool and _trace_int(top_tool.get("avg_ms")) >= 30_000:
        score -= 5
    score = max(0, min(100, int(score)))
    if (score >= 80 and not errors and not timeouts
            and other_share < 50 and wait_share < 20):
        level, level_text = "healthy", "健康"
    elif score >= 60:
        level, level_text = "attention", "需关注"
    else:
        level, level_text = "risk", "风险"

    if errors or cancelled or incomplete:
        headline = f"存在 {errors + cancelled + incomplete} 个失败/中断/未完成轮次，先看异常轮次"
    elif wait_share >= 25:
        headline = f"主要耗时在等待用户：{_trace_human_ms(wait)}（{wait_share}%）"
    elif tool_share >= 50:
        headline = f"主要耗时在工具执行：{_trace_human_ms(tool)}（{tool_share}%）"
    elif llm_share >= 50:
        headline = f"主要耗时在 LLM 调用：{_trace_human_ms(llm)}（{llm_share}%）"
    elif other_share >= 50:
        headline = f"存在较多未归因耗时：{_trace_human_ms(other)}（{other_share}%）"
    else:
        headline = "整体健康，未发现明显瓶颈"

    reasons: list[dict[str, str]] = []

    def add(level_: str, title: str, detail: str) -> None:
        reasons.append({"level": level_, "title": title, "detail": detail})

    add("warn" if max(tool_share, wait_share, llm_share, other_share) >= 55 else "info",
        "耗时构成",
        f"总耗时 {_trace_human_ms(total)}：工具 {_trace_human_ms(tool)}（{tool_share}%）、"
        f"LLM {_trace_human_ms(llm)}（{llm_share}%）、等待用户 {_trace_human_ms(wait)}（{wait_share}%）、"
        f"其他 {_trace_human_ms(other)}（{other_share}%）")

    if top_tool:
        tt_ms = _trace_int(top_tool.get("total_ms"))
        share = pct(tt_ms)
        level_ = "warn" if share >= 30 or _trace_int(top_tool.get("avg_ms")) >= 10_000 else "info"
        detail = (f"{top_tool.get('tool')} 调用 {_trace_int(top_tool.get('count'))} 次，"
                  f"总 {_trace_human_ms(tt_ms)}（{share}%），平均 {_trace_human_ms(top_tool.get('avg_ms'))}，"
                  f"P90 {_trace_human_ms(top_tool.get('p90_ms'))}，"
                  f"失败 {_trace_int(top_tool.get('fail_count'))} / 超时 {_trace_int(top_tool.get('timeout_count'))}")
        if top_tool.get("tool") == "Agent":
            detail += "。Agent 是子 Agent 整体耗时，内部模型/工具暂未拆分"
        add(level_, "最大耗时工具", detail)

    if wait_share >= 10:
        add("warn" if wait_share >= 20 else "info", "用户等待",
            f"等待用户 {_trace_human_ms(wait)}（{wait_share}%），这是交互等待，不应算作工具/模型性能")

    if errors or cancelled or incomplete or timeouts:
        add("bad" if errors or timeouts else "warn", "稳定性",
            f"失败 {errors} 轮、中断 {cancelled} 轮、未完成 {incomplete} 轮、工具超时 {timeouts} 次")

    if top_turn and _trace_int(top_turn.get("elapsed_ms")) >= 5 * 60 * 1000:
        slow_tool = top_turn.get("slowest_tool") or "-"
        add("warn", "最慢轮次",
            f"Turn #{top_turn.get('turn_index')} 耗时 {_trace_human_ms(top_turn.get('elapsed_ms'))}，"
            f"最慢工具 {slow_tool} {_trace_human_ms(top_turn.get('slowest_ms'))}")

    if measured_llm:
        add("info", "LLM 调用",
            f"逐次实测 {measured_llm} 次，TTFT 平均 {_trace_human_ms(measured_ttft)}，"
            f"输出速率 {measured_rate or '-'} tok/s"
            + (f"；结果汇总为 {_trace_int(summary.get('llm_calls'))} 次" if _trace_int(summary.get("llm_calls")) > measured_llm else ""))
    elif _trace_int(summary.get("llm_calls")):
        add("info", "LLM 调用",
            f"结果汇总 {_trace_int(summary.get('llm_calls'))} 次，但当前没有逐次 LLM 事件，"
            "无法拆分单次 TTFT/耗时（旧会话）")

    if agent_tools:
        add("info", "子 Agent",
            f"会话内有 {sum(_trace_int(t.get('count')) for t in agent_tools)} 次 Agent 调用，"
            f"总 {_trace_human_ms(sum(_trace_int(t.get('total_ms')) for t in agent_tools))}；"
            "内部模型与工具链路尚未单独回传")

    add("info", "未纳入项",
        "沙箱准备、轮次后同步、子 Agent 内部调用尚未完整进入耗时构成")

    # 瓶颈 chips
    bottlenecks = []
    for t in tool_summary[:3]:
        bottlenecks.append({
            "kind": "tool", "name": t.get("tool") or "?",
            "ms": _trace_int(t.get("total_ms")), "share": pct(_trace_int(t.get("total_ms"))),
        })
    if wait:
        bottlenecks.append({"kind": "wait", "name": "等待用户", "ms": wait, "share": wait_share})
    if other:
        bottlenecks.append({"kind": "other", "name": "其他/未归因", "ms": other, "share": other_share})
    bottlenecks.sort(key=lambda x: -x["ms"])

    return {
        "score": score,
        "level": level,
        "level_text": level_text,
        "headline": headline,
        "metrics": {
            "elapsed_ms": total, "tool_ms": tool, "llm_ms": llm,
            "wait_ms": wait, "other_ms": other,
            "tool_share": tool_share, "llm_share": llm_share,
            "wait_share": wait_share, "other_share": other_share,
            "turns": turn_count, "errors": errors,
            "cancelled": cancelled, "incomplete": incomplete,
        },
        "reasons": reasons[:6],
        "bottlenecks": bottlenecks[:4],
    }


@admin_sessions_router.get("")
def admin_list_sessions(admin: User = Depends(require_admin),
                        include_trace: int = 0) -> dict[str, Any]:
    """全部会话一览（按 last_activity 倒序），供管理页「公共会话」面板使用。

    include_trace=1 时额外附带轮次/耗时汇总，供「运行追踪」列表使用；
    默认不计算，避免普通管理页每次加载都扫描全部 events。
    """
    from server.agent.session_index import get_index
    usage_by_session = get_index().list_usage()
    out: list[dict[str, Any]] = []
    for s in _sessions.list_all():
        user_msgs = [m for m in s.messages if m.role == "user"]
        assistant_msgs = [m for m in s.messages if m.role == "assistant"]
        first_prompt = user_msgs[0].text if user_msgs else ""
        rec = {
            "session_id": s.id,
            "user_id": s.user_id,
            "is_public": bool(s.is_public),
            "title": s.title or (first_prompt[:40] if first_prompt else "(未开始)"),
            "prompt": first_prompt,
            "message_count": len(user_msgs) + len(assistant_msgs),
            "allowed_skills": s.allowed_skills,
            "auto_mode": s.auto_mode,
            "created_at": s.created_at,
            "last_activity": s.last_activity,
            "usage": usage_by_session.get(s.id),
        }
        if include_trace:
            rec["trace"] = _trace_rollup(_session_turns(s, include_events=False))
        out.append(rec)
    return {"sessions": out,
            "total": len(out),
            "public_count": sum(1 for x in out if x["is_public"])}


@admin_sessions_router.get("/{sid}/trace")
def admin_session_trace(sid: str,
                        admin: User = Depends(require_admin)) -> dict[str, Any]:
    """单个会话的完整运行时间线：轮次、事件、工具耗时、token 汇总。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")

    from server.agent.session_index import get_index
    turns = _session_turns(session, include_events=True)
    first_user = next((m for m in session.messages if m.role == "user"), None)
    usage = get_index().get_usage(sid)
    summary = _trace_rollup(turns)
    summary["usage"] = usage
    llm_calls = _trace_llm_calls(turns)
    tool_summary = _trace_tool_summary(turns)
    bash_summary = _trace_bash_summary(turns)
    diagnosis = _trace_diagnosis(summary, turns, tool_summary, llm_calls)
    return {
        "session": {
            "session_id": session.id,
            "user_id": session.user_id,
            "title": session.title or ((first_user.text[:40] if first_user else "") or "(未开始)"),
            "prompt": first_user.text if first_user else "",
            "created_at": session.created_at,
            "last_activity": session.last_activity,
            "allowed_skills": session.allowed_skills,
            "auto_mode": session.auto_mode,
            "is_public": bool(session.is_public),
            "message_count": len(session.messages),
        },
        "summary": summary,
        "diagnosis": diagnosis,
        "llm_summary": _trace_llm_summary(llm_calls),
        "llm_calls": llm_calls,
        "tool_summary": tool_summary,
        "bash_summary": bash_summary,
        "turns": turns,
    }


@admin_sessions_router.post("/{sid}/public")
def admin_set_session_public(sid: str, req: SetPublicReq,
                             admin: User = Depends(require_admin)) -> dict[str, Any]:
    """设置 / 取消公共会话。设置后所有用户的会话列表都能看到该会话。"""
    session = _sessions.get(sid)
    if session is None:
        raise HTTPException(status_code=404, detail="session not found")
    session.is_public = bool(req.is_public)
    _sessions.save(session)
    logger.info("chat.session.public · sid=%s is_public=%s by_admin=%s",
                sid, session.is_public, admin.username)
    return {"ok": True, "session_id": sid, "is_public": session.is_public}


def _nd(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False) + "\n"


def _msg_dict(m: Any) -> dict[str, Any]:
    return {
        "idx": m.idx,
        "role": m.role,
        "text": m.text,
        "artifacts": m.artifacts,
        "tool_calls": m.tool_calls,
        "events": getattr(m, "events", []),
        "model": getattr(m, "model", ""),
        "sandbox_session_id": getattr(m, "sandbox_session_id", ""),
        "created_at": m.created_at,
    }

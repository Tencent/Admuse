"""媒体生成工具执行前的用户确认（对标 tcs PreToolUse hook + confirm 卡）。

流程：
  1) kernel 在调用生图/生视频工具前，构造确认 payload 并 emit `tool_confirm_request`；
  2) kernel 线程阻塞等待前端 POST `/api/chat/sessions/{sid}/tool-confirm`；
  3) 用户确认 → 继续执行 handler；取消/其他要求 → 工具返回 cancelled，LLM 据此调整；
  4) 超时或前端断线 → 按取消处理，避免线程永久挂住。

等待期间 chat 路由每 2s 会发 heartbeat，NDJSON 连接不会断。
"""
from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from server.config import env

logger = logging.getLogger("adcreativebuddy.tool_confirm")

DEFAULT_TIMEOUT = 600.0  # 10 分钟


@dataclass
class PendingConfirmation:
    request_id: str
    chat_session_id: str
    tool: str
    payload: dict[str, Any]
    created_at: float = field(default_factory=time.time)
    approved: bool = False
    feedback: str = ""
    _event: threading.Event = field(default_factory=threading.Event, repr=False)


class ToolConfirmationManager:
    def __init__(self) -> None:
        self._pending: dict[str, PendingConfirmation] = {}
        self._lock = threading.Lock()

    @property
    def timeout(self) -> float:
        try:
            return float(env("ADCREATIVEBUDDY_TOOL_CONFIRM_TIMEOUT", str(DEFAULT_TIMEOUT)))
        except ValueError:
            return DEFAULT_TIMEOUT

    def create(self, chat_session_id: str, tool: str,
               payload: dict[str, Any]) -> PendingConfirmation:
        conf = PendingConfirmation(
            request_id=f"cfm-{secrets.token_hex(8)}",
            chat_session_id=chat_session_id,
            tool=tool,
            payload=payload,
        )
        with self._lock:
            self._pending[conf.request_id] = conf
        return conf

    def wait(self, conf: PendingConfirmation,
             timeout: float | None = None) -> tuple[bool, str]:
        """阻塞到用户答复 / 超时。超时按取消处理。"""
        if not conf._event.wait(timeout if timeout is not None else self.timeout):
            with self._lock:
                self._pending.pop(conf.request_id, None)
            logger.warning("tool_confirm.timeout · id=%s tool=%s", conf.request_id, conf.tool)
            return False, "等待用户确认超时，未执行生成"
        with self._lock:
            self._pending.pop(conf.request_id, None)
        return conf.approved, conf.feedback

    def resolve(self, request_id: str, approved: bool, feedback: str = "") -> bool:
        with self._lock:
            conf = self._pending.get(request_id)
        if conf is None:
            return False
        conf.approved = bool(approved)
        conf.feedback = (feedback or "").strip()
        conf._event.set()
        logger.info("tool_confirm.resolve · id=%s tool=%s approved=%s feedback=%r",
                    request_id, conf.tool, conf.approved, conf.feedback[:100])
        return True

    def cancel_session(self, chat_session_id: str, reason: str = "客户端断开") -> int:
        """前端断开时把该会话所有待确认一律按取消处理，避免 kernel 线程等满超时。"""
        with self._lock:
            pending = [c for c in self._pending.values()
                       if c.chat_session_id == chat_session_id]
        for conf in pending:
            conf.approved = False
            conf.feedback = reason
            conf._event.set()
        if pending:
            logger.info("tool_confirm.cancel_session · sid=%s count=%d",
                        chat_session_id, len(pending))
        return len(pending)


confirmations = ToolConfirmationManager()


def confirm_media_use(sandbox: Any, *, category: str, model: str,
                      title: str = "", prompt: str = "",
                      reference_images: list[str] | None = None,
                      args: dict[str, Any] | None = None,
                      skill: str = "", script: str = "",
                      tool: str = "media") -> tuple[bool, str]:
    """媒体生成前问用户（平台 image_generate / 脚本型 skill 共用）。

    返回 (approved, feedback)。没有前端 emitter（如单测直调）、服务端关闭确认、
    或会话开了**自动模式**（免确认卡，对标 tcs 无人值守）时直接放行。
    """
    from server.agent.model_config import confirm_before_use, role_default

    if getattr(sandbox, "auto_mode", False):
        sandbox.emit("note", f"自动模式：免确认执行 {tool}",
                     auto_mode=True, tool=tool, category=category, model=model)
        return True, ""
    if not confirm_before_use() or getattr(sandbox, "_emitter", None) is None:
        return True, ""
    vision_model = (getattr(sandbox, "preferred_vision_model", "") or "").strip() \
        or role_default("vision")
    conf = confirmations.create(sandbox.chat_session_id, tool, {
        "category": category, "model": model, "skill": skill, "script": script,
        "title": title,
    })
    label = f"等待确认生成 · {tool} · {model or '默认模型'}"
    sandbox.emit(
        "tool_confirm_request", label,
        tool=tool, skill=skill, script=script, category=category,
        model=model, vision_model=vision_model,
        title=title or ("视频生成" if category == "video" else "图片生成"),
        prompt=prompt, reference_images=list(reference_images or []),
        args=args or {}, request_id=conf.request_id,
        timeout_s=confirmations.timeout, sandbox_session_id=sandbox.id,
    )
    approved, feedback = confirmations.wait(conf)
    sandbox.emit(
        "tool_confirm_result",
        "用户确认生成" if approved else ("用户要求修改" if feedback else "用户取消生成"),
        tool=tool, skill=skill, script=script,
        request_id=conf.request_id, approved=approved, feedback=feedback,
    )
    return approved, feedback

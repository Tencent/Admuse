"""每次请求的沙箱会话 · 对标 tcs `CloudAgentSessionService` + webhook-signature。

我们不是真沙箱（没有 E2B pod），语义是：
  - 每条 user message 开一个 SandboxSession：id / webhook_token / webhook_secret
  - 该 message 内所有工具调用都带这个 id → 可以关联、可以回调签名
  - message 处理完回收

HMAC 签名协议完全照抄 tcs `webhook-signature.service.ts:62 verifySignature()`：
    stringToSign = f"{method}\n{path}\n{sortedQuery}\n{sha256(body).hex}\n"
    signature    = HMAC-SHA256(secret, stringToSign).hex
    传递方式      ?signature=XXXX
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any


@dataclass
class SandboxSession:
    id: str
    chat_session_id: str
    user_id: str
    user_message_idx: int
    webhook_token: str
    webhook_secret: str
    # session 级模型偏好（handler 用它覆盖 env 默认）
    preferred_image_model: str = ""
    preferred_video_model: str = ""
    preferred_vision_model: str = ""
    # 会话级 skill 白名单；run_skill_script 只允许执行这里的 skill（空=全部）
    allowed_skills: list[str] = field(default_factory=list)
    # 自动模式：媒体工具免确认卡（对标 tcs 无人值守）
    auto_mode: bool = False
    # 当前 turn 的中断信号（threading.Event）；chat 路由创建并挂上来
    cancel_event: Any = None
    # 会话绑定的 AGS 沙箱 ID（每会话复用一个云沙箱）
    ags_sandbox_id: str = ""
    created_at: float = field(default_factory=time.time)
    tool_invocations: list[dict[str, Any]] = field(default_factory=list)
    # 本轮经过宿主 /api/ags-llm 代理的逐次模型调用指标（TTFT/usage/tok per s）
    llm_calls: list[dict[str, Any]] = field(default_factory=list)
    llm_call_seq: int = 0
    # kernel 在调 skill handler 前把这个绑上，handler 用 sandbox.emit(...)
    # 直接把中间进度流到前端时间线。无绑定时 emit 是 no-op。
    _emitter: Any = None

    def record_tool_call(self, tool: str, args: dict[str, Any], ok: bool,
                         duration_ms: int, error: str | None = None) -> None:
        self.tool_invocations.append({
            "ts": time.time(), "tool": tool, "args": args, "ok": ok,
            "duration_ms": duration_ms, "error": error,
        })

    def emit(self, event_type: str, label: str = "", **detail: Any) -> None:
        """handler 内按阶段流出事件到前端时间线；无 emitter 绑定时静默跳过。"""
        emitter = self._emitter
        if emitter is None:
            return
        try:
            emitter(event_type, label, detail)
        except Exception:
            pass

    def record_llm_call(self, metric: dict[str, Any], label: str = "") -> None:
        """记录一次经过宿主 LLM 代理的模型调用，并实时送入本 turn 事件流。"""
        self.llm_call_seq += 1
        metric = dict(metric or {})
        metric.setdefault("seq", self.llm_call_seq)
        self.llm_calls.append(metric)
        try:
            self.emit("llm_call",
                      label or f"模型调用 #{metric['seq']} · {metric.get('model') or '?'}",
                      **metric)
        except Exception:
            pass


class SandboxSessionManager:
    def __init__(self) -> None:
        self._store: dict[str, SandboxSession] = {}
        self._lock = threading.Lock()

    def open(self, chat_session_id: str, user_message_idx: int,
             user_id: str = "default",
             preferred_image_model: str = "",
             preferred_video_model: str = "",
             preferred_vision_model: str = "",
             allowed_skills: list[str] | None = None,
             auto_mode: bool = False,
             ags_sandbox_id: str = "") -> SandboxSession:
        sbx_id = f"sbx-{secrets.token_hex(6)}"
        s = SandboxSession(
            id=sbx_id,
            chat_session_id=chat_session_id,
            user_id=user_id or "default",
            user_message_idx=user_message_idx,
            webhook_token=secrets.token_hex(16),
            webhook_secret=secrets.token_hex(32),
            preferred_image_model=preferred_image_model or "",
            preferred_video_model=preferred_video_model or "",
            preferred_vision_model=preferred_vision_model or "",
            allowed_skills=list(allowed_skills or []),
            auto_mode=bool(auto_mode),
            ags_sandbox_id=ags_sandbox_id or "",
        )
        with self._lock:
            self._store[sbx_id] = s
        return s

    def get(self, sbx_id: str) -> SandboxSession | None:
        with self._lock:
            return self._store.get(sbx_id)

    def get_by_token(self, token: str) -> SandboxSession | None:
        """按本轮 webhook_token 查找活跃 SandboxSession（供 AGS HTTP MCP/LLM 代理鉴权）。"""
        if not token:
            return None
        with self._lock:
            items = list(self._store.values())
        for s in items:
            if s.webhook_token and hmac.compare_digest(s.webhook_token, token):
                return s
        return None

    def close(self, sbx_id: str) -> SandboxSession | None:
        with self._lock:
            return self._store.pop(sbx_id, None)


def sign_body(method: str, path: str, query: dict[str, str],
              body_bytes: bytes, secret: str) -> str:
    """照抄 tcs stringToSign 构造。query 按 key 字典序。"""
    sorted_q = "&".join(f"{k}={query[k]}" for k in sorted(query))
    body_hash = hashlib.sha256(body_bytes).hexdigest()
    string_to_sign = f"{method.upper()}\n{path}\n{sorted_q}\n{body_hash}\n"
    return hmac.new(secret.encode(), string_to_sign.encode(), hashlib.sha256).hexdigest()


def verify_body(method: str, path: str, query: dict[str, str],
                body_bytes: bytes, secret: str, signature: str) -> bool:
    expected = sign_body(method, path, query, body_bytes, secret)
    return hmac.compare_digest(expected, signature)


# ── 模块级共享单例 ────────────────────────────────────────
# 跨请求复用同一个 SandboxSessionManager 实例。
sandboxes = SandboxSessionManager()

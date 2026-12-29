"""AgentKernel · 对标 tcs `cloud-agent-runtime.service.ts`。

执行内核固定为 CodeBuddy CLI（运行在远端 AGS 沙箱内）。
本模块只保留统一的事件/回复数据结构与 kernel 工厂。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

logger = logging.getLogger("adcreativebuddy.kernel")


@dataclass
class AgentEvent:
    """前端渲染用的「动作时间线」节点。"""
    ts: float                              # unix 秒
    type: str                              # init | thinking | tool_use | tool_result | assistant_text | result | note
    label: str = ""                        # 一行人读的描述
    detail: dict[str, Any] = field(default_factory=dict)   # model / args / preview / duration_ms ...

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentReply:
    text: str
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)   # ← 外显时间线
    model: str = ""                        # ← 真实使用的模型
    # ── 多轮对话 ──
    # turns: send() 内每一次模型交互产出一个 turn；
    # chat.py 会按 turn 展开成多条 session.messages（assistant + 若干 tool），
    # 这样下一轮回放时 assistant.tool_calls 和它紧跟的 tool_result 一一对应。
    # 每个 turn 字段：
    #   openai_assistant_dump: dict  原始 assistant message 的 dump（供下轮回放）
    #   tool_calls_front:      list  前端用格式 [{id, tool, args}]（可选）
    #   text:                  str   本轮 assistant 的 content（可空）
    #   tool_result_messages:  list  [{tool_call_id, content}]
    #   model:                 str   本轮用的 model id
    turns: list[dict[str, Any]] = field(default_factory=list)
    # ── 兼容字段（旧调用方可能还在用）──
    openai_assistant_dump: dict[str, Any] = field(default_factory=dict)
    tool_result_messages: list[dict[str, Any]] = field(default_factory=list)


class AgentKernel(Protocol):
    """所有 kernel 的统一接口。签名对标 tcs `cloud-agent-session-stream` 的入参。

    - chat_session: Session 对象，kernel 可读消息历史 / 偏好模型；
    - user_text:    本轮用户输入；
    - sandbox:      本次请求创建的 SandboxSession（HMAC 签名、工具执行上下文）；
    - model_override: 前端 per-message 覆盖，优先级高于 session.preferred_llm_model；
    - on_event:     事件回调，用于流式推送到前端。
    """

    def send(
        self,
        chat_session: Any,
        user_text: str,
        sandbox: Any,
        model_override: str = "",
        on_event: Callable[[dict[str, Any]], None] | None = None,
        cancel_event: Any = None,
    ) -> AgentReply: ...


EmitCb = Any  # Callable[[dict], None] | None


def _emit(events: list[dict[str, Any]], on_event: EmitCb, evt: AgentEvent) -> None:
    """append + 实时回调，让上层能流式转发。"""
    d = evt.to_dict()
    events.append(d)
    if on_event:
        try:
            on_event(d)
        except Exception:
            logger.exception("on_event callback error")


def get_kernel() -> AgentKernel:
    """唯一内核：CodeBuddy CLI（远端 AGS 沙箱内执行）。"""
    from server.agent.codebuddy_kernel import CodeBuddyKernel
    return CodeBuddyKernel()

"""OpenAI 兼容 chat/completions 客户端（只用标准库）。

- 审查员 / 聚类 / LLM 优化器都走这里；模型名与网关在 apo.yaml 的 `llm` 段和各段 `model` 覆盖。
- `APO_LLM_BACKEND=mock`（或 llm.backend: mock）时不发请求，由调用方提供的 mock 函数生成
  合法输出，用于离线跑通流程和单测。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .config import Config


class LLMError(Exception):
    pass


@dataclass
class LLMSettings:
    base_url: str = ""
    api_key: str = ""
    model: str = ""
    backend: str = "openai"
    timeout_s: float = 600
    max_retries: int = 3
    temperature: float | None = None
    max_tokens: int | None = None
    headers: dict[str, str] = field(default_factory=dict)


def settings_for(cfg: Config, section: str, inherit: str | None = None) -> LLMSettings:
    base = dict(cfg.section("llm"))
    chain = [inherit, section] if inherit and inherit != section else [section]
    for sec_name in chain:
        if not sec_name:
            continue
        sec = cfg.section(sec_name)
        for k in ("base_url", "api_key", "model", "timeout_s", "max_retries", "temperature", "max_tokens"):
            if sec.get(k) not in (None, ""):
                base[k] = sec[k]
        override = sec.get("llm") or {}
        if isinstance(override, dict):
            base.update({k: v for k, v in override.items() if v not in (None, "")})
    model = base.get("model") or ""
    backend = cfg.env.get("APO_LLM_BACKEND") or base.get("backend") or "openai"
    env = cfg.env
    default_max_tokens = env.get("APO_LLM_MAX_TOKENS") or base.get("max_tokens")
    return LLMSettings(
        base_url=str(base.get("base_url") or env.get("APO_LLM_BASE_URL") or env.get("OPENAI_BASE_URL") or ""),
        api_key=str(base.get("api_key") or env.get("APO_LLM_API_KEY") or env.get("OPENAI_API_KEY") or ""),
        model=str(model or env.get("APO_LLM_MODEL") or env.get("OPENAI_MODEL") or ""),
        backend=str(backend),
        timeout_s=float(base.get("timeout_s") or 600),
        max_retries=int(base.get("max_retries") or 3),
        temperature=None if base.get("temperature") in (None, "") else float(base["temperature"]),
        max_tokens=None if default_max_tokens in (None, "") else int(default_max_tokens),
        headers={str(k): str(v) for k, v in (base.get("headers") or {}).items()},
    )


def image_part(path: Path) -> dict[str, Any]:
    mime = mimetypes.guess_type(str(path))[0] or "image/jpeg"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


MockFn = Callable[[list[dict[str, Any]]], str]


def _single_chat_call(
    url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    settings: LLMSettings,
    purpose: str,
) -> tuple[str, str]:
    cur_body = dict(body)
    last_err: Exception | None = None
    for attempt in range(settings.max_retries + 1):
        data = json.dumps(cur_body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=settings.timeout_s) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            choice = payload["choices"][0]
            content = choice["message"]["content"]
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            if not str(content).strip():
                raise LLMError("模型返回空内容")
            finish_reason = str(choice.get("finish_reason") or "stop")
            return str(content), finish_reason
        except urllib.error.HTTPError as exc:
            detail = (
                exc.read().decode("utf-8", "replace")[:500]
                if getattr(exc, "fp", None) is not None
                else str(exc.msg or "")[:500]
            )
            last_err = LLMError(f"HTTP {exc.code}: {detail}")
            if exc.code == 400 and "max_tokens" in detail.lower() and cur_body.get("max_tokens"):
                old_mt = int(cur_body["max_tokens"])
                if old_mt > 32768:
                    cur_body["max_tokens"] = 32768
                elif old_mt > 16384:
                    cur_body["max_tokens"] = 16384
                else:
                    cur_body.pop("max_tokens", None)
                continue
            retryable_auth = exc.code in (401, 403) and ("rate_limit" in detail.lower() or "temporarily" in detail.lower())
            if exc.code not in (408, 429, 500, 502, 503, 504) and not retryable_auth:
                break
        except (urllib.error.URLError, TimeoutError, KeyError, json.JSONDecodeError, LLMError) as exc:
            last_err = exc
        time.sleep(min(60, 2 ** attempt * 3))
    raise LLMError(f"{purpose} 调用失败：{last_err}")


def chat(
    settings: LLMSettings,
    messages: list[dict[str, Any]],
    *,
    purpose: str,
    mock: MockFn | None = None,
    max_continuations: int = 3,
) -> str:
    if settings.backend == "mock":
        if mock is None:
            raise LLMError(f"mock 后端下 {purpose} 没有提供 mock 输出")
        return mock(messages)
    if not settings.base_url or not settings.model:
        raise LLMError(f"{purpose}: llm.base_url / model 未配置（见 apo.yaml 的 llm 段与 .env）")
    url = settings.base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        if not url.endswith(("/v1", "/v2")):
            url += "/v1"
        url += "/chat/completions"
    headers = {"Content-Type": "application/json", **settings.headers}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"

    cur_messages = list(messages)
    chunks: list[str] = []
    for cont_idx in range(max_continuations + 1):
        body: dict[str, Any] = {"model": settings.model, "messages": cur_messages}
        if settings.temperature is not None:
            body["temperature"] = settings.temperature
        if settings.max_tokens:
            body["max_tokens"] = settings.max_tokens
        chunk, finish_reason = _single_chat_call(url, headers, body, settings, purpose)
        chunks.append(chunk)
        if finish_reason not in ("length", "max_tokens") or cont_idx >= max_continuations:
            break
        print(
            f"[apo-kit] {purpose}: 单次输出达到长度上限 (finish_reason={finish_reason}, 已输出 {sum(len(c) for c in chunks)} 字)，自动发起续写 ({cont_idx + 1}/{max_continuations})...",
            flush=True,
        )
        cur_messages = cur_messages + [
            {"role": "assistant", "content": chunk},
            {
                "role": "user",
                "content": (
                    "你的上一条输出因达到单次输出长度上限而在中途截断。"
                    "请严格从上一条末尾截断处的下一个字符直接继续输出剩余内容"
                    "（严禁重复已输出内容，严禁添加任何解释前缀或代码块包裹，直至完整输出所有剩余块与结束标记）："
                ),
            },
        ]
    return "".join(chunks)


def extract_json(text: str) -> Any:
    """从模型输出里抠出第一个完整 JSON 对象/数组。"""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        try:
            return json.loads(fence.group(1))
        except json.JSONDecodeError:
            pass
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        while start != -1:
            depth, in_str, esc = 0, False, False
            for i in range(start, len(text)):
                ch = text[i]
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        try:
                            return json.loads(text[start : i + 1])
                        except json.JSONDecodeError:
                            break
            start = text.find(opener, start + 1)
    raise LLMError("输出里找不到合法 JSON")


def last_user_text(messages: list[dict[str, Any]]) -> str:
    for msg in reversed(messages):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        return "\n".join(p.get("text", "") for p in content or [] if isinstance(p, dict))
    return ""

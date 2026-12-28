"""Subagent 发现 · 对标 tcs `.codebuddy/subagents/*.md`。

每个 subagent 是 `subagents/<slug>.md`，frontmatter 带 `name/description/model/tools:`，
正文是它的 system prompt。本模块只负责发现与解析，供 `/api/subagents` 使用；
实际调度由沙箱内的 CodeBuddy CLI 原生 Agent 能力完成。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from server.config import SUBAGENTS_DIR
from server.skills_registry.loader import _parse_frontmatter

logger = logging.getLogger("adcreativebuddy.subagent")


@dataclass
class SubagentSpec:
    name: str
    description: str
    system_prompt: str
    model: str = ""           # 空字符串 → 继承父 kernel 的 model
    tools: list[str] = field(default_factory=list)   # 允许的工具名（白名单）
    path: Path | None = None


def load_subagents() -> list[SubagentSpec]:
    out: list[SubagentSpec] = []
    if not SUBAGENTS_DIR.is_dir():
        return out
    for entry in sorted(SUBAGENTS_DIR.iterdir()):
        if not entry.is_file() or entry.suffix.lower() != ".md":
            continue
        try:
            text = entry.read_text(encoding="utf-8")
            fm, body = _parse_frontmatter(text)
        except Exception as exc:
            logger.warning("subagent_parse_fail · path=%s err=%s", entry, exc)
            continue
        name = fm.get("name") or entry.stem
        description = fm.get("description") or ""
        model = fm.get("model") or ""
        tools = fm.get("tools") or fm.get("allowed-tools") or []
        if isinstance(tools, str):
            tools = [t.strip() for t in tools.split(",") if t.strip()]
        out.append(SubagentSpec(
            name=name, description=description,
            system_prompt=body.strip(),
            model=model, tools=list(tools), path=entry,
        ))
        logger.info("subagent.loaded · name=%s model=%s tools=%d",
                    name, model or "(inherit)", len(tools))
    return out

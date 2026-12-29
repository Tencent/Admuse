"""Skill 使用频次统计（能力市场按使用频率排序用）。

数据来源：会话存档 `var/sessions/<sid>.json` 里每条消息的 `tool_calls`。
计次口径（两次都算，反映"被用起来"的次数）：
  · `Skill` 工具加载某个 skill（args.skill）
  · `run_skill_script` 执行该 skill 的脚本（args.skill）

扫描成本：100 个会话约几十 MB，按「目录 mtime + 60s TTL」缓存，
首次请求可能略慢（~100ms 级），之后走缓存。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

from server.config import REPO_ROOT, env

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_CACHE: dict[str, Any] = {"ts": 0.0, "sig": None, "data": {}}
_TTL = 60.0

_SKILL_TOOLS = {"Skill"}
_SCRIPT_TOOL_HINTS = ("run_skill_script",)


def _sessions_dir() -> Path:
    root = env("ADCREATIVEBUDDY_SESSIONS_DIR")
    return Path(root) if root else (REPO_ROOT / "var" / "sessions")


def _signature(files: list[Path]) -> tuple[int, float]:
    """会话目录签名：文件数 + 最新 mtime（用于失效缓存）。"""
    latest = 0.0
    for f in files:
        try:
            latest = max(latest, f.stat().st_mtime)
        except OSError:
            continue
    return len(files), latest


def _skill_of(tool: str, args: Any) -> str | None:
    """从一次工具调用里取出 skill 名（非 skill 相关返回 None）。"""
    if not isinstance(args, dict):
        return None
    name = str(args.get("skill") or "").strip()
    if not name:
        return None
    t = str(tool or "")
    if t in _SKILL_TOOLS:
        return name
    if any(h in t for h in _SCRIPT_TOOL_HINTS):
        return name
    return None


def usage_counts(force: bool = False) -> dict[str, int]:
    """{skill 名: 使用次数}。

    数据源改为「会话索引库」的 skill_usage 表（append 时增量累加）；
    索引为空（首次部署/老库）时才回退扫会话 JSON，并重建索引。
    """
    try:
        from server.agent.session_index import get_index
        idx = get_index()
        counts = idx.list_skill_usage()
        if counts:
            return counts
    except Exception:
        pass
    return _scan_and_rebuild(force=force)


def _scan_and_rebuild(force: bool = False) -> dict[str, int]:
    """兜底：扫 var/sessions/*.json 统计后写入索引库（只会在索引为空时跑一次）。"""
    dirp = _sessions_dir()
    files: list[Path] = []
    try:
        files = [p for p in dirp.glob("*.json") if p.is_file()]
    except OSError:
        return {}
    sig = _signature(files)
    now = time.time()
    with _LOCK:
        if (not force and _CACHE["data"] and _CACHE["sig"] == sig
                and now - _CACHE["ts"] < _TTL):
            return dict(_CACHE["data"])

    counts: dict[str, int] = {}
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        for msg in data.get("messages") or []:
            for call in (msg.get("tool_calls") or []):
                if not isinstance(call, dict):
                    continue
                name = _skill_of(call.get("tool"), call.get("args"))
                if name:
                    counts[name] = counts.get(name, 0) + 1

    with _LOCK:
        _CACHE.update(ts=now, sig=sig, data=counts)
    try:
        from server.agent.session_index import get_index
        get_index().rebuild_skill_usage(counts)
    except Exception:
        logger.exception("skill.usage.index_sync_fail")
    logger.info("skill.usage.refresh · skills=%d · files=%d", len(counts), len(files))
    return dict(counts)

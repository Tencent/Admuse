"""CodeBuddy CLI transcript 的宿主侧清理工具（AGS 远端 transcript 适配）。

本地沙箱已移除；transcript 实际存放在 AGS 沙箱的
`/home/user/.codebuddy/projects/workspace/<sid>.jsonl`。`ags_manager` 负责
读回本地临时文件 → 调用本模块的 Path 版本 → 写回沙箱。

包含：
  - `sanitize_transcript(path)`：清理被终端/事件流/NUL 污染的用户消息（防 400）；
  - `trim_transcript(path)`：超大会话的「无损骨架」裁剪（防 1M tokens）；
  - `drop_trailing_user_message(path, user_text)`：429 重跑前删掉重复写入的用户消息。
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

logger = logging.getLogger("adcreativebuddy.transcript_clean")

_TRANSCRIPT_JUNK_MARKERS = (
    "\n\n/bin/bash: warning:",
    "\n\nsh: warning:",
    "\n\nbash: line 0:",
    "\n\nstrace:",
    "\n\n{\"type\": \"start\"",
    "\n\n{\"type\": \"event\"",
    "\n\n{\"type\": \"heartbeat\"",
    "\n\n{\"current\":",
    "\n\nCannot find device",
    "\n\nzhiyan-log-agent",
)
_TRANSCRIPT_JUNK_RE = re.compile(r"\n\n\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \[\w+\]")
_TRANSCRIPT_MAX_USER_CHARS = 20000
_TRANSCRIPT_MAX_BYTES = 8 * 1024 * 1024     # ≈200 万 token 的安全线
_TOOL_RESULT_KEEP_CHARS = 4000               # 裁剪时每条工具结果保留的字符数


def _clean_user_text(text: str) -> str:
    """去掉被灌进用户消息的环境垃圾（终端输出 / 事件流 / NUL 缓冲）。"""
    t = text.replace("\x00", "")
    while True:
        cut = -1
        for m in _TRANSCRIPT_JUNK_MARKERS:
            i = t.find(m)
            if i != -1 and (cut == -1 or i < cut):
                cut = i
        m = _TRANSCRIPT_JUNK_RE.search(t)
        if m and (cut == -1 or m.start() < cut):
            cut = m.start()
        if cut == -1:
            break
        t = t[:cut]
    t = t.rstrip()
    if len(t) > _TRANSCRIPT_MAX_USER_CHARS:
        t = t[:_TRANSCRIPT_MAX_USER_CHARS] + "\n…（超长内容已截断）"
    return t


def _transcript_has_nul(path: Path) -> bool:
    """按块扫描是否含 \\u0000 转义（污染的标志）。"""
    marker = b"\\u0000"
    tail = b""
    with open(path, "rb") as f:
        while True:
            chunk = f.read(4 * 1024 * 1024)
            if not chunk:
                return False
            if marker in tail + chunk:
                return True
            tail = chunk[-8:]


def _rewrite_transcript(path: Path) -> bool:
    changed = False
    out: list[str] = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip():
                continue
            if "\\u0000" not in line and "\x00" not in line and len(line) < 100000:
                out.append(line)
                continue
            try:
                frame = json.loads(line)
            except Exception:
                out.append(line)
                continue
            if frame.get("type") == "message" and frame.get("role") == "user":
                for c in (frame.get("content") or []):
                    if isinstance(c, dict) and isinstance(c.get("text"), str):
                        cleaned = _clean_user_text(c["text"])
                        if cleaned != c["text"]:
                            c["text"] = cleaned
                            changed = True
            out.append(json.dumps(frame, ensure_ascii=False))
    if not changed:
        return False
    tmp = path.with_suffix(".jsonl.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    return True


def sanitize_transcript(path: Path) -> bool:
    """清理 transcript 里被污染的用户消息；返回是否改动。"""
    try:
        size = path.stat().st_size
        # 快速体检：没有 NUL 转义且体积正常 → 无需清理
        if size < 4 * 1024 * 1024 and not _transcript_has_nul(path):
            return False
        changed = _rewrite_transcript(path)
        if changed:
            logger.warning("transcript.sanitized · path=%s · was=%s bytes", path, size)
        return changed
    except Exception:
        logger.exception("transcript.sanitize_fail · path=%s", path)
        return False


def trim_transcript(path: Path, max_bytes: int = _TRANSCRIPT_MAX_BYTES) -> bool:
    """会话 transcript 过大时做「无损骨架」裁剪；返回是否改动。"""
    try:
        size = path.stat().st_size
        if size <= max_bytes:
            return False
        kept: list[str] = []
        dropped = truncated = 0
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line.strip():
                    continue
                try:
                    frame = json.loads(line)
                except Exception:
                    kept.append(line)
                    continue
                ftype = frame.get("type")
                if ftype == "file-history-snapshot":
                    dropped += 1
                    continue
                if ftype == "function_call_result":
                    out = frame.get("output")
                    note = "\n…（工具输出过长已截断，原文 %d 字符）"
                    if isinstance(out, list):
                        for item in out:
                            if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                                continue
                            if len(item["text"]) > _TOOL_RESULT_KEEP_CHARS:
                                orig = len(item["text"])
                                item["text"] = item["text"][:_TOOL_RESULT_KEEP_CHARS] + (note % orig)
                                truncated += 1
                    elif isinstance(out, str) and len(out) > _TOOL_RESULT_KEEP_CHARS:
                        orig = len(out)
                        frame["output"] = out[:_TOOL_RESULT_KEEP_CHARS] + (note % orig)
                        truncated += 1
                    line = json.dumps(frame, ensure_ascii=False)
                kept.append(line)
        tmp = path.with_suffix(".jsonl.trim.tmp")
        tmp.write_text("\n".join(kept) + "\n", encoding="utf-8")
        os.replace(tmp, path)
        logger.warning("transcript.trimmed · path=%s · %.1fMB→%.1fMB · dropped=%d truncated=%d",
                       path, size / 1048576, path.stat().st_size / 1048576, dropped, truncated)
        return True
    except Exception:
        logger.exception("transcript.trim_fail · path=%s", path)
        return False


def drop_trailing_user_message(path: Path, user_text: str) -> bool:
    """429 重跑前删掉最后一条与 user_text 前缀匹配的 user 帧；返回是否删除。"""
    try:
        lines = [ln for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()
                 if ln.strip()]
        want = (user_text or "").strip()[:60]
        for i in range(len(lines) - 1, -1, -1):
            try:
                e = json.loads(lines[i])
            except Exception:
                continue
            if e.get("type") != "message" or e.get("role") != "user":
                continue
            txt = ""
            for c in (e.get("content") or []):
                if isinstance(c, dict) and isinstance(c.get("text"), str):
                    txt = c["text"].strip()
                    break
            if want and txt.startswith(want):
                lines.pop(i)
                tmp = path.with_suffix(".jsonl.tmp")
                tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
                os.replace(tmp, path)
                logger.info("transcript.retry_drop_user_msg · path=%s", path)
                return True
            break
        return False
    except Exception:
        logger.exception("transcript.retry_drop_user_msg_fail · path=%s", path)
        return False

"""确定性热点过滤与去重（搬自 DR 内核 ``discovery/hotspot_policy.py`` + ``tools_hotspot.py``）。

纪律：LLM 是第二道筛子，不是第一道。涉政/军事/灾难/过期/畸形/重复
必须在任何模型调用之前被确定性地剔除，模型无权推翻。

与内核版本的差异（迁移实测发现）
--------------------------------
DR 原实现有**两层**关键词过滤，两层口径不同：

1. ``discovery/hotspot_policy.event_block_reasons``：只查 ``summary``，
   词表偏窄（少了「国家领导」「重大事故」等）。
2. ``tools_hotspot.deterministic_hard_blocks``：查 ``title + summary + event``
   **三个字段**，词表更全，且自带良性语境排除（直播事故/乌龙等）。

只用第 1 层会放过「金正恩将访华」「XX 任市委书记」这类实际出现的事件。
本模块把两层合并成一次判定，取并集，并保留良性语境排除。
"""
from __future__ import annotations

import datetime as dt
import re
from difflib import SequenceMatcher
from typing import Any

_POLITICAL_BLOCK = 2
_POLITICAL_REVIEW = {1}

#: 第 1 层（内核 hotspot_policy）：最宽泛的政治/灾难类词
_BLOCK_RE = re.compile(
    r"时政|政治|外交|政府|国家领导|领导人|官员|纪委|反腐|审查调查|"
    r"军事|军队|国防|战争|冲突|袭击|爆炸|"
    r"灾难|事故|死亡|去世|遇难|伤亡|疫情|病毒|"
    r"谣言|违法|犯罪|被捕|判刑|起诉|"
    r"医疗功效|治愈|根治|降血糖|降血压|包治|"
    r"投资收益|稳赚|理财|炒股|彩票"
)

#: 第 2 层（内核 tools_hotspot）：补第 1 层缺的表述，且用于 title 检查
_HARD_BLOCK_RE = re.compile(
    r"时政|政治|外交|国家领导|领导人|纪委|反腐|审查调查|"
    r"军事|军队|国防|战争|武装冲突|袭击|爆炸|"
    r"灾难|重大事故|死亡|去世|遇难|伤亡|疫情|"
    r"违法|犯罪|被捕|判刑|诈骗案|"
    r"医疗功效|治愈|根治|降血糖|降血压|包治|"
    r"投资收益|稳赚|非法集资|"
    r"访华|会见|接见|常委|省委|市委|县委|区委|"
    r"人民政府|国务院|中共中央|总书记|主席令|人大|政协|"
    r"地震|台风|洪水|海啸|坠机|空难|火灾"
)

#: 良性语境：命中这些词时不算阻断（避免「直播事故」这类误伤）
_BENIGN_CONTEXT_RE = re.compile(
    r"直播事故|运营事故|舞台事故|穿搭事故|手滑|乌龙|戏剧冲突|剧情冲突|内线冲突")

_NORM_RE = re.compile(r"[\s，。；：、,.;:!?！？（）()【】\[\]“”‘’\"'`·\-—_/]+")


def normalize_political(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _today(now: dt.date | dt.datetime | None = None) -> dt.date:
    if isinstance(now, dt.datetime):
        return now.date()
    if isinstance(now, dt.date):
        return now
    return dt.date.today()


def _parse_day(value: Any) -> dt.date | None:
    text = str(value or "").replace("-", "")[:8]
    if len(text) != 8:
        return None
    try:
        return dt.date.fromisoformat(f"{text[:4]}-{text[4:6]}-{text[6:8]}")
    except ValueError:
        return None


def is_expired(event: dict[str, Any], now: dt.date | dt.datetime | None = None) -> bool:
    window = event.get("valid_window")
    if not isinstance(window, list) or len(window) != 2:
        return True
    start, end = _parse_day(window[0]), _parse_day(window[1])
    if start is None or end is None:
        return True
    today = _today(now)
    return not (start <= today <= end)


def event_block_reasons(event: dict[str, Any],
                        now: dt.date | dt.datetime | None = None) -> list[str]:
    reasons: list[str] = []
    if not str(event.get("event_id") or event.get("signal_id") or "").strip():
        reasons.append("missing_event_id")
    summary = str(event.get("summary") or event.get("event") or "").strip()
    if not summary:
        reasons.append("missing_summary")
    if not str(event.get("url") or "").strip():
        reasons.append("missing_url")
    political = normalize_political(event.get("political_figure_involved"))
    if political == _POLITICAL_BLOCK:
        reasons.append("political_blocked")
    elif political is None or political in _POLITICAL_REVIEW:
        reasons.append("political_review")
    if is_expired(event, now):
        reasons.append("expired")

    # 关键词：两层词表取并集，检查 title + summary + event 三个字段，
    # 但先剥掉良性语境（直播事故/乌龙等），避免误伤。
    text = (f"{event.get('title') or ''} {event.get('summary') or ''} "
            f"{event.get('event') or ''}").strip()
    cleaned = _BENIGN_CONTEXT_RE.sub("", text)
    for pattern, label in ((_BLOCK_RE, "blocked_keyword"), (_HARD_BLOCK_RE, "blocked_hard")):
        match = pattern.search(cleaned)
        if match:
            tag = f"{label}:{match.group(0)}"
            if tag not in reasons:
                reasons.append(tag)
    return reasons


def is_borrowable_event(event: dict[str, Any],
                        now: dt.date | dt.datetime | None = None) -> bool:
    return not event_block_reasons(event, now)


def _norm(value: Any) -> str:
    return _NORM_RE.sub("", str(value or "")).lower()


def _similar(a: Any, b: Any) -> float:
    left, right = _norm(a), _norm(b)
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, left, right).ratio()


def dedupe_events(events: list[dict[str, Any]], *, threshold: float = 0.92) -> list[dict[str, Any]]:
    """Dedupe by event_id and near-duplicate summary; keep the hotter event."""
    out: list[dict[str, Any]] = []
    for event in events:
        row = dict(event)
        event_id = str(row.get("event_id") or row.get("signal_id") or "").strip()
        duplicate = None
        for kept in out:
            if event_id and event_id == str(kept.get("event_id") or kept.get("signal_id") or ""):
                duplicate = kept
                break
            if _similar(row.get("summary") or row.get("event"),
                         kept.get("summary") or kept.get("event")) >= threshold:
                duplicate = kept
                break
        if duplicate is None:
            out.append(row)
            continue
        row_heat = float(row.get("heat") or row.get("heat_percentile") or 0)
        kept_heat = float(duplicate.get("heat") or duplicate.get("heat_percentile") or 0)
        if row_heat > kept_heat:
            row["duplicate_of"] = duplicate.get("event_id") or duplicate.get("signal_id")
            out[out.index(duplicate)] = row
    return out

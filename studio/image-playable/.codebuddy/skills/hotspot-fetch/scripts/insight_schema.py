"""爆点解析 V2 契约：可信材料、证据校验、方案归一化与兼容投影。

设计边界：
- 材料（material）由服务端生成，模型只能引用其中的 `source_id`，不能自造来源；
- 校验分两层：确定性结构/引用校验（本模块），以及由调用方提交的语义审查结论；
- 任何展示字段都从选中的 brief 投影，不再允许“六维 + 一段散文”各写各的。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from typing import Any

from communication_theory import validate_communication  # noqa: E402
from envelope import E01, DrError  # noqa: E402
from insight_attribution import resolve_links  # noqa: E402
from insight_dims import DIMS  # noqa: E402

SCHEMA_V2 = "hotspot-insight-v2"
MATERIAL_SCHEMA = "hotspot-insight-material-v2"

MAX_BRIEFS = 3
MAX_CONTEXT_CHARS = 600
MAX_PAYLOAD_CHARS = 80000
MAX_BRIEF_CHARS = 4000

BANNED_CLAIMS = (
    "会爆", "必爆", "保证会爆", "爆款保证", "效果保证", "保证有效", "保证爆单",
    "保证销量", "保证转化", "稳赚", "一定火", "必然会火", "必然爆", "CTR 提升", "提升CTR",
)
PRODUCT_CLAIM_RE = re.compile(r"(销量|排名|市占|全网第|热销|冠军品牌|万人|亿人|百分之百|100%|国家级|顶级)")

ROLES = ("hook", "subject", "product", "scene", "contrast", "detail", "cta")
PRODUCT_ROLES = ("solves_need", "completes_style", "enables_scene", "symbolic_gift", "other")
SUBJECTS = ("person_wearing", "product_closeup", "scene", "mixed", "unknown")
TEXT_DENSITY = ("low", "medium", "high", "unknown")
MODES = ("single", "grid", "any")
MECHANISMS = ("attention_trigger", "contrast", "emotion", "discussion_motive",
              "remix", "aesthetic", "utility", "other")
NATURALNESS = ("high", "medium", "low")
IMPACT = ("low", "medium", "high")
VISUAL_KINDS = ("text_described", "observed", "proposed")
DEPTH_MODES = ("none", "detail", "detail_comments")
BRIEF_STATUS = ("executable", "needs_review", "not_executable")
INSIGHT_STATUS = ("ready", "partial", "insufficient_evidence", "needs_review", "analyzed")

_EVIDENCE_PREFIX = ("fact:", "symbol:", "visual:")


# --------------------------------------------------------------------- 通用归一化
def _clean(value: Any) -> str:
    return str(value or "").strip()


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit]


def _has_banned(text: str) -> str:
    for word in BANNED_CLAIMS:
        if word in text:
            return word
    return ""


def _text(value: Any, field: str, limit: int, errors: list[dict], *,
          allow_empty: bool = False, check_claims: bool = True) -> str:
    text = _clean(value)
    if not text:
        if allow_empty:
            return ""
        errors.append({"field": field, "reason": "empty"})
        return ""
    if len(text) > limit:
        # 超长属于可确定性修复：截断并继续，不因一句长文案让整次解析失败。
        return text[:limit]
    word = _has_banned(text) if check_claims else ""
    if word:
        errors.append({"field": field, "reason": "banned_claim", "word": word})
    return text


def _text_list(value: Any, field: str, each: int, maximum: int, errors: list[dict],
               *, minimum: int = 0, check_claims: bool = True) -> list[str]:
    if value is None:
        items: list[str] = []
    elif isinstance(value, (list, tuple)):
        items = [_clean(v) for v in value if _clean(v)]
    elif isinstance(value, str):
        items = [p.strip() for p in re.split(r"[、,，/;；|]+", value) if p.strip()]
    else:
        errors.append({"field": field, "reason": "not_a_list"})
        return []
    out: list[str] = []
    for item in items:
        if len(item) > each:
            item = item[:each]
        word = _has_banned(item)
        if word and check_claims:
            errors.append({"field": field, "reason": "banned_claim", "word": word})
        if item not in out:
            out.append(item)
    if len(out) > maximum:
        out = out[:maximum]
    if len(out) < minimum:
        errors.append({"field": field, "reason": "too_few", "minimum": minimum, "got": len(out)})
    return out


def phrases(value: Any, field: str = "intent", errors: list[dict] | None = None) -> list[str]:
    """六维短语归一化：字符串是「一个短语」，不是逐字数组。

    兼容历史坏数据：`["中","年","男","性"]` 会被拼回一个短语，而不是继续当四个值。
    """
    sink = errors if errors is not None else []
    if isinstance(value, str):
        text = _clean(value)
        if not text or text.lower() in {"无", "暂无", "none", "n/a", "-", "—", "未知"}:
            return []
        items = [p.strip() for p in re.split(r"[、,，/;；|]+", text) if p.strip()] or [text]
    elif isinstance(value, (list, tuple)):
        items = [_clean(v) for v in value if _clean(v)]
        items = [v for v in items if v.lower() not in {"无", "暂无", "none", "n/a", "-", "—", "未知"}]
        if len(items) >= 3 and all(len(v) == 1 for v in items):
            items = ["".join(items)]
    elif value is None:
        items = []
    else:
        sink.append({"field": field, "reason": "not_a_list"})
        return []

    out: list[str] = []
    for item in items:
        text = _clip(item, 12)
        if len(text) < 2:
            sink.append({"field": field, "reason": "phrase_too_short", "value": text})
            continue
        if _has_banned(text):
            sink.append({"field": field, "reason": "banned_claim", "value": text})
            continue
        if text not in out:
            out.append(text)
    if len(out) > 3:
        out = out[:3]
    return out


def intent_block(value: Any, errors: list[dict], prefix: str = "intent") -> dict[str, list[str]]:
    raw = value if isinstance(value, dict) else {}
    out: dict[str, list[str]] = {}
    for dim in DIMS:
        out[dim] = phrases(raw.get(dim), f"{prefix}.{dim}", errors)
    return out


# --------------------------------------------------------------------- 身份与指纹
def run_id_for(event_id: str, date: str, template_id: int, category_key: str = "") -> str:
    """同一事件在不同日期/形态/类目下必须落到不同 run，避免互相覆盖。"""
    token = "".join(ch for ch in _clean(event_id) if ch.isalnum())[:12] or "case"
    base = f"insight-{token}"
    if not category_key:
        return base
    suffix = hashlib.sha1(
        f"{date}|{int(template_id)}|{category_key}".encode("utf-8")).hexdigest()[:6]
    return f"{base}-{suffix}"


def material_fingerprint(event: dict, mappings: list[dict], category_key: str,
                         template_id: int, date: str, attribution_id: str = "") -> str:
    """只包含会改变分析结论的语义内容；热度数值变化不触发重算。"""
    payload = {
        "event_id": _clean(event.get("event_id")),
        "date": date,
        "template_id": int(template_id),
        "category_key": category_key,
        "title": _clean(event.get("title")),
        "summary": _clean(event.get("summary")),
        "keywords": sorted({_clean(k) for k in (event.get("keywords") or []) if _clean(k)}),
        "event_time": _clean(event.get("event_time")),
        "valid_window": list(event.get("valid_window") or []),
        "mappings": sorted(
            ({"key": _clean(m.get("category_key")),
              "relevance": round(float(m.get("relevance") or 0), 3)} for m in mappings),
            key=lambda row: row["key"],
        ),
    }
    if attribution_id:
        payload["attribution_report_id"] = _clean(attribution_id)
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def source_id_for(kind: str, index: int) -> str:
    return f"{kind}-{index}"


def build_sources(event: dict, analysis: dict, mappings: list[dict], category_key: str,
                  detail: dict | None = None, comments: list[dict] | None = None) -> list[dict]:
    """服务端可信来源包：每条都带定位与可信标记，模型不能扩展集合。"""
    sources: list[dict] = []

    def add(source_id: str, kind: str, text: str, locator: str, **extra: Any) -> None:
        body = _clip(_clean(text), 600)
        if not body:
            return
        sources.append({"source_id": source_id, "kind": kind, "text": body,
                        "locator": locator, "trusted": bool(extra.pop("trusted", True)), **extra})

    add("ev-title", "title", event.get("title"), "events.title")
    add("ev-summary", "summary", event.get("summary"), "events.summary")
    keywords = "、".join(_clean(k) for k in (event.get("keywords") or []) if _clean(k))
    add("ev-keywords", "keywords", keywords, "events.keywords")
    add("ev-window", "window", " ".join(_clean(x) for x in (event.get("valid_window") or [])),
        "events.valid_window")
    if analysis:
        add("verdict", "verdict",
            f"borrowable={analysis.get('borrowable')} confidence={analysis.get('confidence')}",
            "analysis.jsonl")
    seen_mapping = set()
    for idx, row in enumerate(mappings, 1):
        key = _clean(row.get("category_key"))
        if not key or key in seen_mapping:
            continue
        seen_mapping.add(key)
        add(source_id_for("mapping", idx), "mapping",
            f"{key} relevance={row.get('relevance')} {row.get('reason') or ''}",
            "category_map.jsonl", category_key=key)

    linked = False
    if detail:
        upstream = detail.get("event") if isinstance(detail.get("event"), dict) else {}
        linked = bool(upstream) and _detail_matches(event, upstream)
        schema_parts = []
        for item in (upstream.get("schema") or [])[:6]:
            if isinstance(item, dict) and (item.get("topic") or item.get("answer")):
                schema_parts.append(f"{_clean(item.get('topic'))}：{_clean(item.get('answer'))}")
        detail_body = " ".join(
            [_clean(upstream.get(k)) for k in ("title", "event", "summary") if _clean(upstream.get(k))]
            + schema_parts
        )
        add("detail-event", "detail_event", detail_body,
            "hotspot_detail.event", trusted=linked, linked=linked)
        flat_articles: list[ tuple[dict, bool] ] = []
        for entry in (detail.get("related_articles") or []):
            if not isinstance(entry, dict):
                continue
            nested = entry.get("related_articles")
            if isinstance(nested, list):
                entry_linked = linked or (
                    bool(_clean(entry.get("event_id")))
                    and _clean(entry.get("event_id")) == _clean(event.get("event_id"))
                )
                for sub in nested:
                    if isinstance(sub, dict):
                        flat_articles.append((sub, entry_linked))
            else:
                flat_articles.append((entry, linked))
        for idx, (article, art_linked) in enumerate(flat_articles[:5], 1):
            body = " ".join(
                _clean(article.get(k))
                for k in ("title", "summary", "content", "source", "publish_time", "pub_time")
                if _clean(article.get(k))
            )
            add(source_id_for("article", idx), "article", body,
                f"hotspot_detail.related_articles[{idx}]", trusted=art_linked, linked=art_linked)
    for idx, comment in enumerate(comments or [], 1):
        body = _clean(comment.get("content") or comment.get("text") or comment.get("comment"))
        add(source_id_for("comment", idx), "comment", body,
            f"hotspot_comments[{idx}]", trusted=False, linked=False)
    return sources


def _detail_matches(event: dict, upstream: dict) -> bool:
    """深读返回必须能确认是同一事件，否则只当弱参考。"""
    if _clean(upstream.get("event_id")) and _clean(upstream.get("event_id")) == _clean(event.get("event_id")):
        return True

    def tokens(text: Any) -> set[str]:
        return {t for t in re.split(r"[\s，。、,;；:：!！?？\"'（）()\[\]【】]+", _clean(text)) if len(t) >= 2}

    left = tokens(event.get("title")) | tokens(event.get("summary"))
    right = tokens(upstream.get("title") or upstream.get("event")) | tokens(upstream.get("summary"))
    if not left or not right:
        return False
    return len(left & right) >= max(2, int(len(left) * 0.3))


# --------------------------------------------------------------------- 引用校验
class _Refs:
    def __init__(self, sources: list[dict], items: dict[str, str]) -> None:
        self.sources = {s["source_id"]: s for s in sources if s.get("source_id")}
        self.items = items

    def check(self, value: Any, field: str, errors: list[dict], *, trusted_only: bool = False,
              allow_items: bool = True) -> list[str]:
        refs = _text_list(value, field, 40, 12, errors)
        out: list[str] = []
        for ref in refs:
            if ref.startswith(_EVIDENCE_PREFIX):
                if not allow_items:
                    errors.append({"field": field, "reason": "item_ref_not_allowed", "ref": ref})
                    continue
                if ref not in self.items:
                    errors.append({"field": field, "reason": "unknown_item_ref", "ref": ref})
                    continue
            else:
                source = self.sources.get(ref)
                if source is None:
                    errors.append({"field": field, "reason": "unknown_source_ref", "ref": ref})
                    continue
                if trusted_only and not source.get("trusted"):
                    errors.append({"field": field, "reason": "untrusted_source_ref", "ref": ref})
                    continue
            out.append(ref)
        if not out:
            errors.append({"field": field, "reason": "no_valid_ref"})
        return out


def _literal_grounded(anchor: str, texts: list[str]) -> bool:
    probe = anchor.strip("「」“”\"' ")
    if not probe:
        return False
    return any(probe in text for text in texts)


# --------------------------------------------------------------------- 基础层校验
def validate_base(payload: dict, material: dict) -> dict:
    """校验身份、证据与类目迁移；任何基础错误都不允许落盘。"""
    errors: list[dict] = []
    sources = material.get("sources") or []
    source_ids = {s["source_id"] for s in sources if s.get("source_id")}
    event = material.get("event") or {}
    event_id = _clean(payload.get("event_id"))
    if event_id != _clean(material.get("event_id")):
        errors.append({"field": "event_id", "reason": "material_mismatch",
                       "expected": material.get("event_id"), "got": event_id})
    for key in ("date", "template_id", "category_key"):
        if _clean(payload.get(key)) and _clean(payload.get(key)) != _clean(material.get(key)):
            errors.append({"field": key, "reason": "material_mismatch",
                           "expected": material.get(key), "got": payload.get(key)})
    if _clean(payload.get("material_id")) != _clean(material.get("material_id")):
        errors.append({"field": "material_id", "reason": "material_mismatch",
                       "expected": material.get("material_id")})

    # 事实
    facts: list[dict] = []
    raw_facts = payload.get("facts")
    if raw_facts is None:
        raw_facts = []
    if not isinstance(raw_facts, list):
        errors.append({"field": "facts", "reason": "not_a_list"})
        raw_facts = []
    for idx, row in enumerate(raw_facts[:24], 1):
        if not isinstance(row, dict):
            errors.append({"field": f"facts[{idx}]", "reason": "not_an_object"})
            continue
        local: list[dict] = []
        item = {
            "id": _clean(row.get("id")) or f"fact:{idx}",
            "text": _text(row.get("text"), f"facts[{idx}].text", 160, local),
            "support": _clean(row.get("support")) or "supported",
        }
        if item["support"] not in ("supported", "partial", "unsupported"):
            local.append({"field": f"facts[{idx}].support", "reason": "bad_enum"})
        if item["support"] == "unsupported":
            local.append({"field": f"facts[{idx}].support", "reason": "unsupported_evidence"})
        item["evidence_refs"] = _Refs(sources, {}).check(
            row.get("evidence_refs"), f"facts[{idx}].evidence_refs", local, trusted_only=True,
            allow_items=False)
        if not item["text"]:
            local.append({"field": f"facts[{idx}].text", "reason": "empty"})
        if local:
            errors.extend(local)
        else:
            facts.append(item)
    facts = facts[:16]

    items_index = {f["id"]: "fact" for f in facts}
    # 机制与符号只能引用可信来源或已成立的事实
    mechanisms: list[dict] = []
    for idx, row in enumerate(payload.get("mechanisms") or [], 1):
        if not isinstance(row, dict):
            errors.append({"field": f"mechanisms[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        kind = _clean(row.get("kind"))
        if kind not in MECHANISMS:
            local.append({"field": f"mechanisms[{idx}].kind", "reason": "bad_enum", "got": kind})
        uncertainty = _clean(row.get("uncertainty")) or "medium"
        if uncertainty not in IMPACT:
            local.append({"field": f"mechanisms[{idx}].uncertainty", "reason": "bad_enum"})
        item = {
            "id": _clean(row.get("id")) or f"mechanism:{idx}",
            "text": _text(row.get("text"), f"mechanisms[{idx}].text", 160, local),
            "kind": kind,
            "uncertainty": uncertainty,
        }
        item["basis_refs"] = _Refs(sources, items_index).check(
            row.get("basis_refs"), f"mechanisms[{idx}].basis_refs", local)
        communication, communication_errors = validate_communication(
            row.get("communication"), kind, item["basis_refs"], sources,
            f"mechanisms[{idx}].communication")
        local.extend(communication_errors)
        if communication:
            item["communication"] = communication
            if communication["evidence_status"] == "unsupported":
                item["uncertainty"] = "high"
        if local:
            errors.extend(local)
        else:
            mechanisms.append(item)
    mechanisms = mechanisms[:8]

    symbols: list[dict] = []
    for idx, row in enumerate(payload.get("symbols") or [], 1):
        if not isinstance(row, dict):
            errors.append({"field": f"symbols[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        item = {
            "id": _clean(row.get("id")) or f"symbol:{idx}",
            "text": _text(row.get("text"), f"symbols[{idx}].text", 40, local),
            "meaning": _text(row.get("meaning"), f"symbols[{idx}].meaning", 80, local, allow_empty=True),
            "transferable_to": _text_list(row.get("transferable_to"),
                                          f"symbols[{idx}].transferable_to", 12, 4, local),
            "uncertainty": _clean(row.get("uncertainty")) or "medium",
        }
        if item["uncertainty"] not in IMPACT:
            local.append({"field": f"symbols[{idx}].uncertainty", "reason": "bad_enum"})
        item["basis_refs"] = _Refs(sources, items_index).check(
            row.get("basis_refs"), f"symbols[{idx}].basis_refs", local)
        if local:
            errors.extend(local)
        else:
            symbols.append(item)
            items_index[item["id"]] = "symbol"

    visuals: list[dict] = []
    observed_allowed = bool((material.get("capabilities") or {}).get("visual_observation"))
    for idx, row in enumerate(payload.get("visual_elements") or [], 1):
        if not isinstance(row, dict):
            errors.append({"field": f"visual_elements[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        kind = _clean(row.get("kind")) or "text_described"
        if kind not in VISUAL_KINDS:
            local.append({"field": f"visual_elements[{idx}].kind", "reason": "bad_enum", "got": kind})
        if kind == "observed" and not observed_allowed:
            local.append({"field": f"visual_elements[{idx}].kind",
                          "reason": "no_visual_observation_capability"})
        item = {
            "id": _clean(row.get("id")) or f"visual:{idx}",
            "text": _text(row.get("text"), f"visual_elements[{idx}].text", 40, local),
            "kind": kind,
            "usable_for": _text_list(row.get("usable_for"), f"visual_elements[{idx}].usable_for",
                                     12, 4, local),
            "risk": _text(row.get("risk"), f"visual_elements[{idx}].risk", 60, local, allow_empty=True),
        }
        item["basis_refs"] = (_Refs(sources, items_index).check(
            row.get("basis_refs"), f"visual_elements[{idx}].basis_refs", local)
            if kind != "proposed" else [])
        if local:
            errors.extend(local)
        else:
            visuals.append(item)
            items_index[item["id"]] = "visual"
    items_index.update({f["id"]: "fact" for f in facts})

    uncertainties = []
    for idx, row in enumerate(payload.get("uncertainties") or [], 1):
        if isinstance(row, str):
            row = {"text": row}
        if not isinstance(row, dict):
            errors.append({"field": f"uncertainties[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        impact = _clean(row.get("impact")) or "medium"
        if impact not in IMPACT:
            local.append({"field": f"uncertainties[{idx}].impact", "reason": "bad_enum"})
        item = {"id": _clean(row.get("id")) or f"uncertainty:{idx}",
                "text": _text(row.get("text"), f"uncertainties[{idx}].text", 120, local,
                              check_claims=False),
                "impact": impact, "resolved": bool(row.get("resolved"))}
        if local:
            errors.extend(local)
        else:
            uncertainties.append(item)
    if len(uncertainties) > 8:
        uncertainties = uncertainties[:8]

    gaps = []
    for idx, row in enumerate(payload.get("evidence_gaps") or [], 1):
        if isinstance(row, str):
            row = {"text": row}
        if not isinstance(row, dict):
            errors.append({"field": f"evidence_gaps[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        depth = _clean(row.get("suggested_depth")) or "none"
        if depth not in DEPTH_MODES:
            local.append({"field": f"evidence_gaps[{idx}].suggested_depth", "reason": "bad_enum"})
        item = {"id": _clean(row.get("id")) or f"gap:{idx}",
                "text": _text(row.get("text"), f"evidence_gaps[{idx}].text", 120, local,
                              check_claims=False),
                "would_change": bool(row.get("would_change")),
                "suggested_depth": depth,
                "est_quota": max(0, min(int(row.get("est_quota") or 0), 3))}
        if local:
            errors.extend(local)
        else:
            gaps.append(item)
    if len(gaps) > 6:
        gaps = gaps[:6]

    # 类目迁移：只允许材料里已映射的类目，relevance 不采信模型自报
    mapped = {_clean(m.get("category_key")): m for m in (material.get("mappings") or [])}
    plays: list[dict] = []
    seen_play: set[str] = set()
    for idx, row in enumerate(payload.get("category_plays") or [], 1):
        if not isinstance(row, dict):
            errors.append({"field": f"category_plays[{idx}]", "reason": "not_an_object"})
            continue
        local = []
        key = _clean(row.get("category_key"))
        mapping = mapped.get(key)
        if mapping is None:
            local.append({"field": f"category_plays[{idx}].category_key",
                          "reason": "category_not_mapped", "got": key})
        if key in seen_play:
            local.append({"field": f"category_plays[{idx}].category_key", "reason": "duplicate"})
        naturalness = _clean(row.get("naturalness")) or "medium"
        if naturalness not in NATURALNESS:
            local.append({"field": f"category_plays[{idx}].naturalness", "reason": "bad_enum"})
        role_kind = _clean(row.get("product_role_kind")) or "other"
        if role_kind not in PRODUCT_ROLES:
            local.append({"field": f"category_plays[{idx}].product_role_kind", "reason": "bad_enum"})
        item = {
            "category_key": key,
            "relevance": float((mapping or {}).get("relevance") or 0),
            "transfer_chain": _text_list(row.get("transfer_chain"),
                                         f"category_plays[{idx}].transfer_chain", 40, 5, local, minimum=2),
            "product_role": _text(row.get("product_role"), f"category_plays[{idx}].product_role", 40, local),
            "product_role_kind": role_kind,
            "naturalness": naturalness,
            "mapping_review_required": bool(row.get("mapping_review_required")) or naturalness == "low",
            "notes": _text(row.get("notes"), f"category_plays[{idx}].notes", 120, local, allow_empty=True),
            "evidence_refs": _Refs(sources, items_index).check(
                row.get("evidence_refs"), f"category_plays[{idx}].evidence_refs", local),
        }
        if local:
            errors.extend(local)
        else:
            plays.append(item)
            seen_play.add(key)

    if not plays and payload.get("briefs"):
        errors.append({"field": "category_plays", "reason": "required_when_briefs"})
    if not facts and payload.get("briefs"):
        errors.append({"field": "facts", "reason": "required_when_briefs"})

    # 时效阶段：单次快照默认 unknown，不允许凭热度宣称已爆发
    raw_stage = payload.get("time_stage") if isinstance(payload.get("time_stage"), dict) else {}
    stage = _clean(raw_stage.get("stage")) or "unknown"
    if stage not in ("emerging", "spreading", "settling", "unknown"):
        errors.append({"field": "time_stage.stage", "reason": "bad_enum", "got": stage})
        stage = "unknown"
    stage_refs = []
    if raw_stage.get("basis_refs"):
        stage_refs = _Refs(sources, items_index).check(
            raw_stage.get("basis_refs"), "time_stage.basis_refs", errors)
    elif stage != "unknown":
        errors.append({"field": "time_stage.basis_refs", "reason": "required_for_stage"})
    time_stage = {"stage": stage, "basis_refs": stage_refs,
                  "note": _text(raw_stage.get("note"), "time_stage.note", 80, errors,
                                allow_empty=True)}

    return {
        "errors": errors,
        "facts": facts, "mechanisms": mechanisms, "symbols": symbols,
        "visual_elements": visuals, "uncertainties": uncertainties, "evidence_gaps": gaps,
        "time_stage": time_stage,
        "category_plays": plays,
        "items_index": items_index,
        "sources": sources,
        "source_ids": source_ids,
        "event_texts": [
            _clean(event.get("title")), _clean(event.get("summary")),
            *[_clean(s.get("text")) for s in sources if s.get("kind") != "comment"],
        ],
    }


# --------------------------------------------------------------------- 方案校验
def _structure_requirements(value: Any, field: str, errors: list[dict]) -> dict:
    raw = value if isinstance(value, dict) else {}
    mode = _clean(raw.get("mode")) or "any"
    if mode not in MODES:
        errors.append({"field": f"{field}.mode", "reason": "bad_enum", "got": mode})
        mode = "any"
    subject = _clean(raw.get("subject")) or "unknown"
    if subject not in SUBJECTS:
        errors.append({"field": f"{field}.subject", "reason": "bad_enum", "got": subject})
        subject = "unknown"
    density = _clean(raw.get("text_density")) or "unknown"
    if density not in TEXT_DENSITY:
        errors.append({"field": f"{field}.text_density", "reason": "bad_enum", "got": density})
        density = "unknown"
    order = raw.get("narrative_order") or []
    if not isinstance(order, list):
        errors.append({"field": f"{field}.narrative_order", "reason": "not_a_list"})
        order = []
    order = [_clean(x) for x in order if _clean(x)]
    bad = [x for x in order if x not in ROLES]
    if bad:
        errors.append({"field": f"{field}.narrative_order", "reason": "bad_enum", "got": bad})
    scenarios = raw.get("distinct_scenes")
    scenarios = None if scenarios in (None, "") else max(0, min(int(scenarios), 9))
    return {
        "mode": mode,
        "distinct_scenes": scenarios,
        "before_after": None if raw.get("before_after") is None else bool(raw.get("before_after")),
        "subject": subject,
        "text_density": density,
        "product_closeup": None if raw.get("product_closeup") is None else bool(raw.get("product_closeup")),
        "narrative_order": [x for x in order if x in ROLES][:9],
    }


def validate_brief(row: dict, index: int, base: dict, material: dict) -> dict:
    """单条方案校验；返回归一化结果与自身 errors/warnings。"""
    field = f"briefs[{index}]"
    errors: list[dict] = []
    warnings: list[dict] = []
    brief_id = _clean(row.get("brief_id")) or chr(64 + index)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,12}", brief_id):
        errors.append({"field": f"{field}.brief_id", "reason": "bad_id", "got": brief_id})
    category_key = _clean(row.get("category_key")) or material.get("category_key") or ""
    play = next((p for p in base["category_plays"] if p["category_key"] == category_key), None)
    if play is None:
        errors.append({"field": f"{field}.category_key", "reason": "no_category_play",
                       "got": category_key})

    mapped_intent = material.get("commercial_intent")
    has_mapped_intent = isinstance(mapped_intent, dict) and any(mapped_intent.values())
    intent = intent_block(mapped_intent if has_mapped_intent else
                          (row.get("intent") if isinstance(row.get("intent"), dict) else row),
                          errors, prefix=f"{field}.intent")
    angle = _text(row.get("angle"), f"{field}.angle", 120, errors)
    why_now = _text(row.get("why_now"), f"{field}.why_now", 120, errors, allow_empty=True)
    hooks = _text_list(row.get("hook") or row.get("hooks"), f"{field}.hook", 60, 3, errors)
    anchors = _text_list(row.get("hotspot_anchors"), f"{field}.hotspot_anchors", 20, 5, errors,
                         minimum=1, check_claims=False)
    avoid = _text_list(row.get("avoid"), f"{field}.avoid", 30, 6, errors, check_claims=False)
    colors = _text_list(row.get("colors"), f"{field}.colors", 12, 4, errors, check_claims=False)
    fallbacks = _text_list(row.get("fallback_options"), f"{field}.fallback_options", 60, 3, errors,
                           check_claims=False)
    roles = _text_list(row.get("narrative_roles"), f"{field}.narrative_roles", 20, 9, errors,
                       check_claims=False)
    bad_roles = [r for r in roles if r not in ROLES]
    if bad_roles:
        errors.append({"field": f"{field}.narrative_roles", "reason": "bad_enum", "got": bad_roles})
        roles = [r for r in roles if r in ROLES]
    role_kind = _clean(row.get("product_role_kind")) or (play or {}).get("product_role_kind") or "other"
    if role_kind not in PRODUCT_ROLES:
        errors.append({"field": f"{field}.product_role_kind", "reason": "bad_enum"})
        role_kind = "other"
    product_role = _text(row.get("product_role") or (play or {}).get("product_role"),
                         f"{field}.product_role", 40, errors)
    context = str(material.get("product_context") or "")
    claim_hits = sorted({
        m.group(0)
        for text in (angle, why_now, product_role, *hooks)
        for m in PRODUCT_CLAIM_RE.finditer(text or "")
    })
    missing_claims = [c for c in claim_hits if c not in context]
    if missing_claims:
        warnings.append({"field": f"{field}.claims", "reason": "unverified_product_claim",
                         "value": "、".join(missing_claims)})
    chain = _text_list(row.get("transfer_chain") or (play or {}).get("transfer_chain"),
                       f"{field}.transfer_chain", 40, 5, errors, minimum=2)
    refs = _Refs(base["sources"], base["items_index"]).check(
        row.get("evidence_refs") or (play or {}).get("evidence_refs"),
        f"{field}.evidence_refs", errors)
    structure = _structure_requirements(row.get("structure_requirements"),
                                        f"{field}.structure_requirements", errors)

    assets = []
    for idx, item in enumerate(row.get("asset_requirements") or [], 1):
        if isinstance(item, str):
            item = {"kind": "photo", "text": item}
        if not isinstance(item, dict):
            errors.append({"field": f"{field}.asset_requirements[{idx}]", "reason": "not_an_object"})
            continue
        kind = _clean(item.get("kind")) or "photo"
        if kind not in ("photo", "library", "generated", "text"):
            errors.append({"field": f"{field}.asset_requirements[{idx}].kind", "reason": "bad_enum"})
            kind = "photo"
        assets.append({"kind": kind,
                       "text": _text(item.get("text"), f"{field}.asset_requirements[{idx}].text",
                                     60, errors),
                       "must": bool(item.get("must"))})

    # 必保锚点必须可回溯：硬性要求有效引用；字面命中只做告警
    anchor_refs = []
    for idx, anchor in enumerate(anchors, 1):
        if not _literal_grounded(anchor, base["event_texts"]):
            warnings.append({"field": f"{field}.hotspot_anchors[{idx}]",
                             "reason": "anchor_not_literal", "value": anchor})
    for ref in refs:
        anchor_refs.append(ref)
    if not anchors and roles:
        errors.append({"field": f"{field}.hotspot_anchors", "reason": "required_for_narrative"})
    if avoid and set(anchors) & set(avoid):
        errors.append({"field": f"{field}.avoid", "reason": "conflict_with_anchor",
                       "got": sorted(set(anchors) & set(avoid))})
    if len(json.dumps(row, ensure_ascii=False)) > MAX_BRIEF_CHARS:
        errors.append({"field": field, "reason": "too_large", "limit": MAX_BRIEF_CHARS})

    status = "executable"
    if not anchors or len(roles) < 2 or not hooks:
        status = "not_executable"
    elif warnings or (play or {}).get("mapping_review_required") or not angle:
        status = "needs_review"
    if not angle:
        status = "not_executable"
    if len([v for v in intent.values() if v]) < 3:
        warnings.append({"field": f"{field}.intent", "reason": "sparse_intent"})
        if status == "executable":
            status = "needs_review"

    return {
        "brief_id": brief_id,
        "category_key": category_key,
        "angle": angle,
        "why_now": why_now,
        "intent": intent,
        "intent_source": material.get("intent_source") or "legacy",
        "hook": hooks,
        "hotspot_anchors": anchors,
        "avoid": avoid,
        "colors": colors,
        "narrative_roles": roles,
        "transfer_chain": chain,
        "product_role": product_role,
        "product_role_kind": role_kind,
        "structure_requirements": structure,
        "asset_requirements": assets,
        "fallback_options": fallbacks,
        "evidence_refs": refs,
        "risk_notes": _text_list(row.get("risk_notes") or avoid, f"{field}.risk_notes", 60, 6,
                                 errors, check_claims=False),
        "status": status,
        "errors": errors,
        "warnings": warnings,
    }


def _diverse(briefs: list[dict]) -> list[str]:
    """角度或商品角色重复视为措辞变体，而不是差异化方案。"""
    dup: list[str] = []
    for i in range(len(briefs)):
        for j in range(i + 1, len(briefs)):
            left, right = briefs[i], briefs[j]
            same_angle = left["angle"] and left["angle"] == right["angle"]
            same_role = (left["product_role_kind"] == right["product_role_kind"]
                         and left["transfer_chain"] == right["transfer_chain"])
            if same_angle or same_role:
                dup.append(right["brief_id"])
    return sorted(set(dup))


# --------------------------------------------------------------------- 上下文投影
def _segment(text: str, budget: int) -> str:
    return text if len(text) <= budget else text[: max(0, budget - 1)] + "…"


def build_creative_context(record: dict, brief: dict | None = None,
                           limit: int = MAX_CONTEXT_CHARS) -> str:
    """按「锚点 → 借势链 → 商品角色 → 禁止 → 钩子 → 人群场景」预算拼装。

    超出上限时丢弃低优先级整段，而不是从尾部直接截断（避免把禁止项、钩子截掉）。
    """
    brief = brief or selected_brief(record)
    tail = "热点仅作创意上下文，非效果证据（exploratory）"
    if not brief:
        return ("暂无可用方案；" + tail)[:limit]
    mapped = record.get("commercial_intent")
    intent = (mapped if isinstance(mapped, dict) and any(mapped.values())
              else brief.get("intent") or {})
    segments = [
        ("热点锚点", "、".join((brief.get("hotspot_anchors") or [])[:4]), 96),
        ("借势链", " → ".join((brief.get("transfer_chain") or [])[:4]), 110),
        ("商品角色", brief.get("product_role") or "", 64),
        ("禁止", "、".join((brief.get("avoid") or [])[:4]), 76),
        ("钩子", "／".join((brief.get("hook") or [])[:2]), 104),
        ("人群场景", "、".join((intent.get("目标人群") or [])[:2] + (intent.get("场景") or [])[:2]), 64),
    ]
    parts: list[str] = []
    used = len(tail) + 1
    for label, text, budget in segments:
        if not text:
            continue
        piece = f"{label}：{_segment(text, budget)}"
        if used + len(piece) + 1 > limit:
            continue
        parts.append(piece)
        used += len(piece) + 1
    text = "；".join(parts + [tail])
    return text[:limit]


def selected_brief(record: dict) -> dict | None:
    briefs = record.get("briefs") or []
    if not briefs:
        return None
    wanted = record.get("selected_brief_id")
    for brief in briefs:
        if brief.get("brief_id") == wanted:
            return brief
    return briefs[0]


def build_forge_brief(record: dict, brief: dict | None = None) -> dict:
    """铸造只消费这一份结构化契约；散文上下文仅作兼容摘要。"""
    brief = brief or selected_brief(record)
    if not brief:
        return {}
    evidence = []
    wanted = set(brief.get("evidence_refs") or [])
    for item in (record.get("facts") or []):
        if item.get("id") in wanted:
            evidence.append({"id": item["id"], "text": item["text"],
                             "source_refs": item.get("evidence_refs") or []})
    for key in ("symbols", "visual_elements"):
        for item in (record.get(key) or []):
            if item.get("id") in wanted:
                evidence.append({"id": item["id"], "text": item["text"],
                                 "source_refs": item.get("basis_refs") or []})
    return {
        "brief_id": brief.get("brief_id"),
        "status": brief.get("status"),
        "warnings": brief.get("warnings") or [],
        "event_id": record.get("event_id"),
        "category_key": brief.get("category_key"),
        "template_id": record.get("template_id"),
        "angle": brief.get("angle"),
        "why_now": brief.get("why_now"),
        "transfer_chain": brief.get("transfer_chain"),
        "product_role": {"text": brief.get("product_role"), "kind": brief.get("product_role_kind")},
        "must_include": brief.get("hotspot_anchors"),
        "hotspot_anchors": brief.get("hotspot_anchors"),
        "avoid": brief.get("avoid"),
        "colors": brief.get("colors"),
        "narrative_roles": brief.get("narrative_roles"),
        "structure_requirements": brief.get("structure_requirements"),
        "asset_requirements": brief.get("asset_requirements"),
        "fallback_options": brief.get("fallback_options"),
        "evidence": evidence[:10],
        "source": {
            "material_id": record.get("material_id"),
            "insight_revision": record.get("revision"),
            "brief_id": brief.get("brief_id"),
            "status": brief.get("status"),
        },
    }


def build_analysis_radar(base: dict, material: dict) -> dict:
    """生成热点分析雷达：只读当前 insight 记录，不依赖 brief/方案。"""
    def ratio(value: float) -> int:
        return max(0, min(100, int(round(value * 100))))

    facts = base.get("facts") or []
    mechanisms = base.get("mechanisms") or []
    symbols = base.get("symbols") or []
    sources = [s for s in (base.get("sources") or []) if s.get("trusted")]
    gaps = base.get("evidence_gaps") or []
    stage = (base.get("time_stage") or {}).get("stage") or "unknown"
    category_key = str(material.get("category_key") or "")
    relevance = 0.0
    for row in material.get("mappings") or []:
        if str(row.get("category_key") or "") == category_key:
            relevance = max(relevance, float(row.get("relevance") or 0))

    uncertainty_high = sum(1 for m in mechanisms if m.get("uncertainty") == "high")
    fact_score = ratio(min(1.0, len(facts) / 6))
    mechanism_score = ratio(min(1.0, len(mechanisms) / 4) * (1 - 0.15 * uncertainty_high))
    symbol_score = ratio(min(1.0, len(symbols) / 4))
    evidence_score = ratio(min(1.0, len(sources) / 5) * (1 - min(len(gaps), 4) * 0.1))
    time_note = (base.get("time_stage") or {}).get("note") or ""
    stage_label = {"emerging": "刚起量", "spreading": "扩散中",
                   "settling": "沉淀期", "unknown": "未判断"}.get(stage, stage)
    if stage == "unknown":
        time_score = 20
    elif "仅一日" in time_note or "方向待观察" in time_note:
        time_score = 45
    else:
        time_score = 90
    category_score = ratio(relevance)

    axes = [
        {"key": "facts", "label": "事实密度", "value": fact_score,
         "detail": f"{len(facts)} 条事实"},
        {"key": "mechanisms", "label": "机制清晰度", "value": mechanism_score,
         "detail": f"{len(mechanisms)} 条机制，{uncertainty_high} 条高不确定"},
        {"key": "symbols", "label": "符号可迁移性", "value": symbol_score,
         "detail": f"{len(symbols)} 个符号"},
        {"key": "evidence", "label": "证据完整度", "value": evidence_score,
         "detail": f"{len(sources)} 个可信来源，{len(gaps)} 个缺口"},
        {"key": "time", "label": "时效确定性", "value": time_score,
         "detail": "单次快照未判断阶段" if stage == "unknown" else f"阶段 {stage_label}"},
        {"key": "category_fit", "label": "类目适配度", "value": category_score,
         "detail": f"最高 relevance {relevance:.2f}"},
    ]
    return {
        "version": "hotspot-radar-v1",
        "axes": axes,
        "note": "按当前 insight 记录计算；描述分析完整度，不代表投放效果。",
    }


def project_brief(record: dict) -> dict:
    """把当前选中方案投影成页面/铸造消费的扁平字段。"""
    brief = selected_brief(record) or {}
    mapped = record.get("commercial_intent")
    intent = (mapped if isinstance(mapped, dict) and any(mapped.values())
              else brief.get("intent") or {dim: [] for dim in DIMS})
    return {
        "angle": brief.get("angle") or "",
        "why_now": brief.get("why_now") or "",
        **{dim: intent.get(dim) or [] for dim in DIMS},
        "copy_directions": brief.get("hook") or [],
        "visual": {
            "symbols": (brief.get("hotspot_anchors") or [])[:6],
            "colors": (brief.get("colors") or [])[:6],
            "scenes": (intent.get("场景") or [])[:6],
        },
        "risk_notes": (brief.get("risk_notes") or brief.get("avoid") or [])[:6],
        "confidence": "exploratory",
    }


# --------------------------------------------------------------------- 记录组装
def assemble_record(payload: dict, material: dict, base: dict, briefs: list[dict],
                    revision: int) -> dict:
    dup = _diverse(briefs)
    for brief in briefs:
        if brief["brief_id"] in dup and brief["status"] == "executable":
            brief["status"] = "needs_review"
            brief["warnings"].append({"field": f"briefs[{brief['brief_id']}].angle",
                                      "reason": "duplicate_angle"})
    briefs = [b for b in briefs if b["status"] != "not_executable"]
    selected_id = _clean(payload.get("selected_brief_id"))
    if selected_id and not any(b["brief_id"] == selected_id for b in briefs):
        fallback = next((b for b in briefs if b["status"] == "executable"), briefs[0] if briefs else None)
        selected_id = fallback["brief_id"] if fallback else ""
    if not selected_id and briefs:
        executable = [b for b in briefs if b["status"] == "executable"]
        selected_id = (executable or briefs)[0]["brief_id"]

    if not base["facts"]:
        status = "insufficient_evidence"
    elif not briefs:
        status = "analyzed" if base["category_plays"] else "insufficient_evidence"
    elif not any(b["status"] == "executable" for b in briefs):
        status = "needs_review"
    elif any(b["status"] != "executable" for b in briefs):
        status = "partial"
    else:
        status = "ready"

    checks = [
        {"name": "身份与材料一致", "passed": True, "detail": "event/date/template/material 均已核验"},
        {"name": "事实有可信来源", "passed": bool(base["facts"]),
         "detail": f"{len(base['facts'])} 条事实"},
        {"name": "类目来自映射", "passed": all(p["category_key"] in
                                          {m.get("category_key") for m in material.get("mappings") or []}
                                          for p in base["category_plays"]),
         "detail": "不重写 map 的相关度"},
        {"name": "方案差异", "passed": not dup,
         "detail": "角度或商品角色重复：" + "、".join(dup) if dup else "无重复"},
        {"name": "必保锚点可回溯", "passed": all(
            not any(w.get("reason") == "anchor_not_literal" for w in b["warnings"]) for b in briefs),
         "detail": "字面未命中的锚点会标为需复核" if any(
             any(w.get("reason") == "anchor_not_literal" for w in b["warnings"]) for b in briefs)
         else "锚点均可在事件文本中字面回溯"},
        {"name": "未做效果承诺", "passed": not any(
            e.get("reason") == "banned_claim" for b in briefs for e in b["errors"]),
         "detail": "禁止会爆/保证/CTR 等表述"},
    ]

    record = {
        "schema_version": SCHEMA_V2,
        "event_id": material["event_id"],
        "date": material["date"],
        "template_id": int(material["template_id"]),
        "category_key": material["category_key"],
        "material_id": material["material_id"],
        "revision": int(revision),
        "status": status,
        "sources": base["sources"],
        "facts": base["facts"],
        "mechanisms": base["mechanisms"],
        "symbols": base["symbols"],
        "visual_elements": base["visual_elements"],
        "uncertainties": base["uncertainties"],
        "evidence_gaps": base["evidence_gaps"],
        "time_stage": base["time_stage"],
        "category_plays": base["category_plays"],
        "attribution": material.get("attribution") or {"status": "unavailable"},
        "attribution_links": base.get("attribution_links") or [],
        "commercial_intent": material.get("commercial_intent") or {},
        "intent_source": material.get("intent_source") or "unavailable",
        "briefs": briefs,
        "selected_brief_id": selected_id or None,
        "selection": {
            "mode": "user" if payload.get("selection_locked") else "auto",
            "locked": bool(payload.get("selection_locked")),
            "reason": _clip(_clean(payload.get("selection_reason")), 120),
            "revision": int(revision),
            "at": dt.datetime.now().isoformat(timespec="seconds"),
        },
        "checks": checks,
        "budget": material.get("budget") or {},
        "provenance": {
            "material_id": material["material_id"],
            "material_fingerprint": material.get("fingerprint"),
            "schema": SCHEMA_V2,
            "created_at": dt.datetime.now().isoformat(timespec="seconds"),
            "confidence": "exploratory",
            "effect_status": "unmeasured",
        },
        **project_brief({"briefs": briefs, "selected_brief_id": selected_id or None}),
    }
    record["analysis_radar"] = build_analysis_radar(base, material)
    record["forge_brief"] = build_forge_brief(record)
    record["creative_context"] = build_creative_context(record)
    return record


def validate_v2(payload: dict, material: dict) -> dict:
    """完整校验：基础错误直接拒绝；单条方案错误单独回收。"""
    base = validate_base(payload, material)
    if base["errors"]:
        raise DrError(E01, f"爆点解析校验失败：{base['errors'][0]['field']} "
                           f"{base['errors'][0]['reason']}", {"errors": base["errors"][:12]})
    base["attribution_links"] = resolve_links(
        {**payload, "mechanisms": base["mechanisms"]}, material)

    raw_briefs = payload.get("briefs") or []
    if not isinstance(raw_briefs, list):
        raise DrError(E01, "briefs 必须是数组", {"field": "briefs"})
    if len(raw_briefs) > MAX_BRIEFS:
        raise DrError(E01, f"最多 {MAX_BRIEFS} 个方案", {"got": len(raw_briefs)})

    valid: list[dict] = []
    rejected: list[dict] = []
    for index, row in enumerate(raw_briefs, 1):
        if not isinstance(row, dict):
            rejected.append({"index": index, "errors": [{"reason": "not_an_object"}]})
            continue
        brief = validate_brief(row, index, base, material)
        if brief["errors"]:
            rejected.append({"index": index, "brief_id": brief["brief_id"],
                             "errors": brief["errors"][:10]})
            continue
        valid.append(brief)
    if raw_briefs and not valid:
        raise DrError(E01, "所有方案都未通过校验", {"rejected": rejected[:4]})

    revision = int(material.get("revision") or 1)
    return {"base": base, "briefs": valid, "rejected": rejected, "revision": revision}

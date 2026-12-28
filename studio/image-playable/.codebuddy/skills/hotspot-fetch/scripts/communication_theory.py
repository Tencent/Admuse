"""传播机制理论目录与证据分档。

理论只组织可检验的解释，不提供效果权重，也不能替代事件证据。
"""
from __future__ import annotations

from typing import Any

THEORIES: dict[str, dict[str, Any]] = {
    "orienting_response": {
        "label": "定向反应",
        "kinds": ("attention_trigger", "contrast"),
        "requires_comments": False,
        "allow": "由异常、突发或显著变化解释注意捕获",
        "forbid": "不得由注意力直接推出转发或投放效果",
    },
    "information_gap": {
        "label": "信息缺口",
        "kinds": ("attention_trigger", "contrast"),
        "requires_comments": False,
        "allow": "由悬念、未知结果或反差解释继续了解的动机",
        "forbid": "没有明确缺口时不得强行标注",
    },
    "emotional_contagion": {
        "label": "情绪传染",
        "kinds": ("emotion", "discussion_motive"),
        "requires_comments": False,
        "allow": "解释情绪表达如何形成共鸣或反应",
        "forbid": "没有评论时不得声称网友普遍具有某情绪",
    },
    "social_currency": {
        "label": "社交货币与自我呈现",
        "kinds": ("discussion_motive", "utility"),
        "requires_comments": True,
        "allow": "解释分享可能承担的身份、态度或关系表达",
        "forbid": "没有评论或转发语境时只能列为待验证假设",
    },
    "uses_and_gratifications": {
        "label": "使用与满足",
        "kinds": ("utility", "discussion_motive", "emotion"),
        "requires_comments": False,
        "allow": "解释信息、实用、娱乐或情绪价值",
        "forbid": "不得把内容价值直接写成购买意愿",
    },
    "participatory_culture": {
        "label": "参与式文化与模因复制",
        "kinds": ("remix",),
        "requires_comments": False,
        "allow": "解释可替换句式、符号或结构的模仿与二创空间",
        "forbid": "没有实际扩散数据时不得声称已经发生大量二创",
    },
    "processing_fluency": {
        "label": "加工流畅性",
        "kinds": ("aesthetic", "attention_trigger"),
        "requires_comments": False,
        "allow": "解释易识别、易理解的形式特征",
        "forbid": "没有真实视觉观察时不得描述画面细节",
    },
}


def prompt_catalog() -> list[dict[str, Any]]:
    """下发给模型的最小理论目录，避免自由发明理论名。"""
    return [
        {
            "theory_id": theory_id,
            "label": row["label"],
            "kinds": row["kinds"],
            "requires_comments_for_supported": row["requires_comments"],
            "allow": row["allow"],
            "forbid": row["forbid"],
        }
        for theory_id, row in THEORIES.items()
    ]


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


def validate_communication(raw: Any, kind: str, basis_refs: list[str],
                           sources: list[dict], field: str) -> tuple[dict | None, list[dict]]:
    """校验理论并依据实际评论引用重算证据状态。"""
    if raw in (None, "", {}):
        return None, []
    if not isinstance(raw, dict):
        return None, [{"field": field, "reason": "not_an_object"}]
    ids = []
    errors: list[dict] = []
    for value in (raw.get("theory_ids") or [])[:2]:
        theory_id = _clip(value, 60)
        if theory_id not in THEORIES:
            errors.append({"field": f"{field}.theory_ids", "reason": "unknown_theory",
                           "got": theory_id})
            continue
        if kind not in THEORIES[theory_id]["kinds"]:
            errors.append({"field": f"{field}.theory_ids", "reason": "theory_kind_mismatch",
                           "theory": theory_id, "kind": kind})
            continue
        if theory_id not in ids:
            ids.append(theory_id)
    observation = _clip(raw.get("observation"), 160)
    inference = _clip(raw.get("inference"), 160)
    if ids and not observation:
        errors.append({"field": f"{field}.observation", "reason": "required_for_theory"})
    if ids and not inference:
        errors.append({"field": f"{field}.inference", "reason": "required_for_theory"})
    if errors:
        return None, errors

    source_by_id = {str(s.get("source_id")): s for s in sources}
    has_comment_ref = any(source_by_id.get(ref, {}).get("kind") == "comment" for ref in basis_refs)
    status = "supported"
    if any(THEORIES[theory_id]["requires_comments"] for theory_id in ids) and not has_comment_ref:
        status = "partial"
    if not ids:
        return None, []
    return {
        "theory_ids": ids,
        "observation": observation,
        "inference": inference,
        "evidence_status": status,
    }, []

"""热点类目映射的纯确定性部分：分词、词面召回、六维打分、融合。

搬自 DR 的 ``tools_map._recall`` + ``map_matching`` + ``map_recall``，
去掉对 Context 的依赖，保持算法完全一致。

四个环节
--------
1. **分词**：jieba（可选）→ 正则回退；中文 2 字以上、英文数字 3 字以上。
2. **词面召回**：标题/关键词/摘要 vs 类目名/路径/样例，加权求和。
3. **六维打分**：路由得到的六维意图 vs 类目画像，按维度权重加权。
4. **融合**：LLM 给的 relevance 与六维基础分比对，分歧 ≥2 档时保留规则值并标人审。

纪律
----
- 词面重合**只用于偏差检测**，没有文本重合不否决语义借势
  （``base_score=None`` 而非 0）——0 会被当成强反证。
- 融合只允许**一档**语义上调；两档及以上分歧保留规则值，交人审。
"""
from __future__ import annotations

import re
from typing import Any

DIMS = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")

#: 六维权重：商品机会最重（能不能卖）、场景与卖点次之
DIM_WEIGHTS = {
    "商品机会": 3.0,
    "场景": 2.0,
    "卖点": 2.0,
    "目标人群": 1.0,
    "节点类型": 1.0,
    "情绪心理触发": 1.0,
}

TIERS = (0.0, 0.35, 0.5, 0.7, 0.9)

#: 这些词在类目名里高频出现，命中也不代表相关
STOP = {
    "其他", "其它", "综合", "通用", "相关", "各类", "各种", "系列", "产品",
    "商品", "用品", "行业", "服务", "类型", "分类", "类别", "品牌", "公司",
    "造型", "安排", "世界", "生活", "方式", "问题", "内容", "信息",
}

_EMPTY_VALUES = {"无明确节点", "无节点", "非节点", "无"}
_ACTION_BANNED = re.compile(r"改(?:动|变)?(?:格位|骨架|键名|字段结构)|新增字段|删除字段|改九图")

_JIEBA = None
_JIEBA_TRIED = False


def _jieba():
    global _JIEBA, _JIEBA_TRIED
    if _JIEBA_TRIED:
        return _JIEBA
    _JIEBA_TRIED = True
    try:
        import jieba  # noqa: PLC0415

        _JIEBA = jieba
    except Exception:  # noqa: BLE001 —— 未装 jieba 时用正则回退
        _JIEBA = None
    return _JIEBA


def tokens(text: Any, *, limit: int = 40) -> list[str]:
    """分词：jieba 优先，缺失时正则回退；过滤停用词与单字。"""
    raw = str(text or "").strip()
    if not raw:
        return []
    cut = _jieba()
    if cut is not None:
        try:
            words = [w.strip() for w in cut.cut(raw) if w.strip()]
        except Exception:  # noqa: BLE001
            words = []
    else:
        words = []
    if not words:
        words = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{3,}", raw)
    out: list[str] = []
    for w in words:
        if len(w) < 2 or w in STOP or w in out:
            continue
        out.append(w[:20])
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------- 词面召回
def lexical_recall(event: dict, rows: list[dict], top_k: int = 10,
                   extra_terms: list[str] | None = None) -> list[dict]:
    """在给定类目集合内做加权词面召回；只保留真有交集的类目。

    权重（与 DR ``tools_map._recall`` 一致）：
    标题 token 命中叶子 6x / 类目名 4x / 路径 2x / 样例 1.2x，
    并按 token 长度加成（≥4 字 1.4x，3 字 1.2x）。
    """
    title = tokens(event.get("title") or event.get("event"))
    kws = tokens(" ".join(str(k) for k in (event.get("keywords") or [])))
    extra = tokens(" ".join(str(t) for t in (extra_terms or [])))
    summary = tokens(event.get("summary"), limit=40)

    scored: list[tuple[float, dict]] = []
    for row in rows:
        key = str(row.get("category_key") or "")
        leaf = key.split("|")[-1]
        path = "|".join(str(row.get(k)) for k in ("l1", "l2", "l3") if row.get(k))
        hay = " ".join(str(x) for x in (row.get("sample_summaries") or [])[:3])
        hay += " " + " ".join(str(x) for x in (row.get("sample_visual_features") or [])[:8])
        score = 0.0
        for token in title:
            weight = 1.4 if len(token) >= 4 else (1.2 if len(token) == 3 else 1.0)
            if token in leaf:
                score += 6.0 * weight
            elif token in key:
                score += 4.0 * weight
            elif token in path:
                score += 2.0 * weight
            elif token in hay:
                score += 1.2 * weight
        for token in kws:
            if token in leaf:
                score += 4.0
            elif token in key:
                score += 2.5
            elif token in path:
                score += 1.2
            elif token in hay:
                score += 0.8
        for token in extra:
            if token in leaf:
                score += 4.8
            elif token in key:
                score += 3.0
            elif token in path:
                score += 1.5
            elif token in hay:
                score += 1.2
        for token in summary:
            if token in leaf:
                score += 1.6
            elif token in key:
                score += 1.0
            elif token in hay:
                score += 0.5
        if score > 0:
            scored.append((score, row))
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("category_key"))))
    return [{**row, "match_score": round(score, 3)} for score, row in scored[:top_k]]


# --------------------------------------------------------------------- 六维打分
_SYNONYM_GROUPS: tuple[set[str], ...] = (
    {"精致生活人群", "精致生活", "都市白领", "品质生活人群"},
    {"家庭用户", "家庭人群", "家庭烹饪", "居家人群", "宝妈", "主妇"},
    {"年轻人", "青年", "大学生", "学生群体", "年轻观众"},
    {"泛人群", "大众人群", "普通观众", "广大消费者"},
    {"审美愉悦", "高颜值", "视觉美感", "精致感"},
    {"实用主义", "实用", "刚需", "高性价比", "解决痛点"},
    {"利益诱惑", "省钱", "实惠", "划算", "福利补贴"},
    {"权威信任", "专业背书", "权威认证", "品质可信"},
    {"安全感", "安心", "避坑", "安全保障", "居家安心"},
    {"社交面子", "社交谈资", "聚会分享", "体面送礼", "观赛热情"},
    {"食欲诱惑", "美食诱惑", "鲜嫩多汁", "味蕾享受"},
    {"治愈向往", "放松解压", "度假休闲", "舒适治愈"},
    {"品质保证", "匠心品质", "高品质", "真材实料", "原切品质"},
    {"便捷高效", "方便快捷", "省时省力", "短时高效", "控时便捷"},
    {"价格优惠", "性价比", "特惠让利", "平价实惠"},
    {"功能强大", "多档调温", "专业性能", "强效实用"},
    {"季节时令", "降温寒潮", "秋冬换季", "气候预测"},
    {"消费促销", "大促节点", "免票福利", "促销活动"},
)


def _overlap(left: str, right: str) -> bool:
    a = re.sub(r"\s+", "", str(left or "")).lower()
    b = re.sub(r"\s+", "", str(right or "")).lower()
    if len(a) < 2 or len(b) < 2:
        return False
    if a in b or b in a:
        return True
    for group in _SYNONYM_GROUPS:
        hit_a = any(tok in a or a in tok for tok in group)
        hit_b = any(tok in b or b in tok for tok in group)
        if hit_a and hit_b:
            return True
    return False


def ref_id(dim: str, index: int) -> str:
    return f"{dim}:{index}"


def prompt_profile(profile: dict) -> dict | None:
    """给精选模型的紧凑画像；``ref`` 是后续可校验的唯一引用。"""
    if not profile or not profile.get("available"):
        return None
    dimensions: dict[str, Any] = {}
    for dim in DIMS:
        payload = (profile.get("dimensions") or {}).get(dim) or {}
        values = payload.get("values") or []
        if dim == "节点类型":
            values = [v for v in values if str(v.get("value")) not in _EMPTY_VALUES]
        dimensions[dim] = {
            "coverage": payload.get("coverage"),
            "values": [
                {"ref": ref_id(dim, idx), "value": row.get("value"), "ratio": row.get("ratio")}
                for idx, row in enumerate(values[:3])
            ],
        }
    return {"sample_n": profile.get("sample_n"),
            "n_clusters": profile.get("n_clusters"),
            "dimensions": dimensions}


def score_intent(intent: dict, profile: dict) -> dict[str, Any]:
    """六维意图 vs 类目画像的加权重合。

    ``base_score=None`` 表示「无法判断」（没有意图或画像），**不是 0**：
    0 会被 ``fuse_relevance`` 当成强反证，反而否决有画像引用的语义匹配。
    """
    compact = prompt_profile(profile)
    if compact is None:
        return {"base_score": None, "dimensions": {}, "unknown": list(DIMS)}
    numerator = denominator = 0.0
    details: dict[str, Any] = {}
    unknown: list[str] = []
    for dim in DIMS:
        wanted = [str(x) for x in (intent.get(dim) or []) if str(x or "").strip()]
        rows = ((compact.get("dimensions") or {}).get(dim) or {}).get("values") or []
        if not wanted or not rows:
            unknown.append(dim)
            details[dim] = {"status": "unknown", "score": None, "evidence": []}
            continue
        hits: list[str] = []
        score = 0.0
        for row in rows:
            if any(_overlap(want, str(row.get("value") or "")) for want in wanted):
                hits.append(row["ref"])
                score += float(row.get("ratio") or 0.0)
        score = round(min(1.0, score), 4)
        weight = DIM_WEIGHTS[dim]
        numerator += weight * score
        denominator += weight
        details[dim] = {"status": "supported" if hits else "no_text_overlap",
                        "score": score, "evidence": hits}
    base_score = round(numerator / denominator, 4) if denominator and numerator > 0 else None
    return {"base_score": base_score, "dimensions": details, "unknown": unknown}


def tier(score: float | None) -> float:
    if score is None:
        return 0.0
    if score >= 0.62:
        return 0.9
    if score >= 0.34:
        return 0.7
    if score >= 0.12:
        return 0.5
    if score > 0:
        return 0.35
    return 0.0


def fuse_relevance(llm_relevance: float, base_score: float | None) -> tuple[float, bool]:
    """LLM relevance 与规则分融合。返回 (最终分, 是否需要人审)。

    只允许一档语义上调；分歧 ≥2 档时保留规则值并标人审——
    防止模型仅凭类目名字面相似就打高分。
    """
    if base_score is None:
        return llm_relevance, False
    base = tier(base_score)
    llm = min(TIERS, key=lambda value: abs(value - llm_relevance))
    if abs(TIERS.index(llm) - TIERS.index(base)) >= 2:
        return base, True
    return llm_relevance, False


def allowed_refs(profile: dict) -> set[str]:
    compact = prompt_profile(profile) or {}
    return {row["ref"]
            for payload in (compact.get("dimensions") or {}).values()
            for row in (payload.get("values") or [])}


def validate_match(match: dict, profile: dict) -> list[str]:
    """有画像时，LLM 必须给出可审计支撑，不能只凭类目名打高分。"""
    if not profile or not profile.get("available"):
        return []
    errors: list[str] = []
    dims = [str(x) for x in (match.get("support_dims") or []) if str(x) in DIMS]
    if not dims:
        errors.append("missing_support_dims")
    refs = [str(x) for x in (match.get("profile_refs") or [])]
    if not refs:
        errors.append("missing_profile_refs")
    elif any(ref not in allowed_refs(profile) for ref in refs):
        errors.append("invalid_profile_ref")
    action = str(match.get("action") or "").strip()
    if not action:
        errors.append("missing_action")
    elif _ACTION_BANNED.search(action):
        errors.append("frozen_structure_change")
    return errors


# --------------------------------------------------------------------- 短名单
PROFILE_LIMIT = 30
UNION_LIMIT = 35
PER_L1_MAX = 8
LEXICAL_LIMIT = 10


def _num(value: Any) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _decorate(row: dict, routed: dict, profiles: dict, lexical: dict) -> dict:
    key = str(row.get("category_key") or "")
    profile = profiles.get(key) or {}
    available = bool(profile.get("available"))
    base = score_intent(routed.get("intent") or {}, profile) if available else {"base_score": None}
    lex = lexical.get(key) or {}
    base_score = base.get("base_score")
    source = ("profile" if base_score and base_score > 0
              else "lexical" if lex else "l1_quota")
    return {**row, "l1": row.get("l1") or key.split("|")[0],
            "base_score": base_score,
            "lexical_score": _num(lex.get("match_score")),
            "profile_available": available,
            "recall_source": source}


def _order(row: dict) -> tuple:
    base = row.get("base_score")
    return (1 if row.get("profile_available") else 0,
            float(base) if isinstance(base, (int, float)) else -1.0,
            _num(row.get("lexical_score")),
            int(row.get("template_count") or 0))


def shortlist(all_rows: list[dict], by_l1: dict[str, list[dict]], routed: dict,
              profiles: dict, lexical_candidates: list[dict],
              limit: int = PROFILE_LIMIT, union_limit: int = UNION_LIMIT,
              per_l1_max: int = PER_L1_MAX) -> tuple[list[dict], dict]:
    """按路由命中的 L1 展开叶子 → 按画像分/词面分排序 → 词面并集补齐。"""
    lexical = {str(row.get("category_key")): row for row in (lexical_candidates or [])}
    l1_rows = [str(x) for x in (routed.get("l1") or []) if str(x) in by_l1][:10]
    per_l1: dict[str, list[dict]] = {}
    expanded: dict[str, int] = {}
    for l1 in l1_rows:
        rows = [row for row in (by_l1.get(l1) or [])
                if row.get("is_leaf", True) and int(row.get("template_count") or 0) > 0]
        expanded[l1] = len(rows)
        decorated = [_decorate(row, routed, profiles, lexical) for row in rows]
        decorated.sort(key=_order, reverse=True)
        per_l1[l1] = decorated[: max(1, int(per_l1_max))]

    pooled = [row for rows in per_l1.values() for row in rows]
    pooled.sort(key=_order, reverse=True)
    chosen = pooled[: max(1, int(limit))]
    selected = {str(row.get("category_key")) for row in chosen}

    for row in sorted((lexical_candidates or [])[:LEXICAL_LIMIT],
                      key=lambda item: -_num(item.get("match_score"))):
        key = str(row.get("category_key") or "")
        if not key or key in selected:
            continue
        extra = _decorate(row, routed, profiles, lexical)
        extra["recall_source"] = "lexical_union"
        chosen.append(extra)
        selected.add(key)
        if len(chosen) >= int(union_limit):
            break

    for index, row in enumerate(chosen, 1):
        row["rank"] = index
    trace = {
        "route_l1": l1_rows,
        "expanded": expanded,
        "per_l1": {key: len(rows) for key, rows in per_l1.items()},
        "n_profile": sum(1 for row in chosen if row.get("recall_source") == "profile"),
        "n_lexical_union": sum(1 for row in chosen if row.get("recall_source") == "lexical_union"),
        "n_profile_unavailable": sum(1 for row in chosen if not row.get("profile_available")),
    }
    return chosen, trace

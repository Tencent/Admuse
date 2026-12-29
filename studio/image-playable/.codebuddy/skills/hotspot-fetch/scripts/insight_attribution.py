"""归因链接：把「热点机制」与「真实投放特征」对应起来。

DR 原版读的是独立归因任务产物（``attribution_report.json`` /
``feature_attribution.json`` / ``causal_inference.json``），本仓库没有那套因果
分析流水线。这里的做法是**等价替代**，而不是伪造：

DR 归因回答的问题是「这个机制在真实投放数据里有没有支撑、方向是正还是负」。
本仓库里能回答同一问题的是两份已经算好的产物：

1. ``hotspot_trend`` 的**特征榜**（``features.items``）——每个 VLM 十一维标签的
   支撑条数、组内中位 CTR、相对全样本倍数、证据等级。这就是「特征 × 表现」的
   真实观测，只是没有做因果校正。
2. ``category_profile`` 的**六维画像**——该叶子类目下高频出现的卖点 / 场景 / 人群。

因此本模块输出的链接是 ``verdict="observed_*"``（观测性），
**绝不写 ``adjusted_positive``**——那是需要因果校正才能说的结论。
这个区别必须保留，否则前端会把「相关」当成「因果」展示给用户。

纪律
----
- 没有匹配到任何特征时返回 ``verdict="unmeasured"``，不编造方向。
- 归因缺席**不阻断**解析（与 DR 一致：``resolve_links`` 拿不到证据就返回空）。
- 链接里的 ``attribution_refs`` 必须指向真实特征行，便于前端展示证据出处。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

#: 归一化时丢弃的「无信息」标签
_EMPTY = {"", "无", "无倾向", "未提及", "未知", "全部", "none", "-", "—",
          "nan", "None", "不适用", "无明确节点", "无节点", "非节点"}

#: 机制类型 → 优先级最高的 VLM 特征维度。
#: 依据：这些维度在 VLM 标注里覆盖 ≥99%，且与机制的语义直接对应。
_MECHANISM_DIMS: dict[str, tuple[str, ...]] = {
    "attention_trigger": ("视觉钩子类型", "文案钩子句式", "差异化新奇点"),
    "contrast": ("差异化新奇点", "视觉钩子类型"),
    "emotion": ("情绪心理触发", "内容形态"),
    "discussion_motive": ("情绪心理触发", "文案钩子句式", "叙事结构"),
    "utility": ("核心价值表达类型", "促销强度"),
    "aesthetic": ("视觉钩子类型", "差异化新奇点"),
    "remix": ("叙事结构", "内容形态"),
    "other": ("叙事结构", "核心价值表达类型"),
}


# --------------------------------------------------------------------- 工具
def _norm(value: Any) -> str:
    """归一化：全角转半角、去标点与空白、小写，用于宽松比对。"""
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    return re.sub(r"[\s_\-/.，。；：、,;:!?！？（）()【】\[\]“”‘’\"'`·—]+", "", text)


def _clip(value: Any, limit: int) -> str:
    return str(value or "").strip()[:limit]


# --------------------------------------------------------------------- 证据源
def load_trend_features(form: int = 2277) -> dict[str, Any]:
    """读趋势索引里的特征榜（按标签建索引，便于 O(1) 查）。

    返回 ``{"available": bool, "reason": str, "by_dim": {维度: {归一化值: 行}},
             "sample_ctr": float|None, "built_at": str}``。
    读不到时 ``available=False``，调用方据此把结论降级为 unmeasured。
    """
    import importlib.util
    from pathlib import Path
    import sys

    path = Path(__file__).resolve().parent / "hotspot_trend.py"
    name = "hotspot_trend"
    if name in sys.modules:
        mod = sys.modules[name]
    else:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]

    try:
        index = mod.load_index(int(form))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}", "by_dim": {}}
    if not index:
        return {"available": False, "reason": "趋势索引尚未构建", "by_dim": {}}

    by_dim: dict[str, dict[str, dict[str, Any]]] = {}
    for row in ((index.get("features") or {}).get("items") or []):
        key = str(row.get("key") or "")
        value = str(row.get("value") or "")
        if not key or not value:
            continue
        by_dim.setdefault(key, {})[_norm(value)] = row
    return {
        "available": bool(by_dim),
        "reason": "" if by_dim else "特征榜为空",
        "by_dim": by_dim,
        "sample_ctr": (index.get("features") or {}).get("sample_ctr"),
        "built_at": index.get("built_at"),
        "form": int(form),
    }


def load_category_profile(form: int, category_key: str) -> dict[str, Any]:
    """读叶子类目的六维画像（高频卖点/场景/人群）。"""
    import importlib.util
    from pathlib import Path
    import sys

    path = Path(__file__).resolve().parent / "category_profile.py"
    name = "category_profile"
    if name in sys.modules:
        mod = sys.modules[name]
    else:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
    try:
        row = mod.get(int(form), category_key, allow_build=False)
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
    if not row:
        return {"available": False, "reason": "该类目没有画像"}
    return {"available": True, **row}


# --------------------------------------------------------------------- 匹配
def _match_feature(names: list[str], by_dim: dict[str, dict[str, dict[str, Any]]],
                   dims: tuple[str, ...]) -> tuple[dict[str, Any] | None, str, str]:
    """在某几个维度里找与候选特征名最匹配的一行。

    先精确（归一化后相等），再退化到子串包含。返回 ``(行, 维度, 匹配方式)``。
    """
    for dim in dims:
        table = by_dim.get(dim) or {}
        for name in names:
            key = _norm(name)
            if not key or key in _EMPTY:
                continue
            if key in table:
                return table[key], dim, "exact"
        for name in names:
            key = _norm(name)
            if not key or len(key) < 2:
                continue
            for candidate_key, row in table.items():
                if key in candidate_key or candidate_key in key:
                    return row, dim, "partial"
    return None, "", ""


def _verdict_of(row: dict[str, Any] | None) -> tuple[str, str]:
    """观测性结论：只看方向与证据等级，不做因果校正。

    ``row`` 是趋势特征榜的一行；关键字段：
    - ``relative_ctr``：组内中位 CTR ÷ 全样本中位（>1 表示该特征素材表现更好）
    - ``support``：支撑条数
    - ``status``：``ok`` / ``insufficient``
    """
    if not row:
        return "unmeasured", "unverified"
    try:
        rel = float(row.get("relative_ctr") or 0)
    except (TypeError, ValueError):
        rel = 0.0
    support = int(row.get("support") or 0)
    if row.get("status") != "ok" or support < 10:
        return "observed_weak", "review"
    if rel >= 1.10:
        return "observed_positive", "test"
    if rel <= 0.90:
        return "observed_negative", "avoid"
    return "observed_flat", "unverified"


def build_links(payload: dict[str, Any], material: dict[str, Any],
                *, form: int = 2277) -> list[dict[str, Any]]:
    """为每个机制补上「真实特征观测」链接。

    只处理模型已提交的 ``attribution_links`` 候选，**不主动发明关联**——
    与 DR ``resolve_links`` 的语义一致：模型给候选，服务端补证据与判定。
    """
    mechanisms = {_clip(row.get("id"), 60) for row in (payload.get("mechanisms") or [])
                  if isinstance(row, dict)}
    candidates = [row for row in (payload.get("attribution_links") or [])[:24]
                  if isinstance(row, dict)]
    if not candidates:
        return []

    feats = load_trend_features(form)
    by_dim = feats.get("by_dim") or {}
    sample_ctr = feats.get("sample_ctr")

    links: list[dict[str, Any]] = []
    for candidate in candidates:
        mechanism_id = _clip(candidate.get("mechanism_id"), 60)
        if mechanism_id not in mechanisms:
            # 与 DR 一致：引用不存在的机制属于输入错误，跳过而不是崩掉整次解析
            continue
        names: list[str] = []
        raw_names = candidate.get("dr_features")
        if isinstance(raw_names, list):
            for value in raw_names:
                for part in str(value).split("×"):
                    part = part.strip()
                    if part and part not in names:
                        names.append(part)
        if not names:
            continue

        # 按机制类型决定优先查哪些维度；查不到再全局兜底
        kind = _clip(candidate.get("feature_kind"), 20) or "main"
        dims = _MECHANISM_DIMS.get(kind) or _MECHANISM_DIMS["other"]
        row, dim, how = _match_feature(names, by_dim, dims)
        if row is None:
            all_dims = tuple(by_dim.keys())
            row, dim, how = _match_feature(names, by_dim, all_dims)

        verdict, action = _verdict_of(row)
        links.append({
            "mechanism_id": mechanism_id,
            "hotspot_element": _clip(candidate.get("hotspot_element"), 80),
            "feature_kind": kind,
            "match_type": how or "unmatched",
            "dimension": dim,
            "dr_features": [str(row.get("value"))] if row else [],
            "candidate_features": names[:8],
            "verdict": verdict,
            "action": action,
            "support": int((row or {}).get("support") or 0),
            "relative_ctr": (row or {}).get("relative_ctr"),
            "median_ctr": (row or {}).get("median_ctr"),
            "sample_ctr": sample_ctr,
            "evidence": (row or {}).get("evidence"),
            "attribution_refs": [f"trend:{dim}:{row.get('value')}"] if row else [],
            "uncertainty": (
                "仅观测性相关，未做因果校正；不能据此断言投放提升"
                if row else "趋势特征榜里没有匹配项，保持未测"
            ),
            "source": "trend_features",
        })
    return links


def resolve_links(payload: dict[str, Any], material: dict[str, Any]) -> list[dict[str, Any]]:
    """兼容 DR 的调用签名：从 material 里取形态，转调 ``build_links``。

    ``material`` 里可能已有上一轮算好的 ``attribution``（见 hotspot_insight 的
    material 构造），这里只做转发，保证 schema 层的调用形状不变。
    """
    form = int((material or {}).get("template_id") or 2277)
    return build_links(payload, material, form=form)

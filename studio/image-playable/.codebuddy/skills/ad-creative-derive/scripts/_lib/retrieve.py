"""Step 3：类目召回与参考模板检索（可选，支持有簇参考与 from_zero 中性骨架）。

不复制整库：直接流式/按需读取爆款库 `04_hot_library/<form>/base/<date>/clustered.json`，
并在 `<DR_PLATFORM_ROOT>/creative_derive/cache/` 下缓存极小的类目名清单（几十 KB）
以加速 `match-categories`。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from datalink import DataLink, FORMS
from store import CreativeError, E01, E04, platform_root, read_json, run_dir, sha256_obj, write_json

#: 爆款模板标准扁平字段键序（对齐 v4.0 协议，用于 from_zero 中性骨架与键序补齐）
STANDARD_STRUCT_KEYS: tuple[str, ...] = (
    "生成任务", "核心套路", "视觉概述", "图片风格", "主体一致性", "信息分布形态",
    "卡片留白", "主体展示方式", "视觉动线", "叙事结构", "核心价值表达类型",
    "情绪心理触发", "文案钩子句式", "视觉钩子类型", "促销强度", "目标情绪氛围",
    "核心推广对象类型", "卖点", "目标人群", "营销目标", "单图-版面切分结构",
    "单图-图文位置", "单图-图文含量", "单图-内容功能类型", "单图-光影方向",
    "单图-光质", "单图-光软硬", "单图-光影特效", "单图-色彩风格", "单图-饱和度",
    "单图-明度", "单图-主色调", "单图-辅色调", "单图-点缀色", "单图-画面质感",
    "单图-景别", "单图-机位角度", "单图-镜头焦段", "单图-景深效果",
    "元素-主体-类型", "元素-主体-呈现方式", "元素-主体-位置", "元素-主体-大小",
    "元素-主体-层级", "元素-主体-颜色", "元素-主体-数量", "元素-主体-完整度",
    "元素-文本-内容类型", "元素-文本-位置", "元素-文本-层级", "元素-文本-字号",
    "元素-文本-字体", "元素-文本-颜色", "元素-文本-特效", "元素-文本-量级",
    "元素-人物-出现方式", "元素-背景-类型", "元素-背景-颜色", "元素-装饰-类型",
    "元素-装饰-位置", "元素-装饰-大小", "元素-装饰-层级", "元素-装饰-颜色",
    "元素-道具-类型", "元素-道具-位置", "元素-道具-大小", "元素-道具-层级",
    "元素-道具-颜色", "元素-品牌标识-名称", "元素-品牌标识-位置",
    "元素-品牌标识-颜色", "元素-品牌标识-大小", "必须包含元素", "规避元素",
)

NINE_GRID_EXTRA_KEYS: tuple[str, ...] = (
    "全图-重复图组", "全图-主体相似图组", "全图-切图组",
    "全图-展示视角相似图组", "全图-背景相似图组", "全图-图文布局相似图组",
    "全图-差异图位置", "全图-核心重复元素", "全图-内容形态", "全图-信息优先级",
)

_TOKEN_SPLIT = re.compile(r"[\s/|,，、;；·\-_()（）]+")


def _tokens(text: str) -> list[str]:
    raw = str(text or "").strip().lower()
    if not raw:
        return []
    parts = [p for p in _TOKEN_SPLIT.split(raw) if p]
    # 中文整词也拆成 2-gram 提高召回率（如「夹心巧克力」命中「巧克力」）
    out = list(parts)
    for part in parts:
        if len(part) >= 4 and all("\u4e00" <= ch <= "\u9fff" for ch in part):
            for i in range(len(part) - 1):
                out.append(part[i : i + 2])
    return list(dict.fromkeys(out))


def _category_cache_path(form: int, base_date: str) -> Path:
    return platform_root() / "creative_derive" / "cache" / f"categories_{form}_{base_date}.json"


def _load_library(form: int) -> tuple[dict[str, Any], str]:
    dl = DataLink()
    lib_path, base_date = dl.library_file(form)
    try:
        data = json.loads(lib_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CreativeError(E04, f"爆款库解析失败：{lib_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CreativeError(E04, f"爆款库格式异常（非对象）：{lib_path}")
    return data, base_date


def _category_index(form: int) -> tuple[list[dict[str, Any]], str]:
    """返回该形态下所有类目摘要列表（带本地缓存，避免反复全量遍历）。"""
    dl = DataLink()
    ptr = dl.library_pointer(form)
    base_date = str(ptr.get("base_date") or "").strip()
    if not base_date:
        raise CreativeError(E04, f"形态 {form} 缺少 base_date")
    cache_path = _category_cache_path(form, base_date)
    cached = read_json(cache_path)
    if isinstance(cached, list) and cached:
        return cached, base_date

    library, base_date = _load_library(form)
    rows: list[dict[str, Any]] = []
    for cat_key, entry in library.items():
        if not isinstance(entry, dict):
            continue
        clusters = [c for c in (entry.get("understand_topN") or []) if isinstance(c, dict)]
        if not clusters:
            continue
        parts = cat_key.split("|")
        rows.append({
            "category_key": cat_key,
            "l1": parts[0] if parts else cat_key,
            "leaf": parts[-1] if parts else cat_key,
            "n_clusters": len(clusters),
        })
    write_json(cache_path, rows)
    return rows, base_date


def match_categories(query: str, *, form: int = 2277, limit: int = 15) -> dict[str, Any]:
    """自然语言关键词 → 爆款库真实叶子类目列表。"""
    form = int(form)
    if form not in FORMS:
        raise CreativeError(E01, f"不支持的形态：{form}，可选：{list(FORMS)}")
    q = str(query or "").strip()
    rows, base_date = _category_index(form)
    if not q:
        return {"form": form, "base_date": base_date, "total": len(rows), "matches": rows[:limit]}

    q_lower = q.lower()
    q_tokens = _tokens(q)
    scored: list[tuple[float, dict[str, Any]]] = []
    for row in rows:
        key_l = row["category_key"].lower()
        leaf_l = row["leaf"].lower()
        score = 0.0
        if q_lower == key_l or q_lower == leaf_l:
            score = 100.0
        elif q_lower in leaf_l:
            score = 70.0 + len(q_lower) / max(1, len(leaf_l)) * 20.0
        elif q_lower in key_l:
            score = 50.0 + len(q_lower) / max(1, len(key_l)) * 15.0
        elif q_tokens:
            hits = sum(1 for tok in q_tokens if tok in key_l)
            if hits:
                score = hits * 15.0 + sum(8.0 for tok in q_tokens if tok in leaf_l)
        if score > 0:
            scored.append((score, row))

    scored.sort(key=lambda item: (-item[0], -item[1]["n_clusters"], item[1]["category_key"]))
    matches = [{**row, "score": round(score, 2)} for score, row in scored[: max(1, min(limit, 50))]]
    return {
        "form": form,
        "base_date": base_date,
        "query": q,
        "total_categories": len(rows),
        "matches": matches,
    }


def skeleton_of(cluster: dict[str, Any], *, form: int, category_key: str, base_date: str) -> dict[str, Any]:
    """从爆款库源簇提取只读骨架与指纹。"""
    struct = cluster.get("summary_struct") or {}
    grid = cluster.get("grid_struct") or {}
    if not isinstance(struct, dict):
        struct = {}
    if not isinstance(grid, dict):
        grid = {}
    example_struct = (
        ((cluster.get("generate_examples") or {}).get("example_1") or {}).get("struct") or {}
    )
    if not isinstance(example_struct, dict):
        example_struct = {}

    copy_markers = ("文案", "标题", "文字", "价格", "促销", "按钮", "信息分布")
    copy_fields = [str(k) for k in struct if any(m in str(k) for m in copy_markers)]
    visual_markers = ("主体", "色彩", "风格", "位置", "大小", "数量", "呈现", "层级")
    visual_fields = [
        f"{k}：{str(struct[k]).strip()[:60]}"
        for k in struct
        if any(m in str(k) for m in visual_markers) and str(struct[k]).strip()
    ][:8]

    struct_keys = list(example_struct.keys()) if example_struct else (
        list(STANDARD_STRUCT_KEYS) + (list(NINE_GRID_EXTRA_KEYS) if int(form) == 2277 else [])
    )
    originals = list((cluster.get("resource_url") or {}).get("original") or [])
    if not originals and isinstance(cluster.get("resource_url"), dict):
        gen = cluster["resource_url"].get("generated")
        if isinstance(gen, str) and gen.startswith("http"):
            originals = [gen]
        elif isinstance(gen, list):
            originals = [u for u in gen if isinstance(u, str) and u.startswith("http")][:3]

    return {
        "source_mode": "reference",
        "cluster_id": str(cluster.get("cluster_id") or cluster.get("key") or "cluster-0"),
        "cluster_label": str(cluster.get("cluster_label") or "")[:60],
        "category_key": category_key,
        "form": int(form),
        "base_date": base_date,
        "grid_size": 9 if int(form) == 2277 else 1,
        "has_copy": bool(copy_fields),
        "copy_fields": copy_fields[:8],
        "visual_fields": visual_fields,
        "struct_keys": struct_keys,
        "summary_keys": list(struct.keys()),
        "summary_struct": {str(k): str(v)[:120] for k, v in struct.items()},
        "grid_struct": grid,
        "visual_signature": str(cluster.get("visual_signature") or "")[:120],
        "sample_n": cluster.get("sample_n"),
        "avg_ctr_eb": cluster.get("avg_ctr_eb"),
        "micro_ctr_lift_vs_category": cluster.get("micro_ctr_lift_vs_category"),
        "original_urls": originals[:4],
        "struct_digest": sha256_obj({"summary_struct": struct, "grid_struct": grid})[:16],
    }


def neutral_skeleton(*, form: int, category_key: str = "") -> dict[str, Any]:
    """中性骨架（from_zero）：无参考簇或用户选择从 0 生成时使用，不带任何活动默认值。"""
    form = int(form)
    keys = list(STANDARD_STRUCT_KEYS) + (list(NINE_GRID_EXTRA_KEYS) if form == 2277 else [])
    grid_pattern = "九宫格拼版型" if form == 2277 else ("方形单图" if form == 311 else ("横版单图" if form == 711 else "竖版单图"))
    grid_struct = {"pattern": grid_pattern, "merge_groups": [], "repeat_groups": []}
    return {
        "source_mode": "from_zero",
        "cluster_id": f"from-zero-{form}",
        "cluster_label": f"中性骨架（{form}，不参考历史爆款簇）",
        "category_key": category_key,
        "form": form,
        "base_date": "",
        "grid_size": 9 if form == 2277 else 1,
        "has_copy": True,
        "copy_fields": ["元素-文本-内容类型", "元素-文本-位置", "文案钩子句式"],
        "visual_fields": [],
        "struct_keys": keys,
        "summary_keys": ["视觉概述", "图片风格", "主体展示方式", "目标情绪氛围", "卖点", "目标人群"],
        "summary_struct": {},
        "grid_struct": grid_struct,
        "visual_signature": "",
        "sample_n": 0,
        "avg_ctr_eb": 0,
        "micro_ctr_lift_vs_category": 0,
        "original_urls": [],
        "struct_digest": sha256_obj({"from_zero": form, "keys": keys})[:16],
    }


def retrieve_references(
    run_id: str,
    *,
    form: int = 2277,
    categories: list[str] | None = None,
    limit_per_category: int = 3,
    skip_reference: bool = False,
) -> dict[str, Any]:
    """Step 3：按类目列表检索爆款参考簇；无匹配或跳过时自动返回 from_zero 中性骨架。"""
    form = int(form)
    if form not in FORMS:
        raise CreativeError(E01, f"不支持的形态：{form}，可选：{list(FORMS)}")
    cats = [str(c).strip() for c in (categories or []) if str(c).strip()]
    if not cats:
        cats = ["通用"]

    folder = run_dir(run_id)
    groups: list[dict[str, Any]] = []

    if skip_reference:
        for cat in cats:
            skel = neutral_skeleton(form=form, category_key=cat)
            groups.append({
                "requested_category": cat,
                "matched_category": cat,
                "source_mode": "from_zero",
                "fallback_level": 2,
                "note": "用户或流程选择跳过参考库，使用中性骨架从 0 生成",
                "skeletons": [skel],
            })
        payload = {"run_id": run_id, "form": form, "base_date": "", "skip_reference": True, "groups": groups}
        write_json(folder / "references.json", payload)
        return payload

    try:
        library, base_date = _load_library(form)
    except CreativeError as exc:
        # 爆款库不可用时自动降级到 from_zero，并在返回中如实说明
        for cat in cats:
            skel = neutral_skeleton(form=form, category_key=cat)
            groups.append({
                "requested_category": cat,
                "matched_category": cat,
                "source_mode": "from_zero",
                "fallback_level": 2,
                "note": f"爆款库不可用（{exc.message}），已降级为中性骨架",
                "skeletons": [skel],
            })
        payload = {
            "run_id": run_id,
            "form": form,
            "base_date": "",
            "skip_reference": False,
            "library_warning": exc.message,
            "groups": groups,
        }
        write_json(folder / "references.json", payload)
        return payload

    all_keys = list(library.keys())
    for cat in cats:
        matched_key = ""
        fallback_level = 0
        if cat in library and isinstance(library[cat], dict):
            matched_key = cat
            fallback_level = 0
        else:
            # 精确叶子或关键词召回
            hit = match_categories(cat, form=form, limit=3)["matches"]
            if hit:
                matched_key = hit[0]["category_key"]
                fallback_level = 0 if hit[0]["leaf"].lower() == cat.lower() else 1
            elif "|" in cat:
                l1 = cat.split("|")[0]
                same_l1 = [k for k in all_keys if k.startswith(l1 + "|")]
                if same_l1:
                    matched_key = same_l1[0]
                    fallback_level = 1

        clusters: list[dict[str, Any]] = []
        if matched_key:
            entry = library.get(matched_key) or {}
            clusters = [c for c in (entry.get("understand_topN") or []) if isinstance(c, dict)]

        if clusters:
            skels = [
                skeleton_of(c, form=form, category_key=matched_key, base_date=base_date)
                for c in clusters[: max(1, min(int(limit_per_category), 6))]
            ]
            groups.append({
                "requested_category": cat,
                "matched_category": matched_key,
                "source_mode": "reference",
                "fallback_level": fallback_level,
                "note": "精确命中库内同类目爆款簇" if fallback_level == 0 else f"跨类目借用相似簇（{matched_key}）",
                "skeletons": skels,
            })
        else:
            skel = neutral_skeleton(form=form, category_key=cat)
            groups.append({
                "requested_category": cat,
                "matched_category": cat,
                "source_mode": "from_zero",
                "fallback_level": 2,
                "note": f"爆款库中未找到「{cat}」匹配簇，自动切换中性骨架从 0 生成",
                "skeletons": [skel],
            })

    payload = {"run_id": run_id, "form": form, "base_date": base_date, "skip_reference": False, "groups": groups}
    write_json(folder / "references.json", payload)
    return payload

"""交付导出：template_library 导出 47 字段同构 clustered.json；ad_deliverable 导出投放清单。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from store import CreativeError, E01, E04, read_json, register_asset, run_dir, utc_now, write_json

#: 与爆款库严格同构的权威指标字段（衍生模板全部置 0，严禁伪造线上数据）
METRIC_FIELDS: tuple[str, ...] = (
    "score", "avg_ctr", "micro_ctr", "avg_cost", "total_impressions", "total_clicks",
    "total_cost", "micro_cpm", "micro_cpc", "total_negative", "micro_negative_rate",
    "total_engagement", "micro_engagement_rate", "conversion_observed_rate",
    "total_conversion", "micro_cvr", "total_second_conversion", "gmv_observed_rate",
    "total_gmv", "micro_gmv_per_cost", "avg_ctr_eb", "avg_category_ctr",
    "micro_ctr_lift_vs_category", "avg_category_ctr_l1", "avg_category_ctr_l2",
    "avg_category_ctr_l3", "avg_category_ctr_l4", "micro_ctr_lift_vs_category_l1",
    "micro_ctr_lift_vs_category_l2", "micro_ctr_lift_vs_category_l3",
    "micro_ctr_lift_vs_category_l4",
)


def _render_struct_body(struct: dict[str, Any]) -> str:
    return "\n".join(f"{k}：{v}" for k, v in struct.items() if str(v or "").strip())


def build_cluster_entry(
    run_id: str,
    item_id: str,
    tpl: dict[str, Any],
    img_record: dict[str, Any],
    *,
    rank: int,
) -> dict[str, Any]:
    """把单条已生图模板包装为与 04_hot_library clustered.json 同构的簇条目。"""
    form = int(tpl.get("form") or 2277)
    struct = dict(tpl.get("struct") or {})
    skeleton = tpl.get("skeleton") or {}
    summary_keys = skeleton.get("summary_keys") or list(struct.keys())[:10]
    summary_struct = {k: struct.get(k, "") for k in summary_keys}

    delivery_urls = img_record.get("delivery_urls") or []
    generated: Any = delivery_urls if form == 2277 else (delivery_urls[0] if delivery_urls else "")

    entry: dict[str, Any] = {
        "cluster_id": f"{run_id}_{item_id}",
        "rank": rank,
        "cluster_type": "derived",
        "marketing_target_type": "",
    }
    for field in METRIC_FIELDS:
        entry[field] = 0

    entry.update({
        "sample_n": 1,
        "summary": str(tpl.get("summary") or struct.get("生成任务") or ""),
        "visual_signature": str(struct.get("图片风格") or struct.get("视觉概述") or ""),
        "cluster_label": str(tpl.get("label") or f"{tpl.get('category_key', '')}·{item_id}"),
        "cluster_dimensions": {},
        "key": {
            "主体展示方式": struct.get("主体展示方式", ""),
            "视觉动线": struct.get("视觉动线", ""),
            "促销强度": struct.get("促销强度", ""),
            "目标情绪氛围": struct.get("目标情绪氛围", ""),
            "图片风格": struct.get("图片风格", ""),
        },
        "grid_struct": skeleton.get("grid_struct") or {
            "pattern": "九宫格拼版型" if form == 2277 else "单图版式",
            "merge_groups": [],
            "repeat_groups": [],
        },
        "profile": {},
        "elements": {},
        "creative_ids": [f"{run_id}_{item_id}"],
        "summary_struct": summary_struct,
        "generate_examples": {
            "example_1": {
                "struct": struct,
                "body": _render_struct_body(struct),
                "prompt": tpl.get("image_prompt") or "",
                "prompt_sha256": tpl.get("prompt_sha256") or "",
            }
        },
        "resource_url": {
            "source_mode": skeleton.get("source_mode") or "from_zero",
            "original": list(skeleton.get("original_urls") or []),
            "generated": generated,
        },
    })
    return entry


def export_run(run_id: str, *, mode: str = "preview") -> dict[str, Any]:
    """按 output_mode 导出最终交付物：template_library → clustered.json，ad_deliverable → manifest.json。"""
    if mode not in ("preview", "publish"):
        raise CreativeError(E01, f"export mode 只能是 preview 或 publish，当前：{mode!r}")

    folder = run_dir(run_id)
    brief = read_json(folder / "brief.json", {}) or {}
    if not brief:
        raise CreativeError(E04, f"缺少 brief.json，无法导出：{run_id}")

    output_mode = str(brief.get("output_mode") or "template_library")
    templates_dir = folder / "templates"
    images_meta = read_json(folder / "images_index.json", {}) or {}
    reviews = read_json(folder / "reviews.json", {}) or {}

    tpl_files = sorted(templates_dir.glob("*.json")) if templates_dir.is_dir() else []
    if not tpl_files:
        raise CreativeError(E04, "尚未生成任何定稿模板，请先执行 compile-template 与 record-image")

    export_dir = folder / "export"
    export_dir.mkdir(parents=True, exist_ok=True)

    if output_mode == "template_library":
        clustered: dict[str, dict[str, Any]] = {}
        exported_count = 0
        for idx, fp in enumerate(tpl_files, 1):
            tpl = read_json(fp, {}) or {}
            item_id = str(tpl.get("item_id") or fp.stem)
            img_rec = images_meta.get(item_id) or {}
            if not img_rec:
                continue
            cat = str(tpl.get("category_key") or "通用")
            bucket = clustered.setdefault(cat, {"understand_topN": []})
            bucket["understand_topN"].append(
                build_cluster_entry(run_id, item_id, tpl, img_rec, rank=len(bucket["understand_topN"]) + 1)
            )
            exported_count += 1

        if exported_count == 0:
            raise CreativeError(E04, "没有已完成生图的条目可供导出")

        out_name = "clustered.json" if mode == "publish" else "clustered.preview.json"
        out_path = export_dir / out_name
        write_json(out_path, clustered)
        asset = register_asset(run_id, path=out_path, kind="clustered_export", label=out_name)
        return {
            "run_id": run_id,
            "output_mode": output_mode,
            "export_mode": mode,
            "exported_items": exported_count,
            "categories": list(clustered.keys()),
            "file": str(out_path),
            "asset": asset,
        }

    # ad_deliverable：打包可投放广告成品清单
    deliverables: list[dict[str, Any]] = []
    for fp in tpl_files:
        tpl = read_json(fp, {}) or {}
        item_id = str(tpl.get("item_id") or fp.stem)
        img_rec = images_meta.get(item_id) or {}
        if not img_rec:
            continue
        deliverables.append({
            "item_id": item_id,
            "category_key": tpl.get("category_key"),
            "form": tpl.get("form"),
            "product": brief.get("product") or {},
            "image_mode": img_rec.get("image_mode") or "image_edit",
            "master_path": (img_rec.get("master") or {}).get("path"),
            "delivery_paths": img_rec.get("delivery_paths") or [],
            "delivery_urls": img_rec.get("delivery_urls") or [],
            "prompt_sha256": tpl.get("prompt_sha256"),
            "review": reviews.get(item_id) or {},
        })

    if not deliverables:
        raise CreativeError(E04, "没有已完成生图的广告成品可供导出")

    manifest = {
        "schema": "ad-creative-deliverable-v1",
        "run_id": run_id,
        "output_mode": output_mode,
        "export_mode": mode,
        "exported_at": utc_now(),
        "n_items": len(deliverables),
        "items": deliverables,
    }
    out_name = "manifest.json" if mode == "publish" else "manifest.preview.json"
    out_path = export_dir / out_name
    write_json(out_path, manifest)
    asset = register_asset(run_id, path=out_path, kind="ad_manifest", label=out_name)
    return {
        "run_id": run_id,
        "output_mode": output_mode,
        "export_mode": mode,
        "exported_items": len(deliverables),
        "file": str(out_path),
        "asset": asset,
    }

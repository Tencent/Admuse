#!/usr/bin/env python3
"""ad-creative-derive 唯一 CLI 入口。

所有操作输出单行 JSON（{"ok": true, "data": ...}），阶段进度通过 `@@EVENT {json}`
同步推给宿主与前端进度条，同时落盘 state.json 供前端 3 秒兜底轮询。

用法:
    python creative.py <command> '<json args>'

子命令:
    probe               环境、爆款库、PIL 与运行目录自检
    init                初始化一次运行，返回 run_id（crYYYYMMDD-xxxxxxxx）
    parse-docx          解析任意 .docx（段落/表格/内嵌图片）
    parse-hotspot       读取 hotspot-fetch 产出的事件、判定与深度解析
    match-categories    自然语言关键词 → 爆款库真实叶子类目
    retrieve            检索参考爆款簇骨架（无匹配或跳过则自动返回 from_zero）
    save-brief          保存并校验整合后的 CreativeBrief（自动判定交付模式与配色纠偏）
    save-plan           保存并校验创意方案，生成可视化 plan.html
    compile-template    组装同构 struct、校验并渲染确定性生图 prompt 与参数
    record-image        登记原生生图落盘文件（校验 prompt_echo / I2I、2277 九图自动切分）
    record-review       登记 vision_analyze 五维质检结果并判定是否重修
    status              查询当前运行状态、进度与已登记资产
    export              导出交付物（template_library → clustered.json / ad_deliverable → manifest.json）
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
LIB = HERE / "_lib"
if str(LIB) not in sys.path:
    sys.path.insert(0, str(LIB))

from datalink import DataLink  # noqa: E402
from export import export_run  # noqa: E402
from inputs import parse_docx, parse_hotspot  # noqa: E402
from postprocess import land_and_postprocess, normalize_review  # noqa: E402
from retrieve import match_categories, neutral_skeleton, retrieve_references  # noqa: E402
from store import (  # noqa: E402
    CreativeError,
    E01,
    E04,
    E05,
    load_state,
    new_run_id,
    platform_root,
    read_json,
    register_asset,
    run_dir,
    runs_root,
    save_state,
    sha256_text,
    update_progress,
    utc_now,
    write_json,
)
from template import assemble_struct, build_plan_html, render_image_prompt  # noqa: E402
from validate import validate_brief, validate_plan, validate_template_struct  # noqa: E402


def _has_pil() -> bool:
    try:
        import PIL  # noqa: F401, PLC0415
        return True
    except ImportError:
        return False


def cmd_probe(args: dict[str, Any]) -> dict[str, Any]:
    dl = DataLink()
    lib_info = dl.probe()
    rroot = runs_root()
    return {
        "platform_root": str(platform_root()),
        "runs_root": str(rroot),
        "runs_writable": rroot.is_dir(),
        "pil_available": _has_pil(),
        "datalink": lib_info,
    }


def cmd_init(args: dict[str, Any]) -> dict[str, Any]:
    run_id = new_run_id()
    folder = run_dir(run_id, create=True)
    output_mode = str(args.get("output_mode") or "").strip()
    state = {
        "run_id": run_id,
        "output_mode": output_mode,
        "stage": "init",
        "stage_label": "已创建任务",
        "total": 0,
        "done": 0,
        "failed": 0,
        "percent": 5.0,
        "finished": False,
        "created_at": utc_now(),
    }
    save_state(run_id, state)
    update_progress(run_id, stage_key="init", stage_label="输入适配已初始化", percent=5.0)
    return {"run_id": run_id, "folder": str(folder), "state": state}


def cmd_parse_docx(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    file_path = str(args.get("path") or args.get("file_path") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    if not file_path:
        raise CreativeError(E01, "缺 path（.docx 文件路径）")
    res = parse_docx(run_id, file_path)
    update_progress(
        run_id,
        stage_key="parse",
        stage_label="已解析 docx 文档",
        percent=15.0,
        detail=f"{res['n_paragraphs']} 段 · {res['n_tables']} 表格 · {res['n_images']} 张内嵌图",
    )
    return res


def cmd_parse_hotspot(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    manual = args.get("manual") if isinstance(args.get("manual"), dict) else None
    res = parse_hotspot(
        run_id,
        event_id=str(args.get("event_id") or "").strip(),
        insight_id=str(args.get("insight_id") or "").strip(),
        day=str(args.get("date") or args.get("day") or "").strip(),
        category_key=str(args.get("category_key") or "").strip(),
        manual=manual,
    )
    source_label = {"manual": "手工输入（事实未核实）", "insight": "深度解析", "hotspot_fetch": "热点快照"}.get(
        str(res.get("source") or ""), str(res.get("source") or "")
    )
    update_progress(
        run_id,
        stage_key="parse",
        stage_label="已解析热点事件",
        percent=18.0,
        detail=f"{res.get('title') or res.get('event_id')} · {len(res.get('anchors') or [])} 个锚点 · 来源：{source_label}",
    )
    return res


def cmd_match_categories(args: dict[str, Any]) -> dict[str, Any]:
    return match_categories(
        str(args.get("query") or ""),
        form=int(args.get("form") or 2277),
        limit=int(args.get("limit") or 15),
    )


def cmd_retrieve(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    cats = args.get("categories")
    if isinstance(cats, str):
        cats = [cats]
    res = retrieve_references(
        run_id,
        form=int(args.get("form") or 2277),
        categories=cats,
        limit_per_category=int(args.get("limit_per_category") or 3),
        skip_reference=bool(args.get("skip_reference")),
    )
    n_ref = sum(1 for g in res["groups"] if g["source_mode"] == "reference")
    update_progress(
        run_id,
        stage_key="retrieve",
        stage_label="参考模板检索完成",
        percent=30.0,
        detail=f"共 {len(res['groups'])} 组 · 命中爆款簇 {n_ref} 组 · 中性骨架 {len(res['groups']) - n_ref} 组",
    )
    return res


def cmd_save_brief(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    raw_brief = args.get("brief") if isinstance(args.get("brief"), dict) else args
    brief, errors, notes = validate_brief(raw_brief)
    if errors:
        raise CreativeError(E01, "CreativeBrief 校验未通过", {"errors": errors, "notes": notes})
    folder = run_dir(run_id)
    write_json(folder / "brief.json", brief)
    state = load_state(run_id)
    state["output_mode"] = brief["output_mode"]
    save_state(run_id, state)
    update_progress(
        run_id,
        stage_key="parse",
        stage_label="需求解析完成",
        percent=25.0,
        detail=f"模式={brief['output_mode']} · 形态={brief['form']} · 类目={len(brief['categories'])}个",
    )
    return {"run_id": run_id, "output_mode": brief["output_mode"], "brief": brief, "notes": notes}


def cmd_save_plan(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    folder = run_dir(run_id)
    brief = read_json(folder / "brief.json", {}) or {}
    if not brief:
        raise CreativeError(E04, "请先执行 save-brief 保存需求摘要")
    raw_plan = args.get("plan") if isinstance(args.get("plan"), dict) else args
    plan, errors = validate_plan(raw_plan, brief)
    if errors:
        raise CreativeError(E01, "创意方案校验未通过", {"errors": errors})

    write_json(folder / "plan.json", plan)
    html_path = folder / "plan.html"
    html_path.write_text(build_plan_html(run_id, brief, plan), encoding="utf-8")
    html_asset = register_asset(run_id, path=html_path, kind="plan_html", label="创意方案预览")

    total = len(plan["items"])
    update_progress(
        run_id,
        stage_key="plan",
        stage_label=f"创意方案已就绪（共 {total} 条）",
        percent=45.0,
        total_items=total,
        done_items=0,
        failed_items=0,
        finished=False,
        detail=f"待用户确认 · {brief['output_mode']}",
    )
    return {
        "run_id": run_id,
        "total_items": total,
        "item_ids": [i["item_id"] for i in plan["items"]],
        "plan_html": str(html_path),
        "plan_url": html_asset["url"],
        "next": "用 open_result_view 展示 plan_html 并请用户一次确认；确认后连续执行 compile-template → image_generate → record-image",
    }


def _find_skeleton(folder: Path, category_key: str, form: int, cluster_id: str = "") -> dict[str, Any]:
    refs = read_json(folder / "references.json", {}) or {}
    for g in refs.get("groups") or []:
        if g.get("requested_category") == category_key or g.get("matched_category") == category_key:
            skels = g.get("skeletons") or []
            if cluster_id:
                hit = next((s for s in skels if s.get("cluster_id") == cluster_id), None)
                if hit:
                    return hit
            if skels:
                return skels[0]
    for g in refs.get("groups") or []:
        if g.get("skeletons"):
            return g["skeletons"][0]
    return neutral_skeleton(form=form, category_key=category_key)


def cmd_compile_template(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    item_id = str(args.get("item_id") or "").strip()
    if not run_id or not item_id:
        raise CreativeError(E01, "compile-template 需要 run_id 与 item_id")

    folder = run_dir(run_id)
    brief = read_json(folder / "brief.json", {}) or {}
    plan = read_json(folder / "plan.json", {}) or {}
    if not brief or not plan:
        raise CreativeError(E04, "缺少 brief.json 或 plan.json")
    item = next((i for i in (plan.get("items") or []) if i.get("item_id") == item_id), None)
    if not item:
        raise CreativeError(E01, f"方案中不存在 item_id={item_id!r}",
                            {"allowed": [i.get("item_id") for i in plan.get("items") or []]})

    form = int(item.get("form") or brief.get("form") or 2277)
    cat = str(item.get("category_key") or (brief.get("categories") or ["通用"])[0])
    skeleton = _find_skeleton(folder, cat, form, str(item.get("cluster_id") or ""))
    override_struct = args.get("struct") if isinstance(args.get("struct"), dict) else None

    struct = assemble_struct(item, brief, skeleton, override_struct=override_struct)
    has_brand = bool((brief.get("product") or {}).get("brand") or brief.get("brand_name") or brief.get("logo_path"))
    errors = validate_template_struct(
        struct,
        form=form,
        output_mode=str(brief.get("output_mode") or "template_library"),
        allow_brand=has_brand,
    )
    if errors:
        raise CreativeError(E01, f"模板 {item_id} 校验未通过", {"errors": errors})

    prompt, image_params, input_images = render_image_prompt(struct, item, brief, skeleton)
    payload = {
        "run_id": run_id,
        "item_id": item_id,
        "category_key": cat,
        "form": form,
        "output_mode": brief["output_mode"],
        "label": f"{cat}·{item.get('title', item_id)}",
        "summary": str(item.get("angle") or ""),
        "skeleton": skeleton,
        "struct": struct,
        "image_prompt": prompt,
        "prompt_sha256": image_params["prompt_sha256"],
        "image_params": image_params,
        "input_images": input_images,
        "compiled_at": utc_now(),
    }
    write_json(folder / "templates" / f"{item_id}.json", payload)
    update_progress(
        run_id,
        stage_key="template",
        stage_label=f"模板定稿完成：{item_id}",
        percent=55.0,
        detail=f"形态={form} · 尺寸={image_params['size']} · I2I={'是' if input_images else '否'}",
    )
    return {
        "run_id": run_id,
        "item_id": item_id,
        "form": form,
        "output_mode": brief["output_mode"],
        "skeleton_source": str(skeleton.get("source_mode") or ""),
        "struct": struct,
        "image_prompt": prompt,
        "image_params": image_params,
        "input_images": input_images,
        "prompt_sha256": image_params["prompt_sha256"],
        "next": "立即用平台原生 image_generate 出图（透传 size 与 input_images），再用 download_url 落盘后调用 record-image",
    }


def cmd_record_image(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    item_id = str(args.get("item_id") or "").strip()
    image_path = str(args.get("image_path") or args.get("path") or "").strip()
    if not run_id or not item_id or not image_path:
        raise CreativeError(E01, "record-image 需要 run_id、item_id 与 image_path")

    folder = run_dir(run_id)
    tpl = read_json(folder / "templates" / f"{item_id}.json", {}) or {}
    if not tpl:
        raise CreativeError(E04, f"模板 {item_id} 尚未定稿，请先调用 compile-template")

    # prompt 一致性校验（防止生图与确认方案脱节）
    prompt_echo = str(args.get("prompt_echo") or "").strip()
    if prompt_echo and sha256_text(prompt_echo) != tpl.get("prompt_sha256"):
        raise CreativeError(
            E01,
            "prompt_echo 与定稿 image_prompt 不一致，拒绝登记（请逐字使用 compile-template 返回的 image_prompt）",
        )

    # 广告投放模式硬校验：绝不允许静默退回纯文生图
    image_mode = str(args.get("image_mode") or args.get("mode") or "").strip()
    if tpl.get("output_mode") == "ad_deliverable" and image_mode == "prompt_only":
        raise CreativeError(
            E01,
            "ad_deliverable 模式下 image_generate 返回 mode=prompt_only（参考商品图被丢弃），"
            "无法保证真实商品一致，请改用支持图生图的模型重新生成。",
        )

    images_index = read_json(folder / "images_index.json", {}) or {}
    prev = images_index.get(item_id) or {}
    attempt = int(prev.get("attempt") or 0) + 1

    post = land_and_postprocess(
        run_id,
        item_id=item_id,
        image_path=image_path,
        form=int(tpl.get("form") or 2277),
        attempt=attempt,
    )
    post["image_mode"] = image_mode or ("image_edit" if tpl.get("input_images") else "prompt_only")
    post["recorded_at"] = utc_now()
    images_index[item_id] = post
    write_json(folder / "images_index.json", images_index)

    state = load_state(run_id)
    total = max(1, int(state.get("total") or 1))
    done = len(images_index)
    pct = 55.0 + 40.0 * min(1.0, done / total)
    update_progress(
        run_id,
        stage_key="render",
        stage_label=f"生图进度 {done}/{total}（{item_id}）",
        percent=pct,
        done_items=done,
        finished=False,
        detail=f"产出 {len(post['delivery_paths'])} 张 · 尝试第 {attempt} 次",
    )
    return {
        **post,
        "next": "调用 vision_analyze 对交付图做五维质检，再调用 record-review 回传",
    }


def cmd_record_review(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    item_id = str(args.get("item_id") or "").strip()
    if not run_id or not item_id:
        raise CreativeError(E01, "record-review 需要 run_id 与 item_id")

    folder = run_dir(run_id)
    images_index = read_json(folder / "images_index.json", {}) or {}
    if item_id not in images_index:
        raise CreativeError(E04, f"{item_id} 尚未登记图片，无法质检")

    attempt = int((images_index[item_id] or {}).get("attempt") or 1)
    review = normalize_review(args.get("review") or {}, attempt=attempt)
    reviews = read_json(folder / "reviews.json", {}) or {}
    reviews[item_id] = review
    write_json(folder / "reviews.json", reviews)

    state = load_state(run_id)
    total = max(1, int(state.get("total") or 1))
    settled = sum(1 for r in reviews.values() if r.get("passed") or not r.get("needs_retry"))
    failed = sum(1 for r in reviews.values() if not r.get("passed") and not r.get("needs_retry"))
    all_done = settled >= total
    update_progress(
        run_id,
        stage_key="render",
        stage_label=(f"全部完成 {settled}/{total}" if all_done else f"质检进度 {settled}/{total}"),
        percent=100.0 if all_done else min(98.0, 55.0 + 45.0 * settled / total),
        done_items=settled - failed,
        failed_items=failed,
        finished=all_done,
        detail=f"{item_id}：{'通过' if review['passed'] else ('需重修' if review['needs_retry'] else '未通过')}（均分 {review['avg_score']}）",
    )
    return {
        "run_id": run_id,
        "item_id": item_id,
        "review": review,
        "all_finished": all_done,
        "next": (
            f"按 retry_hint（{review['retry_hint']}）重修一次再 record-image"
            if review["needs_retry"]
            else ("所有条目已结算，调用 export 并用 open_result_view 交付" if all_done else "继续处理下一条")
        ),
    }


def cmd_status(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    folder = run_dir(run_id)
    return {
        "state": load_state(run_id),
        "has_brief": (folder / "brief.json").is_file(),
        "has_references": (folder / "references.json").is_file(),
        "has_plan": (folder / "plan.json").is_file(),
        "images": read_json(folder / "images_index.json", {}) or {},
        "reviews": read_json(folder / "reviews.json", {}) or {},
        "assets": read_json(folder / "assets.json", {}) or {},
    }


def cmd_export(args: dict[str, Any]) -> dict[str, Any]:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        raise CreativeError(E01, "缺 run_id")
    mode = str(args.get("mode") or "preview").strip()
    res = export_run(run_id, mode=mode)
    update_progress(
        run_id,
        stage_key="render",
        stage_label="交付物已导出",
        percent=100.0,
        finished=True,
        detail=f"{res['output_mode']} · {res['export_mode']} · {res['exported_items']} 条",
    )
    return res


COMMANDS = {
    "probe": cmd_probe,
    "init": cmd_init,
    "parse-docx": cmd_parse_docx,
    "parse-hotspot": cmd_parse_hotspot,
    "match-categories": cmd_match_categories,
    "retrieve": cmd_retrieve,
    "save-brief": cmd_save_brief,
    "save-plan": cmd_save_plan,
    "compile-template": cmd_compile_template,
    "record-image": cmd_record_image,
    "record-review": cmd_record_review,
    "status": cmd_status,
    "export": cmd_export,
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd = argv[0].strip()
    fn = COMMANDS.get(cmd)
    if fn is None:
        print(json.dumps({"ok": False, "code": E01, "message": f"未知子命令：{cmd}，可选：{sorted(COMMANDS)}"}, ensure_ascii=False))
        return 2
    raw = argv[1] if len(argv) > 1 else "{}"
    try:
        args = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "code": E01, "message": f"参数不是合法 JSON：{exc}"}, ensure_ascii=False))
        return 2
    if not isinstance(args, dict):
        print(json.dumps({"ok": False, "code": E01, "message": "参数必须是 JSON 对象"}, ensure_ascii=False))
        return 2
    try:
        data = fn(args)
        print(json.dumps({"ok": True, "data": data}, ensure_ascii=False))
        return 0
    except CreativeError as exc:
        print(json.dumps(exc.as_dict(), ensure_ascii=False))
        return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({
            "ok": False,
            "code": E05,
            "message": f"{type(exc).__name__}: {exc}",
            "detail": {"traceback": traceback.format_exc()[-1500:]},
        }, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    sys.exit(main())

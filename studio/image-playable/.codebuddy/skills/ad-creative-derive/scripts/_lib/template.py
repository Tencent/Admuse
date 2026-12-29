"""Step 4-5：方案可视化 HTML 卡片、同构 struct 组装与确定性生图 prompt 渲染。

统一四形态画布规范（修复旧版 711 在三处口径不一致的问题）：
- 2277 九图：1024x1024（3x3 九宫格大图，生成后由 postprocess 自动切分为 9 张独立单图）
- 311 方图：1024x1024
- 711 横图：1536x864（16:9，统一对齐生图模型实际分辨率）
- 712 竖图：864x1536（9:16）
"""
from __future__ import annotations

import html
from typing import Any

from retrieve import NINE_GRID_EXTRA_KEYS, STANDARD_STRUCT_KEYS
from store import sha256_text

FORM_SPECS: dict[int, dict[str, Any]] = {
    2277: {
        "label": "九图 2277 (3×3)",
        "size": "1024x1024",
        "aspect_ratio": "1:1",
        "layout_text": (
            "3行×3列九宫格商业广告套图（共9格，格间保留清晰均匀白色分隔线以便后续切分；"
            "第1格为主视觉封面，第2-8格为卖点/场景/材质特写，第9格为收口引导）"
        ),
    },
    311: {
        "label": "方图 311 (1:1)",
        "size": "1024x1024",
        "aspect_ratio": "1:1",
        "layout_text": "1:1 单幅方形商业广告图（单张完整画面，绝不画多宫格拼图）",
    },
    711: {
        "label": "横图 711 (16:9)",
        "size": "1536x864",
        "aspect_ratio": "16:9",
        "layout_text": "16:9 单幅横版商业广告图（单张完整画面，绝不画多宫格拼图）",
    },
    712: {
        "label": "竖图 712 (9:16)",
        "size": "864x1536",
        "aspect_ratio": "9:16",
        "layout_text": "9:16 单幅竖版商业广告图（单张完整画面，绝不画多宫格拼图）",
    },
}


def assemble_struct(
    item: dict[str, Any],
    brief: dict[str, Any],
    skeleton: dict[str, Any],
    override_struct: dict[str, Any] | None = None,
) -> dict[str, str]:
    """按爆款库标准键序组装同构 struct；保留 skeleton 骨架特征，填入本条创意内容。"""
    form = int(item.get("form") or brief.get("form") or 2277)
    mode = str(brief.get("output_mode") or "template_library")
    palette = brief.get("palette") or {}
    product = brief.get("product") or {}
    decorations = brief.get("decorations") or []
    summary_ref = skeleton.get("summary_struct") or {}

    brand_name = str(product.get("brand") or brief.get("brand_name") or "").strip()
    has_brand = bool(brand_name or brief.get("logo_path"))

    # 先按骨架键序初始化，确保 100% 对齐爆款库键序
    keys = list(skeleton.get("struct_keys") or [])
    if not keys:
        keys = list(STANDARD_STRUCT_KEYS) + (list(NINE_GRID_EXTRA_KEYS) if form == 2277 else [])
    struct: dict[str, str] = {str(k): "" for k in keys}

    # 1. 继承参考簇的结构特征（仅结构性维度，绝不抄旧活动色值/文案）
    structural_carry = (
        "主体一致性", "信息分布形态", "卡片留白", "主体展示方式", "视觉动线",
        "叙事结构", "单图-版面切分结构", "单图-图文位置", "单图-景别", "单图-机位角度",
        "全图-重复图组", "全图-切图组", "全图-图文布局相似图组",
    )
    for k in structural_carry:
        if k in struct and str(summary_ref.get(k) or "").strip():
            struct[k] = str(summary_ref[k]).strip()

    # 2. 写入本次创意核心字段
    title = str(item.get("title") or "").strip()
    subtitle = str(item.get("subtitle") or "").strip()
    bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()]
    cta = str(item.get("cta") or "").strip()

    defaults: dict[str, str] = {
        "生成任务": f"{'可投放广告图' if mode == 'ad_deliverable' else '可复用爆款模板'} · {item.get('category_key', '')} · {form}",
        "核心套路": str(item.get("angle") or ""),
        "视觉概述": str(item.get("visual_summary") or item.get("subject") or ""),
        "图片风格": str(item.get("image_style") or brief.get("image_style") or "商业广告摄影质感"),
        "目标情绪氛围": str(item.get("atmosphere") or brief.get("atmosphere") or ""),
        "核心推广对象类型": str(product.get("name") or item.get("category_key") or ""),
        "卖点": "；".join(bullets) if bullets else str(item.get("selling_points") or ""),
        "目标人群": str(item.get("audience") or brief.get("audience") or ""),
        "文案钩子句式": str(brief.get("copy_tone") or "短句直击卖点"),
        "单图-主色调": str(palette.get("main") or ""),
        "单图-辅色调": str(palette.get("background") or ""),
        "单图-点缀色": str(palette.get("accent") or ""),
        "元素-主体-类型": str(item.get("subject") or ""),
        "元素-文本-内容类型": " / ".join([x for x in (title, subtitle, cta) if x]),
        "元素-文本-颜色": str(palette.get("text") or ""),
        "元素-背景-颜色": str(palette.get("background") or ""),
        "元素-装饰-类型": "、".join(str(d) for d in decorations) if decorations else str(item.get("props") or ""),
        "元素-道具-类型": str(item.get("props") or ""),
        "元素-品牌标识-名称": brand_name if has_brand else "无",
        "元素-品牌标识-位置": (
            str(brief.get("logo_position") or "左上角安全区（距边≥8%）")
            if has_brand else "无（画面保持干净留白，不虚构任何品牌字标）"
        ),
        "必须包含元素": "、".join(str(x) for x in (item.get("must_keep") or [])),
        "规避元素": "、".join(str(x) for x in (item.get("avoid") or ["水印", "乱码文字", "无关品牌字标"])),
    }
    for k, v in defaults.items():
        if k in struct and v:
            struct[k] = v

    # 3. 覆盖主 Agent 显式提供的细化 struct 字段
    if isinstance(override_struct, dict):
        for k, v in override_struct.items():
            ks = str(k).strip()
            vs = str(v or "").strip()
            if ks and vs:
                struct[ks] = vs

    return struct


def render_image_prompt(
    struct: dict[str, str],
    item: dict[str, Any],
    brief: dict[str, Any],
    skeleton: dict[str, Any],
) -> tuple[str, dict[str, Any], list[str]]:
    """把同构 struct 确定性渲染为最终生图 prompt、image_params 与 input_images。"""
    form = int(item.get("form") or brief.get("form") or 2277)
    spec = FORM_SPECS.get(form, FORM_SPECS[2277])
    mode = str(brief.get("output_mode") or "template_library")
    palette = brief.get("palette") or {}
    product = brief.get("product") or {}

    parts: list[str] = [f"【版式】{spec['layout_text']}。"]

    if skeleton.get("source_mode") == "reference" and skeleton.get("cluster_label"):
        parts.append(f"【参考爆款结构】{skeleton['cluster_label']}。")
        vfields = skeleton.get("visual_fields") or []
        if vfields:
            parts.append("【保留骨架特征】" + "；".join(vfields[:5]) + "。")

    # 输入参考图列表（决定平台原生走 I2I 还是纯文生图）
    input_images: list[str] = []
    if mode == "ad_deliverable":
        prod_imgs = [str(p).strip() for p in (product.get("images") or []) if str(p).strip()]
        input_images.extend(prod_imgs[:6])
        identity = str(product.get("visual_identity") or "").strip()
        parts.append(
            f"【真实商品保真（最高优先级）】必须严格还原参考图中的真实商品「{product.get('name', '')}」，"
            "保持外包装形态、材质、主色与真实品牌字标一致，不得替换为其他商品或捏造包装细节。"
            + (f" 商品外观特征：{identity}。" if identity else "")
        )
    else:
        style_imgs = [str(p).strip() for p in (brief.get("style_images") or []) if str(p).strip()]
        logo_path = str(brief.get("logo_path") or "").strip()
        if logo_path:
            input_images.append(logo_path)
        input_images.extend(style_imgs[:4])
        if not logo_path and not str(brief.get("brand_name") or "").strip():
            parts.append("【无品牌模板要求】本图为通用可复用模板，严禁在画面任何角落虚构品牌名、商标或字标。")

    # 画面主体、道具与配色
    if struct.get("元素-主体-类型"):
        parts.append(f"【画面主体】{struct['元素-主体-类型']}。")
    if struct.get("元素-装饰-类型"):
        parts.append(f"【场景与装饰】{struct['元素-装饰-类型']}。")
    if struct.get("目标情绪氛围"):
        parts.append(f"【情绪氛围】{struct['目标情绪氛围']}。")

    color_bits: list[str] = []
    if palette.get("main"):
        color_bits.append(f"主色 {palette['main']}")
    if palette.get("background"):
        color_bits.append(f"背景 {palette['background']}")
    if palette.get("accent"):
        color_bits.append(f"点缀 {palette['accent']}")
    if palette.get("text"):
        color_bits.append(f"文字 {palette['text']}")
    if palette.get("cool"):
        color_bits.append("冷色组 " + "、".join(f"{k}({v})" if v else k for k, v in palette["cool"].items()))
    if palette.get("warm"):
        color_bits.append("暖色组 " + "、".join(f"{k}({v})" if v else k for k, v in palette["warm"].items()))
    if palette.get("ratio"):
        r = palette["ratio"]
        color_bits.append(f"冷暖比例约 {r['cool']}:{r['warm']}")
    if color_bits:
        parts.append("【配色方案】" + "，".join(color_bits) + "。")

    # 图内文案：只允许 title / subtitle / bullets / cta 这四个「会印在图上」的字段。
    # 方案里的 angle、subject、visual_summary、reference_note 是给用户看的内部说明，
    # 一旦混进来就会变成图上的乱字（真实环境复现过：方案说明被当成图内文案）。
    copy_bits: list[str] = []
    if item.get("title"):
        copy_bits.append(f"主标题「{item['title']}」")
    if item.get("subtitle"):
        copy_bits.append(f"副标题「{item['subtitle']}」")
    bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()]
    if bullets:
        copy_bits.append("卖点「" + " / ".join(bullets[:4]) + "」")
    if item.get("cta"):
        copy_bits.append(f"行动按钮「{item['cta']}」")
    if copy_bits:
        parts.append(
            "【图内中文文案，必须清晰无乱码逐字照排】" + "，".join(copy_bits) + "。"
            "除以上文案外，画面上不要出现任何其他文字、说明、标注或编号。"
        )
    else:
        parts.append("【无文案要求】画面上不要出现任何文字、说明、标注或编号。")

    if struct.get("必须包含元素"):
        parts.append(f"【必须包含】{struct['必须包含元素']}。")
    if struct.get("规避元素"):
        parts.append(f"【严格规避】{struct['规避元素']}。")

    parts.append(f"【质感与成片标准】{struct.get('图片风格') or '商业广告级质感'}，构图均衡、主体锐利、文字清晰无错字。")

    prompt = "\n".join(parts)
    image_params = {
        "size": spec["size"],
        "aspect_ratio": spec["aspect_ratio"],
        "form": form,
        "output_mode": mode,
        "requires_i2i": mode == "ad_deliverable",
        "prompt_sha256": sha256_text(prompt),
    }
    return prompt, image_params, input_images


def build_plan_html(run_id: str, brief: dict[str, Any], plan: dict[str, Any]) -> str:
    """生成轻量可视化方案卡片 HTML，供 open_result_view 上画布确认。"""
    mode = brief.get("output_mode", "template_library")
    mode_badge = "广告投放模式（真实商品 I2I 保真）" if mode == "ad_deliverable" else "爆款模板模式（可复用同构模板）"
    theme = html.escape(str(brief.get("theme") or "创意衍生方案"))
    palette = brief.get("palette") or {}
    swatches = []
    for label, key in (("主色", "main"), ("背景", "background"), ("点缀", "accent"), ("文字", "text")):
        val = str(palette.get(key) or "")
        if val:
            swatches.append(f"<span class='chip'><i style='background:{html.escape(val)}'></i>{label} {html.escape(val)}</span>")

    cards_html = []
    for idx, item in enumerate(plan.get("items") or [], 1):
        bullets = "".join(f"<li>{html.escape(str(b))}</li>" for b in (item.get("bullets") or [])[:4])
        cards_html.append(
            f"<div class='card'>"
            f"<div class='card-hd'><span>#{idx} · {html.escape(str(item.get('item_id', '')))}</span>"
            f"<em>{html.escape(str(item.get('category_key', '')))} · {html.escape(str(item.get('form', '')))}</em></div>"
            f"<h3>{html.escape(str(item.get('title', '')))}</h3>"
            f"<p class='sub'>{html.escape(str(item.get('subtitle', '')))}</p>"
            f"<p><strong>切口：</strong>{html.escape(str(item.get('angle', '')))}</p>"
            f"<p><strong>画面主体：</strong>{html.escape(str(item.get('subject', '')))}</p>"
            f"{'<ul>' + bullets + '</ul>' if bullets else ''}"
            f"<p class='ref'>参考来源：{html.escape(str(item.get('reference_note') or item.get('source_mode') or '中性骨架'))}</p>"
            f"</div>"
        )

    chips_html = f"<div class='chips'>{''.join(swatches)}</div>" if swatches else ""
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'/>"
        f"<title>{theme} · {html.escape(run_id)}</title>"
        "<style>"
        "body{font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;background:#f7f8fa;color:#1f2329;margin:0;padding:24px;}"
        ".hd{background:#fff;border-radius:12px;padding:18px 22px;box-shadow:0 1px 4px rgba(0,0,0,.06);margin-bottom:18px;}"
        ".badge{display:inline-block;font-size:12px;padding:3px 10px;border-radius:999px;background:#eef2ff;color:#3b5bdb;font-weight:600;}"
        ".chips{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;}"
        ".chip{display:inline-flex;align-items:center;gap:6px;font-size:12px;background:#f3f4f6;padding:4px 10px;border-radius:6px;}"
        ".chip i{width:12px;height:12px;border-radius:3px;border:1px solid rgba(0,0,0,.15);display:inline-block;}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:14px;}"
        ".card{background:#fff;border-radius:12px;padding:16px 18px;box-shadow:0 1px 4px rgba(0,0,0,.06);}"
        ".card-hd{display:flex;justify-content:space-between;font-size:12px;color:#6b7280;margin-bottom:8px;}"
        ".card h3{margin:0 0 6px;font-size:16px;} .sub{color:#4b5563;margin:0 0 10px;font-size:13px;}"
        ".card p{margin:4px 0;font-size:13px;line-height:1.5;} .card ul{margin:6px 0;padding-left:18px;font-size:13px;}"
        ".ref{color:#6b7280;font-size:12px;margin-top:8px;border-top:1px dashed #e5e7eb;padding-top:6px;}"
        "</style></head><body>"
        f"<div class='hd'><span class='badge'>{html.escape(mode_badge)}</span>"
        f"<h2 style='margin:8px 0 4px'>{theme}</h2>"
        f"<div style='font-size:13px;color:#6b7280'>运行号：{html.escape(run_id)} · 共 {len(plan.get('items') or [])} 条</div>"
        f"{chips_html}</div>"
        f"<div class='grid'>{''.join(cards_html)}</div></body></html>"
    )

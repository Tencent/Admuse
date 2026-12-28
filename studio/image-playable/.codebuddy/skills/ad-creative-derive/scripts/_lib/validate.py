"""确定性校验层：禁语与数据断言拦截、配色冷暖 HSL 纠偏、双交付模式规则与模板结构检查。

所有规则均为确定性代码，不依赖模型自觉；返回精确的字段级错误列表供主 Agent 修复。
"""
from __future__ import annotations

import re
from typing import Any

from store import CreativeError, E01

OUTPUT_MODES = ("ad_deliverable", "template_library")
VALID_FORMS = (2277, 311, 711, 712)

#: 效果承诺类禁语（合并自原 forge_contract 与 generic.json）
BANNED_CLAIMS: tuple[str, ...] = (
    "会爆", "必爆", "保证会爆", "爆款保证", "效果保证", "保证有效", "保证爆单",
    "保证销量", "保证转化", "稳赚", "一定火", "必然爆", "必定爆",
    "CTR 提升", "提升CTR", "CTR", "lift", "销量翻倍", "销量第一",
    "全网第一", "全网最低", "行业第一", "绝对领先",
    "治疗", "治愈", "包治", "药到病除",
)

#: 未经验证的数据断言
PRODUCT_CLAIM_RE = re.compile(r"(销量|排名|市占|全网第|热销|冠军|万人|亿人|100%)")

#: 否定语境前缀：命中时不判违规（如「不承诺销量」「禁止出现必爆」）
_NEGATED_RE = re.compile(
    r"(?:不出现|不得出现|禁止出现|禁止|不写|不含|不强调|不承诺|规避|避免|无|非)"
    r"[^。；;\n，,\"”]{0,18}"
)

#: 未绑定模板变量（如 {product}、{brand}）
_UNBOUND_VAR_RE = re.compile(r"\{[^{}\n]{1,40}\}")

#: 会逐字印到图上的字段（其余字段都只是内部说明）
COPY_FIELDS: tuple[str, ...] = ("title", "subtitle", "bullets", "cta")

#: 内部说明的典型措辞：出现即说明误把方案说明填进了文案位
_INTERNAL_PHRASES: tuple[str, ...] = (
    "方案", "切口", "参考来源", "参考骨架", "复用", "说明", "备注", "注：",
    "建议", "策略", "思路", "构图说明", "内部", "待确认", "可选", "如下",
)

#: 图内文案的长度上限（超长一定是说明而不是文案）
COPY_LIMITS: dict[str, int] = {"title": 20, "subtitle": 30, "cta": 10, "bullet": 18}

#: 单图形态下禁止出现九宫格排版表述
_GRID_PHRASE_RE = re.compile(r"(九宫格|3×3|3x3|九格|第[2-9]格|G[2-9])")

_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def check_banned_text(text: str, *, allow_product_claims: bool = False) -> list[str]:
    """检测文本中未被否定的禁语与数据断言；返回命中词列表。"""
    raw = str(text or "")
    if not raw.strip():
        return []
    cleaned = _NEGATED_RE.sub("", raw)
    hits: list[str] = []
    for term in BANNED_CLAIMS:
        if term in cleaned:
            hits.append(term)
    if not allow_product_claims:
        m = PRODUCT_CLAIM_RE.search(cleaned)
        if m:
            hits.append(m.group(0))
    return list(dict.fromkeys(hits))


def is_warm_hex(color: str) -> bool:
    """按 HSL 色相/亮度/饱和度判断 HEX 是否属于暖色（红橙黄金）。

    高亮度（L >= 0.90，如奶油白 #FFF5E6）与低饱和（S < 0.25，灰/米白）不判暖。
    """
    hex_ = str(color or "").strip().lstrip("#")
    if len(hex_) != 6:
        return False
    try:
        r, g, b = (int(hex_[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return False
    mx, mn = max(r, g, b), min(r, g, b)
    lightness = (mx + mn) / 2.0
    delta = mx - mn
    if delta < 1e-6 or lightness >= 0.90:
        return False
    denom = 1.0 - abs(2.0 * lightness - 1.0)
    saturation = delta / denom if denom > 1e-6 else 0.0
    if saturation < 0.25:
        return False
    if mx == r:
        hue = 60.0 * (((g - b) / delta) % 6.0)
    elif mx == g:
        hue = 60.0 * (((b - r) / delta) + 2.0)
    else:
        hue = 60.0 * (((r - g) / delta) + 4.0)
    return hue < 70.0 or hue > 330.0


def rebalance_palette_warmth(
    cool: dict[str, str],
    warm: dict[str, str],
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """单向纠正：把误填入 cool 的暖色移到 warm，返回 (cool, warm, moved_keys)。"""
    if not cool:
        return dict(cool or {}), dict(warm or {}), []
    moved = [k for k in cool if is_warm_hex(k)]
    if not moved:
        return dict(cool), dict(warm or {}), []
    new_cool = {k: v for k, v in cool.items() if k not in moved}
    new_warm = dict(warm or {})
    for k in moved:
        new_warm.setdefault(k, cool[k] or "暖色点缀")
    return new_cool, new_warm, moved


def normalize_ratio(ratio: Any) -> dict[str, int] | None:
    """支持小数（0.7/0.3）与百分数（70/30），返回合计 100 的整数对。"""
    if not isinstance(ratio, dict):
        return None
    try:
        cool = float(ratio.get("cool") if ratio.get("cool") is not None else 0.7)
        warm = float(ratio.get("warm") if ratio.get("warm") is not None else 0.3)
    except (TypeError, ValueError):
        return None
    if cool <= 1.0 and warm <= 1.0 and (cool + warm) <= 1.001:
        cool, warm = cool * 100.0, warm * 100.0
    if cool < 0 or warm < 0 or abs(cool + warm - 100.0) > 2.0:
        return None
    return {"cool": int(round(cool)), "warm": int(round(warm))}


def normalize_palette(raw: Any) -> tuple[dict[str, Any], list[str]]:
    """规整配色对象：HEX 自动大写、冷暖单向纠偏、小数比例换算，返回 (palette, notes)。"""
    if not isinstance(raw, dict):
        return {}, []
    notes: list[str] = []
    out: dict[str, Any] = {}
    for key in ("main", "background", "text", "accent"):
        val = str(raw.get(key) or "").strip()
        if val:
            out[key] = val.upper() if _HEX_RE.match(val) else val

    def _clean_map(val: Any) -> dict[str, str]:
        if not isinstance(val, dict):
            return {}
        res: dict[str, str] = {}
        for k, v in list(val.items())[:8]:
            ks = str(k).strip()
            if not ks:
                continue
            res[ks.upper() if _HEX_RE.match(ks) else ks] = str(v or "").strip()[:40]
        return res

    cool = _clean_map(raw.get("cool"))
    warm = _clean_map(raw.get("warm"))
    cool, warm, moved = rebalance_palette_warmth(cool, warm)
    if moved:
        notes.append(f"已自动将暖色 {moved} 从 cool 移入 warm")
    if cool:
        out["cool"] = cool
    if warm:
        out["warm"] = warm

    ratio = normalize_ratio(raw.get("ratio"))
    if ratio:
        out["ratio"] = ratio
    return out, notes


def infer_form(brief: dict[str, Any]) -> tuple[int, str]:
    """按用户诉求推导画幅形态，返回 (form, 推导说明)。

    优先级：
    1. 用户/brief 显式给了 form → 直接用
    2. 批量（quantity > 1 或多类目）→ 2277 九图，成套投放可复用
    3. 出现竖屏/信息流/Story 等词 → 712
    4. 出现横版/banner/开屏等词 → 711
    5. 出现方图/主图/详情等词 → 311
    6. 默认 2277（成套模板最常见），并在 notes 里说明这是推导值
    """
    raw = brief.get("form")
    if raw is not None and str(raw).strip():
        try:
            form = int(raw)
            if form in VALID_FORMS:
                return form, ""
        except (TypeError, ValueError):
            pass

    hint = " ".join(
        str(brief.get(k) or "")
        for k in ("form_hint", "note", "theme", "usage", "placement")
    ).lower()
    categories = brief.get("categories") or []
    try:
        quantity = int(brief.get("quantity") or 1)
    except (TypeError, ValueError):
        quantity = 1

    keywords = {
        712: ("竖", "竖屏", "信息流", "story", "全屏", "抖音", "快手"),
        711: ("横", "横版", "banner", "横幅", "开屏", "16:9"),
        311: ("方图", "方形", "主图", "详情", "1:1", "商品图"),
    }
    for form, words in keywords.items():
        if any(w in hint for w in words):
            return form, f"form 未指定，按需求里的「{next(w for w in words if w in hint)}」推导为 {form}"

    if quantity > 1 or len(categories) > 1:
        return 2277, f"form 未指定，因数量/类目为批量（{quantity} 条 × {len(categories)} 类）推导为 2277 九图"
    return 2277, "form 未指定，按成套模板默认推导为 2277 九图（可在 brief 里显式指定 311/711/712）"


def infer_output_mode(brief: dict[str, Any]) -> str:
    explicit = str(brief.get("output_mode") or "").strip()
    if explicit in OUTPUT_MODES:
        return explicit
    product = brief.get("product") or {}
    has_product_images = bool(product.get("images") or brief.get("product_images"))
    has_product_info = bool(
        str(product.get("name") or "").strip()
        or product.get("selling_points")
        or str(product.get("brand") or "").strip()
    )
    if has_product_images and has_product_info:
        return "ad_deliverable"
    return "template_library"


def validate_brief(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str], list[str]]:
    """校验并规整 CreativeBrief，返回 (brief, errors, notes)。"""
    if not isinstance(raw, dict):
        raise CreativeError(E01, "brief 必须是 JSON 对象")

    errors: list[str] = []
    notes: list[str] = []
    brief = dict(raw)

    mode = infer_output_mode(brief)
    brief["output_mode"] = mode

    categories = brief.get("categories") or []
    if isinstance(categories, str):
        categories = [categories]
    categories = [str(c).strip() for c in categories if str(c).strip()]
    if not categories:
        errors.append("缺少 categories（至少 1 个类目，请先用 match-categories 确认或填写品类名）")
    brief["categories"] = categories

    # 形态：用户说了就按用户的；没说按场景推导，并把推导理由带回给 Agent，
    # 避免「永远是 2277 九图」这种隐性默认值。
    form, form_note = infer_form(brief)
    explicit_form = raw.get("form")
    if explicit_form is not None and int(explicit_form) not in VALID_FORMS:
        errors.append(f"form 必须是 {list(VALID_FORMS)} 之一，当前为 {explicit_form}")
    if form_note and str(raw.get("form") or "").strip() != str(form):
        notes.append(form_note)
    brief["form"] = form
    brief["form_source"] = "user" if str(raw.get("form") or "").strip() else "derived"

    quantity = int(brief.get("quantity") or 1)
    if quantity < 1 or quantity > 50:
        errors.append(f"quantity 必须在 1–50 之间，当前为 {quantity}")
    brief["quantity"] = quantity

    # 广告投放模式硬性检查：必须有真实商品图和商品信息
    product = dict(brief.get("product") or {})
    prod_imgs = [str(p).strip() for p in (product.get("images") or brief.get("product_images") or []) if str(p).strip()]
    if prod_imgs:
        product["images"] = prod_imgs
    brief["product"] = product
    if mode == "ad_deliverable":
        if not prod_imgs:
            errors.append("ad_deliverable 模式必须提供真实商品图（product.images）")
        if not str(product.get("name") or "").strip():
            errors.append("ad_deliverable 模式必须提供真实商品名称（product.name）")

    # 配色规整与冷暖纠偏
    if brief.get("palette"):
        pal, p_notes = normalize_palette(brief["palette"])
        brief["palette"] = pal
        notes.extend(p_notes)

    # 禁语检查（广告投放模式允许用户提供的真实卖点字段，但仍拦截效果承诺）
    text_blob = " ".join(
        str(brief.get(k) or "")
        for k in ("theme", "atmosphere", "copy_tone", "note")
    )
    hits = check_banned_text(text_blob, allow_product_claims=(mode == "ad_deliverable"))
    if hits:
        errors.append(f"brief 命中禁语/未验证断言：{hits}")

    return brief, errors, notes


def validate_plan(plan: dict[str, Any], brief: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """校验创意方案 plan.json：检查必填项、禁语、热点锚点引用与数量一致。"""
    if not isinstance(plan, dict):
        return {}, ["plan 必须是 JSON 对象"]

    errors: list[str] = []
    items = plan.get("items") or []
    if not isinstance(items, list) or not items:
        return plan, ["plan.items 必须是非空数组"]

    mode = str(brief.get("output_mode") or "template_library")
    hotspot_anchors = {
        str(a.get("id")) for a in ((brief.get("hotspot") or {}).get("anchors") or [])
        if isinstance(a, dict) and a.get("id")
    }

    seen_ids: set[str] = set()
    cleaned_items: list[dict[str, Any]] = []
    for idx, item in enumerate(items, 1):
        if not isinstance(item, dict):
            errors.append(f"items[{idx}] 必须是对象")
            continue
        item_id = str(item.get("item_id") or f"item_{idx:02d}").strip()
        if item_id in seen_ids:
            errors.append(f"重复的 item_id：{item_id}")
        seen_ids.add(item_id)

        for req in ("title", "angle", "subject"):
            if not str(item.get(req) or "").strip():
                errors.append(f"{item_id} 缺少必填字段：{req}")

        # 热点锚点一致性校验（仅当方案声称引用了锚点且存在锚点表时）
        main_anchor = str(item.get("main_anchor") or "").strip()
        if hotspot_anchors and main_anchor and main_anchor not in hotspot_anchors:
            errors.append(f"{item_id} 的 main_anchor={main_anchor!r} 不在热点解析锚点中，可选：{sorted(hotspot_anchors)[:8]}")

        # 文本禁语检查
        blob = " ".join([
            str(item.get("title") or ""),
            str(item.get("subtitle") or ""),
            str(item.get("angle") or ""),
            " ".join(str(x) for x in (item.get("bullets") or [])),
            str(item.get("cta") or ""),
        ])
        hits = check_banned_text(blob, allow_product_claims=(mode == "ad_deliverable"))
        if hits:
            errors.append(f"{item_id} 命中禁语/未验证断言：{hits}")

        # 内部说明混进图内文案：这些字段会被逐字印到图上，必须挡在生成之前。
        copy_errors = _validate_copy_fields(item)
        errors.extend(f"{item_id} {e}" for e in copy_errors)

        cleaned = dict(item)
        cleaned["item_id"] = item_id
        cleaned.setdefault("form", int(brief.get("form") or 2277))
        cleaned.setdefault("category_key", (brief.get("categories") or ["通用"])[0])
        cleaned_items.append(cleaned)

    out = dict(plan)
    out["items"] = cleaned_items
    out["output_mode"] = mode
    return out, errors


def _validate_copy_fields(item: dict[str, Any]) -> list[str]:
    """校验「会印到图上」的字段，挡住把方案说明当文案的情况。

    真实环境里出现过：方案卡写得很好，但 build 时把「切口：节日礼赠场景」这类
    说明塞进了 bullets，最终 prompt 要求逐字照排，图上就出现了一整句内部说明。
    这些字段宁可在 save-plan 阶段报错，也不要等到出图后才发现。
    """
    problems: list[str] = []

    def _check(value: str, field: str, limit: int) -> None:
        text = str(value or "").strip()
        if not text:
            return
        if len(text) > limit:
            problems.append(
                f"{field} 过长（{len(text)} 字，上限 {limit}）：{text[:30]}… "
                "文案越短越适合图内排版；方案说明请写在 angle / subject 等非文案字段"
            )
        hit = next((p for p in _INTERNAL_PHRASES if p in text), "")
        if hit:
            problems.append(
                f"{field} 含内部说明措辞「{hit}」，它会被逐字印到图上：{text[:30]}… "
                "请只保留真正要出现在画面里的短文案"
            )
        if text.endswith(("。", "！", "？", "；")) and len(text) > 12:
            problems.append(f"{field} 是完整句子（以句号类标点结尾），更像说明而非图内文案：{text[:30]}…")

    _check(item.get("title"), "title", COPY_LIMITS["title"])
    _check(item.get("subtitle"), "subtitle", COPY_LIMITS["subtitle"])
    _check(item.get("cta"), "cta", COPY_LIMITS["cta"])
    bullets = item.get("bullets") or []
    if isinstance(bullets, str):
        bullets = [bullets]
    for i, b in enumerate(bullets[:6], 1):
        _check(b, f"bullets[{i}]", COPY_LIMITS["bullet"])
    return problems


def validate_template_struct(
    struct: dict[str, Any],
    *,
    form: int,
    output_mode: str,
    allow_brand: bool = False,
) -> list[str]:
    """对最终生成的爆款同构 struct 做确定性拦截。"""
    errors: list[str] = []
    if not isinstance(struct, dict) or not struct:
        return ["struct 必须是非空字典"]

    all_text = "\n".join(f"{k}: {v}" for k, v in struct.items())

    # 1. 未绑定变量检查
    unbound = sorted(set(_UNBOUND_VAR_RE.findall(all_text)))
    if unbound:
        errors.append(f"存在未绑定变量：{unbound[:5]}")

    # 2. 禁语检查
    hits = check_banned_text(all_text, allow_product_claims=(output_mode == "ad_deliverable"))
    if hits:
        errors.append(f"模板内容命中禁语/未验证断言：{hits}")

    # 3. 单图形态下禁止残留九宫格表述
    if int(form) != 2277:
        cleaned = _NEGATED_RE.sub("", all_text)
        m = _GRID_PHRASE_RE.search(cleaned)
        if m:
            errors.append(f"单图形态 {form} 不得包含九宫格表述：{m.group(0)}")

    # 4. 模板模式下无品牌时不得硬写品牌名
    if output_mode == "template_library" and not allow_brand:
        brand_name = str(struct.get("元素-品牌标识-名称") or "").strip()
        if brand_name and brand_name not in ("无", "留白", "无品牌标识", "不渲染品牌标识"):
            errors.append(f"template_library 无品牌模式下不得填写具体品牌标识名称：{brand_name!r}（应写「无」）")

    return errors

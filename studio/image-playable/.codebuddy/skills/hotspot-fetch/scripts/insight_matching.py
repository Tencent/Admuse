"""方案 × 真实簇的结构匹配与铸造后内容验收。

口径：
- 结构能力只从 `struct` 的显式字段与格位关系提取，提取不到就是 unknown，不猜；
- 硬约束冲突才淘汰，软冲突给回退建议并要求确认；
- `slot_assignment` 只指向源结构已有字段/图组，不新增字段、不改格位；
- 内容验收区分规则可判定项与需人工确认项，不把 unknown 说成 pass。
"""
from __future__ import annotations

import json
import re
from typing import Any

COPY_MARKERS = ("文案", "标题", "副标", "正文", "卖点", "描述", "按钮", "行动", "话术")
SCENE_MARKERS = ("画面", "场景", "构图", "主体", "背景", "视觉", "图组", "切图", "版式")
PERSON_RE = re.compile(r"人物|模特|佩戴|上身|穿搭|女孩|男性|女性|手持|试戴|出镜|侧脸|全身|半身")
PRODUCT_RE = re.compile(r"特写|细节|质地|瓶身|膏体|包装|产品主体|静物|近景")
SCENE_RE = re.compile(r"场景|环境|家居|户外|室内|街景|桌面|背景")
BEFORE_AFTER_RE = re.compile(r"前后|对比|改造前|使用前|变装|before|after", re.IGNORECASE)
CLAIM_RE = re.compile(r"(销量|排名|市占|全网第|热销|冠军品牌|万人|亿人|百分之百|100%|国家级|顶级)")


def _body(struct: dict) -> str:
    return "\n".join(str(v or "") for v in struct.values())


def _copy_fields(struct: dict) -> list[str]:
    return [str(k) for k in struct if any(m in str(k) for m in COPY_MARKERS)]


def _scene_fields(struct: dict) -> list[str]:
    return [str(k) for k in struct if any(m in str(k) for m in SCENE_MARKERS)]


def _grid_components(struct: dict) -> tuple[int | None, bool]:
    """从显式格位关系推共现组数；未声明则 unknown。"""
    body = _body(struct)
    try:
        from deep_research.template_decision.structure_validation import grid_relations  # noqa: PLC0415
    except Exception:  # noqa: BLE001 —— 只读依赖缺失时用保守正则
        pairs = []
        for left, right in re.findall(r"G([1-9])\s*[~\-–到至]\s*G?([1-9])", body):
            lo, hi = sorted((int(left), int(right)))
            pairs.extend((i, j) for i in range(lo, hi + 1) for j in range(i + 1, hi + 1))
        for group in re.findall(r"G[1-9](?:\s*[/、,，]\s*G[1-9])+", body):
            nums = [int(x) for x in re.findall(r"G([1-9])", group)]
            pairs.extend((a, b) for i, a in enumerate(nums) for b in nums[i + 1:])
        if not pairs:
            return None, False
        parent = {i: i for i in range(1, 10)}

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for a, b in pairs:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra
        return len({find(i) for i in range(1, 10)}), True

    parent = {i: i for i in range(1, 10)}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    independent = False
    seen = False
    for value in struct.values():
        rel = grid_relations(str(value or ""))
        if rel["observed"]:
            seen = True
        independent = independent or bool(rel.get("independent"))
        for left, right in rel.get("pairs") or []:
            union(int(left), int(right))
    if independent:
        return 9, True
    if not seen:
        return None, False
    groups = {find(i) for i in range(1, 10)}
    return len(groups), True


def extract_capabilities(cluster: dict) -> dict:
    """把簇的 struct 转成与 brief 同名的六个结构特征 + 证据位置。"""
    struct = cluster.get("struct") if isinstance(cluster.get("struct"), dict) else {}
    if not struct:
        return {"known": False, "reason": "missing_struct", "traits": {}, "evidence": {}}
    body = _body(struct)
    scenes, grid_seen = _grid_components(struct)
    copy_chars = sum(len(str(struct.get(k) or "")) for k in _copy_fields(struct))
    denies_person = re.search(r"(?:无|禁止|不出现|不得出现)(?:任何)?(?:人物|人像|模特|手部)", body)
    person = 0 if denies_person else len(PERSON_RE.findall(body))
    product = len(PRODUCT_RE.findall(body))
    scene = len(SCENE_RE.findall(body))
    subject = "unknown"
    if person and product:
        subject = "mixed"
    elif person:
        subject = "person_wearing"
    elif product:
        subject = "product_closeup"
    elif scene:
        subject = "scene"

    density = "unknown"
    if copy_chars:
        density = "low" if copy_chars < 40 else "medium" if copy_chars < 120 else "high"

    mode = "grid" if grid_seen else "unknown"
    if not grid_seen:
        try:
            from deep_research.template_decision.structure_validation import layout_evidence  # noqa: PLC0415

            layout = layout_evidence(struct)
            if layout.get("observed") and layout.get("pairs"):
                mode = "grid"
            elif layout.get("observed"):
                mode = "single"
        except Exception:  # noqa: BLE001 —— 只读依赖缺失时用保守规则
            if re.search(r"G[1-9]", body) and re.search(r"切图|图组|分格|网格|九宫格", body):
                mode = "grid"
            elif len(set(re.findall(r"顶部|中部|底部|左侧|右侧|中央", body))) >= 2 \
                    and len(re.findall(r"\d{1,3}%", body)) >= 2:
                mode = "single"

    traits = {
        "mode": mode,
        "distinct_scenes": scenes,
        "before_after": True if BEFORE_AFTER_RE.search(body) else None,
        "subject": subject,
        "text_density": density,
        "product_closeup": True if product else (False if subject in ("person_wearing", "scene") else None),
        "narrative_order": [],
    }
    evidence = {
        "mode": "格位/区域关系" if mode != "unknown" else "未声明可验证布局",
        "distinct_scenes": f"共现组 {scenes}" if scenes else "未声明",
        "before_after": "命中前后/对比词" if traits["before_after"] else "未提及",
        "subject": f"人物词 {person} / 产品词 {product} / 场景词 {scene}",
        "text_density": f"文案字段 {copy_chars} 字" if copy_chars else "无文案字段",
        "product_closeup": "命中特写词" if product else "未提及",
        "narrative_order": "需要人工确认",
    }
    known = {k: v for k, v in traits.items() if v not in (None, "unknown", [])}
    return {"known": bool(known), "traits": traits, "evidence": evidence,
            "struct_keys": list(struct.keys()), "copy_fields": _copy_fields(struct),
            "scene_fields": _scene_fields(struct), "reason": "explicit_fields_only"}


def _requirements(brief: dict) -> dict:
    req = brief.get("structure_requirements") or {}
    return {
        "mode": req.get("mode") or "any",
        "distinct_scenes": req.get("distinct_scenes"),
        "before_after": req.get("before_after"),
        "subject": req.get("subject") or "unknown",
        "text_density": req.get("text_density") or "unknown",
        "product_closeup": req.get("product_closeup"),
        "narrative_order": req.get("narrative_order") or [],
    }


def _slot_assignment(brief: dict, caps: dict) -> list[dict]:
    """只把叙事职责挂到源结构已有字段/图组；找不到就留空待人工确认。"""
    struct_fields = caps.get("scene_fields") or []
    copy_fields = caps.get("copy_fields") or []

    def pick(*markers: str) -> str:
        for field in struct_fields:
            if any(m in field for m in markers):
                return field
        return ""

    groups = []
    scenes = caps["traits"].get("distinct_scenes")
    if caps["traits"].get("mode") == "grid" and scenes:
        groups = [f"共现组{i + 1}" for i in range(min(scenes, 9))]
    out = []
    for role in brief.get("narrative_roles") or []:
        slot = ""
        if role in ("hook", "cta"):
            slot = copy_fields[0] if copy_fields else ""
        elif role == "subject":
            slot = pick("主体", "人物", "画面")
        elif role == "product":
            slot = pick("产品", "商品", "细节", "特写") or pick("主体")
        elif role == "scene":
            slot = pick("场景", "背景", "环境")
        elif role == "detail":
            slot = pick("细节", "特写", "局部")
        elif role == "contrast":
            slot = pick("对比", "前后") or pick("场景")
        target = "field" if slot else ("group" if groups and role not in ("hook", "cta") else "unassigned")
        out.append({"role": role, "slot": slot or (groups[0] if target == "group" else ""),
                    "target": target})
    return out


def match_brief(brief: dict, cluster: dict) -> dict:
    caps = extract_capabilities(cluster)
    req = _requirements(brief)
    traits = caps.get("traits") or {}
    conflicts: list[dict] = []
    soft: list[dict] = []
    unknown: list[str] = []
    fallbacks: list[str] = []

    mode = traits.get("mode") or "unknown"
    if req["mode"] != "any":
        if mode == "unknown":
            unknown.append("mode")
        elif mode != req["mode"]:
            conflicts.append({"trait": "mode", "required": req["mode"], "observed": mode})

    subject = traits.get("subject") or "unknown"
    if req["subject"] not in ("unknown", "mixed"):
        if subject == "unknown":
            unknown.append("subject")
        elif req["subject"] != subject and not (req["subject"] == "person_wearing" and subject == "mixed"):
            conflicts.append({"trait": "subject", "required": req["subject"], "observed": subject})

    closeup = traits.get("product_closeup")
    if req["product_closeup"] is True:
        if closeup is False:
            soft.append({"trait": "product_closeup", "required": True, "observed": False})
            fallbacks.append("源结构无产品特写槽位，需改用主体佩戴或场景化表达")
        elif closeup is None:
            unknown.append("product_closeup")

    scenes = traits.get("distinct_scenes")
    if req["distinct_scenes"]:
        if scenes is None:
            unknown.append("distinct_scenes")
        elif scenes < int(req["distinct_scenes"]):
            soft.append({"trait": "distinct_scenes", "required": req["distinct_scenes"], "observed": scenes})
            fallbacks.append(f"场景数从 {req['distinct_scenes']} 降到 {scenes}，需确认是否保留核心锚点")

    before = traits.get("before_after")
    if req["before_after"] is True:
        if before is True:
            pass
        elif before is None:
            unknown.append("before_after")
        else:
            soft.append({"trait": "before_after", "required": True, "observed": False})
            fallbacks.append("把前后对比改成文案层的今昔对照，画面不做双场景")

    density = traits.get("text_density")
    if req["text_density"] != "unknown":
        if density == "unknown":
            unknown.append("text_density")
        elif density != req["text_density"]:
            soft.append({"trait": "text_density", "required": req["text_density"], "observed": density})

    if req["narrative_order"]:
        soft.append({"trait": "narrative_order", "required": req["narrative_order"],
                     "observed": "按源字段重排"})
        fallbacks.append("叙事顺序按源结构字段顺序重排，需确认钩子仍在前")

    if conflicts:
        status = "mismatch"
    elif unknown:
        status = "unknown"
    elif soft:
        status = "possible"
    else:
        status = "fit"

    return {
        "cluster_id": cluster.get("cluster_id"),
        "category": cluster.get("category") or cluster.get("resolved_category"),
        "match_level": cluster.get("match_level") or "",
        "sample_n": cluster.get("sample_n"),
        "capabilities": caps,
        "requirements": req,
        "conflicts": conflicts,
        "soft_conflicts": soft,
        "unknown": unknown,
        "fallbacks": fallbacks,
        "slot_assignment": _slot_assignment(brief, caps) if caps.get("known") else [],
        "status": status,
    }


def rank(briefs: list[dict], candidates: list[dict], *, locked_brief: str = "") -> dict:
    """对所有 (brief, cluster) 组合打分；不做黑箱概率，只给可解释排序键。"""
    rows = []
    usable = [b for b in briefs if b.get("status") in ("executable", "needs_review")]
    if locked_brief:
        usable = [b for b in usable if b.get("brief_id") == locked_brief]
    for brief in usable:
        for cluster in candidates:
            verdict = match_brief(brief, cluster)
            order = {"fit": 0, "possible": 1, "unknown": 2, "mismatch": 3}[verdict["status"]]
            rows.append({
                "brief_id": brief.get("brief_id"),
                "brief_status": brief.get("status"),
                "cluster_id": cluster.get("cluster_id"),
                "source_category": cluster.get("category") or cluster.get("resolved_category"),
                "match_level": cluster.get("match_level") or "",
                "sample_n": int(cluster.get("sample_n") or 0),
                "status": verdict["status"],
                "conflicts": verdict["conflicts"],
                "soft_conflicts": verdict["soft_conflicts"],
                "unknown": verdict["unknown"],
                "fallbacks": verdict["fallbacks"],
                "slot_assignment": verdict["slot_assignment"],
                "capabilities": verdict["capabilities"],
                "sort_key": [order, len(verdict["conflicts"]), len(verdict["soft_conflicts"]),
                             len(verdict["unknown"]),
                             1 if cluster.get("is_heavy_clone") else 0,
                             0 if verdict["match_level"] == "exact" else 1,
                             -float(cluster.get("quality_score") or 0.0),
                             -int(cluster.get("sample_n") or 0)],
            })
    rows.sort(key=lambda r: tuple(r["sort_key"]))
    best = rows[0] if rows and rows[0]["status"] in ("fit", "possible", "unknown") else None
    return {
        "pairs": rows[:30],
        "recommended": best,
        "n_fit": sum(1 for r in rows if r["status"] == "fit"),
        "n_mismatch": sum(1 for r in rows if r["status"] == "mismatch"),
        "locked_brief": locked_brief or None,
        "score_kind": "heuristic",
        "rule_version": "structure-match-v1",
    }


# --------------------------------------------------------------------- 内容验收
def content_check(forge: dict, brief: dict, *, product_name: str = "",
                  event_title: str = "") -> dict:
    """改写后的独立内容验收：不替代同构校验，也不冒充语义人工审核。"""
    result = forge.get("result") or {}
    struct = result.get("struct") if isinstance(result.get("struct"), dict) else {}
    example = str(result.get("example") or "")
    text = example + "\n" + "\n".join(str(v or "") for v in struct.values())
    positive_struct = "\n".join(
        str(v or "") for k, v in struct.items()
        if not re.search(r"规避|禁止", str(k))
    )
    neg_re = re.compile(r"(?:不出现|不得出现|禁止出现|禁止|不写|不含|不强调|不承诺|无|非)[^。；;\n，,\"”]{0,18}")
    positive_text = neg_re.sub("", positive_struct if struct else example)
    checks: list[dict] = []

    anchors = brief.get("must_include") or brief.get("hotspot_anchors") or []
    hits = [a for a in anchors if a and a in text]
    missing = [a for a in anchors if a not in hits]
    checks.append({"name": "热点锚点落地", "passed": bool(anchors) and not missing,
                   "detail": "命中：" + "、".join(hits) + (("；缺失：" + "、".join(missing)) if missing else ""),
                   "kind": "rule"})

    avoid = [a for a in (brief.get("avoid") or []) if a and a in positive_text]
    checks.append({"name": "禁止元素", "passed": not avoid,
                   "detail": "命中禁止项：" + "、".join(avoid) if avoid else "未命中禁止项", "kind": "rule"})

    banned = [
        w for w in ("会爆", "必爆", "保证会爆", "爆款保证", "效果保证", "保证有效", "稳赚", "一定火", "CTR 提升", "销量翻倍")
        if w in positive_text
    ]
    checks.append({"name": "效果承诺", "passed": not banned,
                   "detail": "命中：" + "、".join(banned) if banned else "无效果承诺", "kind": "rule"})

    claims = sorted({m.group(0) for m in CLAIM_RE.finditer(positive_text)})
    checks.append({"name": "未验证数据表述", "passed": not claims,
                   "detail": "出现销量/排名等表述：" + "、".join(claims) if claims else "无",
                   "kind": "rule"})

    product_hint = product_name or ""
    product_seen = bool(product_hint) and product_hint in text
    checks.append({"name": "商品角色可识别",
                   "passed": product_seen or not product_hint,
                   "detail": (f"商品「{product_hint}」{'出现' if product_seen else '未出现，需人工确认是否纯氛围图'}"
                              if product_hint else "未提供商品名，需人工确认商品在画面中的角色"),
                   "kind": "rule" if product_hint else "semantic_pending"})

    duplicates = [x for x in (brief.get("colors") or []) if x and x in text]
    checks.append({"name": "色场与提案一致（弱校验）", "passed": True,
                   "detail": "命中色场：" + "、".join(duplicates) if duplicates else "未出现具体色名，不判定",
                   "kind": "semantic_pending"})

    hard_failed = [c for c in checks if c["kind"] == "rule" and not c["passed"]
                   and c["name"] in ("禁止元素", "效果承诺", "未验证数据表述")]
    soft_failed = [c for c in checks if c["kind"] == "rule" and not c["passed"]
                   and c["name"] in ("热点锚点落地", "商品角色可识别")]
    if hard_failed:
        status = "fail"
    elif soft_failed:
        status = "needs_review"
    else:
        status = "pass"

    structure_passed = bool((forge.get("verdict") or {}).get("passed")
                            or forge.get("status") == "adapted")
    ready = (structure_passed and status == "pass"
             and brief.get("status") == "executable"
             and not (brief.get("warnings") or []))
    return {
        "content_status": status,
        "generation_ready": ready,
        "checks": checks,
        "coverage": {
            "structure": "仅显式格位/键序关系（validate_source_structure 口径）",
            "content": "锚点/禁止项/效果承诺/数据表述为规则校验；语义自然度与画面一致性需人工确认",
        },
        "event_title": event_title,
        "fingerprint": content_fingerprint(brief, struct, example),
    }


def content_fingerprint(brief: dict, struct: dict, example: str) -> str:
    payload = {
        "brief_id": brief.get("brief_id"),
        "anchor": brief.get("hotspot_anchors"),
        "avoid": brief.get("avoid"),
        "struct": struct,
        "example": example,
    }
    import hashlib  # noqa: PLC0415

    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

"""热点 → 类目映射：两段式 LLM + 六维召回 + 融合。

流程（对齐 DR ``tools_map.map_events``）
----------------------------------------
::

    ① 路由（LLM）：事件 → 最多 10 个 L1 + 商业词 + 视觉元素 + 六维意图
    ② 词面召回：路由命中 L1 的叶子里做加权词面召回
    ③ 加载画像：候选类目的六维画像（已预热，毫秒级）
    ④ 短名单：按画像分/词面分排序，词面并集补齐（最多 35 个）
    ⑤ 精选（LLM）：候选 + 画像 → 选 0–3 个，给 relevance/support_dims/profile_refs/action
    ⑥ 融合：relevance 与六维基础分比对，分歧 ≥2 档保留规则值并标人审
    ⑦ 校验：有画像时必须有可审计支撑，否则丢弃

纪律
----
- 「宁缺毋滥」：都不合适就返回空，不硬凑推荐。
- ``base_score`` 只是库内六维重合，**不是投放效果证据**。
- 跨类目禁 reuse；同一事件同一 L1 最多 2 个，优先覆盖不同 L1。
- 阻断事件不进入映射（只在 ``borrowable=True`` 上做）。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import category_catalog
import category_profile
import datalink
import hotspot_db as db
import llm_config
import map_recall
DIMS = map_recall.DIMS
#: 节点维度里「没有明确节点」的各种写法：这些不该当作有效证据展示
_NODE_EMPTY = {"", "无", "无明确节点", "无节点", "非节点", "暂无", "未知", "-", "—", "不适用"}


# --------------------------------------------------------------------- 精选结果缓存
_SELECT_CACHE = None


def _select_cache():
    """懒加载 map_select_cache 模块（脚本目录不是包，按文件路径加载）。"""
    global _SELECT_CACHE
    if _SELECT_CACHE is not None:
        return _SELECT_CACHE
    import importlib.util
    cached = sys.modules.get("map_select_cache")
    if cached is not None and hasattr(cached, "load_selection"):
        _SELECT_CACHE = cached
        return cached
    path = Path(__file__).resolve().parent / "map_select_cache.py"
    spec = importlib.util.spec_from_file_location("map_select_cache", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["map_select_cache"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _SELECT_CACHE = mod
    return mod


def _cache_load(messages: list[dict], namespace: object) -> Any | None:
    """命中缓存则返回缓存值；未命中返回 None。

    缓存里存的是「已经解析并清洗后的结构」，与具体用途无关：
    路由存 ``{event_id: {...}}``，精选存 ``[{"matches": [...]}]``。
    """
    try:
        cached = _select_cache().load_selection(messages, namespace)
    except Exception:  # noqa: BLE001 —— 缓存是加速手段，任何异常都降级为不走缓存
        return None
    if not isinstance(cached, dict):
        return None
    return cached.get("value")


def _cache_save(messages: list[dict], namespace: object, value: Any) -> None:
    try:
        _select_cache().save_selection(messages, namespace, {"value": value})
    except Exception:  # noqa: BLE001
        return


def _select_cache_load(messages: list[dict], namespace: object) -> list[dict] | None:
    """精选结果（``[{...matches...}]``）的兼容读取。"""
    value = _cache_load(messages, namespace)
    return value if isinstance(value, list) else None


def _select_cache_save(messages: list[dict], namespace: object,
                       picked: list[dict]) -> None:
    _cache_save(messages, namespace, picked)


def _flush_results(root: Path, day: str, form: int,
                   reused: list[dict], results: list[dict]) -> None:
    """把「复用的历史结果 + 本次已完成的结果」经 SQLite 事务原子写回（零锁文件）。"""
    db.save_mappings(day, list(reused) + list(results), form=int(form),
                     replace_all=True, root=root)


ROUTE_BATCH = int(os.environ.get("DR_MAP_ROUTE_BATCH", "8"))
ROUTE_TOP_N = 10
MAX_MATCHES = 3
MIN_RELEVANCE = 0.5
#: 送进精选的候选上限。DR 默认 30，但每带一个六维画像约 800 字符，
#: 30 个就是 2.4 万字符——DeepSeek 推理模型的 reasoning 会吃掉大部分额度，
#: 实测 20 个（约 9.5k token 输入）是能稳定出 JSON 的平衡点。
SELECT_LIMIT = int(os.environ.get("DR_MAP_SELECT_LIMIT", "20"))
#: 每处理多少条事件落盘一次。取值权衡：太小会频繁整文件重写，
#: 太大则进程被杀时丢得多。5 条约 2 分钟，是「丢得起」与「写得少」的折中。
FLUSH_EVERY = max(1, int(os.environ.get("DR_MAP_FLUSH_EVERY", "5")))

# --------------------------------------------------------------------- LLM
def _llm() -> tuple[str, str, str]:
    """LLM 接入：与判定、解析共用 ``llm_config`` 的解析链。"""
    base, key = llm_config.require()
    model = (os.environ.get("DR_MAP_MODEL") or "").strip() or llm_config.model_name()
    return base, key, model


def _chat(messages: list[dict], *, timeout: int = 300) -> str:
    """一次补全。**不传 max_tokens**：由模型自行决定输出长度。"""
    import urllib.request

    base, key, model = _llm()
    body = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions", data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(f"LLM 错误：{payload['error']}")
    choice = ((payload or {}).get("choices") or [{}])[0] or {}
    content = (choice.get("message") or {}).get("content")
    if not content:
        raise RuntimeError(f"LLM 返回空 content（finish={choice.get('finish_reason')}）")
    return str(content)


def _parse_array(text: str) -> list[dict]:
    """抠出 JSON 数组（容忍围栏与前后废话）。"""
    import re as _re

    raw = str(text or "").strip()
    fence = _re.search(r"```(?:json)?\s*(.+?)\s*```", raw, _re.S)
    if fence:
        raw = fence.group(1)
    start = raw.find("[")
    if start < 0:
        raise ValueError("输出里没有 JSON 数组")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                parsed = json.loads(raw[start:i + 1])
                if not isinstance(parsed, list):
                    raise ValueError("输出的不是数组")
                return parsed
    raise ValueError("JSON 数组不完整")


# --------------------------------------------------------------------- 提示词
ROUTE_SYSTEM = (
    "你是朋友圈广告的类目路由器。任务：判断一条热点事件可能落到哪些一级类目（L1），"
    "并提炼商业词，供后续精确匹配使用。\n"
    "要求：\n"
    "1. l1 只能从给定列表中选择，按相关度选最多 10 个；允许少于 10 个，不要凑数。\n"
    "2. 不要因为出现明星/赛事/影视就只选娱乐或体育，要看它能不能落到具体商品场景。\n"
    "3. commercial_terms 给 3–6 个“商品/场景”词（如 婚礼、珠宝、项链、礼服、摄影），"
    "不要给情绪词或抽象词。\n"
    "4. elements 给 2–4 个事件里可直接借用的视觉元素（如 头纱、珍珠配饰、红毯）。\n"
    "5. commercial_intent 给事件六维（每维最多 3 个短语）：\n"
    "   - 目标人群：优先从 [泛人群, 精致生活人群, 家庭用户, 年轻人, 女性, 男性, 上班族] 中选；\n"
    "   - 情绪心理触发：优先从 [审美愉悦, 实用主义, 利益诱惑, 权威信任, 安全感, 社交面子,"
    " 食欲诱惑, 治愈向往] 中选；\n"
    "   - 场景：给出具体消费或使用场景（如 居家餐桌, 观赛聚会, 通勤穿搭, 室内家居）；\n"
    "   - 卖点：优先从 [品质保证, 便捷高效, 价格优惠, 功能强大, 专业, 安全健康, 明星同款] 中选；\n"
    "   - 节点类型：有明确时令/促销时才给，无依据必须留空 []，不得脑补节日；\n"
    "   - 商品机会：给出 2–3 个可直接转化的具体商品品类词。\n"
    "6. 只输出 JSON 数组：[{\"event_id\":\"…\",\"l1\":[\"…\"],\"commercial_terms\":[\"…\"],"
    "\"elements\":[\"…\"],\"commercial_intent\":{六维},\"why\":\"一句话\"}]，不要解释文字。"
)

SELECT_SYSTEM = (
    "你是朋友圈广告的类目匹配器。任务：判断一条热点事件能自然落到候选里的哪些真实叶子类目。"
    "只能从该事件的 candidates 中选择，不得自造、拼接或改层级。"
    "宁缺毋滥：都不合适就返回空数组。"
    "C端转化准入：必须具备自然的C端消费者购买或体验动机；对于纯企业内部座次排名/B端财报、"
    "宏观统计年鉴、刑事诈骗立案等缺乏C端正向消费场景的事件，不得仅凭字面重合给高分。"
    "relevance 分档：0.9=事件核心元素就是该类目的商品或场景；0.7=能自然结合，一句话可解释；"
    "0.5=需要额外创作才能成立；低于 0.5 不要输出。"
    "若多个一级类目都成立，同一事件最多从同一 L1 选 2 个，优先覆盖不同 L1。"
    "commercial_terms 只是检索用的商业词，不是事件事实；"
    "reason 只能引用标题/摘要里真实出现的人、物、场景，不得凭空造物件。"
    "action 必须针对该类目写出具体可执行的广告借势动作。"
    "候选带 profile 时，support_dims 至少 1 个，profile_refs 只能引用该 profile 里的 ref，"
    "action 只能改文案/场景/情绪外壳，不得改格位、骨架或字段。"
    "输出严格 JSON 数组：[{\"event_id\":\"…\",\"matches\":[{\"candidate_id\":1,\"relevance\":0.7,"
    "\"support_dims\":[\"场景\"],\"profile_refs\":[\"场景:0\"],\"action\":\"…\",\"reason\":\"…\"}]}]，"
    "每个事件最多 3 个，不要解释文字。"
)


def _prompt_profile(profile: dict) -> dict[str, Any] | None:
    """给前端展示的紧凑画像（与 DR ``map_matching.prompt_profile`` 同口径）。

    ``ref`` 是后续可校验的唯一引用：前端拿 ``profile_refs`` 里的 ref
    去 ``dimensions[dim].values`` 里找对应值，就能展示「这条匹配靠哪些证据」。
    画像不可用时返回 None（前端据此显示「仅类目名」）。
    """
    if not profile or not profile.get("available"):
        return None
    dimensions: dict[str, Any] = {}
    for dim in DIMS:
        payload = (profile.get("dimensions") or {}).get(dim) or {}
        values = payload.get("values") or []
        if dim == "节点类型":
            values = [v for v in values
                      if str(v.get("value")) not in _NODE_EMPTY]
        dimensions[dim] = {
            "source": payload.get("source"),
            "coverage": payload.get("coverage"),
            "values": [
                {"ref": f"{dim}:{idx}", "value": row.get("value"),
                 "ratio": row.get("ratio")}
                for idx, row in enumerate(values[:3])
            ],
        }
    return {
        "sample_n": profile.get("sample_n"),
        "n_clusters": profile.get("n_clusters"),
        "profile_version": profile.get("profile_version"),
        "dimensions": dimensions,
    }


def _route_payload(chunk: list[dict]) -> list[dict]:
    return [{"event_id": e.get("event_id"),
             "title": str(e.get("title") or "")[:80],
             "summary": str(e.get("summary") or "")[:160],
             "keywords": (e.get("keywords") or [])[:5],
             "heat": e.get("heat_percentile"),
             "cate_name": e.get("cate_name")} for e in chunk]


def _route_messages(chunk: list[dict], l1_rows: list[dict]) -> list[dict]:
    tree = "\n".join(f"- {row['l1']}（{row['n_leaves']}）" for row in l1_rows)
    return [
        {"role": "system", "content": ROUTE_SYSTEM},
        {"role": "user", "content": "可选一级类目（括号内为叶子数）：\n" + tree
                                   + "\n\n事件：\n" + json.dumps(_route_payload(chunk), ensure_ascii=False)},
    ]


def _select_messages(event: dict, candidates: list[dict]) -> list[dict]:
    """精选提示词。候选带画像时附 ref，便于事后校验引用是否真实。"""
    rows = []
    for idx, cand in enumerate(candidates, 1):
        profile = cand.get("_profile") or {}
        compact = map_recall.prompt_profile(profile) if profile.get("available") else None
        rows.append({
            "candidate_id": idx,
            "category": cand.get("category_key"),
            "template_count": cand.get("template_count"),
            "base_score": cand.get("base_score"),
            "sample_summaries": (cand.get("sample_summaries") or [])[:2],
            "profile": compact,
        })
    payload = {"event_id": event.get("event_id"),
               "title": str(event.get("title") or "")[:100],
               "summary": str(event.get("summary") or "")[:220],
               "keywords": (event.get("keywords") or [])[:6],
               "commercial_terms": event.get("_terms") or [],
               "elements": event.get("_elements") or [],
               "candidates": rows}
    return [
        {"role": "system", "content": SELECT_SYSTEM},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ]


# --------------------------------------------------------------------- 主流程
def map_events(root: Path, day: str, *, form: int = 2277,
               parallel: int = 3, limit: int = 0,
               incremental: bool = True,
               progress=None) -> dict[str, Any]:
    """对某日已判定为可借势的事件做类目映射，写入 ``hotspot.db``。"""
    started = time.monotonic()
    day = day.replace("-", "").strip()
    events = db.get_events(day, root=root)
    analysis = {str(r.get("event_id")): r for r in db.get_analysis(day, root=root)}
    scope = [e for e in events if (analysis.get(str(e.get("event_id"))) or {}).get("borrowable")]
    # 增量模式（默认）：跳过已映射的事件，只补新的。
    reused: list[dict] = []
    if incremental:
        existing = {str(r.get("event_id")): r for r in db.get_mappings(day, form=int(form), root=root)}
        keep = [e for e in scope if str(e.get("event_id")) in existing]
        reused = [existing[str(e.get("event_id"))] for e in keep]
        scope = [e for e in scope if str(e.get("event_id")) not in existing]
    if limit > 0:
        scope = scope[:limit]
    if not scope:
        return {"ok": True, "day": day, "n_events": 0, "n_reused": len(reused),
                "n_mapped": sum(1 for r in reused if r.get("matches")),
                "message": "全部可借势事件都已映射，无需重跑"}

    def tick(pct: float, stage: str) -> None:
        if progress:
            progress(pct, stage)

    tick(1, "加载类目目录")
    catalog = category_catalog.load(int(form))
    all_rows = catalog.get("categories") or []
    l1_rows, by_l1 = category_catalog.l1_index(catalog)
    known_l1 = {r["l1"] for r in l1_rows}

    # ① 路由
    tick(2, f"路由 {len(scope)} 个事件的 L1")
    routed: dict[str, dict] = {}
    route_failures: list[str] = []
    chunks = [scope[i:i + ROUTE_BATCH] for i in range(0, len(scope), ROUTE_BATCH)]

    def run_route(chunk: list[dict]) -> dict[str, dict]:
        route_msgs = _route_messages(chunk, l1_rows)
        # 路由结果也缓存：它是 LLM 生成的，同一批事件每次措辞可能不同，
        # 而它的输出（commercial_terms / elements）会进入精选提示词，
        # 不缓存的话精选阶段的输入每次都变，精确缓存永远命中不了。
        route_ns = [{"kind": "route", "n_l1": len(l1_rows)}]
        cached_route = _cache_load(route_msgs, route_ns)
        if cached_route is not None:
            return cached_route
        rows = _parse_array(_chat(route_msgs))
        out: dict[str, dict] = {}
        for row in rows:
            if not isinstance(row, dict) or not row.get("event_id"):
                continue
            l1 = [str(x) for x in (row.get("l1") or []) if str(x) in known_l1][:ROUTE_TOP_N]
            intent = row.get("commercial_intent") or row.get("intent") or {}
            out[str(row["event_id"])] = {
                "l1": l1,
                "terms": [str(x)[:10] for x in (row.get("commercial_terms") or [])][:6],
                "elements": [str(x)[:12] for x in (row.get("elements") or [])][:4],
                "intent": {d: [str(v)[:16] for v in (intent.get(d) or [])][:3] for d in DIMS},
                "why": str(row.get("why") or "")[:120],
            }
        if out:
            _cache_save(route_msgs, route_ns, out)
        return out

    with ThreadPoolExecutor(max_workers=max(1, min(parallel, 4))) as pool:
        futures = {pool.submit(run_route, c): c for c in chunks}
        for fut in as_completed(futures):
            chunk = futures[fut]
            try:
                routed.update(fut.result())
            except Exception as exc:  # noqa: BLE001 —— 单批失败继续
                route_failures.append(f"{type(exc).__name__}: {exc}")
            tick(2 + 16 * len(routed) / max(len(scope), 1), f"路由 {len(routed)}/{len(scope)}")

    # ② 逐事件：词面召回 → 画像 → 短名单 → 精选
    tick(20, "召回候选并加载画像")
    results: list[dict] = []
    validate_dropped = 0
    no_match = 0
    cache_hits = 0
    cache_saves = 0
    for idx, event in enumerate(scope, 1):
        eid = str(event.get("event_id"))
        route = routed.get(eid) or {}
        terms = route.get("terms") or []
        lexical = map_recall.lexical_recall(event, all_rows, top_k=map_recall.LEXICAL_LIMIT,
                                            extra_terms=terms)
        # 候选类目画像（预热后毫秒级；未命中时 allow_build=False 降级）
        candidate_keys = {str(r.get("category_key")) for r in lexical}
        for l1 in (route.get("l1") or [])[:10]:
            for row in (by_l1.get(l1) or [])[: map_recall.PER_L1_MAX]:
                candidate_keys.add(str(row.get("category_key")))
        profiles = {key: category_profile.get(int(form), key, allow_build=False)
                    for key in candidate_keys}
        chosen, trace = map_recall.shortlist(all_rows, by_l1, route, profiles, lexical)
        for cand in chosen:
            cand["_profile"] = profiles.get(str(cand.get("category_key"))) or {}

        if not chosen:
            no_match += 1
            results.append({"event_id": eid, "template_id": int(form),
                            "matches": [], "status": "no_match", "map_status": "no_match",
                            "recall": {k: trace[k] for k in ("route_l1", "n_profile")}})
            continue

        event["_terms"] = terms
        event["_elements"] = route.get("elements") or []
        subset = chosen[:SELECT_LIMIT]
        msgs = _select_messages(event, subset)
        # 先查精确输入缓存：同一事件 + 同一批候选 + 同一模型，24 小时内直接复用。
        # 单条 LLM 精选实测约 25 秒，36 条要 15 分钟——不缓存的话每轮都要重付这笔成本，
        # 而例行任务每小时都会补跑，永远追不上缺口。
        namespace = [{
            "template_id": int(form),
            "profile_versions": [
                str((c.get("_profile") or {}).get("profile_version")
                    or c.get("profile_version") or "")
                for c in subset
            ],
        }]
        picked: list[dict] = []
        cached = _select_cache_load(msgs, namespace)
        if cached is not None:
            picked = cached
            cache_hits += 1
        else:
            try:
                picked = _parse_array(_chat(msgs))
            except Exception as exc:  # noqa: BLE001
                route_failures.append(f"select {eid}: {type(exc).__name__}: {exc}")
                picked = []
            # 只有结构完整的结果才写缓存，避免把错误固化 24 小时
            if picked and isinstance(picked[0], dict) and "matches" in picked[0]:
                _select_cache_save(msgs, namespace, picked)
                cache_saves += 1

        matches: list[dict] = []
        row = picked[0] if picked and isinstance(picked[0], dict) else {}
        for m in (row.get("matches") or [])[:MAX_MATCHES]:
            try:
                cid = int(m.get("candidate_id"))
            except (TypeError, ValueError):
                continue
            if not (1 <= cid <= len(subset)):
                continue
            cand = subset[cid - 1]
            profile = cand.get("_profile") or {}
            errors = map_recall.validate_match(m, profile)
            if errors:
                validate_dropped += 1
                continue
            relevance = float(m.get("relevance") or 0)
            if relevance < MIN_RELEVANCE:
                continue
            fused, review = map_recall.fuse_relevance(relevance, cand.get("base_score"))
            matches.append({
                "category_key": cand.get("category_key"),
                "category_raw": cand.get("category_raw"),
                "l1": cand.get("l1"),
                "relevance": round(fused, 3),
                "relevance_raw": round(relevance, 3),
                "needs_review": review,
                "support_dims": [str(x) for x in (m.get("support_dims") or []) if str(x) in DIMS],
                "profile_refs": [str(x) for x in (m.get("profile_refs") or [])],
                "action": str(m.get("action") or "")[:200],
                "reason": str(m.get("reason") or "")[:200],
                "template_count": cand.get("template_count"),
                "base_score": cand.get("base_score"),
                "lexical_score": cand.get("lexical_score"),
                "recall_source": cand.get("recall_source"),
                # 画像来源与摘要是「这条匹配有多少证据」的关键信息：
                #   vlm  = 有 VLM 画像，匹配度与证据可核实
                #   none = 只有类目名，匹配度只靠词面，结论强度弱
                # 缺这两个字段时前端只能显示「仅类目名」，等于把所有匹配都降级了。
                "profile_source": "vlm" if profile.get("available") else "none",
                "profile_summary": _prompt_profile(profile),
                "profile_version": profile.get("profile_version") or "",
            })

        # 同一 L1 最多 2 个，优先覆盖不同 L1
        capped: list[dict] = []
        per_l1: dict[str, int] = {}
        for m in sorted(matches, key=lambda x: -x["relevance"]):
            l1 = str(m.get("l1") or "")
            if per_l1.get(l1, 0) >= 2:
                continue
            per_l1[l1] = per_l1.get(l1, 0) + 1
            capped.append(m)
        matches = capped[:MAX_MATCHES]
        if not matches:
            no_match += 1

        results.append({
            "event_id": eid,
            "template_id": int(form),
            "title": event.get("title"),
            "status": "mapped" if matches else "no_match",
            "map_status": "mapped" if matches else "no_match",
            "route": {"l1": route.get("l1") or [], "why": route.get("why") or "",
                      "terms": terms, "elements": route.get("elements") or []},
            "intent": route.get("intent") or {},
            "matches": matches,
            "recall": {k: trace[k] for k in ("route_l1", "expanded", "per_l1",
                                             "n_profile", "n_profile_unavailable")},
        })
        if idx % 3 == 0 or idx == len(scope):
            tick(20 + 75 * idx / max(len(scope), 1), f"映射 {idx}/{len(scope)}")
        # 分批落盘：每处理 5 条就把已完成的结果写回。
        # 单条 LLM 精选约 25 秒，一轮 36 条要 15 分钟；如果不中途落盘，
        # 进程被杀/超时 = 本轮全部白跑（线上表现就是「每轮只前进几条」）。
        # 注意：全量重跑时 reused 为空，但**已产出的 results 必须累积**，
        # 否则每次 flush 都会用「只有最新几条」覆盖整个文件，历史全丢。
        if idx % FLUSH_EVERY == 0:
            _flush_results(root, day, int(form), reused, results)

    # ③ 落盘：把「本次新映射的」与「复用的历史结果」合并写回 SQLite
    _flush_results(root, day, int(form), reused, results)
    merged = list(reused) + results
    manifest = {
        "schema_version": "category-map-v1",
        "date": day,
        "template_id": int(form),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        # 本轮新映射的事件数（增量模式下远小于累计）
        "n_events": len(scope),
        "n_reused": len(reused),
        # 累计口径：复用的 + 本次的，前端指标带要看这个
        "n_total_mapped": sum(1 for r in merged if r.get("matches")),
        "n_mapped": sum(1 for r in results if r.get("matches")),
        "n_no_match": no_match,
        "n_validate_dropped": validate_dropped,
        "n_route_failures": len(route_failures),
        "route_failures": route_failures[:5],
        "incremental": bool(incremental),
        "cache_hits": cache_hits,
        "cache_saves": cache_saves,
        "elapsed_s": round(time.monotonic() - started, 1),
    }
    db.set_map_manifest(day, manifest, form=int(form), root=root)
    db.set_map_error(day, "", root=root)

    # ④ 回写热点 manifest 的映射指标（前端指标带直接消费）
    hm = db.get_day_manifest(day, root=root)
    if hm:
        metrics = dict(hm.get("metrics") or {})
        cats = {m["category_key"] for r in merged for m in (r.get("matches") or [])}
        metrics.update({
            "n_mapped_events": manifest["n_total_mapped"],
            "n_mappings": sum(len(r.get("matches") or []) for r in merged),
            "n_categories": len(cats),
            "n_no_match": no_match,
        })
        hm["metrics"] = metrics
        hm["map_generated_at"] = manifest["generated_at"]
        db.save_day_manifest(day, hm, root=root)

    tick(100, "映射完成")
    return {"ok": True, "day": day, **manifest}


def main() -> int:
    """命令行入口：``--date`` 跑映射，``--read`` 读结果，``--limit`` 限制条数。"""
    import argparse

    ap = argparse.ArgumentParser(description="热点 → 类目映射")
    ap.add_argument("--date", default="", help="YYYYMMDD，默认今天")
    ap.add_argument("--form", type=int, default=2277)
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0=全部）")
    ap.add_argument("--parallel", type=int, default=3)
    ap.add_argument("--read", default="", help="只读某日结果，不执行映射")
    args = ap.parse_args()

    root = datalink.platform_root()
    day = (args.read or args.date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")

    if args.read:
        rows = db.get_mappings(day, form=int(args.form), root=root)
        print(json.dumps({"ok": True, "day": day, "n_events": len(rows),
                          "items": rows}, ensure_ascii=False), flush=True)
        return 0

    try:
        result = map_events(root, day, form=int(args.form),
                            parallel=int(args.parallel), limit=int(args.limit))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "code": "E05",
                          "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

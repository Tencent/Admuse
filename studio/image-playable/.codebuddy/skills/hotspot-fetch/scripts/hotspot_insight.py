"""爆点解析：把热点拆成有来源的事实 → 机制 → 符号 → 类目借势链 → 创意方案。

设计（对齐 DR ``dr-hotspot-insight``）
--------------------------------------
::

    ① prepare（确定性）：事件 + 判定 + 已映射类目 + **带 source_id 的可信来源包**
    ② 阶段 1（LLM）：共享证据 —— facts / mechanisms / symbols / visual_elements
    ③ 阶段 2（LLM）：类目借势链 —— category_plays + 0–3 个差异化方案（briefs）
    ④ 校验：引用必须在来源集合内、禁效果承诺、视觉观察需能力声明
    ⑤ 落盘：insight.json + 派生 creative_context / forge_brief

纪律（违反即拒收）
------------------
- ``facts.evidence_refs`` 只能引用 ``trusted=true`` 的来源；**评论不能证明事件事实**。
- 推断写 ``mechanisms/symbols`` 并标 ``uncertainty``，不得写成「事件就是这样」。
- 没有视觉观察能力时 ``visual_elements.kind`` 只能用 ``text_described`` 或 ``proposed``。
- 没有评论时不得写「网友普遍认为」。
- 禁「会爆/保证有效/CTR 提升」等效果承诺（``BANNED_CLAIMS``）。
- 数字只能来自工具，不得自造。

为什么分两次 LLM 调用
---------------------
合并成一次时 prompt 太大（事件 + 来源包 + 类目 + 方案要求），
DeepSeek 的 reasoning 会把输出挤掉；拆开后每次只解决一个问题，稳定得多。
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html as _html
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import llm_config


def _db():
    cached = sys.modules.get("hotspot_db")
    if cached is not None and hasattr(cached, "connect_hotspot"):
        return cached
    import importlib.util

    path = Path(__file__).resolve().parent / "hotspot_db.py"
    spec = importlib.util.spec_from_file_location("hotspot_db", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["hotspot_db"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _datalink():
    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "platform_root"):
        return cached
    import importlib.util

    path = Path(__file__).resolve().parent / "datalink.py"
    spec = importlib.util.spec_from_file_location("datalink", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["datalink"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod

DIMS = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")
MAX_BRIEFS = 3

#: 效果承诺黑名单：命中即拒收
BANNED_CLAIMS = (
    "会爆", "必爆", "保证会爆", "爆款保证", "效果保证", "保证有效", "保证爆单",
    "保证销量", "保证转化", "稳赚", "一定火", "必然会火", "必然爆", "CTR 提升", "提升CTR",
)
#: 未经验证的产品声明（销量/排名/认证类）
PRODUCT_CLAIM_RE = re.compile(
    r"(销量|排名|市占|全网第|热销|冠军品牌|万人|亿人|百分之百|100%|国家级|顶级)")

MECHANISMS = ("attention_trigger", "contrast", "emotion", "discussion_motive",
              "remix", "aesthetic", "utility", "other",
              # 兼容旧值：早期版本的机制枚举，收到时映射到新值而不是判错
              "identity", "scene", "symbol", "novelty")
UNCERTAINTY = ("low", "medium", "high")
VISUAL_KINDS = ("observed", "text_described", "proposed")

#: 归一化时视为「空」的短语（模型常写这些表示「没有」）
CLEAN_EMPTY = {"", "无", "无倾向", "未提及", "未知", "全部", "none", "-", "—",
               "nan", "None", "暂无", "不适用", "不明确", "无明显"}
ROLES = ("hook", "subject", "product", "scene", "contrast", "detail", "cta")


# --------------------------------------------------------------------- LLM
def _llm() -> tuple[str, str, str]:
    """LLM 接入：与判定、映射共用 ``llm_config`` 的解析链。"""
    base, key = llm_config.require()
    model = (os.environ.get("DR_INSIGHT_MODEL") or "").strip() or llm_config.model_name()
    return base, key, model


def _chat(messages: list[dict], *, timeout: int = 300) -> str:
    """一次补全。不传 max_tokens / temperature（推理模型会吃光额度）。"""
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


def _parse_obj(text: str) -> dict:
    """抠出 JSON 对象（容忍围栏与前后废话）。"""
    raw = str(text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", raw, re.S)
    if fence:
        raw = fence.group(1)
    start = raw.find("{")
    end = raw.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("输出里没有 JSON 对象")
    parsed = json.loads(raw[start:end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("输出的不是对象")
    return parsed


# --------------------------------------------------------------------- 材料
def _clean(v: Any) -> str:
    return str(v or "").strip()


def _sha10(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def build_sources(event: dict, analysis: dict, mappings: list[dict],
                  category_key: str, comments: list[dict] | None = None,
                  articles: list[dict] | None = None) -> list[dict]:
    """可信来源包：每条带 ``source_id`` 与 ``trusted`` 标记。

    - 标题/摘要：``ev-title`` / ``ev-summary``，``trusted=True``
    - 类目映射：``mapping:N``，``trusted=True``（工具产出）
    - 关联文章：``article:N``，``trusted=True``（原文）
    - 评论：``comment:N``，**``trusted=False``**——评论不能证明事件事实

    补读边界（实测上游能力后确定）
    ------------------------------
    中台**没有** ``search_event_info`` 对当日热点的覆盖（实测 0/6 命中），
    也**没有** ``hotspot_detail`` / ``hotspot_comments`` 这两个工具名。
    真实可用的是 ``search_hot_articles``（按关键词检索文章）与
    ``get_article_comments``（按关键词检索评论），所以补读走这两条，
    且只在命中时把内容放进来源包——拿不到就是没有，不编造。
    """
    out: list[dict] = []
    seen: set[str] = set()

    def add(sid: str, kind: str, text: str, trusted: bool, **extra: Any) -> None:
        body = _clean(text)[:600]
        if not sid or not body or sid in seen:
            return
        seen.add(sid)
        out.append({"source_id": sid, "kind": kind, "text": body,
                    "trusted": trusted, **extra})

    add("ev-title", "event", event.get("title") or event.get("event"), True)
    add("ev-summary", "event", event.get("summary"), True)
    if event.get("url"):
        add("ev-url", "event", event.get("url"), True)
    for i, row in enumerate(mappings or [], 1):
        if str(row.get("category_key") or "") != category_key:
            continue
        add(f"mapping:{i}", "mapping",
            f"{row.get('category_raw') or row.get('category_key')}"
            f"（相关度 {row.get('relevance')}）：{row.get('reason') or ''}", True)
    for i, row in enumerate(articles or [], 1):
        add(f"article:{i}", "article", row.get("text") or row.get("summary"), True,
            title=_clean(row.get("title"))[:100])
    for i, row in enumerate(comments or [], 1):
        add(f"comment:{i}", "comment", row.get("text") or row.get("content"), False)
    return out


# --------------------------------------------------------------------- 详情补读
def fetch_deep_read(event: dict, *, articles: int = 5,
                    comments: int = 20) -> dict[str, Any]:
    """按事件关键词补读关联文章与评论。

    **能力边界要如实标注**：上游 ``search_event_info`` 对当日热点没有覆盖
    （实测 0/6），所以我们用 ``search_hot_articles`` + ``get_article_comments``
    这两个真实可用的检索工具，而不是假装能拿到「事件详情」。

    返回 ``{"articles": [...], "comments": [...], "source": "...", "note": "...",
             "ok": bool, "error": str}``；任何失败都只降级、不阻断解析。
    """
    import importlib.util
    import sys

    query = _clean(event.get("title") or event.get("event") or "")
    out: dict[str, Any] = {"articles": [], "comments": [], "source": "",
                           "note": "", "ok": False, "error": ""}
    if not query:
        out["error"] = "事件没有可用标题，跳过补读"
        return out
    try:
        path = Path(__file__).resolve().parent / "hotmcp_client.py"
        name = "hotmcp_client"
        if name in sys.modules:
            mod = sys.modules[name]
        else:
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            sys.modules[name] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        client = mod.from_env()
    except Exception as exc:  # noqa: BLE001
        out["error"] = f"中台客户端不可用：{type(exc).__name__}"
        return out

    # ① 关联文章
    try:
        raw = client.call_tool("search_hot_articles",
                               {"keywords": query, "total": int(articles)})
        for row in _parse_article_payload(raw)[:articles]:
            # 上游文章没有独立的正文/摘要字段：抖音类内容的 title 就是全文，
            # 所以按 abstract → summary → content → title 依次兜底，不能只认前三个。
            body = _clean(row.get("abstract") or row.get("summary")
                          or row.get("content") or row.get("title") or "")
            if body:
                out["articles"].append({
                    "title": _clean(row.get("title"))[:100],
                    "text": body[:600],
                    "url": _clean(row.get("url")),
                    "source": _clean(row.get("source")),
                    "heat": row.get("heat"),
                })
        if out["articles"]:
            out["source"] = "search_hot_articles"
    except Exception as exc:  # noqa: BLE001 —— 补读失败不阻断主流程
        out["error"] = f"文章补读失败：{type(exc).__name__}"

    # ② 评论
    try:
        raw = client.call_tool("get_article_comments",
                               {"keywords": query, "total": int(comments)})
        for row in _parse_comment_payload(raw)[:comments]:
            text = _clean(row.get("content") or row.get("text") or "")
            if text:
                out["comments"].append({"text": text[:300],
                                        "like": row.get("like_count")})
        if out["comments"] and not out["source"]:
            out["source"] = "get_article_comments"
    except Exception as exc:  # noqa: BLE001
        out["error"] = (out["error"] + "；" if out["error"] else "") + \
            f"评论补读失败：{type(exc).__name__}"

    out["ok"] = bool(out["articles"] or out["comments"])
    if out["ok"]:
        out["note"] = ("补读=关键词检索到的关联文章 + 评论；"
                       "评论不作事实证据，只用于判断讨论动机")
    return out


def _parse_article_payload(raw: Any) -> list[dict]:
    """中台文章工具返回的是「文章列表：\n{json}\n{json}」这种伪文本，需解包。"""
    rows: list[dict] = []
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    text = str(raw or "")
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _parse_comment_payload(raw: Any) -> list[dict]:
    """评论工具返回同款伪文本，复用同一套解包逻辑。"""
    return _parse_article_payload(raw)


def build_material(root: Path, day: str, event: dict, analysis: dict,
                   mappings: list[dict], category_key: str,
                   form: int = 2277, deep_read: dict | None = None,
                   time_stage: dict | None = None,
                   attribution: dict | None = None) -> dict[str, Any]:
    """组装解析材料：事件 + 判定 + 类目 + 来源包 + 补读 + 时效 + 归因 + 指纹。"""
    deep = deep_read or {}
    sources = build_sources(event, analysis, mappings, category_key,
                            comments=deep.get("comments"),
                            articles=deep.get("articles"))
    fingerprint = _sha10(json.dumps(
        {"ev": event.get("event_id"), "cat": category_key,
         "src": [s["source_id"] for s in sources]}, ensure_ascii=False))
    mapping_row = next((m for m in (mappings or [])
                        if str(m.get("category_key")) == category_key), {})
    return {
        "schema_version": "hotspot-insight-material-v2",
        "event_id": _clean(event.get("event_id")),
        "date": day,
        "template_id": int(form),
        "category_key": category_key,
        "category_raw": mapping_row.get("category_raw") or category_key,
        "material_id": f"{event.get('event_id')}-{fingerprint}",
        "event": {k: event.get(k) for k in
                  ("event_id", "title", "summary", "keywords", "event_time",
                   "heat_percentile", "event_level", "cate_name", "url", "valid_window")},
        "verdict": {k: analysis.get(k) for k in ("borrowable", "confidence", "block_reasons")},
        "mapping": {k: mapping_row.get(k) for k in
                    ("category_key", "category_raw", "relevance", "action",
                     "reason", "support_dims", "profile_refs", "base_score")},
        "sources": sources,
        # 时效：跨日榜单位置算出的阶段（emerging/spreading/settling/unknown）
        "time_stage": time_stage or {"stage": "unknown", "basis_refs": [],
                                     "note": "没有跨日可比的榜单位置"},
        # 归因：趋势特征榜的可观测证据（无匹配时为空，不阻断）
        "attribution": attribution or {"status": "unavailable", "links": []},
        # 候选类目：供 category_plays 校验「只能针对给定类目」
        "categories": [
            {"category_key": m.get("category_key"),
             "category_raw": m.get("category_raw"),
             "relevance": m.get("relevance")}
            for m in (mappings or []) if m.get("category_key")
        ][:8],
        "deep_read": {
            "ok": bool(deep.get("ok")),
            "source": deep.get("source") or "",
            "note": deep.get("note") or "",
            "error": deep.get("error") or "",
            "n_articles": len(deep.get("articles") or []),
            "n_comments": len(deep.get("comments") or []),
            # 上游没有事件详情接口，这个事实要如实告诉下游
            "event_detail_available": False,
        },
        "capabilities": {
            "has_comments": any(s["kind"] == "comment" for s in sources),
            "has_articles": any(s["kind"] == "article" for s in sources),
            "has_deep_read": bool(deep.get("ok")),
            # 没有原图/视觉观察能力时，visual_elements 只能是 text_described / proposed
            "has_vision": False,
        },
        "instructions": (
            "只引用 sources 里的 source_id；facts 只能引用 trusted=true 的来源；"
            "评论不能证明事件事实。禁写效果承诺。"
            "归因链接只能引用趋势特征榜里真实存在的特征，不得自造。"
        ),
    }


def compute_time_stage(root: Path, day: str, event: dict,
                       days: int = 3) -> dict[str, Any]:
    """按跨日榜单位置推断传播阶段（emerging / spreading / settling）。

    依据是「同一 event_id 在最近几天快照里是否出现、名次如何变化」：
    - 只在今天出现 → ``emerging``（新上榜）
    - 连续出现且名次上升或持平 → ``spreading``（仍在扩散）
    - 连续出现但名次持续下滑 → ``settling``（热度回落）

    只读本地 SQLite 快照，不额外请求上游；证据不足时如实返回 ``unknown``。
    """
    eid = str(event.get("event_id") or "")
    if not eid:
        return {"stage": "unknown", "basis_refs": [], "note": "缺少 event_id"}
    db = _db()
    if not db.list_hotspot_dates(root):
        return {"stage": "unknown", "basis_refs": [], "note": "没有历史快照"}

    today = dt.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    history: list[tuple[str, int]] = []   # (日期, 名次)，名次=该日事件排序位置
    for offset in range(days):
        day_key = (today - dt.timedelta(days=offset)).strftime("%Y%m%d")
        rows = db.get_events(day_key, root=root)
        if not rows:
            continue
        # 按 heat_percentile 降序排名，与前端「热榜流」口径一致
        rows.sort(key=lambda r: -(float(r.get("heat_percentile") or 0)))
        for idx, row in enumerate(rows, 1):
            if str(row.get("event_id")) == eid:
                history.append((day_key, idx))
                break
    if not history:
        return {"stage": "unknown", "basis_refs": [], "note": "历史快照里没有该事件"}
    history.sort()
    if len(history) == 1:
        return {"stage": "emerging", "basis_refs": [],
                "note": f"仅在 {history[0][0]} 出现（第 {history[0][1]} 位）",
                "observations": len(history)}
    first_rank, last_rank = history[0][1], history[-1][1]
    if last_rank < first_rank:
        stage, note = "emerging", f"名次上升 {first_rank}→{last_rank}"
    elif last_rank == first_rank:
        stage, note = "spreading", f"名次持平（第 {last_rank} 位）"
    else:
        stage, note = "settling", f"名次下滑 {first_rank}→{last_rank}"
    return {"stage": stage, "basis_refs": [], "note": note,
            "observations": len(history),
            "rank_history": [{"date": d, "rank": r} for d, r in history]}


# --------------------------------------------------------------------- 提示词
STAGE1_SYSTEM = (
    "你是朋友圈广告的爆点分析器。任务：把热点拆成**有来源的事实**、**可迁移的机制**、"
    "**可复用的符号**、**视觉边界**、**六维意图**、**类目迁移链**与**归因候选**。"
    "严格输出 JSON 对象，不要解释。\n"
    "铁律：\n"
    "1. facts.evidence_refs 只能引用 trusted=true 的来源 id；评论（comment:*）不能证明事件事实。\n"
    "2. 推断放进 mechanisms/symbols 并标 uncertainty(low|medium|high)，不得写成「事件就是这样」。\n"
    "3. 没有视觉观察能力时 visual_elements.kind 只能用 text_described 或 proposed，"
    "禁止 observed。\n"
    "4. 没有评论时不得写「网友普遍认为」「评论区都在说」，只能写机制假设。\n"
    "5. 传播阶段只在有依据时判断；单次热榜快照应留空或写 unknown。\n"
    "6. 禁止任何效果承诺（会爆/保证有效/提升CTR）。\n"
    "7. commercial_intent 六维每维给 1–3 个简短短语，取自事件本身可推出的语义，"
    "不要照抄 material 里的类目名；某维确实推不出就留空数组。\n"
    "8. category_plays 只针对 material.categories 里给出的类目，每个类目一条，"
    "transfer_chain 必须是四段：热点特征 → 用户动机 → 商品角色 → 商品表达，每段一句话。\n"
    "9. attribution_links 只在 material.attribution.features_available=true 时输出："
    "把你判断「可能有效」的机制关联到真实特征值，dr_features 必须逐字取自 "
    "material.attribution.dimensions 的取值，不得自造；不确定就不输出。\n"
    "输出结构：\n"
    '{"facts":[{"id":"fact:1","text":"...","evidence_refs":["ev-title"],"support":"supported"}],'
    '"mechanisms":[{"id":"mechanism:1","text":"...",'
    '"kind":"attention_trigger|contrast|emotion|discussion_motive|remix|aesthetic|utility|other",'
    '"uncertainty":"medium","basis_refs":["fact:1"]}],'
    '"symbols":[{"id":"symbol:1","text":"...","meaning":"...","transferable_to":["..."],'
    '"uncertainty":"medium","basis_refs":["fact:1"]}],'
    '"visual_elements":[{"text":"...","kind":"text_described","usable_for":["..."],'
    '"basis_refs":["fact:1"]}],'
    '"commercial_intent":{"目标人群":["..."],"情绪心理触发":["..."],"场景":["..."],'
    '"卖点":["..."],"节点类型":["..."],"商品机会":["..."]},'
    '"category_plays":[{"category_key":"...","transfer_chain":["热点特征","用户动机",'
    '"商品角色","商品表达"],"why_fit":"...","evidence_refs":["fact:1"]}],'
    '"attribution_links":[{"mechanism_id":"mechanism:1","hotspot_element":"...",'
    '"dr_features":["<取自 allowed_features>"],"feature_kind":"main"}],'
    '"uncertainties":[{"text":"...","impact":"medium","resolved":false}],'
    '"time_stage":{"stage":"unknown|emerging|spreading|settling","basis_refs":[],"note":"..."},'
    '"evidence_gaps":[{"text":"...","would_change":true,"suggested_depth":"detail"}]}'
)

STAGE2_SYSTEM = (
    "你是朋友圈广告的创意策划。任务：给定事件、机制、符号与**已确认类目**，"
    "产出 0–3 个差异化创意方案。严格输出 JSON 对象，不要解释。\n"
    "铁律：\n"
    "1. 每个方案必须绑定给定的 category_key，不得改类目。\n"
    "2. brief 的 anchor_refs 只能引用给定 facts/symbols 的 id。\n"
    "3. 借势链要写清「事件的什么元素 → 落到该类目的什么场景」，不得凭空造物件。\n"
    "4. 禁止效果承诺与未验证数据（销量/排名/认证）。\n"
    "输出结构：\n"
    '{"category_plays":[{"category_key":"...","hook":"...","why_fit":"..."}],'
    '"briefs":[{"id":"brief:1","title":"...","angle":"...","anchor_refs":["fact:1"],'
    '"audience":["..."],"emotion":["..."],"scene":["..."],"selling_point":["..."],'
    '"must_include":["..."],"avoid":["..."]}]}'
)


def _stage1_messages(material: dict) -> list[dict]:
    src = [{k: s[k] for k in ("source_id", "kind", "text", "trusted")}
           for s in material.get("sources") or []]
    # 候选类目与归因特征清单必须一起下发：
    # 模型要写 category_plays 与 attribution_links，却看不到可选类目和特征值，
    # 只能写成空数组或自造值——这正是「六维有数据、迁移链与归因为空」的原因。
    attribution = material.get("attribution") or {}
    payload = {
        "event": material.get("event"),
        "sources": src,
        "capabilities": material.get("capabilities"),
        "categories": material.get("categories") or [],
        "attribution": {
            "features_available": bool(attribution.get("features_available")),
            "dimensions": attribution.get("dimensions") or [],
            "allowed_features": attribution.get("allowed_features") or {},
            "note": ("dr_features 必须逐字取自 allowed_features 里的值；"
                     "没有把握就不输出 attribution_links"),
        },
    }
    return [{"role": "system", "content": STAGE1_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


def _stage2_messages(material: dict, base: dict) -> list[dict]:
    payload = {
        "event": {"title": material["event"].get("title"),
                  "summary": material["event"].get("summary")},
        "category": {"key": material.get("category_key"),
                     "raw": material.get("category_raw"),
                     "action": material.get("mapping", {}).get("action"),
                     "reason": material.get("mapping", {}).get("reason")},
        "facts": base.get("facts") or [],
        "mechanisms": base.get("mechanisms") or [],
        "symbols": base.get("symbols") or [],
        "max_briefs": MAX_BRIEFS,
    }
    return [{"role": "system", "content": STAGE2_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


# --------------------------------------------------------------------- 校验
def _has_banned(text: str) -> str:
    for word in BANNED_CLAIMS:
        if word in text:
            return word
    return ""


def _text(value: Any, field: str, limit: int, errors: list[dict]) -> str:
    body = _clean(value)[:limit]
    if not body:
        errors.append({"field": field, "reason": "empty"})
        return ""
    hit = _has_banned(body)
    if hit:
        errors.append({"field": field, "reason": f"banned_claim:{hit}"})
    if PRODUCT_CLAIM_RE.search(body):
        errors.append({"field": field, "reason": "unverified_product_claim"})
    return body


def _check_refs(refs: Any, allowed: set[str], field: str,
                errors: list[dict], *, require: bool = True) -> list[str]:
    items = [str(x) for x in (refs or []) if str(x).strip()]
    out = [r for r in items if r in allowed]
    bad = [r for r in items if r not in allowed]
    if bad:
        errors.append({"field": field, "reason": "unknown_ref", "refs": bad[:5]})
    if require and not out:
        errors.append({"field": field, "reason": "no_valid_ref"})
    return out


def validate_base(payload: dict, material: dict) -> tuple[dict, list[dict]]:
    """阶段 1 校验：事实必须引用可信来源；机制/符号只能引用事实。"""
    errors: list[dict] = []
    sources = material.get("sources") or []
    trusted_ids = {s["source_id"] for s in sources if s.get("trusted")}
    all_ids = {s["source_id"] for s in sources if s.get("source_id")}
    has_vision = bool((material.get("capabilities") or {}).get("has_vision"))

    facts: list[dict] = []
    for idx, row in enumerate((payload.get("facts") or [])[:24], 1):
        if not isinstance(row, dict):
            continue
        local: list[dict] = []
        item = {
            "id": _clean(row.get("id")) or f"fact:{idx}",
            "text": _text(row.get("text"), f"facts[{idx}].text", 160, local),
            "support": _clean(row.get("support")) or "supported",
            # 事实只能引用 trusted 来源
            "evidence_refs": _check_refs(row.get("evidence_refs"), trusted_ids,
                                         f"facts[{idx}].evidence_refs", local),
        }
        if item["support"] not in ("supported", "partial", "unsupported"):
            local.append({"field": f"facts[{idx}].support", "reason": "bad_enum"})
        if item["support"] == "unsupported":
            local.append({"field": f"facts[{idx}].support", "reason": "unsupported_evidence"})
        if local:
            errors.extend(local)
        else:
            facts.append(item)
    facts = facts[:16]
    fact_ids = {f["id"] for f in facts}

    mechanisms: list[dict] = []
    for idx, row in enumerate((payload.get("mechanisms") or [])[:8], 1):
        if not isinstance(row, dict):
            continue
        local: list[dict] = []
        kind = _clean(row.get("kind"))
        if kind not in MECHANISMS:
            local.append({"field": f"mechanisms[{idx}].kind", "reason": "bad_enum", "got": kind})
        uncertainty = _clean(row.get("uncertainty")) or "medium"
        if uncertainty not in UNCERTAINTY:
            local.append({"field": f"mechanisms[{idx}].uncertainty", "reason": "bad_enum"})
        item = {
            "id": _clean(row.get("id")) or f"mechanism:{idx}",
            "text": _text(row.get("text"), f"mechanisms[{idx}].text", 160, local),
            "kind": kind,
            "uncertainty": uncertainty,
            # 机制可引用可信来源或已成立事实（评论不算）
            "basis_refs": _check_refs(row.get("basis_refs"), trusted_ids | fact_ids,
                                      f"mechanisms[{idx}].basis_refs", local),
        }
        if local:
            errors.extend(local)
        else:
            mechanisms.append(item)

    symbols: list[dict] = []
    for idx, row in enumerate((payload.get("symbols") or [])[:8], 1):
        if not isinstance(row, dict):
            continue
        local: list[dict] = []
        item = {
            "id": _clean(row.get("id")) or f"symbol:{idx}",
            "text": _text(row.get("text"), f"symbols[{idx}].text", 80, local),
            "meaning": _text(row.get("meaning"), f"symbols[{idx}].meaning", 120, local),
            "transferable_to": [_clean(x)[:30] for x in (row.get("transferable_to") or [])][:5],
            "uncertainty": _clean(row.get("uncertainty")) or "medium",
            "basis_refs": _check_refs(row.get("basis_refs"), trusted_ids | fact_ids,
                                      f"symbols[{idx}].basis_refs", local),
        }
        if item["uncertainty"] not in UNCERTAINTY:
            local.append({"field": f"symbols[{idx}].uncertainty", "reason": "bad_enum"})
        if local:
            errors.extend(local)
        else:
            symbols.append(item)

    visuals: list[dict] = []
    for idx, row in enumerate((payload.get("visual_elements") or [])[:8], 1):
        if not isinstance(row, dict):
            continue
        local: list[dict] = []
        kind = _clean(row.get("kind")) or "text_described"
        if kind not in VISUAL_KINDS:
            local.append({"field": f"visual_elements[{idx}].kind", "reason": "bad_enum"})
        # 没有视觉能力却声称 observed → 拒收
        if kind == "observed" and not has_vision:
            local.append({"field": f"visual_elements[{idx}].kind",
                          "reason": "observed_without_vision"})
        item = {
            "text": _text(row.get("text"), f"visual_elements[{idx}].text", 100, local),
            "kind": kind,
            "usable_for": [_clean(x)[:30] for x in (row.get("usable_for") or [])][:5],
            "basis_refs": _check_refs(row.get("basis_refs"), trusted_ids | fact_ids,
                                      f"visual_elements[{idx}].basis_refs", local,
                                      require=False),
        }
        if local:
            errors.extend(local)
        else:
            visuals.append(item)

    time_stage = payload.get("time_stage") or {}
    # ── 六维意图：来自事件本身，不与类目名混淆 ──
    commercial_intent = _intent_block(payload.get("commercial_intent"))

    # ── 类目迁移链：只接受 material 里给出的类目，四段链必须齐全 ──
    category_plays = _category_plays(
        payload.get("category_plays"), material,
        trusted_ids | {f["id"] for f in facts}, errors)

    # ── 归因候选：只保留结构，证据由 insight_attribution 补齐 ──
    attribution_raw = _attribution_candidates(payload.get("attribution_links"),
                                              {m["id"] for m in mechanisms})

    base = {
        "schema_version": "hotspot-insight-v1",
        "event_id": material.get("event_id"),
        "date": material.get("date"),
        "template_id": material.get("template_id"),
        "category_key": material.get("category_key"),
        "material_id": material.get("material_id"),
        "facts": facts,
        "mechanisms": mechanisms,
        "symbols": symbols,
        "visual_elements": visuals,
        "commercial_intent": commercial_intent,
        "category_plays": category_plays,
        "attribution_candidates": attribution_raw,
        "uncertainties": [
            {"text": _clean(r.get("text"))[:160],
             "impact": _clean(r.get("impact")) or "medium",
             "resolved": bool(r.get("resolved"))}
            for r in (payload.get("uncertainties") or [])[:6] if isinstance(r, dict)
        ],
        "time_stage": {
            "stage": _clean(time_stage.get("stage")) or "unknown",
            "basis_refs": [str(x) for x in (time_stage.get("basis_refs") or [])
                           if str(x) in (trusted_ids | fact_ids)],
            "note": _clean(time_stage.get("note"))[:120],
        },
        "evidence_gaps": [
            {"text": _clean(r.get("text"))[:140],
             "would_change": bool(r.get("would_change")),
             "suggested_depth": _clean(r.get("suggested_depth")) or "detail"}
            for r in (payload.get("evidence_gaps") or [])[:6] if isinstance(r, dict)
        ],
        "source_manifest": {
            "n_sources": len(sources),
            "trusted": sorted(trusted_ids),
            "untrusted": sorted(all_ids - trusted_ids),
        },
    }
    return base, errors


def _intent_block(raw: Any) -> dict[str, list[str]]:
    """六维意图：每维 1–3 个短语，超长截断，空值过滤。

    与类目名区分很关键：六维描述的是**事件本身**的语义（这件事牵动谁、
    什么情绪、在什么场景），套用类目名会让后面所有筛选都失真。
    """
    dims = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")
    out: dict[str, list[str]] = {}
    src = raw if isinstance(raw, dict) else {}
    for dim in dims:
        values = src.get(dim)
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        cleaned: list[str] = []
        for value in values[:3]:
            text = _clean(value)[:16]
            if text and text not in CLEAN_EMPTY and text not in cleaned:
                cleaned.append(text)
        if cleaned:
            out[dim] = cleaned
    return out


def _category_plays(raw: Any, material: dict[str, Any],
                    allowed_refs: set[str],
                    errors: list[dict]) -> list[dict[str, Any]]:
    """类目迁移链：四段链（热点特征→用户动机→商品角色→商品表达）。

    **只接受 material.categories 里给出的类目**——模型自造类目会让铸造阶段
    找不到对应源簇，等于白算一轮。
    """
    allowed_cats = {str(c.get("category_key")) for c in (material.get("categories") or [])
                    if c.get("category_key")}
    if not allowed_cats:
        allowed_cats = {str(material.get("category_key") or "")} - {""}
    out: list[dict[str, Any]] = []
    for idx, row in enumerate((raw or [])[:6], 1):
        if not isinstance(row, dict):
            continue
        key = _clean(row.get("category_key"))
        # 类目校验：不在候选里时**保留但标记**，而不是丢弃。
        # 丢弃会让「模型给了合理的迁移链、只是类目写法略有出入」整条消失；
        # 标记出来由下游决定是否采用更合适。
        unknown_category = bool(key and allowed_cats and key not in allowed_cats)
        if unknown_category:
            errors.append({"field": f"category_plays[{idx}].category_key",
                           "reason": "unknown_category", "got": key,
                           "allowed": sorted(allowed_cats)[:5]})
        chain_raw = row.get("transfer_chain")
        if isinstance(chain_raw, str):
            chain_raw = [chain_raw]
        chain = [str(x).strip()[:40] for x in (chain_raw or [])
                 if str(x).strip() and str(x).strip() not in CLEAN_EMPTY][:5]
        if len(chain) < 2:
            # 链太短的才真正丢弃：没有迁移链的类目对下游无用
            errors.append({"field": f"category_plays[{idx}].transfer_chain",
                           "reason": "chain_too_short", "got_len": len(chain)})
            continue
        out.append({
            "category_key": key or str(material.get("category_key") or ""),
            "category_raw": _clean(row.get("category_raw"))[:80],
            "transfer_chain": chain,
            "why_fit": _clean(row.get("why_fit") or row.get("products") or "")[:160],
            "product_role": _clean(row.get("product_role"))[:60],
            "category_in_candidates": not unknown_category,
            "evidence_refs": _check_refs(row.get("evidence_refs"), allowed_refs,
                                         f"category_plays[{idx}].evidence_refs", [],
                                         require=False),
        })
    return out


def _attribution_candidates(raw: Any, mechanism_ids: set[str]) -> list[dict[str, Any]]:
    """归因候选：模型只给「机制 → 特征名」的关联，不带任何结论。

    数值与判定由 ``insight_attribution.build_links`` 从趋势特征榜补齐——
    模型无权写 lift / verdict / action，那些必须来自真实观测。
    """
    out: list[dict[str, Any]] = []
    for row in (raw or [])[:24]:
        if not isinstance(row, dict):
            continue
        mid = _clean(row.get("mechanism_id"))
        if mid not in mechanism_ids:
            continue
        feats = row.get("dr_features")
        if isinstance(feats, str):
            feats = [feats]
        names = [str(x).strip()[:40] for x in (feats or [])
                 if str(x).strip() and str(x).strip() not in CLEAN_EMPTY][:6]
        if not names:
            continue
        kind = _clean(row.get("feature_kind")) or "main"
        out.append({
            "mechanism_id": mid,
            "hotspot_element": _clean(row.get("hotspot_element"))[:80],
            "feature_kind": kind if kind in ("main", "interaction", "bundle") else "main",
            "dr_features": names,
        })
    return out


def validate_briefs(payload: dict, base: dict, material: dict) -> tuple[list[dict], list[dict]]:
    """阶段 2 校验：方案必须绑定给定类目，锚点只能引用已成立的事实/符号。"""
    errors: list[dict] = []
    allowed = {f["id"] for f in base.get("facts") or []} | \
              {s["id"] for s in base.get("symbols") or []}
    category = _clean(material.get("category_key"))
    briefs: list[dict] = []
    seen_angles: set[str] = set()
    for idx, row in enumerate((payload.get("briefs") or [])[:MAX_BRIEFS * 2], 1):
        if not isinstance(row, dict):
            continue
        local: list[dict] = []
        bid = _clean(row.get("id")) or f"brief:{idx}"
        title = _text(row.get("title"), f"briefs[{idx}].title", 60, local)
        angle = _text(row.get("angle"), f"briefs[{idx}].angle", 160, local)
        key = _clean(row.get("category_key")) or category
        if key != category:
            local.append({"field": f"briefs[{idx}].category_key",
                          "reason": "category_mismatch", "expected": category, "got": key})
        anchors = _check_refs(row.get("anchor_refs"), allowed,
                              f"briefs[{idx}].anchor_refs", local)
        brief = {
            "id": bid, "category_key": key, "title": title, "angle": angle,
            "anchor_refs": anchors,
            "audience": [_clean(x)[:24] for x in (row.get("audience") or [])][:3],
            "emotion": [_clean(x)[:24] for x in (row.get("emotion") or [])][:3],
            "scene": [_clean(x)[:30] for x in (row.get("scene") or [])][:3],
            "selling_point": [_clean(x)[:30] for x in (row.get("selling_point") or [])][:3],
            "must_include": [_clean(x)[:40] for x in (row.get("must_include") or [])][:5],
            "avoid": [_clean(x)[:40] for x in (row.get("avoid") or [])][:5],
            "status": "executable",
        }
        # 差异化：angle 完全相同视为重复
        norm = re.sub(r"\s+", "", angle)[:40]
        if norm and norm in seen_angles:
            local.append({"field": f"briefs[{idx}].angle", "reason": "duplicate_angle"})
        if local:
            errors.extend(local)
        else:
            seen_angles.add(norm)
            briefs.append(brief)
    return briefs[:MAX_BRIEFS], errors


# --------------------------------------------------------------------- 主流程
def _render_report_html(record: dict[str, Any]) -> str:
    """把解析结果渲染成自包含 HTML 报告（存储在 hotspot_insights.html_report 中）。"""
    esc = lambda v: _html.escape(str(v or ""))
    ev = record.get("event") or {}
    title = esc(ev.get("title") or record.get("event_id") or "热点爆点解析")
    cat = esc((record.get("mapping") or {}).get("category_raw") or record.get("category_key") or "")
    stage = esc((record.get("time_stage") or {}).get("stage") or "unknown")
    facts_html = "".join(
        f"<li><strong>{esc(f.get('id'))}</strong>：{esc(f.get('text'))} "
        f"<span class='tag'>{esc(','.join(f.get('evidence_refs') or []))}</span></li>"
        for f in (record.get("facts") or [])
    )
    mech_html = "".join(
        f"<li><strong>[{esc(m.get('kind'))}]</strong> {esc(m.get('text'))}</li>"
        for m in (record.get("mechanisms") or [])
    )
    briefs_html = "".join(
        f"<div class='card'><h3>{esc(b.get('title'))}</h3>"
        f"<p>{esc(b.get('angle'))}</p></div>"
        for b in (record.get("briefs") or [])
    )
    return (
        f"<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        f"<title>爆点解析 · {title}</title>"
        f"<style>body{{margin:0;padding:24px;background:#faf6f3;color:#251d1e;"
        f"font:13px/1.6 -apple-system,'PingFang SC',sans-serif}}"
        f".wrap{{max-width:960px;margin:0 auto}}h1{{font-size:20px;margin:0 0 6px}}"
        f".sub{{color:#8a7a77;margin:0 0 18px}}.card{{background:#fff;border:1px solid #eadcd7;"
        f"border-radius:12px;padding:14px 16px;margin-bottom:12px}}"
        f".tag{{font-size:11px;color:#8a7a77;background:#f4ebe7;padding:1px 6px;border-radius:4px}}"
        f"</style></head><body><div class='wrap'>"
        f"<h1>{title}</h1><p class='sub'>类目：{cat} · 阶段：{stage} · 状态：{esc(record.get('status'))}</p>"
        f"<div class='card'><h2>可信事实</h2><ul>{facts_html or '<li>暂无</li>'}</ul></div>"
        f"<div class='card'><h2>传播机制</h2><ul>{mech_html or '<li>暂无</li>'}</ul></div>"
        f"{briefs_html}</div></body></html>"
    )


def _attribution_status(form: int, category_key: str) -> dict[str, Any]:
    """归因可用性 + 可供引用的特征值清单。

    模型要写 ``attribution_links.dr_features``，必须**逐字取自真实特征值**，
    所以这里把趋势特征榜里的取值一起下发；不给清单模型就会自造特征名，
    到补齐阶段全部匹配不上。
    """
    try:
        import importlib.util
        import sys

        path = Path(__file__).resolve().parent / "insight_attribution.py"
        name = "insight_attribution"
        if name in sys.modules:
            mod = sys.modules[name]
        else:
            spec = importlib.util.spec_from_file_location(name, path)
            mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
            sys.modules[name] = mod
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
        feats = mod.load_trend_features(int(form))
        profile = mod.load_category_profile(int(form), category_key)
    except Exception as exc:  # noqa: BLE001
        return {"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}",
                "links": [], "features_available": False}

    by_dim = feats.get("by_dim") or {}
    dims = sorted(by_dim.keys())
    # 每个维度最多给 6 个高支撑取值，控制 prompt 体积
    allowed: dict[str, list[str]] = {}
    for dim in dims[:12]:
        rows = list((by_dim.get(dim) or {}).values())
        rows.sort(key=lambda r: -(int(r.get("support") or 0)))
        values = [str(r.get("value")) for r in rows[:6] if r.get("value")]
        if values:
            allowed[dim] = values
    return {
        "status": "ready" if feats.get("available") else "unavailable",
        "reason": feats.get("reason") or "",
        "features_available": bool(feats.get("available")),
        "n_dimensions": len(dims),
        "dimensions": dims[:12],
        "allowed_features": allowed,
        "sample_ctr": feats.get("sample_ctr"),
        "profile_available": bool(profile.get("available")),
        "links": [],
    }


def analyse(root: Path, day: str, event_id: str, category_key: str, *,
            form: int = 2277, max_attempts: int = 2,
            deep: bool = True, progress=None) -> dict[str, Any]:
    """对一个「事件 × 类目 × 形态」做完整解析，写 ``insight/<id>.json``。

    流程（与 DR insight_job 对齐）：
    补读 → 时效 → 归因 → 两段式生成（事实/机制/符号 → 创意方案）→ 校验 → 落盘。

    ``deep=False`` 可跳过补读（会省配额，但事实只能引用标题与摘要）。
    失败会带错误重试一次（把校验错误回喂给模型）。
    """
    started = time.monotonic()
    db = _db()
    day = day.replace("-", "").strip()
    events = {str(e.get("event_id")): e for e in db.get_events(day, root=root)}
    analysis = {str(r.get("event_id")): r for r in db.get_analysis(day, root=root)}
    mapped = {str(r.get("event_id")): r for r in db.get_mappings(day, form=int(form), root=root)}

    event = events.get(event_id)
    verdict = analysis.get(event_id)
    if not event:
        return {"ok": False, "code": "E04", "message": f"事件不存在：{event_id}"}
    if not (verdict or {}).get("borrowable"):
        return {"ok": False, "code": "E02",
                "message": "事件未被判定为可借势，不能解析",
                "block_reasons": (verdict or {}).get("block_reasons")}
    row = mapped.get(event_id) or {}
    matches = row.get("matches") or []
    if not matches:
        return {"ok": False, "code": "E03", "message": "该事件还没有类目映射结果"}
    if category_key and category_key not in {m.get("category_key") for m in matches}:
        return {"ok": False, "code": "E01",
                "message": f"类目不在该事件的映射结果里：{category_key}",
                "allowed": [m.get("category_key") for m in matches]}

    # ① 详情补读：拿不到就降级（上游没有事件详情接口，实测 0 命中）
    if progress:
        progress(8, "补读关联文章与评论")
    deep_read = fetch_deep_read(event) if deep else {"ok": False, "note": "已跳过补读"}

    # ② 时效阶段：跨日榜单位置
    if progress:
        progress(14, "计算传播阶段")
    time_stage = compute_time_stage(root, day, event)

    # ③ 归因证据：趋势特征榜的可观测结论（无匹配时为空，不阻断）
    if progress:
        progress(18, "匹配趋势特征证据")
    attribution = _attribution_status(form, category_key)

    material = build_material(root, day, event, verdict, matches, category_key, form,
                              deep_read=deep_read, time_stage=time_stage,
                              attribution=attribution)
    base: dict = {}
    errors: list[dict] = []
    # 阶段 1（事实/机制/符号）是整条链路最耗时的一段：一次 LLM 补全实测 60–90 秒。
    # 不在这里发进度，界面会从 18% 一直停到接近 100%，看起来就是「卡死」。
    for attempt in range(1, max_attempts + 1):
        if progress:
            progress(22 + (attempt - 1) * 4,
                     f"拆解事实与机制（第 {attempt} 次尝试，通常 60–90 秒）")
        msgs = _stage1_messages(material)
        if errors:
            msgs[1]["content"] += ("\n\n上次输出有以下问题，请修正后重新输出：\n"
                                   + json.dumps(errors[:6], ensure_ascii=False))
        try:
            base, errors = validate_base(_parse_obj(_chat(msgs)), material)
        except Exception as exc:  # noqa: BLE001
            errors = [{"field": "_llm", "reason": f"{type(exc).__name__}: {exc}"}]
            continue
        if not errors:
            break

    if errors:
        return {"ok": False, "code": "E01", "message": "阶段1 校验未通过",
                "errors": errors[:10], "attempts": max_attempts}

    briefs: list[dict] = []
    brief_errors: list[dict] = []
    for attempt in range(1, max_attempts + 1):
        if progress:
            progress(66 + (attempt - 1) * 4,
                     f"生成创意方案（第 {attempt} 次尝试）")
        msgs = _stage2_messages(material, base)
        if brief_errors:
            msgs[1]["content"] += ("\n\n上次输出有以下问题，请修正后重新输出：\n"
                                   + json.dumps(brief_errors[:6], ensure_ascii=False))
        try:
            briefs, brief_errors = validate_briefs(_parse_obj(_chat(msgs)), base, material)
        except Exception as exc:  # noqa: BLE001
            brief_errors = [{"field": "_llm", "reason": f"{type(exc).__name__}: {exc}"}]
            continue
        if not brief_errors:
            break

    # 归因链接：模型给出候选后，用趋势特征榜补真实观测证据
    attribution_links: list[dict] = []
    if base.get("mechanisms"):
        try:
            import importlib.util
            import sys

            path = Path(__file__).resolve().parent / "insight_attribution.py"
            name = "insight_attribution"
            if name in sys.modules:
                amod = sys.modules[name]
            else:
                spec = importlib.util.spec_from_file_location(name, path)
                amod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
                sys.modules[name] = amod
                spec.loader.exec_module(amod)  # type: ignore[union-attr]
            attribution_links = amod.build_links(
                {"mechanisms": base.get("mechanisms"),
                 # 模型给的候选（只含机制→特征名），证据由趋势榜补齐
                 "attribution_links": (base.get("attribution_candidates")
                                       or base.get("attribution_links"))},
                material, form=int(form))
        except Exception as exc:  # noqa: BLE001 —— 归因失败不阻断解析
            attribution["reason"] = (attribution.get("reason") or "") + \
                f"；归因链接失败 {type(exc).__name__}"

    record = {
        **base,
        "schema_version": "hotspot-insight-v2",
        "briefs": briefs,
        "brief_errors": brief_errors[:6],
        "status": "ready" if briefs else "partial",
        # DR V2 对齐：时效阶段 + 归因链接 + 补读能力
        "time_stage": time_stage,
        "attribution_links": attribution_links,
        "attribution": {k: v for k, v in attribution.items() if k != "links"},
        "deep_read": material.get("deep_read"),
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "elapsed_s": round(time.monotonic() - started, 1),
        "capabilities": material.get("capabilities"),
        "mapping": material.get("mapping"),
        "event": material.get("event"),
        "brief_count": len(briefs),
        "executable_briefs": sum(1 for b in briefs if b.get("status") == "executable"),
    }
    # 方案 × 真实簇的匹配度：铸造据此判断哪套方案能落到哪个源簇
    if briefs:
        try:
            record["brief_matches"] = _match_briefs_to_clusters(
                briefs, category_key, int(form))
        except Exception as exc:  # noqa: BLE001 —— 匹配失败不影响解析产出
            record["brief_matches"] = {"available": False,
                                       "reason": f"{type(exc).__name__}: {exc}"}
    insight_id = f"{event_id}_{_sha10(category_key + str(form))}"
    html_report = _render_report_html(record)
    db.save_insight(insight_id, record, html_report=html_report, root=root)
    if progress:
        progress(100, "解析完成")
    return {"ok": True, "insight_id": insight_id, "path": str(db.hotspot_db_path(root)),
            "status": record["status"], "brief_count": len(briefs),
            "n_facts": len(base.get("facts") or []),
            "n_mechanisms": len(base.get("mechanisms") or []),
            "n_symbols": len(base.get("symbols") or []),
            "brief_errors": brief_errors[:4],
            "elapsed_s": record["elapsed_s"]}


def _match_briefs_to_clusters(briefs: list[dict], category_key: str,
                              form: int) -> dict[str, Any]:
    """把创意方案匹配到该类目下真实存在的源簇。

    这是铸造的前置条件：方案能不能用，取决于「有没有一个结构上装得下的簇」。
    做法与 DR ``insight_matching`` 一致——从簇的 ``summary_struct`` 提取能力
    （是否有文案位、是否九格、主体类型），再与方案要求比对打分。

    读不到爆款库时返回 ``available=False``，不阻断解析。
    """
    import importlib.util
    import sys

    # ① 取类目下的簇
    path = Path(__file__).resolve().parent / "category_catalog.py"
    name = "category_catalog"
    if name in sys.modules:
        cmod = sys.modules[name]
    else:
        spec = importlib.util.spec_from_file_location(name, path)
        cmod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
        sys.modules[name] = cmod
        spec.loader.exec_module(cmod)  # type: ignore[union-attr]
    catalog = cmod.load(int(form))
    clusters = [row for row in (catalog.get("categories") or [])
                if str(row.get("category_key")) == category_key]
    if not clusters:
        return {"available": False, "reason": "该类目下没有可用的源簇"}

    # ② 匹配
    spec2 = importlib.util.spec_from_file_location(
        "insight_matching", Path(__file__).resolve().parent / "insight_matching.py")
    if "insight_matching" in sys.modules:
        mmod = sys.modules["insight_matching"]
    else:
        mmod = importlib.util.module_from_spec(spec2)  # type: ignore[arg-type]
        sys.modules["insight_matching"] = mmod
        spec2.loader.exec_module(mmod)  # type: ignore[union-attr]

    rows: list[dict] = []
    for brief in briefs:
        best: dict[str, Any] = {}
        for cluster in clusters[:20]:
            try:
                match = mmod.match_brief(brief, cluster)
            except Exception:  # noqa: BLE001 —— 单个簇结构异常不影响其它
                continue
            if not best or float(match.get("score") or 0) > float(best.get("score") or 0):
                best = {**match, "cluster_id": cluster.get("category_key")}
        rows.append({"brief_id": brief.get("id"),
                     "matched": bool(best),
                     "score": best.get("score"),
                     "cluster_id": best.get("cluster_id"),
                     "missing": (best.get("missing") or [])[:6],
                     "notes": (best.get("notes") or [])[:4]})
    return {"available": True, "n_clusters": len(clusters), "matches": rows,
            "note": "匹配分只表示结构能否装下，不代表创意好坏"}


def list_insights(root: Path) -> list[dict]:
    """已生成的解析列表（只读摘要，不含全文）。"""
    return _db().list_insights(root=root)


def get_insight(root: Path, insight_id: str) -> dict | None:
    return _db().get_insight(insight_id, root=root)


def get_insight_report(root: Path, insight_id: str) -> str | None:
    return _db().get_insight_report(insight_id, root=root)


def main() -> int:
    """命令行入口：``--event`` + ``--category`` 做解析，``--list`` / ``--get`` 读结果。"""
    import argparse

    ap = argparse.ArgumentParser(description="爆点解析")
    ap.add_argument("--date", default="", help="YYYYMMDD，默认今天")
    ap.add_argument("--event", default="", help="事件 id")
    ap.add_argument("--category", default="", help="类目 key（必须在映射结果里）")
    ap.add_argument("--form", type=int, default=2277)
    ap.add_argument("--list", action="store_true", help="只列已生成的解析")
    ap.add_argument("--get", default="", help="读某个解析全文")
    args = ap.parse_args()

    root = _datalink().platform_root()

    if args.list:
        print(json.dumps({"ok": True, "items": list_insights(root)}, ensure_ascii=False))
        return 0
    if args.get:
        row = get_insight(root, args.get)
        if row is None:
            print(json.dumps({"ok": False, "code": "E04", "message": "解析不存在"}))
            return 1
        print(json.dumps(row, ensure_ascii=False))
        return 0
    if not (args.event and args.category):
        print(json.dumps({"ok": False, "code": "E01",
                          "message": "需要 --event 与 --category"}))
        return 2
    day = (args.date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    try:
        result = analyse(root, day, args.event, args.category, form=int(args.form))
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "code": "E05",
                          "message": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

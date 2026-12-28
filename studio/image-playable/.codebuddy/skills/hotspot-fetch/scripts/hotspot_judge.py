"""热点判定：LLM 逐批判定「能不能借势」，写回 analysis.jsonl。

与 DR 的关系
------------
逻辑与 DR 的 ``tools_hotspot.judge_all`` 同源，但去掉对 DR 内核的依赖：

- 确定性硬阻断在**调用 LLM 之前**完成（模型无权推翻），命中即写回，不浪费 token；
- LLM 只回答 ``{event_id, borrowable, block_reasons, confidence}``，
  不输出六维与类目（六维归爆点解析、类目归映射）；
- ``borrowable && confidence=low`` 强制降级为不可借势（DR ``validate_verdict`` 同规则）；
- 分块并发，逐批写进度文件，前端轮询进度。

长任务为何拆两段
----------------
``run_skill_script`` 的超时上限是 300 秒（``ags_mcp.py`` 里写死），而判定
几十条事件要几十秒到几分钟。所以入口分 ``submit``（立即返回 job_id）与
``status``（读进度文件）两次调用，后台进程由本模块自己拉起。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

import hotspot_db as db
import hotspot_policy as policy
import hotspot_store as store
import llm_config

#: 默认判定模型：由 llm_config 统一解析（默认 TokenHub hy4-flash，可通过
#: DR_JUDGE_MODEL / TOKENHUB_HOTSPOT_MODEL / DR_LLM_MODEL 覆盖）。
DEFAULT_MODEL = os.environ.get("DR_JUDGE_MODEL", "") or llm_config.DEFAULT_MODEL
MAX_BATCH = 20


#: max_tokens 已取消（见 _chat 注释）：由模型自行决定，避免 reasoning 吃光额度导致截断。


# --------------------------------------------------------------------- LLM
def _llm_config() -> tuple[str, str, str]:
    """LLM 接入：与映射、解析共用 ``llm_config`` 的解析链。"""
    base, key = llm_config.require()
    model = (os.environ.get("DR_JUDGE_MODEL") or "").strip() or llm_config.model_name()
    return base, key, model


def _chat(messages: list[dict], *, timeout: int = 300) -> str:
    """一次补全。**不传 max_tokens / temperature**。

    - 不传 temperature：部分模型仅支持默认值 1。
    - 不传 max_tokens：推理模型的 reasoning 与 content 共用额度，
      设上限会在批量大时截断 JSON。
    """
    import urllib.request

    base, key, model = _llm_config()
    body = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        f"{base.rstrip('/')}/chat/completions", data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if isinstance(payload, dict) and payload.get("error"):
        raise RuntimeError(f"LLM 错误：{payload['error']}")
    choice = ((payload or {}).get("choices") or [{}])[0] or {}
    msg = choice.get("message") or {}
    content = msg.get("content")
    if not content:
        raise RuntimeError(f"LLM 返回空 content（finish={choice.get('finish_reason')}）")
    return str(content)


# --------------------------------------------------------------------- 提示词
JUDGE_SYSTEM = (
    "你是朋友圈广告热点判定器。严格输出 JSON 数组，不要解释、不要 Markdown 代码块。"
    "每条只输出 {event_id, borrowable, block_reasons[], confidence(high|medium|low)}。\n"
    "1. 合规红线：涉政/军事/灾难/伤亡/违法犯罪/诈骗判刑/医疗功效/金融收益承诺一律 borrowable=false。\n"
    "2. C端商业可借势准入：事件必须能自然转化为 C端消费者感兴趣的商品购买或正向生活体验场景；"
    "纯 B端企业内部排名变更、宏观统计年鉴、民事索赔诉讼纠纷、重度负能量伦理骂战等"
    "缺乏正向消费转化切口的事件，一律标 borrowable=false，block_reasons 写 [\"no_commercial_scene\"]。\n"
    "3. 不要输出六维或类目。"
)


def _prompt(events: list[dict]) -> list[dict]:
    slim = [{
        "event_id": e.get("event_id"),
        "title": str(e.get("title") or "")[:80],
        "summary": str(e.get("summary") or "")[:160],
        "keywords": (e.get("keywords") or [])[:5],
        "heat": e.get("heat_percentile"),
        "deterministic_block": e.get("deterministic_block") or [],
    } for e in events]
    return [
        {"role": "system", "content": JUDGE_SYSTEM},
        {"role": "user", "content": "逐条判定下列事件，输出与输入同序的 JSON 数组：\n"
                                   + json.dumps(slim, ensure_ascii=False)},
    ]


def _parse_array(text: str) -> list[dict]:
    """从模型输出里抠出 JSON 数组（容忍前后废话与 ```json 围栏）。"""
    raw = text.strip()
    fence = re.search(r"```(?:json)?\s*(.+?)\s*```", raw, re.S)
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


#: 阻断原因标准枚举。
#: LLM 会自由命名（实测 148 条事件里出现 42 种写法，
#: 同一个意思有 political_sensitive / political_sensitivity 两版），
#: 不归一化会让统计、复核队列和前端筛选全部失真。
BLOCK_REASON_ENUM = (
    "no_commercial_scene",       # 缺乏正向消费转化切口
    "compliance_redline",        # 合规红线（含 compliance_redline / compliance_red_line）
    "political_sensitive",       # 涉政敏感
    "political_military",        # 涉军涉政
    "negative_controversy",      # 负面争议
    "negative_news",             # 负面新闻（事故/伤亡/灾难）
    "illegal_crime",             # 违法/犯罪/诈骗
    "financial_compliance",      # 金融承诺/理财风险
    "medical_compliance",        # 医疗功效/医疗个案
    "food_safety",               # 食品安全
    "minor_victim",              # 涉及未成年人受害
    "low_confidence",            # 低置信度
    "model_marked_not_borrowable",  # 模型判定不可借但未给原因
    "other",                     # 无法归类的其余原因
)

#: 同义写法 → 标准枚举。键是规范化后的形式（小写、去分隔符）。
_REASON_ALIASES = {
    "nocommercialscene": "no_commercial_scene",
    "nocommercial": "no_commercial_scene",
    "commercialscenemissing": "no_commercial_scene",
    "complianceredline": "compliance_redline",
    "complianceredlinehit": "compliance_redline",
    "complianceredlineviolation": "compliance_redline",
    "compliancerisk": "compliance_redline",
    "politicalsensitive": "political_sensitive",
    "politicalsensitivity": "political_sensitive",
    "political": "political_sensitive",
    "politicalrisk": "political_sensitive",
    "politicalmilitarysensitive": "political_military",
    "politicalmilitary": "political_military",
    "militarysensitive": "political_military",
    "militaryconflict": "political_military",
    "military": "political_military",
    "negativecontroversy": "negative_controversy",
    "negativecontroversial": "negative_controversy",
    "controversy": "negative_controversy",
    "negativenews": "negative_news",
    "negativesentiment": "negative_news",
    "negative": "negative_news",
    "death": "negative_news",
    "deathnegative": "negative_news",
    "casualty": "negative_news",
    "casualtyaccident": "negative_news",
    "disastercasualty": "negative_news",
    "accident": "negative_news",
    "disaster": "negative_news",
    "illegalcrime": "illegal_crime",
    "illegalactivity": "illegal_crime",
    "illegalviolation": "illegal_crime",
    "illegal": "illegal_crime",
    "violationoflaw": "illegal_crime",
    "legalviolation": "illegal_crime",
    "negativlegal": "illegal_crime",
    "negativelegal": "illegal_crime",
    "crimeviolence": "illegal_crime",
    "crime": "illegal_crime",
    "civillitigation": "illegal_crime",
    "financialcompliance": "financial_compliance",
    "financialcompliancerisk": "financial_compliance",
    "financialredline": "financial_compliance",
    "financialrisk": "financial_compliance",
    "medicalcompliance": "medical_compliance",
    "medicalefficacy": "medical_compliance",
    "medicalrisk": "medical_compliance",
    "foodsafety": "food_safety",
    "foodsafetyregulation": "food_safety",
    "minorvictim": "minor_victim",
    "lowconfidence": "low_confidence",
    "modelmarkednotborrowable": "model_marked_not_borrowable",
    "notborrowable": "model_marked_not_borrowable",
}

#: 中文原因 → 标准枚举（LLM 偶尔直接回中文）
_REASON_ALIASES_ZH = {
    "涉政": "political_sensitive",
    "涉政敏感": "political_sensitive",
    "涉军": "political_military",
    "涉枪违法内容": "illegal_crime",
    "违法犯罪": "illegal_crime",
    "诈骗判刑": "illegal_crime",
    "负面新闻": "negative_news",
    "负面争议": "negative_controversy",
    "医疗功效": "medical_compliance",
    "涉具体医疗个案风险": "medical_compliance",
    "食品安全": "food_safety",
    "合规红线": "compliance_redline",
    "金融承诺": "financial_compliance",
}


def canonical_block_reason(raw: Any) -> str:
    """把 LLM 返回的任意阻断原因归一到标准枚举。

    规则顺序：精确枚举命中 → 中文别名 → 英文别名（去分隔符小写）→ other。
    归一化失败一律落到 ``other``，**绝不丢原因**——丢原因会让「为什么被阻断」
    这个问题无法回答，比分类不精确更糟。
    """
    text = str(raw or "").strip()
    if not text:
        return "other"
    if text in BLOCK_REASON_ENUM:
        return text
    lowered = text.lower()
    if lowered in BLOCK_REASON_ENUM:
        return lowered
    if text in _REASON_ALIASES_ZH:
        return _REASON_ALIASES_ZH[text]
    # 去掉分隔符与空白后比对别名表
    compact = re.sub(r"[\s_\-/.，。；：、]+", "", lowered)
    if compact in _REASON_ALIASES:
        return _REASON_ALIASES[compact]
    # 前缀/包含兜底：处理 "political_sensitive_xxx" 这类尾巴变体
    for alias, canonical in _REASON_ALIASES.items():
        if compact.startswith(alias) or alias.startswith(compact):
            return canonical
    # 中文子串兜底：'违法犯罪/诈骗判刑' 这类会被 / 拆开，按关键词归位
    for keyword, canonical in (("涉政", "political_sensitive"), ("涉军", "political_military"),
                               ("违法", "illegal_crime"), ("犯罪", "illegal_crime"),
                               ("诈骗", "illegal_crime"), ("医疗", "medical_compliance"),
                               ("食品", "food_safety"), ("金融", "financial_compliance"),
                               ("事故", "negative_news"), ("伤亡", "negative_news"),
                               ("灾难", "negative_news"), ("负面", "negative_controversy")):
        if keyword in text:
            return canonical
    return "other"


def canonical_block_reasons(raw_list: Any, limit: int = 8) -> list[str]:
    """批量归一化并去重（保序）。"""
    out: list[str] = []
    values = raw_list if isinstance(raw_list, (list, tuple)) else [raw_list]
    for item in values:
        reason = canonical_block_reason(item)
        if reason not in out:
            out.append(reason)
    return out[:limit]


def validate_verdict(item: dict) -> dict:
    """与 DR ``validate_verdict`` 同规则：有原因即不可借；低置信可借降级。"""
    reasons = canonical_block_reasons(item.get("block_reasons"))
    confidence = str(item.get("confidence") or "low")
    if confidence not in ("high", "medium", "low"):
        confidence = "low"
    borrowable = bool(item.get("borrowable"))
    if reasons:
        borrowable = False
    if borrowable and confidence == "low":
        borrowable = False
        reasons.append("low_confidence")
    if not borrowable and not reasons:
        reasons.append("model_marked_not_borrowable")
    return {
        "event_id": str(item.get("event_id") or ""),
        "borrowable": borrowable,
        "block_reasons": list(dict.fromkeys(reasons))[:8],
        "confidence": confidence,
    }


# --------------------------------------------------------------------- 主流程
def read_progress(root: Path, day: str) -> dict[str, Any]:
    _, norm_day, _ = store.resolve_daily(root, day)
    return db.get_judge_progress(norm_day, root=root)


#: 旧版本在判定失败时写的占位原因。这类行不是业务结论，
#: 必须在下次判定时被重新覆盖，否则一次配置故障会永久污染当日数据。
FAILED_PLACEHOLDER = "judge_failed_after_retry"


def _is_failed_placeholder(row: dict[str, Any]) -> bool:
    """判断一行判定结果是否为「失败占位」而非真实结论。"""
    if str(row.get("source") or "") == "error":
        return True
    return FAILED_PLACEHOLDER in (row.get("block_reasons") or [])


def judge(
    root: Path,
    day: str,
    *,
    batch_size: int = 5,
    parallel: int = 3,
    model: str = "",
    limit: int = 0,
) -> dict[str, Any]:
    """对某日快照的全部未判定事件做判定，写回 hotspot.db。

    ``limit`` > 0 时只判前 N 条（省 token，便于先验证链路）。

    批量默认 5：DeepSeek 是推理模型，批量越大 reasoning 越长、越容易挤掉
    content；5 是实测在「速度」与「稳定出 JSON」之间的平衡点。
    """
    _, day, _ = store.resolve_daily(root, day)
    events = db.get_events(day, root=root)
    stored = {str(r.get("event_id")): r for r in db.get_analysis(day, root=root)}
    # 失败占位行（旧版本写回的 borrowable=False）不算「已判定」，
    # 否则这些事件会被永远跳过，页面永远显示「不可借势」。
    existing = {eid: r for eid, r in stored.items() if not _is_failed_placeholder(r)}
    stale_ids = sorted(set(stored) - set(existing))
    pending = [e for e in events if str(e.get("event_id")) not in existing]
    if limit > 0:
        pending = pending[:limit]

    started = time.time()

    def report(status: str, stage: str, done: int, **extra: Any) -> None:
        db.set_judge_progress(day, {
            "date": day, "status": status, "stage": stage,
            "done": done, "total": len(pending),
            "percent": round(min(100.0, done / len(pending) * 100), 1) if pending else 100.0,
            "elapsed_s": round(time.time() - started, 1), **extra,
        }, root=root)

    if not pending:
        report("done", "无待判定事件", 0)
        return {"ok": True, "date": day, "judged": 0, "already": len(existing),
                "message": "所有事件都已判定"}

    report("running", "确定性预筛", 0)

    # ① 确定性硬阻断先写回，不调用模型
    rows: list[dict] = []
    queue: list[dict] = []
    for ev in pending:
        hard = policy.event_block_reasons(ev)
        if hard:
            rows.append({"event_id": str(ev.get("event_id")), "borrowable": False,
                         "block_reasons": hard, "confidence": "high",
                         "judged_at": dt.datetime.now().isoformat(timespec="seconds"),
                         "source": "deterministic"})
        else:
            queue.append(ev)
    done = len(rows)
    if rows:
        db.upsert_analysis(day, rows, root=root)
    report("running", "模型判定", done)

    # ② 剩余事件并发调 LLM（对齐 DR judge_all：单批失败不拖垮整轮 + 漏判补跑）
    size = max(1, min(int(batch_size), MAX_BATCH))
    failures: list[dict] = []

    def run_chunk(chunk: list[dict]) -> list[dict]:
        verdicts = _parse_array(_chat(_prompt(chunk)))
        by_id = {str(v.get("event_id")): v for v in verdicts if isinstance(v, dict)}
        out: list[dict] = []
        now = dt.datetime.now().isoformat(timespec="seconds")
        for ev in chunk:
            eid = str(ev.get("event_id"))
            got = by_id.get(eid)
            if got is None:
                # 模型漏项：本轮先不写回，留给补跑轮次
                continue
            item = dict(got)
            item["event_id"] = eid
            # 硬阻断兜底：即便模型说可借，规则命中仍然阻断
            hard = policy.event_block_reasons(ev)
            if hard:
                item["block_reasons"] = list(dict.fromkeys(hard + (item.get("block_reasons") or [])))
                item["borrowable"] = False
            cleaned = validate_verdict(item)
            cleaned["judged_at"] = now
            cleaned["source"] = "model"
            out.append(cleaned)
        return out

    # 最多补跑 3 轮：推理模型偶发空 content / 漏条，重试能补齐；
    # 连续两轮无净增即停止，避免空转。
    for attempt in range(3):
        remaining = [e for e in queue if str(e.get("event_id")) not in
                     {r["event_id"] for r in rows}]
        if not remaining:
            break
        chunks = [remaining[i:i + size] for i in range(0, len(remaining), size)]
        report("running", f"并发判定 {len(chunks)} 批（每批 ≤{size} 条，第 {attempt + 1} 轮）",
               done, batches=len(chunks), attempt=attempt + 1)
        before = len(rows)
        with ThreadPoolExecutor(max_workers=max(1, min(parallel, 5))) as pool:
            futures = {pool.submit(run_chunk, c): c for c in chunks}
            for fut in as_completed(futures):
                chunk = futures[fut]
                try:
                    got = fut.result()
                except Exception as exc:  # noqa: BLE001 —— 单批失败继续其它批
                    failures.append({"attempt": attempt + 1,
                                     "batch": [e.get("event_id") for e in chunk],
                                     "error": f"{type(exc).__name__}: {exc}"})
                    continue
                rows.extend(got)
                done = len({r["event_id"] for r in rows})
                db.upsert_analysis(day, got, root=root)
                report("running", f"已判定 {done} 条", done,
                       failures=len(failures), model=model or DEFAULT_MODEL)
        # 本轮有净增就继续补，否则收手
        if len(rows) <= before:
            break

    # 补跑后仍缺的（模型反复漏或批次持续失败）。
    #
    # 这里**不能**写回「不可借势」：判定失败是基础设施问题，不是业务结论。
    # 早前版本保守写回 borrowable=False，结果「没配 LLM Key」在页面上表现为
    # 「48 条热点全部不可借势」，把配置故障记成了合规判定，且这些行会被
    # 后续增量判定当作「已判定」直接跳过，永久污染当日数据。
    # 现在只记录失败、不落判定结果，下次运行会重新尝试判定这些事件。
    got_ids = {r["event_id"] for r in rows}
    missing = [e for e in queue if str(e.get("event_id")) not in got_ids]
    if missing:
        failures.append({
            "attempt": "final",
            "missing": len(missing),
            "event_ids": [str(e.get("event_id")) for e in missing][:20],
            "note": "未写入任何判定结果；下次运行会重新判定这些事件",
        })

    final = {**existing, **{r["event_id"]: r for r in rows}}
    db.upsert_analysis(day, list(final.values()), replace_all=True, root=root)

    # ③ 更新 manifest 指标（供前端指标带直接消费）
    manifest = db.get_day_manifest(day, root=root)
    metrics = dict(manifest.get("metrics") or {})
    values = list(final.values())
    metrics.update({
        "n_borrowable": sum(1 for r in values if r.get("borrowable") is True),
        "n_blocked": sum(1 for r in values if r.get("borrowable") is False),
        "n_deduped": metrics.get("n_duplicated", 0),
        # 未判定计数：前端据此显示「待重试」而不是误报「全部阻断」
        "n_judge_pending": len(missing),
    })
    db.save_day_manifest(day, {
        **manifest,
        # 还有未判定事件时不把整天标成 judged，否则例行任务会认为已收工
        "status": "partial" if missing else "judged",
        "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "metrics": metrics,
    }, root=root)
    report("done", "完成", done, failures=len(failures), model=model or DEFAULT_MODEL)
    return {"ok": not missing, "date": day, "judged": len(rows), "pending": len(pending),
            "n_borrowable": metrics["n_borrowable"],
            "n_blocked": metrics["n_blocked"],
            "n_unjudged": len(missing),
            "failures": failures, "elapsed_s": round(time.time() - started, 1)}

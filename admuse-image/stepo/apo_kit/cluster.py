"""机制聚类：读失败清单全文 → 按问题机制定类，失败样本必须全覆盖。"""

from __future__ import annotations

import json
from typing import Any

from .agent import AgentError, call_agent
from .config import Config
from .llm import LLMError, chat, extract_json, settings_for
from .metrics import load_fail_set
from .runner import RunContext
from .system_prompts import system_prompt


def output_format(cfg: Config) -> str:
    focus = [m.id for m in cfg.metrics if m.role in ("primary", "guardrail")]
    hints = True
    cluster_row: dict[str, Any] = {
        "id": "c1",
        "title": "一句话现象名" if not hints else "一句话机制名",
        "mechanism": "这类样本的共同失败现象（不是尺名，不写改法）" if not hints else "这类样本为什么失败（机制，不是尺名）",
        "primary_cases": ["<case_id>"],
        "secondary_cases": ["<case_id>"],
        "metrics_affected": ["<尺 id>"],
        "dimension_portrait": {"<尺 id>.<维度>": "这类样本在该维差成什么样" if not hints else "这类样本在该维差成什么样 + 可编辑部分的原因"},
    }
    if hints:
        cluster_row["fixes"] = {
            "<尺 id>": {
                "structure_change": "可选结构思路：优先在不新增输出键的前提下调整现有字段分工或章节组织（无需改结构时写「无需改结构」，一般不建议轻易新增或删减字段）",
                "reasoning_order": "可选推理顺序思路：模型推理先后顺序的调整建议（无需调整时可从简）",
                "prompt_change": "可编辑 prompt 的宏观改法建议（供优化器参考，不强制照搬）",
                "risk": "潜在跨尺风险说明",
                "non_interference_boundary": "如何把改动精准限制在目标层级，确保不覆盖/冻住或伤及另一把主尺与护栏尺的已有机制",
            }
        }
        cluster_row["co_optimization_synthesis"] = "跨指标协同思路参考：如何设计对所有主尺与护栏尺都友好的正交方案（供优化器自主裁量）"
    skeleton = {
        "clusters": [cluster_row],
        "notes": "其它观察（可空）" if not hints else "跨类的观察与多指标协同边界（可空）",
    }
    fix_note = (
        f"`fixes` 至少为这些尺各写一套（与该类相关时）：{', '.join(f'`{m}`' for m in focus)}；"
        "即便本类只直接表现为某一把尺或某一维度的失败，也必须填写 `non_interference_boundary` 与 `co_optimization_synthesis`，"
        "说明如何在只改目标层级的条件下兼顾所有主尺与护栏尺、绝不牺牲另一维度。\n"
        if hints else "只按现象分组，不写任何改法/结构/顺序建议。\n"
    )
    return (
        "## 输出格式\n\n"
        + fix_note
        + "每个失败样本必须出现在某个类的 `primary_cases` 里。\n```json\n"
        + json.dumps(skeleton, ensure_ascii=False, indent=2)
        + "\n```"
    )


def _coverage(result: dict[str, Any], fail_ids: list[str]) -> list[str]:
    covered = set()
    for c in result.get("clusters") or []:
        if isinstance(c, dict):
            covered.update(str(x) for x in c.get("primary_cases") or [])
    return [cid for cid in fail_ids if cid not in covered]


def mock_cluster(cfg: Config, fails: dict[str, list[str]], catalog_text: str) -> dict[str, Any]:
    clusters = []
    assigned: set[str] = set()
    fix_lines = [ln.split("prompt 改法：", 1)[1].strip() for ln in catalog_text.splitlines() if "prompt 改法：" in ln]
    for i, metric in enumerate(cfg.metrics, 1):
        cases = [cid for cid, failed in fails.items() if metric.id in failed and cid not in assigned]
        if not cases:
            continue
        assigned.update(cases)
        clusters.append(
            {
                "id": f"c{i}",
                "title": f"{metric.title} 相关失败",
                "mechanism": f"mock：按尺 {metric.id} 归组",
                "primary_cases": cases,
                "secondary_cases": [],
                "metrics_affected": [metric.id],
                "dimension_portrait": {},
                "fixes": {
                    metric.id: {
                        "structure_change": "",
                        "reasoning_order": "",
                        "prompt_change": "；".join(dict.fromkeys(f for f in fix_lines if metric.id in f)) or f"改进 {metric.id}",
                        "risk": "",
                    }
                },
            }
        )
    return {"clusters": clusters, "notes": "mock 聚类"}


def render_clusters_md(cfg: Config, ctx: RunContext, result: dict[str, Any], fails: dict[str, list[str]]) -> str:
    primary_ids = {m.id for m in cfg.primary_metrics}

    def primary_hits(c: dict[str, Any]) -> int:
        return sum(1 for cid in c.get("primary_cases") or [] if set(fails.get(str(cid), [])) & primary_ids)

    clusters = sorted([c for c in result.get("clusters") or [] if isinstance(c, dict)], key=primary_hits, reverse=True)
    lines = [
        f"# 机制聚类 `{ctx.run_id}`",
        "",
        f"- 失败样本 {len(fails)} 个，分成 {len(clusters)} 类；按覆盖的 primary 失败数排序。",
        "- 类号只在本文件内有效，不跨轮引用。",
        "",
    ]
    for c in clusters:
        cases = [str(x) for x in c.get("primary_cases") or []]
        lines.append(f"## {c.get('id')} {c.get('title', '')}（{len(cases)} 案，其中 primary 失败 {primary_hits(c)}）")
        lines.append(f"- 机制：{c.get('mechanism', '')}")
        lines.append(f"- 涉及尺：{', '.join(c.get('metrics_affected') or [])}")
        lines.append(f"- 样本：{', '.join(f'`{x}`' for x in cases)}")
        if c.get("secondary_cases"):
            lines.append(f"- 次类样本：{', '.join(f'`{x}`' for x in c['secondary_cases'])}")
        for key, text in (c.get("dimension_portrait") or {}).items():
            lines.append(f"- 维度画像 `{key}`：{text}")
        for mid, fix in (c.get("fixes") or {}).items():
            if not isinstance(fix, dict):
                continue
            lines.append(f"- 改法 · `{mid}`")
            for k, label in (
                ("structure_change", "结构"),
                ("reasoning_order", "推理顺序"),
                ("prompt_change", "prompt"),
                ("risk", "风险"),
                ("non_interference_boundary", "跨尺无损隔离边界"),
            ):
                if fix.get(k):
                    lines.append(f"  - {label}：{fix[k]}")
        if c.get("co_optimization_synthesis"):
            lines.append(f"- 跨指标协同方案：{c['co_optimization_synthesis']}")
        lines.append("")
    if result.get("notes"):
        lines.append(f"## 备注\n\n{result['notes']}\n")
    return "\n".join(lines)


def cluster_run(cfg: Config, ctx: RunContext) -> dict[str, Any]:
    fails = load_fail_set(ctx)
    catalog_path = ctx.apo_dir / "catalog.md"
    if not catalog_path.is_file():
        raise FileNotFoundError(f"先生成失败清单：{catalog_path}")
    catalog_text = catalog_path.read_text(encoding="utf-8")
    fail_ids = list(fails)
    ccfg = cfg.section("cluster")
    backend = str(ccfg.get("backend") or "llm")
    settings = settings_for(cfg, "cluster")
    model_name = str(ccfg.get("model") or settings.model)
    if not fail_ids:
        result = {"clusters": [], "notes": "没有失败样本", "_meta": {"run_id": ctx.run_id, "uncovered": []}}
        (ctx.apo_dir / "clusters.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (ctx.apo_dir / "clusters.md").write_text(render_clusters_md(cfg, ctx, result, fails), encoding="utf-8")
        return {"n_clusters": 0, "uncovered": [], "path": cfg.rel(ctx.apo_dir / "clusters.md")}
    system = system_prompt(cfg, "cluster_system")
    user = f"{catalog_text}\n\n## 必须覆盖的失败样本（{len(fail_ids)} 个）\n{', '.join(fail_ids)}\n\n{output_format(cfg)}"
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    (ctx.apo_dir / "clusters.prompt.md").write_text(
        f"<!-- system -->\n{system}\n<!-- user -->\n{user}\n", encoding="utf-8"
    )

    def mock_fn(_m):
        return json.dumps(mock_cluster(cfg, fails, catalog_text), ensure_ascii=False)

    max_attempts = max(1, int(ccfg.get("max_attempts") or 2))
    result: dict[str, Any] = {}
    missing: list[str] = fail_ids
    if backend == "command":
        feedback = ""
        last_err: Exception | None = None
        for _attempt in range(1, max_attempts + 1):
            try:
                raw = call_agent(
                    cfg,
                    "cluster",
                    system=system,
                    user=user + feedback,
                    log_stem=f"cluster_{ctx.run_id}_{_attempt}",
                    mock=mock_fn,
                    cwd=ctx.apo_dir,
                )
            except AgentError as exc:
                last_err = exc
                if _attempt < max_attempts:
                    continue
                if result:
                    break
                raise
            try:
                cand_res = extract_json(raw)
            except LLMError as exc:
                last_err = exc
                feedback = f"\n\n## 上一次输出不是合法 JSON（{exc}）\n请只输出一份完整合法的 JSON 对象，不要附加额外说明。"
                continue
            if not isinstance(cand_res, dict):
                last_err = LLMError("聚类输出不是 JSON 对象")
                feedback = "\n\n## 上一次输出不是 JSON 对象\n请只输出一份完整合法的 JSON 对象。"
                continue
            cand_missing = _coverage(cand_res, fail_ids)
            if not result or len(cand_missing) <= len(missing):
                result = cand_res
                missing = cand_missing
            if not missing:
                break
            feedback = (
                f"\n\n## 上一版输出漏了失败样本，请修正后重写完整 JSON\n"
                f"这些样本没有归类：{', '.join(missing)}。请把它们并入已有类或新开类，确保所有 {len(fail_ids)} 个失败样本都出现在某个类的 `primary_cases` 里，重写完整 JSON。\n"
                f"上一版输出参考：\n```json\n{json.dumps(cand_res, ensure_ascii=False, indent=2)}\n```"
            )
        if not result and last_err is not None:
            raise last_err
    else:
        log_dir = cfg.workspace / "agents"
        log_dir.mkdir(parents=True, exist_ok=True)
        last_err = None
        for _attempt in range(1, max_attempts + 1):
            raw = chat(settings, messages, purpose="cluster", mock=mock_fn)
            (log_dir / f"cluster_{ctx.run_id}_{_attempt}.out.md").write_text(raw, encoding="utf-8")
            try:
                cand_res = extract_json(raw)
            except LLMError as exc:
                last_err = exc
                messages = messages + [{"role": "assistant", "content": raw}, {"role": "user", "content": f"输出不是合法 JSON（{exc}），请只输出一份完整合法的 JSON 对象。"}]
                continue
            if not isinstance(cand_res, dict):
                last_err = LLMError("聚类输出不是 JSON 对象")
                messages = messages + [{"role": "assistant", "content": raw}, {"role": "user", "content": "输出不是 JSON 对象，请重写完整 JSON。"}]
                continue
            cand_missing = _coverage(cand_res, fail_ids)
            if not result or len(cand_missing) <= len(missing):
                result = cand_res
                missing = cand_missing
            if not missing:
                break
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": f"这些样本没有归类：{', '.join(cand_missing)}。请把它们并入已有类或新开类，确保所有 {len(fail_ids)} 个失败样本都出现在某个类的 `primary_cases` 里，重写完整 JSON。"},
            ]
        if not result and last_err is not None:
            raise last_err
    result["_meta"] = {"run_id": ctx.run_id, "model": model_name, "backend": backend, "uncovered": missing}
    (ctx.apo_dir / "clusters.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    md = render_clusters_md(cfg, ctx, result, fails)
    (ctx.apo_dir / "clusters.md").write_text(md, encoding="utf-8")
    return {"n_clusters": len(result.get("clusters") or []), "uncovered": missing, "path": cfg.rel(ctx.apo_dir / "clusters.md")}

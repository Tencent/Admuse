"""失败清单：把逐案审查汇总成一份给聚类员 / 优化器读的完整 markdown（零字段截断）。

结构：文首统计 → 按尺汇总（子维度逐维列改法、失败单元逐案列改法）→ 逐案完整初审明细。
完整轨迹留在 trajectories/ 里，优化器不读。
"""

from __future__ import annotations

import json
from collections import Counter
from typing import Any

from .config import Config
from .metrics import load_case_records, load_fail_set, load_summary
from .review import load_review
from .runner import RunContext
from .trajectory import load_trajectory


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def _metric_rows(review: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(r.get("metric_id")): r for r in review.get("metric_reviews") or [] if isinstance(r, dict)}


def _top(values: list[str], n: int = 5) -> str:
    vals = [v for v in values if v]
    if not vals:
        return "（无）"
    return " | ".join(f"{k}（{c}）" for k, c in Counter(vals).most_common(n))


def render_case(cfg: Config, cid: str, failed: list[str], records: dict[str, Any], review: dict[str, Any], traj: dict[str, Any] | None) -> str:
    hints = True
    lines = [f"### `{cid}`", f"- 失败尺：{', '.join(f'`{m}`' for m in failed)}"]
    if review.get("case_summary"):
        lines.append(f"- 总判：{_one_line(review['case_summary'])}")
    insp = review.get("image_inspection")
    if isinstance(insp, dict):
        if insp.get("output_observed"):
            lines.append(f"- 生成图视觉观察：{_one_line(insp['output_observed'])}")
        if insp.get("target_or_ref_observed"):
            lines.append(f"- 目标/参考图视觉对比：{_one_line(insp['target_or_ref_observed'])}")
    for key, value in ((traj or {}).get("catalog") or {}).items():
        if value not in (None, "", [], {}):
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
            lines.append(f"- {key}：{_one_line(text)}")
    rows = _metric_rows(review)
    for metric in cfg.metrics:
        rec = records.get(metric.id)
        row = rows.get(metric.id)
        if rec is None or rec.get("pass") is None:
            continue
        if rec.get("pass") and not row:
            continue
        verdict = "PASS" if rec["pass"] else "FAIL"
        head = f"- `{metric.id}` **{verdict}**"
        if row and row.get("agree") and row.get("agree") != "agree":
            head += f"（审查员：{row['agree']}）"
        lines.append(head)
        if not row:
            if not rec["pass"]:
                lines.append("  - （未审：该尺 review=none 或审查缺失）")
            continue
        if not rec["pass"] and row.get("evidence"):
            lines.append(f"  - 尺级证据：{_one_line(row['evidence'])}")
        if not rec["pass"] and row.get("prompt_cause"):
            lines.append(f"  - 尺级 prompt 原因：{_one_line(row['prompt_cause'])}")
        for dim in row.get("dimensions") or []:
            if not isinstance(dim, dict) or dim.get("verdict") != "mismatch":
                continue
            ev_txt = f"（视觉与轨迹证据：{_one_line(dim.get('evidence'))}）" if dim.get("evidence") else ""
            lines.append(f"  - 维度 `{dim.get('dimension')}` mismatch：{_one_line(dim.get('root_cause'))}{ev_txt}")
            if dim.get("structure_cause"):
                lines.append(f"    - 结构原因：{_one_line(dim['structure_cause'])}")
            if dim.get("prompt_cause"):
                lines.append(f"    - prompt 原因：{_one_line(dim['prompt_cause'])}")
            if hints and dim.get("structure_fix"):
                lines.append(f"    - 结构改法：{_one_line(dim['structure_fix'])}")
            if hints and dim.get("prompt_fix"):
                lines.append(f"    - prompt 改法：{_one_line(dim['prompt_fix'])}")
        for unit in row.get("units") or []:
            if isinstance(unit, dict):
                if hints:
                    u_ev = f"（证据：{_one_line(unit.get('evidence'))}）" if unit.get("evidence") else ""
                    lines.append(f"  - 单元 `{unit.get('unit_id')}` [{unit.get('mechanism')}]：{_one_line(unit.get('fix'))}{u_ev}")
                else:
                    lines.append(f"  - 单元 `{unit.get('unit_id')}`：{_one_line(unit.get('evidence'))}")
        if hints and not rec["pass"] and row.get("prompt_fix"):
            lines.append(f"  - prompt 改法：{_one_line(row['prompt_fix'])}")
        if row.get("need_check"):
            lines.append("  - 审查员标记：证据不足，需复核")
    if hints and review.get("structure_diagnosis"):
        lines.append(f"- 结构诊断：{_one_line(review['structure_diagnosis'])}")
    if hints and review.get("reasoning_order"):
        lines.append(f"- 推理顺序：{_one_line(review['reasoning_order'])}")
    if review.get("phenomenon"):
        lines.append(f"- 现象：{_one_line(review['phenomenon'])}")
    mods = (review.get("prompt_modifications") or []) if hints else []
    if isinstance(mods, str):
        mods = [mods]
    for mod in mods:
        lines.append(f"- 整体 prompt 改法：{_one_line(mod if isinstance(mod, str) else json.dumps(mod, ensure_ascii=False))}")
    return "\n".join(lines)


def metric_digest(cfg: Config, fails: dict[str, list[str]], reviews: dict[str, dict[str, Any]]) -> str:
    hints = True
    lines = ["## 按尺汇总", ""]
    for metric in cfg.metrics:
        cases = [cid for cid, failed in fails.items() if metric.id in failed]
        lines.append(f"### `{metric.id}` {metric.title}（{metric.role}）失败 {len(cases)} 案")
        if not cases:
            lines.append("")
            continue
        if metric.dimensions:
            for dim in metric.dimensions:
                items = []
                for cid in cases:
                    row = _metric_rows(reviews.get(cid, {})).get(metric.id) or {}
                    for d in row.get("dimensions") or []:
                        if isinstance(d, dict) and d.get("dimension") == dim and d.get("verdict") == "mismatch":
                            items.append((cid, d))
                lines.append(f"- 维度 `{dim}` mismatch {len(items)} 案")
                if hints:
                    lines.append(f"  - 常见结构改法：{_top([_one_line(d.get('structure_fix')) for _, d in items])}")
                    lines.append(f"  - 常见 prompt 改法：{_top([_one_line(d.get('prompt_fix')) for _, d in items])}")
        if hints:
            mechs = []
            for cid in cases:
                row = _metric_rows(reviews.get(cid, {})).get(metric.id) or {}
                mechs.extend(str(u.get("mechanism")) for u in row.get("units") or [] if isinstance(u, dict))
            if mechs:
                lines.append(f"- 失败单元机制分布：{_top(mechs, 6)}")
            fixes = [_one_line((_metric_rows(reviews.get(cid, {})).get(metric.id) or {}).get("prompt_fix")) for cid in cases]
            lines.append(f"- 常见 prompt 改法：{_top(fixes)}")
        lines.append("")
    return "\n".join(lines)


def build_catalog(cfg: Config, ctx: RunContext) -> dict[str, Any]:
    fails = load_fail_set(ctx)
    summary = load_summary(ctx)
    records = load_case_records(ctx)
    reviews = {cid: load_review(ctx, cid) for cid in fails}
    n_reviewed = sum(1 for r in reviews.values() if r.get("metric_reviews") is not None)
    header = [
        f"# 失败清单 `{ctx.run_id}`（版本 `{ctx.version}`，split `{ctx.split}`）",
        "",
        f"- 失败样本 {len(fails)} 个（任一参与失败集的尺判 FAIL 即入选），已审 {n_reviewed} 个。",
        "- 聚类与优化器只读本文件；逐案完整轨迹在 `trajectories/`，不要打开。",
        "- 审查员是一案一审：改法里的「必须 / 禁止」只对该案负责，跨案改法看聚类。",
        "",
        "| 尺 | 角色 | 通过率 | 子维度通过率 |",
        "|---|---|---|---|",
    ]
    for metric in cfg.metrics:
        row = (summary.get("metrics") or {}).get(metric.id) or {}
        rate = row.get("rate")
        dims = "，".join(
            f"{d}={v['rate']:.1%}" for d, v in (row.get("dims") or {}).items() if v.get("rate") is not None
        )
        header.append(f"| `{metric.id}` | {metric.role} | {'—' if rate is None else f'{rate:.1%}'} ({row.get('passes', 0)}/{row.get('n', 0)}) | {dims or '—'} |")
    blocks = [
        render_case(cfg, cid, failed, records.get(cid, {}), reviews.get(cid, {}), load_trajectory(ctx, cid))
        for cid, failed in fails.items()
    ]
    md = "\n".join(header) + "\n\n" + metric_digest(cfg, fails, reviews) + "\n## 逐案\n\n" + "\n\n".join(blocks) + "\n"
    path = ctx.apo_dir / "catalog.md"
    path.write_text(md, encoding="utf-8")
    return {"path": cfg.rel(path), "n_cases": len(fails), "n_reviewed": n_reviewed, "chars": len(md)}

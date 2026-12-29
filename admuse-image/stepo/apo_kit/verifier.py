"""历史经验沉淀：每个候选版本在 state/lessons.md 里只有一节，整节覆盖（集成方向三信赖域比值记录）。

- `write_pending`：全量还要复测时，代码写「待判定」节（只有 fill 条目，数字来自谱系）。
- `write_decided_facts`：判决当步，代码先写事实节（含信赖域 ρ̃_t 与步长更新事实）。
- `verify_lesson`：校验员 agent 读原方案的改造预期 + 实测 + 信赖域比值 + 样本级证据 + prompt 改动 + 其它刀经验，整节重写。
"""

from __future__ import annotations

import difflib
import json
import re
from statistics import mean
from typing import Any

from .agent import AgentError, call_agent
from .config import Config
from .experience import (
    Schema,
    _clip,
    _pct,
    check_lesson,
    clean_lesson_output,
    dump_json,
    facts_body,
    lesson_title,
    lessons_for_prompt,
    load_schema,
    run_line,
    short_version,
    upsert_lesson,
)
from .lineage import Lineage
from .llm import last_user_text
from .metrics import load_case_records
from .runner import RunContext, RunError
from .scope_controller import case_collateral_stats
from .system_prompts import system_prompt


def mean_rates(runs: list[dict[str, Any]]) -> dict[str, float]:
    keys = {k for r in runs for k in (r.get("rates") or {})}
    out = {}
    for key in keys:
        vals = [float(r["rates"][key]) for r in runs if (r.get("rates") or {}).get(key) is not None]
        if vals:
            out[key] = mean(vals)
    return out


def candidate_info(cfg: Config, lineage: Lineage, version: str) -> dict[str, Any]:
    cand = dict(lineage.version(version).get("candidate") or {})
    path = cfg.version_dir(version) / "candidate.json"
    if path.is_file():
        try:
            disk = json.loads(path.read_text(encoding="utf-8"))
            cand = {**disk, **{k: v for k, v in cand.items() if v not in (None, "", {}, [])}}
        except json.JSONDecodeError:
            pass
    return cand


def history_entry(lineage: Lineage, version: str) -> dict[str, Any] | None:
    for entry in reversed(lineage.data.get("history") or []):
        if entry.get("version") == version:
            return entry
    return None


def _labelled_runs(lineage: Lineage, version: str) -> list[tuple[str, dict[str, Any]]]:
    out = [("小样本", r) for r in lineage.runs(version, "pilot")]
    out += [(f"r{i}", r) for i, r in enumerate(lineage.runs(version, "full"), 1)]
    return out


def _parent_mean(lineage: Lineage, parent: str | None) -> dict[str, float]:
    return mean_rates(lineage.runs(parent, "full")) if parent else {}


def _status(schema: Schema, cfg: Config, decision: str, lineage: Lineage, version: str, parent: str | None) -> str:
    full = lineage.runs(version, "full")
    primary = cfg.primary_metrics[0].id
    if not full:
        return f"{decision}（小样本）"
    pm = _parent_mean(lineage, parent).get(primary)
    cm = mean_rates(full).get(primary)
    label = f"均 {len(full)} 次" if len(full) > 1 else "r1"
    return f"{decision}（{schema.short_metric(primary)} {label} {_pct(cm)}，parent 均 {_pct(pm)}）"


def _run_lines(schema: Schema, lineage: Lineage, version: str, parent: str | None) -> list[str]:
    pm = _parent_mean(lineage, parent)
    pilot_ref = mean_rates(lineage.runs(parent, "pilot")[-1:]) if parent else {}
    return [
        run_line(schema, label, r.get("rates") or {}, pilot_ref if label == "小样本" else pm)
        for label, r in _labelled_runs(lineage, version)
    ]


def write_pending(cfg: Config, lineage: Lineage, version: str, *, repeats: int) -> None:
    schema = load_schema(cfg)
    parent = lineage.version(version).get("parent")
    n = len(lineage.runs(version, "full"))
    title = lesson_title(cfg, lineage.round + 1, version, parent, f"待判定（全量 {n}/{repeats}）")
    body = facts_body(cfg, schema, candidate_info(cfg, lineage, version), _run_lines(schema, lineage, version, parent))
    upsert_lesson(cfg, version, title, body)


def _decided_title(cfg: Config, schema: Schema, lineage: Lineage, version: str, entry: dict[str, Any]) -> str:
    parent = entry.get("parent") or lineage.version(version).get("parent")
    status = _status(schema, cfg, str(entry.get("decision")), lineage, version, parent)
    return lesson_title(cfg, int(entry.get("round") or lineage.round), version, parent, status)


def write_decided_facts(cfg: Config, lineage: Lineage, version: str, *, note: str) -> None:
    schema = load_schema(cfg)
    entry = history_entry(lineage, version) or {}
    parent = entry.get("parent") or lineage.version(version).get("parent")
    decision_line = _clip(f"{entry.get('decision')}；" + "；".join(entry.get("reasons") or []), 240)
    body = facts_body(
        cfg,
        schema,
        candidate_info(cfg, lineage, version),
        _run_lines(schema, lineage, version, parent),
        decision_line=decision_line,
        note=note,
    )
    upsert_lesson(cfg, version, _decided_title(cfg, schema, lineage, version, entry), body)


def _rates_table(cfg: Config, rows: list[tuple[str, dict[str, Any]]]) -> str:
    cols: list[str] = []
    for m in cfg.metrics:
        cols.append(m.id)
        cols.extend(f"{m.id}.{d}" for d in m.dimensions)
    lines = ["| 行 | " + " | ".join(f"`{c}`" for c in cols) + " |", "|---" * (len(cols) + 1) + "|"]
    for label, rates in rows:
        lines.append(f"| {label} | " + " | ".join(_pct(rates.get(c)) for c in cols) + " |")
    return "\n".join(lines)


def _brief_reason(rec: dict[str, Any]) -> str:
    parts: list[str] = []
    bad_dims = [d for d, v in (rec.get("dims") or {}).items() if v is False]
    reasons = [str(r) for r in (rec.get("reasons") or []) if r is not None]
    if bad_dims:
        dim_details: list[str] = []
        reason_by_dim: dict[str, str] = {}
        for r_str in reasons:
            if ": " in r_str:
                d_key, _, d_payload = r_str.partition(": ")
                d_key = d_key.strip()
                try:
                    dobj = json.loads(d_payload)
                    if isinstance(dobj, dict):
                        verdict = dobj.get("verdict")
                        if verdict and verdict != "mismatch" and d_key not in bad_dims:
                            continue
                        tgt = str(dobj.get("target") or "").strip()
                        obs = str(dobj.get("observed") or "").strip()
                        sup = dobj.get("supporting_cells")
                        con = dobj.get("contradicting_cells")
                        ev = str(dobj.get("evidence") or "").strip()
                        seg = f"{d_key}[target={tgt} | observed={obs}"
                        if sup is not None:
                            seg += f" | supporting_units={sup}"
                        if con is not None:
                            seg += f" | contradicting_units={con}"
                        if ev:
                            seg += f" | evidence={_clip(ev, 220)}"
                        seg += "]"
                        reason_by_dim[d_key] = seg
                    else:
                        reason_by_dim[d_key] = f"{d_key}: {_clip(d_payload, 260)}"
                except Exception:  # noqa: BLE001
                    reason_by_dim[d_key] = f"{d_key}: {_clip(d_payload, 260)}"
        for d in bad_dims:
            dim_details.append(reason_by_dim.get(d, d))
        parts.append("失配维(" + "；".join(dim_details) + ")")
    units = [u for u in rec.get("units") or [] if u.get("pass") is False]
    if units:
        u_strs = []
        for u in units:
            uid = u.get("id")
            u_label = f"单元{uid}"
            u_strs.append(f"{u_label}: {_clip(str(u.get('reason') or ''), 320)}")
        parts.append("；".join(u_strs))
    if not parts and reasons:
        parts.append("；".join(_clip(r, 320) for r in reasons[:4]))
    return " | ".join(parts) if parts else "无原因文本"


def _failed_unit_indices(rec: dict[str, Any] | None) -> list[int]:
    if not isinstance(rec, dict):
        return []
    out: list[int] = []
    for u in rec.get("units") or []:
        if u.get("pass") is False and isinstance(u.get("id"), int):
            if int(u["id"]) not in out:
                out.append(int(u["id"]))
    return out


_CASE_DIR_CACHE: dict[str, dict[str, Any]] = {}


def _find_case_dir(cfg: Config, run_id: str, cid: str) -> Any:
    key = f"{cfg.root}:{run_id}"
    mapping = _CASE_DIR_CACHE.get(key)
    if mapping is None:
        mapping = {}
        cases_dir = cfg.root / "runs" / str(run_id) / "cases"
        if cases_dir.is_dir():
            try:
                for p in cases_dir.iterdir():
                    if p.is_dir():
                        norm_id = p.name.split("_")[-1]
                        mapping[norm_id] = p
                        mapping[p.name] = p
            except OSError:
                pass
        _CASE_DIR_CACHE[key] = mapping
    return mapping.get(cid)


def _planner_summary_for_case(
    cfg: Config,
    run_id: str | None,
    cid: str,
    focus_units: list[int] | None = None,
    *,
    header_only: bool = False,
    include_task_header: bool = True,
) -> str:
    if not run_id:
        return ""
    del focus_units
    obj: dict[str, Any] | None = None
    inputs_summary = ""
    t_file = cfg.workspace / "runs" / str(run_id) / "trajectories" / f"{cid}.json"
    if t_file.is_file():
        try:
            traj = json.loads(t_file.read_text(encoding="utf-8"))
            if isinstance(traj.get("inputs"), dict):
                inp = traj["inputs"]
                kv = [f"{k}={_clip(str(v), 48)}" for k, v in list(inp.items())[:3] if v]
                if kv:
                    inputs_summary = " | ".join(kv)
            for st in traj.get("steps") or []:
                if not isinstance(st, dict):
                    continue
                if st.get("editable"):
                    raw_out = st.get("output")
                    if isinstance(raw_out, dict):
                        obj = raw_out
                    elif isinstance(raw_out, str) and raw_out.strip().startswith("{"):
                        obj = json.loads(raw_out)
                    break
        except Exception:  # noqa: BLE001
            pass
    cdir = _find_case_dir(cfg, str(run_id), cid)
    if obj is None and cdir is not None:
        for fname in ("planning_raw_output.txt", "artifact.json", "run_record.json"):
            raw_f = cdir / fname
            if raw_f.is_file():
                try:
                    obj = json.loads(raw_f.read_text(encoding="utf-8", errors="ignore"))
                    break
                except Exception:  # noqa: BLE001
                    obj = None
    if not isinstance(obj, dict):
        return inputs_summary
    parts: list[str] = []
    if inputs_summary and include_task_header:
        parts.append(inputs_summary)
    if header_only:
        parts.extend(f"{k}={_clip(str(v), 80)}" for k, v in list(obj.items())[:3])
        return "；".join(parts)
    parts.extend(f"{k}={_clip(str(v), 100)}" for k, v in list(obj.items())[:5])
    return "；".join(parts)


def _parent_review_summary(cfg: Config, parent_run: str | None, cid: str, metric_id: str) -> str:
    if not parent_run:
        return ""
    rev_file = cfg.workspace / "runs" / str(parent_run) / "reviews" / f"{cid}.json"
    if not rev_file.is_file():
        return ""
    try:
        rev = json.loads(rev_file.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return ""
    segs: list[str] = []
    if rev.get("case_summary"):
        segs.append(f"初审摘要={_clip(str(rev['case_summary']), 110)}")
    insp = rev.get("image_inspection")
    if isinstance(insp, dict) and (insp.get("output_observed") or insp.get("target_or_ref_observed")):
        segs.append(
            f"看图=[产物:{_clip(str(insp.get('output_observed') or ''), 85)} | 对照:{_clip(str(insp.get('target_or_ref_observed') or ''), 85)}]"
        )
    for mr in rev.get("metric_reviews") or []:
        if not isinstance(mr, dict) or mr.get("metric_id") != metric_id:
            continue
        if mr.get("evidence"):
            segs.append(f"尺证据={_clip(str(mr['evidence']), 100)}")
        if mr.get("prompt_cause"):
            segs.append(f"prompt根因={_clip(str(mr['prompt_cause']), 120)}")
        if mr.get("prompt_fix"):
            segs.append(f"prompt改法={_clip(str(mr['prompt_fix']), 110)}")
        for d in mr.get("dimensions") or []:
            if not isinstance(d, dict):
                continue
            if d.get("verdict") == "mismatch" or d.get("pass") is False:
                d_name = d.get("dimension") or d.get("name") or "?"
                d_rc = d.get("root_cause") or d.get("prompt_cause") or d.get("structure_cause") or ""
                d_fix = d.get("prompt_fix") or d.get("structure_fix") or d.get("fix") or ""
                d_ev = d.get("evidence") or ""
                segs.append(
                    f"维度{d_name}[根因={_clip(str(d_rc), 95)}"
                    + (f" | 证据={_clip(str(d_ev), 85)}" if d_ev else "")
                    + (f" | 改法={_clip(str(d_fix), 95)}" if d_fix else "")
                    + "]"
                )
        for u in mr.get("units") or []:
            if not isinstance(u, dict):
                continue
            uid = u.get("unit_id") if u.get("unit_id") is not None else u.get("id")
            if uid is not None and (u.get("pass") is False or u.get("unit_id") is not None):
                u_ev = u.get("evidence") or ""
                u_mech = u.get("mechanism") or ""
                u_fix = u.get("fix") or ""
                segs.append(
                    f"单元{uid}[机制={_clip(str(u_mech), 60)}"
                    + (f" | 证据={_clip(str(u_ev), 85)}" if u_ev else "")
                    + (f" | 改法={_clip(str(u_fix), 95)}" if u_fix else "")
                    + "]"
                )
    sd = rev.get("structure_diagnosis")
    if isinstance(sd, dict) and (sd.get("diagnosis") or sd.get("suggested_restructure")):
        segs.append(
            f"结构诊断={_clip(str(sd.get('diagnosis') or ''), 85)} -> {_clip(str(sd.get('suggested_restructure') or ''), 85)}"
        )
    return "；".join(segs)


def _records(cfg: Config, run_id: str | None) -> dict[str, dict[str, dict[str, Any]]] | None:
    if not run_id:
        return None
    try:
        return load_case_records(RunContext.load(cfg, run_id))
    except RunError:
        return None


def case_evidence(
    cfg: Config,
    schema: Schema,
    cand_runs: list[dict[str, Any]],
    parent_run: str | None,
    k: int = 12,
    *,
    lineage: Lineage | None = None,
    version: str | None = None,
    parent: str | None = None,
) -> str:
    base = _records(cfg, parent_run)
    if not base:
        return "（缺 parent 的分析 run 逐案记录，略）"
    per_run = [(i, r, _records(cfg, r.get("run_id")) or {}) for i, r in enumerate(cand_runs, 1)]
    if not per_run:
        return "（本刀还没有全量 run）"
    primary = cfg.primary_metrics[0].id
    worst = min(per_run, key=lambda x: float((x[1].get("rates") or {}).get(primary) or 0))
    worst_run_id = str(worst[1].get("run_id") or "")
    lines = [
        f"对照 parent 的分析 run `{parent_run}`（同一批 case）。下表已内联本刀相对 parent 的**全部误伤案例、全部修好案例与全部未解决顽疾案例**的完整子维/单元失败原因、Parent 初审根因及规划器产物对比（无需再读磁盘目录）："
    ]
    for m in schema.metrics:
        counts = []
        broken_by_cid: dict[str, tuple[str, dict[str, Any]]] = {}
        fixed_by_cid: dict[str, tuple[str, dict[str, Any]]] = {}
        still_fail_counts: dict[str, int] = {}
        still_fail_rec: dict[str, tuple[str, dict[str, Any]]] = {}
        for i, r_meta, recs in per_run:
            rid = str(r_meta.get("run_id") or "")
            new_fail, fixed, still_fail = [], [], []
            for cid, by_metric in sorted(recs.items()):
                c_rec = by_metric.get(m.id) or {}
                p_rec = (base.get(cid) or {}).get(m.id) or {}
                c = c_rec.get("pass")
                p = p_rec.get("pass")
                if c is False and p is True:
                    new_fail.append(cid)
                    if cid not in broken_by_cid or i == worst[0]:
                        broken_by_cid[cid] = (rid, c_rec)
                elif c is True and p is False:
                    fixed.append(cid)
                    if cid not in fixed_by_cid or i == worst[0]:
                        fixed_by_cid[cid] = (rid, p_rec)
                elif c is False and p is False:
                    still_fail.append(cid)
                    still_fail_counts[cid] = still_fail_counts.get(cid, 0) + 1
                    if cid not in still_fail_rec or i == worst[0]:
                        still_fail_rec[cid] = (rid, c_rec)
            counts.append(f"r{i} 新增失败 {len(new_fail)}、修复 {len(fixed)}、仍失败 {len(still_fail)}")
        line = f"### 尺 `{m.id}`（{m.title}）：" + "；".join(counts)
        col_fixed_ids: list[str] = []
        col_broken_ids: list[str] = []
        if lineage is not None and version and parent:
            col = case_collateral_stats(cfg, lineage, version, parent, m.id)
            if col.get("available"):
                col_fixed_ids = [str(x) for x in (col.get("fixed_ids") or [])]
                col_broken_ids = [str(x) for x in (col.get("broken_ids") or [])]
                line += (
                    f"\n- **跨全量多数票对账**：修好 **{col['fixed']}** 案 `{col_fixed_ids}`，"
                    f"误伤原稳定通过 **{col['broken']}** 案 `{col_broken_ids}`（误伤/修复比={col['ratio']}）"
                )
        lines.append(line)

        single_broken = [c for c in sorted(broken_by_cid) if c not in col_broken_ids]
        if col_broken_ids or single_broken:
            lines.append(
                f"- **新增失败 / 误伤案例明细（多数票误伤 {len(col_broken_ids)} 案，单次波动 {len(single_broken)} 案）**："
            )
            for cid in col_broken_ids:
                rid, c_rec = broken_by_cid.get(cid, (worst_run_id, ((worst[2].get(cid) or {}).get(m.id) or {})))
                f_units = _failed_unit_indices(c_rec)
                p_plan = _planner_summary_for_case(cfg, parent_run, cid, f_units, include_task_header=True)
                c_plan = _planner_summary_for_case(cfg, rid, cid, f_units, include_task_header=False)
                lines.append(f"  - `{cid}` [多数票误伤]：{_brief_reason(c_rec)}")
                if p_plan:
                    lines.append(f"    - Parent 规划（原通过）：{p_plan}")
                if c_plan:
                    lines.append(f"    - 本刀规划（致败）：{c_plan}")
            for cid in single_broken[:6]:
                rid, c_rec = broken_by_cid[cid]
                lines.append(f"  - `{cid}` [单次波动失败]：{_brief_reason(c_rec)}")

        single_fixed = [c for c in sorted(fixed_by_cid) if c not in col_fixed_ids]
        if col_fixed_ids or single_fixed:
            lines.append(
                f"- **本刀修好案例明细（多数票修好 {len(col_fixed_ids)} 案，单次修好 {len(single_fixed)} 案）**："
            )
            for cid in col_fixed_ids:
                rid, p_rec = fixed_by_cid.get(cid, (worst_run_id, ((base.get(cid) or {}).get(m.id) or {})))
                f_units = _failed_unit_indices(p_rec)
                p_rev = _parent_review_summary(cfg, parent_run, cid, m.id)
                c_plan = _planner_summary_for_case(cfg, rid, cid, f_units)
                lines.append(
                    f"  - `{cid}` [多数票修好]：Parent 原失败原因=({_brief_reason(p_rec)})"
                    + (f" | {p_rev}" if p_rev else "")
                )
                if c_plan:
                    lines.append(f"    - 本刀修好后规划：{c_plan}")
            for cid in single_fixed[:6]:
                rid, p_rec = fixed_by_cid[cid]
                lines.append(f"  - `{cid}` [单次修好]：Parent 原失败原因=({_brief_reason(p_rec)})")

        min_fail_runs = 2 if len(per_run) >= 2 else 1
        persistent_cids = [
            cid for cid, cnt in sorted(still_fail_counts.items()) if cnt >= min_fail_runs
        ]
        if persistent_cids:
            lines.append(
                f"- **Parent 原失败且本刀仍未解决的顽疾案例明细（共 {len(persistent_cids)} 案，复现 $\\ge {min_fail_runs}/{len(per_run)}$ 次）**："
            )
            for cid in persistent_cids[: min(k, 10)]:
                rid, c_rec = still_fail_rec[cid]
                cnt = still_fail_counts[cid]
                f_units = _failed_unit_indices(c_rec)
                p_rev = _clip(_parent_review_summary(cfg, parent_run, cid, m.id), 380)
                c_plan = _clip(_planner_summary_for_case(cfg, rid, cid, f_units, header_only=True), 260)
                lines.append(
                    f"  - `{cid}` [本刀失败 {cnt}/{len(per_run)} 次]：本刀实测原因=({_clip(_brief_reason(c_rec), 240)})"
                    + (f" | Parent初审=({p_rev})" if p_rev else "")
                    + (f" | 规划摘要=({c_plan})" if c_plan else "")
                )
    return "\n".join(lines)


def prompt_diff(cfg: Config, parent: str | None, version: str, limit: int) -> str:
    if not parent:
        return "（无 parent）"
    chunks = []
    for name in cfg.target_files:
        a = cfg.version_dir(parent) / name
        b = cfg.version_dir(version) / name
        if not a.is_file() or not b.is_file():
            chunks.append(f"（{name} 缺文件，略）")
            continue
        diff = difflib.unified_diff(
            a.read_text(encoding="utf-8").splitlines(),
            b.read_text(encoding="utf-8").splitlines(),
            fromfile=f"{short_version(cfg, parent)}/{name}",
            tofile=f"{short_version(cfg, version)}/{name}",
            n=1,
            lineterm="",
        )
        chunks.append("\n".join(diff))
    text = "\n".join(chunks)
    if len(text) > limit:
        text = text[:limit] + f"\n…（diff 已截断，原长 {len(text)} 字）"
    return text


def _full_prompt_text(cfg: Config, version: str | None) -> str:
    if not version:
        return "（无版本）"
    blocks = []
    for name in cfg.target_files:
        p = cfg.version_dir(version) / name
        if p.is_file():
            blocks.append(f"### `{version}/{name}`（路径：`{cfg.rel(p)}`）\n```markdown\n{p.read_text(encoding='utf-8')}\n```")
        else:
            blocks.append(f"### `{version}/{name}`（缺文件：`{cfg.rel(p)}`）")
    return "\n\n".join(blocks)


_CLUSTER_TAG_RE = re.compile(
    r"[（(]\s*(?:对应|对准|修复|针对)?\s*`?c\d+`?(?:\s*[、/,，～~-]\s*`?c\d+`?)*\s*[)）]"
)


def _strip_cluster_tags(val: Any) -> Any:
    if isinstance(val, str):
        s = _CLUSTER_TAG_RE.sub("", val)
        return re.sub(r"\b`?c\d+`?(?:\s*[、/]\s*`?c\d+`?)+", "相关问题类别", s)
    if isinstance(val, list):
        return [_strip_cluster_tags(x) for x in val]
    if isinstance(val, dict):
        return {k: _strip_cluster_tags(v) for k, v in val.items()}
    return val


def _slim_candidate_for_verifier(cand: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if cand.get("mechanism"):
        out["mechanism"] = _strip_cluster_tags(cand["mechanism"])
    exp = cand.get("expectation")
    if isinstance(exp, dict) and exp:
        out["expectation"] = _strip_cluster_tags(exp)
    if cand.get("changes"):
        out["changes"] = _strip_cluster_tags(cand["changes"])
    if cand.get("diagnosis_check"):
        out["diagnosis_check"] = _strip_cluster_tags(cand["diagnosis_check"])
    if not exp and cand.get("predicted_effect"):
        out["predicted_effect"] = _strip_cluster_tags(cand["predicted_effect"])
    if cand.get("risks"):
        out["risks"] = _strip_cluster_tags(cand["risks"])
    ed = cand.get("edit_delta")
    if isinstance(ed, dict) and ed:
        slim_keys = ("edit_chars", "parent_chars", "edit_frac", "budget_frac", "n_mechanisms", "n_sections_touched", "sections_touched")
        out["edit_delta"] = {k: ed[k] for k in slim_keys if k in ed}
    return out


def verifier_input(cfg: Config, lineage: Lineage, version: str, schema: Schema) -> str:
    entry = history_entry(lineage, version) or {}
    cand = candidate_info(cfg, lineage, version)
    parent = entry.get("parent") or lineage.version(version).get("parent")
    vcfg = cfg.section("verifier")
    rows: list[tuple[str, dict[str, Any]]] = []
    for i, r in enumerate(lineage.runs(parent, "full") if parent else [], 1):
        rows.append((f"parent `{short_version(cfg, parent)}` r{i}", r.get("rates") or {}))
    if parent:
        rows.append((f"parent `{short_version(cfg, parent)}` 均", _parent_mean(lineage, parent)))
    if parent and lineage.runs(version, "pilot") and lineage.runs(parent, "pilot"):
        rows.append((f"parent `{short_version(cfg, parent)}` 小样本", lineage.runs(parent, "pilot")[-1].get("rates") or {}))
    for label, r in _labelled_runs(lineage, version):
        rows.append((f"本刀 {label}", r.get("rates") or {}))
    full = lineage.runs(version, "full")
    if len(full) > 1:
        rows.append(("本刀 均", mean_rates(full)))
    base = cfg.baseline_version
    if base != parent and lineage.runs(base, "full"):
        rows.append((f"出厂 `{short_version(cfg, base)}` 均", mean_rates(lineage.runs(base, "full"))))
    shown = _slim_candidate_for_verifier(cand)
    legacy = "" if isinstance(cand.get("expectation"), dict) else (
        "\n原方案没有 `expectation`（旧格式）：「改造时预期」按 mechanism / changes / predicted_effect 压缩，缺的子项写「原方案未写」。"
    )
    kj_block = ""
    kj_file = cfg.workspace / "keep_judge" / f"{version}.json"
    if kj_file.is_file():
        try:
            kj_obj = json.loads(kj_file.read_text(encoding="utf-8"))
            kj_rs = "；".join(str(x) for x in (kj_obj.get("reasons") or []))
            if kj_rs:
                kj_block = f"\n- Keep Judge 统计裁决记录（`keep_judge/{version}.json`，stage={kj_obj.get('stage')}）：{kj_rs}"
        except Exception:  # noqa: BLE001
            pass
    parent_dir_str = cfg.rel(cfg.version_dir(parent)) if parent else "（无 parent）"
    cand_dir_str = cfg.rel(cfg.version_dir(version))
    reviews_dir_str = cfg.rel(cfg.workspace / "runs" / str(cand.get("analysis_run") or "") / "reviews")
    parts = [
        "# 本刀\n"
        f"- 版本：`{version}`（短名 `{short_version(cfg, version)}`，第 {entry.get('round')} 刀）\n"
        f"- parent：`{parent}`；选择理由：{cand.get('parent_reason') or '未记录'}\n"
        f"- Parent Prompt 目录：`{parent_dir_str}`\n"
        f"- 本刀改后 Prompt 目录：`{cand_dir_str}`\n"
        f"- 优化包的失败清单来自 parent 的 run：`{cand.get('analysis_run') or '未记录'}`（审查目录：`{reviews_dir_str}`）\n"
        f"- 代码判定：**{entry.get('decision')}**；闸门理由：" + "；".join(entry.get("reasons") or []) + kj_block,
        "## 原方案摘要（candidate.json 去重后）\n```json\n" + dump_json(shown) + "\n```" + legacy,
        "## 实测（代码算的，数字只能用这里的）\n" + _rates_table(cfg, rows)
        + "\n\n相对 parent 均值的差已算好（「本刀实际结果」直接用这些数，不要自己用表里的四舍五入值再减）：\n"
        + "\n".join(f"- {line}" for line in _run_lines(schema, lineage, version, parent)),
        "## 样本级证据（本刀 vs parent，逐尺完整内联）\n"
        + case_evidence(cfg, schema, full, cand.get("analysis_run"), lineage=lineage, version=version, parent=parent),
        "## prompt 改动（parent → 本刀 diff）\n```diff\n"
        + prompt_diff(cfg, parent, version, int(vcfg.get("diff_chars") or 36000))
        + "\n```",
        "## Parent Prompt 全文\n" + _full_prompt_text(cfg, parent),
        "## 本刀改后 Prompt 全文\n" + _full_prompt_text(cfg, version),
        "## 历史经验（最近迭代复盘）\n" + lessons_for_prompt(cfg, int(vcfg.get("lessons_tail") or 25), exclude=version),
        "## 失败原因剖析与建议的工作要求（本节重点）\n"
        "- 全文严禁出现 `c1`、`c2` 等临时聚类标号（每轮聚类标号含义不同），一律直接写要解决的具体哪类问题（若原方案里带有 `c1`/`c2` 标号，复述时也请替换为具体问题名称或直接去掉标号）。\n"
        "- 逐尺回到上方 **Parent Prompt 全文**、**本刀改后 Prompt 全文** 与 diff 核对，不要把历史经验的结论当成本刀结论。\n"
        "- 「现有失败原因剖析」每把尺精简写两点、每点一句：(1)为何未升（当前 prompt 哪处写法→模型行为→下游产物→评测为何不过）；(2)历史采取的机制是否能解决该问题（判能/部分能/不能/当初误诊，并点明断点在哪一环）。不写目标与当前方案套话，不堆 case 清单。\n"
        "- **如何客观看待历史 REVERT、历史 KEEP 与步幅建议（请自主甄别，不要把结论写得太死）**：\n"
        "  • **关于 REVERT**：并非所有 REVERT 都是同一原因，请结合实测证据自行判断——有些确实是改动方向本身走不通，但也**有一些 REVERT 是因为解决某类问题的大思路本身合理，只是具体落地实践存在问题（如表述过宽、缺少边界隔离，或与同刀其它改动耦合而牵连影响了别的指标）**。若判断属于后者，不要一刀切写成「已被证伪、绝不可再碰」，而应提醒优化器思考它伤及其它指标的原因，探索保留正确大思路且不影响其它指标的做法。\n"
        "  • **关于 KEEP**：历史 KEEP 的做法确实相对其上一版取得了阶段性提升，但**不代表它就是终极最优解或绝对不可变动的铁律**——某些早期 KEEP 的写法可能较为粗放或靠局部补丁堆叠，随着迭代推进反而可能成为限制指标进一步突破的天花板；若换一种更合理的写法或结构能突破瓶颈、拿到更好的指标效果，完全可以建议调整或重构。\n"
        "  • **关于编辑距离预算**：步幅控制器给出的编辑距离只是基于近期评测结果的建议步幅（REVERT 后会偏向建议更小步幅以防误伤），我们的**主目标是提升指标**；当解决核心问题确实需要合理的大改动时完全允许，不要迫于较小的建议预算就把建议局限在零碎的就地小修补上。\n"
        "- 「后续改造建议」针对剖析出的断点，直接给 1–3 条简明可落地的改法（说清针对哪类问题、在哪个层级怎么改、如何避免误伤其它尺；每条一两句即可，不写八股小标题）。已达标的护栏尺无需硬凑建议。",
        f"## 现在写\n按 system 的骨架写本刀 1–{len(schema.lesson)} 条，全节不超过 {schema.max_chars} 字。",
    ]
    return "\n\n".join(parts)


def _mock_verifier(cfg: Config, schema: Schema, facts: str):
    def mock(messages: list[dict[str, Any]]) -> str:
        user = last_user_text(messages)
        decision = "KEEP" if "**KEEP**" in user else "REVERT"
        lines = facts.splitlines()
        for i, f in enumerate(schema.lesson, 1):
            if f.fill:
                continue
            if f.key == "failure_analysis":
                lines.append(f"{i}. {f.title}：")
                for m in schema.metrics:
                    lines.append(
                        f"  • {schema.short_metric(m.id)}：为何未升是当前写法未形成完整因果链（mock）；"
                        "历史采取的机制是否能解决该问题为部分能，断点在于冲突规则未隔离（mock）。"
                    )
            elif f.key == "next":
                lines.append(
                    f"{i}. {f.title}：针对剖析中未隔离的规则冲突，在对应章节收窄触发条件并理顺推理顺序，避免误伤已通过样本（mock）。"
                )
            elif f.per_metric:
                text = "；".join(f"{schema.short_metric(m.id)} 部分符合（mock）" for m in schema.metrics)
                lines.append(f"{i}. {f.title}：{text}。")
            else:
                text = f"mock：{decision} 后按失败原因剖析继续"
                lines.append(f"{i}. {f.title}：{text}")
        return "\n".join(lines)

    return mock


def _fallback_body(cfg: Config, schema: Schema, lineage: Lineage, version: str, facts: str, why: str) -> str:
    entry = history_entry(lineage, version) or {}
    cand = candidate_info(cfg, lineage, version)
    parent = entry.get("parent") or lineage.version(version).get("parent")
    note = f"（代码兜底：校验员未交卷——{_clip(why, 140)}；因果判断待用 apo-kit record --version {version} 复核重写）"
    body = facts_body(
        cfg,
        schema,
        cand,
        _run_lines(schema, lineage, version, parent),
        decision_line=_clip(f"{entry.get('decision')}；" + "；".join(entry.get("reasons") or []), 220),
        note=note,
    )
    tail = body.rsplit("后续改造建议", 1)[-1] if "后续改造建议" in body else ""
    if "代码兜底建议" not in tail and "代码兜底记录" not in tail:
        body += (
            "\n  • 代码兜底建议：结合剖析中判为未解决的断点，从 parent 出发在对应层级收窄或解耦冲突条款，避免跨尺误伤。"
        )
    return body


def verify_lesson(cfg: Config, lineage: Lineage, version: str) -> dict[str, Any]:
    schema = load_schema(cfg)
    entry = history_entry(lineage, version)
    if not entry:
        raise RunError(f"`{version}` 还没有判决记录，不能校验")
    parent = entry.get("parent") or lineage.version(version).get("parent")
    title = _decided_title(cfg, schema, lineage, version, entry)
    facts = facts_body(
        cfg,
        schema,
        candidate_info(cfg, lineage, version),
        _run_lines(schema, lineage, version, parent),
        decision_line=_clip(f"{entry.get('decision')}；" + "；".join(entry.get("reasons") or []), 220),
    )
    system = system_prompt(cfg, "verifier_system")
    user = verifier_input(cfg, lineage, version, schema)
    attempts = int(cfg.section("verifier").get("max_attempts") or 2)
    feedback, best, problems, error = "", None, [], ""
    for k in range(1, attempts + 1):
        try:
            ver_cwd = cfg.version_dir(version) if cfg.version_dir(version).is_dir() else cfg.root
            raw = call_agent(
                cfg,
                "verifier",
                system=system,
                user=user + feedback,
                log_stem=f"verify_{short_version(cfg, version)}_{k}",
                mock=_mock_verifier(cfg, schema, facts),
                cwd=ver_cwd,
            )
        except AgentError as exc:
            error = str(exc)
            continue
        body = clean_lesson_output(raw)
        problems = check_lesson(schema, body)
        if not problems:
            upsert_lesson(cfg, version, title, body)
            return {"how": "verifier", "attempts": k}
        if all("超过上限" in p for p in problems):
            best = body
        feedback = "\n\n## 上一版不合格，整节重写并改掉这些问题\n" + "\n".join(f"- {p}" for p in problems)
    if best:
        upsert_lesson(cfg, version, title, best)
        return {"how": "verifier（超长）", "attempts": attempts, "problems": problems}
    why = "；".join(problems) or error or "无输出"
    try:
        from .llm import chat as _llm_chat, settings_for as _settings_for

        raw = _llm_chat(
            _settings_for(cfg, "verifier"),
            [{"role": "system", "content": system}, {"role": "user", "content": user + feedback}],
            purpose="verifier_llm_fallback",
            mock=_mock_verifier(cfg, schema, facts),
        )
        body = clean_lesson_output(raw)
        fb_problems = check_lesson(schema, body)
        if not fb_problems:
            upsert_lesson(cfg, version, title, body)
            return {"how": "verifier_llm_fallback", "attempts": attempts, "problems": problems}
        why = f"{why}；LLM兜底不合格：{'；'.join(fb_problems)}"
    except Exception as exc:  # noqa: BLE001
        why = f"{why}；LLM兜底失败：{type(exc).__name__}: {exc}"
    body = _fallback_body(cfg, schema, lineage, version, facts, why)
    upsert_lesson(cfg, version, title, body)
    return {"how": "facts_fallback", "attempts": attempts, "problems": check_lesson(schema, body), "error": why}

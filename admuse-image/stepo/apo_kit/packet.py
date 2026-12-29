"""组优化包：通用 system prompt + ASC 编辑距离步幅建议 + 历史经验 + 谱系 + 当前 prompt + 聚类 + 失败清单。

聚类与失败清单来自本轮 parent 自己的分析 run（选基准员选定 parent 后才组包），两者必须一致。
"""

from __future__ import annotations

import json
from typing import Any

from .config import Config, ConfigError
from .experience import lessons_for_prompt, load_schema, proposal_shape
from .lineage import Lineage, now_iso
from .multi_ridge import packet_multi_ridge_section
from .runner import RunContext
from .scope_controller import (
    amplitude_coach,
    amplitude_mode,
    case_collateral_stats,
    decide_edit_lr,
    edit_lr_enabled,
    packet_edit_lr_section,
    read_pending_decision,
    write_pending_decision,
)
from .system_prompts import system_prompt


def candidate_fields(cfg: Config) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "slug": "英文小写短名（字母数字下划线），用于版本名",
        "mechanism": "本轮主攻的机制（一两句，直接点名解决哪类具体问题，严禁写 c1/c2 等临时聚类标号；须体现多指标正交协同）",
        "diagnosis_check": [
            {
                "cluster": "<具体问题类别名称（可附本轮聚类 id，如：参考图主体断绑与闭世界造物）>",
                "status": "仍然存在 | 部分解决 | 已解决 | 聚类误诊",
                "evidence": "当前 parent prompt 的哪一节/哪种写法 + 失败样本哪一步（点名，不要口号）",
                "adopted": "本刀对该类问题的处理决定与思路（直接写具体问题，不要只写 c1/c2 标号；本刀不改的写「本刀延期」及后续处理思路）",
                "rejected_or_revised": "丢弃或修正聚类哪块建议及理由（无则写无）",
                "causal_chain": "当前写法 → 模型行为 → 产物 → 目标尺为何会动且另一把尺为何不受伤",
                "non_interference_guard": "跨尺无损隔离设计：说明如何把改动限制在目标维度的受控层级（不修改、不覆盖牵涉到另一把主尺/护栏尺的表述，确保不牺牲另一维度）",
            }
        ],
        "changes": ["改了什么、作用在哪个受控层级、解决哪类具体问题且为何不伤其它指标（不要写 c1/c2 等聚类标号）"],
        "expectation": proposal_shape(load_schema(cfg)),
        "risks": "潜在跨尺风险与已采取的作用域隔离措施",
    }
    if not amplitude_coach(cfg):
        fields["diagnosis_check"][0]["non_interference_guard"] = "为何这处改动不会牺牲另一把主尺或护栏尺"
        fields["changes"] = ["改了什么、解决哪类具体问题、为何不伤其它指标（不写 c1/c2 标号）"]
        fields["risks"] = "可能伤到哪把尺"
    elif amplitude_mode(cfg) == "none":
        fields["changes"] = ["改了什么、作用在哪个受控层级、解决哪类具体问题且为何不伤其它指标（不写 c1/c2 标号）"]
    if edit_lr_enabled(cfg):
        fields["changes"] = ["改了什么、作用在哪个受控层级、解决哪类具体问题且为何不伤其它指标（不写 c1/c2 等聚类标号；不必凑满建议字数）"]
        fields["edit_plan"] = {
            "target_edit_chars": "预计整篇编辑距离（改动字符数，增+删合计；不必等于建议值）",
            "clusters_targeted": ["本刀实际选择解决的具体问题类别列表（不要只写 c1/c2 标号）"],
            "rationale": "为什么本刀选择改造这些机制点、其余问题类别为何标为「本刀延期」",
        }
    return fields


def delivery_text(cfg: Config, backend: str = "command") -> str:
    fields = json.dumps(candidate_fields(cfg), ensure_ascii=False, indent=2)
    patches = "\n".join(
        f"<<<PATCH {f}>>>\n<<<<<<< SEARCH\n（{f} 中待修改的原文字段，须与下方「当前 prompt（parent）」逐字完全一致）\n=======\n（替换后的新内容）\n>>>>>>> REPLACE\n<<<END>>>"
        for f in cfg.target_files
    )
    files = "\n".join(f"<<<FILE {f}>>>\n（{f} 的完整新内容）\n<<<END>>>" for f in cfg.target_files)
    return (
        "注意：当前运行环境的外部工具（Tools）已全部清空禁用，严禁尝试调用任何文件读写或命令行工具，只允许直接输出下面这些纯文本标记块（不要输出额外寒暄）。\n"
        "对每个可编辑文件，你可以任选 **方式 A（`<<<PATCH ...>>>` 局部精准替换，强烈推荐，可包含多个 `<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 块，避免整篇几万字重抄截断）** 或 **方式 B（`<<<FILE ...>>>` 输出完整新文件全文，适合大幅度结构重排）**，最后必须输出 `<<<CANDIDATE>>>` 块（外层 Python 程序会自动解析你的输出并写入候选目录及执行静态校验）：\n\n"
        "**方式 A（推荐：基于 Parent 原文做局部或多处精准替换）**：\n"
        + patches
        + "\n\n**或 方式 B（输出完整新文件全文，严禁使用省略号略写任何章节）**：\n"
        + files
        + "\n\n**必填的候选元数据块（方式 A / B 均须在末尾附上）**：\n<<<CANDIDATE>>>\n"
        + fields
        + "\n<<<END>>>"
    )


def _case_pass_and_reason(
    cfg: Config, run_id: str, metric_id: str, dimensions: list[str]
) -> tuple[dict[str, bool], dict[str, str], dict[str, dict[str, bool]], dict[str, dict[str, str]]]:
    """通用逐案指标提取器（完全基于配置声明的指标与子维度，不硬编码任何业务指标名）。"""
    from collections import defaultdict

    pass_map: dict[str, bool] = {}
    reason_map: dict[str, str] = {}
    dim_pass: dict[str, dict[str, bool]] = defaultdict(dict)
    dim_reason: dict[str, dict[str, str]] = defaultdict(dict)

    wdir = cfg.workspace / "runs" / run_id
    m_jsonl = wdir / "metrics" / f"{metric_id}.jsonl"
    if m_jsonl.is_file():
        for ln in m_jsonl.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            try:
                o = json.loads(ln)
            except Exception:  # noqa: BLE001
                continue
            cid = str(o.get("case_id") or "").split("_")[-1]
            if not cid or o.get("pass") is None:
                continue
            ok = bool(o.get("pass"))
            pass_map[cid] = ok
            dims_obj = o.get("dims") or {}
            for d, dv in dims_obj.items():
                if dv is not None:
                    dim_pass[cid][d] = bool(dv)
            if not ok and cid not in reason_map:
                us = [u for u in (o.get("units") or []) if not u.get("pass")]
                if us:
                    reason_map[cid] = "；".join(
                        f"单元{u.get('id')}(图{int(u.get('id'))+1 if isinstance(u.get('id'), int) else u.get('id')}): {str(u.get('reason') or '').strip()}"
                        for u in us
                    )
                elif o.get("reasons"):
                    reason_map[cid] = "；".join(str(r) for r in o["reasons"][:3])
            for r_str in (o.get("reasons") or []):
                if ": " in str(r_str):
                    d_name, _, d_payload = str(r_str).partition(": ")
                    if d_name in dims_obj and not dims_obj.get(d_name) and d_name not in dim_reason[cid]:
                        try:
                            dobj = json.loads(d_payload)
                            if isinstance(dobj, dict) and ("target" in dobj or "observed" in dobj):
                                ev_part = f" | evidence={str(dobj.get('evidence') or '').strip()}" if dobj.get("evidence") else ""
                                dim_reason[cid][d_name] = f"target={dobj.get('target')} vs observed={str(dobj.get('observed') or '').strip()}{ev_part}"
                            else:
                                dim_reason[cid][d_name] = d_payload.strip()
                        except Exception:  # noqa: BLE001
                            dim_reason[cid][d_name] = d_payload.strip()
        return pass_map, reason_map, dim_pass, dim_reason

    ms_file = wdir / "metrics_summary.json"
    if ms_file.is_file():
        try:
            ms_o = json.loads(ms_file.read_text(encoding="utf-8"))
            m_obj = (ms_o.get("metrics") or {}).get(metric_id) or {}
            for cid, ok in (m_obj.get("per_case") or {}).items():
                if ok is not None:
                    pass_map[str(cid)] = bool(ok)
            for d, d_obj in (m_obj.get("dims") or {}).items():
                for cid, ok in ((d_obj or {}).get("per_case") or {}).items():
                    if ok is not None:
                        dim_pass[str(cid)][d] = bool(ok)
        except Exception:  # noqa: BLE001
            pass

    try:
        from .metrics import run_evaluator

        ctx = RunContext(cfg, run_id, "", "full", [])
        if (cfg.root / "runs" / run_id).is_dir():
            ctx.run_dir_override = str(cfg.root / "runs" / run_id)
        spec = cfg.metric(metric_id)
        ev_recs = run_evaluator(cfg, ctx, spec)
        for cid, rec in ev_recs.items():
            if rec.get("pass") is None:
                continue
            ok = bool(rec["pass"])
            pass_map[str(cid)] = ok
            for d, dv in (rec.get("dims") or {}).items():
                if dv is not None:
                    dim_pass[str(cid)][d] = bool(dv)
            if not ok and str(cid) not in reason_map:
                us = [u for u in (rec.get("units") or []) if not u.get("pass")]
                if us:
                    reason_map[str(cid)] = "；".join(
                        f"单元{u.get('id')}(图{int(u.get('id'))+1 if isinstance(u.get('id'), int) else u.get('id')}): {str(u.get('reason') or '').strip()}"
                        for u in us
                    )
                elif rec.get("reasons"):
                    reason_map[str(cid)] = "；".join(str(r) for r in rec["reasons"][:3])
    except Exception:  # noqa: BLE001
        pass

    return pass_map, reason_map, dim_pass, dim_reason


def packet_consensus_and_workspace_guide(
    cfg: Config,
    lineage: Lineage,
    parent: str,
    analysis: RunContext,
    candidate_dir: str | None = None,
) -> str:
    """生成：(1) 全量上下文内联说明；(2) Parent 多次全量跨轮次共性失败透视表（防单次 r1 噪声过拟合）；
    (3) 近期同底座候选的逐案得失（修复 vs 误伤）对账表。完全基于配置声明的指标动态生成，零任务硬编码。"""
    from collections import defaultdict

    lines = [
        "## ★ 全量上下文内联说明与多轮推理指南（Tools 已清空，纯文本输入输出模式）",
        "",
        "当前 Agent 调用已清空全部外部工具（严禁调用任何 Read / Write / StrReplace / Grep / Shell 工具）。本优化包已将 **Parent 跨多次全量高频共性失败透视表**、**近期同底座 REVERT 刀的逐案修复/误伤对账与具体致败原因**、**多脊因果分析（MR-SAR）/ 压缩分析摘要全文**、**最近 25 刀历史经验**、**当前 Parent 完整 Prompt**、**跨样本机制聚类** 以及 **全部失败样本的完整逐案审查（含输入摘要、规划摘要、结构根因与评测证据）** 100% 内联在下方，无任何关键诊断信息截断。请直接基于包内完整证据完成多步因果推理，并按交付格式直接输出 `<<<PATCH ...>>>`（或 `<<<FILE ...>>>`）与 `<<<CANDIDATE>>>` 文本块。",
        "",
    ]
    has_mrsar_in_lineage = any(
        "mrsar" in str(v) or (lineage.version(v).get("candidate") or {}).get("operator") == "mr_sar"
        for v in (lineage.data.get("versions") or {})
    )
    fa_dir = cfg.state_dir / "factor_analysis"
    if has_mrsar_in_lineage and fa_dir.is_dir():
        ab_md = fa_dir / "ablation_summary.md"
        if ab_md.is_file():
            try:
                ab_text = ab_md.read_text(encoding="utf-8").strip()
                if len(ab_text) > 12000:
                    ab_text = ab_text[:12000].rstrip() + "\n\n...（完整段级 DiffHunk 明细已归档于 state/factor_analysis/）"
                if ab_text:
                    lines.append("### 附：多脊段级因果分析（MR-SAR）消融实验表与结论（内联）")
                    lines.append("")
                    lines.append(ab_text)
                    lines.append("")
            except OSError:
                pass
    has_prune_in_lineage = any(
        "prune" in str(v) or (lineage.version(v).get("candidate") or {}).get("is_prune")
        for v in (lineage.data.get("versions") or {})
    )
    ca_dir = cfg.state_dir / "compression_analysis"
    if has_prune_in_lineage and ca_dir.is_dir():
        cs_md = ca_dir / "compression_summary.md"
        if cs_md.is_file():
            try:
                cs_text = cs_md.read_text(encoding="utf-8").strip()
                if len(cs_text) > 8000:
                    cs_text = cs_text[:8000].rstrip() + "\n..."
                if cs_text:
                    lines.append("### 附：系统指令压缩分析与回补摘要（内联）")
                    lines.append("")
                    lines.append(cs_text)
                    lines.append("")
            except OSError:
                pass
        for diag_md in sorted(ca_dir.glob("*diagnosis*.md")):
            if diag_md.is_file():
                try:
                    diag_text = diag_md.read_text(encoding="utf-8").strip()
                    if len(diag_text) > 8000:
                        diag_text = diag_text[:8000].rstrip() + "\n..."
                    if diag_text:
                        lines.append(f"### 附：跨版本对照诊断报告 `{diag_md.name}`（内联）")
                        lines.append("")
                        lines.append(diag_text)
                        lines.append("")
                except OSError:
                    pass

    runs = lineage.runs(parent, "full")
    if len(runs) >= 2:
        lines.append(
            f"## ★ Parent (`{parent}`) 跨 {len(runs)} 次全量高频共性失败透视表（防单次 r1 噪声过拟合）"
        )
        lines.append("")
        lines.append(
            "> 下方题号只供对照文末「失败清单」明细，不要写进可编辑 Prompt；也不要把只对某一题成立的个例编号写进规则。"
            f"单次 `r1` 仅失败 `1/{len(runs)}` 的样本多为采样波动。请优先针对 **$\\ge 2/{len(runs)}$ 次复现的系统性共性机制缺口** 下药。"
        )
        lines.append("")

        for idx_m, m in enumerate(cfg.primary_metrics, 1):
            m_pass: dict[str, list[int]] = defaultdict(list)
            m_reason: dict[str, str] = {}
            m_dims: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
            m_dim_reason: dict[str, dict[str, str]] = defaultdict(dict)

            for r in runs:
                rid = r["run_id"]
                pmap, rmap, dmap, drmap = _case_pass_and_reason(cfg, rid, m.id, m.dimensions)
                for cid, ok in pmap.items():
                    m_pass[cid].append(1 if ok else 0)
                for cid, rsn in rmap.items():
                    if cid not in m_reason and rsn:
                        m_reason[cid] = rsn
                for cid, by_d in dmap.items():
                    for d, dv in by_d.items():
                        m_dims[cid][d].append(1 if dv else 0)
                for cid, by_dr in drmap.items():
                    for d, dr in by_dr.items():
                        if d not in m_dim_reason[cid] and dr:
                            m_dim_reason[cid][d] = dr

            for cid in m_pass:
                if cid not in m_reason:
                    rev_file = analysis.apo_dir / "reviews" / f"{cid}.json"
                    if rev_file.is_file():
                        try:
                            rev_o = json.loads(rev_file.read_text(encoding="utf-8"))
                            for mr in rev_o.get("metric_reviews") or []:
                                if isinstance(mr, dict) and mr.get("metric_id") == m.id:
                                    us = mr.get("units") or []
                                    if us and isinstance(us[0], dict):
                                        m_reason[cid] = "；".join(
                                            f"单元{u.get('unit_id')}: {str(u.get('evidence') or u.get('fix') or '').strip()}"
                                            for u in us
                                            if isinstance(u, dict)
                                        )
                                    elif mr.get("prompt_cause"):
                                        m_reason[cid] = str(mr.get("prompt_cause")).strip()
                        except Exception:  # noqa: BLE001
                            pass

            recurrent = [
                (cid, vals)
                for cid, vals in sorted(m_pass.items())
                if len(vals) >= 2 and (len(vals) - sum(vals)) >= 2
            ]
            once = [
                cid for cid, vals in sorted(m_pass.items()) if len(vals) >= 2 and (len(vals) - sum(vals)) == 1
            ]
            lines.append(
                f"### {idx_m}. `{m.id}`（{m.title}）跨轮次复现失败（$\\ge 2/{len(runs)}$ 次失败共 **{len(recurrent)}** 案；另有 {len(once)} 案仅失败 1/{len(runs)} 次属单次噪声，已略）"
            )
            if not m.dimensions:
                for cid, vals in recurrent:
                    lines.append(f"- 样本 `{cid}`（通过 {sum(vals)}/{len(vals)} 次）：{m_reason.get(cid, '见文末失败清单')}")
            else:
                dim_fail_counts: dict[str, list[str]] = defaultdict(list)
                for cid, _vals in recurrent:
                    for d in m.dimensions:
                        dvals = m_dims[cid].get(d, [])
                        if dvals and (len(dvals) - sum(dvals)) >= 2:
                            dim_fail_counts[d].append(cid)
                for d in m.dimensions:
                    cids = dim_fail_counts.get(d, [])
                    if cids:
                        lines.append(f"- 子维度 **`{d}`** 高频失配（{len(cids)} 案：`{', '.join(cids)}`）：")
                        for cid in cids:
                            if d in m_dim_reason[cid]:
                                lines.append(f"  - `{cid}`：{m_dim_reason[cid][d]}")
            lines.append("")

    hist_reverts = [
        h
        for h in (lineage.data.get("history") or [])
        if h.get("parent") == parent and h.get("decision") == "REVERT"
    ][-4:]
    if hist_reverts:
        lines.append(
            f"## ★ 在当前 Parent (`{parent}`) 上近期 REVERT 刀的「逐案修复 vs 误伤对账与去芜存菁参考（Broken-Case Guard）」"
        )
        lines.append("")
        lines.append(
            "> 以下是在当前 Parent 上最近尝试但被 REVERT 的候选版本、其具体改动摘要，以及跨多次全量多数票口径下的**修好题（Fixed）vs 误伤题（Broken）**统计与误伤具体原因。"
            "多目标优化中，常因为一刀同时捆绑了多个机制或某条中间结构/规则写得过于死板，导致「在某维度修好一批顽疾题的同时，误伤了另一批原本稳定通过的题」而整刀回滚。"
            "建议参考思路（非强制，由你自行判断）：① **去芜存菁（正交剥离）**：分析下方的改动点中哪一条真正修好了 `fixed` 样本、哪一条误伤了 `broken` 样本，可尝试保留正向有效机制并剥离/软化误伤条款；"
            "② **解耦或收窄作用域**：若误伤源于某个中间字段或全局模板把表达锁得太死，可考虑简化/解耦该硬约束或收窄触发条件（严禁将任何题号写进 Prompt）："
        )
        lines.append("")
        for h in hist_reverts:
            rver = str(h.get("version") or "")
            sc_h = h.get("scope_control") or {}
            deltas_h = sc_h.get("deltas_pp") or {}
            d_str = ", ".join(f"{k}:{v:+.1f}pp" for k, v in deltas_h.items())
            rs_str = "；".join(h.get("reasons") or [])
            lines.append(f"- **第 {h.get('round')} 刀 `{rver}`（REVERT，{d_str}）**：{rs_str}")
            v_cand = (lineage.data.get("versions", {}).get(rver) or {}).get("candidate") or {}
            if v_cand.get("mechanism"):
                lines.append(f"  - 当时尝试机制：{str(v_cand.get('mechanism')).strip()}")
            v_changes = v_cand.get("changes") or []
            if v_changes:
                lines.append(f"  - 当时捆绑改动点（共 {len(v_changes)} 条）：" + "；".join(str(x).strip() for x in v_changes))
            v_exp = v_cand.get("expectation")
            if isinstance(v_exp, dict) and v_exp:
                exp_parts = [f"{ek}={str(ev).strip()}" for ek, ev in v_exp.items() if ev]
                if exp_parts:
                    lines.append("  - 当时改造预期（expectation）：" + " ｜ ".join(exp_parts))
            if v_cand.get("risks"):
                r_val = v_cand["risks"]
                r_txt = "；".join(str(x) for x in r_val) if isinstance(r_val, list) else str(r_val)
                lines.append(f"  - 当时风险记录（risks）：{r_txt.strip()}")
            r_runs = lineage.runs(rver, "full")
            for m in cfg.primary_metrics:
                col = case_collateral_stats(cfg, lineage, rver, parent, m.id)
                if col.get("available") and (col.get("broken") or col.get("fixed")):
                    b_ids = [str(x) for x in (col.get("broken_ids") or [])]
                    f_ids = [str(x) for x in (col.get("fixed_ids") or [])]
                    lines.append(
                        f"  - `{m.id}` 逐案对账（多次多数票口径）：修好 {col['fixed']} 案（{', '.join(f'`{x}`' for x in f_ids)}），"
                        f"**误伤原已通过 {col['broken']} 案**（{', '.join(f'`{x}`' for x in b_ids)}，误伤/修复比 {col['ratio']}）"
                    )
                    if b_ids and r_runs:
                        b_reasons: dict[str, str] = {}
                        for rr in r_runs:
                            _, rmap_r, _, drmap_r = _case_pass_and_reason(cfg, rr["run_id"], m.id, m.dimensions)
                            for bcid in b_ids:
                                if bcid not in b_reasons:
                                    if drmap_r.get(bcid):
                                        b_reasons[bcid] = "；".join(f"{dk}: {dv}" for dk, dv in drmap_r[bcid].items())
                                    elif rmap_r.get(bcid):
                                        b_reasons[bcid] = rmap_r[bcid]
                        if b_reasons:
                            for bcid in b_ids:
                                if bcid in b_reasons:
                                    lines.append(f"    - 误伤 `{bcid}` 致败原因：{b_reasons[bcid]}")
        lines.append("")

    return "\n".join(lines)


def lineage_table(cfg: Config, lineage: Lineage) -> str:
    primary = [m.id for m in cfg.primary_metrics]
    guards = [m.id for m in cfg.guardrail_metrics]
    cols = primary + guards
    lines = [
        "| 版本 | parent | 状态 | 全量次数 | " + " | ".join(f"`{c}` 均值" for c in cols) + " | 机制 |",
        "|---" * (5 + len(cols)) + "|",
    ]
    for name, row in lineage.data["versions"].items():
        runs = (row.get("runs") or {}).get("full") or []
        means = []
        for col in cols:
            vals = [r["rates"].get(col) for r in runs if (r.get("rates") or {}).get(col) is not None]
            means.append(f"{sum(vals) / len(vals):.1%}" if vals else "—")
        mech = ((row.get("candidate") or {}).get("mechanism") or "").replace("\n", " ")[:80]
        lines.append(f"| `{name}` | {row.get('parent') or '—'} | {row.get('status')} | {len(runs)} | " + " | ".join(means) + f" | {mech} |")
    return "\n".join(lines)


def build_packet(
    cfg: Config,
    lineage: Lineage,
    analysis: RunContext,
    *,
    round_no: int,
    parent: str,
    candidate_dir: str | None = None,
    parent_reason: str | None = None,
    feedback: str | None = None,
) -> dict[str, Any]:
    if analysis.version != parent:
        raise ConfigError(f"组包错位：分析 run `{analysis.run_id}` 属于 `{analysis.version}`，不是本轮 parent `{parent}`")
    ocfg = cfg.section("optimizer")
    backend = str(ocfg.get("backend") or "llm")
    system = system_prompt(cfg, "optimizer_system", delivery=delivery_text(cfg, backend))
    prompt_blocks = []
    for name in cfg.target_files:
        text = (cfg.version_dir(parent) / name).read_text(encoding="utf-8")
        prompt_blocks.append(f"### `{name}`\n\n````text\n{text}\n````")
    clusters = analysis.apo_dir / "clusters.md"
    catalog = analysis.apo_dir / "catalog.md"

    sc_state: dict[str, Any] = {}
    state_path = cfg.workspace / "loop_state.json"
    if state_path.is_file():
        try:
            _st = json.loads(state_path.read_text(encoding="utf-8")) or {}
            sc_state = _st.get("scope_control") or {}
        except Exception:  # noqa: BLE001
            sc_state = {}
    scope_decision = None
    if edit_lr_enabled(cfg):
        parent_chars = sum(
            len((cfg.version_dir(parent) / n).read_text(encoding="utf-8"))
            for n in cfg.target_files
            if (cfg.version_dir(parent) / n).is_file()
        )
        scope_decision = read_pending_decision(cfg)
        if (
            not scope_decision
            or scope_decision.get("kind") != "edit_lr"
            or (scope_decision.get("features") or {}).get("parent") != parent
            or scope_decision.get("round_key") != f"r{round_no}"
        ):
            scope_decision = decide_edit_lr(
                cfg, lineage, parent, analysis.apo_dir, dict(sc_state), seed_key=f"r{round_no}", parent_chars=parent_chars
            )
            write_pending_decision(cfg, scope_decision)

    head = [
        f"# APO 优化包 · 第 {round_no} 轮",
        "",
        f"- parent 版本：`{parent}`（最近一次 KEEP `{lineage.champion}`）",
        f"- parent 选择理由：{parent_reason or '（未经选基准员，默认最近一次 KEEP）'}",
        f"- 失败清单与聚类来自 parent 的 run：`{analysis.run_id}`（split `{analysis.split}`）",
        f"- 生成时间：{now_iso()}",
    ]
    if scope_decision and scope_decision.get("unbounded"):
        head.append("- **本刀不设步幅**：第一刀按指标需要重写全文。判决之后从下一刀起恢复 ASC。")
    elif scope_decision and scope_decision.get("kind") == "edit_lr" and scope_decision.get("budget_frac") is not None:
        head.append(
            f"- **本刀编辑距离参考建议（步幅控制器给出，非死框）**：建议约 `{scope_decision['budget_frac']:.0%}`"
            f"（约 {scope_decision.get('budget_chars')} 字），"
            f"方向：{scope_decision['direction']}（主目标是提升指标，涉及合理大改动时完全允许突破小步幅建议）"
        )
    if candidate_dir:
        head.append(f"- 候选目录：`{cfg.rel(candidate_dir)}`（已是 parent `{parent}` 的文件，只在它上面改；不要读或拷别的版本目录）")
    if feedback:
        head.append(f"- **上一次候选被代码拒收**：{feedback}。请修正被拒原因。")

    sections = ["\n".join(head)]
    if scope_decision and scope_decision.get("kind") == "edit_lr":
        sections.append(packet_edit_lr_section(cfg, scope_decision, sc_state))
    sections.append(packet_consensus_and_workspace_guide(cfg, lineage, parent, analysis, candidate_dir=candidate_dir))
    history_note = (
        "## 历史经验（最近 20+ 刀完整记录）\n\n"
        "> **阅读指引（自主甄别，切勿当成死框）**：\n"
        "> ① **关于历史 REVERT**：有些 REVERT 是方向不对，但也有一些 REVERT 是解决某类问题的大思路本身合理、只是具体落地实践还有问题（如写得过宽、缺边界隔离或与同刀其它改动耦合而伤到了别的指标）。请结合实测证据自行判断，不要一刀切把尝试过的思路当成禁区，若大思路合理应思考原因并寻找不伤其它指标的做法；\n"
        "> ② **关于历史 KEEP**：历史 KEEP 的做法确实相较之前版本有提升，但当时的写法未必能支撑指标达到更高上限（如局部补丁堆叠或规则过死可能限制后续空间），若换一种更合理的写法或结构能达到更好效果，完全可以调整或重构；\n"
    )
    if edit_lr_enabled(cfg):
        history_note += (
            "> ③ **关于步幅建议**：步幅控制器的编辑距离只是参考建议（REVERT 后倾向建议更小步幅），主目标是提升指标，涉及需要合理的大改动时完全允许，不必迫于小预算只做零碎的就地修补。\n"
        )
    sections.append(history_note + "\n" + lessons_for_prompt(cfg, int(ocfg.get("lessons_tail") or 25)))
    sections.append("## 谱系\n\n" + lineage_table(cfg, lineage))
    mr_sec = packet_multi_ridge_section(cfg, lineage)
    if mr_sec:
        sections.append(mr_sec)
    if not amplitude_coach(cfg):
        diag_lines = [
            "## 诊断核对",
            "",
            "聚类只是按现象分组的跨样本归纳，可能不准。逐类对照当前 prompt 后再改。",
            "- 每类在 `diagnosis_check` 里写：现状、证据在 prompt 的哪里、本类是否改动及改了什么、这一改可能影响哪把尺。",
            "- 本刀不处理的聚类写明「本刀延期」及理由，不要静默丢掉。",
        ]
    else:
        diag_lines = [
            "## 诊断核查与方案自主设计指南（全聚类核查 ≠ 单刀全聚类动刀）",
            "",
            "下面的机制聚类是跨样本归纳，其中的 `structure_change / reasoning_order / prompt_change` 只是**候选思路参考，可能有损、误诊或偏向单指标，并非强制指令**。逐类回到「当前 prompt（parent）」核对后再决定本刀方案：",
            "- 每类写进 `candidate.json.diagnosis_check`：现状判读（仍然存在/部分解决/已解决/聚类误诊）、当前 prompt 证据位置、本刀对该聚类的处理决定与理由（`adopted` / `rejected_or_revised`）、因果链，以及 `non_interference_guard`（跨尺无损隔离设计）。",
            "- **结构与改法原则**：优先采用「不新增输出键」的方式，在现有输出字段与章节框架内理顺推理顺序、职责分工或规则边界（一般无需新增或删减字段）。",
            "- **单刀聚焦与编辑距离参考建议**：`diagnosis_check` 要求核查所有聚类，但**不要求在一刀内同时捆绑所有聚类**。包内的「编辑距离预算」只是步幅控制器根据近期评测结果给出的建议步幅（REVERT 后会偏向建议小步幅）；**我们的主目标是提升指标**，当解决核心问题需要合理的大改动时完全允许，不要迫于小预算只做零碎的就地改；暂不处理的次要问题在 `diagnosis_check.adopted` 中写明「本刀延期」及后续处理思路。",
        ]
        diag_lines.append(
            "- **多指标协同原则**：任何改动都应注意作用域隔离，避免把针对局部机制的规则扩写成全局冻结而覆盖或伤害另一指标已生效的机制。"
        )
        if amplitude_mode(cfg) != "none":
            diag_lines.append("- 包内编辑距离预算为参考建议；不要为凑字数硬改，也不要因建议步幅小而放弃合理的大改动。")
    sections.append("\n".join(diag_lines))
    clusters_text = clusters.read_text(encoding="utf-8") if clusters.is_file() else "## 机制聚类\n\n（缺）"
    if not catalog.is_file() and (analysis.apo_dir / "metrics_summary.json").is_file():
        try:
            from .catalog import build_catalog

            build_catalog(cfg, analysis)
        except Exception:  # noqa: BLE001
            pass
    catalog_text = catalog.read_text(encoding="utf-8") if catalog.is_file() else "## 失败清单\n\n（缺）"
    sections.extend([
        "## 当前 prompt（parent）\n\n" + "\n\n".join(prompt_blocks),
        clusters_text,
        catalog_text,
    ])
    user = "\n\n".join(sections)

    out_dir = cfg.workspace / "packets"
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = f"round_{round_no:03d}"
    (out_dir / f"{stem}.system.md").write_text(system, encoding="utf-8")
    (out_dir / f"{stem}.user.md").write_text(user, encoding="utf-8")
    combined = system + "\n\n---\n\n" + user
    (out_dir / f"{stem}.md").write_text(combined, encoding="utf-8")
    meta = {
        "round": round_no,
        "parent": parent,
        "parent_reason": parent_reason,
        "analysis_run": analysis.run_id,
        "backend": backend,
        "candidate_dir": cfg.rel(candidate_dir) if candidate_dir else None,
        "scope_decision": scope_decision,
        "chars": len(combined),
    }
    (out_dir / f"{stem}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {"system": system, "user": user, "path": cfg.rel(out_dir / f"{stem}.md"), "meta": meta}

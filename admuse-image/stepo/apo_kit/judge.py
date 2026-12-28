"""KEEP 判决员：读 parent / 本刀多次全量数字、改造预期、历史经验，输出 KEEP 或 REVERT。

默认走 `llm` 段（标准 OpenAI 兼容接口）。`gate.judge` 也可写成插件路径。
护栏否决不经过判决员（见 `gate.guardrail_veto`）。
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import pstdev
from typing import Any

from .config import Config
from .experience import lessons_for_prompt
from .gate import mean_rates, plugin_judge
from .lineage import Lineage
from .llm import LLMError, chat, extract_json, last_user_text, settings_for
from .system_prompts import system_prompt
from .verifier import candidate_info


def _candidate_info(cfg: Config, lineage: Lineage, version: str) -> dict[str, Any]:
    try:
        return candidate_info(cfg, lineage, version)
    except Exception:  # noqa: BLE001
        return dict(lineage.version(version).get("candidate") or {})


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:.1f}%"


def _pp(value: float | None) -> str:
    return "—" if value is None else f"{value * 100:+.1f}pp"


def _spread_pp(vals: list[float]) -> str:
    if len(vals) < 2:
        return "—"
    return f"{(max(vals) - min(vals)) * 100:.1f}pp（sd {(pstdev(vals) * 100):.1f}）"


def metric_rows(cfg: Config, cand_runs: list[dict[str, Any]], parent_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cm, pm = mean_rates(cand_runs), mean_rates(parent_runs)
    rows = []
    wanted = list(cfg.primary_metrics) + list(cfg.guardrail_metrics)
    seen: set[str] = set()
    for spec in wanted + [m for m in cfg.metrics if m.role == "observe"]:
        if spec.id in seen:
            continue
        seen.add(spec.id)
        c, p = cm.get(spec.id), pm.get(spec.id)
        delta = None if c is None or p is None else c - p
        parent_vals = [float(r[spec.id]) for r in parent_runs if r.get(spec.id) is not None]
        cand_vals = [float(r[spec.id]) for r in cand_runs if r.get(spec.id) is not None]
        rows.append({
            "id": spec.id,
            "title": spec.title,
            "role": spec.role,
            "parent_mean": p,
            "cand_mean": c,
            "delta": delta,
            "parent_spread": _spread_pp(parent_vals),
            "cand_spread": _spread_pp(cand_vals),
            "parent_runs": [_pct(v) for v in parent_vals],
            "cand_runs": [_pct(v) for v in cand_vals],
        })
        for dim in spec.dimensions:
            key = f"{spec.id}.{dim}"
            cd, pd = cm.get(key), pm.get(key)
            rows.append({
                "id": key,
                "title": dim,
                "role": "dimension",
                "parent_mean": pd,
                "cand_mean": cd,
                "delta": None if cd is None or pd is None else cd - pd,
                "parent_spread": "—",
                "cand_spread": "—",
                "parent_runs": [],
                "cand_runs": [],
            })
    return rows


def _table(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| 尺 | 角色 | parent 均 | 本刀均 | Δ | parent 三次 | 本刀三次 | parent 极差 | 本刀极差 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| `{row['id']}` | {row['role']} | {_pct(row['parent_mean'])} | {_pct(row['cand_mean'])} | "
            f"{_pp(row['delta'])} | {', '.join(row['parent_runs']) or '—'} | "
            f"{', '.join(row['cand_runs']) or '—'} | {row['parent_spread']} | {row['cand_spread']} |"
        )
    return "\n".join(lines)


def _history_brief(lineage: Lineage, n: int = 12) -> str:
    rows = lineage.data.get("history") or []
    if not rows:
        return "（还没有 KEEP/REVERT 判决）"
    lines = []
    for entry in rows[-n:]:
        lines.append(
            f"- 第 {entry.get('round')} 刀 `{entry.get('version')}` parent `{entry.get('parent')}` → "
            f"{entry.get('decision')}：{'; '.join(entry.get('reasons') or [])[:240]}"
        )
    return "\n".join(lines)


def build_judge_user(cfg: Config, lineage: Lineage, cand: str, parent: str) -> str:
    cand_runs = [r.get("rates") or {} for r in lineage.runs(cand, "full")]
    parent_runs = [r.get("rates") or {} for r in lineage.runs(parent, "full")]
    info = _candidate_info(cfg, lineage, cand)
    rows = metric_rows(cfg, cand_runs, parent_runs)
    spec = cfg.section("gate").get("judge")
    if isinstance(spec, dict) and spec.get("lessons_tail"):
        tail = int(spec["lessons_tail"])
    else:
        tail = int(cfg.section("verifier").get("lessons_tail") or cfg.section("optimizer").get("lessons_tail") or 20)
    parts = [
        f"本刀版本：`{cand}`",
        f"对照 parent：`{parent}`",
        f"本刀全量次数：{len(cand_runs)}；parent 全量次数：{len(parent_runs)}",
        "",
        "## 数字",
        _table(rows),
        "",
        "## 本刀改造预期",
        json.dumps({
            "mechanism": info.get("mechanism"),
            "expectation": info.get("expectation") or info.get("expected") or info.get("proposal"),
            "conflict": (info.get("proposal") or {}).get("conflict") if isinstance(info.get("proposal"), dict) else info.get("conflict"),
        }, ensure_ascii=False, indent=2)[:4000],
        "",
        "## 历史 KEEP/REVERT",
        _history_brief(lineage),
        "",
        "## 历史经验（lessons.md）",
        lessons_for_prompt(cfg, tail, exclude=cand),
        "",
        "只输出一行 JSON：{\"decision\":\"KEEP 或 REVERT\",\"reasons\":[\"...\"]}",
    ]
    return "\n".join(parts)


def parse_decision(text: str) -> dict[str, Any]:
    data = extract_json(text)
    if not isinstance(data, dict):
        raise LLMError(f"判决员输出不是对象：{text[:200]}")
    decision = str(data.get("decision") or "").strip().upper()
    if decision not in {"KEEP", "REVERT"}:
        raise LLMError(f"判决员 decision 必须是 KEEP 或 REVERT，收到 {data.get('decision')!r}")
    reasons = data.get("reasons") or []
    if isinstance(reasons, str):
        reasons = [reasons]
    reasons = [str(r).strip() for r in reasons if str(r).strip()]
    if not reasons:
        reasons = [f"判决员判定 {decision}（未写理由）"]
    return {"pass": decision == "KEEP", "decision": decision, "reasons": reasons, "raw": data}


def _heuristic_keep(cfg: Config, user: str) -> str:
    """mock：两把都升 KEEP；都降 REVERT；一升一降看幅度（≥3pp 算明显，≤2.5pp 算轻微）。"""
    # 从 user 表里抠 primary 行的 Δ。失败则 KEEP（玩具循环）。
    deltas: dict[str, float] = {}
    ids = [m.id for m in cfg.primary_metrics]
    for line in user.splitlines():
        if not line.startswith("| `"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 5 or cells[1] != "primary":
            continue
        mid = cells[0].strip("`")
        delta_s = cells[4]
        if delta_s.endswith("pp") and delta_s[0] in "+-":
            try:
                deltas[mid] = float(delta_s.replace("pp", "")) / 100.0
            except ValueError:
                pass
    if not deltas:
        return json.dumps({"decision": "KEEP", "reasons": ["mock：读不到 Δ，默认 KEEP"]}, ensure_ascii=False)
    vals = [deltas.get(i, 0.0) for i in ids] or list(deltas.values())
    ups = [v for v in vals if v > 0]
    downs = [v for v in vals if v < 0]
    if not ups and not downs:
        return json.dumps({"decision": "REVERT", "reasons": ["mock：全部 primary 持平无净收益"]}, ensure_ascii=False)
    if downs and not ups:
        return json.dumps({"decision": "REVERT", "reasons": ["mock：全部 primary 下降"]}, ensure_ascii=False)
    if ups and not downs:
        return json.dumps({"decision": "KEEP", "reasons": ["mock：全部 primary 上升"]}, ensure_ascii=False)
    up, down = max(ups), min(downs)
    if up * 100 >= 2.0 and abs(down) * 100 <= 2.5:
        decision, why = "KEEP", "mock：一尺明显升、另一尺轻微降"
    elif abs(down) * 100 >= 3.0:
        decision, why = "REVERT", "mock：一尺升但另一尺明显下降"
    else:
        decision, why = ("KEEP" if up > abs(down) else "REVERT"), "mock：灰区按净收益"
    return json.dumps({"decision": decision, "reasons": [why]}, ensure_ascii=False)


def run_keep_judge(cfg: Config, lineage: Lineage, cand: str, parent: str, *, stage: str = "final") -> dict[str, Any]:
    payload = {"stage": stage, "cand": cand, "parent": parent}
    plugged = plugin_judge(cfg, payload)
    if plugged is not None:
        return plugged
    user = build_judge_user(cfg, lineage, cand, parent)
    judge_cfg = cfg.section("gate").get("judge")
    if not isinstance(judge_cfg, dict):
        judge_cfg = {}
    system = system_prompt(cfg, "keep_judge")
    backend = str(judge_cfg.get("backend") or cfg.section("judge").get("backend") or "llm").strip().lower()
    if backend == "command":
        from .agent import _run_command

        sec = {**cfg.section("verifier"), **cfg.section("judge"), **judge_cfg}
        if str(cfg.env.get("APO_LLM_BACKEND") or "").lower() == "mock":
            text = _heuristic_keep(cfg, user)
        else:
            text = _run_command(
                cfg,
                sec,
                system + "\n\n---\n\n" + user,
                "keep_judge",
                max_attempts=int(sec.get("max_attempts") or 2),
            )
    else:
        settings = settings_for(cfg, "gate")
        if judge_cfg.get("model"):
            settings.model = str(judge_cfg["model"])
        if judge_cfg.get("timeout_s"):
            settings.timeout_s = float(judge_cfg["timeout_s"])
        text = chat(
            settings,
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            purpose="keep_judge",
            mock=lambda messages: _heuristic_keep(cfg, last_user_text(messages)),
        )
    out = parse_decision(text)
    out["stage"] = stage
    dump_dir: Path = cfg.workspace / "keep_judge"
    dump_dir.mkdir(parents=True, exist_ok=True)
    (dump_dir / f"{cand}.json").write_text(
        json.dumps({"user": user, **{k: v for k, v in out.items() if k != "raw"}, "raw": out.get("raw")}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (dump_dir / f"{cand}.prompt.md").write_text(system + "\n---\n" + user + "\n", encoding="utf-8")
    return out

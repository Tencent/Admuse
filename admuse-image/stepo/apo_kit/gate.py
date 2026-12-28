"""KEEP 闸门。

默认由代码按阈值判定；`gate.judge` 打开后，全量跑满 repeats 次交给判决员（LLM 或插件）。
r1 仍用代码决定要不要复测：
- `threshold`：任一 primary r1 不高于 parent 即停；
- `collapsed`：只有护栏触底或全部 primary 都低于 parent 才停（避免「一尺升一尺微降」在 r1 被误杀）；
- `always`：r1 不因主尺高低停刀，必须跑满 repeats（误伤比/判决用三次多数票）。护栏触底（veto_below）仍可立刻停。
"""

from __future__ import annotations

from statistics import mean
from typing import Any

from .config import Config
from .plugins import load_callable


def _rate(rates: dict[str, Any], key: str) -> float | None:
    value = rates.get(key)
    return None if value is None else float(value)


def _pp(value: float) -> str:
    return f"{value * 100:+.1f}pp"


def _guardrail_checks(cfg: Config, cand: dict[str, Any], parent: dict[str, Any], *, drop_key: str) -> list[str]:
    fails = []
    for metric in cfg.guardrail_metrics:
        c, p = _rate(cand, metric.id), _rate(parent, metric.id)
        if c is None:
            continue
        if metric.veto_below is not None and c < metric.veto_below:
            fails.append(f"护栏 `{metric.id}`={c:.1%} 低于底线 {metric.veto_below:.0%}")
        limit = getattr(metric, drop_key)
        if limit is not None and p is not None and (p - c) * 100 > limit:
            fails.append(f"护栏 `{metric.id}` 下降 {(p - c) * 100:.1f}pp，超过 {limit:g}pp")
    return fails


def mean_rates(runs: list[dict[str, Any]]) -> dict[str, float]:
    keys = {k for r in runs for k in r}
    out = {}
    for key in keys:
        vals = [float(r[key]) for r in runs if r.get(key) is not None]
        if vals:
            out[key] = mean(vals)
    return out


def guardrail_veto(cfg: Config, cand_runs: list[dict[str, Any]], parent_runs: list[dict[str, Any]]) -> list[str]:
    """护栏否决（判决员之前的硬闸）。"""
    cm, pm = mean_rates(cand_runs), mean_rates(parent_runs)
    return _guardrail_checks(cfg, cm, pm, drop_key="full_max_drop_pp")


def judge_spec(cfg: Config) -> dict[str, Any] | str | None:
    raw = cfg.section("gate").get("judge")
    if not raw:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, dict):
        return raw
    return None


def judge_stages(cfg: Config) -> set[str]:
    spec = judge_spec(cfg)
    if spec is None:
        return set()
    if isinstance(spec, str):
        return {"final"}
    raw = spec.get("stages")
    if not raw:
        return {"final"}
    items = raw if isinstance(raw, list) else [raw]
    return {str(x) for x in items}


def uses_keep_judge(cfg: Config, stage: str = "final") -> bool:
    return stage in judge_stages(cfg)


def r1_mode(cfg: Config) -> str:
    spec = cfg.gate_full().get("r1")
    mode = "threshold"
    if isinstance(spec, dict) and spec.get("mode"):
        mode = str(spec["mode"]).strip().lower()
    return mode if mode in ("threshold", "collapsed", "always") else "threshold"


def plugin_judge_path(cfg: Config) -> str | None:
    spec = judge_spec(cfg)
    if isinstance(spec, str):
        return spec
    if isinstance(spec, dict):
        for key in ("plugin", "target", "python"):
            if spec.get(key):
                return str(spec[key])
    return None


def plugin_judge(cfg: Config, payload: dict[str, Any]) -> dict[str, Any] | None:
    """`gate.judge` 写成插件路径，或 dict 里带 `plugin`/`target`。"""
    path = plugin_judge_path(cfg)
    if not path:
        return None
    out = load_callable(path, cfg.root)(cfg, payload)
    if not isinstance(out, dict) or "pass" not in out:
        raise ValueError(f"gate.judge 必须返回带 pass 的 dict，收到 {out!r}")
    out.setdefault("stage", payload.get("stage") or "custom")
    out.setdefault("reasons", [])
    return out


def pilot_gate(cfg: Config, cand: dict[str, Any], parent: dict[str, Any]) -> dict[str, Any]:
    ups, reasons = [], []
    for metric in cfg.primary_metrics:
        c, p = _rate(cand, metric.id), _rate(parent, metric.id)
        if c is not None and p is not None:
            reasons.append(f"primary `{metric.id}` {p:.1%} → {c:.1%}（{_pp(c - p)}）")
            if c > p:
                ups.append(metric.id)
        for dim in metric.dimensions:
            key = f"{metric.id}.{dim}"
            cd, pd = _rate(cand, key), _rate(parent, key)
            if cd is not None and pd is not None and cd > pd:
                ups.append(key)
    guard = _guardrail_checks(cfg, cand, parent, drop_key="pilot_max_drop_pp")
    passed = bool(ups) and not guard
    if not ups:
        reasons.append("primary 尺及其子维度都没有上升")
    else:
        reasons.append("上升：" + ", ".join(ups))
    reasons.extend(guard)
    return {"stage": "pilot", "pass": passed, "reasons": reasons}


def full_r1_gate(cfg: Config, r1: dict[str, Any], parent_runs: list[dict[str, Any]]) -> dict[str, Any]:
    reasons, ok = [], True
    if not parent_runs:
        return {"stage": "full_r1", "pass": False, "reasons": ["parent 没有全量 run，先跑 baseline"]}
    vs = cfg.r1_vs()
    below: list[str] = []
    for metric in cfg.r1_metrics():
        parent_vals = [v for v in (_rate(r, metric.id) for r in parent_runs) if v is not None]
        c = _rate(r1, metric.id)
        if c is None or not parent_vals:
            ok = False
            reasons.append(f"`{metric.id}` 缺数据")
            continue
        ref = mean(parent_vals) if vs == "mean" else max(parent_vals)
        label = "parent 均值" if vs == "mean" else "parent 上沿"
        reasons.append(f"`{metric.id}` r1={c:.1%}，{label}={ref:.1%}")
        if c <= ref:
            below.append(metric.id)
            if r1_mode(cfg) == "threshold":
                ok = False
    mode = r1_mode(cfg)
    if mode == "always":
        if below:
            reasons.append("r1.mode=always：主尺 r1 不作为停刀依据，继续复测至 repeats 满次后再判决")
    elif mode == "collapsed":
        needed = [m.id for m in cfg.r1_metrics()]
        if needed and below and set(below) >= set(needed):
            ok = False
            reasons.append("全部 primary 尺 r1 都不高于 parent，不再复测")
        elif below:
            reasons.append("部分 primary 低于 parent，r1.mode=collapsed：仍复测，交判决员看三次均值")
    hard = [g for g in _guardrail_checks(cfg, r1, {}, drop_key="full_max_drop_pp") if "底线" in g]
    if hard:
        ok = False
        reasons.extend(hard)
    return {"stage": "full_r1", "pass": ok, "reasons": reasons}


def final_gate(cfg: Config, cand_runs: list[dict[str, Any]], parent_runs: list[dict[str, Any]]) -> dict[str, Any]:
    cm, pm = mean_rates(cand_runs), mean_rates(parent_runs)
    reasons, ok = [], True
    for metric in cfg.primary_metrics:
        c, p = cm.get(metric.id), pm.get(metric.id)
        if c is None or p is None:
            ok = False
            reasons.append(f"`{metric.id}` 缺均值")
            continue
        reasons.append(
            f"primary `{metric.id}` 均值 {p:.1%} → {c:.1%}（{_pp(c - p)}，{len(cand_runs)} 次 vs {len(parent_runs)} 次）"
        )
        if c <= p:
            ok = False
    guard = _guardrail_checks(cfg, cm, pm, drop_key="full_max_drop_pp")
    if guard:
        ok = False
        reasons.extend(guard)
    return {"stage": "final", "pass": ok, "reasons": reasons, "cand_mean": cm, "parent_mean": pm}

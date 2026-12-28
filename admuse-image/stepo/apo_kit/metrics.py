"""指标接口：每把尺归一化成逐 case 记录，再汇总、并失败集。

归一化记录（`workspace/runs/<run>/metrics/<metric_id>.jsonl` 每行一条）：

    {"case_id": "123", "pass": true|false|null, "score": 0.8|null,
     "dims": {"layout": true, "color": false},          # 有子维度时
     "units": [{"id": "3", "pass": false, "reason": "..."}],  # 有失败单元（如某个分镜/子单元）时
     "reasons": ["..."]}

`pass=null` 表示该 case 这把尺没测出结果（不进分母）。

evaluator 三种写法（apo.yaml 的 evaluators 段）：
- `type: jsonl`：直接读管线已经产出的 jsonl，用字段表达式映射成上面的格式（不写代码）。
- `type: command`：先跑一条命令产出文件，再按 jsonl 映射或标准格式读。
- `type: python`：`target: plugins/evaluators.py:函数`，函数收 (ctx, metric) 返回记录列表。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable

from .config import Config, ConfigError, MetricSpec
from .extract import check_predicate, get_path
from .plugins import load_callable
from .runner import RunContext, run_shell
from .templating import fill

PASS_WORDS = {"PASS", "MATCH", "TRUE", "OK", "SUCCESS", "YES", "1"}


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    return rows


def write_jsonl(path: Path, rows: Iterable[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _as_bool(value: Any) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().upper()
    if text in PASS_WORDS:
        return True
    if text in {"", "NONE", "NULL", "NOT_EVALUABLE", "MISSING", "N/A"}:
        return None
    return False


def _text_list(value: Any) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        value = [value]
    out = []
    for item in value:
        out.append(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
    return [x for x in out if x]


def normalize_record(cfg: Config, raw: dict[str, Any], norm_rule: dict | None = None) -> dict[str, Any] | None:
    cid = cfg.normalize_case_id(raw.get("case_id"), norm_rule)
    if not cid:
        return None
    dims = {str(k): _as_bool(v) for k, v in (raw.get("dims") or {}).items()}
    units = []
    for i, unit in enumerate(raw.get("units") or []):
        if not isinstance(unit, dict):
            continue
        units.append(
            {
                "id": str(unit.get("id", i)),
                "pass": bool(_as_bool(unit.get("pass"))),
                "reason": str(unit.get("reason") or ""),
            }
        )
    score = raw.get("score")
    try:
        score = None if score is None else float(score)
    except (TypeError, ValueError):
        score = None
    return {
        "case_id": cid,
        "pass": _as_bool(raw.get("pass")),
        "score": score,
        "dims": dims,
        "units": units,
        "reasons": _text_list(raw.get("reasons")),
    }


def records_from_mapping(cfg: Config, rows: list[dict[str, Any]], mapping: dict[str, Any]) -> list[dict[str, Any]]:
    """把任意 jsonl 行按字段表达式映射成归一化记录。"""
    case_expr = mapping.get("case_id", "case_id")
    norm = mapping.get("case_id_normalize")
    skip_rules = mapping.get("skip_if") or []
    if isinstance(skip_rules, dict):
        skip_rules = [skip_rules]
    dedup = mapping.get("dedup", "last")
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        if any(check_predicate(get_path(row, rule.get("expr")), rule) for rule in skip_rules):
            continue
        cid = cfg.normalize_case_id(get_path(row, case_expr), norm)
        if not cid:
            continue
        dims: dict[str, bool | None] = {}
        dspec = mapping.get("dims")
        if dspec:
            dval = get_path(row, dspec.get("expr", "dims"))
            pass_values = {str(x).upper() for x in dspec.get("pass_values", ["match", "pass", True])}
            fail_values = dspec.get("fail_values")
            fail_set = None if fail_values is None else {str(x).upper() for x in fail_values}
            if isinstance(dval, dict):
                for key, val in dval.items():
                    sval = str(val).upper()
                    if sval in pass_values:
                        dims[str(key)] = True
                    elif fail_set is None or sval in fail_set:
                        dims[str(key)] = False
                    else:
                        dims[str(key)] = None
        units: list[dict[str, Any]] = []
        uspec = mapping.get("units")
        if uspec:
            items = get_path(row, uspec.get("expr")) or []
            if isinstance(items, dict):
                items = [{"id": k, **(v if isinstance(v, dict) else {"value": v})} for k, v in items.items()]
            for i, item in enumerate(items if isinstance(items, list) else []):
                pspec = uspec.get("pass")
                upass = check_predicate(get_path(item, pspec.get("expr")), pspec) if isinstance(pspec, dict) else False
                units.append(
                    {
                        "id": str(get_path(item, uspec["id"]) if uspec.get("id") else i),
                        "pass": bool(upass),
                        "reason": str(get_path(item, uspec.get("reason")) or "") if uspec.get("reason") else "",
                    }
                )
        pspec = mapping.get("pass")
        passed: bool | None
        if pspec == "from_dims":
            vals = list(dims.values())
            passed = None if not vals or any(v is None for v in vals) else all(vals)
        elif pspec == "from_units":
            passed = all(u["pass"] for u in units) if units else None
        elif isinstance(pspec, dict):
            value = get_path(row, pspec.get("expr"))
            if value is None and not pspec.get("missing_is_fail"):
                passed = None
            else:
                passed = check_predicate(value, pspec)
        else:
            passed = _as_bool(get_path(row, str(pspec or "pass")))
        score = get_path(row, mapping["score"]) if mapping.get("score") else None
        record = normalize_record(
            cfg,
            {
                "case_id": cid,
                "pass": passed,
                "score": score,
                "dims": dims,
                "units": units,
                "reasons": get_path(row, mapping["reasons"]) if mapping.get("reasons") else None,
            },
            norm_rule={},
        )
        if record is None:
            continue
        if dedup == "first" and cid in out:
            continue
        out[cid] = record
    return list(out.values())


def evaluator_spec(cfg: Config, metric: MetricSpec) -> dict[str, Any]:
    ev = metric.evaluator
    if isinstance(ev, str):
        spec = cfg.section("evaluators").get(ev)
        if not isinstance(spec, dict):
            raise ConfigError(f"指标 {metric.id} 引用的 evaluator `{ev}` 未声明")
        return spec
    if isinstance(ev, dict):
        return ev
    raise ConfigError(f"指标 {metric.id} 的 evaluator 写法不对：{ev!r}")


def run_evaluator(cfg: Config, ctx: RunContext, metric: MetricSpec) -> list[dict[str, Any]]:
    spec = evaluator_spec(cfg, metric)
    kind = str(spec.get("type") or "jsonl")
    if kind == "python":
        func = load_callable(str(spec["target"]), cfg.root)
        raw = func(ctx, metric) or []
        recs = [normalize_record(cfg, r) for r in raw if isinstance(r, dict)]
        return [r for r in recs if r]
    if kind == "command":
        run_shell(cfg, fill(str(spec["command"]), ctx.placeholders(metric_id=metric.id)), ctx=ctx,
                  timeout_s=float(spec.get("timeout_s") or 0) or None, what=f"evaluator {metric.id}")
        path = ctx.path(str(spec["output"]), metric_id=metric.id)
    elif kind in ("jsonl", "standard"):
        path = ctx.path(str(spec["path"]), metric_id=metric.id)
    else:
        raise ConfigError(f"未知 evaluator type={kind}（jsonl | command | python | standard）")
    rows = load_jsonl(path)
    if not rows and spec.get("required", True):
        msg = f"指标 {metric.id} 的文件为空或不存在：{path}"
        # 主尺/护栏缺数据不是「得 0 分」，静默记 null 会让昂贵评测白跑后才在闸门处暴露。
        if metric.role in ("primary", "guardrail"):
            raise ConfigError(msg + "（主尺/护栏 evaluator 必须产出数据，请先修评测管线）")
        print(f"[apo-kit] 警告：{msg}", flush=True)
    if kind == "standard" or spec.get("format") == "standard":
        recs = [normalize_record(cfg, r) for r in rows]
        return [r for r in recs if r]
    return records_from_mapping(cfg, rows, spec)


def summarize_metric(metric: MetricSpec, records: list[dict[str, Any]]) -> dict[str, Any]:
    per_case = {r["case_id"]: r["pass"] for r in records}
    evaluated = [v for v in per_case.values() if v is not None]
    n = len(evaluated)
    passes = sum(1 for v in evaluated if v)
    dim_names = list(metric.dimensions) or sorted({d for r in records for d in r.get("dims", {})})
    dims: dict[str, dict[str, Any]] = {}
    for dim in dim_names:
        vals = [r["dims"].get(dim) for r in records if r["dims"].get(dim) is not None]
        match = sum(1 for v in vals if v)
        dims[dim] = {"n": len(vals), "match": match, "rate": round(match / len(vals), 4) if vals else None}
    return {
        "metric_id": metric.id,
        "title": metric.title,
        "role": metric.role,
        "n": n,
        "passes": passes,
        "rate": round(passes / n, 4) if n else None,
        "n_missing": sum(1 for v in per_case.values() if v is None),
        "dims": dims,
        "per_case": per_case,
    }


def flat_rates(summary: dict[str, Any]) -> dict[str, float | None]:
    out: dict[str, float | None] = {}
    for mid, row in (summary.get("metrics") or {}).items():
        out[mid] = row.get("rate")
        for dim, drow in (row.get("dims") or {}).items():
            out[f"{mid}.{dim}"] = drow.get("rate")
    return out


def evaluate_run(cfg: Config, ctx: RunContext) -> dict[str, Any]:
    allowed = set(ctx.case_ids)
    metrics_out: dict[str, Any] = {}
    for metric in cfg.metrics:
        records = run_evaluator(cfg, ctx, metric)
        if allowed:
            records = [r for r in records if r["case_id"] in allowed]
        write_jsonl(ctx.apo_dir / "metrics" / f"{metric.id}.jsonl", records)
        metrics_out[metric.id] = summarize_metric(metric, records)
        if metric.role in ("primary", "guardrail") and metrics_out[metric.id]["rate"] is None:
            raise ConfigError(
                f"指标 {metric.id} 有记录但无一例可判定（n=0）：{ctx.apo_dir / 'metrics' / (metric.id + '.jsonl')}，"
                "请先修评测管线，不要把缺数据记成 null 继续跑"
            )
    summary = {"run_id": ctx.run_id, "version": ctx.version, "split": ctx.split, "metrics": metrics_out}
    summary["rates"] = flat_rates(summary)
    (ctx.apo_dir / "metrics_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    fails = fail_set(cfg, summary)
    (ctx.apo_dir / "fail_set.json").write_text(
        json.dumps(fails, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def fail_set(cfg: Config, summary: dict[str, Any]) -> dict[str, list[str]]:
    """失败集 = 任一参与失败集的指标判 FAIL 的 case；值是该 case 失败的指标列表。"""
    out: dict[str, list[str]] = {}
    for metric in cfg.metrics:
        if not metric.in_fail_set:
            continue
        row = (summary.get("metrics") or {}).get(metric.id) or {}
        for cid, passed in (row.get("per_case") or {}).items():
            if passed is False:
                out.setdefault(cid, []).append(metric.id)
    return dict(sorted(out.items()))


def load_summary(ctx: RunContext) -> dict[str, Any]:
    path = ctx.apo_dir / "metrics_summary.json"
    if not path.is_file():
        raise FileNotFoundError(f"{ctx.run_id} 还没算指标（缺 {path}）")
    return json.loads(path.read_text(encoding="utf-8"))


def load_fail_set(ctx: RunContext) -> dict[str, list[str]]:
    path = ctx.apo_dir / "fail_set.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def load_case_records(ctx: RunContext) -> dict[str, dict[str, dict[str, Any]]]:
    """{case_id: {metric_id: record}}"""
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for path in sorted((ctx.apo_dir / "metrics").glob("*.jsonl")):
        for rec in load_jsonl(path):
            out.setdefault(rec["case_id"], {})[path.stem] = rec
    return out

"""轨迹收集接口：把任意管线的逐 case 产物归一成同一种轨迹 JSON。

两种写法（apo.yaml 的 trajectory 段）：

1. 声明式 `spec: ./trajectory.yaml`：写清 case 在哪、读哪些文件、取哪些字段、哪些图。
   不写代码，换任务只换这份 yaml。可选 `python: 文件.py:函数` 做后处理补字段。
2. 纯代码 `python: plugins/collector.py:collect`（不写 spec 时）：
   `collect(ctx, case_id) -> dict | None`，返回下面的轨迹结构。

归一化轨迹（`workspace/runs/<run>/trajectories/<case_id>.json`）：

    {"schema": "apo_trajectory.v1", "case_id": "...", "run_id": "...",
     "inputs":  {名字: 值},                       # 任务输入（商品事实、用户需求…）
     "steps":   [{"name", "editable", "input", "output", "reasoning", "extra": {}}],
     "outputs": {名字: 值},                       # 最终产物（文本 / 结构化输出）
     "images":  [{"role", "label", "path"}],      # 送审查员看的图，label 是法定名称
     "catalog": {名字: 值},                       # 写进失败清单的简短上下文
     "source":  {"case_dir": "...", "spec": "..."}}

`editable: true` 的步骤是吃被优化 prompt 的那一步，审查员会看到它的完整输入。
"""

from __future__ import annotations

import glob as globlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import Config, ConfigError
from .extract import get_path
from .metrics import load_case_records, load_jsonl
from .plugins import load_callable
from .runner import RunContext, run_shell
from .templating import fill

SCHEMA = "apo_trajectory.v1"
ROLE_ORDER = ("grid", "output", "target", "reference", "other")


@dataclass
class CaseRef:
    case_id: str
    case_dir: Path | None
    row: dict[str, Any] | None = None


def load_spec(cfg: Config) -> dict[str, Any] | None:
    rel = cfg.section("trajectory").get("spec")
    if not rel:
        return None
    path = cfg.resolve(rel)
    if not path.is_file():
        raise ConfigError(f"trajectory.spec 不存在：{path}")
    spec = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    from .config import expand_vars

    return expand_vars(spec, cfg.env)


def _natural_key(text: str) -> list[Any]:
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", text)]


def _read_source(path: Path, fmt: str) -> Any:
    if fmt == "text":
        return path.read_text(encoding="utf-8", errors="replace")
    if fmt == "jsonl":
        return load_jsonl(path)
    if fmt == "yaml":
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    return json.loads(path.read_text(encoding="utf-8"))


def _locate(ctx: RunContext, base: Path | None, template: str, case_id: str) -> list[Path]:
    text = fill(template, ctx.placeholders(case_id=case_id, case_dir=str(base or "")))
    path = Path(text).expanduser()
    if not path.is_absolute():
        if base is None:
            path = ctx.cfg.resolve(text)
        else:
            path = base / text
    matches = sorted(globlib.glob(str(path)), key=_natural_key)
    return [Path(m) for m in matches]


class DeclarativeCollector:
    def __init__(self, cfg: Config, ctx: RunContext, spec: dict[str, Any]):
        self.cfg = cfg
        self.ctx = ctx
        self.spec = spec
        raw_tr = spec.get("truncate", 4000)
        if raw_tr in (0, False, "full", "none", "off"):
            self.truncate = 0
        else:
            self.truncate = int(raw_tr or 4000)
        self.case_records = load_case_records(ctx)
        self._cases: dict[str, CaseRef] | None = None

    # ---------- case 枚举 ----------
    def cases(self) -> dict[str, CaseRef]:
        if self._cases is not None:
            return self._cases
        cases_spec = self.spec.get("cases") or {}
        norm = cases_spec.get("case_id_normalize")
        out: dict[str, CaseRef] = {}
        if cases_spec.get("glob"):
            for path in _locate(self.ctx, None, str(cases_spec["glob"]), ""):
                if not path.is_dir():
                    continue
                id_spec = cases_spec.get("id", "dirname")
                if id_spec == "dirname":
                    raw_id: Any = path.name
                else:
                    ref = CaseRef(case_id="", case_dir=path)
                    raw_id = self._value(ref, id_spec, raw=True)
                cid = self.cfg.normalize_case_id(raw_id, norm)
                if cid:
                    out.setdefault(cid, CaseRef(case_id=cid, case_dir=path))
        elif cases_spec.get("jsonl"):
            rows = load_jsonl(self.ctx.path(str(cases_spec["jsonl"])))
            for row in rows:
                cid = self.cfg.normalize_case_id(get_path(row, cases_spec.get("id", "case_id")), norm)
                if not cid:
                    continue
                case_dir = None
                if cases_spec.get("case_dir"):
                    case_dir = self.ctx.path(str(cases_spec["case_dir"]), case_id=cid)
                out[cid] = CaseRef(case_id=cid, case_dir=case_dir, row=row)
        else:
            raise ConfigError("trajectory spec 的 cases 需要 glob（每 case 一个目录）或 jsonl（每行一个 case）")
        self._cases = out
        return out

    # ---------- 取值 ----------
    def _sources(self, ref: CaseRef) -> dict[str, Any]:
        cache_key = "_src_cache"
        cached = getattr(ref, cache_key, None)
        if cached is not None:
            return cached
        sources: dict[str, Any] = {
            "case": {"case_id": ref.case_id, "case_dir": str(ref.case_dir or "")},
            "row": ref.row or {},
            "metrics": self.case_records.get(ref.case_id, {}),
        }
        for name, sspec in (self.spec.get("sources") or {}).items():
            if isinstance(sspec, str):
                sspec = {"file": sspec}
            matches = _locate(self.ctx, ref.case_dir, str(sspec["file"]), ref.case_id)
            fmt = str(sspec.get("format") or _guess_format(str(sspec["file"])))
            if not matches:
                sources[name] = None
                continue
            try:
                sources[name] = _read_source(matches[0], fmt)
            except (OSError, json.JSONDecodeError, yaml.YAMLError) as exc:
                print(f"[apo-kit] {ref.case_id} 读 {matches[0]} 失败：{exc}", flush=True)
                sources[name] = None
        setattr(ref, cache_key, sources)
        return sources

    def _value(self, ref: CaseRef, vspec: Any, *, default_show: str | None = None, raw: bool = False) -> Any:
        if vspec is None:
            return None
        if isinstance(vspec, dict) and "const" in vspec:
            return vspec["const"]
        expr = vspec.get("expr") if isinstance(vspec, dict) else vspec
        show = (vspec.get("show") if isinstance(vspec, dict) else None) or default_show
        sources = self._sources(ref)
        src_name, _, path = str(expr).partition(":")
        if src_name not in sources:
            names = list(self.spec.get("sources") or {})
            if not names:
                raise ConfigError(f"表达式 {expr!r} 没写来源，且 spec 未声明 sources")
            src_name, path = names[0], str(expr)
        value = get_path(sources.get(src_name), path)
        if raw:
            return value
        return self._show(value, show)

    def _show(self, value: Any, show: str | None) -> Any:
        if value is None:
            return None
        show = show or ("full" if self.truncate == 0 else f"truncate:{self.truncate}")
        if show == "full":
            return value
        if show == "keys":
            return list(value.keys()) if isinstance(value, dict) else value
        if show.startswith("truncate:"):
            limit = int(show.split(":", 1)[1])
            text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=1)
            return text if len(text) <= limit else text[:limit] + f"…（截断，原长 {len(text)}）"
        return value

    # ---------- 组装 ----------
    def collect(self, case_id: str) -> dict[str, Any] | None:
        ref = self.cases().get(case_id)
        if ref is None:
            return None
        steps = []
        for sspec in self.spec.get("steps") or []:
            editable = bool(sspec.get("editable"))
            input_show = "full" if editable else None
            steps.append(
                {
                    "name": str(sspec.get("name") or f"step{len(steps)}"),
                    "editable": editable,
                    "input": self._value(ref, sspec.get("input"), default_show=input_show),
                    "output": self._value(ref, sspec.get("output")),
                    "reasoning": self._value(ref, sspec.get("reasoning")),
                    "extra": {k: self._value(ref, v) for k, v in (sspec.get("extra") or {}).items()},
                }
            )
        images = []
        for ispec in self.spec.get("images") or []:
            if ref.case_dir is None and not str(ispec.get("glob", "")).startswith("{"):
                continue
            paths = _locate(self.ctx, ref.case_dir, str(ispec["glob"]), ref.case_id)
            limit = ispec.get("limit")
            if limit:
                paths = paths[: int(limit)]
            start = int(ispec.get("start", 1))
            label = str(ispec.get("label") or "图{n}")
            for i, path in enumerate(paths):
                m_stem = re.search(r"_(\d+)$", path.stem)
                n_val = int(m_stem.group(1)) if m_stem else (start + i)
                images.append(
                    {
                        "role": str(ispec.get("role") or "other"),
                        "label": label.replace("{n}", str(n_val)).replace("{name}", path.name),
                        "path": str(path),
                    }
                )
        traj = {
            "schema": SCHEMA,
            "case_id": case_id,
            "run_id": self.ctx.run_id,
            "inputs": {k: self._value(ref, v) for k, v in (self.spec.get("inputs") or {}).items()},
            "steps": steps,
            "outputs": {k: self._value(ref, v) for k, v in (self.spec.get("outputs") or {}).items()},
            "images": images,
            "catalog": {k: self._value(ref, v, default_show="truncate:600") for k, v in (self.spec.get("catalog") or {}).items()},
            "source": {"case_dir": self.cfg.rel(ref.case_dir) if ref.case_dir else "", "spec": str(self.cfg.section("trajectory").get("spec") or "")},
        }
        return traj


def _guess_format(name: str) -> str:
    low = name.lower()
    if low.endswith(".jsonl"):
        return "jsonl"
    if low.endswith((".yaml", ".yml")):
        return "yaml"
    if low.endswith((".txt", ".md", ".log")):
        return "text"
    return "json"


def validate_trajectory(traj: dict[str, Any]) -> list[str]:
    problems = []
    if not traj.get("case_id"):
        problems.append("缺 case_id")
    for key in ("inputs", "outputs", "catalog"):
        if not isinstance(traj.get(key, {}), dict):
            problems.append(f"{key} 必须是对象")
    if not isinstance(traj.get("steps", []), list):
        problems.append("steps 必须是列表")
    for img in traj.get("images") or []:
        if not Path(str(img.get("path") or "")).is_file():
            problems.append(f"图片不存在：{img.get('path')}")
    return problems


def collect_trajectories(cfg: Config, ctx: RunContext, case_ids: list[str]) -> dict[str, Any]:
    tcfg = cfg.section("trajectory")
    out_dir = ctx.apo_dir / "trajectories"
    out_dir.mkdir(parents=True, exist_ok=True)
    # 若该 run 的原始 cases/ 目录已归档，但 apo_dir/trajectories/ 下已预置了含完整本地证据图的轨迹 JSON，则直接复用并校验图片存在性
    if not (ctx.run_dir / "cases").is_dir() and case_ids and all((out_dir / f"{cid}.json").is_file() for cid in case_ids):
        warnings_pre: dict[str, list[str]] = {}
        for cid in case_ids:
            p = out_dir / f"{cid}.json"
            traj = json.loads(p.read_text(encoding="utf-8"))
            probs = validate_trajectory(traj)
            if probs:
                warnings_pre[cid] = probs
                traj["images"] = [i for i in (traj.get("images") or []) if Path(str(i.get("path") or "")).is_file()]
                p.write_text(json.dumps(traj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        report_pre = {"collected": len(case_ids), "missing": [], "warnings": warnings_pre, "reused_existing": True}
        (ctx.apo_dir / "trajectories_report.json").write_text(
            json.dumps(report_pre, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return report_pre
    if tcfg.get("pre_command"):
        run_shell(cfg, fill(str(tcfg["pre_command"]), ctx.placeholders(fail_ids=",".join(case_ids))), ctx=ctx,
                  timeout_s=float(tcfg.get("pre_timeout_s") or 0) or None, what="trajectory.pre_command")
    spec = load_spec(cfg)
    collector = DeclarativeCollector(cfg, ctx, spec) if spec else None
    post = load_callable(str(tcfg["python"]), cfg.root) if tcfg.get("python") else None
    missing: list[str] = []
    warnings: dict[str, list[str]] = {}
    for cid in case_ids:
        if collector is not None:
            traj = collector.collect(cid)
            if traj is not None and post is not None:
                traj = post(traj, ctx) or traj
        else:
            traj = post(ctx, cid) if post else None
        if not traj:
            missing.append(cid)
            continue
        traj.setdefault("schema", SCHEMA)
        traj.setdefault("run_id", ctx.run_id)
        for key in ("inputs", "outputs", "catalog"):
            traj.setdefault(key, {})
        traj.setdefault("steps", [])
        traj.setdefault("images", [])
        problems = validate_trajectory(traj)
        if problems:
            warnings[cid] = problems
            traj["images"] = [i for i in traj["images"] if Path(str(i.get("path") or "")).is_file()]
        (out_dir / f"{cid}.json").write_text(json.dumps(traj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report = {"collected": len(case_ids) - len(missing), "missing": missing, "warnings": warnings}
    (ctx.apo_dir / "trajectories_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report


def load_trajectory(ctx: RunContext, case_id: str) -> dict[str, Any] | None:
    path = ctx.apo_dir / "trajectories" / f"{case_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

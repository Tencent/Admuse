"""apo.yaml 加载：相对路径解析、环境变量展开、指标声明校验。

约定：
- apo.yaml 里所有相对路径都相对 **apo.yaml 所在目录**（PROJECT_ROOT），与当前工作目录无关。
- `${VAR}` / `${VAR:-默认值}` 依次从 shell 环境、`APO_ENV_FILE`、项目根 `.env` 取值。
  机器相关的绝对路径（外部管线仓库、数据盘）只放 `.env`，不进 git。
- `{run_dir}` 这类单花括号占位符不在这里展开，由运行时按 run 填充。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


class ConfigError(Exception):
    pass


ROLES = ("primary", "guardrail", "observe")
REVIEW_DEPTHS = ("full", "units", "brief", "none")
TASK_PROMPT_SLOTS = (
    "task",
    "pipeline",
    "metrics",
    "constraints",
    "review_focus",
    "reviewer_rules",
    "cluster_rules",
    "optimizer_rules",
    "judge_rules",
    "verifier_rules",
    "prune_system_rules",
    "prune_refine_step1",
    "prune_refine_step3",
)
ROLE_RULE_SLOTS = (
    "reviewer_rules",
    "cluster_rules",
    "optimizer_rules",
    "judge_rules",
    "verifier_rules",
    "prune_system_rules",
    "prune_refine_step1",
    "prune_refine_step3",
)

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_HTML_COMMENT = re.compile(r"(?<!`)<!--.*?-->(?!`)", re.S)


def read_dotenv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export ") :].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def expand_vars(value: Any, env: dict[str, str], where: str = "") -> Any:
    if isinstance(value, str):

        def sub(match: re.Match[str]) -> str:
            name, default = match.group(1), match.group(2)
            got = env.get(name)
            if got not in (None, ""):
                return str(got)
            if default is not None:
                return default
            raise ConfigError(
                f"{where or '配置'} 引用了未设置的环境变量 ${{{name}}}："
                f"在 .env 或 shell 里设置，或写成 ${{{name}:-默认值}}"
            )

        return _VAR.sub(sub, value)
    if isinstance(value, dict):
        return {k: expand_vars(v, env, f"{where}.{k}" if where else str(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_vars(v, env, f"{where}[{i}]") for i, v in enumerate(value)]
    return value


@dataclass
class MetricSpec:
    id: str
    title: str
    role: str
    evaluator: Any
    dimensions: list[str] = field(default_factory=list)
    review: str = "brief"
    description: str = ""
    pilot_max_drop_pp: float | None = None
    full_max_drop_pp: float | None = None
    veto_below: float | None = None
    in_fail_set: bool = True
    higher_is_better: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "MetricSpec":
        if not isinstance(raw, dict) or not raw.get("id"):
            raise ConfigError(f"metrics 里每项必须有 id：{raw!r}")
        role = str(raw.get("role") or "observe")
        if role not in ROLES:
            raise ConfigError(f"指标 {raw['id']} 的 role={role} 不合法，可选 {ROLES}")
        review = str(raw.get("review") or "brief")
        if review not in REVIEW_DEPTHS:
            raise ConfigError(f"指标 {raw['id']} 的 review={review} 不合法，可选 {REVIEW_DEPTHS}")
        if raw.get("evaluator") in (None, ""):
            raise ConfigError(f"指标 {raw['id']} 缺 evaluator")
        higher = True
        if "higher_is_better" in raw:
            higher = bool(raw.get("higher_is_better"))
        direction = str(raw.get("direction") or "").strip().lower()
        if direction in {"lower", "down", "decrease", "min"}:
            higher = False
        elif direction in {"higher", "up", "increase", "max"}:
            higher = True
        return cls(
            id=str(raw["id"]),
            title=str(raw.get("title") or raw["id"]),
            role=role,
            evaluator=raw["evaluator"],
            dimensions=[str(d) for d in (raw.get("dimensions") or [])],
            review=review,
            description=str(raw.get("description") or "").strip(),
            pilot_max_drop_pp=_opt_float(raw.get("pilot_max_drop_pp")),
            full_max_drop_pp=_opt_float(raw.get("full_max_drop_pp")),
            veto_below=_opt_float(raw.get("veto_below")),
            in_fail_set=bool(raw.get("in_fail_set", True)),
            higher_is_better=higher,
        )


def _opt_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


class Config:
    """一个 APO 项目的全部可调接口都从这里读。"""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        if not self.path.is_file():
            raise ConfigError(f"找不到配置文件 {self.path}")
        self.root = self.path.parent
        env: dict[str, str] = {}
        env.update(read_dotenv(self.root / ".env"))
        extra = os.environ.get("APO_ENV_FILE") or env.get("APO_ENV_FILE")
        if extra:
            env.update(read_dotenv(Path(extra).expanduser()))
        env.update(os.environ)
        env["PROJECT_ROOT"] = str(self.root)
        self.env = env
        raw = yaml.safe_load(self.path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ConfigError("apo.yaml 顶层必须是映射")
        self.raw: dict[str, Any] = expand_vars(raw, env)
        self.metrics: list[MetricSpec] = [MetricSpec.from_dict(m) for m in self.raw.get("metrics") or []]
        self._validate()

    # ---------- 路径 ----------
    def resolve(self, value: str | Path) -> Path:
        path = Path(str(value)).expanduser()
        return path if path.is_absolute() else (self.root / path).resolve()

    def rel(self, value: str | Path | None) -> str:
        if value in (None, ""):
            return ""
        p = Path(str(value))
        try:
            r = p.resolve().relative_to(self.root.resolve())
            return "." if str(r) == "." else f"./{r}"
        except Exception:  # noqa: BLE001
            return str(value)

    def section(self, name: str) -> dict[str, Any]:
        value = self.raw.get(name) or {}
        if not isinstance(value, dict):
            raise ConfigError(f"apo.yaml 的 `{name}` 必须是映射")
        return value

    @property
    def name(self) -> str:
        return str(self.section("project").get("name") or self.root.name)

    @property
    def workspace(self) -> Path:
        return self.resolve(self.section("project").get("workspace") or "./workspace")

    @property
    def state_dir(self) -> Path:
        return self.resolve(self.section("project").get("state") or "./state")

    # ---------- 被优化的 prompt ----------
    @property
    def versions_dir(self) -> Path:
        return self.resolve(self.section("target").get("versions_dir") or "./prompts")

    @property
    def target_files(self) -> list[str]:
        files = self.section("target").get("files") or []
        if isinstance(files, str):
            files = [files]
        return [str(f) for f in files]

    @property
    def baseline_version(self) -> str:
        return str(self.section("target").get("baseline_version") or "v0")

    def version_dir(self, version: str) -> Path:
        return self.versions_dir / version

    @property
    def invariants(self) -> list[dict[str, Any]]:
        return list(self.section("target").get("invariants") or [])

    # ---------- 数据集 ----------
    @property
    def splits(self) -> dict[str, Path]:
        raw = self.section("dataset").get("splits") or {}
        return {str(k): self.resolve(v) for k, v in raw.items()}

    def split_ids(self, split: str) -> list[str]:
        if split not in self.splits:
            raise ConfigError(f"dataset.splits 里没有 `{split}`，现有：{sorted(self.splits)}")
        path = self.splits[split]
        if not path.is_file():
            raise ConfigError(f"split `{split}` 文件不存在：{path}")
        text = path.read_text(encoding="utf-8")
        if path.suffix == ".json":
            data = json.loads(text)
            if isinstance(data, dict):
                data = data.get("ids") or data.get("case_ids") or data.get("task_ids") or []
            ids = [str(x.get("case_id") if isinstance(x, dict) else x) for x in data]
        else:
            ids = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
        seen: dict[str, None] = {}
        for cid in ids:
            if cid:
                seen.setdefault(self.normalize_case_id(cid), None)
        return list(seen)

    def normalize_case_id(self, value: Any, rule: dict[str, Any] | None = None) -> str:
        rule = rule if rule is not None else (self.section("dataset").get("case_id_normalize") or {})
        text = str(value if value is not None else "").strip()
        prefixes = rule.get("strip_prefix") or []
        if isinstance(prefixes, str):
            prefixes = [prefixes]
        for prefix in prefixes:
            if text.startswith(prefix):
                text = text[len(prefix) :]
        pattern = rule.get("regex")
        if pattern:
            match = re.search(pattern, text)
            if match:
                text = match.group(1) if match.groups() else match.group(0)
        return text

    # ---------- 指标 ----------
    def _env_flag(self, name: str) -> bool:
        return str(self.env.get(name) or "").strip().lower() in {"1", "true", "yes", "on"}

    def pilot_enabled(self) -> bool:
        if self._env_flag("APO_SKIP_PILOT"):
            return False
        raw = self.section("gate").get("pilot")
        if not isinstance(raw, dict) or not raw.get("split"):
            return False
        enabled = raw.get("enabled")
        if enabled is None:
            return False
        if isinstance(enabled, bool):
            return enabled
        return str(enabled).strip().lower() in {"1", "true", "yes", "on"}

    def metric(self, metric_id: str) -> MetricSpec:
        for spec in self.metrics:
            if spec.id == metric_id:
                return spec
        raise ConfigError(f"未声明的指标 {metric_id}")

    def gate_full(self) -> dict[str, Any]:
        raw = self.section("gate").get("full") or {}
        return raw if isinstance(raw, dict) else {}

    def r1_metrics(self) -> list[MetricSpec]:
        spec = self.gate_full().get("r1")
        if not isinstance(spec, dict):
            return self.primary_metrics
        raw = spec.get("metric") if spec.get("metric") is not None else spec.get("metrics")
        if not raw:
            return self.primary_metrics
        ids = raw if isinstance(raw, list) else [raw]
        return [self.metric(str(i)) for i in ids]

    def r1_vs(self) -> str:
        spec = self.gate_full().get("r1")
        vs = "max"
        if isinstance(spec, dict) and spec.get("vs"):
            vs = str(spec["vs"]).strip().lower()
        elif self.gate_full().get("r1_vs"):
            vs = str(self.gate_full()["r1_vs"]).strip().lower()
        return vs if vs in ("max", "mean") else "max"

    @property
    def primary_metrics(self) -> list[MetricSpec]:
        return [m for m in self.metrics if m.role == "primary"]

    @property
    def guardrail_metrics(self) -> list[MetricSpec]:
        return [m for m in self.metrics if m.role == "guardrail"]

    # ---------- 任务描述 ----------
    def task_prompt_paths(self) -> dict[str, Path]:
        raw = self.raw.get("task_prompts") or {}
        return {str(k): self.resolve(v) for k, v in raw.items()}

    def task_prompts(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for slot, path in self.task_prompt_paths().items():
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            out[slot] = _HTML_COMMENT.sub("", text).strip()
        for slot in TASK_PROMPT_SLOTS:
            out.setdefault(slot, "")
        return out

    # ---------- 校验 ----------
    def _validate(self) -> None:
        if not self.metrics:
            raise ConfigError("apo.yaml 至少声明一个 metrics")
        ids = [m.id for m in self.metrics]
        dup = {i for i in ids if ids.count(i) > 1}
        if dup:
            raise ConfigError(f"指标 id 重复：{sorted(dup)}")
        if not self.primary_metrics:
            raise ConfigError("至少要有一个 role: primary 的指标（KEEP 主尺）")
        if not self.target_files:
            raise ConfigError("target.files 至少写一个被优化的 prompt 文件名")
        unknown = set(self.task_prompt_paths()) - set(TASK_PROMPT_SLOTS)
        if unknown:
            raise ConfigError(f"task_prompts 里有未知槽位 {sorted(unknown)}，可选 {TASK_PROMPT_SLOTS}")

    def check(self) -> list[str]:
        problems: list[str] = []
        for slot, path in self.task_prompt_paths().items():
            if not path.is_file():
                problems.append(f"task_prompts.{slot} 文件不存在：{path}")
        base = self.version_dir(self.baseline_version)
        for name in self.target_files:
            if not (base / name).is_file():
                problems.append(f"基线 prompt 不存在：{base / name}")
        for split, path in self.splits.items():
            if not path.is_file():
                problems.append(f"split `{split}` 文件不存在：{path}")
        gate = self.section("gate")
        roles = ["full"] + (["pilot"] if self.pilot_enabled() else [])
        for key in roles:
            split = (gate.get(key) or {}).get("split")
            if split and split not in self.splits:
                problems.append(f"gate.{key}.split=`{split}` 没在 dataset.splits 里声明")
        runner = self.section("runner")
        if runner.get("type", "command") == "python" and not runner.get("target"):
            problems.append("runner.type=python 时必须写 runner.target: 文件.py:函数")
        if runner.get("type", "command") == "command" and not runner.get("command"):
            problems.append("runner.type=command 时必须写 runner.command")
        evaluators = self.section("evaluators")
        for spec in self.metrics:
            ev = spec.evaluator
            if isinstance(ev, str) and ev not in evaluators:
                problems.append(f"指标 {spec.id} 引用的 evaluator `{ev}` 没在 evaluators 里声明")
        traj = self.section("trajectory")
        if not traj.get("spec") and not traj.get("python"):
            problems.append("trajectory 需要 spec（声明式 yaml）或 python（文件.py:函数）其一")
        if traj.get("spec") and not self.resolve(traj["spec"]).is_file():
            problems.append(f"trajectory.spec 文件不存在：{self.resolve(traj['spec'])}")
        return problems


def find_config(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit)
    env = os.environ.get("APO_CONFIG")
    if env:
        return Path(env)
    here = Path.cwd()
    for parent in (here, *here.parents):
        cand = parent / "apo.yaml"
        if cand.is_file():
            return cand
    raise ConfigError("找不到 apo.yaml：用 --config 指定，或设 APO_CONFIG，或在项目目录里运行")

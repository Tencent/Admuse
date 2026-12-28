"""一次评测 run 的上下文与「跑管线」接口。

目录约定（全部在 workspace 下，可整体删掉重跑）：

    workspace/runs/<run_id>/            APO 自己的产物（apo_dir）
        run_meta.json                   版本 / split / case 列表 / 管线输出目录
        ids.txt ids.json                本次要跑的 case
        metrics/<metric_id>.jsonl       归一化后的逐 case 指标
        metrics_summary.json fail_set.json
        trajectories/<case_id>.json     归一化轨迹
        reviews/<case_id>.json          审查员逐案 JSON
        catalog.md clusters.md clusters.json

管线自己的输出目录 `{run_dir}` 由 runner.output_dir 决定，默认
`workspace/runs/<run_id>/pipeline`；接已有管线时可以指到外部仓库的 runs/<run_id>。
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import Config, ConfigError
from .plugins import load_callable
from .templating import fill, unfilled


class RunError(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class RunContext:
    cfg: Config
    run_id: str
    version: str
    split: str
    case_ids: list[str] = field(default_factory=list)
    run_dir_override: str | None = None

    @property
    def apo_dir(self) -> Path:
        return self.cfg.workspace / "runs" / self.run_id

    @property
    def prompt_dir(self) -> Path:
        return self.cfg.version_dir(self.version)

    @property
    def ids_file(self) -> Path:
        return self.apo_dir / "ids.txt"

    @property
    def ids_json(self) -> Path:
        return self.apo_dir / "ids.json"

    def base_placeholders(self) -> dict[str, Any]:
        return {
            "project_root": str(self.cfg.root),
            "workspace": str(self.cfg.workspace),
            "run_id": self.run_id,
            "version": self.version,
            "split": self.split,
            "apo_dir": str(self.apo_dir),
            "prompt_dir": str(self.prompt_dir),
            "prompt_files": " ".join(str(self.prompt_dir / f) for f in self.cfg.target_files),
            "prompt_file": str(self.prompt_dir / self.cfg.target_files[0]),
            "ids_file": str(self.ids_file),
            "ids_json": str(self.ids_json),
            "n_cases": len(self.case_ids),
        }

    @property
    def run_dir(self) -> Path:
        if self.run_dir_override:
            return self.cfg.resolve(self.run_dir_override)
        template = str(self.cfg.section("runner").get("output_dir") or "{workspace}/runs/{run_id}/pipeline")
        text = fill(template, self.base_placeholders())
        left = unfilled(text)
        if left:
            raise ConfigError(f"runner.output_dir 里有无法填充的占位符 {left}")
        return self.cfg.resolve(text)

    def placeholders(self, **extra: Any) -> dict[str, Any]:
        values = self.base_placeholders()
        values["run_dir"] = str(self.run_dir)
        values.update(extra)
        return values

    def path(self, template: str, **extra: Any) -> Path:
        text = fill(template, self.placeholders(**extra))
        left = unfilled(text)
        if left:
            raise ConfigError(f"路径模板 {template!r} 里有无法填充的占位符 {left}")
        return self.cfg.resolve(text)

    # ---------- 持久化 ----------
    def save_meta(self) -> None:
        self.apo_dir.mkdir(parents=True, exist_ok=True)
        self.ids_file.write_text("\n".join(self.case_ids) + "\n", encoding="utf-8")
        key = self.cfg.section("runner").get("ids_json_key")
        payload: Any = {str(key): self.case_ids} if key else self.case_ids
        self.ids_json.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        meta = {
            "run_id": self.run_id,
            "version": self.version,
            "split": self.split,
            "case_ids": self.case_ids,
            "run_dir": self.cfg.rel(self.run_dir),
            "run_dir_override": self.cfg.rel(self.run_dir_override) if self.run_dir_override else None,
            "updated_at": now_iso(),
        }
        (self.apo_dir / "run_meta.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

    @classmethod
    def load(cls, cfg: Config, run_id: str) -> "RunContext":
        path = cfg.workspace / "runs" / run_id / "run_meta.json"
        if not path.is_file():
            raise RunError(f"run `{run_id}` 没有 run_meta.json；先 `apo-kit eval` 或 `apo-kit import-run`")
        meta = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            cfg=cfg,
            run_id=run_id,
            version=str(meta.get("version") or ""),
            split=str(meta.get("split") or ""),
            case_ids=[str(x) for x in meta.get("case_ids") or []],
            run_dir_override=meta.get("run_dir_override"),
        )


def _detect_agent_api_key() -> str:
    """从环境变量或本地 .env-apo 读取 Coding Agent CLI 凭据。"""
    for k in ("CURSOR_API_KEY", "APO_AGENT_API_KEY"):
        if os.environ.get(k):
            return os.environ[k]
    candidates: list[Path] = []
    if os.environ.get("APO_ENV_FILE"):
        candidates.append(Path(os.environ["APO_ENV_FILE"]).expanduser())
    candidates.extend([Path.home() / ".env-apo", Path.cwd() / ".env-apo"])
    for p in candidates:
        if p.is_file():
            try:
                for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                    line = line.strip()
                    if line.startswith("CURSOR_API_KEY="):
                        val = line.split("=", 1)[1].strip().strip("\"'")
                        if val:
                            return val
            except OSError:
                pass
    return ""


def subprocess_env(cfg: Config, ctx: RunContext | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for key, value in cfg.env.items():
        env.setdefault(key, str(value))
    akey = _detect_agent_api_key()
    if akey:
        env.setdefault("CURSOR_API_KEY", akey)
        env.setdefault("APO_AGENT_API_KEY", akey)
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in (env.get("PATH") or "").split(":"):
        env["PATH"] = f"{local_bin}:{env.get('PATH') or '/usr/bin:/bin'}"
    env["APO_PROJECT_ROOT"] = str(cfg.root)
    if ctx is not None:
        for key, value in ctx.placeholders().items():
            env["APO_" + key.upper()] = str(value)
    return env


def run_shell(cfg: Config, command: str, *, ctx: RunContext | None, timeout_s: float | None, what: str) -> None:
    left = unfilled(command)
    if left:
        raise ConfigError(f"{what} 命令里有无法填充的占位符 {left}：{command}")
    print(f"[apo-kit] {what}: {command}", flush=True)
    proc = subprocess.run(
        command,
        shell=True,
        cwd=cfg.root,
        env=subprocess_env(cfg, ctx),
        timeout=timeout_s or None,
    )
    if proc.returncode != 0:
        raise RunError(f"{what} 失败（exit {proc.returncode}）：{command}")


def run_pipeline(cfg: Config, ctx: RunContext, *, force: bool = False) -> None:
    rcfg = cfg.section("runner")
    ctx.save_meta()
    marker = rcfg.get("done_marker")
    if marker and not force and ctx.path(str(marker)).exists():
        print(f"[apo-kit] {ctx.run_id} 已有 {marker}，跳过管线", flush=True)
        return
    kind = str(rcfg.get("type") or "command")
    timeout = float(rcfg.get("timeout_s") or 0) or None
    if kind == "command":
        run_shell(cfg, fill(str(rcfg["command"]), ctx.placeholders()), ctx=ctx, timeout_s=timeout, what="runner")
    elif kind == "python":
        func = load_callable(str(rcfg["target"]), cfg.root)
        func(ctx)
    elif kind == "external":
        if not ctx.run_dir.exists():
            raise RunError(f"runner.type=external，但管线输出目录不存在：{ctx.run_dir}")
    else:
        raise ConfigError(f"未知 runner.type={kind}（command | python | external）")

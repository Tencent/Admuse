"""谱系与历史经验（state/ 下，入 git）。

state/lineage.json：每个版本的 parent、状态、各次 run 的指标；champion = 当前 KEEP。
state/lessons.md：每个候选版本一节历史经验（读写见 experience.py / verifier.py）。

workspace/ 可以整个删掉；只要 state/ 在，谱系与历史数字都还在。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from .config import Config


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Lineage:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.path = cfg.state_dir / "lineage.json"
        if self.path.is_file():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        else:
            self.data = {"champion": cfg.baseline_version, "versions": {}, "history": []}
        self.data.setdefault("versions", {})
        self.data.setdefault("history", [])
        self.ensure(cfg.baseline_version, parent=None, status="baseline")

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    @property
    def champion(self) -> str:
        return str(self.data.get("champion") or self.cfg.baseline_version)

    def ensure(self, version: str, *, parent: str | None, status: str = "candidate", candidate: dict | None = None) -> dict[str, Any]:
        row = self.data["versions"].setdefault(
            version,
            {"parent": parent, "status": status, "created_at": now_iso(), "runs": {}, "candidate": candidate or {}},
        )
        # setdefault 不会改已有行：压缩/因果 KEEP 常先以 candidate 入谱，这里要把显式非 candidate 状态写回去。
        if status and status != "candidate":
            row["status"] = status
        if parent is not None and not row.get("parent"):
            row["parent"] = parent
        if candidate:
            row["candidate"] = candidate
        return row

    def version(self, version: str) -> dict[str, Any]:
        return self.data["versions"].get(version) or {}

    def record_run(self, version: str, split_role: str, run_id: str, rates: dict[str, Any]) -> None:
        row = self.ensure(version, parent=None)
        runs = row["runs"].setdefault(split_role, [])
        runs[:] = [r for r in runs if r.get("run_id") != run_id]
        runs.append({"run_id": run_id, "rates": rates, "at": now_iso()})
        self.save()

    def runs(self, version: str, split_role: str) -> list[dict[str, Any]]:
        return list((self.version(version).get("runs") or {}).get(split_role) or [])

    def set_status(self, version: str, status: str) -> None:
        self.ensure(version, parent=None)["status"] = status
        if status == "KEEP":
            self.data["champion"] = version
        self.save()

    def add_history(self, entry: dict[str, Any]) -> None:
        entry = {"at": now_iso(), **entry}
        self.data["history"].append(entry)
        self.save()

    @property
    def round(self) -> int:
        return len(self.data["history"])

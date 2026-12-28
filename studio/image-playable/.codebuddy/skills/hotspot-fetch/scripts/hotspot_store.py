"""热点快照的本地存储层（基于 ``hotspot_db`` SQLite 主库）。

所有结构化热点快照、判定、最新日期指针均保存在 ``<platform_root>/hotspot.db`` 中，
对外保持原有的函数返回结构（``resolve_daily`` / ``list_dates`` / ``touch_latest``
/ ``latest_date`` / ``summary``），不再向磁盘写入 ``hotspot_daily/*`` 散碎文件。
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path
from typing import Any, Iterable

import hotspot_db as db

DATED_LATEST = "latest.json"


# --------------------------------------------------------------------- 日期定位与读写
def daily_root(root: Path, writable: bool = False) -> Path:
    """返回逻辑日期根路径标识（不再在磁盘上创建 ``hotspot_daily`` 目录）。"""
    return Path(root) / "hotspot_daily"


def list_dates(root: Path) -> list[str]:
    return db.list_hotspot_dates(root=root)


def resolve_daily(root: Path, date: str | None = None) -> tuple[Path, str, str]:
    """返回 (逻辑目录标识, 归一化日期, origin)。origin 为 ``existing`` 或 ``new``。"""
    day = (date or "").replace("-", "").strip()
    if not day:
        dates = list_dates(root)
        day = dates[-1] if dates else ""
    if not day:
        day = dt.datetime.now().strftime("%Y%m%d")
    directory = daily_root(root, writable=False) / day
    exists = db.has_hotspot_day(day, root=root)
    return directory, day, ("existing" if exists else "new")


def touch_latest(root: Path, day: str) -> None:
    """更新最新日期指针（写入 ``hotspot.db`` 的 ``kv_config``）。"""
    db.set_latest_hotspot_date(day, root=root)


def latest_date(root: Path) -> str | None:
    return db.get_latest_hotspot_date(root=root)


def read_events(root: Path, day: str) -> list[dict[str, Any]]:
    return db.get_events(day, root=root)


def write_events(root: Path, day: str, rows: Iterable[dict[str, Any]]) -> None:
    db.replace_events(day, list(rows), root=root)


def read_analysis(root: Path, day: str) -> list[dict[str, Any]]:
    return db.get_analysis(day, root=root)


def write_analysis(root: Path, day: str, rows: Iterable[dict[str, Any]], *,
                   replace_all: bool = True) -> None:
    db.upsert_analysis(day, list(rows), replace_all=replace_all, root=root)


def read_manifest(root: Path, day: str) -> dict[str, Any]:
    return db.get_day_manifest(day, root=root)


def write_manifest(root: Path, day: str, manifest: dict[str, Any]) -> None:
    db.save_day_manifest(day, manifest, root=root)


# --------------------------------------------------------------------- 兼容虚拟路径桥接
def _extract_day_and_root(path: Path) -> tuple[Path, str, str] | None:
    """识别形如 ``<root>/hotspot_daily/<day>/<name>`` 或 ``<root>/hotspot_daily/latest.json`` 的调用。"""
    p = Path(path)
    if p.name == DATED_LATEST and p.parent.name == "hotspot_daily":
        return p.parent.parent, "", DATED_LATEST
    if len(p.parts) >= 3 and p.parent.parent.name == "hotspot_daily":
        return p.parent.parent.parent, p.parent.name, p.name
    return None


def read_json(path: Path, default: Any = None) -> Any:
    info = _extract_day_and_root(path)
    if info is not None:
        root, day, name = info
        if name == DATED_LATEST:
            latest = latest_date(root)
            return {"date": latest} if latest else (default if default is not None else {})
        if name == "manifest.json":
            data = read_manifest(root, day)
            return data if data else default
        if name == "judge_progress.json":
            data = db.get_judge_progress(day, root=root)
            return data if data else default
    return default


def write_json(path: Path, obj: Any) -> None:
    info = _extract_day_and_root(path)
    if info is not None and isinstance(obj, dict):
        root, day, name = info
        if name == DATED_LATEST and obj.get("date"):
            touch_latest(root, str(obj["date"]))
            return
        if name == "manifest.json":
            write_manifest(root, day, obj)
            return
        if name == "judge_progress.json":
            db.set_judge_progress(day, obj, root=root)
            return
    db.set_kv(f"file:{path.name}", obj, root=path.parent)


def read_jsonl(path: Path) -> list[dict]:
    info = _extract_day_and_root(path)
    if info is not None:
        root, day, name = info
        if name == "events.jsonl":
            return read_events(root, day)
        if name == "analysis.jsonl":
            return read_analysis(root, day)
        if name == "category_map.jsonl":
            return db.get_mappings(day, root=root)
    return []


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    info = _extract_day_and_root(path)
    items = list(rows)
    if info is not None:
        root, day, name = info
        if name == "events.jsonl":
            write_events(root, day, items)
            return
        if name == "analysis.jsonl":
            write_analysis(root, day, items, replace_all=True)
            return
        if name == "category_map.jsonl":
            db.save_mappings(day, items, replace_all=True, root=root)
            return


# --------------------------------------------------------------------- 体检
def summary(root: Path, day: str) -> dict[str, Any]:
    """当日快照的体检摘要，供技能与前端展示。"""
    directory, day, origin = resolve_daily(root, day)
    manifest = read_manifest(root, day)
    events = read_events(root, day)
    analysis = read_analysis(root, day)
    verdicts: dict[str, int] = {}
    for row in analysis:
        key = str(row.get("borrowable"))
        verdicts[key] = verdicts.get(key, 0) + 1
    return {
        "date": day,
        "origin": origin,
        "dir": str(db.hotspot_db_path(root)),
        "status": manifest.get("status") or ("pulled" if events else "empty"),
        "created_at": manifest.get("created_at"),
        "updated_at": manifest.get("updated_at"),
        "n_events": len(events),
        "n_analysis": len(analysis),
        "verdicts": verdicts,
        "metrics": manifest.get("metrics") or {},
    }

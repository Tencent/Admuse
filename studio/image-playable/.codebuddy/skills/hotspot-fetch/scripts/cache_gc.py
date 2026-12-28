"""SQLite 存储体检与过期数据清理（覆盖 ``hotspot.db`` 与 ``cache.db``）。

策略
----
- ``vlm_index_versions``：每个形态 × 口径（sixdim/elevendim）保留最近 N 个版本
- ``profile_versions``：每个形态保留最近 N 个 ``(base_date, vlm_version)`` 画像集合
- ``hotspot_days``：保留最近 N 天（**今天与最新一天永不删**）
- ``trend_days``：每个形态保留最近 N 天趋势索引（**最新一天永不删**）
- ``ecom_days``：保留最近 N 天电商商品记录与图片 BLOB（**最新一天永不删**）
- ``map_cache_ttl_hours``：清理超过 TTL 的映射精选缓存
- ``log_days``：保留最近 N 天后台日志

``dry_run=True`` 仅试算并返回明细；``dry_run=False`` 执行 SQL ``DELETE`` 并进行
``PRAGMA wal_checkpoint(TRUNCATE)`` + ``VACUUM`` 回收磁盘空间。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import sys
import time
from pathlib import Path
from typing import Any

DEFAULT_RETENTION = {
    "vlm_index_versions": 2,
    "profile_versions": 2,
    "catalog_files": 2,
    "hotspot_days": 14,
    "trend_days": 7,
    "ecom_days": 7,
    "map_cache_ttl_hours": 24,
    "log_days": 14,
}

_DATALINK = None
_DB = None


def _datalink():
    global _DATALINK
    if _DATALINK is not None:
        return _DATALINK
    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "platform_root"):
        _DATALINK = cached
        return cached
    path = Path(__file__).resolve().parent / "datalink.py"
    spec = importlib.util.spec_from_file_location("datalink", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["datalink"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DATALINK = mod
    return mod


def _db():
    global _DB
    if _DB is not None:
        return _DB
    cached = sys.modules.get("hotspot_db")
    if cached is not None and hasattr(cached, "connect_hotspot"):
        _DB = cached
        return cached
    path = Path(__file__).resolve().parent / "hotspot_db.py"
    spec = importlib.util.spec_from_file_location("hotspot_db", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["hotspot_db"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DB = mod
    return mod


def _platform_root() -> Path:
    return _datalink().platform_root()


def _human(n: float | int) -> str:
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024
    return f"{v:.1f} GB"


# --------------------------------------------------------------------- 各类清理（SQLite）
def _clean_vlm_index(root: Path, keep: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    if not db.cache_db_path(root).is_file():
        return []
    conn = db.connect_cache(root)
    rows = conn.execute(
        "SELECT form, kind, version FROM vlm_index_meta ORDER BY form ASC, kind ASC, version DESC"
    ).fetchall()
    grouped: dict[tuple[int, str], list[str]] = {}
    for r in rows:
        grouped.setdefault((int(r["form"]), str(r["kind"])), []).append(str(r["version"]))

    out: list[dict[str, Any]] = []
    keep_n = max(1, int(keep))
    for (form, kind), versions in grouped.items():
        kept, doomed = versions[:keep_n], versions[keep_n:]
        for ver in doomed:
            sz_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(cid) + LENGTH(tags_json)), 0) AS sz "
                "FROM vlm_index_rows WHERE form = ? AND kind = ? AND version = ?",
                (form, kind, ver),
            ).fetchone()
            freed = int(sz_row["sz"] or 0) if sz_row else 0
            cnt = int(sz_row["cnt"] or 0) if sz_row else 0
            if not dry:
                with db.tx(conn):
                    conn.execute(
                        "DELETE FROM vlm_index_rows WHERE form = ? AND kind = ? AND version = ?",
                        (form, kind, ver),
                    )
                    conn.execute(
                        "DELETE FROM vlm_index_meta WHERE form = ? AND kind = ? AND version = ?",
                        (form, kind, ver),
                    )
            out.append({
                "kind": "vlm_index", "form": str(form), "subkind": kind,
                "path": f"cache.db:vlm_index/{form}/{kind}/{ver}",
                "rows": cnt, "freed": freed, "kept": kept,
            })
    return out


def _clean_profiles(root: Path, keep: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    if not db.cache_db_path(root).is_file():
        return []
    conn = db.connect_cache(root)
    rows = conn.execute(
        "SELECT DISTINCT form, base_date, vlm_version FROM category_profiles "
        "ORDER BY form ASC, base_date DESC, vlm_version DESC"
    ).fetchall()
    grouped: dict[int, list[tuple[str, str]]] = {}
    for r in rows:
        grouped.setdefault(int(r["form"]), []).append((str(r["base_date"]), str(r["vlm_version"])))

    out: list[dict[str, Any]] = []
    keep_n = max(1, int(keep))
    for form, pairs in grouped.items():
        kept, doomed = pairs[:keep_n], pairs[keep_n:]
        for bdate, vver in doomed:
            sz_row = conn.execute(
                "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(payload_json)), 0) AS sz "
                "FROM category_profiles WHERE form = ? AND base_date = ? AND vlm_version = ?",
                (form, bdate, vver),
            ).fetchone()
            freed = int(sz_row["sz"] or 0) if sz_row else 0
            cnt = int(sz_row["cnt"] or 0) if sz_row else 0
            if not dry:
                with db.tx(conn):
                    conn.execute(
                        "DELETE FROM category_profiles WHERE form = ? AND base_date = ? AND vlm_version = ?",
                        (form, bdate, vver),
                    )
            out.append({
                "kind": "category_profile", "form": str(form),
                "path": f"cache.db:category_profiles/{form}/{bdate}/{vver}",
                "rows": cnt, "freed": freed, "kept": [f"{b}/{v}" for b, v in kept],
            })
    return out


def _clean_hotspot_days(root: Path, keep_days: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    if not db.hotspot_db_path(root).is_file():
        return []
    dates = db.list_hotspot_dates(root)
    if not dates:
        return []
    today = dt.date.today()
    today_name = today.strftime("%Y%m%d")
    latest_day = dates[-1]
    conn = db.connect_hotspot(root)
    out: list[dict[str, Any]] = []
    for d in dates:
        if d == today_name or d == latest_day:
            continue
        try:
            day_obj = dt.date(int(d[:4]), int(d[4:6]), int(d[6:8]))
        except ValueError:
            continue
        age = (today - day_obj).days
        if age <= int(keep_days):
            continue
        freed = 0
        for tbl, expr in (
            ("hotspot_days", "LENGTH(manifest_json)"),
            ("hotspot_events", "LENGTH(payload_json)"),
            ("hotspot_analysis", "LENGTH(payload_json)"),
            ("hotspot_mappings", "LENGTH(payload_json)"),
            ("routine_runs", "LENGTH(payload_json)"),
            ("routine_logs", "LENGTH(content)"),
        ):
            r = conn.execute(f"SELECT COALESCE(SUM({expr}), 0) AS sz FROM {tbl} WHERE date = ?", (d,)).fetchone()
            freed += int(r["sz"] or 0) if r else 0
        if not dry:
            with db.tx(conn):
                for tbl in ("hotspot_days", "hotspot_events", "hotspot_analysis",
                            "hotspot_mappings", "routine_runs", "routine_logs"):
                    conn.execute(f"DELETE FROM {tbl} WHERE date = ?", (d,))
                conn.execute("DELETE FROM kv_config WHERE key LIKE ?", (f"judge_progress:{d}%",))
                conn.execute("DELETE FROM kv_config WHERE key LIKE ?", (f"map_manifest:{d}:%",))
                conn.execute("DELETE FROM kv_config WHERE key = ?", (f"map_error:{d}",))
        out.append({
            "kind": "hotspot_day",
            "path": f"hotspot.db:hotspot_days/{d}",
            "freed": freed, "age_days": age,
        })
    return out


def _clean_trend_days(root: Path, keep_days: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    if not db.hotspot_db_path(root).is_file():
        return []
    conn = db.connect_hotspot(root)
    rows = conn.execute(
        "SELECT form, snapshot_date, LENGTH(payload_json) AS sz FROM trend_indexes "
        "ORDER BY form ASC, snapshot_date ASC"
    ).fetchall()
    by_form: dict[int, list[tuple[str, int]]] = {}
    for r in rows:
        by_form.setdefault(int(r["form"]), []).append((str(r["snapshot_date"]), int(r["sz"] or 0)))

    keep_n = max(1, int(keep_days))
    today = dt.date.today()
    out: list[dict[str, Any]] = []
    for form, items in by_form.items():
        if len(items) <= keep_n:
            continue
        doomed = items[:-keep_n]
        for snap, sz in doomed:
            age = 0
            try:
                age = (today - dt.date(int(snap[:4]), int(snap[4:6]), int(snap[6:8]))).days
            except ValueError:
                pass
            if not dry:
                with db.tx(conn):
                    conn.execute(
                        "DELETE FROM trend_indexes WHERE form = ? AND snapshot_date = ?",
                        (form, snap),
                    )
            out.append({
                "kind": "trend_day", "form": str(form),
                "path": f"hotspot.db:trend_indexes/{form}/{snap}",
                "freed": sz, "age_days": age,
            })
    return out


def _clean_ecom_days(root: Path, keep_days: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    dates = sorted(db.list_ecom_dates(limit=365, root=root))
    keep_n = max(1, int(keep_days))
    if len(dates) <= keep_n:
        return []
    doomed = dates[:-keep_n]
    hconn = db.connect_hotspot(root) if db.hotspot_db_path(root).is_file() else None
    cconn = db.connect_cache(root) if db.cache_db_path(root).is_file() else None
    today = dt.date.today()
    out: list[dict[str, Any]] = []
    for d in doomed:
        freed = 0
        if hconn is not None:
            r1 = hconn.execute("SELECT COALESCE(SUM(LENGTH(manifest_json)), 0) AS sz FROM ecom_days WHERE date = ?", (d,)).fetchone()
            r2 = hconn.execute("SELECT COALESCE(SUM(LENGTH(payload_json)), 0) AS sz FROM ecom_items WHERE date = ?", (d,)).fetchone()
            freed += int(r1["sz"] or 0) + int(r2["sz"] or 0)
        if cconn is not None:
            r3 = cconn.execute("SELECT COALESCE(SUM(bytes_len), 0) AS sz FROM ecom_images WHERE date = ?", (d,)).fetchone()
            freed += int(r3["sz"] or 0)
        age = 0
        try:
            age = (today - dt.date(int(d[:4]), int(d[4:6]), int(d[6:8]))).days
        except ValueError:
            pass
        if not dry:
            if hconn is not None:
                with db.tx(hconn):
                    hconn.execute("DELETE FROM ecom_days WHERE date = ?", (d,))
                    hconn.execute("DELETE FROM ecom_items WHERE date = ?", (d,))
                    hconn.execute("DELETE FROM kv_config WHERE key = ?", (f"ecom_progress:{d}",))
            if cconn is not None:
                with db.tx(cconn):
                    cconn.execute("DELETE FROM ecom_images WHERE date = ?", (d,))
        out.append({
            "kind": "ecom_day",
            "path": f"hotspot.db+cache.db:ecom/{d}",
            "freed": freed, "age_days": age,
        })
    return out


def _clean_map_cache(root: Path, ttl_hours: int, dry: bool) -> list[dict[str, Any]]:
    db = _db()
    if not db.cache_db_path(root).is_file():
        return []
    cutoff = time.time() - max(1, int(ttl_hours)) * 3600
    conn = db.connect_cache(root)
    row = conn.execute(
        "SELECT COUNT(*) AS cnt, COALESCE(SUM(LENGTH(result_json)), 0) AS sz "
        "FROM map_select_cache WHERE created_at < ?",
        (cutoff,),
    ).fetchone()
    cnt = int(row["cnt"] or 0) if row else 0
    freed = int(row["sz"] or 0) if row else 0
    if cnt <= 0:
        return []
    if not dry:
        with db.tx(conn):
            conn.execute("DELETE FROM map_select_cache WHERE created_at < ?", (cutoff,))
    return [{
        "kind": "map_select_cache",
        "path": "cache.db:map_select_cache (expired)",
        "rows": cnt, "freed": freed,
    }]


# --------------------------------------------------------------------- 入口
def clean(*, dry_run: bool = True, retention: dict[str, int] | None = None,
          root: Path | None = None) -> dict[str, Any]:
    """执行 SQLite 清理。默认 ``dry_run=True``，只试算不删。"""
    db = _db()
    resolved = db.resolve_root(root)
    policy = {**DEFAULT_RETENTION, **(retention or {})}
    items: list[dict[str, Any]] = []
    items += _clean_vlm_index(resolved, int(policy["vlm_index_versions"]), dry_run)
    items += _clean_profiles(resolved, int(policy["profile_versions"]), dry_run)
    items += _clean_hotspot_days(resolved, int(policy["hotspot_days"]), dry_run)
    items += _clean_trend_days(resolved, int(policy["trend_days"]), dry_run)
    items += _clean_ecom_days(resolved, int(policy["ecom_days"]), dry_run)
    items += _clean_map_cache(resolved, int(policy["map_cache_ttl_hours"]), dry_run)

    if not dry_run and items:
        db.checkpoint_and_vacuum(resolved)

    freed = sum(int(i.get("freed") or 0) for i in items)
    return {
        "root": str(resolved),
        "dry_run": bool(dry_run),
        "retention": policy,
        "n_items": len(items),
        "freed_bytes": freed,
        "freed_human": _human(freed),
        "items": items,
    }


def usage(root: Path | None = None) -> dict[str, Any]:
    """双 SQLite 库占用总览 + 各业务分类汇总（兼容原前端结构并补充双库表统计）。"""
    db = _db()
    resolved = db.resolve_root(root)
    ov = db.storage_overview(resolved)
    ht = ov["hotspot_db"]["tables"]
    ct = ov["cache_db"]["tables"]

    def _entry(path: str, exists: bool, n_bytes: int, n_items: int) -> dict[str, Any]:
        return {
            "path": path,
            "exists": exists,
            "bytes": int(n_bytes),
            "human": _human(n_bytes),
            "n_items": int(n_items),
        }

    h_path = ov["hotspot_db"]["path"]
    c_path = ov["cache_db"]["path"]
    h_exists = bool(ov["hotspot_db"]["exists"])
    c_exists = bool(ov["cache_db"]["exists"])

    rows: dict[str, Any] = {
        "hotspot_db": _entry(
            h_path, h_exists, ov["hotspot_db"]["bytes"],
            sum(t["rows"] for t in ht.values()),
        ),
        "cache_db": _entry(
            c_path, c_exists, ov["cache_db"]["bytes"],
            sum(t["rows"] for t in ct.values()),
        ),
        "vlm_index": _entry(
            c_path, c_exists,
            (ct.get("vlm_index_rows", {}).get("bytes", 0) + ct.get("vlm_index_meta", {}).get("bytes", 0)),
            ct.get("vlm_index_rows", {}).get("rows", 0),
        ),
        "category_profile": _entry(
            c_path, c_exists,
            ct.get("category_profiles", {}).get("bytes", 0),
            ct.get("category_profiles", {}).get("rows", 0),
        ),
        "category_catalog": _entry(
            c_path, c_exists,
            ct.get("category_catalog", {}).get("bytes", 0),
            ct.get("category_catalog", {}).get("rows", 0),
        ),
        "ecom_images": _entry(
            c_path, c_exists,
            ct.get("ecom_images", {}).get("bytes", 0),
            ct.get("ecom_images", {}).get("rows", 0),
        ),
        "hotspot_daily": _entry(
            h_path, h_exists,
            (ht.get("hotspot_events", {}).get("bytes", 0)
             + ht.get("hotspot_analysis", {}).get("bytes", 0)
             + ht.get("hotspot_mappings", {}).get("bytes", 0)),
            ht.get("hotspot_days", {}).get("rows", 0),
        ),
        "trend_indexes": _entry(
            h_path, h_exists,
            ht.get("trend_indexes", {}).get("bytes", 0),
            ht.get("trend_indexes", {}).get("rows", 0),
        ),
        "_tables": {"hotspot_db": ht, "cache_db": ct},
        "_total": {"bytes": ov["total_bytes"], "human": _human(ov["total_bytes"])},
    }
    return rows

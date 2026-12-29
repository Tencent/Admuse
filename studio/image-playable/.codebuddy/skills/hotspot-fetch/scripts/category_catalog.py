"""类目目录：爆款库里「有哪些类目、各有多少素材」的索引（存 ``cache.db``）。

来源优先级
----------
1. ``<platform_root>/cache.db`` 的 ``category_catalog`` 表（首选，毫秒级）
2. 集中仓库只读 ``<source_root>/catalog/category_catalog_{tid}_*.json``（若有则自动导入 ``cache.db``）
3. 从爆款库 ``clustered.json`` 抽取并写入 ``cache.db``
"""
from __future__ import annotations

import datetime as dt
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

CACHE_NAME = "category_catalog_{tid}_{tag}.json"
_L1_INDEX_CACHE: dict[tuple[int, str], dict[str, Any]] = {}
_DATALINK = None
_DB = None


def _datalink():
    global _DATALINK
    if _DATALINK is not None:
        return _DATALINK
    cached = sys.modules.get("datalink")
    if cached is not None and hasattr(cached, "source_root"):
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
    if cached is not None and hasattr(cached, "connect_cache"):
        _DB = cached
        return cached
    path = Path(__file__).resolve().parent / "hotspot_db.py"
    spec = importlib.util.spec_from_file_location("hotspot_db", path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules["hotspot_db"] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    _DB = mod
    return mod


def data_root() -> Path:
    return _datalink().source_root()


def platform_root() -> Path:
    return _datalink().platform_root()


def _readonly_candidates(template_id: int) -> list[Path]:
    """只读外部预建目录（仅集中仓库或显式声明的旧只读根，绝不在 platform_root 读散文件）。"""
    tid = int(template_id)
    roots: list[Path] = []
    for extra in (os.environ.get("DR_LEGACY_CACHE_ROOTS") or "").split(";"):
        extra = extra.strip()
        if extra:
            roots.append(Path(extra) / "curated" / "discovery" / "hotspot")
    try:
        roots.append(data_root() / "catalog")
    except Exception:  # noqa: BLE001
        pass
    found: list[Path] = []
    for r in roots:
        if r.is_dir():
            found.extend(sorted(r.glob(CACHE_NAME.format(tid=tid, tag="*"))))
    return found


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def load(template_id: int, *, rebuild: bool = False,
         root: Path | None = None) -> dict[str, Any]:
    """读类目目录（带进程内缓存）。缺失时导入外部预建缓存或从爆款库现建。"""
    db = _db()
    tid = int(template_id)
    resolved = str(db.resolve_root(root))
    if not rebuild:
        payload, built_at, _ = db.get_catalog(tid, root=root)
        if payload:
            key = (tid, f"{resolved}|{built_at}")
            hit = _L1_INDEX_CACHE.get(key)
            if hit is not None:
                return hit
            payload["source_file"] = str(db.cache_db_path(root))
            payload["source_kind"] = "sqlite"
            _L1_INDEX_CACHE.clear()
            _L1_INDEX_CACHE[key] = payload
            return payload

        ext_paths = _readonly_candidates(tid)
        if ext_paths:
            newest = max(ext_paths, key=lambda p: p.stat().st_mtime)
            imported = _read_json(newest)
            db.save_catalog(tid, imported, root=root)
            imported["source_file"] = str(db.cache_db_path(root))
            imported["source_kind"] = "sqlite"
            _L1_INDEX_CACHE.clear()
            return imported

    return build(tid, root=root)


def build(template_id: int, *, root: Path | None = None) -> dict[str, Any]:
    """从爆款库抽取叶子类目；写入 ``cache.db``。"""
    db = _db()
    tid = int(template_id)
    lib_dir = data_root() / "04_hot_library" / str(tid)
    pointer = _read_json(lib_dir / "current")
    base = str(pointer.get("base_date") or "")
    base_file = lib_dir / "base" / base / "clustered.json"
    if not base_file.is_file():
        raise RuntimeError(f"爆款库不存在：{base_file}")
    digest = hashlib.sha256()
    with base_file.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    with base_file.open("r", encoding="utf-8") as fh:
        library = json.load(fh)

    rows: list[dict[str, Any]] = []
    for key, entry in (library or {}).items():
        if not isinstance(entry, dict):
            continue
        parts = str(key).split("|")
        clusters = [c for c in (entry.get("understand_topN") or []) if isinstance(c, dict)]
        summaries: list[str] = []
        visuals: list[str] = []
        for cluster in clusters[:3]:
            example = (((cluster.get("generate_examples") or {}).get("example_1") or {})
                       .get("struct") or {})
            for field in ("核心套路", "生成任务", "视觉概述"):
                text = str(example.get(field) or "").strip()
                if text and text not in summaries:
                    summaries.append(text[:160])
                if len(summaries) >= 3:
                    break
            for field in ("单图-色彩风格", "图片风格", "核心推广对象类型"):
                text = str(example.get(field) or "").strip()
                if text and text not in visuals:
                    visuals.append(text[:40])
                if len(visuals) >= 6:
                    break
        rows.append({
            "category_key": str(key),
            "category_raw": "-".join(p for p in parts if p),
            "l1": parts[0] if len(parts) > 0 else None,
            "l2": parts[1] if len(parts) > 1 else None,
            "l3": parts[2] if len(parts) > 2 else None,
            "l4": parts[3] if len(parts) > 3 else None,
            "is_leaf": len(parts) >= 3,
            "n_clusters": len(clusters),
            "is_leaf_with_templates": True,
            "template_count": sum(1 for _ in clusters),
            "sample_summaries": summaries[:3],
            "sample_visual_features": visuals[:6],
        })
    payload = {
        "schema_version": "category-catalog-v1",
        "template_id": tid,
        "source_clustered": str(base_file),
        "source_sha256": digest.hexdigest(),
        "base_date": base,
        "n_categories": len(rows),
        "n_leaf_with_templates": sum(1 for r in rows if r["template_count"]),
        "categories": rows,
        "source_kind": "built",
    }
    db.save_catalog(tid, payload, root=root)
    payload["source_file"] = str(db.cache_db_path(root))
    _L1_INDEX_CACHE.clear()
    return payload


def l1_index(catalog: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """按 L1 建索引：``(l1 列表, l1 → 该类目下的叶子)``。"""
    counts: dict[str, int] = {}
    leaves: dict[str, list[dict[str, Any]]] = {}
    for row in catalog.get("categories") or []:
        l1 = str(row.get("l1") or "").strip()
        if not l1:
            continue
        leaves.setdefault(l1, []).append(row)
        if row.get("template_count"):
            counts[l1] = counts.get(l1, 0) + 1
    l1_rows = [{"l1": name, "n_leaves": counts.get(name, 0)} for name in sorted(counts)]
    return l1_rows, leaves


def status(template_id: int = 2277, *, root: Path | None = None) -> dict[str, Any]:
    """目录状态：来源、类目数、叶子数、占用大小、是否新鲜。"""
    db = _db()
    tid = int(template_id)
    payload, built_at, bytes_len = db.get_catalog(tid, root=root)
    if not payload:
        ext_paths = _readonly_candidates(tid)
        if ext_paths:
            newest = max(ext_paths, key=lambda p: p.stat().st_mtime)
            payload = _read_json(newest)
            bytes_len = db.save_catalog(tid, payload, root=root)
            built_at = dt.datetime.now().isoformat(timespec="seconds")
        else:
            return {"template_id": tid, "available": False,
                    "reason": "没有类目目录缓存，需要现建（约 5 秒）"}

    current_base = ""
    base_mtime = 0.0
    try:
        pointer = _read_json(data_root() / "04_hot_library" / str(tid) / "current")
        current_base = str(pointer.get("base_date") or "")
        base_file = (data_root() / "04_hot_library" / str(tid) / "base"
                     / current_base / "clustered.json")
        if base_file.is_file():
            base_mtime = base_file.stat().st_mtime
    except Exception:  # noqa: BLE001
        pass

    catalog_base = str(payload.get("base_date") or "")
    if catalog_base and current_base:
        fresh = catalog_base == current_base
    elif built_at and base_mtime:
        try:
            built_ts = dt.datetime.fromisoformat(built_at).timestamp()
            fresh = built_ts >= base_mtime
        except ValueError:
            fresh = True
    else:
        fresh = True

    recorded = str(payload.get("source_sha256") or "")
    return {
        "template_id": tid,
        "available": True,
        "source_file": str(db.cache_db_path(root)),
        "bytes": bytes_len,
        "n_categories": payload.get("n_categories"),
        "n_leaf_with_templates": payload.get("n_leaf_with_templates"),
        "base_date": catalog_base or current_base,
        "current_library_base": current_base,
        "fresh": fresh,
        "built_at": built_at,
        "sha256_recorded": recorded[:16],
        "stale_hint": "" if fresh else "目录派生自较早的库基线；类目结构变动时才需重建",
    }

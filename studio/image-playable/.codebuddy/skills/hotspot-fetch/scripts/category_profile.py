"""叶子类目六维画像：从 VLM 索引聚合出「这个类目的素材长什么样」（存 ``cache.db``）。

纪律
----
- 画像只描述**库内素材的历史分布**，不代表投放效果，也不能证明新创意有效。
- 单素材偏门标签先经簇内多数决（``MAJORITY_MIN``），再进入类目分布；
  没有标注的维度保持空列表，不脑补。
- 全部画像按 ``(form, base_date, vlm_version, category_key)`` 存在 ``cache.db`` 的
  ``category_profiles`` 表中，避免在磁盘上产生数千个 JSON 小文件。
"""
from __future__ import annotations

import importlib.util
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

DIMS = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")
SCHEMA = "category-profile-v1"
AGGREGATOR = "sixdim-v1"
MAJORITY_MIN = 0.30
MAX_VALUES = 5
DEFAULT_SAMPLES = 80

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


def _library_pointer(template_id: int) -> dict[str, Any]:
    path = data_root() / "04_hot_library" / str(int(template_id)) / "current"
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"base_date": str(data.get("base_date") or ""),
            "changes": [str(c) for c in (data.get("changes") or [])]}


def version(template_id: int) -> dict[str, str]:
    """画像版本键：库基线 + VLM 协议 + 聚合器 + 采样上限。"""
    try:
        pointer = _library_pointer(template_id)
        base_date = pointer["base_date"]
    except Exception:  # noqa: BLE001
        base_date = "unknown"
    import vlm_index  # noqa: PLC0415

    src = vlm_index.signature(template_id)
    return {
        "library_base_date": base_date,
        "vlm_version": str(src.get("version") or "unknown"),
        "aggregator": AGGREGATOR,
        "sample_cap": str(int(os.environ.get("DR_PROFILE_MAX_SAMPLES", DEFAULT_SAMPLES))),
    }


def version_key(template_id: int) -> str:
    v = version(template_id)
    return "|".join(v[k] for k in ("library_base_date", "vlm_version", "aggregator", "sample_cap"))


# --------------------------------------------------------------------- 库访问
_LIB_CACHE: dict[int, dict[str, Any]] = {}


def _cluster_ids(template_id: int) -> dict[str, Any]:
    """类目 → [[簇 1 的 cid...], [簇 2 的 cid...]]。"""
    tid = int(template_id)
    hit = _LIB_CACHE.get(tid)
    if hit is not None:
        return hit
    path = (data_root() / "04_hot_library" / str(tid) / "current")
    pointer = json.loads(path.read_text(encoding="utf-8"))
    base = str(pointer.get("base_date") or "")
    base_file = data_root() / "04_hot_library" / str(tid) / "base" / base / "clustered.json"
    started = time.monotonic()
    with base_file.open("r", encoding="utf-8") as fh:
        library = json.load(fh)
    out: dict[str, list[list[str]]] = {}
    for category, entry in (library or {}).items():
        if not isinstance(entry, dict):
            continue
        groups: list[list[str]] = []
        for cluster in entry.get("understand_topN") or []:
            if not isinstance(cluster, dict):
                continue
            ids = [str(c) for c in (cluster.get("creative_ids") or []) if str(c).strip()]
            if ids:
                groups.append(ids)
        if groups:
            out[str(category)] = groups
    del library
    profile = {"categories": out, "base_date": base,
               "load_seconds": round(time.monotonic() - started, 1),
               "n_categories": len(out)}
    _LIB_CACHE.clear()
    _LIB_CACHE[tid] = profile
    return profile


def library_stats(template_id: int) -> dict[str, Any]:
    """轻量读取爆款库状态：已加载则给详情，未加载只读指针，不在状态接口里解析 886 MB 基线。"""
    tid = int(template_id)
    hit = _LIB_CACHE.get(tid)
    if hit is not None:
        return {"loaded": True, "n_categories": hit["n_categories"],
                "base_date": hit["base_date"], "load_seconds": hit["load_seconds"]}
    try:
        ptr = _library_pointer(tid)
        return {"loaded": False, "base_date": ptr.get("base_date") or "", "n_categories": 0}
    except Exception as exc:  # noqa: BLE001
        return {"loaded": False, "error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------- 画像计算
def _spread(values: list[str], limit: int) -> list[str]:
    if limit <= 0 or len(values) <= limit:
        return values
    step = len(values) / float(limit)
    return [values[min(len(values) - 1, int(i * step))] for i in range(limit)]


def build(template_id: int, category_key: str,
          max_samples: int | None = None, *,
          root: Path | None = None) -> dict[str, Any]:
    """按类目聚合六维画像。只读 VLM 索引，不读原始标注文件。"""
    import vlm_index  # noqa: PLC0415

    tid = int(template_id)
    key = str(category_key or "").strip()
    prof = _cluster_ids(tid)
    groups = prof["categories"].get(key) or []
    index = vlm_index.load(tid, root=root)
    cap = int(max_samples if max_samples is not None
              else (os.environ.get("DR_PROFILE_MAX_SAMPLES") or DEFAULT_SAMPLES))
    per_cluster = max(1, (cap + len(groups) - 1) // len(groups)) if cap > 0 and groups else 0

    weighted: dict[str, Counter] = {d: Counter() for d in DIMS}
    support: dict[str, Counter] = {d: Counter() for d in DIMS}
    covered: Counter = Counter()
    sample_n = 0
    used_clusters = 0
    total_creatives = 0
    seen: set[str] = set()

    for ids in groups:
        picked = [c for c in ids if c not in seen]
        total_creatives += len(picked)
        seen.update(picked)
        if cap > 0:
            picked = _spread(picked, per_cluster)
        records: list[dict[str, list[str]]] = []
        for cid in picked:
            dims = (index or {}).get(cid)
            if dims:
                records.append(dims)
        if not records:
            continue
        used_clusters += 1
        sample_n += len(records)
        for dim in DIMS:
            counts: Counter = Counter()
            present = 0
            for rec in records:
                values = set(rec.get(dim) or [])
                if values:
                    present += 1
                counts.update(values)
            covered[dim] += present
            for value, count in counts.items():
                support[dim][value] += count
                if count / len(records) >= MAJORITY_MIN:
                    weighted[dim][value] += count

    dimensions: dict[str, Any] = {}
    for dim in DIMS:
        values = [
            {"value": value,
             "ratio": round(min(1.0, cnt / sample_n), 4) if sample_n else 0.0,
             "support_n": int(support[dim][value])}
            for value, cnt in sorted(weighted[dim].items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_VALUES]
        ]
        dimensions[dim] = {
            "coverage": round(covered[dim] / sample_n, 4) if sample_n else 0.0,
            "sample_n": sample_n,
            "values": values,
        }
    v = version(tid)
    return {
        "schema_version": SCHEMA,
        "template_id": tid,
        "category_key": key,
        "profile_version": version_key(tid),
        "sample_n": sample_n,
        "n_clusters": used_clusters,
        "n_creatives_total": total_creatives,
        "sampled": bool(cap > 0 and total_creatives > sample_n),
        "sample_cap": cap,
        "available": sample_n > 0,
        "dimensions": dimensions,
        **v,
    }


def get(template_id: int, category_key: str, *, allow_build: bool = True,
        rebuild: bool = False, root: Path | None = None) -> dict[str, Any]:
    """读 SQLite 画像缓存；未命中时按 ``allow_build`` 决定是否现算。"""
    db = _db()
    tid = int(template_id)
    key = str(category_key or "").strip()
    v = version(tid)
    bdate = v["library_base_date"]
    vver = v["vlm_version"]

    if not rebuild:
        cached = db.get_category_profile(tid, bdate, vver, key, root=root)
        if cached and cached.get("schema_version") == SCHEMA:
            cached["cached"] = True
            cached.setdefault("profile_version", version_key(tid))
            return cached

    if not allow_build:
        return {"schema_version": SCHEMA, "template_id": tid, "category_key": key,
                "available": False, "sample_n": 0, "cached": False,
                "dimensions": {d: {"coverage": 0.0, "sample_n": 0, "values": []} for d in DIMS}}

    profile = build(tid, key, root=root)
    profile["cached"] = False
    db.save_category_profile(tid, bdate, vver, key, profile, root=root)
    _WARM_STATUS_CACHE.clear()
    return profile


def summary_row(profile: dict[str, Any]) -> dict[str, Any]:
    """给 LLM 的紧凑摘要：每维取前 3 个值。"""
    out: dict[str, Any] = {}
    for dim in DIMS:
        payload = (profile.get("dimensions") or {}).get(dim) or {}
        values = [v["value"] for v in (payload.get("values") or [])[:3]]
        if values:
            out[dim] = values
    return out


# --------------------------------------------------------------------- 批量预热与体检
def warm(template_id: int, category_keys: list[str] | None = None,
         *, limit: int = 0, progress=None, root: Path | None = None) -> dict[str, Any]:
    """批量预热画像（串行计算 + 分批写入 SQLite 事务）。"""
    db = _db()
    tid = int(template_id)
    if category_keys is None:
        import category_catalog  # noqa: PLC0415

        rows = category_catalog.load(tid, root=root).get("categories") or []
        category_keys = [str(r.get("category_key")) for r in rows if r.get("template_count")]
    keys = list(dict.fromkeys(k for k in category_keys if str(k or "").strip()))
    if limit > 0:
        keys = keys[:limit]

    started = time.monotonic()
    prof = _cluster_ids(tid)
    load_s = time.monotonic() - started
    v = version(tid)
    bdate = v["library_base_date"]
    vver = v["vlm_version"]
    existing = db.list_cached_profile_keys(tid, bdate, vver, root=root)

    built = skipped = failed = 0
    errors: list[str] = []
    batch: list[tuple[str, dict[str, Any]]] = []
    for i, key in enumerate(keys, 1):
        try:
            if key in existing:
                skipped += 1
            else:
                p = build(tid, key, root=root)
                p["cached"] = False
                batch.append((key, p))
                existing.add(key)
                built += 1
                if len(batch) >= 100:
                    db.save_category_profiles_batch(tid, bdate, vver, batch, root=root)
                    batch.clear()
        except Exception as exc:  # noqa: BLE001
            failed += 1
            if len(errors) < 5:
                errors.append(f"{key}: {type(exc).__name__}: {exc}")
        if progress and (i % 50 == 0 or i == len(keys)):
            progress(i, len(keys), f"预热画像 {i}/{len(keys)}")

    if batch:
        db.save_category_profiles_batch(tid, bdate, vver, batch, root=root)
        batch.clear()
    _WARM_STATUS_CACHE.clear()
    return {
        "template_id": tid,
        "requested": len(keys),
        "built": built,
        "skipped": skipped,
        "failed": failed,
        "errors": errors,
        "library_load_s": round(load_s, 1),
        "elapsed_s": round(time.monotonic() - started, 1),
        "n_categories": prof["n_categories"],
    }


_WARM_STATUS_CACHE: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}


def warm_status(template_id: int = 2277, *, root: Path | None = None) -> dict[str, Any]:
    """预热覆盖度：SQLite 直接 COUNT 查询毫秒级完成。

    覆盖度本身可缓存（COUNT 稳定），但**预热进度不缓存**，
    否则点了「预热」之后页面要等一分钟才动。
    """
    tid = int(template_id)
    resolved = str(_db().resolve_root(root))
    key = (resolved, tid)
    now = time.monotonic()
    hit = _WARM_STATUS_CACHE.get(key)
    if hit and now - hit[0] < 60:
        result = dict(hit[1])
    else:
        result = _warm_status_uncached(tid, root=root)
        _WARM_STATUS_CACHE[key] = (now, result)
    result["progress"] = _live_progress(tid, root=root)
    return result


def _live_progress(template_id: int, *, root: Path | None = None) -> dict[str, Any]:
    """实时读取预热进度（不缓存），并按写入者进程识别被中断的预热。"""
    db = _db()
    row = db.get_kv_row(f"profile_progress:{int(template_id)}", root=root)
    if not row:
        return {}
    prog = dict(row.get("value") or {})
    if prog.get("status") == "running" and not _progress_owner_alive(prog.get("pid")):
        prog = {
            "status": "interrupted",
            "stage": "上次预热被中断（服务重启或进程退出），请重新触发",
            "percent": float(prog.get("percent") or 0.0),
            "stale": True,
        }
    return prog


def _progress_owner_alive(pid: Any) -> bool:
    """进度写入者是否仍在运行；没有 pid 字段时按存活处理（旧数据兼容）。"""
    if not pid:
        return True
    try:
        import hotspot_db as _db_mod

        return _db_mod._pid_alive(int(pid))
    except (TypeError, ValueError):
        return True


def _warm_status_uncached(template_id: int, *, root: Path | None = None) -> dict[str, Any]:
    db = _db()
    tid = int(template_id)
    try:
        import category_catalog  # noqa: PLC0415

        rows = category_catalog.load(tid, root=root).get("categories") or []
        total = sum(1 for r in rows if r.get("template_count"))
    except Exception:  # noqa: BLE001
        total = 0
    v = version(tid)
    n_profiles, bytes_total = db.get_profile_stats(
        tid, v["library_base_date"], v["vlm_version"], root=root
    )
    lib = library_stats(tid)
    return {
        "template_id": tid,
        "n_catalog_leaves": total,
        "n_profiles": n_profiles,
        "n_missing": max(0, total - n_profiles),
        "coverage_ratio": round(n_profiles / total, 4) if total else None,
        "bytes": bytes_total,
        "path": str(db.cache_db_path(root)),
        "library": lib,
        **v,
    }

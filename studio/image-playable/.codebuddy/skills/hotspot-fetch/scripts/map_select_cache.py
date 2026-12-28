"""类目精选结果的精确输入缓存（存 ``<platform_root>/cache.db`` 的 ``map_select_cache`` 表）。

纪律
----
1. **只缓存成功且完整的响应**：由调用方在解析成功且结构完整后写入。
2. **签名覆盖影响输出的全部输入**：messages + namespace + 模型名 + 接入点 + 模式。
3. **TTL 24 小时**：画像/类目目录更新后自然过期，不追求永久命中。
4. **失败静默**：缓存读写异常只降级为未命中，绝不影响主流程。
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

SCHEMA = "map-selection-cache-v1"
TTL_SECONDS = 24 * 60 * 60

_DB = None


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


def cache_key(messages: list[dict], namespace: Any) -> str:
    """按完整输入计算 SHA-256 签名。"""
    signature = {
        "schema": SCHEMA,
        "messages": messages,
        "namespace": namespace,
        "model": os.environ.get("DR_LLM_MODEL", ""),
        "base": os.environ.get("DR_LLM_BASE_URL", ""),
        "mode": os.environ.get("DR_LLM_MODE", ""),
    }
    return hashlib.sha256(
        json.dumps(signature, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_selection(messages: list[dict], namespace: Any, *,
                   root: Path | None = None) -> dict | None:
    """命中则返回缓存结果；未命中、过期或损坏都返回 None。"""
    try:
        record = _db().get_map_select_cache(cache_key(messages, namespace), root=root)
    except Exception:  # noqa: BLE001
        return None
    if not record or record.get("schema") != SCHEMA:
        return None
    try:
        age = time.time() - float(record.get("created_at", 0))
    except (TypeError, ValueError):
        return None
    result = record.get("result")
    if 0 <= age < TTL_SECONDS and isinstance(result, dict):
        return result
    return None


def save_selection(messages: list[dict], namespace: Any, result: dict, *,
                   root: Path | None = None) -> None:
    """写入 SQLite 缓存（失败静默）。"""
    if not isinstance(result, dict) or not result:
        return
    try:
        _db().save_map_select_cache(
            cache_key(messages, namespace),
            SCHEMA,
            os.environ.get("DR_LLM_MODEL", ""),
            time.time(),
            result,
            root=root,
        )
    except Exception:  # noqa: BLE001
        return


def stats(*, root: Path | None = None) -> dict[str, Any]:
    """缓存规模（供后台面板展示）。"""
    db = _db()
    count, total = db.map_select_cache_stats(root=root)
    return {
        "n_files": count,
        "n_rows": count,
        "bytes": total,
        "path": str(db.cache_db_path(root)),
        "ttl_seconds": TTL_SECONDS,
    }

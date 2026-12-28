"""VLM 六维索引：把集中仓库的 VLM 标注压成 ``<platform_root>/cache.db`` 紧凑表。

数据源有两条路，优先用第一条
----------------------------
1. **集中仓库预建分片**（首选）：``{version}/index/annotations_*.jsonl``
2. **逐文件回退**：分片不存在时退回读 ``base/*.json``

增量与并发策略
--------------
- 元数据记录在 ``cache.db`` 的 ``vlm_index_meta (kind='sixdim')``，逐条标签在 ``vlm_index_rows``。
- 源签名 ``version + 分片字节 + base mtime`` 未变时直接命中。
- 增量构建时读取已有 ``cid`` 集合，只向 ``vlm_index_rows`` 批量插入新增 ``cid``。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

SCHEMA = "vlm-sixdim-index-v2"
DIMS = ("目标人群", "情绪心理触发", "场景", "卖点", "节点类型", "商品机会")
MAX_VALUES = 6

_EMPTY = {"", "无", "暂无", "未知", "无法判断", "none", "n/a", "-", "—", "不适用", "无明确节点", "无节点", "非节点"}

_CACHE: dict[tuple[int, str, str], dict[str, dict[str, list[str]]]] = {}
_LOCK = threading.Lock()
_DATALINK = None
_DB = None


# --------------------------------------------------------------------- 路径与依赖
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
    """集中仓库根：统一走 ``datalink.source_root()``。"""
    return _datalink().source_root()


def platform_root() -> Path:
    """写入根：统一走 ``datalink.platform_root()``。"""
    return _datalink().platform_root()


def _version_dir(template_id: int) -> Path | None:
    """定位 ``01_vlm_understanding/{form}/v*/``（取最高版本）。"""
    base = data_root() / "01_vlm_understanding" / str(int(template_id))
    if not base.is_dir():
        return None
    wanted = (os.environ.get("DR_VLM_PROTOCOL_VERSION") or "").strip()
    versions = sorted((p for p in base.iterdir() if p.is_dir() and p.name.startswith("v")),
                      key=lambda p: p.name)
    if not versions:
        return None
    if wanted:
        for p in versions:
            if p.name == wanted:
                return p
    return versions[-1]


def _shards(version_dir: Path) -> list[Path]:
    folder = version_dir / "index"
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.glob("annotations_*.jsonl") if p.is_file())


def _base_dir(version_dir: Path) -> Path:
    return version_dir / "base"


def signature(template_id: int) -> dict[str, Any]:
    """源身份：版本名 + 分片清单/大小 + base 目录 mtime。"""
    version_dir = _version_dir(template_id)
    if version_dir is None:
        return {"available": False, "reason": f"缺少 VLM 目录：{template_id}"}
    shards = _shards(version_dir)
    shard_sig = [[p.name, p.stat().st_size] for p in shards]
    base = _base_dir(version_dir)
    base_mtime = base.stat().st_mtime_ns if base.is_dir() else 0
    return {
        "available": True,
        "version": version_dir.name,
        "dir": str(version_dir),
        "n_shards": len(shards),
        "shard_bytes": sum(s[1] for s in shard_sig),
        "layout": "shards" if shards else "per_cid_json",
        "signature": f"{version_dir.name}|{len(shards)}|{sum(s[1] for s in shard_sig)}|{base_mtime}",
        "shards": shard_sig,
    }


_STATUS_CACHE: dict[tuple[str, int], tuple[float, dict[str, Any]]] = {}


def status(template_id: int = 2277, *, root: Path | None = None) -> dict[str, Any]:
    """索引状态：是否就绪、是否新鲜、记录数、体积、构建时间。

    带 60 秒进程内缓存，但**构建进度不进缓存**：``signature()`` 要 stat 十几个
    分片（Ceph 上很贵），缓存它是必要的；而进度是构建过程中唯一会变的字段，
    缓存 60 秒会让「点了构建」看起来像没反应。
    """
    tid = int(template_id)
    resolved = str(_db().resolve_root(root))
    key = (resolved, tid)
    now = time.monotonic()
    hit = _STATUS_CACHE.get(key)
    if hit and now - hit[0] < 60:
        result = dict(hit[1])
    else:
        result = _status_uncached(tid, root=root)
        _STATUS_CACHE[key] = (now, result)
    result["progress"] = _live_progress(tid, root=root)
    return result


def _live_progress(template_id: int, *, root: Path | None = None) -> dict[str, Any]:
    """实时读取构建进度（不缓存），并识别已经死掉的构建。

    构建跑在服务进程的后台线程里，进程重启会让它无声消失，而
    ``kv_config`` 里还留着 ``status=running``。不修正的话页面会永远显示
    「构建中 57%」且不再变化，用户以为卡死。

    判据是**写入进度的进程是否还活着**（进度里记了 pid）：重启后旧 pid
    必然不存在，能立即识别，不必靠「多久没更新」来猜——扫描单个 268 MB
    分片本身就可能几分钟不写进度，用超时会误判正在跑的构建。
    """
    db = _db()
    row = db.get_kv_row(f"vlm_progress:{int(template_id)}", root=root)
    if not row:
        return {}
    prog = dict(row.get("value") or {})
    if prog.get("status") == "running" and not _progress_owner_alive(prog.get("pid")):
        prog = {
            "status": "interrupted",
            "stage": "上次构建被中断（服务重启或进程退出），请重新触发",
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


def _status_uncached(template_id: int, *, root: Path | None = None) -> dict[str, Any]:
    db = _db()
    src = signature(template_id)
    if not src.get("available"):
        return {"template_id": int(template_id), **src, "usable": False, "fresh": False}
    meta = db.get_vlm_meta(int(template_id), src["version"], "sixdim", root=root) or {}
    usable = meta.get("schema_version") == SCHEMA and int(meta.get("n_records") or 0) > 0
    fresh = usable and meta.get("source_signature") == src["signature"]
    return {
        "template_id": int(template_id),
        "src": src,
        "usable": usable,
        "fresh": fresh,
        "n_records": int(meta.get("n_records") or 0),
        "bytes": int(meta.get("bytes") or 0),
        "built_at": meta.get("built_at"),
        "build_seconds": meta.get("build_seconds"),
        "layout": meta.get("layout"),
        "path": str(db.cache_db_path(root)),
        # 判「为什么不是新鲜」用：源签名变了（分片增删/更新），或索引还没建
        "stored_signature": str(meta.get("source_signature") or ""),
        "current_signature": str(src.get("signature") or ""),
    }


# --------------------------------------------------------------------- 六维抽取
def _list(value: Any) -> list[str]:
    if isinstance(value, str):
        values = [value]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        return []
    out: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if text and text.lower() not in _EMPTY and text not in out:
            out.append(text[:24])
    return out


def extract(payload: dict) -> dict[str, list[str]]:
    """VLM 标注 → 六维短语（与 DR ``category_profile.extract_dimensions`` 同口径）。"""
    app = payload.get("applicability") if isinstance(payload.get("applicability"), dict) else {}
    traffic = payload.get("traffic_insight") if isinstance(payload.get("traffic_insight"), dict) else {}
    selling = traffic.get("营销卖点") if isinstance(traffic.get("营销卖点"), dict) else {}
    product = app.get("推广对象") if isinstance(app.get("推广对象"), dict) else {}
    crowd = app.get("人群") if isinstance(app.get("人群"), dict) else {}
    node = app.get("节点") if isinstance(app.get("节点"), dict) else {}
    layout = payload.get("layout") if isinstance(payload.get("layout"), dict) else {}

    scenes: list[str] = []
    backgrounds = layout.get("背景相似图组")
    if isinstance(backgrounds, dict):
        for label in backgrounds:
            text = str(label or "").strip()
            if text and text.lower() not in _EMPTY and text not in {"相似", "独立"}:
                scenes.append(text[:24])

    values = {
        "目标人群": _list(crowd.get("目标人群")),
        "情绪心理触发": _list(selling.get("情绪心理触发") or selling.get("目标情绪氛围")),
        "场景": list(dict.fromkeys(scenes))[:4],
        "卖点": _list(product.get("卖点") or selling.get("核心价值表达类型")),
        "节点类型": _list(node.get("节点类型")),
        "商品机会": _list(product.get("核心推广对象")) or _list(app.get("营销目标")),
    }
    return {dim: values[dim][:MAX_VALUES] for dim in DIMS if values[dim]}


# --------------------------------------------------------------------- 构建与加载
def build(template_id: int = 2277, *, force: bool = False,
          progress=None, root: Path | None = None) -> dict[str, Any]:
    """构建（或增量更新）该形态的六维索引，写入 ``cache.db``。"""
    db = _db()
    tid = int(template_id)
    src = signature(tid)
    if not src.get("available"):
        raise RuntimeError(src.get("reason") or f"{tid} VLM 不可用")
    version_dir = Path(src["dir"])
    ver = src["version"]
    prog_key = f"vlm_progress:{tid}"

    if not force:
        meta = db.get_vlm_meta(tid, ver, "sixdim", root=root) or {}
        if (meta.get("schema_version") == SCHEMA
                and meta.get("source_signature") == src["signature"]
                and int(meta.get("n_records") or 0) > 0):
            return {**meta, "reused": True, "path": str(db.cache_db_path(root))}

    started = time.monotonic()
    db.set_kv(prog_key, {"status": "running", "pid": os.getpid(),
                       "stage": "读取已有索引", "percent": 0.0}, root=root)
    known = set() if force else db.load_vlm_cids(tid, ver, "sixdim", root=root)
    shards = _shards(version_dir)
    new_rows: dict[str, dict[str, list[str]]] = {}
    scanned = 0

    if shards:
        total_bytes = sum(p.stat().st_size for p in shards)
        done_bytes = 0
        for shard in shards:
            with shard.open("r", encoding="utf-8") as fh:
                for raw in fh:
                    scanned += 1
                    if not raw.strip():
                        continue
                    try:
                        row = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    cid = str(row.get("cid") or row.get("id") or "")
                    if not cid or cid in known or cid in new_rows:
                        continue
                    dims = extract(row.get("payload") or row.get("d") or {})
                    if not dims:
                        continue
                    new_rows[cid] = dims
                    if len(new_rows) % 2000 == 0:
                        db.set_kv(prog_key, {
                            "status": "running",
                            "pid": os.getpid(),
                            "stage": f"扫描分片 {shard.name}",
                            "scanned": scanned, "added": len(new_rows),
                            "percent": round(done_bytes / max(total_bytes, 1) * 100, 1),
                        }, root=root)
            done_bytes += shard.stat().st_size
            db.set_kv(prog_key, {
                "status": "running",
                "pid": os.getpid(),
                "stage": f"已扫 {shard.name}",
                "scanned": scanned, "added": len(new_rows),
                "percent": round(done_bytes / max(total_bytes, 1) * 100, 1),
            }, root=root)
            if progress:
                progress(done_bytes, total_bytes, f"已扫 {shard.name}")
        layout = "shards"
    else:
        base = _base_dir(version_dir)
        if not base.is_dir():
            raise RuntimeError(f"VLM base 目录不存在：{base}")
        with os.scandir(base) as it:
            files = [Path(e.path) for e in it
                     if e.name.endswith(".json") and e.is_file(follow_symlinks=False)]
        for i, path in enumerate(files, 1):
            cid = path.stem
            if cid in known or cid in new_rows:
                continue
            scanned += 1
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            dims = extract(payload if isinstance(payload, dict) else {})
            if not dims:
                continue
            new_rows[cid] = dims
            if i % 500 == 0:
                db.set_kv(prog_key, {
                    "status": "running", "pid": os.getpid(),
                    "stage": f"逐文件 {i}/{len(files)}",
                    "scanned": scanned, "added": len(new_rows),
                    "percent": round(i / len(files) * 100, 1),
                }, root=root)
        layout = "per_cid_json"

    elapsed = round(time.monotonic() - started, 1)
    built_at = dt.datetime.now().isoformat(timespec="seconds")
    meta_payload = {
        "schema_version": SCHEMA,
        "template_id": tid,
        "vlm_version": ver,
        "source_signature": src["signature"],
        "layout": layout,
        "n_scanned": scanned,
        "incremental_added": len(new_rows),
        "build_seconds": elapsed,
        "built_at": built_at,
    }
    total_records, approx_bytes = db.save_vlm_index(
        tid, ver, "sixdim", src["signature"], new_rows, meta_payload,
        replace_all=bool(force), root=root,
    )
    meta_payload["n_records"] = total_records
    meta_payload["bytes"] = approx_bytes
    db.set_kv(prog_key, {
        "status": "done", "stage": "索引完成", "percent": 100.0,
        "n_records": total_records, "built_at": built_at,
    }, root=root)
    with _LOCK:
        _CACHE.clear()
    _STATUS_CACHE.clear()
    return {**meta_payload, "reused": False, "path": str(db.cache_db_path(root))}


def load(template_id: int, *, root: Path | None = None) -> dict[str, dict[str, list[str]]] | None:
    """读紧凑索引（进程内缓存）；未构建返回 None。"""
    db = _db()
    tid = int(template_id)
    src = signature(tid)
    if not src.get("available"):
        return None
    ver = src["version"]
    meta = db.get_vlm_meta(tid, ver, "sixdim", root=root)
    if not meta or int(meta.get("n_records") or 0) <= 0:
        return None
    resolved = str(db.resolve_root(root))
    key = (tid, ver, f"{resolved}|{meta.get('built_at')}")
    with _LOCK:
        hit = _CACHE.get(key)
    if hit is not None:
        return hit
    mapping = db.load_vlm_rows(tid, ver, "sixdim", root=root)
    if not mapping:
        return None
    with _LOCK:
        _CACHE.clear()
        _CACHE[key] = mapping
    return mapping

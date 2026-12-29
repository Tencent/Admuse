"""热点快照的只读 API（给前端「热点雷达」面板用）。

为什么单独一个路由
------------------
热点快照是**平台自产**数据（`hotspot-fetch` 技能拉取产生），不在集中仓库，
也不是会话产物。它有独立的生命周期与目录结构，放在 `data_api`（通用文件层）
里会混掉语义，放在 `chat` 里又不属于任何会话。

这里只做三件事：列日期、读某日快照、读体检摘要。写入由技能脚本负责。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query

router = APIRouter()


def hotspot_root() -> Path:
    """统一走 datalink.platform_root()，保证与后台页面配置的写入根一致。"""
    mods = _scripts()
    if "datalink" in mods:
        return mods["datalink"].platform_root()
    for key in ("ADCREATIVEBUDDY_HOTSPOT_DB_ROOT", "HOTSPOT_DB_ROOT", "DR_HOTSPOT_ROOT"):
        raw = (os.environ.get(key) or "").strip()
        if raw:
            return Path(raw).expanduser().resolve()
    data_root = (os.environ.get("ADCREATIVEBUDDY_DATA_ROOT") or "").strip()
    if data_root:
        return (Path(data_root).expanduser().resolve() / "state")
    return (Path.cwd() / "var" / "shared").resolve()


def _db():
    mods = _scripts()
    mod = mods.get("hotspot_db")
    if mod is None:
        raise HTTPException(status_code=500, detail="hotspot_db 模块缺失")
    return mod


def _resolve_day(day: str | None = None) -> str:
    db = _db()
    root = hotspot_root()
    if day:
        return day.replace("-", "").strip()
    latest = db.get_latest_hotspot_date(root=root)
    if not latest:
        raise HTTPException(status_code=404, detail="还没有热点快照：请先运行 hotspot-fetch 的 pull")
    return latest


@router.get("/hotspot/days")
def list_days() -> dict[str, Any]:
    """已有快照的日期列表（新→旧），附每日核心计数。"""
    db = _db()
    root = hotspot_root()
    dates = list(reversed(db.list_hotspot_dates(root=root)))[:30]
    rows: list[dict[str, Any]] = []
    for day in dates:
        manifest = db.get_day_manifest(day, root=root)
        metrics = manifest.get("metrics") or {}
        rows.append({
            "date": day,
            "status": manifest.get("status") or "unknown",
            "n_events": metrics.get("n_borrowable_candidates"),
            "n_fetched": metrics.get("n_fetched"),
            "n_blocked": metrics.get("n_blocked"),
            "updated_at": manifest.get("updated_at"),
        })
    return {"root": str(db.hotspot_db_path(root)), "days": rows}


@router.get("/hotspot/events")
def list_events(
    date: str = Query("", description="YYYYMMDD；留空取最新"),
    limit: int = Query(100, ge=1, le=500),
    blocked: bool = Query(False, description="true 则返回被拦下的事件"),
) -> dict[str, Any]:
    """某日事件列表。``blocked=true`` 时返回 manifest 里记录的被拦事件及原因。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    if not db.has_hotspot_day(day, root=root):
        raise HTTPException(status_code=404, detail=f"该日没有快照：{day}")
    manifest = db.get_day_manifest(day, root=root)
    if blocked:
        rows = manifest.get("blocked") or []
        return {"date": day, "kind": "blocked", "count": len(rows),
                "events": rows[:limit]}
    rows = db.get_events(day, root=root)
    analysis = {str(r.get("event_id")): r for r in db.get_analysis(day, root=root)}
    blocked_rows = manifest.get("blocked") or []
    blocked_by_id = {str(b.get("event_id")): (b.get("reasons") or []) for b in blocked_rows}
    out: list[dict[str, Any]] = []
    for row in rows[:limit]:
        eid = str(row.get("event_id") or "")
        verdict = analysis.get(eid) or {}
        out.append({
            "event_id": eid,
            "title": row.get("title"),
            "summary": str(row.get("summary") or ""),
            "url": row.get("url"),
            "keywords": (row.get("keywords") or [])[:6],
            "heat": row.get("heat"),
            "heat_percentile": row.get("heat_percentile"),
            "event_level": row.get("event_level") or "C",
            "source": row.get("source") or "",
            "event_time": row.get("event_time"),
            "valid_window": row.get("valid_window") or [],
            "cate_name": row.get("cate_name") or "",
            "borrowable": verdict.get("borrowable"),
            "block_reasons": verdict.get("block_reasons") or blocked_by_id.get(eid) or [],
            "confidence": verdict.get("confidence"),
            "intent": verdict.get("intent") or {},
            "categories": verdict.get("categories") or [],
            "map_status": verdict.get("map_status") or ("pending" if verdict else None),
        })
    return {"date": day, "kind": "events", "count": len(rows),
            "judged": len(analysis), "events": out,
            "metrics": _dr_metrics(manifest, root, day, analysis),
            "status": manifest.get("status") or "unknown"}


def _dr_metrics(manifest: dict[str, Any], root: Path | None = None,
                day: str = "", analysis: dict[str, dict] | None = None) -> dict[str, Any]:
    """把脚本产出的指标映射成 DR 前端认识的字段名（以 SQLite 实际记录为准）。"""
    m = manifest.get("metrics") or {}
    blocked = m.get("n_blocked", 0)
    borrowable = m.get("n_borrowable", 0)
    mapped_events = m.get("n_mapped_events", 0)
    mappings = m.get("n_mappings", 0)
    categories = m.get("n_categories", 0)

    if analysis:
        borrowable = sum(1 for r in analysis.values() if r.get("borrowable") is True)
        blocked = sum(1 for r in analysis.values() if r.get("borrowable") is False)

    if root is not None and day:
        rows = _db().get_mappings(day, root=root)
        if rows:
            mapped_events = sum(1 for r in rows if r.get("matches"))
            mappings = sum(len(r.get("matches") or []) for r in rows)
            categories = len({mm.get("category_key") for r in rows
                              for mm in (r.get("matches") or []) if mm.get("category_key")})

    status = manifest.get("status") or "unknown"
    if analysis:
        if mappings:
            status = "mapped"
        elif any(r.get("borrowable") is not None for r in analysis.values()):
            status = "judged"

    return {
        "n_fetched": m.get("n_fetched", 0),
        "n_deduped": m.get("n_duplicated", 0),
        "n_blocked": blocked,
        "n_borrowable": borrowable,
        "n_borrowable_candidates": m.get("n_borrowable_candidates", 0),
        "n_mapped_events": mapped_events,
        "n_mappings": mappings,
        "n_categories": categories,
        "status": status,
        "created_at": manifest.get("created_at") or "",
        "updated_at": manifest.get("updated_at") or "",
    }


@router.get("/hotspot/summary")
def summary(date: str = Query("", description="YYYYMMDD；留空取最新")) -> dict[str, Any]:
    """体检摘要：拉取数、拦截数、去重数、待判定数、判定分布。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    manifest = db.get_day_manifest(day, root=root)
    analysis = db.get_analysis(day, root=root)
    distribution: dict[str, int] = {}
    for row in analysis:
        key = "borrowable" if row.get("borrowable") else "blocked"
        distribution[key] = distribution.get(key, 0) + 1
    return {"date": day, "status": manifest.get("status") or "unknown",
            "metrics": manifest.get("metrics") or {},
            "n_events": len(db.get_events(day, root=root)),
            "n_analysis": len(analysis), "verdicts": distribution,
            "created_at": manifest.get("created_at"),
            "updated_at": manifest.get("updated_at")}


# --------------------------------------------------------------------- 判定
@router.post("/hotspot/judge")
def start_judge(
    date: str = Query("", description="YYYYMMDD；留空取最新"),
    batch: int = Query(10, ge=1, le=20),
    parallel: int = Query(3, ge=1, le=5),
    limit: int = Query(0, ge=0, description="只判前 N 条（0=全部）"),
) -> dict[str, Any]:
    """触发判定（后台进程）。立即返回，前端用 /hotspot/judge/status 轮询。"""
    day = _resolve_day(date or None)
    root = hotspot_root()
    script = (Path(__file__).resolve().parents[2]
              / ".codebuddy/skills/hotspot-fetch/scripts/hotspot.py")
    if not script.is_file():
        raise HTTPException(status_code=500, detail=f"判定脚本缺失：{script}")
    argv = [sys.executable, str(script), "judge", "--date", day,
            "--batch", str(batch), "--parallel", str(parallel)]
    if limit:
        argv += ["--limit", str(limit)]
    proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, env=dict(os.environ))
    return {"ok": True, "submitted": True, "pid": proc.pid, "date": day,
            "log": str(_db().hotspot_db_path(root))}


@router.get("/hotspot/judge/status")
def judge_status(date: str = Query("", description="YYYYMMDD；留空取最新")) -> dict[str, Any]:
    """判定进度（读 SQLite kv_config）。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    prog = db.get_judge_progress(day, root=root)
    analysis = db.get_analysis(day, root=root)
    return {"date": day, "progress": prog,
            "n_analysis": len(analysis),
            "n_borrowable": sum(1 for r in analysis if r.get("borrowable") is True),
            "n_blocked": sum(1 for r in analysis if r.get("borrowable") is False)}


@router.get("/hotspot/sources")
def list_sources(date: str = Query("", description="YYYYMMDD；留空取最新")) -> dict[str, Any]:
    """当日事件的来源分布（供前端来源过滤条使用）。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    rows = db.get_events(day, root=root)
    counts: dict[str, int] = {}
    for row in rows:
        key = str(row.get("source") or "").strip() or "unknown"
        counts[key] = counts.get(key, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return {"date": day, "total": len(rows),
            "sources": [{"source": k, "count": v} for k, v in ordered]}


# --------------------------------------------------------------------- 例行任务
def _scheduler():
    """懒加载调度器模块（它在技能目录里，不是 Python 包）。"""
    import importlib.util

    name = "hotspot_scheduler"
    if name in sys.modules:
        return sys.modules[name]
    path = (Path(__file__).resolve().parents[2]
            / ".codebuddy/skills/hotspot-fetch/scripts" / f"{name}.py")
    if not path.is_file():
        raise HTTPException(status_code=500, detail=f"调度器缺失：{path}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


def start_scheduler() -> None:
    # 启动时收拾上次进程遗留的「构建中」进度：后台构建线程随进程退出而消失，
    # 进度却留在 running，页面会永远停在某个百分比且不再变化。
    try:
        mods = _scripts()
        if "hotspot_db" in mods:
            stale = mods["hotspot_db"].reconcile_interrupted_progress()
            if stale:
                import logging

                logging.getLogger("adcreativebuddy.hotspot").warning(
                    "datalink.stale_progress_marked · %s", ", ".join(stale))
    except Exception:  # noqa: BLE001 —— 校准失败不能拖垮启动
        import logging

        logging.getLogger("adcreativebuddy.hotspot").exception("datalink.stale_progress_fail")
    _scheduler().get_scheduler().start()


def stop_scheduler() -> None:
    _scheduler().get_scheduler().stop()


@router.get("/hotspot/routine/status")
def routine_status(date: str = Query("", description="YYYYMMDD；留空取今天")) -> dict[str, Any]:
    """例行任务状态：调度配置、线程存活、下次触发、今日台账。"""
    sched = _scheduler()
    data = sched.status(hotspot_root())
    if date:
        data["ledger"] = sched.load_ledger(hotspot_root(), date)
    return {"ok": True, **data}


@router.post("/hotspot/routine/config")
def routine_config(payload: dict[str, Any]) -> dict[str, Any]:
    """更新调度配置（enabled / minute / total / days）。改完立即生效。"""
    sched = _scheduler()
    cfg = sched.update_config(payload, hotspot_root())
    return {"ok": True, "schedule": cfg}


@router.post("/hotspot/routine/trigger")
def routine_trigger(total: int = Query(0, ge=0, le=200),
                    days: int = Query(0, ge=0, le=7)) -> dict[str, Any]:
    """立即在后台触发一轮拉取（不影响定时调度）。

    前端「立即执行一次」用；返回 batch_id，前端轮询 status 看结果。
    """
    sched = _scheduler()
    cfg = sched.get_config(hotspot_root())
    import threading

    def run() -> None:
        sched.pull_once(total=int(total or cfg["total"]),
                        days=int(days or cfg["days"]),
                        trigger="manual", root=hotspot_root())

    threading.Thread(target=run, name="hotspot-manual-pull", daemon=True).start()
    return {"ok": True, "submitted": True,
            "total": int(total or cfg["total"]), "days": int(days or cfg["days"])}


@router.get("/hotspot/routine/logs")
def routine_logs(date: str = Query("", description="YYYYMMDD；留空取今天"),
                 tail: int = Query(200, ge=20, le=1000)) -> dict[str, Any]:
    """例行任务日志尾部（pull / judge / map），从 SQLite ``routine_logs`` 读取。"""
    db = _db()
    root = hotspot_root()
    day = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "").strip()
    by_src = db.get_logs(day, tail_lines=int(tail), root=root)
    db_path = str(db.hotspot_db_path(root))
    out = [
        {"source": src, "path": f"{db_path}#{src}", "lines": lines}
        for src, lines in by_src.items()
    ]
    return {"date": day, "logs": out}


# --------------------------------------------------------------------- 数据链路
def _scripts():
    """懒加载技能脚本目录（它们不是 Python 包）。"""
    import importlib.util

    base = (Path(__file__).resolve().parents[2]
            / ".codebuddy/skills/hotspot-fetch/scripts")
    if str(base) not in sys.path:
        sys.path.insert(0, str(base))
    mods = {}
    for name in ("datalink", "hotspot_db", "hotmcp_client", "llm_config", "vlm_index",
                 "category_catalog", "category_profile", "cache_gc", "map_recall",
                 "hotspot_map", "hotspot_insight", "hotspot_trend", "ecom_pool"):
        if name in sys.modules:
            mods[name] = sys.modules[name]
            continue
        path = base / f"{name}.py"
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)  # type: ignore[union-attr]
        mods[name] = module
    return mods


def _human(n: float | int | None) -> str:
    v = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if v < 1024 or unit == "GB":
            return f"{v:.1f} {unit}" if unit != "B" else f"{int(v)} B"
        v /= 1024
    return f"{v:.1f} GB"


@router.get("/hotspot/datalink/config")
def datalink_config() -> dict[str, Any]:
    """数据链路配置（路径 / 接口 / 令牌状态）。

    令牌只回 ``token_set``，**永不返回明文**；前端保存时传空串表示沿用旧值。
    """
    mods = _scripts()
    mod = mods.get("datalink")
    if mod is None:
        raise HTTPException(status_code=500, detail="datalink 模块缺失")
    return {**mod.public_view(), "upstream": _upstream_status()}


def _upstream():
    """懒加载热点上游客户端模块（同目录，平铺 import）。"""
    mods = _scripts()
    mod = mods.get("hotmcp_client")
    if mod is None:
        raise HTTPException(status_code=500, detail="hotmcp_client 模块缺失")
    return mod


def _upstream_status() -> dict[str, Any]:
    try:
        return _upstream().token_status()
    except Exception as exc:  # noqa: BLE001
        return {"token_set": False, "token_source": "", "error": f"{type(exc).__name__}: {exc}"}


@router.post("/hotspot/datalink/upstream")
def datalink_upstream_token(payload: dict[str, Any]) -> dict[str, Any]:
    """保存 / 清除热点中台上游令牌与地址，写入后热生效。

    请求体 ``{"api_token": "<PAT>", "upstream_url": "https://..."}``；
    ``api_token`` 传空串表示删除令牌文件，``upstream_url`` 传空串表示恢复默认端点。
    响应只回是否已配置与来源，**绝不回显明文**。
    """
    mod = _upstream()
    if "api_token" not in payload and "upstream_url" not in payload:
        raise HTTPException(status_code=400, detail="需要 api_token 或 upstream_url 字段")
    try:
        if "upstream_url" in payload:
            mod.save_url(str(payload.get("upstream_url") or ""))
        if "api_token" in payload:
            status = mod.save_token(str(payload.get("api_token") or ""))
        else:
            status = mod.token_status()
    except OSError as exc:
        raise HTTPException(status_code=500,
                            detail=f"写入失败：{type(exc).__name__}") from exc
    return {"ok": True, **status}


@router.post("/hotspot/datalink/upstream/check")
def datalink_upstream_check() -> dict[str, Any]:
    """验证上游令牌：只调只读配额接口，不消耗拉取额度。"""
    mod = _upstream()
    try:
        client = mod.HotMCPClient()
        quota = client.credit_usage()
    except Exception as exc:  # noqa: BLE001 —— 失败要把原因如实给出
        return {"ok": False, **mod.token_status(),
                "message": f"{type(exc).__name__}: {exc}"}
    return {"ok": True, **mod.token_status(), "quota": quota}


# --------------------------------------------------------------------- LLM 接入
def _llm_config():
    mods = _scripts()
    mod = mods.get("llm_config")
    if mod is None:
        raise HTTPException(status_code=500, detail="llm_config 模块缺失")
    return mod


@router.get("/hotspot/llm")
def llm_status() -> dict[str, Any]:
    """判定 / 映射 / 解析所依赖的 LLM 接入状态（不返回 API Key）。"""
    return _llm_config().status()


@router.post("/hotspot/llm/config")
def llm_config_save(payload: dict[str, Any]) -> dict[str, Any]:
    """保存 LLM 接入配置到 600 权限文件，热生效（命令行与沙箱同时可用）。

    请求体 ``{"base_url": "...", "api_key": "...", "model": "..."}``；
    字段留空表示沿用现有值。响应只回是否已配置，**绝不回显 API Key**。
    """
    mod = _llm_config()
    try:
        status = mod.save(
            base=str(payload.get("base_url") or ""),
            key=str(payload.get("api_key") or ""),
            model=str(payload.get("model") or ""),
        )
    except OSError as exc:
        raise HTTPException(status_code=500,
                            detail=f"写入配置失败：{type(exc).__name__}") from exc
    return {"ok": True, **status}


@router.post("/hotspot/llm/clear")
def llm_config_clear() -> dict[str, Any]:
    """清除用户级 LLM 配置（平台 secrets 仍作为兜底）。"""
    return {"ok": True, **_llm_config().clear()}


@router.post("/hotspot/llm/check")
def llm_config_check() -> dict[str, Any]:
    """发一次最小补全请求验证接入是否可用，避免等判定跑起来才发现配错。"""
    mod = _llm_config()
    try:
        mod.require()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, **mod.status(), "message": f"{type(exc).__name__}: {exc}"}
    try:
        import json as _json
        import urllib.request as _ur

        base, key, model, _source = mod.resolve()
        body = _json.dumps({
            "model": model,
            "messages": [{"role": "user", "content": "回复单词 ok"}],
        }).encode("utf-8")
        req = _ur.Request(
            f"{base.rstrip('/')}/chat/completions", data=body,
            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
            method="POST",
        )
        with _ur.urlopen(req, timeout=60) as resp:
            data = _json.loads(resp.read().decode("utf-8"))
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
        return {"ok": True, **mod.status(), "reply": str(content)[:60]}
    except Exception as exc:  # noqa: BLE001
        msg = f"{type(exc).__name__}: {exc}"
        if "402" in msg:
            msg += "（请在腾讯云 TokenHub 控制台 https://console.cloud.tencent.com/tokenhub 开通该模型）"
        return {"ok": False, **mod.status(), "message": msg}


@router.post("/hotspot/datalink/config")
def datalink_config_save(payload: dict[str, Any]) -> dict[str, Any]:
    """已停用：数据链路配置迁移到仓库根 conf/main.conf，只读、不再热写入。"""
    raise HTTPException(
        status_code=410,
        detail=("data_link.json 配置方式已停用。请修改 conf/main.conf 的 "
                "DR_PLATFORM_ROOT（集中数据源根），保存后重启服务。"),
    )


@router.post("/hotspot/datalink/verify")
def datalink_verify() -> dict[str, Any]:
    """连通性自检：本地根可读？接口可达且鉴权通过？逐项如实返回。"""
    mods = _scripts()
    mod = mods.get("datalink")
    if mod is None:
        raise HTTPException(status_code=500, detail="datalink 模块缺失")
    try:
        return mod.verify()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500,
                            detail=f"{type(exc).__name__}: {exc}") from exc


@router.get("/hotspot/datalink")
def datalink_status(form: int = Query(2277, description="形态")) -> dict[str, Any]:
    """数据链路总览：源版本、是否就绪、缓存构建情况、各阶段成本。

    前端「数据链路」面板直接消费：让使用者一眼看出「数据在哪、是不是最新的、
    缓存建到哪一步、要花多久」。
    """
    mods = _scripts()
    out: dict[str, Any] = {"form": int(form), "data_root": str(hotspot_root())}

    # ① 源：爆款库指针（走 datalink 配置，不硬编码路径）
    lib: dict[str, Any] = {}
    link_cfg: dict[str, Any] = {}
    if "datalink" in mods:
        try:
            link_cfg = mods["datalink"].public_view()
        except Exception as exc:  # noqa: BLE001
            link_cfg = {"error": f"{type(exc).__name__}: {exc}"}
    out["datalink"] = link_cfg
    try:
        if "datalink" in mods:
            source = mods["datalink"].source_root()
        else:
            source = Path(os.environ.get("DR_DATA_SOURCE_ROOT") or "")
        ptr_path = source / "04_hot_library" / str(int(form)) / "current"
        ptr = json.loads(ptr_path.read_text(encoding="utf-8"))
        base = str(ptr.get("base_date") or "")
        base_file = ptr_path.parent / "base" / base / "clustered.json"
        lib = {
            "base_date": base,
            "changes": [str(c) for c in (ptr.get("changes") or [])],
            "bytes": base_file.stat().st_size if base_file.is_file() else 0,
            "exists": base_file.is_file(),
        }
    except Exception as exc:  # noqa: BLE001
        lib = {"error": f"{type(exc).__name__}: {exc}"}
    out["library"] = lib

    # ② VLM 索引
    vlm: dict[str, Any] = {}
    if "vlm_index" in mods:
        try:
            vlm = mods["vlm_index"].status(int(form))
        except Exception as exc:  # noqa: BLE001
            vlm = {"error": f"{type(exc).__name__}: {exc}"}
    out["vlm_index"] = vlm

    # ③ 类目目录
    catalog: dict[str, Any] = {}
    if "category_catalog" in mods:
        try:
            catalog = mods["category_catalog"].status(int(form))
        except Exception as exc:  # noqa: BLE001
            catalog = {"error": f"{type(exc).__name__}: {exc}"}
    out["catalog"] = catalog

    # ④ 类目画像
    profile: dict[str, Any] = {}
    if "category_profile" in mods:
        try:
            profile = mods["category_profile"].warm_status(int(form))
        except Exception as exc:  # noqa: BLE001
            profile = {"error": f"{type(exc).__name__}: {exc}"}
    out["profile"] = profile

    # ⑤ 链路是否就绪 + 逐项原因
    #
    # 「VLM 索引过期」不该让整条链路显示未就绪：它会自动重建，且旧索引仍然可读，
    # 映射与画像都还能跑。真正阻断业务的是「源缺失 / 索引从未构建 / 目录没有 /
    # 画像覆盖不足」这四类硬条件。把过期单独列成提醒，不再拖累整体判定，
    # 否则用户看到「未完全就绪」却找不到到底缺什么。
    blockers: list[str] = []
    warnings: list[str] = []
    if not lib.get("exists"):
        blockers.append("爆款库基线缺失")
    if not vlm.get("usable"):
        blockers.append("VLM 索引未构建")
    elif not vlm.get("fresh"):
        warnings.append("VLM 索引已过期（可正常使用，建议重建以覆盖新增素材）")
    if not catalog.get("available"):
        blockers.append("类目目录缺失")
    if (profile.get("coverage_ratio") or 0) <= 0.9:
        blockers.append(
            f"类目画像覆盖不足（{profile.get('n_profiles', 0)}/"
            f"{profile.get('n_catalog_leaves', 0)}）"
        )
    out["ready"] = not blockers
    out["blockers"] = blockers
    out["warnings"] = warnings
    if "hotspot_db" in mods:
        try:
            out["storage"] = mods["hotspot_db"].storage_overview(hotspot_root())
        except Exception:  # noqa: BLE001
            out["storage"] = {}
    out["summary"] = {
        "library": f"{lib.get('base_date') or '—'} · {_human(lib.get('bytes'))}",
        "vlm_index": (f"{_human(vlm.get('bytes'))} · {vlm.get('n_records', 0)} 条 · "
                      f"{'新鲜' if vlm.get('fresh') else '需重建' if vlm.get('usable') else '未构建'}"),
        "catalog": (f"{catalog.get('n_categories', 0)} 类目 · "
                    f"{_human(catalog.get('bytes'))} · "
                    f"{'新鲜' if catalog.get('fresh') else '可用（略旧）' if catalog.get('available') else '未构建'}"),
        "profile": (f"{profile.get('n_profiles', 0)}/{profile.get('n_catalog_leaves', 0)} · "
                    f"覆盖 {round((profile.get('coverage_ratio') or 0) * 100, 1)}%"),
    }
    return out


@router.post("/hotspot/datalink/build")
def datalink_build(target: str = Query("vlm", description="vlm|profile"),
                   form: int = Query(2277),
                   limit: int = Query(0, ge=0),
                   force: bool = Query(False)) -> dict[str, Any]:
    """触发缓存构建（后台线程）。构建进度用 /hotspot/datalink 轮询。"""
    import threading

    mods = _scripts()

    def run() -> None:
        db = mods.get("hotspot_db")
        try:
            if target == "vlm":
                mods["vlm_index"].build(int(form), force=bool(force))
            elif target == "profile":
                def _report(done: int, total: int, stage: str) -> None:
                    if db is None:
                        return
                    db.set_kv(f"profile_progress:{int(form)}", {
                        "status": "running",
                        "pid": os.getpid(),
                        "stage": stage,
                        "done": done,
                        "total": total,
                        "percent": round(done / max(total, 1) * 100, 1),
                    })

                result = mods["category_profile"].warm(
                    int(form), limit=int(limit) or None, progress=_report
                )
                if db is not None:
                    db.set_kv(f"profile_progress:{int(form)}", {
                        "status": "done",
                        "stage": f"预热完成：新建 {result.get('built', 0)} / "
                                 f"跳过 {result.get('skipped', 0)} / 失败 {result.get('failed', 0)}",
                        "done": int(result.get("requested") or 0),
                        "total": int(result.get("requested") or 0),
                        "percent": 100.0,
                        "result": result,
                    })
            else:
                raise ValueError(f"未知的构建目标：{target}")
        except Exception as exc:  # noqa: BLE001 —— 失败要能被页面看见，不能静默
            if db is not None:
                key = f"vlm_progress:{int(form)}" if target == "vlm" else f"profile_progress:{int(form)}"
                db.set_kv(key, {
                    "status": "failed",
                    "stage": f"{type(exc).__name__}: {exc}"[:300],
                    "percent": 0.0,
                })

    threading.Thread(target=run, name=f"datalink-{target}", daemon=True).start()
    return {"ok": True, "submitted": True, "target": target, "form": int(form)}


# --------------------------------------------------------------------- 缓存清理
@router.get("/hotspot/cache")
def cache_usage() -> dict[str, Any]:
    """缓存占用总览：各目录体积、条目数、保留策略。"""
    mods = _scripts()
    gc = mods.get("cache_gc")
    if gc is None:
        raise HTTPException(status_code=500, detail="清理模块缺失")
    return {"usage": gc.usage(), "retention": gc.DEFAULT_RETENTION}


@router.post("/hotspot/cache/clean")
def cache_clean(dry_run: bool = Query(True, description="true 只报告，false 真删"),
                vlm_versions: int = Query(0, ge=0, le=10),
                profile_versions: int = Query(0, ge=0, le=10),
                hotspot_days: int = Query(0, ge=1, le=90)) -> dict[str, Any]:
    """清理过期缓存。默认 dry-run，前端先预览再确认。"""
    mods = _scripts()
    gc = mods.get("cache_gc")
    if gc is None:
        raise HTTPException(status_code=500, detail="清理模块缺失")
    retention: dict[str, int] = {}
    if vlm_versions:
        retention["vlm_index_versions"] = int(vlm_versions)
    if profile_versions:
        retention["profile_versions"] = int(profile_versions)
    if hotspot_days:
        retention["hotspot_days"] = int(hotspot_days)
    result = gc.clean(dry_run=bool(dry_run), retention=retention, root=hotspot_root())
    return {"ok": True, **result}


# --------------------------------------------------------------------- 类目映射
@router.get("/hotspot/map")
def map_results(date: str = Query("", description="YYYYMMDD；留空取最新")) -> dict[str, Any]:
    """类目映射结果（按事件归并一次读全）。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    rows = db.get_mappings(day, root=root)
    manifest = db.get_map_manifest(day, root=root)
    return {"date": day, "n_events": len(rows), "manifest": manifest, "items": rows}


@router.post("/hotspot/map")
def start_map(date: str = Query("", description="YYYYMMDD；留空取最新"),
              form: int = Query(2277),
              parallel: int = Query(3, ge=1, le=5),
              limit: int = Query(0, ge=0),
              rebuild: bool = Query(False,
                                    description="true=全量重跑（慢，900s+）；false=只补未映射的")) -> dict[str, Any]:
    """触发类目映射（后台线程）。进度用 /hotspot/map/status 轮询。"""
    import threading

    day = _resolve_day(date or None)
    root = hotspot_root()
    mods = _scripts()
    if "hotspot_map" not in mods:
        raise HTTPException(status_code=500, detail="映射模块缺失")
    db = _db()

    def run() -> None:
        try:
            mods["hotspot_map"].map_events(root, day, form=int(form),
                                           parallel=int(parallel), limit=int(limit),
                                           incremental=not bool(rebuild))
        except Exception as exc:  # noqa: BLE001
            db.set_map_error(day, f"{type(exc).__name__}: {exc}", root=root)

    threading.Thread(target=run, name="hotspot-map", daemon=True).start()
    return {"ok": True, "submitted": True, "date": day, "form": int(form), "limit": int(limit)}


@router.get("/hotspot/map/status")
def map_status(date: str = Query("", description="YYYYMMDD；留空取最新")) -> dict[str, Any]:
    """映射进度：已产出条数 / 可借势事件数 / 是否完成。"""
    db = _db()
    root = hotspot_root()
    day = _resolve_day(date or None)
    analysis = db.get_analysis(day, root=root)
    scope = sum(1 for r in analysis if r.get("borrowable"))
    rows = db.get_mappings(day, root=root)
    manifest = db.get_map_manifest(day, root=root)
    error = db.get_map_error(day, root=root)[:300]
    return {"date": day, "n_scope": scope, "n_done": len(rows),
            "running": bool(scope and len(rows) < scope),
            "manifest": manifest, "error": error}


# --------------------------------------------------------------------- 爆点解析
@router.get("/hotspot/insight/list")
def insight_list() -> dict[str, Any]:
    """已生成的爆点解析列表（只读摘要）。"""
    mods = _scripts()
    mod = mods.get("hotspot_insight")
    if mod is None:
        raise HTTPException(status_code=500, detail="解析模块缺失")
    return {"items": mod.list_insights(hotspot_root())}


@router.get("/hotspot/insight/{insight_id}")
def insight_get(insight_id: str) -> dict[str, Any]:
    """读取单个解析全文（含事实/机制/符号/方案）。"""
    mods = _scripts()
    mod = mods.get("hotspot_insight")
    if mod is None:
        raise HTTPException(status_code=500, detail="解析模块缺失")
    row = mod.get_insight(hotspot_root(), insight_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"解析不存在：{insight_id}")
    return row


@router.post("/hotspot/insight")
def start_insight(payload: dict[str, Any]) -> dict[str, Any]:
    """触发解析（后台线程）。请求体 ``{event_id, category_key, date?, form?}``。"""
    import threading

    mods = _scripts()
    mod = mods.get("hotspot_insight")
    if mod is None:
        raise HTTPException(status_code=500, detail="解析模块缺失")
    event_id = str(payload.get("event_id") or "").strip()
    category_key = str(payload.get("category_key") or "").strip()
    if not event_id or not category_key:
        raise HTTPException(status_code=400, detail="需要 event_id 与 category_key")
    day = _resolve_day(payload.get("date") or None)
    form = int(payload.get("form") or 2277)
    key = f"{event_id}::{category_key}"
    # 去重：同一 事件×类目 已在跑就直接返回现有任务。
    # 否则重复点击会起第二个线程，两个线程抢写同一个 box，前端会看到
    # 进度回跳（elapsed_s 从 6.1s 变回 0.8s）而误以为卡死。
    running = _INSIGHT_JOBS.get(key)
    if running and running.get("status") == "running":
        return {"ok": True, "submitted": False, "already_running": True, **running}

    box: dict[str, Any] = {"status": "running", "event_id": event_id,
                           "category_key": category_key, "date": day,
                           "stage": "排队中", "percent": 0,
                           "started_at": dt.datetime.now().isoformat(timespec="seconds"),
                           "elapsed_s": 0}
    started = dt.datetime.now()

    def progress(percent: int, stage: str) -> None:
        """把解析脚本的阶段进度透出给前端轮询。

        没有这一步，界面在 70–90 秒里一直是「解析中…（0s）」，用户无法判断
        是卡死还是在跑——这正是「一直卡在解析中」的直接原因。
        """
        box.update({
            "percent": max(0, min(100, int(percent))),
            "stage": str(stage or "")[:80],
            "elapsed_s": round((dt.datetime.now() - started).total_seconds(), 1),
        })

    def run() -> None:
        try:
            result = mod.analyse(hotspot_root(), day, event_id, category_key,
                                 form=form, progress=progress)
            box.update(result)
            # 解析失败会返回 ok=False（如类目不在映射里），要如实透传给前端，
            # 否则前端会一直等 done。
            box["status"] = "done" if result.get("ok") else "failed"
            if not result.get("ok"):
                box["error"] = result.get("message") or "解析未通过"
        except Exception as exc:  # noqa: BLE001
            box.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        finally:
            box["elapsed_s"] = round((dt.datetime.now() - started).total_seconds(), 1)

    _INSIGHT_JOBS[key] = box
    threading.Thread(target=run, name="hotspot-insight", daemon=True).start()
    return {"ok": True, "submitted": True, **box}


_INSIGHT_JOBS: dict[str, dict[str, Any]] = {}


@router.get("/hotspot/insight/job/status")
def insight_job_status(event_id: str = Query(""), category_key: str = Query("")) -> dict[str, Any]:
    """解析进度（内存态，进程重启即丢失；结果以 insight 列表为准）。

    返回 ``percent`` / ``stage`` / ``elapsed_s``，前端据此显示「第几秒、在做什么」。
    进程重启后这里会返回 ``unknown``，前端应回退去解析列表里找结果，
    而不是无限等待。
    """
    key = f"{event_id}::{category_key}"
    job = _INSIGHT_JOBS.get(key)
    if not job:
        return {"job": {"status": "unknown",
                        "hint": "任务状态已丢失（服务可能重启过）；请查看解析列表"}}
    return {"job": job}


# --------------------------------------------------------------------- 解析报告
@router.get("/hotspot/insight/report/{insight_id}.html")
def insight_report_html(insight_id: str) -> Any:
    """解析报告 HTML（从 hotspot.db 读取）。"""
    from fastapi.responses import HTMLResponse

    if "/" in insight_id or ".." in insight_id:
        raise HTTPException(status_code=400, detail="非法 insight_id")
    html_text = _db().get_insight_report(insight_id, root=hotspot_root())
    if not html_text:
        raise HTTPException(status_code=404, detail="还没有生成报告 HTML")
    return HTMLResponse(content=html_text)


# --------------------------------------------------------------------- 趋势
@router.get("/hotspot/trend")
def trend_snapshot(form: int = Query(2277),
                   direction: str = Query("rising", description="rising|falling|all"),
                   metric: str = Query("ctr", description="ctr|cvr|roi"),
                   days: int = Query(6, ge=2, le=14, description="重建窗口（期数）"),
                   category: str = Query(""),
                   evidence: str = Query("", description="A|B|C|A,B"),
                   min_impressions: int = Query(0, ge=0),
                   feature_key: str = Query(""),
                   feature_value: str = Query(""),
                   group: str = Query("primary",
                                      description="primary|all|flat|collapsed|window|excluded"),
                   regime: str = Query(""),
                   limit: int = Query(120, ge=1, le=500)) -> dict[str, Any]:
    """趋势榜：按 CTR 变化排序，带五状态位、证据等级与同品类相对表现。"""
    mods = _scripts()
    mod = mods.get("hotspot_trend")
    if mod is None:
        raise HTTPException(status_code=500, detail="趋势模块缺失")
    try:
        return mod.snapshot(int(form), metric=metric, days=int(days),
                            category=category, direction=direction, evidence=evidence,
                            min_impressions=int(min_impressions), limit=int(limit),
                            feature_key=feature_key, feature_value=feature_value,
                            group=group, regime=regime)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/hotspot/trend/status")
def trend_status(form: int = Query(2277)) -> dict[str, Any]:
    """趋势索引状态：是否已构建、窗口、素材数、分桶、新鲜度。"""
    mods = _scripts()
    mod = mods.get("hotspot_trend")
    if mod is None:
        raise HTTPException(status_code=500, detail="趋势模块缺失")
    try:
        return mod.status(int(form))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"{type(exc).__name__}: {exc}") from exc


@router.get("/hotspot/trend/detail")
def trend_detail(form: int = Query(2277),
                 material_hash: str = Query(""),
                 material_key: str = Query("")) -> dict[str, Any]:
    """单素材详情（含完整逐期序列）。"""
    mods = _scripts()
    mod = mods.get("hotspot_trend")
    if mod is None:
        raise HTTPException(status_code=500, detail="趋势模块缺失")
    try:
        return mod.detail(int(form), material_hash=material_hash, material_key=material_key)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/hotspot/trend/rebuild")
def trend_rebuild(form: int = Query(2277), days: int = Query(6, ge=2, le=14),
                  with_vlm: bool = Query(True)) -> dict[str, Any]:
    """重建趋势索引（后台线程）。读 N 份 408 MB 快照，约 5–10 分钟。"""
    import threading

    mods = _scripts()
    mod = mods.get("hotspot_trend")
    if mod is None:
        raise HTTPException(status_code=500, detail="趋势模块缺失")
    box: dict[str, Any] = {"status": "running", "form": int(form),
                           "stage": "排队中", "percent": 0}

    def progress(current: int, total: int, stage: str) -> None:
        box.update({"percent": round(current / max(total, 1) * 100, 1), "stage": stage})

    def run() -> None:
        try:
            box.update(mod.build_index(int(form), int(days), progress=progress,
                                       with_vlm=bool(with_vlm)))
            box["status"] = "done"
        except Exception as exc:  # noqa: BLE001
            box.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})

    _TREND_JOBS[int(form)] = box
    threading.Thread(target=run, name="trend-rebuild", daemon=True).start()
    return {"ok": True, "submitted": True, "form": int(form), "days": int(days)}


_TREND_JOBS: dict[int, dict[str, Any]] = {}


@router.get("/hotspot/trend/job")
def trend_job(form: int = Query(2277)) -> dict[str, Any]:
    return {"job": _TREND_JOBS.get(int(form)) or {"status": "unknown"}}


# --------------------------------------------------------------------- 爆款图片
@router.get("/hotspot/ecom")
def ecom_snapshot(platform: str = Query("", description="amazon|taobao|jd|all；留空取全部"),
                  date: str = Query("", description="YYYYMMDD；留空取最新"),
                  limit: int = Query(600, ge=1, le=1000),
                  view: str = Query("", description="cards：爆款图片列表，只返回卡片字段并走缓存")) -> dict[str, Any]:
    """电商爆款图快照（结构对齐 DR：items/platforms/metrics/degraded）。"""
    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    chosen = "" if platform in ("", "all") else platform
    if view == "cards":
        return mod.card_snapshot(platform=chosen, date=date, limit=int(limit))
    return mod.snapshot(platform=chosen, date=date, limit=int(limit))


@router.get("/hotspot/ecom/dates")
def ecom_dates() -> dict[str, Any]:
    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    return {"dates": mod.dates()}


@router.get("/hotspot/ecom/progress")
def ecom_progress(date: str = Query("")) -> dict[str, Any]:
    """采集进度（从 SQLite kv_config 读取；无记录时返回 idle）。"""
    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    return mod.read_progress(date)


@router.get("/hotspot/ecom/image")
def ecom_image(platform: str = Query("amazon"), date: str = Query(""),
               path: str = Query(..., description="图片 key 或相对路径")) -> Any:
    """从 ``cache.db`` 读取电商参考图 BLOB 并返回 HTTP 图片响应。"""
    from fastapi.responses import Response

    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    day = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    found = mod.image_blob(day, platform, path)
    if found is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    raw, content_type = found
    return Response(
        content=raw,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.get("/hotspot/ecom/thumb")
def ecom_thumb(platform: str = Query("amazon"), date: str = Query(""),
               path: str = Query(..., description="图片 key 或相对路径")) -> Any:
    """卡片缩略图。文件不存在时从原图生成并落盘，详情接口仍返回原图。"""
    from fastapi.responses import Response

    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    day = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    found = mod.ensure_thumbnail(day, platform, path)
    if found is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    raw, content_type = found
    return Response(
        content=raw,
        media_type=content_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )


@router.post("/hotspot/ecom/pull")
def ecom_pull(platform: str = Query("all", description="amazon|taobao|jd|all"),
              top: int = Query(100, ge=1, le=200),
              cap: int = Query(6, ge=1, le=10),
              keywords: str = Query(""),
              date: str = Query(""),
              force: bool = Query(False)) -> dict[str, Any]:
    """采集电商爆款图（后台线程）。三平台全量约 4–6 分钟。"""
    import threading

    mods = _scripts()
    mod = mods.get("ecom_pool")
    if mod is None:
        raise HTTPException(status_code=500, detail="电商模块缺失")
    day = (date or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    box: dict[str, Any] = {"status": "running", "platform": platform, "date": day,
                           "percent": 0, "stage": "提交中"}

    def run() -> None:
        try:
            result = mod.collect_all(platform, top=int(top), per_group_cap=int(cap),
                                     keywords=keywords, force=bool(force), date=day)
            box.update(result)
            box["status"] = "done" if result.get("ok") else "failed"
        except Exception as exc:  # noqa: BLE001
            box.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})

    _ECOM_JOBS[platform] = box
    threading.Thread(target=run, name=f"ecom-pull-{platform}", daemon=True).start()
    return {"ok": True, "submitted": True, "platform": platform, "date": day,
            "est_seconds": 300}


_ECOM_JOBS: dict[str, dict[str, Any]] = {}


@router.get("/hotspot/ecom/job")
def ecom_job(platform: str = Query("all")) -> dict[str, Any]:
    return {"job": _ECOM_JOBS.get(platform) or {"status": "unknown"}}


def warm_caches() -> dict[str, Any]:
    """预热热点侧的重缓存，避免首屏请求替所有用户付冷启动成本。

    - 趋势索引：6.5 MB JSON，冷读约 1 秒；未预热时首次请求要 4 秒
    - VLM 索引状态：要扫 11 个分片（每个 268 MB），冷态约 6 秒
    - 类目目录：11 MB，冷态约 0.1 秒
    """
    import time as _time

    mods = _scripts()
    result: dict[str, Any] = {}
    started = _time.monotonic()
    for name, fn in (
        ("trend", lambda: mods["hotspot_trend"].load_index(2277) if "hotspot_trend" in mods else None),
        ("vlm_index", lambda: mods["vlm_index"].status(2277) if "vlm_index" in mods else None),
        ("catalog", lambda: mods["category_catalog"].load(2277) if "category_catalog" in mods else None),
        # 画像覆盖度要 glob 4858 个文件，Ceph 上冷态 35 秒；预热后走 5 分钟缓存
        ("profile", lambda: mods["category_profile"].warm_status(2277) if "category_profile" in mods else None),
    ):
        t0 = _time.monotonic()
        try:
            fn()
            result[name] = round(_time.monotonic() - t0, 2)
        except Exception as exc:  # noqa: BLE001
            result[name] = f"skip: {type(exc).__name__}"
    result["total_s"] = round(_time.monotonic() - started, 2)
    return result

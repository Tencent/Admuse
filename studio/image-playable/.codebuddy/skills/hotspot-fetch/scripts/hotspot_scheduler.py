"""热点例行任务调度器：每小时后台增量拉取热点、每日构建趋势与电商图，并维护 SQLite 台账。

设计要点（对齐 DR ``hourly_runner`` 的监控模型）
------------------------------------------------
1. **进程内调度**：不依赖宿主机 cron（目标环境可能没有 crontab 权限），
   由 FastAPI startup 拉起一个 daemon 线程，每小时第 N 分触发一次。
2. **配置可热更**：调度配置存 ``hotspot.db`` 的 ``kv_config['schedule']``，
   改配置后直接生效，不用重启服务。
3. **单实例租约锁**：用 ``hotspot_db.acquire_lease`` 防止多 worker / 多进程重复拉取，
   彻底消除 ``.pull.lock`` / ``.build.lock`` 文件。
4. **台账与日志全入库**：每轮执行结果写入 ``routine_runs``，子进程输出写入 ``routine_logs``。
5. **失败不炸**：单轮失败只记台账，线程继续等下一周期。
"""
from __future__ import annotations

import datetime as dt
import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

DEFAULT_SCHEDULE = {
    "enabled": True,
    "minute": 5,          # 每小时第 5 分拉热点（与 DR 一致）
    "total": 200,         # 单次拉取条数（上游硬上限 200）
    "days": 1,
    # 趋势索引：meta 快照每日更新，本例行按天重建一次即可
    "trend_enabled": True,
    "trend_minute": 20,
    "trend_hour": 4,      # 每天几点重建（凌晨，避开高峰与拉取）
    "trend_form": 2277,
    "trend_days": 14,
    # 爆款图片：三平台采集，日更即可
    "ecom_enabled": True,
    "ecom_minute": 40,
    "ecom_hour": 3,       # 每天几点跑（凌晨，避开高峰）
    "ecom_platforms": "amazon,taobao,jd",
    "ecom_top": 100,
    "ecom_cap": 6,
    "updated_at": "",
}


def _load_sibling(name: str):
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    sys.modules[name] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def _datalink():
    return _load_sibling("datalink")


def _db():
    return _load_sibling("hotspot_db")


# --------------------------------------------------------------------- 路径
def hotspot_root() -> Path:
    """统一走 datalink.platform_root()，保证与后台页面配置的写入根完全一致。"""
    return _datalink().platform_root()


def script_path() -> Path:
    return Path(__file__).resolve().parent / "hotspot.py"


# --------------------------------------------------------------------- 配置
def get_config(root: Path | None = None) -> dict[str, Any]:
    root = root or hotspot_root()
    raw = _db().get_kv("schedule", {}, root=root)
    if not isinstance(raw, dict):
        raw = {}
    cfg = {**DEFAULT_SCHEDULE, **raw}
    cfg["minute"] = max(0, min(int(cfg.get("minute") or 5), 59))
    cfg["total"] = max(1, min(int(cfg.get("total") or 200), 200))
    cfg["days"] = max(1, min(int(cfg.get("days") or 1), 7))
    cfg["trend_minute"] = max(0, min(int(cfg.get("trend_minute") or 20), 59))
    cfg["trend_hour"] = max(0, min(int(cfg.get("trend_hour") or 4), 23))
    cfg["trend_days"] = max(2, min(int(cfg.get("trend_days") or 6), 14))
    cfg["ecom_minute"] = max(0, min(int(cfg.get("ecom_minute") or 40), 59))
    cfg["ecom_hour"] = max(0, min(int(cfg.get("ecom_hour") or 3), 23))
    cfg["ecom_top"] = max(10, min(int(cfg.get("ecom_top") or 100), 200))
    cfg["ecom_cap"] = max(1, min(int(cfg.get("ecom_cap") or 6), 10))
    return cfg


def update_config(updates: dict[str, Any], root: Path | None = None) -> dict[str, Any]:
    root = root or hotspot_root()
    cfg = get_config(root)
    if updates.get("enabled") is not None:
        cfg["enabled"] = bool(updates["enabled"])
    if updates.get("minute") is not None:
        cfg["minute"] = max(0, min(int(updates["minute"]), 59))
    if updates.get("total") is not None:
        cfg["total"] = max(1, min(int(updates["total"]), 200))
    if updates.get("days") is not None:
        cfg["days"] = max(1, min(int(updates["days"]), 7))
    if updates.get("trend_enabled") is not None:
        cfg["trend_enabled"] = bool(updates["trend_enabled"])
    if updates.get("trend_hour") is not None:
        cfg["trend_hour"] = max(0, min(int(updates["trend_hour"]), 23))
    if updates.get("trend_minute") is not None:
        cfg["trend_minute"] = max(0, min(int(updates["trend_minute"]), 59))
    if updates.get("trend_days") is not None:
        cfg["trend_days"] = max(2, min(int(updates["trend_days"]), 14))
    if updates.get("ecom_enabled") is not None:
        cfg["ecom_enabled"] = bool(updates["ecom_enabled"])
    if updates.get("ecom_hour") is not None:
        cfg["ecom_hour"] = max(0, min(int(updates["ecom_hour"]), 23))
    if updates.get("ecom_minute") is not None:
        cfg["ecom_minute"] = max(0, min(int(updates["ecom_minute"]), 59))
    if updates.get("ecom_platforms") is not None:
        wanted = [p.strip() for p in str(updates["ecom_platforms"]).split(",") if p.strip()]
        cfg["ecom_platforms"] = ",".join(wanted) or DEFAULT_SCHEDULE["ecom_platforms"]
    cfg["updated_at"] = dt.datetime.now().isoformat(timespec="seconds")
    _db().set_kv("schedule", cfg, root=root)
    return cfg


# --------------------------------------------------------------------- 台账
def load_ledger(root: Path | None = None, day: str | None = None) -> dict[str, Any]:
    root = root or hotspot_root()
    day = (day or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    runs = _db().list_routine_runs(day, root=root)
    updated_at = runs[-1].get("finished_at") or runs[-1].get("started_at") if runs else ""
    return {
        "schema_version": "hotspot-hourly-ledger-v1",
        "date": day,
        "runs": runs,
        "total_new": sum(int(r.get("n_new") or 0) for r in runs),
        "total_fetched": sum(int(r.get("n_fetched") or 0) for r in runs),
        "updated_at": updated_at,
    }


def append_run(row: dict[str, Any], root: Path | None = None,
               day: str | None = None) -> dict[str, Any]:
    """把一轮执行结果追加进 SQLite 台账（保留最近 48 条）。"""
    root = root or hotspot_root()
    day_key = (day or dt.datetime.now().strftime("%Y%m%d")).replace("-", "")
    _db().append_routine_run(day_key, row, max_runs_per_day=48, root=root)
    return load_ledger(root, day_key)


# --------------------------------------------------------------------- 执行
def _subproc_env(root: Path) -> dict[str, str]:
    """传递环境给子进程；若调用方显式指定了临时 root（如单测），保持一致。"""
    env = dict(os.environ)
    if root.resolve() != hotspot_root().resolve():
        env["DR_HOTSPOT_ROOT"] = str(root.resolve())
    return env


def pull_once(*, total: int = 200, days: int = 1,
              trigger: str = "schedule", root: Path | None = None,
              auto_judge: bool = True, auto_map: bool = True) -> dict[str, Any]:
    """执行一次增量拉取 → 判定 → 类目映射，写入 SQLite 台账与日志。"""
    root = root or hotspot_root()
    db = _db()
    started = dt.datetime.now()
    day = started.strftime("%Y%m%d")
    batch_id = f"hp-{started.strftime('%Y%m%d-%H%M%S')}"
    row: dict[str, Any] = {
        "batch_id": batch_id,
        "kind": "pull",
        "trigger": trigger,
        "started_at": started.isoformat(timespec="seconds"),
        "status": "running",
        "stages": [
            {"stage": "PULL", "label": "热点拉取", "status": "running"},
        ],
    }

    with db.acquire_lease("routine:pull", ttl_seconds=1800.0, root=root) as ok:
        if not ok:
            row.update(status="skipped_busy", finished_at=started.isoformat(timespec="seconds"),
                       error="上一轮拉取仍在进行")
            append_run(row, root, day)
            return row

        env = _subproc_env(root)
        argv = [sys.executable, str(script_path()), "pull",
                "--total", str(int(total)), "--days", str(int(days)),
                "--date", day, "--incremental"]
        try:
            proc = subprocess.run(argv, capture_output=True, text=True,
                                  timeout=280, env=env)
            log_buf = (f"===== {started.isoformat(timespec='seconds')} "
                       f"trigger={trigger} total={total} days={days} =====\n"
                       + (proc.stdout or ""))
            if proc.stderr:
                log_buf += "\n[stderr]\n" + proc.stderr
            db.append_log(day, "pull", log_buf, root=root)

            payload: dict[str, Any] = {}
            for line in reversed((proc.stdout or "").strip().splitlines()):
                line = line.strip()
                if line.startswith("{"):
                    try:
                        payload = json.loads(line)
                        break
                    except json.JSONDecodeError:
                        continue
            finished = dt.datetime.now()
            if payload.get("ok"):
                metrics = payload.get("metrics") or {}
                row.update({
                    "status": "done",
                    "n_fetched": payload.get("n_pool"),
                    "n_new": payload.get("n_new"),
                    "n_pool": payload.get("n_pool"),
                    "n_blocked": metrics.get("n_blocked"),
                    "metrics": metrics,
                    "finished_at": finished.isoformat(timespec="seconds"),
                    "elapsed_s": round((finished - started).total_seconds(), 1),
                    "stages": [{"stage": "PULL", "label": "热点拉取", "status": "done"}],
                })
                if auto_judge and int(payload.get("n_new") or 0) > 0:
                    jrow = _run_judge(root, day, env)
                    row["judge"] = jrow
                    row["stages"].append({
                        "stage": "JUDGE", "label": "可借势判定",
                        "status": jrow.get("status"),
                        "n_borrowable": jrow.get("n_borrowable"),
                        "n_blocked": jrow.get("n_blocked"),
                    })
                    if jrow.get("status") == "done":
                        row["status"] = "done"
                    row["elapsed_s"] = round(
                        (dt.datetime.now() - started).total_seconds(), 1)
                if auto_map:
                    pending = _pending_map_count(root, day)
                    row["map_pending"] = pending
                    if pending > 0:
                        mrow = _run_map(root, day)
                        row["map"] = mrow
                        row["stages"].append({
                            "stage": "MAP", "label": "类目映射",
                            "status": mrow.get("status"),
                            "n_mapped": mrow.get("n_mapped"),
                            "n_no_match": mrow.get("n_no_match"),
                            "pending_before": pending,
                        })
                        row["elapsed_s"] = round(
                            (dt.datetime.now() - started).total_seconds(), 1)
            else:
                row.update({
                    "status": "failed",
                    "error": payload.get("message") or (proc.stderr or "")[-400:],
                    "finished_at": finished.isoformat(timespec="seconds"),
                    "elapsed_s": round((finished - started).total_seconds(), 1),
                    "stages": [{"stage": "PULL", "label": "热点拉取", "status": "failed"}],
                })
        except subprocess.TimeoutExpired:
            db.append_log(day, "pull", "[error] 拉取超时（>280s）", root=root)
            row.update(status="failed", error="拉取超时（>280s）",
                       finished_at=dt.datetime.now().isoformat(timespec="seconds"),
                       stages=[{"stage": "PULL", "label": "热点拉取", "status": "failed"}])
        except Exception as exc:  # noqa: BLE001
            db.append_log(day, "pull", f"[error] {type(exc).__name__}: {exc}", root=root)
            row.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                       finished_at=dt.datetime.now().isoformat(timespec="seconds"),
                       stages=[{"stage": "PULL", "label": "热点拉取", "status": "failed"}])

    append_run(row, root, day)
    return row


def _run_judge(root: Path, day: str, env: dict[str, str]) -> dict[str, Any]:
    """在拉取之后跑一轮判定（只判未判定的，已判的复用）。"""
    db = _db()
    argv = [sys.executable, str(script_path()), "judge", "--date", day,
            "--batch", "5", "--parallel", "3"]
    started = dt.datetime.now()
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              timeout=270, env=env)
        log_buf = f"===== {started.isoformat(timespec='seconds')} auto-judge =====\n" + (proc.stdout or "")
        if proc.stderr:
            log_buf += "\n[stderr]\n" + proc.stderr
        db.append_log(day, "judge", log_buf, root=root)

        payload: dict[str, Any] = {}
        for line in reversed((proc.stdout or "").strip().splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    payload = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
        return {
            "status": "done" if payload.get("ok") else "failed",
            "judged": payload.get("judged"),
            "n_borrowable": payload.get("n_borrowable"),
            "n_blocked": payload.get("n_blocked"),
            "failures": len(payload.get("failures") or []),
            "error": None if payload.get("ok") else (payload.get("message") or "")[-200:],
            "elapsed_s": round((dt.datetime.now() - started).total_seconds(), 1),
        }
    except subprocess.TimeoutExpired:
        db.append_log(day, "judge", "[error] 判定超时（>270s）", root=root)
        return {"status": "failed", "error": "判定超时（>270s）"}
    except Exception as exc:  # noqa: BLE001
        db.append_log(day, "judge", f"[error] {type(exc).__name__}: {exc}", root=root)
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}"}


def _pending_map_count(root: Path, day: str) -> int:
    """还有多少「可借势但未映射」的事件。"""
    db = _db()
    analysis = db.get_analysis(day, root=root)
    mapped = {str(r.get("event_id")) for r in db.get_mappings(day, root=root)}
    borrowable = [str(r.get("event_id")) for r in analysis if r.get("borrowable") is True]
    return sum(1 for eid in borrowable if eid not in mapped)


def _run_map(root: Path, day: str, form: int = 2277) -> dict[str, Any]:
    """在判定之后跑一轮类目映射（只补未映射的可借势事件）。"""
    db = _db()
    started = dt.datetime.now()
    try:
        mod = _load_sibling("hotspot_map")
        result = mod.map_events(root, day, form=int(form), parallel=3)
        db.append_log(
            day,
            "map",
            f"===== {started.isoformat(timespec='seconds')} auto-map =====\n"
            + json.dumps(result, ensure_ascii=False)[:4000],
            root=root,
        )
        return {
            "status": "done" if result.get("ok") else "failed",
            "n_events": result.get("n_events"),
            "n_reused": result.get("n_reused"),
            "n_mapped": result.get("n_mapped"),
            "n_no_match": result.get("n_no_match"),
            "cache_hits": result.get("cache_hits"),
            "cache_saves": result.get("cache_saves"),
            "error": None if result.get("ok") else result.get("message"),
            "elapsed_s": round((dt.datetime.now() - started).total_seconds(), 1),
        }
    except Exception as exc:  # noqa: BLE001
        db.append_log(
            day,
            "map",
            f"===== {started.isoformat(timespec='seconds')} auto-map =====\n"
            + json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False),
            root=root,
        )
        return {"status": "failed", "error": f"{type(exc).__name__}: {exc}",
                "elapsed_s": round((dt.datetime.now() - started).total_seconds(), 1)}


# --------------------------------------------------------------------- 调度线程
class Scheduler:
    """单线程顺序调度：每小时拉热点、每天重建趋势、每天采集电商图。"""

    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._last_run: dict[str, Any] | None = None
        self._last_trend: dict[str, Any] | None = None
        self._last_ecom: dict[str, Any] | None = None
        self._last_tick: str | None = None

    def _load_tick(self, root: Path | None = None) -> str:
        """读回上次去重键（存 hotspot.db kv_config['scheduler_ticks']，同一天内有效）。"""
        payload = _db().get_kv("scheduler_ticks", {}, root=root or hotspot_root())
        if not isinstance(payload, dict):
            return ""
        day = dt.datetime.now().strftime("%Y%m%d")
        if str(payload.get("date") or "") != day:
            return ""
        return str(payload.get("tick") or "")

    def _save_tick(self, tick: str, root: Path | None = None) -> None:
        _db().set_kv("scheduler_ticks", {
            "date": dt.datetime.now().strftime("%Y%m%d"),
            "tick": tick,
            "updated_at": dt.datetime.now().isoformat(timespec="seconds"),
        }, root=root or hotspot_root())

    # ── 生命周期 ──
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="hotspot-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def last_run(self) -> dict[str, Any] | None:
        return self._last_run

    def last_trend(self) -> dict[str, Any] | None:
        return self._last_trend

    def last_ecom(self) -> dict[str, Any] | None:
        return self._last_ecom

    # ── 主循环 ──
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                cfg = get_config()
                if not cfg.get("enabled"):
                    self._stop.wait(60)
                    continue
                now = dt.datetime.now()
                hour_slot = now.strftime("%Y%m%d-%H")
                day_key = now.strftime("%Y%m%d")
                minute = int(now.minute)
                if self._last_tick is None:
                    self._last_tick = self._load_tick()

                # ① 热点拉取：每小时第 cfg["minute"] 分（本小时错过则本小时内补跑）
                if minute >= int(cfg["minute"]) and self._last_tick != f"pull-{hour_slot}":
                    self._last_tick = f"pull-{hour_slot}"
                    self._save_tick(self._last_tick)
                    gc_result = maybe_gc()
                    self._last_run = pull_once(total=int(cfg["total"]),
                                               days=int(cfg["days"]), trigger="schedule")
                    if gc_result:
                        self._last_run["gc"] = gc_result

                # ② 趋势索引：每天 cfg["trend_hour"]:cfg["trend_minute"]，到点后补跑
                elif (cfg.get("trend_enabled")
                      and self._daily_due(now, cfg["trend_hour"], cfg["trend_minute"])
                      and self._last_tick != f"trend-{day_key}"):
                    self._last_tick = f"trend-{day_key}"
                    self._save_tick(self._last_tick)
                    self._last_trend = trend_once(form=int(cfg["trend_form"]),
                                                  days=int(cfg["trend_days"]))

                # ③ 电商图：每天 cfg["ecom_hour"]:cfg["ecom_minute"]，到点后补跑
                elif (cfg.get("ecom_enabled")
                      and self._daily_due(now, cfg["ecom_hour"], cfg["ecom_minute"])
                      and self._last_tick != f"ecom-{day_key}"):
                    self._last_tick = f"ecom-{day_key}"
                    self._save_tick(self._last_tick)
                    self._last_ecom = ecom_once(platforms=str(cfg["ecom_platforms"]),
                                                top=int(cfg["ecom_top"]),
                                                cap=int(cfg["ecom_cap"]))

                self._stop.wait(30)
            except Exception:  # noqa: BLE001
                self._stop.wait(60)

    @staticmethod
    def _daily_due(now: dt.datetime, hour: int | str, minute: int | str) -> bool:
        """日更任务是否到点（含补跑）。"""
        target = now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)
        return now >= target


_SCHEDULER = Scheduler()


def get_scheduler() -> Scheduler:
    return _SCHEDULER


def status(root: Path | None = None) -> dict[str, Any]:
    """给后台页面的完整状态：配置、调度线程、三个任务的下次触发、今日台账。"""
    root = root or hotspot_root()
    cfg = get_config(root)
    ledger = load_ledger(root)
    sched = get_scheduler()
    now = dt.datetime.now()

    next_at = now.replace(minute=int(cfg["minute"]), second=0, microsecond=0)
    if next_at <= now:
        next_at += dt.timedelta(hours=1)

    trend_next = now.replace(hour=int(cfg["trend_hour"]), minute=int(cfg["trend_minute"]),
                             second=0, microsecond=0)
    if trend_next <= now:
        trend_next += dt.timedelta(days=1)

    ecom_next = now.replace(hour=int(cfg["ecom_hour"]), minute=int(cfg["ecom_minute"]),
                            second=0, microsecond=0)
    if ecom_next <= now:
        ecom_next += dt.timedelta(days=1)

    success = [r for r in ledger["runs"] if r.get("status") == "done"]
    failed = [r for r in ledger["runs"] if r.get("status") == "failed"]
    return {
        "schedule": cfg,
        "runner": {
            "thread_alive": sched.running,
            "next_run_at": next_at.isoformat(timespec="seconds") if cfg.get("enabled") else None,
            "last_run": sched.last_run(),
            "next_trend_at": (trend_next.isoformat(timespec="seconds")
                              if cfg.get("enabled") and cfg.get("trend_enabled") else None),
            "last_trend": sched.last_trend(),
            "next_ecom_at": (ecom_next.isoformat(timespec="seconds")
                             if cfg.get("enabled") and cfg.get("ecom_enabled") else None),
            "last_ecom": sched.last_ecom(),
        },
        "ledger": ledger,
        "summary": {
            "n_runs": len(ledger["runs"]),
            "n_done": len(success),
            "n_failed": len(failed),
            "total_new": ledger.get("total_new", 0),
            "last_success_at": success[-1].get("finished_at") if success else None,
        },
    }


# --------------------------------------------------------------------- 自动清理
GC_HOUR = int(os.environ.get("DR_GC_HOUR", "3"))
_gc_done_day: str | None = None


def maybe_gc(root: Path | None = None) -> dict[str, Any] | None:
    """每天执行一次缓存清理（幂等）。"""
    global _gc_done_day
    root = root or hotspot_root()
    today = dt.date.today().strftime("%Y%m%d")
    if _gc_done_day == today:
        return None
    if dt.datetime.now().hour < GC_HOUR:
        return None
    try:
        gc = _load_sibling("cache_gc")
        result = gc.clean(dry_run=False, root=root)
        _gc_done_day = today
        return result
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


# --------------------------------------------------------------------- 趋势 / 电商例行
def trend_once(*, form: int = 2277, days: int = 6,
               root: Path | None = None) -> dict[str, Any]:
    """重建趋势索引（日更）。"""
    root = root or hotspot_root()
    db = _db()
    started = dt.datetime.now()
    day = started.strftime("%Y%m%d")
    row: dict[str, Any] = {
        "batch_id": f"tr-{started.strftime('%Y%m%d-%H%M%S')}",
        "trigger": "schedule", "kind": "trend", "form": int(form),
        "started_at": started.isoformat(timespec="seconds"), "status": "running",
        "stages": [{"stage": "TREND", "label": "趋势索引构建", "status": "running"}],
    }
    with db.acquire_lease("routine:trend", ttl_seconds=3600.0, root=root) as ok:
        if not ok:
            row.update(status="skipped_busy",
                       finished_at=started.isoformat(timespec="seconds"),
                       error="上一轮趋势构建仍在进行")
            append_run(row, root, day)
            return row
        try:
            mod = _load_sibling("hotspot_trend")
            result = mod.build_index(int(form), int(days), root=root)
            finished = dt.datetime.now()
            row.update({
                "status": "done" if result.get("ok") else "failed",
                "n_materials": (result.get("summary") or {}).get("eligible"),
                "buckets": result.get("bucket_counts"),
                "snapshot_date": result.get("latest_date"),
                "index_mb": result.get("index_mb"),
                "finished_at": finished.isoformat(timespec="seconds"),
                "elapsed_s": round((finished - started).total_seconds(), 1),
                "stages": [{"stage": "TREND", "label": "趋势索引构建", "status": "done"}],
            })
        except Exception as exc:  # noqa: BLE001
            row.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                       finished_at=dt.datetime.now().isoformat(timespec="seconds"),
                       stages=[{"stage": "TREND", "label": "趋势索引构建", "status": "failed"}])
    append_run(row, root, day)
    return row


def ecom_once(*, platforms: str = "amazon,taobao,jd", top: int = 100, cap: int = 6,
              root: Path | None = None) -> dict[str, Any]:
    """采集电商爆款图（日更）。"""
    root = root or hotspot_root()
    db = _db()
    wanted = [p.strip() for p in str(platforms or "").split(",") if p.strip()]
    known = {"amazon", "taobao", "jd"}
    wanted = [p for p in wanted if p in known] or ["amazon", "taobao", "jd"]
    platforms_arg = "all" if set(wanted) >= known else wanted[0]
    started = dt.datetime.now()
    day = started.strftime("%Y%m%d")
    row: dict[str, Any] = {
        "batch_id": f"ec-{started.strftime('%Y%m%d-%H%M%S')}",
        "trigger": "schedule", "kind": "ecom", "platforms": platforms,
        "started_at": started.isoformat(timespec="seconds"), "status": "running",
        "stages": [{"stage": "ECOM", "label": "爆款图片采集", "status": "running"}],
    }
    with db.acquire_lease("routine:ecom", ttl_seconds=3600.0, root=root) as ok:
        if not ok:
            row.update(status="skipped_busy",
                       finished_at=started.isoformat(timespec="seconds"),
                       error="上一轮采集仍在进行")
            append_run(row, root, day)
            return row
        try:
            mod = _load_sibling("ecom_pool")
            result = mod.collect_all(platforms_arg, top=int(top), per_group_cap=int(cap),
                                     date=day, force=False, root=root)
            finished = dt.datetime.now()
            row.update({
                "status": "done" if result.get("ok") else "failed",
                "n_items": result.get("n_items"),
                "n_images": result.get("n_images"),
                "n_failed": result.get("n_failed"),
                "platforms_detail": [
                    {"platform": name, **(stats or {})}
                    for name, stats in (result.get("platform_stats") or {}).items()
                ],
                "degraded_platforms": result.get("degraded_platforms") or [],
                "finished_at": finished.isoformat(timespec="seconds"),
                "elapsed_s": round((finished - started).total_seconds(), 1),
                "stages": [{"stage": "ECOM", "label": "爆款图片采集",
                            "status": "done" if result.get("ok") else "failed"}],
            })
        except Exception as exc:  # noqa: BLE001
            row.update(status="failed", error=f"{type(exc).__name__}: {exc}",
                       finished_at=dt.datetime.now().isoformat(timespec="seconds"),
                       stages=[{"stage": "ECOM", "label": "爆款图片采集", "status": "failed"}])
    append_run(row, root, day)
    return row

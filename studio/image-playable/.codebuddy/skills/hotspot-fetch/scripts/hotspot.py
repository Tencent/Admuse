#!/usr/bin/env python3
"""热点获取与确定性过滤：技能入口脚本。

    python hotspot.py pull [--days 1] [--total 200] [--keywords X] [--date YYYYMMDD]
    python hotspot.py status [--date YYYYMMDD]
    python hotspot.py quota
    python hotspot.py dates

所有子命令都把 JSON 打到 stdout（技能侧直接读），诊断信息走 stderr。
``pull`` 是全链路唯一的付费动作，配额 500/24h，单次最多 200 条。

环境变量
--------
``DR_HOTSPOT_ROOT``           热点快照根目录（默认 ``<cwd>/var/shared``）
``HOTSPOT_UPSTREAM_TOKEN``（或 ``DEEP_RESEARCH_HOTPAT_TOKEN``，可选，拉取上游热点用）
``DEEP_RESEARCH_HOTMCP_URL``   上游地址（默认公共端点）
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import datalink  # noqa: E402
import hotspot_db as db  # noqa: E402
import hotspot_policy as policy  # noqa: E402
import hotspot_store as store  # noqa: E402
from hotmcp_client import MAX_EVENTS_PER_CALL, HotMCPClient, HotMCPError  # noqa: E402


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def out(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False), flush=True)


def hotspot_root() -> Path:
    """统一走 datalink.platform_root()，保证与页面配置的写入根一致。"""
    return datalink.platform_root()


# --------------------------------------------------------------------- 归一化
def _percentiles(values: list[float]) -> list[float]:
    """批次内分位（与 DR 内核同法，保证两端口径一致）。"""
    if not values:
        return []
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    for pos, idx in enumerate(order):
        ranks[idx] = round((pos + 1) / len(values), 4)
    return ranks


def _derive_window(event: dict) -> list[str] | None:
    """有效窗口 = [事件日, +7]；与 DR 内核 ``_derive_window`` 同口径。"""
    raw = str(event.get("event_time") or "").strip()
    day = raw.replace("-", "").split(" ")[0][:8]
    if len(day) != 8 or not day.isdigit():
        return None
    try:
        start = dt.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    except ValueError:
        return None
    end = start + dt.timedelta(days=7)
    return [start.strftime("%Y%m%d"), end.strftime("%Y%m%d")]


def _dedupe_topic(events: list[dict]) -> list[dict]:
    """同事件多词条去重：标题 + 关键词 token 交集判定（搬自 tools_hotspot）。"""
    import re as _re

    def tokens(ev: dict) -> set[str]:
        raw = (f"{ev.get('title') or ev.get('event') or ''} "
               f"{' '.join(str(k) for k in (ev.get('keywords') or [])[:5])}")
        found = set(_re.findall(r"[0-9]{2,4}|[\u4e00-\u9fff]{2,6}|[a-zA-Z]{3,}", raw.lower()))
        stop = {"回应", "原因", "曝光", "最新", "今日", "引发", "热议", "为什么",
                "怎么", "什么", "名单", "确定", "正式"}
        result: set[str] = set()
        for tok in found:
            if tok in stop:
                continue
            result.add(tok)
            if len(tok) >= 4 and not tok.isdigit():
                for i in range(len(tok) - 1):
                    bg = tok[i:i + 2]
                    if bg not in stop:
                        result.add(bg)
        return result

    kept: list[dict] = []
    kept_tokens: list[set[str]] = []
    for ev in events:
        toks = tokens(ev)
        dup = None
        if len(toks) >= 2:
            for idx, prev in enumerate(kept_tokens):
                inter = toks & prev
                if len(inter) >= 3 or (len(inter) >= 2
                                       and len(inter) / max(1, min(len(toks), len(prev))) >= 0.6):
                    dup = idx
                    break
        if dup is None:
            kept.append(ev)
            kept_tokens.append(toks)
        else:
            cur = float(ev.get("heat") or ev.get("heat_percentile") or 0)
            old = float(kept[dup].get("heat") or kept[dup].get("heat_percentile") or 0)
            if cur > old:
                kept[dup] = ev
                kept_tokens[dup] = toks
    return kept


def normalise(raw: list[dict]) -> list[dict]:
    """补 title/summary/signal_id/heat_percentile/valid_window（与 DR 同口径）。"""
    percentiles = _percentiles([float(e.get("heat") or 0) for e in raw])
    rows: list[dict] = []
    for event, pct in zip(raw, percentiles):
        row = dict(event)
        row["title"] = str(row.get("event") or row.get("title") or "").strip()
        row["summary"] = str(row.get("summary") or row.get("event") or "").strip()
        row["signal_id"] = f"hotnews-{row['event_id']}" if row.get("event_id") else None
        row["heat_percentile"] = round(float(pct), 4)
        row["heat_percentile_batch"] = row["heat_percentile"]
        row.setdefault("valid_window", _derive_window(row))
        rows.append(row)
    return rows


# --------------------------------------------------------------------- 子命令
def cmd_quota(args: argparse.Namespace) -> int:
    try:
        out({"ok": True, "quota": HotMCPClient().credit_usage()})
        return 0
    except HotMCPError as exc:
        out({"ok": False, "code": "E05", "message": str(exc)})
        return 1


def cmd_token(args: argparse.Namespace) -> int:
    """查看 / 写入热点中台上游令牌（永不回显明文）。"""
    import hotmcp_client as hot

    if args.set_token is not None:
        status = hot.save_token(args.set_token)
        out({"ok": True, "saved": bool(args.set_token.strip()), **status})
        return 0
    status = hot.token_status()
    payload: dict[str, Any] = {"ok": True, **status}
    if args.check:
        try:
            client = hot.HotMCPClient()
            payload["check"] = {"ok": True, "quota": client.credit_usage()}
        except HotMCPError as exc:
            payload["check"] = {"ok": False, "message": str(exc)}
            payload["ok"] = False
    out(payload)
    return 0 if payload.get("ok") else 1


def cmd_dates(args: argparse.Namespace) -> int:
    root = hotspot_root()
    out({"ok": True, "root": str(root), "dates": store.list_dates(root),
         "latest": store.latest_date(root)})
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    root = hotspot_root()
    rows = []
    if args.date:
        rows.append(store.summary(root, args.date))
    else:
        for day in store.list_dates(root)[-7:]:
            rows.append(store.summary(root, day))
    out({"ok": True, "root": str(root), "days": rows})
    return 0


# --------------------------------------------------------------------- 判定
def cmd_judge(args: argparse.Namespace) -> int:
    """判定：默认同步跑（小批量），--submit 时后台跑并立即返回 job_id。"""
    import hotspot_judge as judge_mod

    root = hotspot_root()
    _, day, _ = store.resolve_daily(root, args.date)

    if args.submit:
        # 后台进程：脱离当前进程组，脚本超时不中断它；日志由子进程直接写入 SQLite
        import subprocess

        argv = [sys.executable, str(Path(__file__).resolve()),
                "judge", "--date", day, "--batch", str(args.batch),
                "--parallel", str(args.parallel)]
        if args.limit:
            argv += ["--limit", str(args.limit)]
        proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                start_new_session=True, env=dict(os.environ))
        out({"ok": True, "submitted": True, "pid": proc.pid, "date": day,
             "log": str(db.hotspot_db_path(root)), "hint": "用 judge-status 轮询进度"})
        return 0

    if args.judge_status:
        out({"ok": True, "date": day, "progress": judge_mod.read_progress(root, day)})
        return 0

    try:
        result = judge_mod.judge(root, day, batch_size=args.batch,
                                 parallel=args.parallel, limit=args.limit)
        db.append_log(day, "judge", json.dumps(result, ensure_ascii=False), root=root)
    except Exception as exc:  # noqa: BLE001
        err_msg = f"{type(exc).__name__}: {exc}"
        db.append_log(day, "judge", f"[error] {err_msg}", root=root)
        out({"ok": False, "code": "E05", "message": err_msg})
        return 1
    out(result)
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    """拉取热点。

    单次上限 200（上游硬限制），但当天池子会通过 ``--incremental`` 累积：
    DR 是每小时拉一次、每次新增 10–25 条，一天下来 250–400 条。
    这也是「当天热点为什么有 300 多条」的唯一原因——不是单次拉 300。
    """
    root = hotspot_root()
    day = (args.date or "").replace("-", "").strip() or dt.datetime.now().strftime("%Y%m%d")
    try:
        client = HotMCPClient()
        raw = client.hot_events(days=args.days, total=args.total, keywords=args.keywords)
    except HotMCPError as exc:
        db.append_log(day, "pull", f"[error] {exc}", root=root)
        out({"ok": False, "code": "E05", "message": str(exc),
             "hint": "配置上游令牌：在 /ops/hotspot 填写上游访问令牌或设置 HOTSPOT_UPSTREAM_TOKEN / HOTSPOT_UPSTREAM_URL，"
                     "或写入 ~/.config/adcreative/hotpat.token（600 权限）"})
        return 1
    log(f"上游返回 {len(raw)} 条")

    # 1) 归一化（补 title/signal_id/分位/有效窗口）
    rows = normalise(raw)
    # 2) 确定性硬阻断：模型无权推翻
    kept: list[dict] = []
    blocked: list[dict] = []
    for row in rows:
        reasons = policy.event_block_reasons(row)
        if reasons:
            blocked.append({"event_id": row.get("event_id"), "title": row.get("title"),
                            "reasons": reasons})
        else:
            kept.append(row)
    # 3) 同事件多词条去重
    kept = _dedupe_topic(kept)
    kept = policy.dedupe_events(kept)

    directory, day, origin = store.resolve_daily(root, args.date)
    now = dt.datetime.now()
    cur_hour = now.strftime("%H:00")

    # 4) 增量合并（关键）：上游单次上限 200，DR 靠每小时增量把当日池累加到 300+
    existing = db.get_events(day, root=root) if args.incremental else []
    prev_manifest = db.get_day_manifest(day, root=root)
    prev_blocked = prev_manifest.get("blocked") or []
    n_new = 0
    if args.incremental and existing:
        merged = {str(r.get("event_id")): dict(r) for r in existing if r.get("event_id")}
        for row in kept:
            eid = str(row.get("event_id") or "")
            if not eid:
                continue
            if eid in merged:
                prev = merged[eid]
                merged[eid] = {**prev, **row,
                               "first_seen_hour": prev.get("first_seen_hour") or cur_hour,
                               "last_seen_hour": cur_hour}
            else:
                row["first_seen_hour"] = cur_hour
                row["last_seen_hour"] = cur_hour
                merged[eid] = row
                n_new += 1
        kept = _dedupe_topic(list(merged.values()))
        kept = policy.dedupe_events(kept)
    else:
        prev_existing = {str(r.get("event_id")): r for r in existing if r.get("event_id")}
        for row in kept:
            prev = prev_existing.get(str(row.get("event_id"))) or {}
            row["first_seen_hour"] = prev.get("first_seen_hour") or cur_hour
            row["last_seen_hour"] = cur_hour
        n_new = len([r for r in kept if str(r.get("event_id")) not in prev_existing])

    db.replace_events(day, kept, root=root)

    # 5) 清掉已不在快照里的孤立判定行（增量时已有事件都保留，判定不丢）
    keep_ids = {str(r.get("event_id")) for r in kept}
    db.prune_orphan_analysis(day, keep_ids, root=root)

    # 6) 阻断记录合并（增量时保留历史，避免"上一小时的阻断记录消失"）
    blocked_map = {str(b.get("event_id")): b for b in prev_blocked if b.get("event_id")}
    for b in blocked:
        if b.get("event_id"):
            blocked_map[str(b["event_id"])] = b
    all_blocked = [b for eid, b in blocked_map.items() if eid not in keep_ids]

    metrics = {
        "n_fetched": len(raw),
        "n_pool": len(kept),
        "n_new": n_new,
        "n_blocked": len(all_blocked),
        "n_duplicated": max(0, len(rows) - len(blocked) - n_new) if args.incremental else
                        max(0, len(rows) - len(blocked) - len(kept)),
        "n_borrowable_candidates": len(kept),
        "quota_total": int(args.total),
        "keywords": args.keywords or "",
        "incremental": bool(args.incremental),
    }
    db.save_day_manifest(day, {
        **prev_manifest,
        "schema_version": "hotspot-daily-v1",
        "work_date": day,
        "status": "pulled",
        "origin": origin,
        "created_at": prev_manifest.get("created_at") or now.isoformat(timespec="seconds"),
        "updated_at": now.isoformat(timespec="seconds"),
        "last_pull_hour": cur_hour,
        "n_fetched": len(kept),
        "n_new_in_last_pull": n_new,
        "metrics": metrics,
        "blocked": all_blocked[:200],
    }, root=root)
    store.touch_latest(root, day)

    out({"ok": True, "date": day, "dir": str(db.hotspot_db_path(root)),
         "incremental": bool(args.incremental),
         "n_pool": len(kept), "n_new": n_new, "metrics": metrics,
         "quota": client.credit_usage() if args.with_quota else None})
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="热点获取与确定性过滤")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("pull", help="从热点中台拉取并做确定性过滤")
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--total", type=int, default=MAX_EVENTS_PER_CALL,
                   help=f"单次条数（上游硬上限 {MAX_EVENTS_PER_CALL}）")
    p.add_argument("--keywords", default=None)
    p.add_argument("--date", default=None, help="覆盖日期（YYYYMMDD），默认今天")
    p.add_argument("--incremental", action="store_true",
                   help="增量合并到当日池（DR 的每小时拉取模式，累积到 300+ 条）")
    p.add_argument("--with-quota", action="store_true", help="附带配额余量")
    p.set_defaults(func=cmd_pull)

    p = sub.add_parser("status", help="查看快照体检")
    p.add_argument("--date", default=None)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("judge", help="判定事件能否借势（LLM）")
    p.add_argument("--date", default=None)
    p.add_argument("--batch", type=int, default=5, help="每批事件数（DS 推理模型建议 ≤6）")
    p.add_argument("--parallel", type=int, default=3, help="并发批次数")
    p.add_argument("--limit", type=int, default=0, help="只判前 N 条（0=全部）")
    p.add_argument("--submit", action="store_true", help="后台运行，立即返回")
    p.add_argument("--judge-status", action="store_true", help="只读进度，不执行")
    p.set_defaults(func=cmd_judge)

    p = sub.add_parser("dates", help="列出已有快照日期")
    p.set_defaults(func=cmd_dates)

    p = sub.add_parser("quota", help="查看上游配额")
    p.set_defaults(func=cmd_quota)

    p = sub.add_parser("token", help="查看 / 写入热点中台上游令牌")
    p.add_argument("--set", dest="set_token", default=None,
                   help="写入令牌到 ~/.config/adcreative/hotpat.token（传空串表示清除）")
    p.add_argument("--check", action="store_true", help="同时验证令牌可用性（只读配额）")
    p.set_defaults(func=cmd_token)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

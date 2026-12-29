#!/usr/bin/env python3
"""解读一次跑批结果：达标 / 带缺陷 / 失败，以及产物在哪。

    python3 scripts/read_result.py <run-id>
    python3 scripts/read_result.py runs/<id>
    python3 scripts/read_result.py <run-id> --json

结果文件在 `<run>/deliver/result.json`（不是 run 根目录下）。

判定口径：
- 代码模型有没有真接通，看账单里**同时**出现 code 与 vlm 两种类型；
  只有 vlm 就是没接通（代码是理解模型代写的），账单上看不出来，必须显式报。
- 带缺陷就是带缺陷，不许说成成功；轮次用尽就是没达标。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if not ((ROOT / "forge").is_dir() and (ROOT / "core").is_dir()):
    for cand in (ROOT.parent.parent, ROOT / "engine", Path.cwd()):
        if (cand / "forge").is_dir() and (cand / "core").is_dir():
            ROOT = cand
            break


def _resolve(target: str) -> Path | None:
    p = Path(target).expanduser()
    if p.is_absolute():
        if (p / "deliver" / "result.json").is_file():
            return p / "deliver" / "result.json"
        if p.is_file() and p.name == "result.json":
            return p
    work = (
        os.environ.get("ADCREATIVEBUDDY_FORGE_WORKDIR")
        or os.environ.get("FORGE_WORKDIR")
        or os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE")
        or ""
    )
    bases = [Path(work) if work else None, Path.cwd(), ROOT]
    for base in bases:
        if not base:
            continue
        cand = base / "runs" / target
        if (cand / "deliver" / "result.json").is_file():
            return cand / "deliver" / "result.json"
    if p.is_dir():
        found = sorted(p.glob("*/deliver/result.json"))
        if found:
            return found[0]
    return None


def _delivered_report_path(run_dir: Path) -> Path | None:
    """定位最终交付版本对应的 verify/vN/report.json。

    若经过 J8 回滚，优先取 result.json 的 delivered_version 或 route.json 的 delivered_round
    （round 0 对应 v1，round k 对应 v{k+1}），避免把已回滚丢弃的废稿缺陷算在最终交付物上。
    """
    res_p = run_dir / "deliver" / "result.json"
    if res_p.is_file():
        try:
            r = json.loads(res_p.read_text(encoding="utf-8"))
            dv = r.get("delivered_version")
            if dv and (run_dir / "verify" / str(dv) / "report.json").is_file():
                return run_dir / "verify" / str(dv) / "report.json"
            rep = r.get("repair") or {}
            br = rep.get("best_round")
            if isinstance(br, int) and (run_dir / "verify" / f"v{br + 1}" / "report.json").is_file():
                return run_dir / "verify" / f"v{br + 1}" / "report.json"
        except (OSError, json.JSONDecodeError):
            pass
    rt_p = run_dir / "content" / "route.json"
    if rt_p.is_file():
        try:
            rt = json.loads(rt_p.read_text(encoding="utf-8"))
            dr = rt.get("delivered_round")
            if isinstance(dr, int) and (run_dir / "verify" / f"v{dr + 1}" / "report.json").is_file():
                return run_dir / "verify" / f"v{dr + 1}" / "report.json"
        except (OSError, json.JSONDecodeError):
            pass
    cands = sorted(run_dir.glob("verify/v*/report.json"),
                   key=lambda p: int(p.parent.name[1:]) if p.parent.name[1:].isdigit() else 0)
    return cands[-1] if cands else None


def _defects(run_dir: Path) -> list[dict]:
    """只取**最终交付那一版**（best_round）的真实缺陷，并统计该缺陷在全周期出现过几轮。

    以前把 verify/v1..vN 所有轮次的缺陷全并进来，导致 Round 1–3 已经回滚作废的
    `browser.win_all_viewports (0/3)` 仍被算在 Round 0（21/21 全过）的交付物头上。
    """
    target_rep = _delivered_report_path(run_dir)
    if target_rep is None or not target_rep.is_file():
        return []
    rounds_count: dict[str, int] = {}
    for rep in sorted(run_dir.glob("verify/v*/report.json")):
        try:
            d = json.loads(rep.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        seen_in_rep: set[str] = set()
        for item in (d.get("defects") or []):
            did = str(item.get("id") or _brief(item)) if isinstance(item, dict) else _brief(item)
            seen_in_rep.add(did)
        for name in (d.get("failed") or []):
            seen_in_rep.add(str(name))
        for did in seen_in_rep:
            rounds_count[did] = rounds_count.get(did, 0) + 1

    try:
        cur = json.loads(target_rep.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    merged: dict[str, dict] = {}
    for item in (cur.get("defects") or []):
        if not isinstance(item, dict):
            item = {"id": _brief(item), "title": _brief(item)}
        did = str(item.get("id") or _brief(item))
        merged[did] = {**item, "id": did, "rounds": rounds_count.get(did, 1)}
    for name in (cur.get("failed") or []):
        did = str(name)
        if did not in merged:
            merged[did] = {"id": did, "title": f"硬检未过：{did}", "rounds": rounds_count.get(did, 1)}
    return list(merged.values())


def _brief(x) -> str:
    if isinstance(x, dict):
        for k in ("name", "check", "id", "reason", "note", "message"):
            if x.get(k):
                return f"{x.get(k)}"
        return json.dumps(x, ensure_ascii=False)[:120]
    return str(x)[:160]


def main() -> int:
    ap = argparse.ArgumentParser(description="解读跑批结果")
    ap.add_argument("target", help="run id 或 run 目录（或 result.json 路径）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    path = _resolve(args.target)
    if path is None:
        print(f"没找到结果文件：{args.target}（期望 <run>/deliver/result.json）", file=sys.stderr)
        return 2
    run_dir = path.parent.parent

    try:
        r = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"读不了结果文件：{exc}", file=sys.stderr)
        return 2

    usage = r.get("usage") or {}
    by_kind = usage.get("by_kind_cny") or {}
    code_used = "code" in by_kind and (by_kind.get("code") or 0) > 0
    vlm_used = "vlm" in by_kind and (by_kind.get("vlm") or 0) > 0

    generated = run_dir / "build" / "game.generated.js"
    pf_adapt = run_dir / "build" / "template_skeleton_adapt.json"
    pf_blueprint = run_dir / "build" / "template_scaffold_blueprint.txt"
    playable = run_dir / "deliver" / "playable.html"
    if not playable.is_file():
        playable = run_dir / "build" / "playable.html"
    deliver_dir = run_dir / "deliver"
    code_artifact = next((p for p in (generated, pf_adapt, pf_blueprint) if p.is_file()), None)

    status = str(r.get("status") or "")
    issues = _defects(run_dir)
    unreviewed_clean = (
        status == "delivered_with_defects"
        and r.get("fidelity") is None
        and not issues
        and (r.get("defects") or 0) == 0
    )
    if status == "succeeded":
        verdict = "达标"
    elif unreviewed_clean:
        verdict = "硬检全过（未开启 VLM 视觉评审，按规则标 delivered_with_defects）"
    elif status == "delivered_with_defects":
        verdict = "带缺陷交付（不是成功）"
    elif status == "failed":
        verdict = "失败"
    else:
        verdict = f"状态未知（{status or '空'}）"

    browser = r.get("browser") or {}
    n_defects = r.get("defects")
    if isinstance(n_defects, int) and not issues:
        n_defects_txt = str(n_defects)
    else:
        n_defects_txt = str(len(issues))

    out = {
        "run": run_dir.name,
        "status": status,
        "verdict": verdict,
        "gate_ok": r.get("gate_ok"),
        "hard": r.get("hard"),
        "score": r.get("score"),
        "fidelity": r.get("fidelity"),
        "code_model_used": code_used,
        "vlm_used": vlm_used,
        "by_kind_cny": by_kind,
        "calls": usage.get("calls"),
        "cost_cny": usage.get("cost_cny"),
        "defects": [_brief(x) + (f"（跨 {x['rounds']} 轮仍在）" if int(x.get("rounds") or 0) > 1 else "")
                    for x in issues],
        "browser": browser,
        "artifacts": {
            "playable_html": str(playable) if playable.is_file() else "",
            "generated_js": str(code_artifact) if code_artifact is not None else "",
            "deliver_dir": str(deliver_dir) if deliver_dir.is_dir() else "",
        },
    }

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if status == "succeeded" else 1

    print(f"{out['run']}：{verdict}")
    wall_min = (r.get("budget") or {}).get("minutes")
    wall_str = f"{round(float(wall_min) * 60, 1)}s ({wall_min}min)" if isinstance(wall_min, (int, float)) else "—"
    api_str = f"{round(float(usage.get('seconds') or 0), 1)}s"
    print(f"  硬检 {r.get('hard')}   分数 {r.get('score')}   评审分 {r.get('fidelity')}   门槛 {'过' if r.get('gate_ok') else '未过'}")
    print(f"  耗时：端到端墙钟 {wall_str} ｜ API累计 {api_str}（调用 {usage.get('calls')} 次，费用 ¥{usage.get('cost_cny')}）")
    kinds = "、".join(f"{k} ¥{v}" for k, v in by_kind.items()) or "（无调用记录）"
    print(f"  模型构成：{kinds}")
    lvl_p = run_dir / "design" / "level.compiled.json"
    if lvl_p.is_file():
        try:
            lvl_d = json.loads(lvl_p.read_text(encoding="utf-8"))
            cp = lvl_d.get("component_plan") or {}
            if cp.get("selected_components"):
                print(f"  选用构件（{cp.get('primary_category')}）：{', '.join(cp.get('selected_components') or [])}")
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            cp = {}
    target_rep = _delivered_report_path(run_dir)
    if target_rep is not None and target_rep.is_file():
        try:
            rep_d = json.loads(target_rep.read_text(encoding="utf-8"))
            rev_d = rep_d.get("review") or {}
            dims = rev_d.get("dimension_scores") or {}
            if dims:
                d_str = " | ".join(f"{k}={v}" for k, v in dims.items())
                print(f"  五维判别：{d_str}")
            if rev_d.get("primary_bottleneck") or rev_d.get("actionable_fix"):
                print(f"  精准归因：bottleneck={rev_d.get('primary_bottleneck')} ｜ fix={rev_d.get('actionable_fix')}")
        except (OSError, json.JSONDecodeError, ValueError, TypeError):
            rev_d = {}
    if not code_used and (usage.get("calls") or 0) > 0:
        print("  ⚠ 账单里没有代码模型 → 代码是理解模型代写的，或本次走的是内建 kit / 模板规则")
    # 真浏览器没跑必须点名；但若对应轮次的 browser.json 已记录 status=ok，则纠正历史遗留的误标 skipped
    if target_rep is not None and (target_rep.parent / "browser.json").is_file():
        try:
            bj = json.loads((target_rep.parent / "browser.json").read_text(encoding="utf-8"))
            if bj.get("status") == "ok":
                browser = {"status": "ok", "win_all": bj.get("win_all"), "seconds": bj.get("seconds")}
        except (OSError, json.JSONDecodeError):
            pass
    if browser and browser.get("status") != "ok":
        print(f"  ⚠ 未做真浏览器三视口交互（{browser.get('status')}）：{browser.get('reason')}")
        print("    硬检里 browser.* 的失败是环境缺失，不是产物缺陷；换装了 playwright 的机器重跑才有效")
    print(f"  生成代码/蓝图：{out['artifacts']['generated_js'] or '（没有 game.generated.js 或模板改造文件）'}")
    if out["defects"]:
        print(f"  缺陷 {n_defects_txt} 条：")
        for d in out["defects"][:10]:
            print(f"    - {d}")
    elif unreviewed_clean:
        print("  缺陷 0 条（硬检与浏览器全部通过；因未跑 VLM 视觉评审，fidelity=None 未计入达标门禁）")
    elif status != "succeeded":
        print(f"  缺陷 {n_defects_txt} 条（明细没落进验证报告）")
    print(f"  产物：{out['artifacts']['playable_html'] or '（无 playable.html）'}")
    rep_html = deliver_dir / "report.html"
    if rep_html.is_file():
        print(f"  详细报告：{rep_html}")
    cos_info = r.get("cos") if isinstance(r.get("cos"), dict) else {}
    if not cos_info and (deliver_dir / "cos_urls.json").is_file():
        try:
            cd = json.loads((deliver_dir / "cos_urls.json").read_text(encoding="utf-8"))
            cos_info = {
                "playable_html": cd.get("playable_html_cos"),
                "report_html": cd.get("report_html_cos"),
                "files_uploaded": cd.get("files_uploaded"),
            }
        except (OSError, json.JSONDecodeError):
            cos_info = {}
    # 兜底保障：若运行已有 playable.html 但尚未生成 cos_urls.json 或未刷新 COS登记.html，在读取报告时自动补齐上传与登记
    if (deliver_dir / "playable.html").is_file():
        try:
            import sys as _sys

            eng_dir = Path(__file__).resolve().parent.parent / "engine"
            if not eng_dir.is_dir():
                eng_dir = Path(__file__).resolve().parent.parent
            if (eng_dir / "core" / "cos_uploader.py").is_file():
                if str(eng_dir) not in _sys.path:
                    _sys.path.insert(0, str(eng_dir))
                from core.cos_uploader import register_cos_run, upload_run_to_cos

                if not cos_info.get("playable_html"):
                    up_res = upload_run_to_cos(run_dir)
                    if up_res.get("status") == "ok":
                        cos_info = {
                            "playable_html": up_res.get("playable_html_cos"),
                            "report_html": up_res.get("report_html_cos"),
                            "files_uploaded": up_res.get("files_uploaded"),
                        }
                else:
                    register_cos_run(run_dir)
        except Exception:  # noqa: BLE001, S110
            pass
    if cos_info.get("playable_html") or cos_info.get("report_html"):
        print(f"  COS 互动广告：{cos_info.get('playable_html') or '—'}")
        print(f"  COS 报告：{cos_info.get('report_html') or '—'}（共上传 {cos_info.get('files_uploaded') or 0} 个文件）")
    reg_md = run_dir.parent.parent / "COS登记.md"
    reg_html = run_dir.parent.parent / "COS登记.html"
    if reg_md.is_file():
        print(f"  COS 登记：{reg_md}")
    if reg_html.is_file():
        dash = (os.environ.get("ADCREATIVEBUDDY_DASHBOARD_URL") or "").strip()
        tail = f" ｜ 实时服务 {dash}" if dash else ""
        print(f"  COS 看板：{reg_html}{tail}")
    print(f"  交付目录：{out['artifacts']['deliver_dir']}")
    return 0 if status == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())

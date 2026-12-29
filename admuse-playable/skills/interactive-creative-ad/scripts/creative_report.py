#!/usr/bin/env python3
"""玩法报告：给「看不懂玩法的人」看的交付物。

    python3 scripts/creative_report.py <run-id>            # 打印
    python3 scripts/creative_report.py <run-id> --out f.md # 落盘

内容：商品 → 创意（走了哪条路线、为什么）→ 玩法（每步干什么、怎么赢）
      → 素材 → 成本 → 质检与缺陷（人话）→ 合规标注 → 产物路径。

与 deliver/report.html 的分工：那份是工程师的技术报告，这份是给决策者/需求方看的。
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

BEAT_TEXT = {
    "reveal": "点一下翻开——揭价格 / 揭卖点 / 揭奖品",
    "choose": "三选一——点中画面里出现的那款，点错可重试",
    "drag": "把商品拖到落点——经典的「放进购物袋 / 摆上架」动作",
}


def _j(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _resolve(target: str) -> Path:
    p = Path(target).expanduser()
    if p.is_absolute() and (p / "deliver" / "result.json").is_file():
        return p
    work = (
        os.environ.get("ADCREATIVEBUDDY_FORGE_WORKDIR")
        or os.environ.get("FORGE_WORKDIR")
        or os.environ.get("ADCREATIVEBUDDY_SESSION_WORKSPACE")
        or ""
    )
    for base in (Path(work) if work else None, Path.cwd(), ROOT):
        if not base:
            continue
        cand = base / "runs" / target
        if (cand / "deliver" / "result.json").is_file():
            return cand
    if (p / "deliver" / "result.json").is_file():
        return p
    for f in p.glob("*/deliver/result.json"):
        return f.parent.parent
    return ROOT / "runs" / target if not p.is_absolute() else p


def _fmt(value) -> str:
    """win/lose 可能是 {"description":..} / [{..}]，报告里要一行人话，不是半个 JSON。"""
    if isinstance(value, dict):
        for key in ("description", "text", "condition", "name"):
            if value.get(key):
                return str(value[key])[:200]
        return str(value)[:200]
    if isinstance(value, list):
        return "；".join(_fmt(v) for v in value if v)[:200]
    return str(value) if value else ""


def _delivered_verify(run: Path, result: dict, route: dict) -> dict:
    """读取最终交付那一轮对应的 verify/vN/report.json。"""
    dv = result.get("delivered_version")
    if dv and (run / "verify" / str(dv) / "report.json").is_file():
        return _j(run / "verify" / str(dv) / "report.json")
    br = (result.get("repair") or {}).get("best_round")
    if not isinstance(br, int):
        br = route.get("delivered_round")
    if isinstance(br, int) and (run / "verify" / f"v{br + 1}" / "report.json").is_file():
        return _j(run / "verify" / f"v{br + 1}" / "report.json")
    cands = sorted(run.glob("verify/v*/report.json"),
                   key=lambda p: int(p.parent.name[1:]) if p.parent.name[1:].isdigit() else 0)
    return _j(cands[-1]) if cands else {}


def main() -> int:
    ap = argparse.ArgumentParser(description="玩法报告")
    ap.add_argument("target", help="run id 或 run 目录")
    ap.add_argument("--out", default="", help="写入文件（Markdown）；不给就打印")
    args = ap.parse_args()

    run = _resolve(args.target)
    if not run.is_dir():
        print(f"找不到 run 目录：{run}", file=sys.stderr)
        return 2

    result = _j(run / "deliver" / "result.json")
    route = _j(run / "content" / "route.json")
    gamespec = _j(run / "understand" / "gamespec.json")
    design = _j(run / "design" / "design.json")
    built = _j(run / "build" / "level.built.json")
    manifest = _j(run / "assets" / "manifest.json")
    inputs = _j(run / "intake" / "inputs.json")
    verify = _delivered_verify(run, result, route)

    product = (inputs.get("product") or {}) if isinstance(inputs, dict) else {}
    usage = result.get("usage") or {}
    budget = result.get("budget") or {}
    kinds = usage.get("by_kind_cny") or {}
    stages = usage.get("by_stage_cny") or {}
    level = (built.get("level") or {}) if isinstance(built, dict) else {}
    beats = (design.get("route") or {}).get("beats") or route.get("beats") or []
    if not beats:
        # 从关卡元素反推节拍
        roles = set()
        for s in (built.get("screens") or []):
            for e in (s.get("elements") or []):
                r = str(e.get("id") or "")
                for b in BEAT_TEXT:
                    if r.startswith(b):
                        roles.add(b)
        beats = sorted(roles, key=lambda b: ["reveal", "choose", "drag"].index(b))
    assets = manifest.get("items") or []
    # 缺陷只取最终交付版本（verify）的真实缺陷，并统计它在所有轮次里出现过几次；
    # 已回滚丢弃的尝试轮次不混进最终交付缺陷清单。
    rounds: dict[str, int] = {}
    for rep in sorted(run.glob("verify/v*/report.json")):
        d = _j(rep)
        for item in (d.get("defects") or []):
            if not isinstance(item, dict):
                item = {"id": str(item), "title": str(item)}
            did = str(item.get("id") or item.get("title") or "?")
            rounds[did] = rounds.get(did, 0) + 1
    uniq = []
    for item in (verify.get("defects") or []):
        if not isinstance(item, dict):
            item = {"id": str(item), "title": str(item)}
        did = str(item.get("id") or item.get("title") or "?")
        copy_item = dict(item, id=did)
        if rounds.get(did, 0) > 1:
            copy_item["rounds"] = rounds[did]
        uniq.append(copy_item)

    DEFECT_TEXT = {
        "build.store_injected": "商店跳转：用户主动不要 CTA，产物里没注入落地页（预期内，不算质量问题）",
        "assets.visibility": "素材可见度：素材在画面里占的比例太小，商品存在感弱",
        "review.fidelity": "还原度：视觉评审认为成品和素材长得不像",
        "level.playable": "关卡交互体验：求解器没验证出通关路径",
        "harness.win_path": "通关路径：自动互动广告没跑通，这条广告可能玩不到胜利画面",
    }

    lines: list[str] = []
    w = lines.append
    w(f"# 玩法报告：{product.get('name') or run.name}")
    w("")
    w(f"Run：`{run.name}`　档位：{result.get('tier')}　状态：**{result.get('status')}**")
    w("")

    w("## 一、商品")
    w(f"- 名称：{product.get('name') or '（未给）'}（{product.get('category') or '品类未知'}）")
    for sp in product.get("selling_points") or []:
        w(f"- 卖点：{sp}")
    if product.get("title"):
        w(f"- 主打：{product.get('title')}")
    w("")

    w("## 二、创意：这条广告是怎么想出来的")
    # 若经过 J8 回滚，优先以实际交付产物 built["strategy"] 为准，避免旧 run 的 route.json 停留在回滚前路线
    strategy = (built.get("strategy") if isinstance(built, dict) and built.get("strategy") else None) or route.get("strategy") or "?"
    why = {
        "skin": "命中了模板库里的现成玩法骨架，把商品填进去（最省、最稳的做法）",
        "synth": "模板库没命中，让代码模型现写了一个贴合商品的新玩法",
        "interactive": "素材直接编排成 1–3 步互动广告",
        "arcade": "识别出了已注册的玩法类型，直接参数化复刻并生成定制代码",
    }
    w(f"- 路线：**{strategy}** —— {why.get(strategy, route.get('reason'))}")
    prev_decs = route.get("previous_decisions") or []
    matching_prev = next((p for p in prev_decs if isinstance(p, dict) and p.get("strategy") == strategy), None)
    reason_txt = (matching_prev.get("reason") if matching_prev and route.get("strategy") != strategy else None) or route.get("reason")
    if reason_txt:
        w(f"- 依据：{reason_txt}")
    if route.get("delivered_round") is not None and route.get("rolled_back_from") is not None:
        w(f"- 交付轮次：Round {route.get('delivered_round')}（Round {route.get('rolled_back_from')} 分数未提升，已回滚）")
    anchor = (design.get("route") or {}).get("gameplay_anchor") or route.get("gameplay_anchor")
    if anchor:
        w(f"- 玩法锚点：{anchor.get('ref')} → {anchor.get('mechanic')}（来源：{anchor.get('source')}）")
    w("")

    # 决策链：每一步谁说了什么、否掉了什么（route.json 的 decision_trace，P4）。
    # 以前报告只有最终路线，「为什么不是 synth / 为什么没用那个模板」只能翻日志猜。
    tr = route.get("decision_trace") or []
    if tr:
        w("### 决策链（每一步谁说了什么）")
        w("")
        w("| 步骤 | 谁 | 结论 | 理由 |")
        w("|---|---|---|---|")
        _BY = {"rule": "规则路由", "model": "模型（一次调用：路线+玩法）", "advisor": "模板顾问",
               "gate": "顾问闸门", "user": "用户指定", "route": "路线自检降级"}
        _STEP = {"rule_baseline": "① 规则参考建议", "explicit": "① 用户显式指定",
                 "joint_decision": "② 合并决策", "advisor": "②a 模板顾问",
                 "model_decide": "②b 路线模型", "advice_gate": "③ 顾问闸门",
                 "degrade": "④ 降级", "final": "⑤ 最终"}
        for t in tr:
            who = _BY.get(str(t.get("by") or ""), t.get("by") or "")
            what = t.get("to") or t.get("verdict") or ""
            if t.get("from"):
                what = f"{t.get('from')} → {t.get('to')}"
            reason = str(t.get("reason") or "").replace("\n", " ")[:110]
            extra = ""
            if t.get("rejected_options"):
                extra = "；否掉：" + "、".join(
                    f"{r_.get('option')}（{str(r_.get('why') or '')[:40]}）"
                    for r_ in t["rejected_options"] if isinstance(r_, dict))
            if t.get("matched_gameplay"):
                extra += f"；命中注册玩法 {t['matched_gameplay']}"
            w(f"| {_STEP.get(t.get('step'), t.get('step'))} | {who} | {what} | {reason}{extra} |")
        w("")

    w("## 三、玩法：用户进来会做什么")
    contract = built.get("play_contract") if isinstance(built.get("play_contract"), dict) else {}
    if contract.get("mechanic"):
        w(f"1. **{contract.get('mechanic')}**（动词 {contract.get('verb') or '-'}，目标 {contract.get('target_score') or level.get('target_score') or '-'} 次）")
        if contract.get("win"):
            w(f"- 契约赢法：{contract.get('win')}")
    elif beats:
        for i, b in enumerate(beats, 1):
            w(f"{i}. **{BEAT_TEXT.get(b, b)}**")
    else:
        play_sc = next((s for s in (built.get("screens") or []) if s.get("kind") == "play"), {})
        p_els = play_sc.get("elements") or []
        gp_name = str(built.get("gameplay") or built.get("gameplay_type") or "")
        if any(e.get("reveal") for e in p_els):
            w(f"1. **点击/涂抹揭晓（{gp_name}）**：画面上有 {len(p_els)} 块带遮罩的区域，逐个点击揭开露出底下的水润/商品效果（目标 {level.get('target_score') or len(p_els)} 次）")
        elif any(e.get("role") == "flick" for e in p_els):
            w(f"1. **瞄准蓄力击打（{gp_name}）**：按住主件拖出方向与力度，松手击打进目标区（目标 {level.get('target_score')} 次）")
        elif any(e.get("role") == "draggable" for e in p_els):
            w(f"1. **拖拽归位（{gp_name}）**：把可拖拽商品元素拖入目标槽位（目标 {level.get('target_score')} 次）")
        elif any(e.get("role") == "tappable" for e in p_els):
            w(f"1. **点选互动（{gp_name}）**：点击画面上的互动元素完成目标（目标 {level.get('target_score')} 次）")
        else:
            w("（关卡里没有识别出节拍元素，玩法以实际产物为准）")
    w("")
    _fallback_win = ("完成 " + str(level.get("target_score")) + " 步目标操作") if level.get("target_score") else "—"
    w("- 怎么赢：" + (_fmt(gamespec.get("win")) or _fallback_win))
    w("- 怎么输：" + (_fmt(gamespec.get("lose")) or "限时耗尽"))
    if level.get("time_limit_s"):
        w(f"- 时限：{level.get('time_limit_s')} 秒")
    w("")

    w("## 四、素材")
    if assets:
        for a in assets:
            vis = a.get("visibility")
            warn = "（可见度不达标）" if isinstance(vis, (int, float)) and vis < 0.15 else ""
            why = "；".join(str(x) for x in (a.get("issues") or []) if str(x).strip())
            w(f"- `{a.get('key')}` 来源 {a.get('source')}　文件 {a.get('file') or '-'}　可见度 {vis}{warn}"
              + (f"　{why}" if why else ""))
    generated = [a for a in assets if a.get("source") == "generate" and str(a.get("key") or "").startswith("product")]
    if generated:
        w("- ⚠ 本次英雄位用了生成图，画面中的商品不是你提供的那张原图")
    else:
        w("- （素材清单为空）")
    w("")

    w("## 五、成本")
    w(f"- 总费用：¥{usage.get('cost_cny', 0)}（调用 {usage.get('calls')} 次，耗时 {round(usage.get('seconds') or 0)}s）")
    for k, v in kinds.items():
        w(f"- 按模型：{k} ¥{v}")
    for k, v in stages.items():
        w(f"- 按阶段：{k} ¥{v}")
    w(f"- 预算剩余：¥{round((budget.get('remaining') or {}).get('cost_cny', 0), 2)}")
    if "code" not in kinds:
        w("- ⚠ **账单里没有代码模型**：玩法代码不是模型写的，是兜底逻辑生成的")
    if stages:
        top = max(stages.items(), key=lambda kv: float(kv[1] or 0))
        w(f"- 本次最贵的阶段是 {top[0]}（¥{top[1]}）。要降本可改用档位 fast，或少送几张素材")
    w("")

    w("## 六、质检")
    w(f"- 硬检：{verify.get('hard_passed')}/{verify.get('hard_total')}　分数：{result.get('score')}　还原度评审：{verify.get('fidelity')}")
    # 真浏览器到底跑没跑：优先看当前 verify 轮次目录下的 browser.json 实测状态
    br = result.get("browser") or verify.get("browser") or {}
    ver_name = str(verify.get("version") or "v1")
    bj_path = run / "verify" / ver_name / "browser.json"
    if bj_path.is_file():
        bj = _j(bj_path)
        if bj.get("status") == "ok":
            br = {"status": "ok", "win_all": bj.get("win_all"), "seconds": bj.get("seconds")}
    if br and br.get("status") != "ok":
        w(f"- ⚠ **未做真浏览器三视口交互**（{br.get('status')}）：{br.get('reason')}")
        w("  - 因此硬检里的 `browser.*` 项是环境缺失，不是产物缺陷；换装了 playwright/chromium 的机器重跑才有效")
    if uniq:
        w("")
        w("缺陷（人话）：")
        for d in uniq:
            if isinstance(d, dict):
                key = str(d.get("id") or d.get("check") or "")
                known = DEFECT_TEXT.get(key)
                title = known or (d.get("title") or key)
                line = f"- 【{d.get('severity') or '中'}】{title}"
                detail = str(d.get("detail") or "").strip()
                if detail:
                    line += f"：{detail[:220]}"
                if d.get("suggested_action"):
                    line += f"（建议：{d['suggested_action']}）"
                if int(d.get("rounds") or 0) > 1:
                    line += f"（修了 {d['rounds']} 轮仍在）"
                w(line)
            else:
                w(f"- {DEFECT_TEXT.get(d, d)}")
    w("")

    w("## 七、合规标注")
    store = _j(run / "intake" / "store.json")
    and_url = str(store.get("android") or "").strip()
    ios_url = str(store.get("ios") or "").strip()
    if and_url and ios_url:
        w("- 商店跳转：Android 已配置 / iOS 已配置")
    elif and_url:
        w("- 商店跳转：Android 已配置 / iOS 未配置（主动放弃 iOS 商店跳转；点击统一走 Android 链接）")
    elif ios_url:
        w("- 商店跳转：iOS 已配置 / Android 未配置（主动放弃 Android 商店跳转；点击统一走 iOS 链接）")
    else:
        w("- 未提供落地页 → **主动放弃商店跳转**（结束按钮仍显示文案，点击不会打开商店）")
    if any(a.get("source") == "generate" and str(a.get("key") or "").startswith("product") for a in assets):
        w("- 画面商品来自生成，不是用户上传的原图，投放前需人工确认")
    traits = gamespec.get("extrapolated_traits") if isinstance(gamespec.get("extrapolated_traits"), dict) else {}
    if traits:
        w("- 卖点里有模型外推的使用场景，需人工确认后再投放")
    w("")

    playable = run / "deliver" / "playable.html"
    if not playable.is_file():
        playable = run / "build" / "playable.html"
    code_art = next(
        (p for p in (
            run / "build" / "game.generated.js",
            run / "build" / "template_skeleton_adapt.json",
            run / "build" / "template_scaffold_blueprint.txt",
        ) if p.is_file()),
        None,
    )
    w("## 八、产物")
    w(f"- 互动广告：`{playable}`")
    w(f"- 交付目录：`{run / 'deliver'}`")
    w(f"- 玩法代码/蓝图：`{code_art or (run / 'build' / 'game.generated.js')}`")
    cos_info = result.get("cos") if isinstance(result.get("cos"), dict) else {}
    if not cos_info and (run / "deliver" / "cos_urls.json").is_file():
        cd = _j(run / "deliver" / "cos_urls.json")
        cos_info = {
            "playable_html": cd.get("playable_html_cos"),
            "report_html": cd.get("report_html_cos"),
            "files_uploaded": cd.get("files_uploaded"),
        }
    if cos_info.get("playable_html") or cos_info.get("report_html"):
        w(f"- 腾讯云 COS 互动广告：{cos_info.get('playable_html') or '—'}")
        w(f"- 腾讯云 COS 报告：{cos_info.get('report_html') or '—'}（已上传 {cos_info.get('files_uploaded') or 0} 个文件）")
    reg_md = run.parent.parent / "COS登记.md"
    if reg_md.is_file():
        w(f"- COS 登记台账：`{reg_md}`")

    text = "\n".join(lines) + "\n"
    if args.out:
        out_p = Path(args.out)
        # 目录不存在时先建：以前直接 write_text 会抛 FileNotFoundError（2026-10-28 实测）
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(text, encoding="utf-8")
        print(f"已写入 {args.out}")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

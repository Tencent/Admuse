"""apo-kit 命令行（ASC 编辑距离自适应步幅控制、MR-SAR 多脊因果归因、Prune 高密度指令压缩）。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import Config, ConfigError, find_config

PROMPT_NAMES = (
    "reviewer_system",
    "cluster_system",
    "optimizer_system",
    "keep_judge",
    "verifier_system",
    "chooser_system",
    "causal_attribution_plan",
    "causal_attribution_conclude",
    "prune_system",
    "prune_refine",
)


def _cfg(args: argparse.Namespace) -> Config:
    return Config(find_config(args.config))


def _print(obj: object) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _cases(text: str | None) -> list[str] | None:
    return [c.strip() for c in text.split(",") if c.strip()] if text else None


def cmd_init(args: argparse.Namespace) -> int:
    from .scaffold import init_project

    path = init_project(Path(args.dir), template=args.template, force=args.force)
    print(f"已创建 {path.name}。下一步：cd {path.name} && cp .env.example .env && apo-kit check")
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .plugins import PluginError, load_callable
    from .scope_controller import scope_config, scope_enabled
    from .system_prompts import system_prompt

    cfg = _cfg(args)
    problems = cfg.check()
    for section, key in (("runner", "target"), ("trajectory", "python")):
        spec = cfg.section(section).get(key)
        if spec and (section != "runner" or cfg.section("runner").get("type") == "python"):
            try:
                load_callable(str(spec), cfg.root)
            except PluginError as exc:
                problems.append(str(exc))
    for name, ev in cfg.section("evaluators").items():
        if isinstance(ev, dict) and ev.get("type") == "python":
            try:
                load_callable(str(ev["target"]), cfg.root)
            except PluginError as exc:
                problems.append(f"evaluator {name}: {exc}")
    try:
        from .experience import load_schema

        schema = load_schema(cfg)
        print(f"经验接口：{cfg.rel(schema.path)}（逐尺：{', '.join(schema.metric_ids())}）")
    except ConfigError as exc:
        problems.append(str(exc))
    for name in PROMPT_NAMES:
        try:
            system_prompt(cfg, name, delivery="")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{name} 拼装失败：{exc}")
    try:
        from .gate import judge_spec, plugin_judge_path
        from .llm import settings_for

        llm_sections = ["cluster", "review"]
        if str(cfg.section("optimizer").get("backend") or "llm") == "llm":
            llm_sections.append("optimizer")
        if judge_spec(cfg) is not None and plugin_judge_path(cfg) is None:
            llm_sections.append("gate")
        for sec in dict.fromkeys(llm_sections):
            st = settings_for(cfg, sec)
            if st.backend != "mock" and (not st.base_url or not st.model):
                problems.append(
                    f"llm 配置缺失（{sec}）：base_url/model 为空。"
                    "请在项目根 .env 设置 APO_LLM_BASE_URL / APO_LLM_API_KEY / APO_LLM_MODEL，"
                    "或设 APO_LLM_BACKEND=mock 做离线试跑"
                )
    except Exception as exc:  # noqa: BLE001
        problems.append(f"llm 配置检查失败：{exc}")
    print(f"项目：{cfg.name}（{cfg.rel(cfg.root)}）")
    print(f"workspace：{cfg.rel(cfg.workspace)}\nstate：{cfg.rel(cfg.state_dir)}\nprompt 版本目录：{cfg.rel(cfg.versions_dir)}")
    print("指标：" + "，".join(f"{m.id}[{m.role}/{m.review}]" for m in cfg.metrics))
    if scope_enabled(cfg):
        scfg = scope_config(cfg)
        print(
            f"ASC 自适应步幅控制：开启（mode={scfg['mode']}, lr_init={scfg['lr_init']:.0%}, "
            f"lr_min={scfg['lr_min']:.0%}, lr_max={scfg['lr_max']:.0%}, escape_stall={scfg['lr_escape_stall']}）"
        )
    for split in cfg.splits:
        try:
            n = len(cfg.split_ids(split))
            print(f"split {split}：{n} 个 case")
            if n == 0:
                problems.append(f"split `{split}` 是空的：在 {cfg.splits[split]} 里填 case_id")
        except ConfigError as exc:
            problems.append(str(exc))
    if problems:
        print("\n问题：")
        for p in dict.fromkeys(problems):
            print(f"- {p}")
        return 1
    print("\n检查通过。")
    return 0


def cmd_show_prompts(args: argparse.Namespace) -> int:
    from .packet import delivery_text
    from .system_prompts import system_prompt

    cfg = _cfg(args)
    names = [args.name] if args.name else list(PROMPT_NAMES)
    backend = str(cfg.section("optimizer").get("backend") or "llm")
    for name in names:
        print(f"\n===== {name} =====\n")
        print(system_prompt(cfg, name, delivery=delivery_text(cfg, backend)))
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from .metrics import evaluate_run
    from .runner import RunContext, run_pipeline

    cfg = _cfg(args)
    run_id = args.run_id or f"{args.version}__{args.split}__manual"
    ctx = RunContext(cfg, run_id, args.version, args.split, cfg.split_ids(args.split))
    run_pipeline(cfg, ctx, force=args.force)
    summary = evaluate_run(cfg, ctx)
    _print({"run_id": run_id, "rates": summary["rates"]})
    return 0


def cmd_import_run(args: argparse.Namespace) -> int:
    from .metrics import evaluate_run
    from .runner import RunContext

    cfg = _cfg(args)
    ids = cfg.split_ids(args.split) if args.split in cfg.splits else []
    ctx = RunContext(cfg, args.run_id, args.version, args.split, ids, run_dir_override=args.run_dir)
    ctx.save_meta()
    summary = evaluate_run(cfg, ctx)
    if args.record_as:
        from .lineage import Lineage

        lin = Lineage(cfg)
        if args.version == cfg.baseline_version:
            lin.ensure(args.version, parent=None, status="baseline")
        else:
            lin.ensure(args.version, parent=args.parent, status="imported")
        lin.record_run(args.version, args.record_as, args.run_id, summary["rates"])
    _print({"run_id": args.run_id, "run_dir": cfg.rel(ctx.run_dir), "rates": summary["rates"]})
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    from .metrics import evaluate_run
    from .runner import RunContext

    cfg = _cfg(args)
    summary = evaluate_run(cfg, RunContext.load(cfg, args.run))
    _print(summary["rates"])
    return 0


def cmd_collect(args: argparse.Namespace) -> int:
    from .metrics import load_fail_set
    from .runner import RunContext
    from .trajectory import collect_trajectories

    cfg = _cfg(args)
    ctx = RunContext.load(cfg, args.run)
    ids = _cases(args.cases) or list(load_fail_set(ctx))
    _print(collect_trajectories(cfg, ctx, ids))
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    from .review import review_run
    from .runner import RunContext

    cfg = _cfg(args)
    _print(review_run(cfg, RunContext.load(cfg, args.run), _cases(args.cases), force=args.force))
    return 0


def cmd_catalog(args: argparse.Namespace) -> int:
    from .catalog import build_catalog
    from .runner import RunContext

    cfg = _cfg(args)
    _print(build_catalog(cfg, RunContext.load(cfg, args.run)))
    return 0


def cmd_cluster(args: argparse.Namespace) -> int:
    from .cluster import cluster_run
    from .runner import RunContext

    cfg = _cfg(args)
    _print(cluster_run(cfg, RunContext.load(cfg, args.run)))
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    from .loop import analyze

    cfg = _cfg(args)
    _print(analyze(cfg, args.run, force=args.force))
    return 0


def cmd_packet(args: argparse.Namespace) -> int:
    from .lineage import Lineage
    from .packet import build_packet
    from .runner import RunContext

    cfg = _cfg(args)
    lin = Lineage(cfg)
    info = build_packet(cfg, lin, RunContext.load(cfg, args.run), round_no=lin.round + 1, parent=args.parent or lin.champion)
    _print({"path": info["path"], **info["meta"]})
    return 0


def cmd_optimize(args: argparse.Namespace) -> int:
    from .lineage import Lineage
    from .optimizer import run_optimizer
    from .runner import RunContext

    cfg = _cfg(args)
    lin = Lineage(cfg)
    version, cand = run_optimizer(cfg, lin, RunContext.load(cfg, args.run), round_no=lin.round + 1, parent=args.parent or lin.champion)
    _print({"version": version, "candidate": cand})
    return 0


def _apply_skip_pilot(args: argparse.Namespace) -> None:
    import os

    if getattr(args, "skip_pilot", False):
        os.environ["APO_SKIP_PILOT"] = "1"


def cmd_step(args: argparse.Namespace) -> int:
    from .loop import Loop

    _apply_skip_pilot(args)
    Loop(_cfg(args)).step()
    return 0


def cmd_loop(args: argparse.Namespace) -> int:
    from .loop import Loop

    _apply_skip_pilot(args)
    Loop(_cfg(args), local_only=args.local).run(max_rounds=args.rounds)
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    from .experience import lessons_path
    from .loop import Loop
    from .packet import lineage_table
    from .scope_controller import scope_enabled

    cfg = _cfg(args)
    loop = Loop(cfg)
    st = loop.state
    print(f"最近 KEEP：`{loop.lineage.champion}`  已判决：{loop.lineage.round} 刀")
    print(f"loop 阶段：{st.get('phase')}  候选：{st.get('candidate')}  待沉淀：{st.get('record_version')}")
    print(f"本刀 parent：{st.get('parent')}（{st.get('parent_reason') or '—'}）  组包 run：{st.get('fail_signal_run')}")

    if scope_enabled(cfg):
        sc = st.get("scope_control") or {}
        lr = sc.get("edit_lr") or {}
        print(
            f"ASC 状态：stall={sc.get('stall', 0)}  budget_frac={lr.get('budget_frac')}  "
            f"direction={lr.get('direction')}  last_churn={sc.get('last_churn_ratio')}  "
            f"已记录 {len(sc.get('history') or [])} 刀"
        )
        for h in (sc.get("history") or [])[-8:]:
            print(
                f"  r{h.get('round')} `{h.get('version')}` {h.get('decision')} "
                f"budget={h.get('budget_before')}->{h.get('budget_after')} ({h.get('transition')}) "
                f"fix/break={h.get('fixed')}/{h.get('broken')} net_pp={h.get('net_pp')}"
            )
    if st.get("last_error") and not st["last_error"].get("recovered"):
        print(f"最近出错：{st['last_error'].get('phase')} {st['last_error'].get('error', '')[:200]}")
    print(f"小样本闸口：{'开' if loop.uses_pilot() else '关'}  历史经验：{cfg.rel(lessons_path(cfg))}\n")
    print(lineage_table(cfg, loop.lineage))
    return 0


def cmd_record(args: argparse.Namespace) -> int:
    from .lineage import Lineage
    from .verifier import verify_lesson

    cfg = _cfg(args)
    _print(verify_lesson(cfg, Lineage(cfg), args.version))
    return 0


def cmd_choose(args: argparse.Namespace) -> int:
    from .chooser import analysis_run_for, choose_parent, parent_pool
    from .lineage import Lineage

    cfg = _cfg(args)
    lin = Lineage(cfg)
    pick = choose_parent(cfg, lin, round_no=lin.round + 1)
    _print({**pick, "pool": parent_pool(cfg, lin), "analysis_run": analysis_run_for(cfg, lin, pick["parent"])})
    return 0


def cmd_ridge_attr(args: argparse.Namespace) -> int:
    from .lineage import Lineage
    from .multi_ridge import build_multi_ridge_attribution_report, run_agent_driven_factor_analysis

    cfg = _cfg(args)
    lin = Lineage(cfg)
    if getattr(args, "run_factor_analysis", False):
        state_path = cfg.workspace / "loop_state.json"
        st = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
        res = run_agent_driven_factor_analysis(
            cfg,
            lin,
            st,
            execute_missing_evals=not getattr(args, "no_eval", False),
        )
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(st, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _print(res)
        return 0
    chain = [v.strip() for v in args.chain.split(",") if v.strip()] if getattr(args, "chain", None) else None
    report = build_multi_ridge_attribution_report(cfg, lin, ridge_chain=chain)
    _print({
        "triggered": report["stall_detection"]["triggered"],
        "consecutive_reverts": report["stall_detection"]["consecutive_reverts"],
        "distinct_parents_in_stall": report["stall_detection"]["distinct_parents_in_stall"],
        "pareto_ridges": report["stall_detection"]["pareto_ridges"],
        "ridge_chain": report["ridge_chain"],
        "report_json": cfg.rel(cfg.state_dir / "multi_ridge_attribution.json"),
        "report_md": cfg.rel(cfg.state_dir / "multi_ridge_attribution.md"),
    })
    return 0


def cmd_prune(args: argparse.Namespace) -> int:
    from .lineage import Lineage
    from .prune import run_agent_driven_compression, run_prune

    cfg = _cfg(args)
    lineage = Lineage(cfg)
    state_path = cfg.workspace / "loop_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    record_to_state = not getattr(args, "no_record", False)
    if getattr(args, "run_compression", False):
        res = run_agent_driven_compression(
            cfg,
            lineage,
            state,
            parent=args.version,
            base_slug=getattr(args, "slug", None),
            max_iterations=int(getattr(args, "max_iters", None) or 8),
            execute_missing_evals=not getattr(args, "no_eval", False),
            record_to_state=record_to_state,
        )
        if record_to_state:
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _print(res)
        return 0
    res = run_prune(
        cfg,
        lineage,
        parent=args.version,
        state=state,
        dest_version=args.dest,
        overwrite=args.force,
        register_in_lineage=record_to_state,
    )
    _print(res)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="apo-kit", description="通用 prompt 自动优化（方向三：信赖域步长控制与停滞触发）")
    p.add_argument("--config", help="apo.yaml 路径（默认 APO_CONFIG 或当前目录向上查找）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init", help="新建项目骨架")
    s.add_argument("dir")
    s.add_argument("--template", default="blank", help="blank | toy_slogan")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_init)

    sub.add_parser("check", help="静态检查配置、路径、插件、system prompt 拼装").set_defaults(func=cmd_check)

    s = sub.add_parser("show-prompts", help="打印填好任务槽位后的 system prompt")
    s.add_argument("--name", choices=list(PROMPT_NAMES))
    s.set_defaults(func=cmd_show_prompts)

    s = sub.add_parser("eval", help="跑一次管线 + 全部指标")
    s.add_argument("--version", required=True)
    s.add_argument("--split", required=True)
    s.add_argument("--run-id")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_eval)

    s = sub.add_parser("import-run", help="接入已经跑完的管线输出（不重跑），算指标")
    s.add_argument("--run-id", required=True)
    s.add_argument("--version", required=True)
    s.add_argument("--split", required=True)
    s.add_argument("--run-dir", help="管线输出目录；不填按 runner.output_dir 推")
    s.add_argument("--record-as", choices=["pilot", "full"], help="同时记进谱系（例如把已有 baseline 记成 full）")
    s.add_argument("--parent", help="非 baseline 版本写入谱系时的 parent（默认空）")
    s.set_defaults(func=cmd_import_run)

    for name, func, helptext in (
        ("metrics", cmd_metrics, "重算某 run 的指标与失败集"),
        ("catalog", cmd_catalog, "生成失败清单"),
        ("cluster", cmd_cluster, "机制聚类"),
    ):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--run", required=True)
        s.set_defaults(func=func)

    s = sub.add_parser("collect", help="收集失败样本轨迹")
    s.add_argument("--run", required=True)
    s.add_argument("--cases", help="逗号分隔；默认全部失败样本")
    s.set_defaults(func=cmd_collect)

    s = sub.add_parser("review", help="逐案审查")
    s.add_argument("--run", required=True)
    s.add_argument("--cases")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_review)

    s = sub.add_parser("analyze", help="collect + review + catalog + cluster 一条龙")
    s.add_argument("--run", required=True)
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_analyze)

    for name, func, helptext in (("packet", cmd_packet, "只组优化包"), ("optimize", cmd_optimize, "组包并调优化器出候选")):
        s = sub.add_parser(name, help=helptext)
        s.add_argument("--run", required=True, help="失败信号 run")
        s.add_argument("--parent", help="默认当前 champion")
        s.set_defaults(func=func)

    s = sub.add_parser("step", help="外循环走一步")
    s.add_argument("--skip-pilot", action="store_true", help="本轮起关闭小样本闸口，直接全量（写入 loop_state）")
    s.set_defaults(func=cmd_step)
    s = sub.add_parser("loop", help="外循环连续跑 N 轮（每轮到 KEEP/REVERT 判决为止）")
    s.add_argument("--rounds", type=int, default=1, help="跑几次判决；0 = 不限，直到 workspace/STOP")
    s.add_argument("--local", action="store_true", help="忽略 executor.remote_phases，全部在本进程执行")
    s.add_argument("--skip-pilot", action="store_true", help="关闭小样本闸口，直接全量")
    s.set_defaults(func=cmd_loop)
    sub.add_parser("status", help="谱系与循环状态（含 ASC 自适应步幅状态）").set_defaults(func=cmd_status)
    s = sub.add_parser("record", help="校验员重写某个已判决版本的历史经验节（覆盖同一节）")
    s.add_argument("--version", required=True)
    s.set_defaults(func=cmd_record)
    sub.add_parser("choose", help="试跑选基准员（只打印，不改 loop 状态）").set_defaults(func=cmd_choose)

    s = sub.add_parser("ridge-attr", help="多脊连败段级归因诊断（MR-SAR：切分多座 KEEP 的 diff hunks 与逐案得失）")
    s.add_argument("--chain", help="逗号分隔的 KEEP 版本链（默认自动取最近 3 座 KEEP）")
    s.add_argument("--run-factor-analysis", action="store_true", help="调用 Agent 完整执行多脊段级因果分析、消融汇总、单节经验沉淀与谱系写入")
    s.add_argument("--no-eval", action="store_true", help="仅汇总已有消融评测结果，不触发新管线运行")
    s.set_defaults(func=cmd_ridge_attr)

    s = sub.add_parser("prune", help="高密度系统指令压缩（apo-system-prompt-compression Skill）")
    s.add_argument("--version", help="默认当前 champion")
    s.add_argument("--dest", help="输出版本名")
    s.add_argument("--slug", help="run-compression 使用的后缀名（默认 structprune_p50_clean）")
    s.add_argument("--max-iters", type=int, default=8, help="run-compression 最大迭代轮数（默认 8 轮，由模型结合 ~2pp 噪声参考视情况自主判停）")
    s.add_argument("--force", action="store_true")
    s.add_argument("--run-compression", action="store_true", help="调用 Agent 完整执行系统指令高密度压缩、全量评测靶向微调闭环、归档与单节经验沉淀")
    s.add_argument("--no-eval", action="store_true", help="仅汇总已有压缩评测结果（或仅生成首版并完成离线契约/反过拟合校验），不触发新管线运行")
    s.add_argument("--no-record", action="store_true", help="仅运行压缩与验证（不修改 lineage.json、lessons.md 与 loop_state.json）")
    s.set_defaults(func=cmd_prune)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"[配置错误] {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

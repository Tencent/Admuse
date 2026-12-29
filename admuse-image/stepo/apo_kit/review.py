"""逐案审查：对失败集里每个 case，把各尺原生判定 + 归一化轨迹 + 图片送审查员模型。

审哪些尺、审多深完全由 apo.yaml 的 metrics[].review 决定：
- full：每案必审；有 dimensions 时每个维度都要写。
- units：该尺判 FAIL 时审，逐个失败单元写机制与改法。
- brief：每案一句复核。
- none：不送审（仍可进失败集）。
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from .agent import AgentError, call_agent
from .config import Config, ConfigError, MetricSpec
from .llm import LLMError, chat, extract_json, image_part, settings_for
from .metrics import load_case_records, load_fail_set
from .runner import RunContext, RunError, run_shell
from .system_prompts import system_prompt
from .templating import fill, unfilled
from .trajectory import ROLE_ORDER, load_trajectory

MECHANISMS = (
    "editable_wording",
    "structure_or_composition",
    "input_binding",
    "non_editable_stage",
    "capability_ceiling",
)


def reviewed_metrics(cfg: Config, records: dict[str, dict[str, Any]]) -> list[tuple[MetricSpec, dict[str, Any]]]:
    out = []
    for metric in cfg.metrics:
        if metric.review == "none":
            continue
        rec = records.get(metric.id)
        if rec is None or rec.get("pass") is None:
            continue
        if metric.review == "units" and rec.get("pass"):
            continue
        out.append((metric, rec))
    return out


def _fmt(value: Any) -> str:
    if value is None:
        return "（空）"
    if isinstance(value, str):
        if "\n" not in value and len(value) <= 300:
            return value
        return "````text\n" + value + "\n````"
    return "````json\n" + json.dumps(value, ensure_ascii=False, indent=1) + "\n````"


def native_block(cfg: Config, records: dict[str, dict[str, Any]]) -> str:
    lines = ["## 各尺原生判定"]
    for metric in cfg.metrics:
        rec = records.get(metric.id)
        if rec is None or rec.get("pass") is None:
            lines.append(f"- `{metric.id}`（{metric.role}）：未测")
            continue
        verdict = "PASS" if rec["pass"] else "FAIL"
        lines.append(f"- `{metric.id}`（{metric.role}）：**{verdict}**" + (f" score={rec['score']}" if rec.get("score") is not None else ""))
        if rec.get("dims"):
            dims = "，".join(f"{k}={'match' if v else ('mismatch' if v is False else '未评')}" for k, v in rec["dims"].items())
            lines.append(f"  - 子维度：{dims}")
        failed_units = [u for u in rec.get("units") or [] if not u.get("pass")]
        for unit in failed_units:
            lines.append(f"  - 失败单元 `{unit['id']}`：{unit.get('reason') or '（无理由）'}")
        for reason in (rec.get("reasons") or [])[:8]:
            lines.append(f"  - 理由：{reason[:800]}")
    return "\n".join(lines)


def trajectory_block(traj: dict[str, Any]) -> str:
    lines = ["## 任务输入"]
    for key, value in (traj.get("inputs") or {}).items():
        lines.append(f"### {key}\n{_fmt(value)}")
    lines.append("\n## 链路各步")
    for step in traj.get("steps") or []:
        flag = "（吃被优化的 prompt）" if step.get("editable") else ""
        lines.append(f"### 步骤 `{step.get('name')}`{flag}")
        lines.append(f"#### 输入\n{_fmt(step.get('input'))}")
        if step.get("reasoning"):
            lines.append(f"#### 推理\n{_fmt(step.get('reasoning'))}")
        lines.append(f"#### 输出\n{_fmt(step.get('output'))}")
        for key, value in (step.get("extra") or {}).items():
            lines.append(f"#### {key}\n{_fmt(value)}")
    if traj.get("outputs"):
        lines.append("\n## 最终产物")
        for key, value in traj["outputs"].items():
            lines.append(f"### {key}\n{_fmt(value)}")
    return "\n".join(lines)


def output_format(reviewed: list[tuple[MetricSpec, dict[str, Any]]], cfg: Config | None = None, *, has_images: bool = False) -> str:
    hints = True
    must = []
    for metric, rec in reviewed:
        if metric.review == "full":
            dims = f"，维度必须全写：{', '.join(metric.dimensions)}" if metric.dimensions else ""
            must.append(f"- `{metric.id}`：full{dims}")
        elif metric.review == "units":
            ids = [u["id"] for u in rec.get("units") or [] if not u.get("pass")]
            must.append(f"- `{metric.id}`：units，失败单元 {ids or '（原生没点名，按轨迹自行定位）'}")
        else:
            must.append(f"- `{metric.id}`：brief")
    skeleton = {
        "case_summary": "一句话总判：这个样本主要败在哪",
        **(
            {
                "image_inspection": {
                    "output_observed": "亲眼查看生成图（如 分镜图1..N、成图产物）看到的实际画面内容（主体外观、动作、构图、色调、光影等，禁止只抄轨迹文本）",
                    "target_or_ref_observed": "亲眼查看目标样例图与输入参考图（如 角色/风格参考图#0..#k；无参考图则写无）看到的实际画面内容及与生成图的视觉对比",
                }
            }
            if has_images else {}
        ),
        "metric_reviews": [
            {
                "metric_id": "<尺 id>",
                "native": "PASS|FAIL",
                "agree": "agree|partial|disagree",
                "evidence": "证据（图片法定名称与亲眼看到的画面事实 + 轨迹步骤与字段）",
                "need_check": False,
                "dimensions": [
                    {
                        "dimension": "<维度名，仅 full 且有子维度时>",
                        "verdict": "match|mismatch",
                        "evidence": "对照生成图与目标/参考图的画面视觉证据 + 轨迹证据",
                        "root_cause": "",
                        **({"structure_cause": "", "prompt_cause": "", "structure_fix": "", "prompt_fix": ""} if hints else {}),
                    }
                ],
                "units": [
                    {"unit_id": "<仅 units>", "evidence": "对照该单元生成图与参考图的画面视觉证据 + 轨迹证据", **({"mechanism": "|".join(MECHANISMS), "fix": ""} if hints else {})}
                ],
                **({"prompt_cause": "", "prompt_fix": ""} if hints else {}),
            }
        ],
        **(
            {
                "structure_diagnosis": "中间字段 / 输出结构层面的问题与改法（可空）",
                "reasoning_order": "模型应该先依据什么、再得出什么（可空）",
                "prompt_modifications": ["对可编辑 prompt 的宏观改法"],
            }
            if hints else {"phenomenon": "失败现象描述（可空，不写改法）"}
        ),
    }
    return (
        "## 输出格式\n\n本样本 `metric_reviews` 必须覆盖：\n"
        + "\n".join(must)
        + "\n\n不需要的键（如 brief 尺的 dimensions / units）留空数组。JSON 结构：\n```json\n"
        + json.dumps(skeleton, ensure_ascii=False, indent=2)
        + "\n```"
    )


def build_messages(
    cfg: Config,
    case_id: str,
    traj: dict[str, Any],
    records: dict[str, dict[str, Any]],
    reviewed: list[tuple[MetricSpec, dict[str, Any]]],
    max_images: int,
    *,
    parent_version: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    del parent_version
    images = sorted(
        traj.get("images") or [],
        key=lambda i: ROLE_ORDER.index(i.get("role")) if i.get("role") in ROLE_ORDER else len(ROLE_ORDER),
    )
    images = [i for i in images if Path(str(i.get("path") or "")).is_file()][: max(0, max_images)]
    legend = "\n".join(f"- {i['label']}（{i.get('role')}）" for i in images) or "（无图）"
    text = "\n\n".join(
        [
            f"# 失败样本 `{case_id}`",
            native_block(cfg, records),
            trajectory_block(traj),
            f"## 已注入多模态视觉图像块清单（共 {len(images)} 张真实图片已作为 image_url 直接附在本消息开头，请逐张查看其像素画面）\n" + legend,
            output_format(reviewed, cfg, has_images=bool(images)),
        ]
    )
    content: list[dict[str, Any]] = []
    for img in images:
        content.append({"type": "text", "text": f"【法定名称】{img['label']}"})
        content.append(image_part(Path(img["path"])))
    content.append({"type": "text", "text": text})
    return [
        {"role": "system", "content": system_prompt(cfg, "reviewer_system")},
        {"role": "user", "content": content},
    ], images


def validate_review(obj: Any, reviewed: list[tuple[MetricSpec, dict[str, Any]]], cfg: Config | None = None, *, has_images: bool = False) -> list[str]:
    hints = True
    if not isinstance(obj, dict):
        return ["输出不是 JSON 对象"]
    issues = []
    if has_images:
        insp = obj.get("image_inspection")
        if not isinstance(insp, dict) or not str(insp.get("output_observed") or "").strip() or not str(insp.get("target_or_ref_observed") or "").strip():
            issues.append("已提供多模态图片，必须填写非空的 `image_inspection.output_observed` 与 `image_inspection.target_or_ref_observed`，证明已亲眼核对生成图、目标图与参考图的画面内容")
    got = {str(r.get("metric_id")): r for r in obj.get("metric_reviews") or [] if isinstance(r, dict)}
    for metric, _ in reviewed:
        row = got.get(metric.id)
        if row is None:
            issues.append(f"metric_reviews 缺 `{metric.id}`")
            continue
        if metric.review == "full" and metric.dimensions:
            have = {str(d.get("dimension")) for d in row.get("dimensions") or [] if isinstance(d, dict)}
            lack = [d for d in metric.dimensions if d not in have]
            if lack:
                issues.append(f"`{metric.id}` 缺维度 {lack}")
        if metric.review == "units" and hints:
            for unit in row.get("units") or []:
                if isinstance(unit, dict) and unit.get("mechanism") not in MECHANISMS:
                    issues.append(f"`{metric.id}` 单元 {unit.get('unit_id')} 的 mechanism 不在五类里")
    return issues


def mock_review(reviewed: list[tuple[MetricSpec, dict[str, Any]]]) -> dict[str, Any]:
    rows, mods = [], []
    for metric, rec in reviewed:
        reasons = "；".join(rec.get("reasons") or []) or "原生未给理由"
        fix = f"针对 {metric.id}：{reasons}"
        row: dict[str, Any] = {
            "metric_id": metric.id,
            "native": "PASS" if rec.get("pass") else "FAIL",
            "agree": "agree",
            "evidence": "mock 审查：沿用原生理由",
            "need_check": False,
            "dimensions": [],
            "units": [],
            "prompt_cause": "" if rec.get("pass") else reasons,
            "prompt_fix": "" if rec.get("pass") else fix,
        }
        if metric.review == "full":
            for dim in metric.dimensions or list(rec.get("dims") or {}):
                ok = (rec.get("dims") or {}).get(dim)
                row["dimensions"].append(
                    {
                        "dimension": dim,
                        "verdict": "match" if ok else "mismatch",
                        "evidence": "mock",
                        "root_cause": "" if ok else reasons,
                        "structure_cause": "",
                        "prompt_cause": "" if ok else reasons,
                        "structure_fix": "",
                        "prompt_fix": "" if ok else f"补强 {dim}：{reasons}",
                    }
                )
        if metric.review == "units":
            for unit in rec.get("units") or []:
                if not unit.get("pass"):
                    row["units"].append(
                        {"unit_id": unit["id"], "mechanism": "editable_wording", "evidence": "mock", "fix": unit.get("reason") or fix}
                    )
        if not rec.get("pass"):
            mods.append(fix)
        rows.append(row)
    return {
        "case_summary": "mock：" + "，".join(m.id for m, r in reviewed if not r.get("pass")),
        "image_inspection": {
            "output_observed": "mock：已核对生成图画面",
            "target_or_ref_observed": "mock：已核对目标图与参考图画面",
        },
        "metric_reviews": rows,
        "structure_diagnosis": "",
        "reasoning_order": "",
        "prompt_modifications": mods,
    }


def review_case(cfg: Config, ctx: RunContext, case_id: str, records: dict[str, dict[str, Any]], *, force: bool = False) -> dict[str, Any]:
    out_path = ctx.apo_dir / "reviews" / f"{case_id}.json"
    if out_path.is_file() and not force:
        try:
            cached = json.loads(out_path.read_text(encoding="utf-8"))
            if isinstance(cached, dict) and cached.get("metric_reviews") and not (cached.get("_meta") or {}).get("issues"):
                return cached
        except Exception:  # noqa: BLE001
            pass
    traj = load_trajectory(ctx, case_id) or {"case_id": case_id, "inputs": {}, "steps": [], "outputs": {}, "images": []}
    reviewed = reviewed_metrics(cfg, records)
    if not reviewed:
        result = {"case_summary": "失败的尺都配置为 review: none，未送审", "metric_reviews": [], "_meta": {"case_id": case_id, "skipped": True}}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result
    rcfg = cfg.section("review")
    backend = str(rcfg.get("backend") or "llm").strip().lower()
    use_command = backend == "command"
    settings = settings_for(cfg, "review")
    max_imgs = 0 if use_command else int(rcfg.get("max_images") or 24)
    messages, attached_images = build_messages(
        cfg, case_id, traj, records, reviewed, max_imgs, parent_version=ctx.version,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    user_text = "\n".join(p["text"] for p in messages[1]["content"] if p.get("type") == "text")
    (out_path.parent / f"{case_id}.prompt.md").write_text(
        f"<!-- system -->\n{messages[0]['content']}\n<!-- user（已注入 {len(attached_images)} 张 base64 视觉图像块：{[i['label'] for i in attached_images]}） -->\n{user_text}\n", encoding="utf-8"
    )
    issues: list[str] = []
    result: dict[str, Any] = {}
    cur_user_text = user_text
    for _attempt in range(int(rcfg.get("max_attempts") or 2)):
        if use_command:
            try:
                raw = call_agent(
                    cfg,
                    "review",
                    system=str(messages[0]["content"]),
                    user=cur_user_text,
                    log_stem=f"review_{ctx.run_id}_{case_id}_try{_attempt + 1}",
                    mock=lambda _m: json.dumps(mock_review(reviewed), ensure_ascii=False),
                )
            except AgentError as exc:
                issues = [str(exc)]
                result = {}
                continue
        else:
            raw = chat(settings, messages, purpose=f"review {case_id}", mock=lambda _m: json.dumps(mock_review(reviewed), ensure_ascii=False))
        try:
            result = extract_json(raw)
        except LLMError as exc:
            issues = [str(exc)]
            result = {}
        else:
            issues = validate_review(result, reviewed, cfg, has_images=bool(attached_images))
        if not issues:
            break
        if use_command:
            cur_user_text = (
                user_text
                + "\n\n---\n\n## 上一轮输出校验问题\n上面的输出有问题，请完整重写一份 JSON（严禁调用任何工具）：\n- "
                + "\n- ".join(issues)
            )
        else:
            messages = messages + [
                {"role": "assistant", "content": raw},
                {"role": "user", "content": "上面的输出有问题，请完整重写一份 JSON：\n- " + "\n- ".join(issues)},
            ]
    result = result if isinstance(result, dict) else {}
    result["_meta"] = {
        "case_id": case_id,
        "run_id": ctx.run_id,
        "model": str(rcfg.get("model") or settings.model),
        "backend": backend,
        "reviewed_metrics": [m.id for m, _ in reviewed],
        "issues": issues,
        "n_images": sum(1 for p in messages[1]["content"] if isinstance(p, dict) and p.get("type") == "image_url"),
        "image_labels": [i["label"] for i in attached_images],
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def _review_remote(cfg: Config, ctx: RunContext, case_ids: list[str] | None, *, force: bool) -> dict[str, Any]:
    """若本机无法访问评测服务，逐案审查可改由 review.remote_step 在可访问的机器上执行。"""
    template = str(cfg.section("review").get("remote_step") or "")
    cases = ",".join(case_ids) if case_ids is not None else ""
    command = fill(template, {
        "config": str(cfg.path),
        "project_root": str(cfg.root),
        "run_id": ctx.run_id,
        "cases": cases,
        "force": "1" if force else "0",
    })
    left = unfilled(command)
    if left:
        raise ConfigError(f"review.remote_step 有无法填充的占位符 {left}")
    timeout = float(cfg.section("executor").get("timeout_s") or 0) or None
    run_shell(cfg, command, ctx=ctx, timeout_s=timeout, what=f"remote review [{ctx.run_id}]")
    report_path = ctx.apo_dir / "reviews_report.json"
    if not report_path.is_file():
        raise RunError(f"远端 review 结束但没有写出 {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict):
        raise RunError(f"远端 review 报告不是对象：{report_path}")
    return report


def review_run(cfg: Config, ctx: RunContext, case_ids: list[str] | None = None, *, force: bool = False) -> dict[str, Any]:
    if cfg.section("review").get("remote_step") and os.environ.get("APO_REVIEW_LOCAL") != "1":
        return _review_remote(cfg, ctx, case_ids, force=force)
    fails = load_fail_set(ctx)
    ids = case_ids if case_ids is not None else list(fails)
    max_cases = int(cfg.section("review").get("max_cases") or 0)
    if max_cases > 0 and len(ids) > max_cases:
        ids = ids[:max_cases]
    all_records = load_case_records(ctx)
    workers = max(1, int(cfg.section("review").get("workers") or 4))
    done, errors = 0, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(review_case, cfg, ctx, cid, all_records.get(cid, {}), force=force): cid for cid in ids}
        for fut in as_completed(futures):
            cid = futures[fut]
            try:
                res = fut.result()
                done += 1
                if (res.get("_meta") or {}).get("issues"):
                    errors[cid] = res["_meta"]["issues"]
            except Exception as exc:  # noqa: BLE001
                errors[cid] = [f"{type(exc).__name__}: {exc}"]
            print(f"[apo-kit] review {done}/{len(ids)} {cid}", flush=True)
    report = {"n": len(ids), "done": done, "problems": errors}
    (ctx.apo_dir / "reviews_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return report


def load_review(ctx: RunContext, case_id: str) -> dict[str, Any]:
    path = ctx.apo_dir / "reviews" / f"{case_id}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

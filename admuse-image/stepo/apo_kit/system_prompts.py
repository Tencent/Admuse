"""拼装通用 system prompt：框架模板不变，任务内容从用户的 task_prompts 和 apo.yaml 自动填入。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .config import ROLE_RULE_SLOTS, Config
from .experience import prompt_slots
from .templating import render_slots

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
ROLE_ZH = {"primary": "主尺（KEEP 依据）", "guardrail": "护栏", "observe": "观察"}
REVIEW_ZH = {"full": "完整诊断", "units": "失败单元诊断", "brief": "一句复核", "none": "不审"}


def metric_table(cfg: Config) -> str:
    lines = ["| 尺 id | 名称 | 角色 | 子维度 | 审查深度 | 门槛 |", "|---|---|---|---|---|---|"]
    for m in cfg.metrics:
        limits = []
        if m.pilot_max_drop_pp is not None:
            limits.append(f"小样本最多降 {m.pilot_max_drop_pp:g}pp")
        if m.full_max_drop_pp is not None:
            limits.append(f"全量最多降 {m.full_max_drop_pp:g}pp")
        if m.veto_below is not None:
            limits.append(f"低于 {m.veto_below:.0%} 否决")
        lines.append(
            f"| `{m.id}` | {m.title} | {ROLE_ZH[m.role]} | {', '.join(m.dimensions) or '—'} | "
            f"{REVIEW_ZH[m.review]} | {'；'.join(limits) or '—'} |"
        )
    described = [m for m in cfg.metrics if m.description]
    if described:
        lines.append("")
        for m in described:
            lines.append(f"- `{m.id}`：{m.description}")
    return "\n".join(lines)


def gate_rules(cfg: Config) -> str:
    gate = cfg.section("gate")
    spec = gate.get("judge")
    if spec:
        how = "插件" if isinstance(spec, str) else str((spec or {}).get("backend") or "llm")
        return (
            f"全量跑满后 KEEP/REVERT 由判决员（{how}）判定，对照本刀 parent 的多次全量均值与历史经验。"
            "两把 primary 都升则 KEEP；都降则 REVERT；一升一降时：升得明显、降得轻微可以 KEEP，"
            "一升一降都明显则 REVERT。护栏触底由代码否决，判决员不改判。"
            "优化器 / 校验员只解释判决、写入历史经验。"
        )
    pilot = gate.get("pilot") or {}
    full = gate.get("full") or {}
    repeats = int(full.get("repeats") or 3)
    lines = ["KEEP 由代码判定，不由你判定："]
    if cfg.pilot_enabled():
        lines.append(
            f"1. 先跑小样本 `{pilot['split']}`：primary 尺通过率或任一子维度命中数上升，且护栏不超过各自小样本降幅，才上全量。"
        )
    r1_ids = "、".join(f"`{m.id}`" for m in cfg.r1_metrics())
    ref = "三次均值" if cfg.r1_vs() == "mean" else "历次全量最大值（噪声上沿）"
    lines.append(
        f"2. 全量 `{full.get('split', 'full')}` 第 1 次：{r1_ids} 必须高于 parent 的{ref}，才继续复测到 {repeats} 次；否则直接 REVERT。"
    )
    lines.append(f"3. {repeats} 次 primary 均值高于 parent 均值，且护栏没有跌破底线，才 KEEP。")
    lines.append("4. KEEP 对照的是本刀自己的 parent。下一刀的 parent 从出厂基线和历次 KEEP 里选，不一定是最新一版。")
    return "\n".join(lines)


def load_causal_skill_doc(cfg: Config) -> str:
    custom = cfg.section("multi_ridge").get("skill_path")
    candidates: list[Path] = []
    if custom:
        candidates.append(cfg.resolve(str(custom)))
    candidates.extend([
        PROMPT_DIR.parent.parent / "docs" / "skill_multi_ridge_attribution" / "SKILL.md",
    ])
    for p in candidates:
        try:
            if p.is_file():
                return p.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return "（未找到 apo-pareto-causal-attribution SKILL.md，按本提示词规范执行）"


def load_compression_skill_doc(cfg: Config) -> str:
    custom = cfg.section("pruning").get("skill_path")
    candidates: list[Path] = []
    if custom:
        candidates.append(cfg.resolve(str(custom)))
    candidates.extend([
        PROMPT_DIR.parent.parent / "docs" / "skill_system_prompt_compression" / "SKILL.md",
    ])
    for p in candidates:
        try:
            if p.is_file():
                return p.read_text(encoding="utf-8").strip()
        except OSError:
            continue
    return "（未找到 apo-system-prompt-compression SKILL.md，按本提示词规范执行）"


def _role_rule_fallback(slot: str) -> str:
    path = PROMPT_DIR / "role_rules" / f"{slot}.md"
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def common_slots(cfg: Config) -> dict[str, Any]:
    slots: dict[str, Any] = dict(cfg.task_prompts())
    for key, value in list(slots.items()):
        if not str(value).strip():
            if key in ROLE_RULE_SLOTS:
                slots[key] = _role_rule_fallback(key) or "（未提供）"
            else:
                slots[key] = "（未提供）"
    slots["metric_table"] = metric_table(cfg)
    slots["gate_rules"] = gate_rules(cfg)
    slots["editable_files"] = "\n".join(f"- `{f}`" for f in cfg.target_files)
    inv = cfg.invariants
    if inv:
        rows = ["必须保留的字符串（代码会校验）："]
        for item in inv:
            rows.append(f"- `{item.get('file', '*')}` 必须包含：" + "、".join(f"`{s}`" for s in item.get("must_contain") or []))
        slots["invariants"] = "\n".join(rows)
    else:
        slots["invariants"] = ""
    slots["causal_skill_doc"] = load_causal_skill_doc(cfg)
    slots["compression_skill_doc"] = load_compression_skill_doc(cfg)
    slots.update(prompt_slots(cfg))
    return slots


def prompt_template_path(cfg: Config, name: str) -> Path:
    override_dir = cfg.section("advanced").get("system_prompt_dir")
    path = (cfg.resolve(override_dir) / f"{name}.md") if override_dir else PROMPT_DIR / f"{name}.md"
    if not path.is_file():
        path = PROMPT_DIR / f"{name}.md"
    return path


def system_prompt(cfg: Config, name: str, **extra: Any) -> str:
    path = prompt_template_path(cfg, name)
    slots = common_slots(cfg)
    slots.update(extra)
    return render_slots(path.read_text(encoding="utf-8"), slots).strip() + "\n"

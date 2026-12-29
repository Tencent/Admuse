"""改造预期与历史经验：一份接口（experience.yaml），两处使用。

- proposal：优化器出方案时写进 candidate.json 的 `expectation`（optimizer_system 里逐条要求，代码校验）。
- lesson：state/lessons.md 里每个候选版本一节，用 `<!-- lesson:<version> -->` 包住。
  同一版本 r1 / r2 / 判决后都整节覆盖这一节，不追加；未判定时代码只写带 `fill` 的条目，
  判决后由校验员（verifier）整节重写。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .config import Config, ConfigError, MetricSpec, ROLES

PROMPT_DIR = Path(__file__).resolve().parent / "prompts"
DEFAULT_SCHEMA = PROMPT_DIR / "experience.yaml"
FILL_KINDS = ("mechanism", "expectation", "result")


@dataclass
class Field:
    key: str
    title: str
    ask: str
    per_metric: bool = False
    fill: str | None = None
    required_terms: list[str] = field(default_factory=list)


@dataclass
class Schema:
    path: Path
    metrics: list[MetricSpec]
    abbrev: dict[str, str]
    style: list[str]
    proposal: list[Field]
    lesson: list[Field]
    max_chars: int
    aliases: dict[str, list[str]] = field(default_factory=dict)

    def short_metric(self, metric_id: str) -> str:
        for short, full in self.abbrev.items():
            if full == metric_id:
                return short
        return metric_id

    def metric_ids(self) -> list[str]:
        return [m.id for m in self.metrics]


def _fields(raw: Any, where: str) -> list[Field]:
    items = raw.get("fields") if isinstance(raw, dict) else raw
    if not isinstance(items, list) or not items:
        raise ConfigError(f"experience 的 `{where}.fields` 至少写一条")
    out: list[Field] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("key") or not item.get("title"):
            raise ConfigError(f"experience `{where}` 每条都要有 key 和 title：{item!r}")
        fill = item.get("fill")
        if fill is not None and fill not in FILL_KINDS:
            raise ConfigError(f"experience `{where}.{item['key']}` 的 fill={fill} 不合法，可选 {FILL_KINDS}")
        out.append(Field(
            key=str(item["key"]),
            title=str(item["title"]).strip(),
            ask=str(item.get("ask") or "").strip(),
            per_metric=bool(item.get("per_metric")),
            fill=str(fill) if fill else None,
            required_terms=[str(t) for t in (item.get("required_terms") or []) if str(t).strip()],
        ))
    keys = [f.key for f in out]
    dup = {k for k in keys if keys.count(k) > 1}
    if dup:
        raise ConfigError(f"experience `{where}` 的 key 重复：{sorted(dup)}")
    return out


def load_schema(cfg: Config) -> Schema:
    raw_path = cfg.section("experience").get("schema")
    path = cfg.resolve(raw_path) if raw_path else DEFAULT_SCHEMA
    if not path.is_file():
        raise ConfigError(f"experience.schema 文件不存在：{path}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{path} 顶层必须是映射")
    refs = raw.get("metrics") or ["primary", "guardrail"]
    metrics: list[MetricSpec] = []
    for ref in [refs] if isinstance(refs, str) else refs:
        ref = str(ref)
        picked = [m for m in cfg.metrics if m.role == ref] if ref in ROLES else [cfg.metric(ref)]
        metrics.extend(m for m in picked if m not in metrics)
    if not metrics:
        raise ConfigError(f"{path} 的 metrics 没有选中任何尺")
    abbrev = {str(k): str(v) for k, v in (raw.get("abbrev") or {}).items()}
    for short, full in abbrev.items():
        cfg.metric(full)
    lesson_raw = raw.get("lesson") or {}
    schema = Schema(
        path=path,
        metrics=metrics,
        abbrev=abbrev,
        style=[str(s) for s in (raw.get("style") or [])],
        proposal=_fields(raw.get("proposal"), "proposal"),
        lesson=_fields(lesson_raw, "lesson"),
        max_chars=int((lesson_raw.get("max_chars") if isinstance(lesson_raw, dict) else None) or 1200),
    )
    for m in cfg.metrics:
        schema.aliases[m.id] = [m.id, m.title] + [s for s, full in abbrev.items() if full == m.id]
    if sum(1 for f in schema.lesson if f.fill == "expectation") > 1:
        raise ConfigError(f"{path}：lesson 里 fill: expectation 只能有一条")
    return schema


# ---------- 给 agent 的文字 ----------
def _metric_list(schema: Schema) -> str:
    return "、".join(f"`{m.id}`" + (f"（{schema.short_metric(m.id)}）" if schema.short_metric(m.id) != m.id else "") for m in schema.metrics)


def style_text(schema: Schema) -> str:
    lines = [f"- {s}" for s in schema.style]
    if schema.abbrev:
        lines.append("- 缩写：" + "；".join(f"{k} = `{v}`" for k, v in schema.abbrev.items()))
    return "\n".join(lines) or "（无）"


def proposal_instructions(schema: Schema) -> str:
    lines = []
    for f in schema.proposal:
        line = f"- `{f.key}`（{f.title}）：{f.ask}"
        if f.per_metric:
            line += f" 写成对象，每把尺一个键：{_metric_list(schema)}。"
        lines.append(line)
    return "\n".join(lines)


def proposal_shape(schema: Schema) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in schema.proposal:
        out[f.key] = {m.id: f"{f.title}" for m in schema.metrics} if f.per_metric else f"{f.title}（1–2 句）"
    return out


def lesson_skeleton(schema: Schema) -> str:
    lines = []
    for i, f in enumerate(schema.lesson, 1):
        if f.fill == "expectation":
            lines.append(f"{i}. {f.title}：")
            for p in schema.proposal:
                tail = "；".join(f"{schema.short_metric(m.id)} …" for m in schema.metrics) if p.per_metric else "…"
                lines.append(f"  • {p.title}：{tail}")
        elif f.per_metric:
            lines.append(f"{i}. {f.title}：")
            for m in schema.metrics:
                terms = "；".join(f"{t}…" for t in f.required_terms) if f.required_terms else "…"
                lines.append(f"  • {schema.short_metric(m.id)}：{terms}")
        elif f.required_terms:
            lines.append(f"{i}. {f.title}：" + "；".join(f"{t}…" for t in f.required_terms))
        else:
            lines.append(f"{i}. {f.title}：…")
    return "\n".join(lines)


def lesson_instructions(schema: Schema) -> str:
    lines = []
    for i, f in enumerate(schema.lesson, 1):
        line = f"{i}. **{f.title}**：{f.ask}"
        if f.fill == "expectation":
            line += "（子项依次为：" + "、".join(p.title for p in schema.proposal) + "；每个子项一行 `  • 子项标题：`）"
        if f.per_metric:
            line += f"（逐尺写：{_metric_list(schema)}）"
        if f.required_terms:
            need = len(schema.metrics) if f.per_metric else 1
            line += f"（每把尺都必须出现这些小标题词各至少 {need} 次：{'、'.join(f.required_terms)}；缺一会被代码退回重写）"
        lines.append(line)
    return "\n".join(lines) + "\n\n骨架（照这个层级写，编号和标题原样保留）：\n```\n" + lesson_skeleton(schema) + "\n```"


def prompt_slots(cfg: Config) -> dict[str, str]:
    schema = load_schema(cfg)
    return {
        "proposal_fields": proposal_instructions(schema),
        "lesson_fields": lesson_instructions(schema),
        "experience_style": style_text(schema),
        "lesson_max_chars": str(schema.max_chars),
        "experience_metrics": _metric_list(schema),
    }


# ---------- 校验 ----------
def check_expectation(schema: Schema, candidate: dict[str, Any]) -> list[str]:
    exp = candidate.get("expectation")
    if not isinstance(exp, dict):
        return ["candidate.json 缺 `expectation` 对象（键：" + "、".join(f.key for f in schema.proposal) + "）"]
    problems = []
    for f in schema.proposal:
        value = exp.get(f.key)
        if f.per_metric:
            if not isinstance(value, dict):
                problems.append(f"expectation.{f.key}（{f.title}）要写成 {{尺 id: 预期}}")
                continue
            lack = [m.id for m in schema.metrics if not str(value.get(m.id) or "").strip()]
            if lack:
                problems.append(f"expectation.{f.key}（{f.title}）缺这些尺：{lack}")
            # 不再对预期做硬性打回：预计某尺回退允许如实写，最终由实测与判决决定。
        elif not str(value or "").strip():
            problems.append(f"expectation 缺 `{f.key}`（{f.title}）")
    return problems


def _title_pattern(index: int, title: str) -> re.Pattern[str]:
    words = [re.escape(w) for w in title.split()]
    return re.compile(rf"(?m)^[ \t]*{index}[.、．]\s*\**\s*" + r"\s*".join(words) + r"\s*\**\s*[：:]")


def _mentions(schema: Schema, text: str, metric_id: str) -> bool:
    return any(alias and alias in text for alias in schema.aliases.get(metric_id, [metric_id]))


def lesson_segments(schema: Schema, body: str, fields: list[Field] | None = None) -> tuple[dict[str, str], list[str]]:
    fields = fields if fields is not None else schema.lesson
    hits = []
    missing = []
    for f in fields:
        i = schema.lesson.index(f) + 1
        m = _title_pattern(i, f.title).search(body)
        if m:
            hits.append((m.start(), f))
        else:
            missing.append(f"缺第 {i} 条「{f.title}」")
    hits.sort(key=lambda x: x[0])
    segs = {}
    for k, (pos, f) in enumerate(hits):
        end = hits[k + 1][0] if k + 1 < len(hits) else len(body)
        segs[f.key] = body[pos:end]
    return segs, missing


def check_lesson(schema: Schema, body: str) -> list[str]:
    segs, problems = lesson_segments(schema, body)
    for f in schema.lesson:
        seg = segs.get(f.key)
        if seg is None:
            continue
        if f.per_metric:
            lack = [m.id for m in schema.metrics if not _mentions(schema, seg, m.id)]
            if lack:
                problems.append(f"「{f.title}」没写到这些尺：{lack}")
        if f.required_terms:
            need = len(schema.metrics) if f.per_metric else 1
            for term in f.required_terms:
                if seg.count(term) < need:
                    problems.append(
                        f"「{f.title}」每把尺都要写「{term}」（至少 {need} 次，现 {seg.count(term)} 次）："
                        "不能只写表象结论/禁令，必须按该小标题补齐因果剖析"
                    )
        # 表象化兜底：过短的建议/剖析视为不合格
        min_len = 50 if f.key == "failure_analysis" else 30
        if f.key in ("failure_analysis", "next") and len(seg.strip()) < min_len:
            problems.append(f"「{f.title}」过短（{len(seg.strip())} 字），不足以写清因果与改法")
        if f.fill == "expectation":
            for p in schema.proposal:
                if p.title not in seg:
                    problems.append(f"「{f.title}」缺子项「{p.title}」")
            per = [p for p in schema.proposal if p.per_metric]
            if per:
                lack = [m.id for m in schema.metrics if not _mentions(schema, seg, m.id)]
                if lack:
                    problems.append(f"「{f.title}」的预期没写到这些尺：{lack}")
    if re.search(r"(?m)^\s*#", body):
        problems.append("正文里有 # 标题（标题行由代码加）")
    if len(body) > schema.max_chars:
        problems.append(f"全节 {len(body)} 字，超过上限 {schema.max_chars} 字，需要压缩")
    return problems


def clean_lesson_output(text: str) -> str:
    text = text.strip()
    fence = re.search(r"```(?:markdown|md|text)?\s*\n(.*?)```", text, re.S)
    if fence and re.search(r"(?m)^\s*1[.、．]", fence.group(1)):
        text = fence.group(1)
    lines = [ln.rstrip() for ln in text.splitlines()]
    lines = [ln for ln in lines if not ln.lstrip().startswith("<!--")]
    start = next((i for i, ln in enumerate(lines) if re.match(r"^\s*1[.、．]", ln)), 0)
    lines = [ln for ln in lines[start:] if not re.match(r"^\s*#{1,6}\s", ln)]
    out = "\n".join(lines).strip()
    return re.sub(r"\n{2,}", "\n", out)


# ---------- lessons.md ----------
def lessons_path(cfg: Config) -> Path:
    return cfg.state_dir / "lessons.md"


def _markers(key: str) -> tuple[str, str]:
    return f"<!-- lesson:{key} -->", f"<!-- /lesson:{key} -->"


_BLOCK = re.compile(r"<!-- lesson:(?P<key>[^ ]+?) -->\n(?P<body>.*?)\n?<!-- /lesson:(?P=key) -->", re.S)


def lesson_header(schema: Schema, cfg: Config) -> str:
    try:
        rel = schema.path.relative_to(cfg.root)
    except ValueError:
        rel = schema.path
    lines = [
        "# 历史经验",
        "",
        "每个候选版本一节（前后有 lesson 注释标记，按版本名定位）。同一版本 r1 → r2 → 判决都覆盖这一节，不追加。",
        "「待判定」节由代码写事实（只有带 fill 的条目）；判决后由校验员整节重写。字段与写法见 "
        f"`{rel}`。",
    ]
    if schema.abbrev:
        lines.append("缩写：" + "；".join(f"{k} = `{v}`" for k, v in schema.abbrev.items()) + "。")
    return "\n".join(lines) + "\n"


def upsert_lesson(cfg: Config, key: str, title: str, body: str) -> Path:
    path = lessons_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = path.read_text(encoding="utf-8") if path.is_file() else lesson_header(load_schema(cfg), cfg)
    start_m, end_m = _markers(key)
    block = f"{start_m}\n{title.strip()}\n{body.strip()}\n{end_m}"
    if start_m in text:
        start = text.index(start_m)
        rest = text[start:]
        if end_m in rest:
            cut = start + rest.index(end_m) + len(end_m)
        else:
            nxt = rest.find("<!-- lesson:", len(start_m))
            cut = start + (nxt if nxt != -1 else len(rest))
        text = text[:start] + block + text[cut:]
    else:
        text = text.rstrip("\n") + "\n\n" + block + "\n"
    path.write_text(text.rstrip("\n") + "\n", encoding="utf-8")
    return path


def lesson_blocks(cfg: Config) -> list[tuple[str, str]]:
    path = lessons_path(cfg)
    if not path.is_file():
        return []
    return [(m.group("key"), m.group("body").strip()) for m in _BLOCK.finditer(path.read_text(encoding="utf-8"))]


def lesson_block(cfg: Config, key: str) -> str | None:
    for k, body in lesson_blocks(cfg):
        if k == key:
            return body
    return None


def analysis_lessons_block(cfg: Config, parent_version: str, n_sections: int = 20) -> str:
    """初审与聚类读的历史经验：最近 n 刀全文，并点明当前 parent。"""
    body = lessons_for_prompt(cfg, n_sections)
    short = short_version(cfg, parent_version)
    return (
        f"## 历史经验沉淀（最近 {n_sections} 刀全文 · 当前基准 parent：`{parent_version}` / `{short}`）\n\n"
        "> **阅读指引（如何客观看待历史 REVERT、历史 KEEP 与步幅建议）**：以下为最近各轮迭代的复盘，供你结合当前样本证据自主判断，**切勿把历史结论当成死框**：\n"
        "> 1. **关于历史 REVERT**：并非所有 REVERT 都代表方向本身走不通——有些确实是思路不对，但也**有一些 REVERT 是解决某类问题的大思路本身合理，只是具体落地实践还有问题（如表述过宽、缺少边界隔离，或与同刀其它改动耦合而牵连影响了别的指标）**。请结合当前样本证据自行甄别：不要一看到历史写过「证伪」就机械封死该方向，若大思路合理，应思考它伤及其它指标的原因并寻找不影响其它指标的做法。\n"
        "> 2. **关于历史 KEEP**：历史上 KEEP 的做法（含当前基准 `" + short + "` 已有的规则）确实相较之前版本带来了阶段性提升，但**这并不意味着它就是不可更改的铁律，因为它当时的写法未必能支撑指标达到更高的上限**（如早期靠堆叠局部补丁或过死约束拿到提升，后续反而可能限制上限或引发局部冲突）。若换一种更合理的写法或结构能达到更好效果，完全可以提议修改或重构。\n"
        "> 3. **关于编辑距离建议步幅**：历史记录里的编辑距离预算只是步幅控制器根据评测结果给出的建议步幅（REVERT 后控制器会偏向建议更小步幅），**我们的主目标是提升指标**；当解决核心问题需要合理的大改动或结构调整时完全可以提议，不要迫于小步幅建议只提零碎的就地小补丁。\n\n"
        + body
    )


def lessons_for_prompt(cfg: Config, n_sections: int, *, exclude: str | None = None) -> str:
    """给 agent 读的历史经验：只取 lesson 节正文（去掉注释标记），最近 n 节。"""
    path = lessons_path(cfg)
    if not path.is_file():
        return "（还没有历史轮次）"
    blocks = [(k, b) for k, b in lesson_blocks(cfg) if k != exclude]
    if not blocks:
        text = path.read_text(encoding="utf-8").strip()
        return text if "\n## " in text else "（还没有历史轮次）"
    keep = blocks[-n_sections:] if n_sections > 0 else blocks
    omitted = len(blocks) - len(keep)
    prefix = f"（更早的 {omitted} 刀已省略，见 state/lessons.md）\n\n" if omitted else ""
    return prefix + "\n\n".join(b for _, b in keep)


# ---------- 代码写的事实节 ----------
def short_version(cfg: Config, version: str | None) -> str:
    if not version:
        return "—"
    template = str(cfg.section("optimizer").get("version_name") or "apo_r{round}_{slug}")
    prefix = template.split("{", 1)[0]
    if prefix and version.startswith(prefix) and len(version) > len(prefix):
        return version[len(prefix):]
    common = 0
    for i, (a, b) in enumerate(zip(version, prefix)):
        if a != b:
            break
        if a == "_":
            common = i + 1
    return version[common:] if 0 < common < len(version) else version


def lesson_title(cfg: Config, round_no: int, version: str, parent: str | None, status: str) -> str:
    return f"## 第 {round_no} 刀 · {short_version(cfg, version)} · parent {short_version(cfg, parent)} · {status}"


def _clip(text: Any, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _pct(v: Any) -> str:
    return "—" if v is None else f"{float(v) * 100:.1f}%"


def run_line(schema: Schema, label: str, rates: dict[str, Any], parent_mean: dict[str, float]) -> str:
    parts = []
    for m in schema.metrics:
        v = rates.get(m.id)
        p = parent_mean.get(m.id)
        diff = f"（{(float(v) - p) * 100:+.1f}pp）" if v is not None and p is not None else ""
        parts.append(f"{schema.short_metric(m.id)} {_pct(v)}{diff}")
    return f"{label} " + "、".join(parts)


def facts_body(
    cfg: Config,
    schema: Schema,
    candidate: dict[str, Any],
    run_lines: list[str],
    *,
    decision_line: str | None = None,
    note: str | None = None,
) -> str:
    exp = candidate.get("expectation") if isinstance(candidate.get("expectation"), dict) else {}
    legacy = candidate.get("predicted_effect") if isinstance(candidate.get("predicted_effect"), dict) else {}
    lines = []
    for i, f in enumerate(schema.lesson, 1):
        if f.fill == "mechanism":
            lines.append(f"{i}. {f.title}：{_clip(candidate.get('mechanism') or '原方案未写', 160)}")
        elif f.fill == "expectation":
            lines.append(f"{i}. {f.title}：")
            for p in schema.proposal:
                value = exp.get(p.key)
                if p.per_metric:
                    value = value if isinstance(value, dict) else legacy
                    text = "；".join(f"{schema.short_metric(m.id)} {_clip(value.get(m.id) or '未写', 60)}" for m in schema.metrics)
                else:
                    text = _clip(value or "原方案未写", 120)
                lines.append(f"  • {p.title}：{text}")
        elif f.fill == "result":
            text = "；".join(run_lines) or "尚无评测"
            if decision_line:
                text += f"。判定：{decision_line}"
            lines.append(f"{i}. {f.title}：{text}")
        elif f.per_metric:
            # 代码兜底节（校验员/LLM 都未交卷时）：绝不留「待补」，逐尺给齐结构化占位，
            # 每把尺都写清已知事实能支持的剖析骨架，并明确标注待人工/重跑 record 复核。
            lines.append(f"{i}. {f.title}：{note or '（代码兜底）'}")
            for m in schema.metrics:
                if f.key == "failure_analysis":
                    lines.append(
                        f"  • {schema.short_metric(m.id)}：为何未升需结合实测差值与 diff 复核（代码兜底无法替代校验员因果判断）；"
                        "历史采取的机制是否能解决该问题待复核。"
                    )
                elif f.key == "check":
                    lines.append(f"  • {schema.short_metric(m.id)}：部分符合（代码兜底：仅按实测差值方向判断，待校验员复核）")
                else:
                    terms = "；".join(f"{t}待复核" for t in f.required_terms) or "待复核"
                    lines.append(f"  • {schema.short_metric(m.id)}：{terms}")
        elif note:
            if f.required_terms:
                lines.append(f"{i}. {f.title}：{note} " + "；".join(f"{t}：待校验员复核后补齐因果依据" for t in f.required_terms))
            else:
                lines.append(f"{i}. {f.title}：{note}")
    return "\n".join(lines)


def dump_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)

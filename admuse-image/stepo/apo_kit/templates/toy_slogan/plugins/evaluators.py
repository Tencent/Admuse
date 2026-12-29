"""玩具评测尺。"""

from __future__ import annotations

import json

ABSOLUTE_WORDS = ("最", "第一", "顶级", "100%")


def _cases(ctx):
    for cid in ctx.case_ids:
        path = ctx.run_dir / "cases" / cid / "case.json"
        if path.is_file():
            yield cid, json.loads(path.read_text(encoding="utf-8"))


def quality(ctx, metric) -> list[dict]:
    out = []
    for cid, rec in _cases(ctx):
        text = rec.get("output") or ""
        point = rec["input"]["selling_point"]
        short = len(text) <= 20
        has_point = point in text
        reasons = []
        if not short:
            reasons.append(f"长度 {len(text)} 字，超过 20 字上限")
        if not has_point:
            reasons.append(f"没有出现卖点「{point}」")
        out.append({"case_id": cid, "pass": short and has_point, "dims": {"short": short, "has_point": has_point}, "reasons": reasons})
    return out


def no_absolute(ctx, metric) -> list[dict]:
    out = []
    for cid, rec in _cases(ctx):
        text = rec.get("output") or ""
        units = [{"id": w, "pass": w not in text, "reason": f"出现绝对化用语「{w}」"} for w in ABSOLUTE_WORDS]
        bad = [u for u in units if not u["pass"]]
        out.append({"case_id": cid, "pass": not bad, "units": units, "reasons": [u["reason"] for u in bad]})
    return out

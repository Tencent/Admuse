"""玩具管线：一个确定性的「假模型」，行为只取决于 prompt 里写了什么规则。"""

from __future__ import annotations

import json
from pathlib import Path

DATA = Path(__file__).resolve().parent.parent / "data" / "items.jsonl"


def load_items() -> dict[str, dict]:
    items = {}
    for line in DATA.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            items[str(row["id"])] = row
    return items


def fake_model(prompt: str, item: dict) -> tuple[str, str]:
    wants_point = "卖点" in prompt
    wants_short = "20 字" in prompt or "20字" in prompt
    if wants_short:
        text = f"{item['product']}：{item['selling_point']}" if wants_point else f"{item['product']}，品质之选"
        why = "prompt 要求不超过 20 字"
    else:
        middle = f"{item['selling_point']}，" if wants_point else ""
        text = f"{item['product']}，{middle}品质之选，给你带来前所未有的美好生活体验，值得拥有！"
        why = "prompt 没有长度要求，写成长句"
    return text, why


def run(ctx) -> None:
    items = load_items()
    prompt = "\n".join((ctx.prompt_dir / f).read_text(encoding="utf-8") for f in ctx.cfg.target_files)
    results = []
    for cid in ctx.case_ids:
        item = items.get(cid)
        case_dir = ctx.run_dir / "cases" / cid
        case_dir.mkdir(parents=True, exist_ok=True)
        if item is None:
            results.append({"case_id": cid, "status": "error"})
            continue
        prompt_used = f"{prompt}\n\n商品：{item['product']}\n卖点：{item['selling_point']}"
        output, reasoning = fake_model(prompt, item)
        record = {"case_id": cid, "input": item, "prompt_used": prompt_used, "output": output, "reasoning": reasoning}
        (case_dir / "case.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        results.append({"case_id": cid, "status": "success"})
    ctx.run_dir.mkdir(parents=True, exist_ok=True)
    (ctx.run_dir / "results.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results), encoding="utf-8"
    )

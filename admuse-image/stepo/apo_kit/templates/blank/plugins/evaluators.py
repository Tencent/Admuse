"""【evaluator 模板】需要写代码才能判的尺放这里；能直接映射已有 jsonl 的尺用 `type: jsonl`，不用写代码。

函数签名：func(ctx, metric) -> list[dict]，每个 dict 是一条归一化记录：

    {"case_id": "123",
     "pass": True | False | None,          # None = 没测出结果，不进分母
     "score": 0.8,                         # 可选
     "dims": {"format": True, "content": False},           # 可选：子维度（apo.yaml 里 dimensions）
     "units": [{"id": "3", "pass": False, "reason": "..."}],  # 可选：失败单元（review: units 时用）
     "reasons": ["人话理由"]}                # 审查员会看到

metric 是 apo.yaml 里那把尺的配置（metric.id / metric.dimensions ...）。
"""

from __future__ import annotations

import json


def quality(ctx, metric) -> list[dict]:
    raise NotImplementedError("实现 quality 尺：读 ctx.run_dir 下的产物，逐 case 返回记录")


def generated(ctx, metric) -> list[dict]:
    """示例：case 目录里有产物文件就算成功产出。"""
    out = []
    for cid in ctx.case_ids:
        path = ctx.run_dir / "cases" / cid / "case.json"
        ok = path.is_file() and bool(json.loads(path.read_text(encoding="utf-8")).get("output"))
        out.append({"case_id": cid, "pass": ok, "reasons": [] if ok else ["没有产物"]})
    return out

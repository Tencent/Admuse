"""【轨迹收集 python 模板】声明式 trajectory.yaml 够用时不需要这个文件。

两种用法（apo.yaml 的 trajectory 段）：

1. spec + python：`python: plugins/collector.py:enrich`
   声明式先收一遍，再交给 enrich(traj, ctx) 补字段（例如要拼接多个文件、算派生字段）。

2. 只有 python：`python: plugins/collector.py:collect`
   collect(ctx, case_id) 自己读文件，返回归一化轨迹；返回 None 表示该 case 没有轨迹。

归一化轨迹结构（apo_trajectory.v1）：
    {"case_id": "...",
     "inputs":  {名字: 值},
     "steps":   [{"name": "planner", "editable": True, "input": ..., "output": ..., "reasoning": ..., "extra": {}}],
     "outputs": {名字: 值},
     "images":  [{"role": "output|target|reference|other", "label": "图1", "path": "/abs/path.jpg"}],
     "catalog": {名字: 简短值}}
"""

from __future__ import annotations

import json


def enrich(traj: dict, ctx) -> dict:
    return traj


def collect(ctx, case_id: str) -> dict | None:
    path = ctx.run_dir / "cases" / case_id / "case.json"
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    return {
        "case_id": case_id,
        "inputs": {"request": record.get("input")},
        "steps": [
            {
                "name": "planner",
                "editable": True,
                "input": record.get("prompt_used"),
                "output": record.get("output"),
                "reasoning": record.get("reasoning"),
                "extra": {},
            }
        ],
        "outputs": {"final": record.get("output")},
        "images": [],
        "catalog": {"request": str(record.get("input"))[:200]},
    }

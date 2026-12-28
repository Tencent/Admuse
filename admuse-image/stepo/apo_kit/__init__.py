"""apo-kit：通用 prompt 自动优化框架（失败审查 → 机制聚类 → 一次改 prompt → 噪声闸门 → 因果归因 → 高密度压缩）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

__version__ = "0.2.0"


def compress_system_prompt(
    config_path: str | Path | None = None,
    *,
    parent_version: str | None = None,
    slug: str | None = None,
    max_iterations: int = 8,
    execute_evals: bool = True,
    record_to_state: bool = True,
) -> dict[str, Any]:
    """统一打包的高密度系统指令压缩 SDK 接口（`apo-system-prompt-compression` Skill）：
    - 支持任意任务场景（由 `apo.yaml` 动态注入任务、管线、指标与契约）与 APO 任意阶段（早期无 MR-SAR、中期、二次压缩）；
    - 自动提取该阶段截止的 KEEP 获胜机制、lessons.md 因果沉淀、REVERT 禁忌与（若已到达）MR-SAR 归因报告；
    - 强制执行离线契约完整性与反过拟合六大红线审计（`audit_prune_alignment`）；
    - 当 `execute_evals=True` 时，自动并行跑满全量复测、按真实失败轮次收集多模态轨迹与证据图片、基于 Best-so-far 基底回溯 Parent 原文微调，并结合 ~2.0pp 噪声参考自主判停。
    """
    import json
    from .config import Config, find_config
    from .lineage import Lineage
    from .prune import run_agent_driven_compression

    cfg = Config(find_config(config_path))
    lineage = Lineage(cfg)
    state_path = cfg.workspace / "loop_state.json"
    loop_state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}

    res = run_agent_driven_compression(
        cfg,
        lineage,
        loop_state,
        parent=parent_version,
        base_slug=slug,
        max_iterations=max_iterations,
        execute_missing_evals=execute_evals,
        record_to_state=record_to_state,
    )
    if record_to_state:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(loop_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return res


__all__ = ["__version__", "compress_system_prompt"]

"""【runner 模板】给定 prompt 版本和 case 列表，跑一遍你的管线，把产物写到 ctx.run_dir。

apo.yaml 里 `runner.type: python` + `runner.target: plugins/runner.py:run` 时调用。
如果你的管线已经有命令行入口，更简单的做法是 `runner.type: command`，不用写这个文件。

ctx 上可用的字段（apo_kit.runner.RunContext）：
    ctx.version      本次评测的 prompt 版本名
    ctx.prompt_dir   该版本目录（里面是 target.files 列的文件）
    ctx.case_ids     本次要跑的 case 列表
    ctx.split        split 名（pilot / full ...）
    ctx.run_dir      管线产物目录（evaluator 与 trajectory.yaml 里的 {run_dir}）
    ctx.cfg.env      .env + shell 环境变量
"""

from __future__ import annotations


def run(ctx) -> None:
    raise NotImplementedError(
        "在 plugins/runner.py 里接上你的管线：读 ctx.prompt_dir 下的 prompt，"
        "对 ctx.case_ids 逐个生成，产物写到 ctx.run_dir"
    )

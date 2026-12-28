# 01 · 零成本 30 秒体验（ASC + MR-SAR + Prune 闭环）

> **不调用任何大模型、生图服务或外部评测。** 全部是本地确定性计算，用来验证框架代码流程是否跑得通。

```bash
cd examples/01_quickstart_mock
APO_LLM_BACKEND=mock bash scripts/run_quickstart.sh
```

脚本会自动完成 `check → loop → ridge-attr → prune`，最后打印 `✅ 零成本闭环通过：ASC → MR-SAR → Prune`（约 40 秒）。

## 三个阶段的顺序

| 阶段 | 命令 | 在验证什么 | 主要产物 |
|---|---|---|---|
| **ASC** | `apo-kit loop --rounds 2 --local` | 自适应步幅控制器按实测净增益/误伤比缩放编辑距离预算；失败样本审查、机制聚类、单步改写、复测闸门、KEEP/REVERT 判决、经验沉淀 | `state/lineage.json`、`state/lessons.md`、`workspace/loop_state.json` |
| **MR-SAR** | `apo-kit ridge-attr --run-factor-analysis --no-eval` | 多脊段级归因、DiffHunk 切分、消融规划、归因裁定与归档（`--no-eval` 只复用已有评测结果，不触发新管线） | `state/factor_analysis/` 下 6 份报告 |
| **Prune** | `apo-kit prune --run-compression --no-eval --no-record --max-iters 1` | 结构感知压缩、条款—自检 1:1 绑定、离线契约与反过拟合审计（`--no-eval` 离线模式） | `prompts/*_structprune*/prompt.md` |

`--no-record` 让 Prune 不改写 `lineage.json` / `lessons.md`，因此三阶段彼此独立、可重复运行。

## 停止条件（`workspace/STOP` 优雅停止约定）

与长期无人值守实验的约定一致：**`workspace/STOP`**。

- 脚本启动时将 `workspace/STOP` 置为未激活状态，结尾写入 `STOP` 表示闭环完成；
- 若要长跑，`apo-kit loop --rounds 0` 会一直跑到 `touch workspace/STOP` 才在当前步后优雅退出；
- 也可用 `APO_QUICKSTART_ROUNDS=5 bash scripts/run_quickstart.sh` 调整轮数。

## 为什么零成本

`scripts/verify_zero_cost.py` 在每次运行末尾做 **24 项断言**，静态 + 日志双重证明没有外部调用：

- `runner.type: python` → `plugins/runner.py` 是一个确定性「假模型」，只根据 prompt 里的规则产出文案；
- 所有 `evaluators` 为本地 `python` / `jsonl`，`plugins/*.py` 不含任何网络库或子进程调用；
- `llm.backend: mock` → reviewer / cluster / optimizer / judge / verifier 全部由 `apo_kit` 内置 mock 函数返回，不发请求；`base_url` / `api_key` 为空；
- MR-SAR 与 Prune 均带 `--no-eval` → 不触发新评测管线；
- 运行日志中不允许出现外部 URL、任务提交或命令执行的痕迹。

想接真实模型时参考 `docs/BACKENDS.md`（与本示例无关）。

## 关于边界行为

本示例是**流程烟囱测试（flow smoke test）**，不是精度复现：玩具任务的 baseline 与冠军之间只有 1 个 DiffHunk，因此 MR-SAR 的 2×2 / LOO 消融矩阵为空（`_default_ablation_specs` 在 `len(hunks) <= 1` 时正确返回空）；Prune 在 `offline_only` 模式下也会如实报告 toy prompt 过于简单导致的「机制锚点缺失 / 自检绑定未达标」。这些都是框架的预期边界行为，不影响闭环验证 —— 真实多章节任务会产出完整的消融矩阵与压缩稿。

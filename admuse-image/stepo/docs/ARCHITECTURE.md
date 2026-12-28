# ARCHITECTURE · 闭环状态机与数据流

`apo-kit` 的外循环是一个显式状态机（`apo_kit/loop.py`）。每一步的产物都落盘在 `workspace/` 与 `state/` 下，可整体删除重跑；`state/lineage.json` 与 `state/lessons.md` 是跨轮持久化的谱系与历史经验。

## 1. 常规一轮（Regular round）

```text
Choose → Baseline/Analysis run → Review → Catalog → Cluster
       → Packet → Optimize(ASC + 内嵌结构重组) → Pilot gate → Full gate(R repeats)
       → Judge(KEEP / REVERT) → Verifier(写 lessons.md)
```

| 阶段 | 负责模块 | 输入 → 输出 |
|---|---|---|
| Choose | `chooser.py` | `lineage.json` 的候选池 → 本刀 parent |
| Eval | `runner.py` + `metrics.py` | `apo.yaml` 声明的 runner/evaluators → 每个 case 的通过位、子维度、失败原因 |
| Review | `review.py` | 失败 case 的轨迹 → 逐案诊断 JSON（`reviews/<cid>.json`） |
| Catalog / Cluster | `catalog.py`、`cluster.py` | 逐案诊断 → `catalog.md`、`clusters.md`（机制大类 + 结构/推理顺序/跨尺隔离建议） |
| Packet | `packet.py` | 当前 prompt + 复测失败表 + 机制聚类 + 近期 REVERT 的修好/误伤对账 + ASC 编辑距离预算 → optimizer 输入包 |
| Optimize | `optimizer.py`、`scope_controller.py` | packet → 一个候选 prompt（在不新增输出键的前提下于优化器内完成章节重组、推理顺序重排与规则修饰，写 `candidate.json`；ASC 连续停滞触发 `escape-reset` 时仅调整步幅预算） |
| Gate | `gate.py` | 多次全量复测均值 → 是否过闸、是否触底否决 |
| Judge | `judge.py` | 多指标均值 + 护栏 → KEEP / REVERT |
| Verifier | `verifier.py` | 本刀结果 → `state/lessons.md` 单节经验（同版本覆盖写，不追加） |

### 复测失败表（本轮的，不是跨轮累积）

每个候选 prompt 独立评测 `R` 次（`gate.full.repeats`，默认 3）。只有在至少 `⌈2R/3⌉` 次重复中都失败的样本才进入**本轮的复测失败表**：

- 它针对**当前候选 prompt** 现算，候选一换就重新生成；
- 不跨轮沿用、不累积，因此不是长期记忆；
- 目的是不让一次性采样噪声被当成系统性机制缺陷。

优化器只读这张聚合后的表与聚类机制，不直接读原始逐案产物（信息瓶颈，降低按题特化的风险）。真正跨轮累积的是 `state/lessons.md` 与 `state/lineage.json` 的 `history`。

## 2. 停滞分支（MR-SAR）

连续 REVERT、步幅预算收缩到底、且帕累托前沿上出现 ≥2 座互不支配的 KEEP 冠军时，常规回路挂起：

```text
回溯两座冠军到共同 parent
  → 切出两段 diff：D1 (parent → 冠军 A)、D2 (冠军 A → 冠军 B)
  → 把 diff 切成 DiffHunk，按机制归成 2~5 组
  → 规划模块提出 3~8 个候选版本（2×2 组合 + LOO 剥离 + 可选微创补丁）
  → 复用/补测各版本 → 四类因果定性（协同绑定 / 正向驱动 / 刚性护栏 / 负向连带）
  → 锁定集 H_lock 交给压缩阶段
```

实现见 `apo_kit/multi_ridge.py`，方法论见 `docs/skill_multi_ridge_attribution/SKILL.md`。代码对消融总数有上限（默认 8 组）、严格去重、断点续跑复用已存规划，避免组合爆炸。

## 3. 压缩分支（Prune）

`apo_kit/prune.py`：把散落补丁合并成一条从头到尾读一遍即可执行的流程 → 每条规则配一条对应的终检自检项 → 在任何付费评测之前做离线契约与反过拟合审计 → 若主尺回退则定向恢复条款并删除等长冗余，守住长度上限。审计的任务专属禁用词由 `apo.yaml` 的 `anti_overfit` 按配置加载，核心包不内置任何业务词表。

## 4. 停止条件

`Loop.stop_requested()` 检测 `workspace/STOP` 文件：

- `apo-kit loop --rounds N`：跑完 N 次判决后结束；
- `apo-kit loop --rounds 0`：一直跑，直到 `touch workspace/STOP`，在当前步后优雅退出；
- 压缩后连续 REVERT 达到 `scope_control.post_compress_stop_reverts` 时，代码会自动写入 `STOP`。

## 5. 后端无关

`llm.py` 统一 LLM 调用，`agent.py` 负责 Coding Agent CLI 执行器。框架支持 `backend: llm`（标准 OpenAI 兼容 API）与 `backend: command`（把 packet 交给外部 CLI 写文件）。详见 `docs/BACKENDS.md`。**框架本身的任务逻辑不绑定任何特定厂商**；`APO_LLM_BACKEND=mock` 时全部走内置 mock 函数，用于离线流程验证。

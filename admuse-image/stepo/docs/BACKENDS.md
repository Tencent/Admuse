# BACKENDS · 模型后端与成本可控

`apo-kit` 把「框架逻辑」与「谁来生成文本」完全分开：`llm.py` 是统一接口，`agent.py` 是外部 CLI 执行器。任务逻辑不绑定任何厂商。

## 三种 backend

### 1. `mock`（零成本，默认用于流程验证）

```bash
export APO_LLM_BACKEND=mock
apo-kit loop --rounds 2
```

`apo_kit/llm.py` 在 `backend == "mock"` 时不发请求，改由各模块提供的 mock 函数返回结果：

| 角色 | mock 来源 |
|---|---|
| 逐案审查 / 聚类 | `review.py`、`cluster.py` 内置的确定性诊断 |
| 单步改写 | `optimizer.py::_mock_llm_output` |
| KEEP/REVERT 裁定 | `judge.py::_heuristic_keep` |
| 压缩改写 | `prune.py` 内置的 single-pass 压缩 mock |
| MR-SAR 归因规划 | `multi_ridge.py::_mock_plan` |

配合 `runner.type: python`（确定性假模型）与 `--no-eval`，全流程不产生任何模型、生图或外部评测调用。见 `examples/01_quickstart_mock/`。

### 2. `llm`（标准 OpenAI 兼容 API）

```yaml
llm:
  backend: openai
  base_url: ${APO_LLM_BASE_URL}
  api_key: ${APO_LLM_API_KEY}
  model: ${APO_LLM_MODEL}
  timeout_s: 900
```

任何 OpenAI 兼容端点均可（自建网关、云厂商、本地 vLLM 等）。凭据只从环境变量读取，仓库里不放任何地址或密钥。

### 3. `command`（单通无工具纯文本 CLI 后端，等价于单次 LLM 调用）

```yaml
optimizer:
  backend: command
  model: <your model>
  command: "cursor-agent -p --mode ask --model {model} --output-format text"
```

当希望通过外部 CLI（如 `cursor-agent`）路由到尚未在自有 HTTP API Key 中开通的模型时，框架将所有角色（`optimizer`、`cluster`、`verifier`、`chooser`、`multi_ridge`、`pruning`）统一约束为**等价于单次 LLM 调用的纯文本输入/输出模式（Toolless Single-Pass Text-In / Text-Out）**：
1. **100% 上下文内联**：外层 Python 代码在组包阶段将所有参考文件（Parent Prompt 全文、历史经验、复测失败表、MR-SAR 归因报告、逐案规划与审查明细等）100% 内联进 stdin 输入包；
2. **强制禁用工具与沙箱隔离**：`apo_kit/agent.py::_enforce_toolless_cursor_agent` 自动注入 `--mode ask --trust --allowed-tools ""` 与 `--exclude-tools` 并在空沙箱目录 `/tmp/apo_empty_agent_sandbox` 下运行，严禁 Agent 自行读写工作区或调用 Shell；
3. **结构化纯文本/增量补丁解析**：模型直接输出 `<<<PATCH <file>>>>`（`<<<<<<< SEARCH ... ======= ... >>>>>>> REPLACE` 增量替换块）或 `<<<FILE <file>>>>` 加上 `<<<CANDIDATE>>>` JSON 块，由 `apo_kit/optimizer.py` 解析落盘并执行确定性的 `validate_candidate` 校验（不变量、编辑距离预算、反过拟合六红线等），与 `backend: llm` 100% 同构。

## 角色级异构模型路由

不同角色对模型能力的要求差别很大，可以在 `apo.yaml` 里分别配置，把成本压在真正需要的地方：

| 角色 | 调用频次 | 建议 |
|---|---|---|
| `review` | 每个失败 case 一次，量大 | 高性价比 / 多模态小模型 |
| `cluster` | 每轮一次 | 中等模型 |
| `optimizer` | **每轮仅一次** | 旗舰推理模型（最值得花钱） |
| `judge` | 每轮一次 | 中等模型 |
| `verifier` | 每轮一次 | 中等模型 |

示例：

```yaml
review:   {backend: llm, model: <fast-model>, workers: 8}
cluster:  {backend: llm, model: <mid-model>}
optimizer:{backend: llm, model: <frontier-model>}
judge:    {backend: llm, model: <mid-model>}
verifier: {backend: llm, model: <mid-model>}
```

## 成本可控清单

- **0-token 确定性层**：轨迹归一、复测失败表、逐案修好/误伤多数票对账、DiffHunk 切分、编辑距离、离线契约与防泄漏审计，全部纯 Python，不花模型钱。
- **r1 闸口**：`gate.full.r1.mode` 让明显没有增益的候选在第一次全量后就 REVERT，不浪费剩余复测。
- **复测次数可配**：`gate.full.repeats`（默认 3）与 `gate.full.parallel_repeats` 按噪声水平权衡。
- **消融预算封顶**：`multi_ridge.mr_max_ablations`（默认 8 组）+ 严格去重 + 断点续跑复用，避免组合爆炸。
- **压缩修复稿上限**：`pruning` 的 `max_fail_retries` / `max_iters` 限制反复修补次数。
- **线上推理 token 永久下降**：Prune 压缩后的 prompt 直接降低每次生产请求的上下文长度。
- **离线验证**：`--no-eval` 与 `APO_LLM_BACKEND=mock` 让 CI / 代码走读 / 审稿复现都不产生费用。

## 分布式执行（可选）

`executor.remote_phases` + `executor.remote_step` 允许把评测类阶段交给另一个进程或机器执行（框架自带重试与断点续跑）。开源版不包含任何特定集群的提交脚本；需要时把 `remote_step` 指向自己的执行器即可。

# CONFIGURATION · `apo.yaml` 字段全解

一个 `apo-kit` 项目就是一个目录：`apo.yaml` + `task/`（任务描述与角色规则）+ `data/`（样本切分）+ `plugins/`（runner / evaluators）+ `prompts/<version>/`（被优化的 prompt 版本）+ 运行期生成的 `workspace/` 与 `state/`。

`examples/01_quickstart_mock/apo.yaml` 是一份可直接运行的最小完整配置。

## 顶层

| 段 | 作用 |
|---|---|
| `project` | `name`、`workspace`（运行产物）、`state`（谱系与经验，跨轮持久化） |
| `task_prompts` | 指向 `task/*.md`：task / pipeline / metrics / constraints / review_focus / 各角色规则 |
| `target` | `versions_dir`（prompt 版本目录）、`baseline_version`、`files`（待优化文件）、`invariants`（必须保留的字符串） |
| `dataset.splits` | `pilot` / `full` 等切分文件 |
| `runner` | 一次评测怎么跑 |
| `metrics` + `evaluators` | 指标定义与逐案判定方式 |
| `trajectory` | 轨迹归一规格（`trajectory.yaml`） |
| `llm` | 统一 LLM 设置 |
| `review` / `cluster` / `optimizer` / `verifier` | 各角色后端与参数 |
| `gate` | 小样本闸口与全量复测次数 |
| `scope_control` | ASC 步幅参数 |
| `pruning` / `multi_ridge` / `loop` | 分支触发与预算上限 |

## runner（评测入口）

```yaml
runner:
  type: python            # python | command | external
  target: plugins/runner.py:run
  output_dir: "{workspace}/runs/{run_id}/pipeline"
```

- `python`：加载 `target` 指定的可调用对象，把 `RunContext` 传进去。**零成本示例用这个**（`plugins/runner.py` 是确定性假模型）。
- `command`：跑一条 shell 命令（真实任务接自己的评测管线）。
- `external`：复用已跑完的管线输出目录，不重跑。

`done_marker` 可指定「已完成」标记文件，避免重复跑。

## metrics / evaluators

```yaml
metrics:
  - id: quality
    role: primary          # primary | guardrail | observe
    evaluator: quality
    dimensions: [short, has_point]
    review: full
evaluators:
  quality:
    type: python           # python | jsonl
    target: plugins/evaluators.py:quality
```

- `primary`：判决看的主尺；`guardrail`：`veto_below` / `full_max_drop_pp` 触底由代码直接否决；`observe`：只记录不参与判决。
- evaluator 可以是 `python` 函数或 `jsonl` 声明式路径（`case_id` / `pass` / `dims` / `units` / `reasons` / `skip_if`）。

## llm（零成本关键）

```yaml
llm:
  backend: ${APO_LLM_BACKEND:-mock}   # mock | openai | ...
  base_url: ${APO_LLM_BASE_URL:-}
  api_key: ${APO_LLM_API_KEY:-}
  model: ${APO_LLM_MODEL:-example-model}
```

`APO_LLM_BACKEND=mock` 时 `apo_kit/llm.py` 不发任何请求，改由调用方提供的 mock 函数生成结果；`base_url` / `api_key` 留空即可。各角色还可在自己的配置段里单独覆盖 `backend` / `model`（角色级异构模型路由，见 `BACKENDS.md`）。

## gate（抗噪）

```yaml
gate:
  pilot: {split: pilot, enabled: true}
  full: {split: full, repeats: 2}
```

- `full.repeats = R`：每个候选独立评测 R 次，KEEP/REVERT 看多次均值而非单次。
- 复测失败表只保留在 ≥ `⌈2R/3⌉` 次重复中都失败的样本，滤掉采样噪声。

## scope_control（ASC 步幅）

```yaml
scope_control:
  enabled: true
  mode: edit_lr
  lr_init: 0.60
  lr_min: 0.03
  lr_max: 0.85
  lr_expand: 1.25
  lr_shrink: 0.5
  lr_deadband_pp: 1.0
  lr_escape_stall: 4
  post_compress_stop_reverts: 8   # 压缩后连续 REVERT 达此数自动写 STOP
```

编辑距离学习率 `d_t = E_t / |P_t|`；KEEP 且增益真实则放大预算，误伤比过高 / 主尺回退 / 护栏触发则收缩，四类条件都不满足时保持不变。

## pruning / multi_ridge / loop

```yaml
pruning:
  enabled: false           # 是否允许 loop 内自动触发压缩；也可显式跑 apo-kit prune
  mode: after_factor_analysis
  trigger_stall: 2
  trigger_bloat_chars: 35000
  initial_target_ratio: 0.50
  # 任务专属敏感词（核心包不内置）：
  # anti_overfit:
  #   forbidden_terms_file: ./task/forbidden_terms.json
multi_ridge:
  mr_max_ablations: 8      # 消融实验组数上限，防组合爆炸
loop:
  retry_sleep_s: 0
  max_consecutive_errors: 3
```

## 常用 CLI

```bash
apo-kit init my_project --template blank
apo-kit check                          # 静态检查配置、路径、插件、system prompt 拼装
apo-kit loop --rounds 3 --local        # 连续跑 3 次判决；--rounds 0 = 直到 workspace/STOP
apo-kit status                         # 谱系与循环状态
apo-kit ridge-attr                     # 多脊诊断报告
apo-kit ridge-attr --run-factor-analysis --no-eval
apo-kit prune --run-compression --no-eval --no-record
```

`--no-eval` 表示「只汇总/复用已有评测结果，不触发新管线运行」，是离线验证与省成本的关键开关。

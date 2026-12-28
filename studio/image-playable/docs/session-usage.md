# Session 模型用量与费用记录

## 数据表

位置：会话索引库 `<data_root>/state/session_index.db`

表：`session_usage`，每个 session 一行。

| 字段 | 含义 |
|---|---|
| `session_id` | 会话 ID |
| `user_id` | 用户 ID |
| `total_input_tokens` | 输入 token 总数 |
| `total_output_tokens` | 输出 token 总数 |
| `total_cache_read_tokens` | 缓存读取 token 总数 |
| `total_tokens` | 输入 + 输出 token 总数 |
| `total_cost_cny` | 按 `config/model_pricing.json` 计算的 CNY 费用总和 |
| `total_cost_usd` | provider 明确返回的美元费用总和（保留审计） |
| `cost_available` | 是否至少有一次调用可按配置计算费用 |
| `cost_complete` | 是否所有调用都有可用价格 |
| `cost_unavailable_calls` | 没有可用价格配置/无法计算的调用次数 |
| `calls` | 模型调用次数 |
| `model_details` | 按 `kind:model` 聚合的 JSON |
| `token_details` | 每次调用明细 JSON 数组 |
| `updated_at` | 最后更新时间 |

## 记录来源

- 主 Agent LLM：CodeBuddy CLI `result.usage`
- 生图：`image_generate` 回执里的 `usage` / token 明细
- 视觉理解：`vision_analyze` 返回的 `usage`
- 费用：按 `config/model_pricing.json` 的单价实时计算 CNY；provider 自带的
  `cost_usd` 仅保留审计，不参与 CNY 汇总。

费用由 `config/model_pricing.json` 按实际 usage 实时计算；没有配置价格的模型
不会臆造，对应调用计入 `cost_unavailable_calls`，`cost_complete` 保持 0。

## 计价配置

文件：`config/model_pricing.json`

当前已配置（含腾讯云 TokenHub 人民币计价与 OpenAI 美元回退计价）：

- TokenHub 对话/多模态：`hy4`、`hy4-flash`、`glm-5.4`、`deepseek-v4-pro`、`kimi-k3.1-pro`、`minimax-m4`、`hy-vision-2.0-instruct`
- TokenHub 生图：`hy-image-v3.5-preview`、`hidream-image-o1-1.5`、`hidream-image-o1-1.5-edit`、`seedream-image-v5.5`、`minimax-image-h3`
- OpenAI 兼容回退：`gpt-4o`、`gpt-4o-mini`、`gpt-image-1`、`dall-e-3`

修改配置后无需改代码，记录下一次调用时自动读取最新文件。

## 管理页展示

管理页「公共会话」表按 session 展示 `Token`、`费用`、`创建时间`、`最后活跃`；活跃度面板同时展示 DAU、Token 用量、费用三条趋势曲线；
Prompt 单元格的 hover `title` 包含完整首条 prompt、创建时间和最后活跃时间。
费用不完整时显示 `*`，hover 可看到缺失费用调用次数。

## 查询

接口：

```text
GET /api/chat/sessions/{session_id}/usage
```

直接查库：

```bash
sqlite3 <data_root>/state/session_index.db \
  "select session_id,total_tokens,total_cost_cny,cost_complete,calls from session_usage;"
```

`model_details` 示例：

```json
{
  "llm:hy4": {
    "kind": "llm",
    "model": "hy4",
    "calls": 1,
    "input_tokens": 72023,
    "output_tokens": 192,
    "cache_read_tokens": 35777,
    "total_tokens": 72215,
    "cost_cny": 0.145000,
    "cost_usd": 0.0,
    "cost_available": true
  },
  "image:hy-image-v3.5-preview": {
    "kind": "image",
    "model": "hy-image-v3.5-preview",
    "calls": 1,
    "input_tokens": 60,
    "output_tokens": 196,
    "total_tokens": 256,
    "cost_cny": 0.250000,
    "cost_usd": 0.0,
    "cost_available": true
  }
}
```

`token_details` 保留每次调用的 `usage` 原始 JSON，包括 image token 的
`input_tokens_details` / `output_tokens_details` 等 provider 字段。

## 历史数据补价

接入计价配置前已经记录的 `session_usage` 可以执行一次重算：

```python
from server.agent.session_index import SessionIndex
SessionIndex().reprice_usage()
```

只重算 `cost_cny` / `model_details` / `token_details[].pricing`，不修改 token、
模型、时间或 provider 的 `cost_usd` 审计字段。

## 管理页：用户级消费

`GET /api/admin/stats/usage?from=YYYY-MM-DD&to=YYYY-MM-DD&granularity=month|day`
（admin 权限）按用户汇总：

- `sessions_created` / `sessions_active`：`chat_sessions.created_at` 与 `last_activity`
- `chat_requests`：`t_user_events(chat_send)`（users.db；测试模式 AUTH_DISABLED 时为 0）
- `calls` / `input_tokens` / `output_tokens` / `cache_read_tokens` / `total_tokens`：
  `session_usage.token_details[].at` 逐次调用
- `cost_cny` / `cost_usd` / `cost_complete` / `cost_unavailable_calls`：按
  `model_pricing.json` 计算，缺少价格的调用计入 unavailable

返回 `periods`（月或日）、`period_totals`（分时段汇总）和 `users[]`
（每人 `totals` + 有数据时段的 `periods`）。前端 `admin.html` 的「用户消费」面板
支持本月/上月/近 3 月/近 6 月/今年/自定义，按月或按日，点击用户行展开分时段明细。

回归：`python3 tests/test_usage_report.py`（或 `pytest tests/test_usage_report.py`）。

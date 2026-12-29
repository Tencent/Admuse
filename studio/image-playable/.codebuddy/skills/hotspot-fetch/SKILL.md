---
name: hotspot-fetch
description: 当日热点获取与合规判定。从热点中台拉取事件，做确定性的涉政/灾难/过期/重复过滤，再逐批判定可借势度，产出 events.jsonl / analysis.jsonl 与体检指标。当用户说今天有什么热点、哪些热点能用或不能用、更新热点、重新判定、这件事能不能借势时使用。不负责类目映射与选题卡（交给 hotspot-map）。
scope: project
entry-scripts:
  - hotspot.py
---

# 热点获取与判定

目标：在**任何模型调用之前**把不可用的事件剔除干净，再让模型判断「能不能借势」。
顺序不能颠倒——确定性过滤是护栏，模型是第二道筛子。

## 热点链路四条（本技能是第一环）

| 环节 | 脚本 | 说明 |
|---|---|---|
| ① 拉取 + 确定性过滤 | `hotspot.py pull` | 涉政/灾难/过期/重复先剔掉 |
| ② 可借势判定 | `hotspot_judge.py` | LLM 判能不能借，写 `analysis.jsonl` |
| ③ 类目映射 | `hotspot_map.py` | 事件 → 库内真实叶子类目（见 `references/hotspot-map.SKILL.md`） |
| ④ 爆点解析 | `hotspot_insight.py` | 事实/机制/符号 → 创意方案（见 `references/hotspot-insight.SKILL.md`） |

本技能负责 ①②；③④ 已有独立脚本，流程文档在 `references/` 下。

## 本平台执行约束

- 所有动作通过 `run_skill_script` 调 `hotspot.py` 完成，不要用 Bash 直接跑 python。
- 拉取是**唯一付费动作**（热点中台 500 次 / 24 小时，单次最多 200 条）。
  没有明确需求时不要反复 `pull`；先 `status` 看有没有当日快照。
- 脚本输出是 JSON（stdout）；诊断信息在 stderr，不要当成结果解析。
- 热点数据是平台自产，不在集中仓库；目录由 `DR_HOTSPOT_ROOT` 决定。

## 1. 先看现状

```bash
run_skill_script(skill="hotspot-fetch", script="hotspot.py", args=["status"])
```

返回最近 7 天的 `n_events` / `n_analysis` / `verdicts`。若当日已有快照且
`n_analysis > 0`，直接汇报，不要重新拉取。

需要看配额余量时：

```bash
run_skill_script(skill="hotspot-fetch", script="hotspot.py", args=["quota"])
```

## 2. 拉取并过滤

```bash
run_skill_script(skill="hotspot-fetch", script="hotspot.py",
                 args=["pull", "--total", "200", "--incremental"], timeout=120)
```

**关于「为什么当天能有 300 多条」**：上游单次硬上限是 200 条，但 DR 是
**每小时拉一次并累加**（`--incremental`）。实测 DR 历史快照的首现小时分布：
00:00 首现 57–74 条，之后每小时新增 8–25 条，一天累积到 251–391 条。

所以正确的用法是让 `--incremental` 跑成小时级定时任务，而不是一次拉 300。
首次（当天还没快照）不带该参数；之后每次带上，只增不减，已判定结论不丢失。

`pull` 内部按固定顺序执行，顺序不可调整：

```
① 上游 get_hot_events（按 heat 降序，单次 ≤200）
② 归一化：补 title / summary / signal_id / heat_percentile / valid_window
③ 确定性硬阻断：涉政、军事、灾难、医疗功效、金融承诺、无 URL、过期
④ 同事件多词条去重 → 近似重复去重
⑤ 增量合并（--incremental 时按 event_id 合并，记录 first/last_seen_hour）
⑥ 写 events.jsonl + manifest.json（n_fetched = 当日池总量，n_new = 本次新增）
```

阻断是**不可推翻**的：`manifest.blocked` 里记了每个事件被拦的原因，
汇报时如实说明「拦了多少、为什么」，不要试图为某条事件辩解。

## 3. 判定可借势度

```bash
# 同步跑（事件少于 ~50 条时够用）
run_skill_script(skill="hotspot-fetch", script="hotspot.py",
                 args=["judge", "--batch", "5", "--parallel", "3"], timeout=280)

# 事件多时后台跑，再用 judge-status 轮询
run_skill_script(skill="hotspot-fetch", script="hotspot.py",
                 args=["judge", "--submit"], timeout=30)
run_skill_script(skill="hotspot-fetch", script="hotspot.py",
                 args=["judge", "--judge-status"], timeout=30)
```

判定模型默认 **hy4-flash**（可通过 `TOKENHUB_HOTSPOT_MODEL` / `DR_JUDGE_MODEL` 覆盖，也可切换至 `hy4`、`glm-5.4` 等推理模型）。若使用推理模型，
`reasoning_content` 与 `content` 共用 `max_tokens`，因此批量必须 ≤6，否则
JSON 数组会被截断。脚本已按批量自动放大 `max_tokens`，失败批会自动补跑（最多 3 轮）。

判定结果写 `analysis.jsonl`，只含 `{event_id, borrowable, block_reasons, confidence}`。

## 4. 返回给用户的格式

```text
日期：<YYYYMMDD>（快照来源：existing / new）
拉取：本次 <n_fetched> 条，当日池共 <n_pool> 条（新增 <n_new>）
拦下：<n_blocked> 条（涉政 <x> / 灾难 <x> / 缺字段 <x> / 过期 <x>）
去重：<n_duplicated> 条
待判定：<n_borrowable_candidates> 条
判定：可借势 <n_borrowable> / 阻断 <n_blocked>
配额：剩余 <remaining>/<total>
```

数字必须逐字来自脚本返回，不要估算。拦截原因要能对上 `manifest.blocked`。

## 5. 失败处理

| 错误码 | 含义 | 动作 |
|---|---|---|
| `E04` | 无快照 | 先 `pull` |
| `E05` | 上游不可达 / 配额耗尽 / 鉴权失败 | 如实说明，不重试超过一次 |

- `DEEP_RESEARCH_HOTPAT_TOKEN` 未配置时 `pull` 会返回 E05 并提示；
  不要假装拉取成功。

### 配置上游凭据

令牌按以下顺序解析，任何一环命中即可，**不需要重启服务**：

1. `DEEP_RESEARCH_HOTPAT_TOKEN` 环境变量（部署脚本注入）
2. `~/.config/adcreative/hotpat.token`（后台页 `/ops/hotspot` 写入，600 权限）
1. 环境变量 `HOTSPOT_UPSTREAM_TOKEN`（或 `DEEP_RESEARCH_HOTPAT_TOKEN`）及 `HOTSPOT_UPSTREAM_URL`
2. `~/.config/adcreative/hotpat.token`（后台页写入，600 权限）

```bash
# 查看当前令牌来源（绝不回显明文）
python hotspot.py token

# 写入 / 清除令牌（同时验证可用性，只调只读配额接口）
python hotspot.py token --set <PAT> --check
python hotspot.py token --set ""
```

- 上游返回条数少于 `--total` 属正常（当天热点就那么多），不是错误。

## 6. 合规红线

1. 涉政、军事、灾难、医疗功效、金融承诺的事件**一律不进入创意链路**。
2. 阻断由确定性规则完成，模型无权推翻；不要因为「这条热度很高」就放行。
3. 热度只用于排序，不能作为「会火 / 会爆」的证据。
4. 没有 URL 或来源的事件不可引用为事实。

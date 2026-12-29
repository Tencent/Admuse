---
name: hotspot-map
description: 热点到爆款库类目的映射。把已判定为可借势的事件匹配到库内真实叶子类目，给出相关度、六维支撑与可执行的借势动作。当用户说这条热点能落到哪个类目、库里有货吗、出选题卡、换个类目再试试时使用。不负责拉取与判定（交给 hotspot-fetch），也不负责创意解析（交给 hotspot-insight）。
scope: project
entry-scripts:
  - hotspot.py
  - hotspot_map.py
---

# 热点 → 类目映射

目标：把「一条热点」落到「爆款库里真实存在的叶子类目」，并说明**凭什么**能落过去。

## 本平台执行约束

- 映射只处理**已判定为可借势**的事件；阻断事件不进映射。
- 类目只能来自库内真实叶子，**不得自造或拼接层级**。
- 数字只能来自工具：`relevance`、`base_score` 都是工具产出，不得自行改大。
- `base_score` 只是库内六维重合，**不是投放效果证据**。

## 1. 前置检查

```bash
run_skill_script(skill="hotspot-map", script="hotspot.py", args=["status"])
```

确认当日 `n_analysis > 0`。没有判定结果时先走 `hotspot-fetch` 的 judge。

## 2. 执行映射

```bash
# 全量（37 条可借势事件约 15 分钟）
run_skill_script(skill="hotspot-map", script="hotspot_map.py",
                 args=["--date", "YYYYMMDD"], timeout=280)

# 先试 3 条验证效果
run_skill_script(skill="hotspot-map", script="hotspot_map.py",
                 args=["--limit", "3"], timeout=280)
```

内部流程（四步，顺序不可调）：

```
① 路由（LLM）：事件 → 最多 10 个 L1 + 商业词 + 视觉元素 + 六维意图
② 词面召回：命中 L1 的叶子里做加权匹配（叶子 6x / 类目 4x / 路径 2x / 样例 1.2x）
③ 六维短名单：按画像分排序 + 词面并集补齐（上限 20 个候选）
④ 精选（LLM）：候选 + 画像 → 0–3 个类目 + relevance + 支撑维度 + 借势动作
⑤ 融合校验：分歧 ≥2 档保留规则值并标「待复核」；缺可审计支撑的候选被丢弃
```

## 3. 读结果

```bash
run_skill_script(skill="hotspot-map", script="hotspot_map.py",
                 args=["--read", "YYYYMMDD"])
```

每条事件返回：

| 字段 | 含义 |
|---|---|
| `matches[].category_key` | 库内真实叶子类目 |
| `matches[].relevance` | 0.5 / 0.7 / 0.9 三档（已与规则分融合） |
| `matches[].action` | 具体借势动作（改什么文案、用什么场景） |
| `matches[].support_dims` | 哪几个维度支撑这个匹配 |
| `matches[].profile_refs` | 引用了画像里的哪几条证据 |
| `needs_review` | 模型与规则分歧 ≥2 档，需要人工确认 |
| `status` | `mapped` / `no_match` |

## 4. 与用户的沟通格式

```text
事件：<标题>
类目：<N> 个
  · <类目路径>  相关度 <0.9/0.7/0.5>  [待复核]
    借势：<action>
    支撑：<support_dims>
无匹配：<事件> —— 库内没有符合标准的类目（宁缺毋滥，不硬凑）
```

## 5. 失败处理

| 错误 | 含义 | 动作 |
|---|---|---|
| `E03` | 没有类目映射结果 | 先跑本技能的映射 |
| `no_match` | 库内确实没有合适类目 | 如实说明，可换类目或走迁移链路 |
| LLM 429 | 额度耗尽 | 如实说明，不重试刷额度 |

## 6. 红线

1. **不得跨类目复用**：`reuse` 语义未实现，只能做同类目内的匹配。
2. **不得把 base_score 说成效果**：它只是库内素材的六维重合度。
3. **不得自造类目**：只能从候选里选，不能拼接层级。
4. **no_match 不硬凑**：库内没货就是没货，不能为了出结果降标准。

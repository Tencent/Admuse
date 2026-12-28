---
name: hotspot-insight
description: 爆点解析：把热点拆成有来源的事实、爆点机制、可复用符号与视觉边界，再落到已映射类目的借势链和 0–3 个差异化创意方案，产出可被模板铸造消费的 brief。当用户说解析这条热点、把它变成创意方案、这个热点怎么借、给几个不同角度时使用。不负责类目映射（交给 hotspot-map），也不负责生成图（交给模板铸造）。
scope: project
entry-scripts:
  - hotspot_insight.py
---

# 爆点解析

目标不是写更多文案，而是让**每个判断有依据、每个方案有商品逻辑**。

## 本平台执行约束

- 只对**已判定可借势、且已有类目映射**的事件做解析；两者缺一不可。
- 类目必须是该事件映射结果里的，不能另选。
- 事实只能引用 `trusted=true` 的来源；**评论不能证明事件事实**。
- 禁止任何效果承诺（会爆 / 保证有效 / 提升 CTR）。

## 1. 前置检查

```bash
# 看哪些事件已经映射成功
run_skill_script(skill="hotspot-map", script="hotspot_map.py",
                 args=["--read", "YYYYMMDD"])
```

取一个 `status=mapped` 的事件与其 `matches[0].category_key`。

## 2. 执行解析

```bash
run_skill_script(skill="hotspot-insight", script="hotspot_insight.py",
                 args=["--event", "<event_id>", "--category", "<category_key>"],
                 timeout=280)
```

内部两阶段，顺序不可颠倒：

**阶段 1：共享证据**（确定性材料 + LLM）

```
输入：事件原文 + 判定 + 已映射类目 + 带 source_id 的可信来源包
产出：facts / mechanisms / symbols / visual_elements / uncertainties / evidence_gaps
```

**阶段 2：类目借势链**（LLM）

```
输入：阶段 1 的事实/机制/符号 + 已确认类目
产出：0–3 个差异化 brief（角度、锚点、人群、情绪、场景、卖点、必含、规避）
```

## 3. 纪律（违反即被系统拒收）

| 规则 | 校验点 |
|---|---|
| 事实必须引用可信来源 | `evidence_refs` 只允许 `trusted=true` |
| 评论不能当事实 | `comment:*` 不在可信集合里 |
| 推断不能写成事实 | 机制/符号必须带 `uncertainty` |
| 没看图不能声称看过 | `visual_elements.kind` 禁 `observed` |
| 没评论不能说「网友都说」 | 材料里 `has_comments=false` 时禁止 |
| 禁效果承诺 | `BANNED_CLAIMS` 命中即拒 |
| 方案锚点要可追溯 | `anchor_refs` 只能引用已成立的事实/符号 |
| 方案类目不能改 | `category_key` 必须等于给定类目 |

## 4. 读结果

```bash
# 列表
run_skill_script(skill="hotspot-insight", script="hotspot_insight.py", args=["--list"])
# 全文
run_skill_script(skill="hotspot-insight", script="hotspot_insight.py", args=["--get", "<insight_id>"])
```

返回结构：

```json
{
  "facts": [{"id": "fact:1", "text": "...", "evidence_refs": ["ev-title"], "support": "supported"}],
  "mechanisms": [{"kind": "contrast", "text": "...", "uncertainty": "medium", "basis_refs": ["fact:1"]}],
  "symbols": [{"text": "2.5秒倒计时", "meaning": "关键时刻", "transferable_to": ["篮球鞋场景海报"]}],
  "visual_elements": [{"text": "...", "kind": "text_described"}],
  "briefs": [{
    "id": "brief:1", "title": "关键一步",
    "angle": "以「2.5秒」作为顶部视觉线索...",
    "anchor_refs": ["fact:3", "symbol:1"],
    "scene": ["接球起步", "上篮实战"],
    "status": "executable"
  }],
  "brief_errors": []
}
```

## 5. 与用户的沟通格式

```text
事件：<标题> × <类目>
事实：<N> 条（来源：标题/摘要/映射）
机制：<N> 条（对比 / 情绪 / 身份 / 场景 / 符号 / 新颖 / 实用）
符号：<N> 个，可迁移到 <类目>
方案：<N> 个
  · <标题>：<角度一句话>
    锚点：<fact:x, symbol:y>
证据缺口：<缺什么、补了会不会改变结论>
```

## 6. 失败处理

| 错误 | 含义 | 动作 |
|---|---|---|
| `E02` | 事件未判定为可借势 | 先走判定，或换事件 |
| `E03` | 该事件没有类目映射 | 先走 `hotspot-map` |
| `E01` | 类目不在映射结果里 | 从 `allowed` 里选一个 |
| 校验未通过 | 模型输出违反纪律 | 系统会自动带错误重试一次；仍失败则如实报错，不硬凑 |

## 7. 红线

1. **不把推断当事实**：机制、符号、视觉元素都是假设，必须标不确定性。
2. **不编造数据**：数字只能来自来源包，来源没有就不写。
3. **不承诺效果**：只能说「可以这样借势」，不能说「这样会爆」。
4. **不跨类目**：方案必须落在给定类目上。
5. **证据缺口要如实说**：`evidence_gaps` 里的项要转述给用户，不能隐藏。

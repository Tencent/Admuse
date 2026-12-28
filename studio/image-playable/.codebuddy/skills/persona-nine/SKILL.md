---
name: persona-nine
description: 人群个性化商品九图：同一个商品按 1–5 个目标人群，各做一套九图，每套的卖点、首图钩子、场景人物和文案都针对该人群。适用于用户要按人群、按不同受众定制商品九图；普通商品九图、单图或多图使用 ad-ecommerce-set。
scope: project
media: image
studio: image
media-scripts: []
entry-scripts:
  - persona_nine.py
---

# 人群个性化九图（persona nine）

同一个商品，先分析目标人群并为每个人群写一张策略卡，再为每个人群各规划、生成一套九图。
策略与规划由你按本技能的参考资料亲自完成；生图、看图、落盘和展示全部使用本平台工具。

## 工具

- 只使用 `image_generate`、`vision_analyze`、`download_url`、`show_media`、`open_result_view`、`ask_user_question`、`run_skill_script`、`Write`/`Read`。
- **不要调用 `persona_nine_plan` / `persona_nine_generate` / `persona_nine_advance` / `persona_nine_status` / `persona_nine_node_result` / `persona_nine_cancel`**：那是旧引擎桥接，本技能不再依赖。
- 确定性校验只经 `run_skill_script(skill="persona-nine", script="persona_nine.py", args=[...])` 执行，结果从 stdout 解析 JSON；不要读脚本源码。

## 参考资料

- [references/strategy.md](references/strategy.md)：人群策略卡的推荐方法、字段与硬约束（第 2 步必读）
- [references/nine-plan.md](references/nine-plan.md)：单人群九图规划规则与 `plan.json` 格式（第 3 步必读）
- [references/judge_match_visual.md](references/judge_match_visual.md)：只看画面的盲配评测（第 5 步可选）
- `planning.md`、`judge_match.md`、`judge_score.md`、`design.md`：详细规划规则与设计说明，排查细则时再读

## 写入路径

- 中间产物：`/workspace/work/persona-nine/`（`strategy.json`、`<persona_id>/plan.json`、`<persona_id>/preview.png`）
- 交付图：`/workspace/outputs/persona-nine/<persona_id>/G1.png` … `G9.png`
- 不写 `/data`、`/group`、其他会话目录或项目仓。

## 技能边界

- 只做商品九图（每个人群 9 张独立 1:1 图）。单图、多图或普通九图建议改用 `ad-ecommerce-set`。
- 需要商品资料：至少商品名和真实卖点；商品照强烈建议 1–5 张（决定商品外观保真）。没有商品照时可以按文字设计外观，但交付时必须说明「外观按文字描述设计，非实物复刻」。
- 人群数量 1–5 个。用户给了人群时以用户描述为准；没给时由你按 `strategy.md` 推荐，不默认 3 个。
- 不做活动、节日营销内容。

## 流程

### 1. 理解商品

- 从本轮消息与附件读取商品名、卖点、规格、品牌、商品照、目标人群和补充说明；缺商品名或卖点时用 `ask_user_question` 问一次。
- 有商品照时用一次 `vision_analyze`（≤8 张）确认商品可见事实：颜色、材质、形状、Logo 与包装文字、每张图拍到的面。
- 用户给了爆款九宫格样例时，记作 `layout_reference`，只参考版式和格子分工。

### 2. 人群策略卡

- 按 `references/strategy.md` 的四步方法（读信号 → 列候选 → 筛选 → 排序）亲自产出策略 JSON，用 `Write` 写到 `/workspace/work/persona-nine/strategy.json`。
- 本平台没有爆款模板召回：信号只来自用户给的商品资料和商品照，没有的类别跳过；`template_hint` 可省略。
- 用户指定人群时 `personas` 数量、顺序与用户一致，`candidates` 为空数组。
- 校验（不通过只改 `strategy.json` 再校验）：

```text
run_skill_script(skill="persona-nine", script="persona_nine.py",
                 args=["check-strategy", "--spec", "/workspace/work/persona-nine/strategy.json", "--strict"])
```

用户指定了 N 个人群时加 `"--personas-count", "N"`。

- 向用户展示每张卡的人群名、购买理由、画面标识（人物 / 场景 / 道具 / 色调）、首图钩子和与其他人群的区别。用户没说「直接生成」时，用 `ask_user_question` 确认一次（选项如「确认生成」「调整人群」）；超时按当前策略卡继续并在回复中说明。

### 3. 每个人群的九格规划

- 按 `references/nine-plan.md` 为每个人群写 `/workspace/work/persona-nine/<persona_id>/plan.json`；其他人群的 `differentiator` 与 `visual_signature` 是本组必须避开的画面。
- 逐个校验，不通过只改 plan 再校验，不触发生图：

```text
run_skill_script(skill="persona-nine", script="persona_nine.py",
                 args=["check-plan", "--spec", "/workspace/work/persona-nine/persona_1/plan.json", "--strict"])
```

### 4. 生成与落盘

- 按人群依次生成：每个人群的 9 格在**同一批并发**发出 9 次 `image_generate`（平台单会话并发上限 10，不要把多个人群混成一批）：

```text
image_generate(prompt="<cell.prompt>", input_images=<cell.refs>, size="1:1")
```

  `refs` 为空时省略 `input_images`。
- 每张返回后立刻落盘为该格交付图：

```text
download_url(url="<image_url>", filename="G<cell>.png", dest_dir="/workspace/outputs/persona-nine/<persona_id>")
```

- **方形验收（必做）**：回执里的 `actual_width` 与 `actual_height` 必须相等（差距 ≤2%）。网关对 `size="1:1"` 这类比例字符串不一定照做，实测会返回竖图或横图。不是方形时，对**这一格**用像素尺寸重试一次：`size="1536x1536"`（仍要带同样的 `input_images`），最多重试 1 次，仍不是方形就如实报告该格尺寸不对，不要悄悄交付。
- 看回执：`ok=false` 或 `image_valid=false` 记为失败格；`reference_applied=false`（`fallback_used=true`）表示商品照未真正参与生成，如实报告。同一格最多重试 1 次，仍失败就标记该格，不无限重试、不重复提交。
- 某个人群整体失败时只标记该人群，其余人群照常继续。

### 5. 质检与展示（每个人群各一次）

```text
run_skill_script(skill="persona-nine", script="persona_nine.py",
                 args=["preview", "--dir", "/workspace/outputs/persona-nine/persona_1",
                       "--out", "/workspace/work/persona-nine/persona_1/preview.png"])
vision_analyze(images=["/workspace/work/persona-nine/persona_1/preview.png"], prompt="<质检要求>")
run_skill_script(skill="persona-nine", script="persona_nine.py",
                 args=["show", "--dir", "/workspace/outputs/persona-nine/persona_1"])
show_media(rows=<上一步 stdout 的 rows>, title="<人群名> · 人群九图")
```

- 质检只看一次内部预览，检查：商品是否与商品照同一 SKU、遮住文字后能否看出本组人群、文字是否有错字乱码、是否触碰 `taboos`。问题只报告，不自动重生成。
- 可选：有 2 个以上人群且都已完成时，可把各人群 `preview.png` 打乱顺序后按 `references/judge_match_visual.md` 做一次只看画面的盲配，报告配对是否正确。
- `show` 返回 `missing_cells` 非空时照实展示已有格位，并说明缺哪几格。

## 交付

按人群顺序汇报，每个人群一段：

- 人群名与一句话区别、画面标识
- 九格分工与文案（有字格逐字列出）
- 生成结果：成功格数、失败格位与原因、`reference_applied` 情况
- 质检结论（通过或具体问题）

交付文件在 `/workspace/outputs/persona-nine/<persona_id>/G1–G9.png`；画布只用于展示，不另交付拼图。
九格已经由 `show_media` 上了画布，**不要再对单张 `G<n>.png` 或 `preview.png` 调用 `open_result_view`**，否则画布上会多出重复的单图。

## 调整与重做

- 用户想换人群或改某个人群：更新 `strategy.json` 中对应卡片，只为受影响的人群重新规划、校验、生成和展示；其他人群不重跑。
- 用户点名某个人群的某几格重做：只重写这些格的 prompt（先 `check-plan`），只为这些格调用 `image_generate`，覆盖原 `G<n>.png` 后重新 `preview` / `show` 一次。
- 失败的人群或格位如实说明，不要把失败说成成功，不要用普通九图冒充人群九图。

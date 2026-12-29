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
策略与规划由你按本技能的参考资料亲自完成；确定性校验、生图、看图、落盘和展示支持独立模式与 AdCreativeBuddy MCP 双模式。

> 定位路径：本 `SKILL.md` 所在目录为 `SKILL_DIR`；外层 `admuse-image` 技能包根目录为 `BUNDLE_DIR`（即 `SKILL_DIR/../..`）。

## 运行模式与工具适配（支持独立模式 + AdCreativeBuddy MCP 双模式）

| 能力 | 独立模式（CodeBuddy / Cursor / Claude Code / Codex，默认） | AdCreativeBuddy MCP 模式（宿主已挂载时自动优先） |
|---|---|---|
| **看图理解 / 预览质检** | 宿主 Agent 原生多模态读图能力 | `mcp__adcreativebuddy-tools__vision_analyze`（≤8 张） |
| **生图（1:1 独立图，T2I / 参考图 I2I）** | 1) **默认首选（零 Key）**：直接使用宿主 Agent 自带生图/改图工具；<br>2) **回退路径（无内置 Key）**：若宿主无自带生图工具或不支持参考图 I2I，**先检查环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**；若均未设置，**停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`**；仅在已配置后调用 `python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --prompt ... --aspect-ratio 1:1 [--ref ...] --output ... --json` | `mcp__adcreativebuddy-tools__image_generate` + `download_url` 落盘 |
| **确定性校验与预览脚本** | 直接通过 Bash 运行 `python3 "$SKILL_DIR/scripts/persona_nine.py" ...`，从 stdout 解析 JSON | `mcp__adcreativebuddy-tools__run_skill_script`（`skill="persona-nine"`, `script="persona_nine.py"`） |
| **九图展示与交付** | 磁盘保存 `./outputs/persona-nine/<persona_id>/G1.png`–`G9.png` + 预览 `./work/persona-nine/<persona_id>/preview.png`，直接在对话中列出本地路径与结构 | 调用一次 `mcp__adcreativebuddy-tools__show_media`（`rows` 取自 `persona_nine.py show`） |

- 确定性校验脚本直接运行即可，不要将源码读入上下文。

## 参考资料

- [references/strategy.md](references/strategy.md)：人群策略卡的推荐方法、字段与硬约束（第 2 步必读）
- [references/nine-plan.md](references/nine-plan.md)：单人群九图规划规则与 `plan.json` 格式（第 3 步必读）
- [references/judge_match_visual.md](references/judge_match_visual.md)：只看画面的盲配评测（第 5 步可选）
- `planning.md`、`judge_match.md`、`judge_score.md`、`design.md`：原始规则设计记录，排查规则来源时再读

## 写入路径

- 中间产物：`./work/persona-nine/`（`strategy.json`、`<persona_id>/plan.json`、`<persona_id>/preview.png`）
- 交付图：`./outputs/persona-nine/<persona_id>/G1.png` … `G9.png`（若设置了 `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 则同步至该目录）
- 仅在 AdCreativeBuddy Studio 会话内可使用 `/workspace/work/persona-nine/` 与 `/workspace/outputs/persona-nine/` 逻辑路径；独立运行一律使用当前工作区相对路径。

## 技能边界

- 只做商品九图（每个人群 9 张独立 1:1 图）。单图、多图或普通九图建议改用 `ad-ecommerce-set`。
- 需要商品资料：至少商品名和真实卖点；商品照强烈建议 1–5 张（决定商品外观保真）。没有商品照时可以按文字设计外观，但交付时必须说明「外观按文字描述设计，非实物复刻」。
- 人群数量 1–5 个。用户给了人群时以用户描述为准；没给时由你按 `strategy.md` 推荐，不默认 3 个。
- 不做活动、节日营销内容。

## 流程

### 1. 理解商品

- 从本轮消息与附件读取商品名、卖点、规格、品牌、商品照、目标人群和补充说明；缺商品名或卖点时一次性问齐（MCP 模式下可用 `ask_user_question`）。
- 有商品照时用宿主原生读图能力（或一次 `vision_analyze`，≤8 张）确认商品可见事实：颜色、材质、形状、Logo 与包装文字、每张图拍到的面。
- 用户给了爆款九宫格样例时，记作 `layout_reference`，只参考版式和格子分工。

### 2. 人群策略卡

- 按 `references/strategy.md` 的四步方法（读信号 → 列候选 → 筛选 → 排序）亲自产出策略 JSON，写入 `work/persona-nine/strategy.json`。
- 信号只来自用户给的商品资料和商品照，没有的类别跳过；`template_hint` 可省略。
- 用户指定人群时 `personas` 数量、顺序与用户一致，`candidates` 为空数组。
- 校验（不通过只改 `strategy.json` 再校验）：

```bash
python3 "$SKILL_DIR/scripts/persona_nine.py" check-strategy \
  --spec work/persona-nine/strategy.json --strict
```

用户指定了 N 个人群时加 `--personas-count N`（MCP 模式下可通过 `run_skill_script` 执行）。

- 向用户展示每张卡的人群名、购买理由、画面标识（人物 / 场景 / 道具 / 色调）、首图钩子和与其他人群的区别。用户没说「直接生成」时，先向用户确认一次（「确认生成」或「调整人群」）。

### 3. 每个人群的九格规划

- 按 `references/nine-plan.md` 为每个人群写 `work/persona-nine/<persona_id>/plan.json`；其他人群的 `differentiator` 与 `visual_signature` 是本组必须避开的画面。
- 逐个校验，不通过只改 plan 再校验，不触发生图：

```bash
python3 "$SKILL_DIR/scripts/persona_nine.py" check-plan \
  --spec work/persona-nine/persona_1/plan.json --strict
```

### 4. 生成与落盘

- 按人群依次生成：每个人群的 9 格可并发生成（单批并发上限建议 ≤9，不要把多个人群混成一批）：
  - **宿主内置生图工具或 MCP `image_generate`（首选，零 Key）**：传入 `prompt=<cell.prompt>`、`input_images=<cell.refs>`（`refs` 为空时省略）、`size="1:1"`，落盘为 `outputs/persona-nine/<persona_id>/G<cell>.png`。
  - **独立 CLI 回退**（仅在确认 `TOKENHUB_API_KEY` 或 `OPENAI_API_KEY` 已配置后运行；未配置则先停止并提示用户 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`）：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<cell.prompt>" --aspect-ratio 1:1 \
  --ref "<cell.refs[0]>" \
  --output outputs/persona-nine/persona_1/G1.png --json
```

  （`refs` 为空时省略 `--ref`；多张参考图可重复传 `--ref`。）

- **方形验收（必做）**：回执里的 `actual_width` 与 `actual_height` 必须相等（差距 ≤2%）。若不是方形，对该格用像素尺寸 `1536x1536`（保留原参考图）重试最多 1 次，仍不是方形就如实报告该格尺寸不对，不要悄悄交付。
- 看回执：`ok=false` 或 `image_valid=false` 记为失败格；`reference_applied=false`（`fallback_used=true`）表示商品照未真正参与生成，如实报告。同一格最多重试 1 次，仍失败就标记该格，不无限重试、不重复提交。
- 某个人群整体失败时只标记该人群，其余人群照常继续。

### 5. 质检与展示（每个人群各一次）

```bash
python3 "$SKILL_DIR/scripts/persona_nine.py" preview \
  --dir outputs/persona-nine/persona_1 \
  --out work/persona-nine/persona_1/preview.png

python3 "$SKILL_DIR/scripts/persona_nine.py" show \
  --dir outputs/persona-nine/persona_1
```

- 用宿主原生读图能力（或 MCP `vision_analyze`）对 `work/persona-nine/<persona_id>/preview.png` 查看一次，检查：商品是否与商品照同一 SKU、遮住文字后能否看出本组人群、文字是否有错字乱码、是否触碰 `taboos`。问题只报告，不自动重生成。
- 独立模式直接在对话中汇报交付路径与九格结构；MCP 模式调用一次 `show_media(rows=<stdout.rows>, title="<人群名> · 人群九图")`，不要再对单张 `G<n>.png` 或 `preview.png` 调用 `open_result_view`。
- 可选：有 2 个以上人群且都已完成时，可把各人群 `preview.png` 打乱顺序后按 `references/judge_match_visual.md` 做一次只看画面的盲配，报告配对是否正确。
- `show` 返回 `missing_cells` 非空时照实展示已有格位，并说明缺哪几格。

## 交付

按人群顺序汇报，每个人群一段：

- 人群名与一句话区别、画面标识
- 九格分工与文案（有字格逐字列出）
- 生成结果：成功格数、失败格位与原因、`reference_applied` 情况
- 质检结论（通过或具体问题）

交付文件在 `./outputs/persona-nine/<persona_id>/G1.png`–`G9.png`（不另交付拼图作为投放图）。

## 调整与重做

- 用户想换人群或改某个人群：更新 `strategy.json` 中对应卡片，只为受影响的人群重新规划、校验、生成和展示；其他人群不重跑。
- 用户点名某个人群的某几格重做：只重写这些格的 prompt（先 `check-plan`），只为这些格重新生图并覆盖原 `G<n>.png`，再重新 `preview` / `show` 一次。
- 失败的人群或格位如实说明，不要把失败说成成功，不要用普通九图冒充人群九图。

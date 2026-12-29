---
name: nine-grid-ad-replica
display_name: 九图爆款复刻
description: >-
  把一张 3×3 参考九宫格广告作为整图理解，按重复组、切图组和独立格规划任务，用用户商品生成九张投放单图；重复组展示复用首格路径，切图组逐格引用切片路径。用于九图爆款复刻、九宫格爆款复刻、九图换品、九宫格换品、多格创意换品；不用于单图广告、视频复刻、纯裁切或其他非生图工作流。
studio: image
version: '3.6.0'
enabled: true
---

# 九图爆款复刻

把参考九宫格整图换成用户商品。参考图只提供版式与结构；计划、生成、物化、一次视觉汇报与交付展示按固定顺序完成。

> 定位路径：本 `SKILL.md` 所在目录为 `SKILL_DIR`；外层 `admuse-image` 技能包根目录为 `BUNDLE_DIR`（即 `SKILL_DIR/../..`）。

## 运行模式与工具适配（支持独立模式 + AdCreativeBuddy MCP 双模式）

| 能力 | 独立模式（CodeBuddy / Cursor / Claude Code / Codex，默认） | AdCreativeBuddy MCP 模式（宿主已挂载时自动优先） |
|---|---|---|
| **看图理解** | 宿主 Agent 原生多模态读图能力 | `mcp__adcreativebuddy-tools__vision_analyze`（1–8 张） |
| **生图（T2I / 多参考图 I2I）** | 1) **默认首选（零 Key）**：直接使用宿主 Agent 自带生图/改图工具；<br>2) **回退路径（无内置 Key）**：若宿主无自带生图工具或不支持多参考图 I2I，**先检查环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**；若均未设置，**停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`**；仅在已配置后调用 `python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --prompt ... --ref ... --aspect-ratio ... --output ... --json` | `mcp__adcreativebuddy-tools__image_generate`（同步，一次一张，参考顺序：商品照 → 锚点图 → 参考合图）+ `download_url` 落盘 |
| **本地脚本** | 直接通过 Bash 运行 `python3 "$SKILL_DIR/scripts/grid_image.py" ...` | `mcp__adcreativebuddy-tools__run_skill_script`（`skill="nine-grid-ad-replica"`, `script="grid_image.py"`） |
| **九图展示与交付** | 磁盘保存 `./outputs/nine-grid-ad-replica/G1.png`–`G9.png` + Pillow 内部预览 `./work/nine-grid-ad-replica/nine-grid-preview.png`，直接在对话中列出本地产物路径与结构表（`plan.show_media.tool` 写 `"local"` 或 `"host_native"` / `"tokenhub_cli"`） | 调用一次 `mcp__adcreativebuddy-tools__show_media`（只读 3×3 `rows`；`plan.show_media.tool` 写 `"mcp__adcreativebuddy-tools__show_media"`） |

## 写入路径

- 最终交付物：`./outputs/nine-grid-ad-replica/`（若设置了 `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 则同步至该目录；仅放 `G1.png`–`G9.png`，不放预览拼图）
- 中间产物：`./work/nine-grid-ad-replica/`（`plan.json`、`anchor.png`、`raw-G*.png`、切片源图、`nine-grid-preview.png`）
- 仅在 AdCreativeBuddy 会话内可使用 `/workspace/outputs/nine-grid-ad-replica/` 与 `/workspace/work/nine-grid-ad-replica/` 逻辑路径；独立运行一律使用当前项目下的相对路径 `outputs/nine-grid-ad-replica/` 与 `work/nine-grid-ad-replica/`。

## 固定规则

- 参考合图只作为一张整图理解，不裁切；逐格位置只用 `r1c1`…`r3c3` 表达。商品照可见事实决定商品外观，不得编造。
- **不会自动把九张单图合成参考合图**：必需用户提供一张 3×3 参考合图。只有分散的 9 张单图时，只问一次并要求提供合图/说明，不自动裁切、不自行拼合。
- 初始生成 = **锚点 1 次生图**（只用商品照）+ **其余每个任务 1 次生图**。`任务 = 单格 | 重复组 | 切图组`；重复组或切图组只占一个任务，不拆成逐格请求。
- 相互独立的任务可以并发调用（单批并发上限建议 ≤10；遇到限流/429 时等待重试，不要重复提交同一任务）。
- 每次生图后先看回执：`image_valid=true` 才算成功；`reference_applied=false`（`fallback_used=true`）表示参考图未真正采用，如实报告；必要时换支持参考图的模型重试一次，不无限重试。
- 磁盘 `outputs/nine-grid-ad-replica/` 恰好有 `G1.png`…`G9.png` 九个 1024×1024 投放文件，不生成用户可见的 `nine-grid.png`。
- 重复组只生成一个变体；磁盘上首格保存源图，其余格位由 `copy` 逐格字节复制为独立投放文件；展示 `rows` 所有组内格位只重复引用首格路径。副本路径不得进入展示 `rows`。
- 切图组只生成一个宽图或高图；`slice` 按行优先顺序逐格产出独立文件，`--out` 逐格列出且互不重复；展示 `rows` 按行优先顺序填各自切片路径。禁止用复制方式产出切图组格位。
- 独立格各自归一化到自身 `outputs/nine-grid-ad-replica/G<n>.png`，展示引用自身路径。
- 每轮交付前只对内部预览 `work/nine-grid-ad-replica/nine-grid-preview.png` 查看一次并汇报结果；不逐格审核、不重复查看、不自动修复。
- 禁止自动修复、自动重生成、本地替换问题图或重做九图。问题只报告；用户明确点名并同意后才定向重生成。
- 本地脚本只运行、不读入上下文：`grid_image.py` 失败即报告并停止，不用临时脚本绕过。

## 输入与停止条件

必需输入：一张 3×3 参考合图、1–5 张真实商品照。缺参考合图或商品照时只问一次并停止；普通单图广告直接停止。

## 进度播报

每个阶段边界发送一条短更新；长任务期间只补一条等待更新，不刷屏：

1. **输入已确认** — 参考合图与商品照已接受。
2. **拆解完成** — 展示九格明细表与分组汇总表，报告任务数、变体数、结构复核摘要、重复图首格与副本路径。
3. **锚点提交** — 锚点生图调用已开始。
4. **锚点结果** — 商品身份核对通过则继续；有实质偏差则报告具体问题、只问一次并停止。
5. **批量提交** — 其余任务的并发生图调用已发出，任务数/变体数已说明。
6. **等待中** — 并发/限流排队时报告等待，不重复提交。
7. **物化完成** — 九个投放文件、重复组副本、切图组切片与内部预览均已完成。
8. **预览视觉结果** — 只查看一次内部预览，报告通过或具体问题，不自行修复。
9. **交付展示** — 列出九格交付路径与重复结构（若有 `show_media` MCP 则调用一次并记录 `display_id` 与逐格状态）。
10. **交付完成** — 九个投放文件、视觉结果与重复结构已发送。
11. **定向重生成** — 仅在用户点名同意后发生，报告获批格位、受影响任务、更新路径、副本刷新与展示更新结果。

## 工作流

### 1. 检查与计划

报告 **输入已确认**。使用宿主原生读图能力（或一次 `vision_analyze`）查看参考合图与商品照（≤8 张），识别每格角色、功能、重复组、切图组、独立格和结构依据；写出 `work/nine-grid-ad-replica/plan.json`（独立模式下 `show_media.tool` 填 `"local"`，MCP 模式下填 `"mcp__adcreativebuddy-tools__show_media"`）。计划字段、两张展示表与提示词形状见 `references/prompt-patterns.md`。

严格校验计划；失败时只修正计划并重跑，不触发生图：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" plan \
  --spec work/nine-grid-ad-replica/plan.json --strict
```

### 2. 锚点图

按 `references/prompt-patterns.md` 的锚点示例调用一次生图，**只用商品照，不传参考合图**，输出到 `work/nine-grid-ad-replica/anchor.png`：

- 宿主有自带生图工具或 MCP `image_generate` 时直接调用并落盘至 `work/nine-grid-ad-replica/anchor.png`（零 Key）。
- 宿主无自带生图工具（或不支持多参考图 I2I）时，**先检查 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**：若未配置则停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`；仅在确认已配置后再运行捆绑 CLI：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<锚点提示词>" --aspect-ratio 1:1 \
  --ref "<商品照1>" --ref "<商品照2>" \
  --output work/nine-grid-ad-replica/anchor.png --json
```

按 `references/product-identity-lock.md` 做继续前所需的商品身份核对；通过则继续，有实质偏差则报告并停止，不自动重生成。

### 3. 批量生成：其余任务

按 `references/prompt-patterns.md` 的并发示例，为**每个剩余任务调用一次**生图，互不依赖的任务可并发执行。参考顺序固定为 **商品照 → 锚点图 `work/nine-grid-ad-replica/anchor.png` → 整张参考合图**；每个变体用提示词中的 `rXcY` 指定目标格位。

独立模式 CLI 示例（单格/重复组首格输出 `raw-G<n>.png`；切图组按对应宽高比输出 `raw-span-<组id>.png`）：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<任务提示词>" --aspect-ratio 1:1 \
  --ref "<商品照1>" --ref work/nine-grid-ad-replica/anchor.png --ref "<参考合图>" \
  --output work/nine-grid-ad-replica/raw-G1.png --json
```

任何一次 `image_valid=false`、`reference_applied=false` 或请求失败，报告具体任务与原因并停止。

### 4. 物化与内部预览

按 `references/local-processing.md` 的 `copy_plan` 和 `slice_plan` 调用脚本。示例：重复组 `[1,5,9]` 共用首格 `outputs/nine-grid-ad-replica/G1.png`，切图组 `[7,8]` 各用独立切片：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" normalize \
  --src work/nine-grid-ad-replica/raw-G1.png --out outputs/nine-grid-ad-replica/G1.png
python3 "$SKILL_DIR/scripts/grid_image.py" copy \
  --spec work/nine-grid-ad-replica/plan.json --group D1 \
  --src outputs/nine-grid-ad-replica/G1.png \
  --out outputs/nine-grid-ad-replica/G5.png --out outputs/nine-grid-ad-replica/G9.png
python3 "$SKILL_DIR/scripts/grid_image.py" slice \
  --spec work/nine-grid-ad-replica/plan.json --group S1 \
  --image work/nine-grid-ad-replica/raw-span-S1.png --cells 7,8 \
  --out outputs/nine-grid-ad-replica/G7.png --out outputs/nine-grid-ad-replica/G8.png
python3 "$SKILL_DIR/scripts/grid_image.py" preview \
  --spec work/nine-grid-ad-replica/plan.json \
  --dir outputs/nine-grid-ad-replica \
  --out work/nine-grid-ad-replica/nine-grid-preview.png
```

归一化、字节复制、切片与内部预览只改变文件形态，不改变画面内容；禁止修补或重绘问题图。报告 **物化完成**。

### 5. 一次预览视觉结果与交付展示

只对内部预览 `work/nine-grid-ad-replica/nine-grid-preview.png` 查看一次，报告 **预览视觉结果**。随后用脚本校验并输出 `rows`：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" show \
  --spec work/nine-grid-ad-replica/plan.json --dir outputs/nine-grid-ad-replica
```

- **独立模式**：直接在对话中给出 `outputs/nine-grid-ad-replica/G1.png`–`G9.png` 本地路径、`work/nine-grid-ad-replica/nine-grid-preview.png` 预览路径与重复结构表。
- **AdCreativeBuddy MCP 模式**：调用一次 `show_media(rows=<stdout.rows>, title="九图爆款复刻")`，记录 `display_id` 与逐格状态。

报告 **交付完成**，给出视觉结果与重复结构，并回复：

```text
九个投放文件（G1–G9）已生成；重复组复用首格画面。
{重复结构，例如 A 画面 4 格、B 画面 4 格、C 独立，共 3 个不同画面。}
投放用 outputs/nine-grid-ad-replica/ 下的 G1.png–G9.png；内部预览图位于 work/nine-grid-ad-replica/nine-grid-preview.png（仅用于校验，不作为投放文件）。
```

### 6. 问题报告与定向重生成

问题只报告 `格位 | 关联任务 | 具体问题 | 影响范围 | 建议动作`，不修改生成图。用户明确点名并同意后，运行：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" regen \
  --spec work/nine-grid-ad-replica/plan.json --cells 3,7 --strict
```

若命中重复组或切图组，先展示整组影响范围与更新路径，再取得明确同意后加 `--confirm-group-scope`。拒绝空名单、全九格和未确认的跨格影响范围。

获批后只为获批任务各发一次生图，复用原商品照、锚点本地图 `work/nine-grid-ad-replica/anchor.png` 和整张参考合图。重复组只重生成首格源图并按 `copy_plan` 刷新副本；切图组重新切片到各独立路径。重新生成一次内部预览并只查看一次，刷新展示；不重建锚点资产、不重做九图、不自动修复。

## 一层参考

- `references/product-identity-lock.md` — 商品事实与提示词不变项。
- `references/prompt-patterns.md` — 计划、结构表、并发请求与展示参数。
- `references/local-processing.md` — 图像处理与交付边界。

## 停止条件

必需输入缺失（含参考合图）、普通单图广告、计划或结构复核不完整、严格校验拒绝、脚本失败、锚点偏差未确认、`image_valid=false` 或 `reference_applied=false` 且无法确认、切图比例偏差 >5%、物化或内部预览失败、问题未获用户定向同意时停止。

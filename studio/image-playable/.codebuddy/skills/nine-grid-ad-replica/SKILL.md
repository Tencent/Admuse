---
name: nine-grid-ad-replica
display_name: 九图爆款复刻
description: >-
  把一张 3×3 参考九宫格广告作为整图理解，按重复组、切图组和独立格规划任务，用用户商品生成九张投放单图；重复组画布复用首格路径，切图组逐格引用切片路径。用于九图爆款复刻、九宫格爆款复刻、九图换品、九宫格换品、多格创意换品；不用于单图广告、视频复刻、纯裁切或其他非生图工作流。
studio: image
version: '3.5.4'
enabled: true
---

# 九图爆款复刻

在 AdCreativeBuddy 中把参考九宫格整图换成用户商品。参考图只提供版式与结构；计划、生成、物化、一次视觉汇报和画布展示按固定顺序完成。

## 运行环境与工具（AdCreativeBuddy 注册名）

- 工作区根：会话 workspace（平台提供 `/workspace` 别名）。输入在 `uploads/` 或 `/workspace/downloads/nine-grid-ad-replica/`，中间件与内部预览在 `/workspace/work/nine-grid-ad-replica/`，投放单图在 `/workspace/outputs/nine-grid-ad-replica/`。
- **生图**：`mcp__adcreativebuddy-tools__image_generate`（同步，一次一张）。
  - `input_images`：1–8 张参考图（workspace 路径 / URL / COS key），参考顺序固定为 商品照 → 锚点图 → 整张参考合图。
  - 返回：`image_url`、`cos_key`、`image_valid`、`reference_applied`、`fallback_used`、`actual_width/height`。
  - **没有** `variants` 数组、`task_id`、`get_task`、`asset_id`：本平台生图是同步返回，锚点图落盘后用 `/workspace/work/nine-grid-ad-replica/anchor.png` 作为后续 `input_images`，不要传 COS key（平台会把 fileKey 临时下载到 `downloads/`）。
- **落盘**：`mcp__adcreativebuddy-tools__download_url`（`url` 或 `file_key` + `filename` + `dest_dir`），把生成图存到 `/workspace/work/nine-grid-ad-replica/`。
- **看图**：`mcp__adcreativebuddy-tools__vision_analyze`（`images` 一次传 1–8 张，prompt 按本 skill 写）。
- **九图展示**：`mcp__adcreativebuddy-tools__show_media`（只读；3×3 `rows`，每格 `{path, kind}`；返回 `display_id` 与逐格状态；不生成、不扣费、不弹确认、不产生用户可见拼图）。
- **脚本**：`mcp__adcreativebuddy-tools__run_skill_script`（`skill="nine-grid-ad-replica"`、`script="grid_image.py"`、`args=[...]`；在会话 workspace 内执行，结果从 `stdout` 解析 JSON）。
- **文件**：`Write` 写 `/workspace/work/nine-grid-ad-replica/plan.json`；`Read` 查看中间结果。

## 写入路径

- 最终交付物：`/workspace/outputs/nine-grid-ad-replica/`（G1.png–G9.png；不放预览拼图）
- 中间产物：`/workspace/work/nine-grid-ad-replica/`（plan.json、锚点图、raw 图、切片源图、预览图）
- 下载的输入物料：`/workspace/downloads/nine-grid-ad-replica/`；用户上传直接读 `uploads/`
- 临时文件：`/tmp/nine-grid-ad-replica/`
- 缓存：`$TMPDIR/nine-grid-ad-replica-cache/`

不要写当前会话工作区之外的其他 user/session 目录或项目仓。脚本通过
`ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` / `ADCREATIVEBUDDY_SKILL_WORK_DIR` 等根目录环境变量定位实际路径；
SKILL 中一律使用上面的 `/workspace/...` 逻辑路径。

## 固定规则

- 参考合图只作为一张整图理解，不裁切；逐格位置只用 `r1c1`…`r3c3` 表达。商品照可见事实决定商品外观，不得编造。
- **平台不会自动把九张单图合成参考合图**：必需用户提供一张 3×3 参考合图。只有分散的 9 张单图时，只问一次并要求提供合图/说明，不自动裁切、不自行拼合。
- 初始生成 = **锚点 1 次 `image_generate`**（只用商品照）+ **其余每个任务 1 次 `image_generate`**。`任务 = 单格 | 重复组 | 切图组`；重复组或切图组只占一个任务，不拆成逐格请求。
- 相互独立的任务放在**同一批并发调用**（平台单会话生图并发上限 10，超限自动排队，排队超时会返回可重试错误；不要重复提交同一任务）。
- 每次生图后先看回执：`image_valid=true` 才算成功；`reference_applied=false`（`fallback_used=true`）表示参考图未真正采用，如实报告；必要时换支持参考图的模型重试一次，不无限重试。
- 磁盘 `/workspace/outputs/nine-grid-ad-replica/` 恰好有 `G1.png`…`G9.png` 九个 1024×1024 投放文件，不生成用户可见的 `nine-grid.png`。
- 重复组只生成一个变体；磁盘上首格保存源图，其余格位由 `copy` 逐格字节复制为独立投放文件；画布所有组内格位只重复引用首格路径。副本路径不得进入画布。
- 切图组只生成一个宽图或高图；`slice` 按行优先顺序逐格产出独立文件，`--out` 逐格列出且互不重复；画布按行优先顺序填各自切片路径。禁止用复制方式产出切图组格位。
- 独立格各自归一化到自身 `/workspace/outputs/nine-grid-ad-replica/G<n>.png`，画布引用自身路径。
- 每轮交付前只对内部预览 `/workspace/work/nine-grid-ad-replica/nine-grid-preview.png` 查看一次并汇报结果；不逐格审核、不重复查看、不自动修复。每轮只调用一次 `show_media`，记录 `display_id` 和逐格状态；状态占位只报告。
- 禁止自动修复、自动重生成、本地替换问题图或重做九图。问题只报告；用户明确点名并同意后才定向重生成。
- 本地脚本只运行、不读入上下文：通过 `run_skill_script` 调用 `grid_image.py`。脚本失败即报告并停止，不用临时脚本绕过。

## 输入与停止条件

必需输入：一张 3×3 参考合图、1–5 张真实商品照。缺参考合图或商品照时只问一次并停止；普通单图广告直接停止。

## 进度播报

每个阶段边界发送一条短更新；长任务期间只补一条等待更新，不刷屏：

1. **输入已确认** — 参考合图与商品照已接受。
2. **拆解完成** — 展示九格明细表与分组汇总表，报告任务数、变体数、结构复核摘要、重复图首格与副本路径。
3. **锚点提交** — 锚点生图调用已开始。
4. **锚点结果** — 商品身份核对通过则继续；有实质偏差则报告具体问题、只问一次并停止。
5. **批量提交** — 其余任务的并发生图调用已发出，任务数/变体数已说明。
6. **等待中** — 平台并发/限流排队时报告等待，不重复提交。
7. **物化完成** — 九个投放文件、重复组副本、切图组切片与内部预览均已完成。
8. **预览视觉结果** — 只查看一次内部预览，报告通过或具体问题，不自行修复。
9. **画布展示** — 一次 `show_media` 已展示九格，重复组复用首格路径，逐格状态已记录。
10. **交付完成** — 九个投放文件与画布已交付，视觉结果与重复结构已发送。
11. **定向重生成** — 仅在用户点名同意后发生，报告获批格位、受影响任务、更新路径、副本刷新与重新展示结果。

## 工作流

### 1. 检查与计划

报告 **输入已确认**。用一次 `vision_analyze` 查看参考合图与商品照（≤8 张），识别每格角色、功能、重复组、切图组、独立格和结构依据；用 `Write` 写 `/workspace/work/nine-grid-ad-replica/plan.json`。计划字段、两张展示表、提示词形状与画布参数见 `references/prompt-patterns.md`。

严格校验计划；失败时只修正计划并重跑，不触发生图：

```text
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["plan", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--strict"])
```

### 2. 锚点图

按 `references/prompt-patterns.md` 的锚点示例调用一次生图，只用商品照，不传参考合图：

```text
image_generate(prompt="<锚点提示词>", input_images=["uploads/front.png", ...])
```

把返回的 `image_url` 落盘为 `/workspace/work/nine-grid-ad-replica/anchor.png`，并记录 `cos_key`：

```text
download_url(url="<image_url>", filename="anchor.png", dest_dir="/workspace/work/nine-grid-ad-replica")
```

按 `references/product-identity-lock.md` 做继续前所需的商品身份核对；通过则继续，有实质偏差则报告并停止，不自动重生成。

### 3. 批量生成：其余任务

按 `references/prompt-patterns.md` 的并发示例，为**每个剩余任务调用一次** `image_generate`，互不依赖的任务放在同一批并发发出。参考顺序固定为 商品照 → 锚点本地图 `/workspace/work/nine-grid-ad-replica/anchor.png` → 整张参考合图；每个变体用提示词中的 `rXcY` 指定目标格位。

```text
image_generate(prompt="<任务1提示词>", input_images=["uploads/front.png", "/workspace/work/nine-grid-ad-replica/anchor.png", "uploads/reference-grid.png"])
image_generate(prompt="<任务2提示词>", input_images=[...])
...
```

每个返回图立即落盘（目标格/首格编号 n；切图组用 `raw-span-<组id>.png`）：

```text
download_url(url="<image_url>", filename="raw-G1.png", dest_dir="/workspace/work/nine-grid-ad-replica")
```

平台并发上限 10；被排队时报告 **等待中**，不要重复提交、不要拆批。任何一次 `image_valid=false`、`reference_applied=false` 或请求失败，报告具体任务与原因并停止。

### 4. 物化与内部预览

按 `references/local-processing.md` 的 `copy_plan` 和 `slice_plan` 调用脚本。示例：重复组 `[1,5,9]` 共用首格 `/workspace/outputs/nine-grid-ad-replica/G1.png`，切图组 `[7,8]` 各用独立切片：

```text
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["normalize", "--src", "/workspace/work/nine-grid-ad-replica/raw-G1.png", "--out", "/workspace/outputs/nine-grid-ad-replica/G1.png"])
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["copy", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--group", "D1", "--src", "/workspace/outputs/nine-grid-ad-replica/G1.png", "--out", "/workspace/outputs/nine-grid-ad-replica/G5.png", "--out", "/workspace/outputs/nine-grid-ad-replica/G9.png"])
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["slice", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--group", "S1", "--image", "/workspace/work/nine-grid-ad-replica/span-r1.png", "--cells", "7,8", "--out", "/workspace/outputs/nine-grid-ad-replica/G7.png", "--out", "/workspace/outputs/nine-grid-ad-replica/G8.png"])
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["preview", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--dir", "/workspace/outputs/nine-grid-ad-replica", "--out", "/workspace/work/nine-grid-ad-replica/nine-grid-preview.png"])
```

归一化、字节复制、切片与内部预览只改变文件形态，不改变画面内容；禁止修补或重绘问题图。报告 **物化完成**。

### 5. 一次预览视觉结果与画布交付

只对内部预览查看一次，报告 **预览视觉结果**。随后用脚本输出 `rows`，调用一次 `show_media`：

```text
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["show", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--dir", "/workspace/outputs/nine-grid-ad-replica"])
show_media(rows=<上一步 stdout 中的 rows>, title="九图爆款复刻")
```

记录 `display_id` 与逐格状态。审核中、生成中或未就绪只如实报告，不重复调用、不修复、不重生成。

报告 **交付完成**，给出视觉结果与重复结构，并回复：

```text
九个投放文件（G1–G9）已生成，并已放入 3×3 画布；重复组复用首格图片。
{重复结构，例如 A 画面 4 格、B 画面 4 格、C 独立，共 3 个不同画面。}
投放用 /workspace/outputs/nine-grid-ad-replica/ 下的 G1–G9；画布只用于展示，不另交付拼图。
```

### 6. 问题报告与定向重生成

问题只报告 `格位 | 关联任务 | 具体问题 | 影响范围 | 建议动作`，不修改生成图。用户明确点名并同意后，运行：

```text
run_skill_script(skill="nine-grid-ad-replica", script="grid_image.py",
                 args=["regen", "--spec", "/workspace/work/nine-grid-ad-replica/plan.json", "--cells", "3,7", "--strict"])
```

若命中重复组或切图组，先展示整组影响范围与更新路径，再取得明确同意后加 `--confirm-group-scope`。拒绝空名单、全九格和未确认的跨格影响范围。

获批后只为获批任务各发一次 `image_generate`，复用原商品照、锚点本地图 `/workspace/work/nine-grid-ad-replica/anchor.png` 和整张参考合图。重复组只重生成首格源图并按 `copy_plan` 刷新副本，画布仍只引用首格路径；切图组重新切片到各独立路径。重新生成一次内部预览并只查看一次，再调用一次 `show_media` 刷新画布；不重建锚点资产、不重做九图、不自动修复。

## 一层参考

- `references/product-identity-lock.md` — 商品事实与提示词不变项。
- `references/prompt-patterns.md` — 计划、结构表、并发请求与画布展示。
- `references/local-processing.md` — 图像处理与交付边界。

## 停止条件

必需输入缺失（含参考合图）、普通单图广告、计划或结构复核不完整、严格校验拒绝、脚本失败、锚点偏差未确认、`image_valid=false` 或 `reference_applied=false` 且无法确认、切图比例偏差 >5%、物化或内部预览失败、画布调用失败、问题未获用户定向同意时停止。

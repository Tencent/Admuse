# 提示词模式

## 目录
- 计划字段与结构表
- 锚点 + 任务并发生成
- 提示词形状
- 展示交付
- 定向重生成

编写计划、结构表、提示词、展示交付或定向重生成请求时读取本文件。

## 计划字段与结构表

`grid_image.py plan` 校验计划并返回任务数、生图任务计数、磁盘投放路径、重复组复制计划、切图组切片计划和 `show_media.rows`。计划示例（独立模式使用相对路径和 `"tool": "local"`；AdCreativeBuddy MCP 模式可使用 `/workspace/...` 与 `"tool": "mcp__adcreativebuddy-tools__show_media"`）：

```json
{
  "ref_image": "inputs/reference-grid.png",
  "anchor_cell": 1,
  "product": {
    "photos": ["inputs/front.png", "inputs/side.png"],
    "confirmed_views": ["正面", "左前三分之四"],
    "invariants": {
      "silhouette": "矩形机身 18x9x6，12 毫米圆角，平顶",
      "colors": "哑光黑机身，拉丝钢前面板",
      "controls": "一个触控面板，四个图标横向排列，前下方出水口",
      "branding": "下中部 8 毫米银色 AQUA 字样"
    },
    "unconfirmed": ["背面", "底部"],
    "at_risk_cells": [4]
  },
  "cells": [
    {
      "cell": 1,
      "role": "主视觉",
      "function": "展示商品整体轮廓，承接第一行视觉锚点",
      "ref_cell": "r1c1",
      "structure_basis": "与 G5、G9 的画面模板相同，可互换"
    }
  ],
  "groups": [
    {
      "id": "D1",
      "type": "duplicate",
      "cells": [1, 5, 9],
      "shared_path": "outputs/nine-grid-ad-replica/G1.png",
      "rationale": "同一商品主视觉与标题模板，格位互换不改变画面含义"
    },
    {
      "id": "S1",
      "type": "span",
      "cells": [7, 8],
      "rationale": "背景与道具在相邻横向两格连续，构成 1×2 矩形"
    }
  ],
  "structure_review": {
    "reviewed": true,
    "interchangeable_sets": [[1, 5, 9]],
    "continuous_spans": [[7, 8]],
    "no_duplicate_reason": "",
    "no_span_reason": ""
  },
  "show_media": {
    "tool": "local",
    "rows": [
      [{"path": "outputs/nine-grid-ad-replica/G1.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G2.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G3.png", "kind": "image"}],
      [{"path": "outputs/nine-grid-ad-replica/G4.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G1.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G6.png", "kind": "image"}],
      [{"path": "outputs/nine-grid-ad-replica/G7.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G8.png", "kind": "image"}, {"path": "outputs/nine-grid-ad-replica/G1.png", "kind": "image"}]
    ]
  }
}
```

`ref_image` 是整张参考合图，不指向裁切文件。`cells` 恰好包含 1–9 九个唯一格位；每格有非空 `role`、`function`、`ref_cell`、`structure_basis`，`ref_cell` 只能是 `r1c1`…`r3c3`。`product.invariants` 有 `silhouette`、`colors`、`controls`、`branding` 四个已确认字段。每个组有非空 `rationale`；`duplicate` 组 `shared_path` 必须等于组内行优先首格路径。`structure_review.reviewed` 必须为 `true`；没有重复组或切图组时分别写 `no_duplicate_reason` 或 `no_span_reason`。

磁盘投放与展示引用分离：`outputs/nine-grid-ad-replica/` 顶层始终有 `G1.png`…`G9.png` 九个独立文件。重复组磁盘上首格为源图，其余格位由 `copy_plan` 逐格字节复制；副本路径只用于投放，不进入 `show_media.rows`。切图组由 `slice_plan` 逐格输出独立切片；展示 `rows` 按行优先顺序填各自路径。独立格使用自身路径。

`show_media.rows` 固定三行三列、九个 `image` 单元格，顺序为 G1→G9；重复组所有格位重复填写同一个首格路径。

**拆解完成** 展示两张表：

```text
格位 | 分组 | 角色 | 功能 | 参考位置 | 任务 | 结构判定
分组 | 类型 | 格位 | 判定依据 | 生成任务数 | 物化方式
```

`plan --strict` 拒绝：参考裁切路径、逻辑坐标错误、九格字段缺失、结构复核未声明、观察到的重复/切图未建组、重复组 `shared_path` 不是首格路径、副本路径进入展示 `rows`、切图组不是相邻矩形、展示参数与分组推导不一致。计划修正不触发生图。

## 锚点 + 任务并发生成（宿主内置优先，无内置 Key）

1. **默认首选（零 Key）**：直接使用宿主自带生图/改图工具或 AdCreativeBuddy MCP `image_generate`（同步、一次一张）；
2. **回退路径（先检查环境变量）**：若宿主无自带生图工具或不支持多参考图 I2I，**先检查 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**。若均未配置，**立即停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`**；仅在确认已配置后再运行 `$BUNDLE_DIR/scripts/tokenhub_image.py`（默认 `hy-image-v3.5-preview`，仅配 `OPENAI_API_KEY` 时自动回退 OpenAI 兼容接口）。

固定规则：

- **锚点**：1 次生图，只传商品照，不传参考合图；落盘为 `work/nine-grid-ad-replica/anchor.png`，后续直接使用这个本地路径。
- **其余任务**：`任务 = 单格 | 重复组 | 切图组`，**每个任务 1 次**生图；互不依赖的任务可并发调用。
- 每个任务的参考图顺序固定：**商品照 → 锚点本地图 `work/nine-grid-ad-replica/anchor.png` → 整张参考合图**，总数 ≤8。
- 每次返回后检查回执：`image_valid=true` 才算成功；`reference_applied=false`（`fallback_used=true`）表示参考图未真正采用，如实报告，必要时换支持参考图的模型重试一次。
- 单格/重复组首格落盘为 `work/nine-grid-ad-replica/raw-G<n>.png`，切图组落盘为 `work/nine-grid-ad-replica/raw-span-<组id>.png`。

## 提示词形状

每个生成提示词都复用 `references/product-identity-lock.md` 中的商品不变项，并按以下形状写：

```text
按整张 3×3 参考合图中指定的 rXcY 格位复刻版式。整图只提供构图、配色和结构；忽略其他格位与旧商品，不复制旧品牌或旧包装。把旧商品替换为用户商品，逐项按照片保持轮廓、比例、材质、接缝、控键与标识。无边框、格线、格号、水印、促销装饰。
```

重复组提示词说明「整组只生成一张共用图；磁盘复制副本，展示复用首格路径」；切图组提示词说明连续画面的格位范围与宽高比（如 1×2 传 `--aspect-ratio 2:1`）。单格说明自身目标格位。

独立模式 CLI 调用示例（锚点）：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<锚点提示词：只展示用户商品，用于锁定商品身份>" \
  --aspect-ratio 1:1 \
  --ref inputs/front.png --ref inputs/side.png \
  --output work/nine-grid-ad-replica/anchor.png --json
```

独立模式 CLI 调用示例（其余任务，可并发执行）：

```bash
# 重复组 D1 (1, 5, 9)
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "第 1、5、9 格 r1c1/r2c2/r3c3：同一重复组，只生成一张共用图。商品不变项：……" \
  --aspect-ratio 1:1 \
  --ref inputs/front.png --ref work/nine-grid-ad-replica/anchor.png --ref inputs/reference-grid.png \
  --output work/nine-grid-ad-replica/raw-G1.png --json

# 切图组 S1 (7, 8) -> 2:1 宽图
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "第 7–8 格 r3c1–r3c2：同一张横版连续场景，按 2:1 生成后代码切片。商品不变项：……" \
  --aspect-ratio 2:1 \
  --ref inputs/front.png --ref work/nine-grid-ad-replica/anchor.png --ref inputs/reference-grid.png \
  --output work/nine-grid-ad-replica/raw-span-S1.png --json
```

## 展示交付

内部预览图按磁盘 `G1`→`G9` 九张投放单图拼接，只用于一次视觉汇报。先用脚本校验并输出 3×3 `rows`：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" show \
  --spec work/nine-grid-ad-replica/plan.json --dir outputs/nine-grid-ad-replica
```

- 独立模式：在对话中列出 `outputs/nine-grid-ad-replica/G1.png`–`G9.png` 与 `work/nine-grid-ad-replica/nine-grid-preview.png` 本地路径及重复结构。
- AdCreativeBuddy MCP 模式：将 `stdout.rows` 传入 `mcp__adcreativebuddy-tools__show_media(rows=..., title="九图爆款复刻")`，记录 `display_id` 与逐格状态。

## 定向重生成

用户明确点名并同意后，先运行：

```bash
python3 "$SKILL_DIR/scripts/grid_image.py" regen \
  --spec work/nine-grid-ad-replica/plan.json --cells "<获批格位>" --strict
```

得到实际受影响任务、首格路径、副本路径或独立切片路径。只为这些任务各发一次生图；若命中重复组或切图组，先展示整组影响范围，取得明确同意后才加 `--confirm-group-scope`。

定向重生成仍复用原商品照、原锚点本地图 `work/nine-grid-ad-replica/anchor.png` 和整张参考合图。重复组只重生成首格源图，再按 `copy_plan` 刷新所有副本；切图组重新切片到各独立路径。只更新受影响文件，重新生成一次内部预览并只查看一次，再刷新展示；不重建锚点资产、不重做九图、不自动修复。

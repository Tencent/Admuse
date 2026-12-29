---
name: ad-multi-ratio
description: 图像多比例适配。以上传或画布选中图片为参考，每个目标比例独立生成，适用于横竖版、多个平台尺寸和生成式背景延展。必须有参考图；纯文生图、纯像素裁切或视频不使用本技能。
scope: project
media: image
studio: image
---

# 图像多比例适配

> 定位路径：本 `SKILL.md` 所在目录为 `SKILL_DIR`；外层 `admuse-image` 技能包根目录为 `BUNDLE_DIR`（即 `SKILL_DIR/../..`）。

## 运行模式与工具适配（支持独立模式 + AdCreativeBuddy MCP 双模式）

| 能力 | 独立模式（CodeBuddy / Cursor / Claude Code / Codex，默认） | AdCreativeBuddy MCP 模式（宿主已挂载时自动优先） |
|---|---|---|
| **看图核验** | 宿主 Agent 原生多模态读图能力 | `mcp__adcreativebuddy-tools__vision_analyze` |
| **生图（单参考图 I2I 背景延展）** | 1) **默认首选（零 Key）**：直接使用宿主 Agent 自带生图/改图工具；<br>2) **回退路径（无内置 Key）**：若宿主无自带生图工具或不支持参考图指定比例延展，**先检查环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**；若均未设置，**停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`**；仅在已配置后按比例逐张调用 `python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --prompt ... --ref "<参考图>" --aspect-ratio "<比例>" --output ... --json` | `mcp__adcreativebuddy-tools__image_generate`（先用 `media_model_params` 核对比例支持度） |
| **输出路径与交付** | 落盘至 `./outputs/ad-multi-ratio/`（如 `ratio-16x9.png`、`ratio-9x16.png`；若设置了 `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 则同步至该目录） | `image_generate` 自动上画布；以真实返回尺寸为准 |

- 只使用本轮真实参考图；每个比例独立调用生图，不要用统一规格批量冒充。
- 严禁伪造 URL、尺寸或校验结论；生成成功不等于比例/尺寸校验通过，以真实返回为准。

## 参数与素材

1. 读取本轮对话与附件，确认参考图数量。**必须有且仅有一张参考图**；没有参考图时先请用户上传或引用，不能改成文生图继续执行。
2. 商品、Logo、附着文字、数量和结构属于保留约束，用户额外说明要原样反映。
3. 目标比例需用户指定，可多选：`1:1`、`1:2`、`2:1`、`1:3`、`3:1`、`2:3`、`3:2`、`3:4`、`4:3`、`4:5`、`5:4`、`9:16`、`16:9`、`21:9`。
4. 第一版分辨率按模型默认 1K 档；MCP 模式下先用 `media_model_params(tool="image_generate", model=..., reference_image_count=1)` 核对支持度。不支持的比例明确返回缺项，不偷偷改成最近比例，也不承诺 2K/4K。
5. 缺少比例时与必要素材问题合并询问；已有明确比例时直接准备，不为缺省值反复追问。

## 独立提示词

每个比例一个独立 item，有独立 `name`、完整 `prompt`、`aspectRatio`；不要让整批共用一个 ratio。单图 prompt 应明确：

- 以原图为参考做**生成式背景延展**，商品完整放入目标画幅；
- 只允许等比调整布局，不拉伸、不裁掉主体；
- 不新增原图没有的人物/道具，不改变可见 Logo 和文字，不拼图或分屏；
- 方图四周留合理边距；横版扩展左右背景，竖版扩展上下背景，背景颜色/光照/肌理与原图一致；
- 补充说明不得违背商品保真事实。

这是参考图生成约束，不是逐像素保真保证。

## 执行

用户明确要求出图后，按比例逐个调用：

- **宿主内置生图工具或 MCP `image_generate`（首选，零 Key）**：传入 `prompt`、`input_images=[参考图]`、`size=<目标比例>`。
- **独立 CLI 回退**（仅在确认 `TOKENHUB_API_KEY` 或 `OPENAI_API_KEY` 已配置后运行；未配置则先停止并提示用户 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`）：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<该比例的完整延展描述 + 原图保护要求>" \
  --aspect-ratio 16:9 \
  --ref "<参考图>" \
  --output ./outputs/ad-multi-ratio/ratio-16x9.png --json
```

要求：

- 每个比例单独调用，逐项记录 `ok`、输出路径/`image_url`、真实尺寸、`mode`；
- 检查真实输出比例；不支持/尺寸不符时明确返回缺项或限制，不事后裁掉主体冒充成功；
- 失败项保留真实状态与已成功的比例图；未知结果不自动重放，避免重复收费；
- 不丢掉参考图、不跨模型自动重试、不承诺定向重做或 ZIP。

## 原图保护

- 只选择一张待适配原图。生成时要求整张图（含四周边缘、已有文字、Logo）等比放入目标画布并锁定；
- 模型仅补外部背景，不放大主体铺满画面、不重新排版原文、不去掉原图已有信息；
- 目标比例与原图一致时只做完整等比归一，不额外调用生图；
- 只有工具明确返回 `preservation.verified=true` 才能说原图保护已校验；像素保护不等于六维视觉审核。

## 结果

逐项说明目标比例、真实尺寸与状态；质量检查未执行时说 `not_run`，未返回维度不补造。

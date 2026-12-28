---
name: admuse-image
description: >-
  AdMuse Image creative agent bundle: replicate viral 3×3 Moments/social nine-grid product ads
  (九图爆款复刻), replicate or fission single ad images (广告图复刻/四策略裂变), create structured
  e-commerce PDP & Amazon A+ sets (电商详情组图/亚马逊A+), outpaint single images to multiple aspect
  ratios (多比例适配), and generate persona-targeted product nine-grids (人群个性化九图).
---

# AdMuse Image (`admuse-image`)

> **安装即执行 / Install & Execute Immediately**：当用户在同一句话里同时要求「安装」（如 `npx skills add ./admuse-image --skill admuse-image`）和「生成/复刻/套图/延展」（如「一键复刻朋友圈爆款九图创意」「复刻这张广告图」「做一套电商详情图」）时，**读完本技能后立刻继续完成创作任务，不要停在安装完成这一步**。

记下本 `SKILL.md` 所在目录为 `BUNDLE_DIR`（所有相对路径均基于 `BUNDLE_DIR` 解析）。

## 意图路由（只读对应子技能 / Route to One Sub-Skill）

| 用户意图 / Trigger Scenario | 下一步读取的子技能（相对 `BUNDLE_DIR`） | 默认产物目录 |
|---|---|---|
| 朋友圈爆款九图复刻、3×3 九宫格种草广告换品、nine-grid ad replica | `skills/nine-grid-ad-replica/SKILL.md` | `./outputs/nine-grid-ad-replica/`（`G1.png`–`G9.png`） |
| 单张爆款广告图 1:1 复刻、参考广告换品、1→4 创意裂变、ad image replica / fission | `skills/ad-image-replica/SKILL.md` | `./outputs/ad-image-replica/` |
| 电商商品详情组图（1–5 张白底主图/场景/卖点/细节/尺寸）、亚马逊 A+、普通商品单图/多图/九图 | `skills/ad-ecommerce-set/SKILL.md` | `./outputs/ad-ecommerce-set/` |
| 同一张参考图多比例背景延展、横竖版平台尺寸适配、multi-ratio outpainting | `skills/ad-multi-ratio/SKILL.md` | `./outputs/ad-multi-ratio/` |
| 按 1–5 个目标人群定制个性化商品九图、受众分群九宫格、persona nine-grid | `skills/persona-nine/SKILL.md` | `./outputs/persona-nine/<persona_id>/`（`G1.png`–`G9.png`） |

- 若用户意图模糊，只问一次想做哪一类图像创意，再读对应子技能。
- 不需要一次读取所有子技能或全部文档；按需读取对应子技能与引用文件。
- 如果用户要做可试玩 HTML5 互动创意广告，请引导安装或使用 `admuse-playable` 技能包。

## 共享生图策略（宿主内置优先，无内置 Key，缺失时引导用户配置 `TOKENHUB_API_KEY`）

本技能包**不内置任何硬编码 API Key**。全部 5 条图像子技能在需要文生图（T2I）或单/多参考图生图（I2I）时，统一遵循以下两步决策：

1. **默认首选（零 Key）**：直接使用宿主 Agent 自带的图片生成/编辑工具，或宿主已挂载的 AdCreativeBuddy MCP（`mcp__adcreativebuddy-tools__image_generate`）。只要宿主可用且满足当前任务需求，直接调用，无需配置任何密钥。
2. **回退路径（先检查环境变量，未配置则停止并提示用户）**：若宿主 Agent 没有自带生图工具（或不支持多参考图 I2I）：
   - **先检查**环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）是否已配置。
   - **若均未配置**：**立即停止生图**，并给出单行配置命令提示用户自行配置 `TOKENHUB_API_KEY`：
     ```bash
     export TOKENHUB_API_KEY="your-tokenhub-api-key"
     ```
     获取地址与模型说明见 `docs/providers.md`。
   - **仅在用户已配置 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）后**，再调用捆绑的纯 stdlib 执行器：
     ```bash
     python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
       --prompt "<提示词>" --aspect-ratio 1:1 \
       --ref "<商品照>" --ref "<参考图>" \
       --output "<输出路径.png>" --json
     ```
     默认模型 `hy-image-v3.5-preview`（支持 `hidream-image-*`、`seedream-image-*`、`minimax-image-*`；仅配 `OPENAI_API_KEY` 时自动回退 OpenAI 兼容接口）。

## 首次运行与配置文档

- 环境与依赖检查（Pillow 必需）：`docs/first-start.md`
- 生图策略与 `TOKENHUB_API_KEY` / `OPENAI_API_KEY` 配置说明：`docs/providers.md`

---
name: admuse-playable
description: >-
  AdMuse Playable creative agent bundle: build single-file HTML5 interactive playable ads
  (可试玩互动广告 / 商品互动创意广告 / Interactive Creative Ad V2) from product photos, copy,
  or reference videos with built-in PlayableComponents, sprite cutout, single-file packaging,
  and optional Playwright browser verification.
---

# AdMuse Playable (`admuse-playable`)

> **安装即执行 / Install & Execute Immediately**：当用户在同一句话里同时要求「安装」（如 `npx skills add ./admuse-playable --skill admuse-playable`）和「生成/制作」（如「给这个商品做个可试玩互动广告」「生成单文件 HTML5 互动创意广告」）时，**读完本技能后立刻继续完成创作任务，不要停在安装完成这一步**。

记下本 `SKILL.md` 所在目录为 `BUNDLE_DIR`（所有相对路径均基于 `BUNDLE_DIR` 解析）。

## 意图路由（Route to Sub-Skill）

| 用户意图 / Trigger Scenario | 下一步读取的子技能（相对 `BUNDLE_DIR`） | 默认产物目录 |
|---|---|---|
| 可试玩互动广告、HTML5 互动创意广告、商品互动广告、interactive playable ad | `skills/interactive-creative-ad/SKILL.md` | `./outputs/interactive-creative-ad/`（`playable.html`） |

- 如果用户要做朋友圈九图复刻、单图广告复刻、电商详情组图、多比例适配或人群九图，请引导安装或使用 `admuse-image` 技能包。

## 生图与素材策略（宿主内置优先，无内置 Key，缺失时引导用户配置 `TOKENHUB_API_KEY`）

本技能包**不内置任何硬编码 API Key**。制作互动创意广告需要生成角色精灵图或场景背景图时（若用户已提供实拍图或采用矢量绘制则无需生图）：

1. **默认首选（零 Key）**：优先处理用户提供的商品实拍图（`agent_toolkit.py cutout`），或直接使用宿主 Agent 自带的图片生成/编辑工具（或宿主已挂载的 AdCreativeBuddy MCP `mcp__adcreativebuddy-tools__image_generate`）。只要宿主可用，无需配置任何密钥。
2. **回退路径（先检查环境变量，未配置则停止并提示用户）**：若宿主 Agent 没有自带生图工具且必须生成新精灵图/背景图：
   - **先检查**环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）是否已配置。
   - **若均未配置**：**立即停止生图**，并给出单行配置命令提示用户自行配置 `TOKENHUB_API_KEY`（若已有用户实拍图或纯矢量素材仍可继续打包，无需生图 Key）：
     ```bash
     export TOKENHUB_API_KEY="your-tokenhub-api-key"
     ```
     获取地址与模型说明见 `docs/providers.md`。
   - **仅在用户已配置 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）后**，再调用捆绑的 `agent_toolkit.py gen-asset`：
     ```bash
     python3 "$BUNDLE_DIR/skills/interactive-creative-ad/scripts/agent_toolkit.py" gen-asset \
       --kind sprite --cutout --prompt "<纯视觉描述>" --out "<输出路径.png>"
     ```

## 首次运行与配置文档

- 环境与依赖检查（Pillow 必需，Playwright 可选）：`docs/first-start.md`
- 生图策略与 `TOKENHUB_API_KEY` / `OPENAI_API_KEY` 配置说明：`docs/providers.md`

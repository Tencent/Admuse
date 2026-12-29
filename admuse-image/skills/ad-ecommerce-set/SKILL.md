---
name: ad-ecommerce-set
description: 电商商品图与详情组图（含亚马逊 A+ 风格）：根据商品资料或参考图，支持①结构化详情组图（1–5 张白底主图/场景图/卖点图/细节图/尺寸图）与②通用商品单图/多图/九宫格套图（1/N/9 张，九图支持 3×3 画布展示）及多轮调整。普通单图/多图/九图、电商详情组图、亚马逊 A+ 创意图均使用本技能；人群个性化九图改用 persona-nine，同原图多比例适配改用 ad-multi-ratio。
scope: project
media: image
studio: image
---

# 电商商品图与详情组图

本技能统一覆盖**结构化电商详情组图（PDP Set）**、**亚马逊 A+ 风格图**与**通用商品单图 / 多图 / 九宫格套图**。

> 定位路径：本 `SKILL.md` 所在目录为 `SKILL_DIR`；外层 `admuse-image` 技能包根目录为 `BUNDLE_DIR`（即 `SKILL_DIR/../..`）。

## 运行模式与工具适配（支持独立模式 + AdCreativeBuddy MCP 双模式）

| 能力 | 独立模式（CodeBuddy / Cursor / Claude Code / Codex，默认） | AdCreativeBuddy MCP 模式（宿主已挂载时自动优先） |
|---|---|---|
| **看图理解** | 宿主 Agent 原生多模态读图能力 | `mcp__adcreativebuddy-tools__vision_analyze` |
| **生图（T2I / 参考图 I2I）** | 1) **默认首选（零 Key）**：直接使用宿主 Agent 自带生图/改图工具；<br>2) **回退路径（无内置 Key）**：若宿主无自带生图工具或不支持参考图 I2I，**先检查环境变量 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）**；若均未设置，**停止并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`**；仅在已配置后逐张调用 `python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" --prompt ... [--ref "<商品照>"] --aspect-ratio ... --output ... --json` | `mcp__adcreativebuddy-tools__image_generate`（一次一张，自动上画布；需九图 3×3 展示时 `download_url` + `show_media`） |
| **输出路径与交付** | 落盘至 `./outputs/ad-ecommerce-set/`（若设置了 `$ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 则同步至该目录），按角色/序号列出本地文件路径与真实尺寸 | `image_generate` 返回 `image_url` 自动上画布；不重复 `download_url` + `open_result_view`；需终版或九图 3×3 时下载到 `/workspace/outputs/ad-ecommerce-set/` 并调用一次 `show_media` |

- 所有产物必须来自真实生图返回；严禁伪造 URL、任务 ID 或审核结论。
- 生成成功不等于质量审核或业务投放审核通过。

## 技能边界

- 负责电商商品的详情组图（1–5 张角色图）、亚马逊 A+ 创意图，以及通用商品单图、多图和普通九图。
- 纯风景、游戏、短剧或线索类素材不属于本技能。
- 按 1–5 个不同受众人群分别定制九图 → 改用 `persona-nine`。
- 同一张已成型图片做多比例背景延展 → 改用 `ad-multi-ratio`。
- 参考爆款广告图做单图复刻/四策略裂变 → 改用 `ad-image-replica`；参考 3×3 九宫格爆款复刻 → 改用 `nine-grid-ad-replica`。

## 模式选择与资料读取

1. 从本轮对话与附件中读取商品名、真实卖点、参考图、语言、风格与目标数量/模式；缺少影响本次任务的关键信息时一次性问齐（MCP 模式下可用 `ask_user_question`）。
2. 品牌、型号、包装文字、价格和功效只能来自用户或可见参考图；不得编造。未做视觉观察前不要假装看清 Logo、颜色或结构——有商品参考图时先看图记录可见事实（宿主原生多模态读图或 `vision_analyze`）。
3. **根据用户需求选择执行模式**（不兼容时向用户说明，不静默换链）：
   - **模式 A：结构化电商详情组图（PDP Set，默认）**
     - 至少需要 1 张实际商品参考图和可信商品事实；多件不同商品混杂时先请用户明确对象。
     - 默认规划 3 张：`main`（纯白底主图）、`scene`（真实使用场景）、`features`（卖点图）；用户指定图型时支持 1–5 张，第 4/5 张仅在用户要求且有真实依据时选 `details` 或 `dimensions`。
   - **模式 B：通用商品单图 / 多图 / 九宫格套图**
     - 支持“单图”“再来四张”“生成九图”等自然语言指定数量与多轮迭代；保留未改变的商品、主题和参考图。
     - 允许只有商品描述（无商品参考图时走文生图并说明“外观按文字描述设计，非实物复刻”），有商品照时务必传入参考图保持 SKU 一致性。
     - 原图布局、商品头图裁切与生成式海报是不同能力，不可把重生成说成精准像素级局部编辑。
   - **风格预设（含亚马逊 A+）**：
     - 用户需要亚马逊 A+ 风格时，优先使用英文高质量电商摄影提示词，支持三种构图预设：`clean`（白底极简棚拍）、`lifestyle`（自然光生活使用场景）、`hero`（大片质感主视觉），可搭配调性关键词 `professional`（专业）/ `warm`（温暖）/ `tech`（科技感）。
4. 尺寸默认 `1:1` 方图（用户指定非常规比例时在 MCP 模式下可用 `media_model_params` 核对支持度）；语言遵循用户，未指定时按界面语言。
5. 仅导入商品、上传参考图、“先记住”或只要方案时，停止在方案阶段并说明尚未生图；只有用户明确要求生成时才生图。

## 逐图提示词规范

每张图必须有独立的 `role` / `name` / `prompt` / `aspectRatio`，携带商品身份、真实卖点与统一色彩/摄影风格；单图 prompt 只描述当前单张画面，不得把“生成三张/整套/生成九图”等整批指令写进 prompt。

- **`main`（白底主图）**：单一完整画面与展示机位，禁止三宫格/拼版/小窗；仅实际售卖单位，纯白背景、端正居中、占主画面；无促销字、徽标、无关道具；保留参考图原有包装与可辨印字。
- **`scene`（场景图）**：单一连续空间与主机位，禁止分屏合图；自然光与真实使用场景，道具符合商品已知属性；严禁增造配件、改色或杜撰用途。
- **`features`（卖点图）**：围绕可信卖点组织短文案与清晰视觉证据，文字不遮挡商品；只使用用户允许的文案，不编造认证、功效、数值、折扣或兼容性。
- **`details` / `dimensions`**：仅展示真实可见细节和用户确认的尺寸/参数，缺少依据先向用户确认。
- **通用多图 / 九图**：每张图拥有独立构图、视角、场景或卖点侧重，避免同一 prompt 重复生成。

所有图要求尽量保持同一 SKU、形状、配色、数量和原有标识（参考图生成不承诺逐像素不变）。

## 执行

- **单图 / 详情组图 / 多图**：逐张生图（一次一张）：
  - **宿主内置生图工具或 MCP `image_generate`（首选，零 Key）**：传入 `prompt`、`input_images`（无参考图时省略）、`size="1:1"`（或目标比例）。
  - **独立 CLI 回退**（仅在确认 `TOKENHUB_API_KEY` 或 `OPENAI_API_KEY` 已配置后运行；未配置则先停止并提示用户 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`）：

```bash
python3 "$BUNDLE_DIR/scripts/tokenhub_image.py" \
  --prompt "<该图的完整画面描述 + 商品身份 + 真实卖点 + 统一风格>" \
  --aspect-ratio 1:1 \
  --ref "<商品参考图>" \
  --output ./outputs/ad-ecommerce-set/main.png --json
```

  （无参考图时省略 `--ref`；多图依次输出 `scene.png`、`features.png` 等。）

- **九图模式**：生成 9 张独立单图（独立模式输出 `./outputs/ad-ecommerce-set/G1.png` … `G9.png`；MCP 模式需 3×3 画布展示时 `download_url` 到 `/workspace/outputs/ad-ecommerce-set/G1.png` … `G9.png` 后调用一次 `show_media`）。
- 每张返回后记录 `ok`、输出路径/`image_url`、真实尺寸与 `mode`；失败项保留错误与已成功项，不自行整组重跑或重复提交未知任务。
- 如需质量核验，使用宿主原生读图能力或 `vision_analyze` 检查可用性/画质/商品一致性/卖点信息/场景构图/合规六维；未执行或工具未返回时明确写 `not_run`，不能假称 PASS。

## 结果与多轮调整

- 按图型/序号展示每张图的角色、状态、真实尺寸与质量信息；失败时说明缺项或原因，不自动整链重跑冒充修复。
- 用户修改某张图或调整数量时，说明保留的组/子图身份，只重做或补生成对应项；不伪称原图已被原地替换。
- 用户需要纯文字运营物料（标题/首评/叠字等）时直接给出文本输出并说明不包含独立排版工作流。
- 不承诺未实际执行的定向返修、ZIP 打包或六维审核能力。

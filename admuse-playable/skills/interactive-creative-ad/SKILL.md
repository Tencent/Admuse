---
name: interactive-creative-ad
description: "将商品文案、实拍图或视频制作为单文件 HTML5 互动创意广告 V2（Interactive Creative Ad V2 / 互动创意广告V2 / 商品互动广告）。由平台主 Agent 自主构思创意玩法、选型组合 PlayableComponents 核心构件与动态卖点奇观、按需调配素材、编写交互代码并经真机截图审视打磨后交付。触发场景：互动创意广告V2、用 v2 做互动创意广告、商品互动广告、电商互动广告、给这个商品做个互动创意广告、Interactive Creative Ad V2。"
metadata:
  version: '2.0.0'
  type: 'custom'
---

# 互动创意广告（Interactive Creative Ad）

将用户提供的商品名称、核心卖点、实拍图或视频素材，制作为一条为该商品量身定制的单文件 HTML5 互动创意广告（`≤5MB`，零外部依赖，内联双端商店跳转与自动测试契约）。

本技能采用**主 Agent 自主决策架构（Agent-Driven V2）**：不再把制作过程写死成一条生硬的黑盒流水线，而是由你（平台主 Agent）亲自把控创意构思、构件选型、素材调配、交互编码与画面审视的每一步，按需调用内置运行时构件与轻量原子工具。

> **只读与落盘约束**：跨平台使用本技能时，保持技能目录只读（不要修改 `SKILL.md`、`assets/`、`references/`、`scripts/`、`_meta.json`）。记下本 `SKILL.md` 所在目录为 `SKILL_DIR`（外层 `admuse-playable` 技能包根目录为 `BUNDLE_DIR = SKILL_DIR/../..`）。所有运行过程文件写在工作区的 `./outputs/interactive-creative-ad/<run-id>/`（或 `runs/<run-id>/`）；若当前环境存在 `ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 或 `/workspace/outputs/`，将最终交付的 `playable.html` 同步复制一份到该目录以便宿主前端展示。

---

## User Parameters (collect on each run)

### Required
- 商品名称 (`product_name`): 本次推广的具体商品或品牌活动名称（若用户提供了清晰展示商品的实拍图或视频，可由主 Agent 直接从画面中识别提取） — if missing: 请问这次要制作互动创意广告的具体商品名称是什么？
- 核心卖点或促销利益 (`selling_points`): 至少 1 条核心功能卖点或优惠利益点（保留用户原话，不擅自篡改；若用户上传的素材画面上已印有明确的卖点文案，可先提取并向用户确认） — if missing: 这款商品最想突出的核心卖点或优惠活动是什么（例如功能特性、折扣力度、买赠福利）？

### Optional
- 商品图片或参考视频 (`media_assets`): 商品实拍图、详情图或参考短片 — if not provided: 由主 Agent 在素材阶段按商品外观与互动角色需求调用生图工具生成专属高清精灵图与柔和场景背景。
- 期望互动玩法 (`desired_gameplay`): 用户指定的互动机制（如「擦除水雾」「倾倒调饮」「转盘抽奖」「台球瞄准」「棋盘消除」） — if not provided: 由主 Agent 根据商品的物理属性与真实使用场景自主构思最贴合的互动玩法。
- 画幅朝向与界面语言 (`orientation` / `language`): 竖屏 `portrait` `[IMG: 720x1280]`（默认）或横屏 `landscape` `[IMG: 1280x720]`，语言默认跟随商品文案语种 — if not provided: 默认采用竖屏 `portrait` 并自动匹配商品文案语种（见 `references/params.md`）。
- 转化按钮文案与商店链接 (`cta` / `store_urls`): 结算按钮文案与 Android/iOS 跳转地址 — if not provided: 按商品语种生成自然选购文案（如「立即选购」/ `Shop Now`），单端链接自动镜像至双端。

### 参数收集循环（Collection Loop）
1. 对照上方 Required 列表，检查用户已提供的文字、图片或视频中是否已具备商品名称与核心卖点。
2. 若存在缺失项，将所有缺失项合并到**单次**问答中向用户确认（不要一轮只问一个问题）。
3. 收到用户补充后再次核对，直到必填项齐全后再进入下方制作流程。

---

## Workflow（主 Agent 自主决策的 5 步创作流程）

在执行过程中，先定位本技能目录 `SKILL_DIR`（即本 `SKILL.md` 所在目录，外层技能包根目录为 `BUNDLE_DIR = SKILL_DIR/../..`），并为本次任务创建一个独立工作目录（默认 `./outputs/interactive-creative-ad/<run_id>/`）。你可以根据每次任务的输入形态和复杂度，自主决定每一步是直接由你亲手完成，还是调用 `scripts/agent_toolkit.py` 中的单步原子工具配合完成：

### Step 1：理解商品与构思互动创意（由主 Agent 自主推理决策）
直接阅读用户的商品信息，并用你自己的视觉能力直接观察用户提供的图片或视频素材：
- **判断创意方向**：
  - 若用户指定了玩法，或要求复刻参考视频里的手势，直接锁定该玩法机制；
  - 若用户只提供了商品图文，从这件商品的**真实物理使用动作、感官变化与痛点反差**出发，构思 1–3 套 15 秒内可完成的互动方案，并选定表现力最强的一套。
- **明确互动契约（PlaySpec）**：在心里（或工作笔记中）明确四件事：
  1. **操控主体与目标**：玩家用什么手势（滑动擦除 `swipe`、按住倾倒 `pour`、拖拽归位 `drag`、拉杆弹射 `flick`、左右接物 `catch`、点击连消 `tap`）操控哪个**主动件（Actor）**，作用到哪个**接收容器或目标区（Receiver）**；若有多个可操作物（如三种食材、三处污渍），每个组件必须有独立的具体名称，不要同名克隆。
  2. **三态连续演进（`before → transform → after`）**：开局呈现什么待操作的初始痛点状态（`before`）；玩家手指操作过程中画面产生什么实时连续的物理变化（`transform`，如液柱倾倒与液面上升、笔刷擦除轨迹与局部显露、拉杆瞄准虚线与碰撞入袋）；达成目标瞬间如何展示理想态商品与高潮反馈（`after`）。
  3. **卖点动态奇观承载**：哪条功能卖点在交互过程中爆发，哪条促销利益在通关高潮时爆发。
  4. **声音**：这一条的声音由三件事一起决定，不要套通用配乐。商品的物理材质（液体、膏体、粉末、酥脆、金属、玻璃、织物、电子、柔软）、你选定的玩法、你选定的卖点奇观。旁白三句都写这件商品：开场说商品名和玩家要做的动作，奇观出现时说正在展示的那条卖点，通关说转化，不改卖点、不编价格。
  5. **何时与用户确认**：如果用户的需求比较开放、或者你想提供几个不同切面的创意让用户挑选，用简明自然的语言把构思讲给用户听；如果用户希望直接出成品，直接拍板进入 Step 2。

### Step 2：选型核心交互构件与卖点视觉奇观（按需查阅与组合）
本技能在 `assets/playable_components.js` 中预置了 **8 大类 × 31 个可组合核心代码构件** 与 **16+K 种跨阶段卖点动态视觉奇观**（均挂载于全局 `window.PlayableComponents`）：
- 按需阅读 `references/components_guide.md`（或运行 `python3 "$SKILL_DIR/scripts/agent_toolkit.py" list-assets [--grep 关键词]`），为你构思的玩法挑选 1–3 个核心构件（例如：表面擦除选 `createScratchMask`，流体倾倒选 `createPourStream`，台球弹射选 `createAimFlickPhysics`，接物选 `createCatcherSpawner`，抓娃娃选 `createClawGrabber`，棋盘连消选 `createGridMatchCascade`，迷宫航线选 `createMazePathfinder`）。
- 同时为卖点挑选 `createPayoffSpectacle` 的动态奇观模式（如买一送一/买赠选 `bogo_giftbox_burst` 礼盒爆开，满减红包选 `red_packet_rain`，降噪/护盾选 `sonic_shield_pulse`，吸力选 `vortex_suction_field`，果饮咖啡选 `aroma_splash_bloom`），**不要只用静态文字横幅展示卖点与优惠**。

### Step 3：按需调配、抠图或生成角色素材（主 Agent 灵活掌控）
盘点当前画面需要的素材键（通常包括主商品 `product.png`、主动操作件 `product_src.png`、目标容器 `product_dst.png`、达成态 `product_after.png` 以及场景背景 `bg.jpg`），由你自主决定如何准备：
- **处理用户实拍图**：若用户提供了商品实拍图，优先将其作为核心主体。调用边缘屏障抠图工具将其抠为透明 PNG 精灵，并可同时合成保持 100% 同款外观的高光达成态图：
  ```bash
  python3 "$SKILL_DIR/scripts/agent_toolkit.py" cutout \
    --in "<用户原图>" --out "<工作目录>/assets/product.png" \
    --make-after "<工作目录>/assets/product_after.png"
  ```
- **按需生成缺失的独立部件或背景（宿主内置优先，无内置 Key）**：若玩法需要拆分出独立的操作件（如「浓缩咖啡液」「脏拖布」）、接收容器（如「椰乳冰杯」「基站水槽」）或柔和景深场景背景 `bg.jpg`，遵循以下生图策略（生图描述只写纯粹的物体视觉外观，不写价格数字或满减文字）：
  1. **默认首选（零 Key）**：若宿主 Agent 自带图片生成/编辑工具，或挂载了 AdCreativeBuddy MCP `image_generate`，优先直接调用并将结果存至 `<工作目录>/assets/`（透明精灵可随后运行 `cutout` 去背）。
  2. **回退路径（先检查环境变量，无内置 Key）**：若宿主无自带生图工具，**先检查 `TOKENHUB_API_KEY`（或 `OPENAI_API_KEY`）是否已配置**；若未配置，停止生图并提示用户执行 `export TOKENHUB_API_KEY="your-tokenhub-api-key"`（若用户已有商品实拍图或可直接用矢量轮廓绘制，可跳过生图继续打包）。**仅在确认已配置 Key 后**，再运行内置 `agent_toolkit.py gen-asset`：
  ```bash
  # 生成透明背景的角色部件精灵图 `[IMG: 640x640]`
  python3 "$SKILL_DIR/scripts/agent_toolkit.py" gen-asset --kind sprite --cutout \
    --prompt "<部件纯视觉描述>" --out "<工作目录>/assets/product_src.png"

  # 生成柔和景深的全屏场景背景图 `[IMG: 720x720]`
  python3 "$SKILL_DIR/scripts/agent_toolkit.py" gen-asset --kind bg \
    --prompt "<贴合商品调性的柔和虚化场景背景描述>" --out "<工作目录>/assets/bg.jpg"
  ```
- 生成或抠图后，你可以直接查看生成的图片，确认主体清晰、无白底框或几何占位色块。
- **声音身份**：材质、玩法、奇观和三句旁白写进 `assets/voice.json`。运行时用它们合成音效和音乐：同一套倾倒，液体和膏体听感不同；同一件商品，换奇观和弦与收束也不同。配置了 `ADCREATIVEBUDDY_TTS_URL`（或 `OPENAI_API_KEY` + `OPENAI_BASE_URL`）时合成 `vo_intro.mp3` / `vo_beat.mp3` / `vo_win.mp3`；没配置就由浏览器朗读，不阻断出包。
  ```bash
  python3 "$SKILL_DIR/scripts/agent_toolkit.py" gen-voice \
    --work-dir "<工作目录>" \
    --material liquid --play pour \
    --spectacle aroma_splash_bloom --climax red_packet_rain \
    --intro "<商品名，这一下要做的动作>" \
    --beat "<这条卖点本身>" \
    --win "<一句转化，不写价格>" --lang zh-CN
  ```

### Step 4：编写定制交互代码并打包单文件 HTML（主 Agent 主导编码或委托构建）
你可以根据场景自由选择**亲手编写交互代码**或**调用引擎自动构建**：

- **方式 A（推荐，主 Agent 亲手编写 `game.js` + 秒级打包）**：
  1. 参照 `references/components_guide.md` 中的 `PlayableKit.installGame({ fullTakeover: true, ... })` 范式，直接编写 `<工作目录>/game.js`：
     - 使用 `PlayableComponents.drawContainImage` 将 `k.assets` 中的商品与部件精灵图画在主舞台安全区（`Y = 0.15H .. 0.85H`，主商品占短边 45%–70%）；
     - 组合调用 Step 2 选定的构件与 `createPayoffSpectacle`，确保当 `k.state.score >= 1` 时画面持续呈现出清晰的交互转化过程（如倾倒液柱、笔刷轨迹与擦除百分比、入袋残影尾迹）；
     - 实现 `moves(k)` 与 `apply(k, m)` 自动通关钩子，保证每次调用 `apply(k, moves(k)[0])` 都能推进状态并得分。
     - 自绘文字只用 `k.font(px, true)`。不要写 `system-ui`。对勾和星标用矢量路径，不要写 `✓` 这类字形。
     - 自己画标题和分数时，`installGame` 加 `noTextOverlay: true`。通关按钮不要进度后缀时加 `hideCtaProgress: true` 和 `ctaText`。
     - 每个主要元素在 `draw` 里调用 `k.markBox(id, x, y, w, h)`。卖点动画有明确时间窗时写 `fxWindows: [0.4, 1.2]`。
     - 没有商品图时，用矢量轮廓把商品画出来，不要空等素材。坐标系和安全区见 `references/components_guide.md`。
     - 选中的构件和 `createPayoffSpectacle` 已经带声音；纯手写玩法在按住时调 `k.audio.gesture(玩法, 强度 0–1)`，松手调 `k.audio.gestureEnd()`。通关奇观加 `stage: "climax"`，这样过程奇观说 `--beat`，通关奇观说 `--win`。`installGame` 也可写 `audio: { material, play, spectacle, climax }`。
     - 没有真实活动页时不要写占位域名。商店链接留空，并在回复里说明。
  2. 调用打包工具，在 1 秒内将素材（自动转 Base64 内联）、内置运行时（`assets/playable_kit.js` + `assets/playable_components.js`）与 `game.js` 打包为单文件 `playable.html`：
     ```bash
     python3 "$SKILL_DIR/scripts/agent_toolkit.py" pack \
       --work-dir "<工作目录>" --game-js "<工作目录>/game.js" \
       --product-name "<商品名>" --selling-point "<卖点1>" --selling-point "<卖点2>" \
       --action-hint "<单句操作引导>" --cta "<按钮文案>" --target-score 3 \
       --orientation portrait --lang zh
     ```
- **方式 B（可选外部批量引擎适配器）**：
  开源版本默认使用**方式 A**（`agent_toolkit.py` 完全自包含，不依赖任何外部后端）。如果你配置了外部批量生成引擎（设置环境变量 `ADCREATIVEBUDDY_FORGE_ENGINE`），也可通过 `prepare_input.py` 与 `run.sh` 触发批量阶段运行：
  ```bash
  python3 "$SKILL_DIR/scripts/prepare_input.py" --out "<工作目录>/input.json" \
    --name "<商品名>" --selling-point "<卖点1>" --cta "<按钮文案>"
  bash "$SKILL_DIR/scripts/run.sh" --run-id "<run_id>" --product "<工作目录>/input.json"
  ```

### Step 5：真机试玩截图、主 Agent 视觉审视与打磨交付（闭环迭代）
打包出 `playable.html` 后，不要盲目交付，先在真浏览器里跑一遍并亲自看一眼画面：
1. **真机试玩与抓拍**：
   ```bash
   python3 "$SKILL_DIR/scripts/agent_toolkit.py" verify \
     --html "<工作目录>/deliver/playable.html" --work-dir "<工作目录>" \
     --note "这一轮发现了什么、改了什么"
   ```
   省略 `--out-dir` 时按 `verify/v1`、`v2`… 顺延，不覆盖上一轮。每轮写入 `verdict.json`（三视口是否通关、页面报错、包体是否 ≤ 5MB、你的 `--note`）和 `sheet.jpg`（开局帧、过程帧、通关帧）。
2. **主 Agent 读图审视与自主迭代**：
   直接读取并查看 `sheet.jpg`（对照 `references/quality_rubric.md`）：
   - 检查商品主体是否清晰醒目、有无白底框？
   - 检查中间过程帧能不能看清连续的物理变化（如液柱、擦除轨迹、瞄准线）？
   - 检查卖点奇观是否生效、界面语言是否统一、文字有无重叠？
   - **若发现任何瑕疵**：由你自主决定最快修法——如果是动画、坐标、液柱或文案问题，直接修改 `game.js` 对应几行代码，重新执行 `pack` + `verify`（仅需几秒钟）；如果是某张精灵图不佳，单独重跑 `cutout` 或 `gen-asset` 再 `pack`，直到画面满意为止。
3. **报告生成与交付展示**：
   确认达标后，运行交付工具生成 `deliver/report.html`（默认产物位于 `./outputs/interactive-creative-ad/<run_id>/deliver/playable.html`；若环境存在 `ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` 或 `/workspace/outputs/` 则自动同步复制一份）：
   ```bash
   python3 "$SKILL_DIR/scripts/agent_toolkit.py" deliver --run-dir "<工作目录>"
   ```
   在回复中直接给出生成的单文件 `playable.html` 本地路径与真机截图说明（仅当宿主环境提供 `open_result_view` MCP 工具时可选调用它展示预览卡片）。

### Step 6：运行报告（必交，和成片一起给）
交付前在工作目录写两份报告。`deliver` 会按 `verify/v*/browser.json` 和 `harness.json` 生成 `deliver/report.html`（可选同步上传），没有校验结果时不填写分数：
- `RUN_REPORT.md`：五步各做了什么；每一轮 `verify/vN/verdict.json` 的问题与改法；终验数字（三视口通关、`page_errors`、包体字节数）；没走通的步骤及原因。
- `deliver/report.html`：同一内容的单文件网页，手机上能直接打开。不写外部脚本和外部字体。

没有 `--note` 的轮次不要写成「已检查」。做不到的步骤写进偏差清单，不要改口说已经完成。

---

## References（按需查阅）

- `references/components_guide.md`：`PlayableKit` 宿主 API、8 大类 31 个 `PlayableComponents` 构件签名、16+K 种 `createPayoffSpectacle` 卖点奇观模式与 `game.js` 代码范式
- `references/quality_rubric.md`：主 Agent 视觉审视五维标准、常见画面瑕疵秒级自修表与本地/可选对象存储交付说明
- `references/params.md`：画幅朝向与制作模式参数说明

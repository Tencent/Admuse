# 核心交互构件库 (`PlayableComponents`) 与宿主接口指南

在编写定制交互代码 `game.js` 时按需查阅本文档。所有构件已预加载在全局 `window.PlayableComponents` 上，宿主引擎挂载在 `window.PlayableKit` 上。

---

## 一、宿主引擎接口 (`PlayableKit.installGame`)

通过调用一次 `PlayableKit.installGame({ fullTakeover: true, ... })` 注册本关的交互逻辑：

- **`fullTakeover: true`**：开启后，宿主只负责绘制全屏背景 `k.assets.bg`、顶部品牌与计分栏（`0..0.13H`）以及通关后的转化结算卡，主舞台（`Y = 0.14H .. 0.86H`）完全交由你的 `draw(k, ctx, W, H)` 自由绘制。
- **核心上下文方法与属性 (`k`)**：
  - `k.design`：`[W, H]` 设计分辨率（竖屏 `[720, 1280]`，横屏 `[1280, 720]`）。
  - `k.assets`：已加载的 `Image` 字典（如 `k.assets.product`、`k.assets.product_src`、`k.assets.product_dst`、`k.assets.product_after`、`k.assets.product_1..3`、`k.assets.bg`）。
  - `k.state`：`{ screen, score, target, moves, timeLeft, won, lost }`。注意判断当前是否在可玩屏请用 `k.currentScreen().kind === "play"`。
  - `k.text(key, fallback)`：读取多语言文案（如 `k.text("product_name")`、`k.text("action_hint")`、`k.text("sp_0")`、`k.text("sp_1")`、`k.text("cta")`）。
  - `k.font(px, true)`：画布文字唯一字体入口。它会带上 QA 注入的中文字体和字形回退。不要写 `system-ui`，不要用 `✓` 当对勾。
  - 声音跟着这一条的商品材质、玩法和卖点奇观走，不选通用配乐。内置构件操作时会自动发声；纯手写玩法在按住时调 `k.audio.gesture(play, 0–1)`，松手调 `k.audio.gestureEnd()`。`play` 可选：`pour`、`scratch`、`slider`、`flick`、`drag`、`catch`、`tap`、`claw`、`match`、`tray`、`slice`、`spin`、`timing`、`jigsaw`、`maze`、`tycoon`、`stack`、`slot`、`defend`、`word`、`trend`、`sort`、`merge`、`memory`、`quiz`、`lane`、`snake`、`scanner`、`decor`、`step`。材质可选：`liquid`、`cream`、`powder`、`crisp`、`metal`、`glass`、`fabric`、`electronic`、`soft`。`createPayoffSpectacle` 在通关奇观上加 `stage: "climax"`，这样过程奇观说 `beat`，通关奇观说 `win`。第一次触摸才出声，左上角喇叭可静音。
  - `audio`（`installGame` 字段，与 `assets/voice.json` 合并读取）：`{ material, play, spectacle, climax, intro, beat, win, lang }`。没写 `voice.json` 时，运行时也会从商品文案、已创建的构件和奇观里自动推断材质、玩法与台词。`bed: false` 只关掉音乐。
  - `k.markBox(id, x, y, w, h)`：登记这一帧的主要元素框。`verify` 会在 `browser.json` 里给出 `overlaps` 和 `out_of_bounds`。
- **自绘界面开关（`installGame` 里）**：
  - `noTextOverlay: true`：关掉 kit 顶部商品名横幅。自己画 HUD 时必须开。不要靠清空 `k.level.texts` 来藏这层字。
  - `ctaText`：通关按钮文案。`hideCtaProgress: true` 时不再在按钮后拼 `(3/3)`。
  - `fxWindows: [0.4, 1.2]`：卖点动画的采样秒数。`verify` 会按这些时刻补拍 `fx0`、`fx1`。
- **坐标系**：`k.design` 是逻辑像素，竖屏 `[720, 1280]`，横屏 `[1280, 720]`。视口只做等比缩放，`844×390` 不会改坐标。顶部横幅高 112（`noTextOverlay` 时为 0）。主舞台用 `y = 0.14H .. 0.86H`。通关转化托盘从 `0.73H` 开始，约占底部 27% 高度，自绘内容不要压进这块。
- **没有商品图时**：不要卡在等抠图。用 Canvas 矢量把商品外形画出来（耳机、瓶身、盒体这种简单轮廓），单文件会更小。有实拍图时仍优先用图。
  - `k._score(el, targetEl)`：推进 1 分并自动触发音效、飘字与达到 `target` 时的通关结算。
  - `k._wrong(msg)`：触发温和的错误提示，不扣分。
  - `k.render()`：请求重绘画布。
- **自动验证契约 (`moves` & `apply`)**：
  - `moves(k)`：返回当前尚未完成的合法操作数组（如 `[{ type: "swipe", id: "z1" }]` 或 `[{ type: "drag", id: "src_0", to: "vessel_0" }]`）。
  - `apply(k, m)`：程序化执行一步操作 `m`，同步推进构件内部状态（如 `this.scratch.completeZone(m.id)` 或 `this.pour.pourNext(...)`）、触发卖点奇观 `this.midSpec.trigger(...)` 并调用 `k._score(...)`，确保真机自动试玩能顺利通关并截出包含连续物理变化的过程帧 `mid.png`。

---

## 二、8 大创意类别 × 核心代码构件速查

| 类别 | 构件名称 | 适用玩法与调用签名 |
|---|---|---|
| **通用绘制与引导** | `drawContainImage` | 等比居中绘制商品或部件实物图（绝不拉伸变形）：`PlayableComponents.drawContainImage(ctx, img, x, y, w, h, pad)` |
| **通用绘制与引导** | `drawGuidePath` | 绘制从起点到终点的流光虚线、移动手指光圈与引导胶囊：`PlayableComponents.drawGuidePath(ctx, x0, y0, x1, y1, { label, color })` |
| **通用绘制与引导** | `createStepSequencer` | 多工序连续动作状态机（如开盖→倒入→涂抹）：`PlayableComponents.createStepSequencer({ steps: [{ label, verb, hint, assetKey }] })` |
| **表面擦除与反差** | `createScratchMask` | 网格面积阈值擦除/涂抹修护（擦满 65% 并停留展示后结算，自带流光笔刷轨迹与多语言百分比）：`PlayableComponents.createScratchMask({ zones: [{ id, x, y, w, h, label, beforeAsset, afterAsset, maskColor }], threshold: 0.65, holdMs: 650 })` |
| **表面擦除与反差** | `createBeforeAfterSlider` | 左右滑动分界线卷帘对比：`PlayableComponents.createBeforeAfterSlider({ x, y, w, h, beforeAsset, afterAsset })` |
| **流体倾倒与护理** | `createPourStream` | 原料瓶倾斜倒出流体液柱、落点水花飞溅与容器液位分层上升：`PlayableComponents.createPourStream({ W, H, cupLabel, cupAsset, bottles: [{ id, label, x, y, color, assetKey }] })` |
| **流体倾倒与护理** | `createMazePathfinder` | 发光星河航线循迹导航与拐点信标点亮：`PlayableComponents.createMazePathfinder({ W, H, waypoints })` |
| **流体倾倒与护理** | `createSceneDecorator` | 点选或拖拽组件布置等距场景：`PlayableComponents.createSceneDecorator({ W, H })` |
| **接物、跑酷与抓钩** | `createCatcherSpawner` | 底部移动定制容器接上方掉落的正向原料、避开干扰项，液位渐升：`PlayableComponents.createCatcherSpawner({ W, H, catcherLabel, catcherAsset, positiveItems, negativeItems, liquidColor })` |
| **接物、跑酷与抓钩** | `createClawGrabber` | 顶部横梁机械爪左右移动、下探夹起盲盒/单品：`PlayableComponents.createClawGrabber({ W, H, prizes: [{ id, label, assetKey, x, y }] })` |
| **接物、跑酷与抓钩** | `createLaneRunner` | 三车道滑动变道收集商品、避开路障：`PlayableComponents.createLaneRunner({ W, H, playerLabel, playerAsset, itemLabel, itemAsset })` |
| **物理弹射与堆叠** | `createAimFlickPhysics` | 6 袋实木台球桌/发射场、向后拉杆蓄力、瞄准折射虚线与入袋尾迹：`PlayableComponents.createAimFlickPhysics({ W, H })` |
| **物理弹射与堆叠** | `createSliceSpawner` | 手指划过刀光切开目标物（左右两半展开）：`PlayableComponents.createSliceSpawner({ W, H, items: [{ id, label, assetKey, x, y }] })` |
| **物理弹射与堆叠** | `createStackDropper` | 横向摆动对准中心点击落下堆叠（汉堡/礼盒叠高）：`PlayableComponents.createStackDropper({ W, H, layers })` |
| **物理弹射与堆叠** | `createWaveDefender` | 发射声波/光束拦截周围来袭的痛点目标（如降噪耳机消噪）：`PlayableComponents.createWaveDefender({ W, H })` |
| **棋盘消除与合成** | `createGridMatchCascade` | 真 N×M 连通同色块点击爆破消除与重力下落补位：`PlayableComponents.createGridMatchCascade({ W, H, rows: 5, cols: 5, palette })` |
| **棋盘消除与合成** | `createMergeBoard` | 拖拽两件核心成分二合一升级合成：`PlayableComponents.createMergeBoard({ W, H, pairs })` |
| **棋盘消除与合成** | `createColorQueueSort` / `createTripleTray` | 颜色队列疏通分拣 / 三合一入槽消除 |
| **转盘与卡点福利** | `createSpinWheel` / `createSlotReels` / `createTimingMeter` | 幸运大转盘抽奖 / 三列滚轴 / 指针完美区间锁定 |

> 查看本技能完整构件与奇观列表，可随时运行：`python3 "$SKILL_DIR/scripts/agent_toolkit.py" list-assets`

---

## 三、跨阶段卖点动态视觉奇观 (`createPayoffSpectacle`)

**核心原则**：商品的功能买点与促销利益（如买一送一、满减红包、8000Pa吸力、48dB降噪、丝绒爆汁）严禁只用干巴巴的静态文字框展示，必须通过 `createPayoffSpectacle` 渲染动态视觉奇观（调用 `.trigger(mode, title, subtitle)` 激活后才会在 `.draw(ctx, k.assets)` 中绘制）：

- **促销福利类**：
  - `red_packet_rain`：漫天旋转烫金红包雨与金粉（适合立减、神券、补贴、大促）
  - `coin_fountain_shower`：3D 金币喷泉瀑布（适合免单、返利、省钱）
  - `bogo_giftbox_burst`：通天金光 + 开启的红金礼盒底座 + 左右弹出「★ 正装 / +1 礼赠」勋章（适合买一送一、买二送一、第二件半价、赠品）
  - `golden_ticket_tear`：流光黑金尊享特权卡（适合免配送费、会员特权、限时预订）
- **科技性能类**：
  - `sonic_shield_pulse`：多层同心声波/能量护盾脉冲环（适合降噪耳机、除菌、防晒隔离）
  - `vortex_suction_field`：螺旋飓风向心引力场（适合扫拖机器人、吸尘器、洗地机）
  - `turbo_charge_gauge`：极速充能闪电霓虹脉冲（适合快充、碳板跑鞋高回弹）
  - `tech_matrix_scan`：全息科技网格扫描（适合智能硬件、专利配方）
- **感官品质类**：
  - `velvet_shimmer_ripple`：丝绒流光星尘涟漪（适合口红、彩妆、丝滑服饰）
  - `aroma_splash_bloom`：冰爽皇冠水花与香气光斑升腾（适合生椰拿铁、鲜榨果汁、茶饮）
  - `barrier_heal_wave`：水润蜂窝肌底愈合光波（适合修护水乳、双萃精华）
  - `juicy_burst_particles`：黄金爆汁/酥脆慢镜飞溅（适合厚牛汉堡、零食、水果）
- **荣誉高潮类**：
  - `royal_medal_stamp`（皇家火漆金奖盖印）、`legendary_beam_pedestal`（传奇通天光柱解锁）、`neon_combo_fever`（霓虹连击光框）、`spotlight_confetti_finale`（双追光灯礼花盛典）

---

## 四、推荐的 `game.js` 黄金代码结构范式

```javascript
PlayableKit.installGame({
  id: "custom_interactive_ad",
  fullTakeover: true,

  setup: function (k) {
    var W = k.design[0], H = k.design[1];
    this.P = window.PlayableComponents;
    // 1. 初始化本关选定的主玩法构件（如 createPourStream / createScratchMask / createAimFlickPhysics 等）
    // 2. 初始化过程买点奇观与通关高潮奇观（仅在 trigger 后才会激活显示）：
    this.midSpec = this.P.createPayoffSpectacle({
      W: W, H: H, mode: "aroma_splash_bloom", title: k.text("sp_0", "")
    });
    this.climaxSpec = this.P.createPayoffSpectacle({
      W: W, H: H, mode: "red_packet_rain", stage: "climax", title: k.text("sp_1", k.text("sp_0", ""))
    });
  },

  onDown: function (k, p) {
    if (k.currentScreen().kind !== "play") return false;
    return true;
  },
  onMove: function (k, p) {
    if (k.currentScreen().kind !== "play") return false;
    return true;
  },
  onUp: function (k, p) {
    if (k.currentScreen().kind !== "play") return false;
    return true;
  },

  tick: function (k, dt) {
    var sec = dt > 2 ? dt / 1000 : (dt || 0.016);
    if (this.midSpec) this.midSpec.tick(sec);
    if (this.climaxSpec) this.climaxSpec.tick(sec);
  },

  draw: function (k, ctx, W, H) {
    // 1. 使用 this.P.drawContainImage 将 k.assets.product / product_src / product_dst / product_after 绘制在主舞台安全区 (0.15H..0.85H)
    // 2. 绘制主玩法构件状态与连续物理转化（当 k.state.score >= 1 时，确保画面呈现清晰的流体液柱/擦除轨迹/入袋尾迹与达成态过渡）
    // 3. 绘制跨阶段卖点动态奇观：
    if (this.midSpec) this.midSpec.draw(ctx, k.assets);
    if (this.climaxSpec) this.climaxSpec.draw(ctx, k.assets);
  },

  moves: function (k) {
    if (k.currentScreen().kind !== "play" || k.state.won || k.state.lost) return [];
    // 返回下一步待完成的操作
    return [{ type: "tap", id: "step_0" }];
  },

  apply: function (k, m) {
    if (k.currentScreen().kind !== "play" || k.state.won) return false;
    // 同步推进构件状态、触发过程卖点奇观，并调用 k._score()
    if (this.midSpec) this.midSpec.trigger();
    k._score({ id: m && m.id });
    if (k.state.won && this.climaxSpec) this.climaxSpec.trigger();
    k.render();
    return true;
  }
});
```

---
name: code2image-art-assets
description: "Turns a brief and 1–N reference images into a drop-in art bundle for HTML playables: routes each asset to code-drawn SVG, an image-model sprite sheet, or a Blender GLB model, then crops, mattes, verifies and packages it with manifest, atlas and loader code. Use for playable ad art, UI cutouts, batch sprites, card faces and 3D props."
metadata:
  version: "4.0.0"
  skill_type: "generator"
  media: image
entry-scripts: [art.py]
---

# 试玩美术素材

把一个试玩需求变成下游能直接 `loadAssets()` 的素材包：独立 PNG、GLB、`manifest.json`、`assets.js`、`contact-sheet.png`。

## 五步

```
① 定素材 → ② 路由 → ③ 生产 → ④ 审查 → ⑤ 交付
```

| 步骤 | 你做 | 产出 |
|---|---|---|
| ① 定素材 | 按试玩流程推清单，写计划 | `plan.json` |
| ② 路由 | 决定每项资产走哪条链 | 每项的 `chain` |
| ③ 生产 | 调 `image_generate`；脚本跑 `run` / `render` | 原始素材 + GLB |
| ④ 审查 | 看一次总览图，填证据 | `review.json` |
| ⑤ 交付 | 跑 `deliver` | 发行包 + 可选 ZIP |

脚本通过 `run_skill_script` 执行，`args` 是字符串列表，最后一行是 JSON 信封：

```json
{"skill": "code2image-art-assets", "script": "art.py", "args": ["doctor"], "timeout": 120}
```

`run` / `render` 设 `timeout: 300`，三维资产按 1–2 个一批。

脚本不调生图，也不调视觉模型：生图用 `image_generate`，看图用 `vision_analyze`，都由你发起。

---

## ① 定素材

先讲清试玩怎么玩，再决定要哪些文件。开工前想明白四件事：

1. **几屏？** 开局 / 对局 / 结算，各屏元素不同。
2. **玩家操作什么？** 点的、拖的、连的、选的。
3. **本局用什么颜色、多少格？** 决定要不要做变体。
4. **哪些交给程序画？** 文字、数值、进度、粒子、描边。

**每项资产都要能回答「在哪个屏幕、被哪个对象使用」。** 答不出来的不进清单。试玩用不到的面板、商店、设置页不必补齐。

### 参考图取够用即可

| 参考图 | 什么时候看 |
|---|---|
| 核心对局图 | 必看：主色、版式、物件造型 |
| 操作／结果状态图 | 有明确成功/失败或选中反馈时看 |
| 菜单、商店、设置 | 试玩包含菜单才看 |
| 其他语言同布局 | 跳过，文案由程序填 |
| 同一对象的重复状态 | 跳过，状态由代码或一次生成得到 |

出现新造型或证据不足时再补看。回复里说清用了哪几张、为什么，不要把抽样说成全量审查。

对看过的图记两件事：它提供了什么、它提供不了什么。商店截图含系统 UI，只能取配色和布局；角色立绘转成造型描述；单张 3D 截图只能参考风格。

判断标准只有一条：**下游写这个试玩时，真的会 `get(key)` 它吗？**

### 状态默认只出 normal

`pressed` / `disabled` 优先交给下游（位移、压暗、透明度、描边）。只有状态改变了造型、纹理或图标时才出独立 PNG。

去掉状态要补上反馈说明：在 `purpose` 或交付说明里写清下游负责什么（如「按下 y+2、亮度 ×0.9」）。

需求里缺的信息（配色、字体、图标造型）自行决定并说明；用户给了参考图就视为可用，记 `user_owned`。

### 写计划

字段与逐项说明见 [planning.md](references/planning.md)，形状见 `assets/schemas/asset-plan.schema.json`。

```json
{
  "schema_version": "3.0",
  "run_id": "my-playable",
  "references": [
    {"id": "ref1", "file": "ref/board.png", "analysis": "暖奶油底、橙色主色、粗描边", "license": "user_owned"}
  ],
  "style": {"preset": "soft_casual", "description": "圆润、粗描边、高饱和"},
  "budget": {"max_assets": 20, "max_model_calls": 2, "max_delivery_bytes": 16777216},
  "assets": [
    {"key": "btn_play", "type": "ui", "size": [240, 80], "purpose": "完整按钮，含文案",
     "code": {"template": "ui_button", "params": {"label": "开始"}}},
    {"key": "chest", "type": "sprite", "size": [160, 160], "purpose": "对局中可拖拽",
     "model": {"prompt": "closed wooden chest with bronze trim, standalone", "sheet_group": "props"}},
    {"key": "car", "type": "model", "size": [256, 256], "purpose": "结算页可旋转展示",
     "code": {"model": {"recipe": "parts", "parts": [
       {"name": "hull", "type": "box", "size": [3.6, 1.3, 0.7], "position": [0, 0, 0.66]}]}}}
  ],
  "image_model": {"model": "hy-image-v3.5-preview"}
}
```

`purpose` 写下游怎么用（完整按钮／无字底板／文本底板／可染色特效），它会进 manifest、总览图标签和审查骨架。

**合板规则**：只有 `type`、`size`、`sheet_group` 三者全同才共用一张拼板。尺寸不同必然拆板，各付一次调用——想省调用就把同类道具的 `size` 写一样。

```json
{"skill": "code2image-art-assets", "script": "art.py", "args": ["validate", "--plan", "plan.json"]}
```

`validate` 返回 `code_jobs` / `model_sheets` / `sheet_breakdown` / `warnings`，付费前先看这一眼。

---

## ② 路由

| 资产 | 链路 |
|---|---|
| 按钮、面板、进度条、箭头、数字块、牌面、地贴 | `code2image` |
| 程序纹理、渐变、描边字、简单图标 | `code2image` |
| 下游要旋转／换视角／`model()` 加载 | `model_3d`（GLB） |
| 可接受低模近似的可旋转道具 | `model_3d`（GLB） |
| 更看重视觉相似度、固定镜头、无需旋转 | `image_model` 或代码精灵 |
| 人物立绘、厚涂、照片质感、复杂插画 | `image_model` |
| 大背景 | `image_model`，单独一张 |

`chain` 留 `auto` 时判定顺序固定：有 `code.model` → `model_3d`；有 `code.template` / `code.svg` → `code2image`；只有 `model.prompt` → `image_model`。

三维链是**程序化几何拼装**，不是参考图到网格的重建。它能拼出可辨识的低模道具，轮廓精度低于贴图。要「按参考图直接生成相似模型」需要 image-to-3D 后端。

判据是下单用途，不是画面里看起来有没有体积：

- 一旦写成 `type: model`，就必须交付可加载的 GLB。三视图、精灵图都不能顶替。
- 固定镜头、等轴测、只平移不构成选三维或选二维的理由，看下游要不要旋转和相似度要求。
- 单张截图只能说明画面有立体感，不能证明源素材是模型文件。描述成「按可旋转需求交付 GLB」，不要说「源文件就是 GLB」。

三维细节与部件写法见 [code-and-3d.md](references/code-and-3d.md)。

---

## ③ 生产

### 有生图资产：两次 run

第一次 `run` 只做预检并写出拼板请求：

```json
{"skill": "code2image-art-assets", "script": "art.py", "args": ["run", "--plan", "plan.json", "--run", "runs/my-playable"], "timeout": 300}
```

返回 `stage=awaiting_images`（退出码 0，属正常中间态）与 `pending_sheets`。同一回合内并行做两件事：

**A. 逐张调 `image_generate`**，存到各 `output_path`。

**B. 调 `render`**，跑代码链：

```json
{"skill": "code2image-art-assets", "script": "art.py", "args": ["render", "--plan", "plan.json", "--run", "runs/my-playable"], "timeout": 300}
```

`render` 按 `execution.code_workers` 并发（默认 2）。两条链互不依赖，串行等于白等。

### 拼板落地后

1. 用一次 `vision_analyze` 看整张 `sheet.png`：对象齐全、彼此独立、无跨格粘连、顺序与 `items` 一致。
2. 用 `mask` 从真实像素算框，不要目测：

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["mask", "--plan", "plan.json", "--run", "runs/my-playable",
          "--sheet-id", "sheet_xxx", "--image", "runs/my-playable/sheets/sheet_xxx/sheet.png",
          "--write-masks"]}
```

`mask` 采样边框众数定背景色，只把从边框连通的区域判为背景，按连通域分离主体，按 `sheet["items"]` 声明顺序写 `matches/<sheet>.json`。`--write-masks` 额外产出真 alpha mask。

主体数不符报 `sheet_subject_count_mismatch`，两主体挤进一格报 `sheet_slot_conflict`，两种情况都不写匹配记录。

`mask` 的记录是 `reviewer: "algorithm"` / `decision: "geometry_approved"`：证明框里有独立主体，不等于视觉批准。主体身份与朝向仍要靠那一次看图。

3. 第二次 `run` 带上拼板和模型名：

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["run", "--plan", "plan.json", "--run", "runs/my-playable",
          "--sheet", "sheet_xxx=runs/my-playable/sheets/sheet_xxx/sheet.png",
          "--model", "hy-image-v3.5-preview"], "timeout": 300}
```

`--model` 记录真实生图模型名（也可用 `ASSET_IMAGE_MODEL` 或 `plan.image_model.model`），缺了报 `model_identity_missing`。

### 纯代码需求

一次 `run` 直达 `stage=built`：

```json
{"skill": "code2image-art-assets", "script": "art.py", "args": ["run", "--plan", "plan.json", "--run", "runs/my-playable"], "timeout": 300}
```

`missing` 非空说明有资产没落地，先修再打包。

### 重跑与复用

代码资产按**单资产指纹**复用：模板/SVG 参数、解析后样式、尺寸、状态、锚点、渲染器与源码摘要一致，且文件摘要未变，才跳过。改了一个资产只会重绘它自己。加 `--no-reuse-renders` 强制重渲。

拼板按完整输入指纹复用：拼板字节、匹配记录与 mask 摘要、slot 几何、模型名与提示词摘要。改图或改框后重跑一定重切。

包内容一变，旧的 `review.json` 与 proof 自动失效，需要重新出证据。

拼板分组、提示词与匹配记录格式见 [image-sheets.md](references/image-sheets.md)。

---

## ④ 审查

`run` 会在 `bundle/contact-sheet.png` 把全部素材铺成一张图，每格标 `key` 和 `purpose`。**看这一张就是完整视觉审查**。

核对：每项都有图、主体完整未裁切、透明背景干净、多状态确有差异、配色与参考一致、`facing` 与声明相符。

按 `purpose` 判断，不要一律要求加装饰：

| purpose | 合格标准 |
|---|---|
| 完整按钮 | 文案、图标、描边齐全 |
| 无字按钮底板 | 中间留白是正确的，文案由程序绘制 |
| 动态文本底板 | 对比度足够、留出安全边距 |
| 可染色特效 | 中性色或白色底，彩色反而不可染 |

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["review", "--plan", "plan.json", "--bundle", "runs/my-playable/bundle", "--template"]}
```

`--template` 打印证据骨架：`bundle_digest` 已绑定当前包，`assets` 列出每项 key、sha256 与 purpose。填好 `notes` 和每项 `decision` 后存文件，走 `--evidence` 或直接交给 `deliver`。占位文字原样返回会被拒绝。

`bundle_digest` 只覆盖真实资产，重新生成总览图不会让审查失效。

## ⑤ 交付

### 浏览器证据

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["qa", "--plan", "plan.json", "--bundle", "runs/my-playable/bundle",
          "--proof", "runs/my-playable/proof.json"]}
```

`qa` 起本地 HTTP 服务，用真实浏览器加载 `assets.js`，逐项 `image()` / `draw()` / `model()`，统计实际绘制像素。

`loaded` 与 `rendered` 分开记录：GLB 解析成功只算 `loaded`，必须有 WebGL 真实绘制才算 `rendered`。

proof 必须写在 bundle 之外（写进去会改变它要认证的摘要）。proof 绑定当前 `bundle_digest`，改动加载代码或资产后自动失效。

没有可用浏览器时返回 `browser_missing`，不会写出没观测到的 `loaded: true`。

### 一条命令打包

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["deliver", "--plan", "plan.json", "--bundle", "runs/my-playable/bundle",
          "--evidence", "review-evidence.json", "--proof", "runs/my-playable/proof.json",
          "--out", "outputs/my-playable", "--zip"], "timeout": 300}
```

`deliver` 依次做：写 `review.json` → 校验技术、浏览器、视觉三项 → 复制成发行包 → 可选打 ZIP。任一项不过就报错并指出缺什么。

分步执行等价：`review --evidence` → `verify --proof` → `pack --proof --zip`。

**证据不齐时可以显式降级：**

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["pack", "--plan", "plan.json", "--bundle", "runs/my-playable/bundle",
          "--out", "outputs/my-playable", "--candidate"]}
```

候选包带 `CANDIDATE.md`，包内 `manifest.json` 与 `checks.json` 都标 `candidate`，`release_approved` 恒为 false。缺浏览器或视觉证据可降级；缺图、未抠图、损坏资产会直接报 `candidate_unfit`，不会导出。

### 二维交付门槛

拼板是中间产物。每个 sprite / UI 必须是独立、真透明、轮廓完整的 PNG。

顺序：让 `image_generate` 直接给透明背景；否则用纯色背景生成，再 `mask --write-masks` 抠出 alpha。纯色背景本身没问题，没做完抠图才是问题。

### 交付物

```
manifest.json      资产索引：来源、锚点、尺寸、状态、摘要、朝向、gltf_loader
images/            独立 PNG
models/            按需 GLB
previews/          三维预览图（同时进总览图）
vendor/            含 GLB 时的 gltf-loader.js 与 three.module.js
atlas.json         按需图集
contact-sheet.png  全部素材的带标签总览
assets.js          loadAssets() / image() / draw() / model()
HANDOFF.md         下游接入说明
checks.json        技术校验结果
review.json        视觉审查记录
```

下游用法：`loadAssets()` 取清单，`image(key, state)` 取图，`draw()` 按锚点绘制，`model(key)` 加载 GLB。`model()` 返回的 gltf 带 `scene.userData.asset`（key / bounds / collider / units / up_axis）。声明 `facing` 的资产可直接据 manifest 决定翻转或动画方向。

`previews/` 是审查缩略图，不能当模型用。

---

## 命令

| 命令 | 用途 |
|---|---|
| `run` | 默认入口：预检 + 渲染 + 建包 |
| `render` | 只跑代码链，与 `image_generate` 同回合并行 |
| `validate` | 查计划与拼板分组，不落盘 |
| `mask` | 从拼板算 bbox 与 alpha mask |
| `review` | `--template` 出骨架，`--evidence` 落盘 |
| `qa` | 真实浏览器加载并写 proof |
| `verify` | 技术校验（GLB、图集、覆盖率、证据绑定） |
| `deliver` | 记录审查 + 校验 + 打包，`--zip` 出压缩包 |
| `pack` | 分步发布；`--candidate` 导出未获批包 |
| `doctor` | 环境排查 |
| `precheck` | 付费前检查能力 |

`prepare` / `assets` / `finalize` 只用于恢复中断的运行。

## 常见错误

| 错误码 | 处理 |
|---|---|
| `plan_invalid` | 按 `message` 修字段 |
| `budget_assets` / `budget_model_calls` | 超预算；合并尺寸或减少状态 |
| `template_unknown` / `param_invalid` | 换模板或修参数 |
| `svg_forbidden` / `svg_external` | SVG 含禁用元素或外部引用 |
| `font_glyph_missing` | 缺字体覆盖；装 CJK 字体 |
| `cairosvg_missing` | 宿主未装依赖 |
| `blender_missing` | 三维不可用；设 `ASSET_BLENDER_PATH` |
| `model_requires_blender` | `type: model` 缺 `code.model` |
| `model_type_required` | 给了 `code.model` 但类型不是 `model` |
| `model_identity_missing` | 切图没记生图模型名；补 `--model` |
| `sheet_subject_count_mismatch` | 主体数与计划不符；重生成或改格数 |
| `sheet_slot_conflict` | 两主体挤进一格；拒绝错贴标签 |
| `sheet_mask_invalid` | 背景非纯色；改纯色重生成 |
| `subject_not_transparent_or_clipped` | 没抠图或主体被裁；跑 `mask --write-masks` |
| `three_runtime_missing` / `gltf_loader_missing` | 包内缺三维运行时；重跑 `run` |
| `proof_unbound` / `proof_stale` | 证据缺摘要或与当前包不符；重跑 `qa` |
| `release_pending` | 证据不齐；看 `message` 补 `qa` 或 `review` |
| `candidate_unfit` | 候选包里有硬失败；先修资产 |

## 参考

- 计划字段与路由：[planning.md](references/planning.md)
- 代码链与三维部件：[code-and-3d.md](references/code-and-3d.md)
- 拼板、提示词与匹配：[image-sheets.md](references/image-sheets.md)
- 交付、审查与发布：[delivery-review.md](references/delivery-review.md)
- 环境、依赖与故障：[runtime-setup.md](references/runtime-setup.md)

计划 schema：`assets/schemas/asset-plan.schema.json`；交付 schema：`assets/schemas/delivery.schema.json`；风格预设：`assets/styles.json`。

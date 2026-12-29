# 交付、审查与发布

## 目录
- 三方证据
- 视觉审查
- 浏览器证据
- 打包与状态
- 交付物

## 三方证据

正式发布要三样东西同时成立，各自绑定当前 `bundle_digest`：

| 证据 | 产生方式 | 证明什么 |
|---|---|---|
| 技术校验 | `verify` | 文件齐全、摘要一致、GLB 合法、alpha 真实 |
| 浏览器证据 | `qa` | 下游 API 真的加载并绘制出来 |
| 视觉审查 | `review` | 有人真的看过这套图 |

任一项不成立就不能正式发布，可以导出明确标注的候选包。

## 视觉审查

`run` 在 bundle 根目录生成 `contact-sheet.png`：全部素材铺一张图，每格标 key 与 purpose，透明处为棋盘格，缺文件显示 `MISSING`，解码失败显示 `UNREADABLE`。

用一次 `vision_analyze` 看这张，核对：每项都有图、主体完整、透明背景干净、多状态确有差异、配色与参考一致、`facing` 与声明相符。

按 `purpose` 判断，不按「装饰够不够」判断：

| purpose | 合格标准 |
|---|---|
| 完整按钮 | 文案、图标、描边齐全，视觉平衡 |
| 无字按钮底板 | 中间留白正确，文案由程序绘制 |
| 动态文本底板 | 对比度足够、留安全边距 |
| 可染色特效 | 中性色或白色底；彩色反而不可染 |

单个文件读不出只标 `UNREADABLE` 并进 `warnings`，不会让整批资产判 failed。

发现问题就回对应阶段修（模板参数错改计划，模型素材错重生成），不要逐张再看一遍。

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["review", "--plan", "plan.json", "--bundle", "runs/x/bundle", "--template"]}
```

`--template` 打印证据骨架：`bundle_digest` 绑定当前包，`assets` 逐项列出 key、sha256 与 purpose。填好 `notes` 与每项 `decision` 后存文件，用 `--evidence` 落盘。

要求：`reviewer` 为 `vlm` 或 `human`、`notes` 写实际观察到的问题、`assets` 覆盖全部资产、每项 `viewed: true` 且 `decision` 为 `approved` / `rejected`。占位文字原样返回会被拒绝。

`bundle_digest` 不含 `contact-sheet.png`：它是从资产派生的审查辅助图，重新生成不该让看过同一批像素的审查失效。

## 浏览器证据

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["qa", "--plan", "plan.json", "--bundle", "runs/x/bundle", "--proof", "runs/x/proof.json"]}
```

`qa` 起本地 HTTP 服务，用真实浏览器加载 `assets.js`，逐项 `image()` / `draw()` / `model()` 并统计实际绘制像素。

**`loaded` 与 `rendered` 分开。** GLB 场景图解析成功只算 `loaded`；`rendered` 要求 WebGL 真实绘制并在 framebuffer 里数到非背景像素。Blender 预览图不能替代。

**proof 写在 bundle 之外。** 它记录当前 `bundle_digest`，写进 bundle 会改变自己要认证的摘要。改动加载代码或资产后旧证据自动失效。

没有可用浏览器时返回 `browser_missing`，`detail` 说明是包未安装还是浏览器二进制起不来，`fallback` 提示可用候选包。它不会写出没观测到的 `loaded: true`。

## 打包与状态

```json
{"skill": "code2image-art-assets", "script": "art.py",
 "args": ["deliver", "--plan", "plan.json", "--bundle", "runs/x/bundle",
          "--evidence", "review-evidence.json", "--proof", "runs/x/proof.json",
          "--out", "outputs/x", "--zip"]}
```

一次完成：写 `review.json` → 校验三项 → 复制发行包 → 可选打 ZIP。不过就报错并指出缺哪项证据。

分步等价：`review --evidence` → `verify --proof` → `pack --proof --zip`。

状态流转：

```
candidate → technical_pass → approved
```

`approved` 需要三项证据同时成立。`pack` 只接受已批准包，并会在当前证据下重新校验。

证据不齐时用 `pack --candidate`：包内 `manifest.json` 与 `checks.json` 都标 `candidate`，`release_approved` 恒为 false，带 `CANDIDATE.md`。缺图、未抠图、损坏资产会报 `candidate_unfit`，不会导出。

## 交付物

```
manifest.json      资产索引：来源、锚点、尺寸、状态、摘要、朝向、gltf_loader
images/            独立 PNG
models/            按需 GLB
previews/          三维预览图，同时进总览
vendor/            含 GLB 时随包的 gltf-loader.js 与 three.module.js
atlas.json         按需图集
contact-sheet.png  带标签总览
assets.js          loadAssets() / image() / draw() / model()
HANDOFF.md         下游接入说明
checks.json        技术校验结果
review.json        视觉审查记录
CANDIDATE.md       仅候选包
```

下游接入：

```js
const api = await loadAssets();            // 从 ./assets.js
const img = await api.image('btn_play');   // 二维
api.draw(ctx, 'chest', x, y, 'normal', 1); // 按 pivot 绘制
const gltf = await api.model('car');       // 三维
```

`model()` 返回的 gltf 带 `scene.userData.asset`（key / bounds / collider / units / up_axis），不需要自己猜包围盒。声明 `facing` 的资产可直接据 manifest 决定翻转或动画方向。独立 PNG 始终可用，不要把整张拼板当游戏素材。

`previews/` 是审查缩略图，不能当模型用。

SVG / blend / 原始拼板留在运行目录，不进发行包。

# Playable 广告素材渠道送审规格（单一真相源）

> 本文件是 `scripts/audit.py` 通用联盟口径所判定 12 条约束的**唯一口径来源**；按平台口径（`--platform <id>`）的差异见本文 §8，平台数值以 `platforms.json` 为准。早期的展示用图（交付形态与硬约束 HTML）不随 skill 发布，也不作为判定依据。

适用范围：可玩广告（Playable Ads）素材交给海外广告渠道**官方送审/投放**时的技术验收。两种交付形态二选一：单文件 HTML5 或 zip 包。本 skill 同时支持两种形态。

### 官方原文与本 skill 判定的对齐说明（2026-11-21）

下方 12 条是官方原文的分项转述。为便于静态判定，本 skill 对少数条目做了**明确标注的保守化**；这些保守化不是官方原文要求，是"宁严勿松"的本地选择，`needs_human` 一律仍阻塞 `submit_ready`，不会偷偷放行：

| 官方原文 | 本 skill 判定 | 是否原文要求 |
|---|---|---|
| "No external network calls... e.g. XMLHttpRequest is not allowed" / "No dynamic asset loading from external network" | 硬编码外链 URL → `failed`；库 API 存在但参数是动态 → `needs_human`；无 → `passed`。原文禁的是**外部调用行为**，非库 API 词本身 | 行为判定=原文；needs_human 分层=保守化 |
| "Must work without mraid.js or similar frameworks" | 无守卫的裸 `mraid.open/init/start` → `failed`；有 stub 或 typeof/window.mraid 守卫 → 不计依赖 | ✅ 原文 |
| "portrait orientation and responsive across multiple resolutions" | viewport meta 或响应式信号 → 正向证据；都没有 → `needs_human`（真机确认），**不因缺 viewport meta 直接 failed** | ✅ 原文未指定 viewport meta 这一实现 |
| "(Must) window.open(url,'_self')" | 仅 CTA 跳转写法受此约束；`mraid.open("")` 空探测不算 CTA bad pattern，归 mraid 依赖判定 | ✅ 原文 |
| 5MB / 2MB 未定义十进制/二进制 | 判定用二进制（5,242,880 / 2,097,152），报告同时给十进制参考 | ⚠️ 口径假设（原文未定义） |
| zip 整包 5MB 未定义「上传的 zip 文件」还是「解包后成员之和」 | 两个数都写入证据。Meta、Google（`platforms.json` 的 `zip_size_measure=zip_file`）按上传 zip 文件字节判。未写明的平台（含不带 `--platform` 的通用口径）两边都在限内才 `passed`，都超限才 `failed`，一侧超限一侧没超则 `needs_human`。`index.html` 2MB 仍按该成员文件的字节。`Z2_COUNT` 只数文件个数 | ⚠️ 口径假设；Meta/Google 按已确认的上传文件口径对齐 |
| 素材权利 | R1_RIGHTS 三级判定 | ⚠️ 原文未提版权，是平台侧附加闸门 |

## 0. 体积口径（写死，避免争议）

| 名称 | 字节阈值 | 说明 |
|---|---|---|
| 5 MB | **5,242,880** | `5 × 1024 × 1024`，二进制口径 |
| 2 MB | **2,097,152** | `2 × 1024 × 1024` |
| 100 文件 | 100 | zip 内文件条目数（含 `index.html`，不含目录条目） |

- 审计报告同时给出十进制（5,000,000 / 2,000,000）参考值，但**判定以二进制阈值为准**。
- 单文件 HTML：S2 比的是这个文件自己的字节。
- zip：S2 同时记录 `zip_file_bytes`（磁盘上的 zip）和 `uncompressed_bytes`（各成员解包后的长度之和）。Meta 与 Google 的上限作用在上传的 zip 文件上。其它没有写明计量对象的平台，两个数不一致时不判 `failed`，标 `needs_human`。Z3 的 index.html 上限始终用该成员的字节，Z2 只数文件个数。
- base64 会使体积涨约 33%；`transform` 的"原始素材压到 3.5 MB"是**建议值**（3,670,016 字节），不是硬门。

## 1. 两种交付形态

### A. 单文件 HTML5（mode=single）
1. 后缀必须是 `.html` 或 `.htm`。
2. 整个文件 ≤ 5 MB（5,242,880 字节）。
3. JS / CSS / 图片 / 音频全部内联，不依赖任何运行时外部资源。
4. 图片转 base64 data URI（`data:image/...;base64,...`）。
5. 代码内联进该文件本身。

### B. zip 包（mode=zip，iOS/Android 全版位）
6. 根目录必须有 `./index.html`。
7. 整包 ≤ 5 MB（计量见 §0）；包内文件 ≤ 100 个（只数个数，体积不在这一条里重复判）。
8. `index.html` 自身 ≤ 2 MB（2,097,152 字节）。
9. 其他资源可放子目录，但 HTML 内必须写成相对路径（如 `assets/splash.png`），不得是绝对路径或外部 URL。
10. 其余约束（网络/CTA/竖屏/素材权利）与单文件完全一致。

## 2. 两种形态共同硬约束

11. **不依赖 mraid.js 等框架 + 0 外部网络调用 + 竖屏多分辨率响应式 + 禁止运行时从网络动态加载任何资源。**
    - 不依赖框架：素材不能因缺失 `mraid.js` 等 SDK 而无法运行。**无守卫的裸** `mraid.open/init/start` → `failed`；`window.mraid = window.mraid || {...}` 兼容 stub 或 `typeof mraid !== 'undefined'` / `window.mraid &&` 守卫 → 视为有防护，不计依赖。
    - 0 外部网络调用（原文禁的是**调用行为**）：硬编码外链 URL（`fetch('http...')`/`XHR.open('http...')`/`src|href="http..."`/CSS `url(http...)`）→ `failed`；仅出现 `XMLHttpRequest`/`fetch`/`@font-face` 等库 API 词但参数为动态变量、无硬编码外链 → `needs_human`（静态无法证明，仍阻塞）；完全没有 → `passed`。CTA 商店跳转（导航）不算资源请求。
    - 竖屏 + 多分辨率：有 `width=device-width` viewport 或 `@media`/`innerWidth`/`vw/vh` 等响应式信号 → 正向证据；两者都无 → `needs_human`（真机确认），**不因缺 viewport meta 直接 failed**（原文未指定该实现）。
    - 禁止运行时从网络动态加载任何资源（与"内联"是同一约束的运行时侧面）。

## 3. 唯一 (Must) 硬要求

12. **CTA 点击必须用 `window.open('app store url', '_self')`。**
    - 不能只用 `location.href`、`<a target="_blank">`、`window.open(url,'_blank')` 替代。渠道 SDK 在 WebView 里拦截 `window.open(...,'_self')` 做落地页接管与点击归因；写法不对会"点了下载没反应"或被拒审。
    - 关于 `mraid.open()`：官方 Must 只强制"用户点 CTA 时用 window.open"，并未点名 mraid.open 为禁用写法；`mraid.open("")` 这类**空探测不是 CTA 跳转**，不计入 CTA bad pattern，改由第 11 条"不依赖 mraid"判定。真实 CTA 若仅用 `mraid.open(url)` 而无 `window.open('_self')`，仍无法被静态证明合规 → `needs_human`。
    - `_self` 指当前窗口导航；URL 按 iOS(App Store) / Android(Google Play) 给对应地址（通常由平台注入或按 UA 判断）。
    - zip 包里该调用**只需出现一次**（官方原文 "only needs to be called once"）。
    - 与"禁止外部网络请求"不矛盾：那是禁数据请求/资源加载，商店跳转是导航例外。

## 4. 素材权利（平台侧附加闸门，非上述 12 条但为交付前置）

- 内嵌第三方原版像素、标 `research_only` / `deployable=false` 的素材：**阻塞**，不得作为对外投放终版。
- 对外投放必须换成自有/授权素材（`deployable=true`）。
- 判定分三级：明确 `deployable=true` 且有授权链证据 → passed；`research_only` / `deployable=false` → blocked；无任何标记 → `needs_human`（不默认放行也不默认阻塞）。
- 素材权利转换**绝不自动执行**，必须人工替换并登记。

## 5. 判定三态 + 不适用

| 状态 | 含义 |
|---|---|
| `passed` | 机器可证或证据充分，该项通过 |
| `failed` | 机器确认违反硬约束 |
| `needs_human` | 需人工判断/提供证据（如素材权利、真机观感） |
| `not_applicable` | 该形态下不适用（如单文件形态下的 zip 专属条目） |

**`submit_ready` 只有在没有任何 `failed` 且没有任何 `needs_human` 时才可为 true。** 工具不替用户宣布验收通过。

## 6. 静态扫描的规范化（必须先剥后扫，防误报）

平台静态检查会扫 `http(s)://` 字面量，连注释、内嵌 JSON 里的说明文字都可能误报。`network.scan` 必须按以下顺序处理原始文本：

1. 剥 HTML 注释 `<!-- ... -->`；
2. 剥 JS 单行注释 `//...` 与块注释 `/*...*/`（需正确处理字符串里的 `//`，不误伤 data URI / URL 字符串）；
3. 剥内嵌 JSON/纯说明性文本中的 http 字面量（非 `src`/`href`/fetch/XHR 目标的不计为请求）；
4. 再对剩余代码扫真实外部请求点：`XMLHttpRequest`、`fetch(`、`WebSocket(`、`src|href|url(` 指向 `http(s)://` 或 `//host`、`@import` 外链、`@font-face` 外链。

`cta.check` 同理在剥注释后的代码上判定，避免注释里的示例 `window.open` 被当成真实 CTA。

## 7. 与相邻 skill 的边界

- 本 skill **不生成/重建游戏**，只验收与合规化既有产物。
- 素材权利标记若上游已产出（`playable-forge` 等），本 skill 消费该标记，不重复定义；缺标记则按三级判定标 `needs_human`。
- 浏览器回放**不自研、不跨 skill 借用**：`report` 输出 `needs_replay:true` 与生成回放证据的原则要求，由主 Agent 用宿主可用浏览器能力或平台官方预览工具产出；本 skill 只校验回放证据是否绑定当前产物哈希。
- `cta.check` 查的是"写法是否合规"（渠道 Must），与"CTA 目标 URL 是否被改动"是两件事，不互相替代。

## 8. 平台口径（`audit/cta/network --platform <id>`）

不带 `--platform` 时，上面 12 条按通用联盟口径判定（保守、最严）。带 `--platform` 时只在以下几点换成该平台的值，其余不变：

| 条目 | 通用联盟口径 | 平台口径 |
|---|---|---|
| S2/Z2/Z3 大小与文件数 | 5MB / index 2MB / 100 文件。zip 的 5MB 见 §0：未写明计量对象时两个数不一致标 `needs_human` | 上限取 `platforms.json` 的 `size_caps` / `file_count_cap`。zip 计量取 `zip_size_measure`：`zip_file` 按上传文件，缺省 `unspecified` 与通用口径相同。Z2 只数文件，Z3 按 index.html 成员字节 |
| S3/S5/Z4/C1 外链 | 任何外链都违规 | 只额外放行该平台官方 SDK（`cta_api_catalog.*.script_url`：Google `exitapi.js`、Pangle `playable-sdk.js`） |
| C1 mraid 依赖 | 未守卫的 `mraid.open` 判失败 | 容器自带 MRAID 的平台（CTA 为 `mraid.open` 或要求补 stub）不判依赖 |
| M1 CTA | 必须 `window.open(url,'_self')` | 必须出现该渠道自己的 CTA 调用；渠道 CTA 未核实则 `needs_human` |
| P1_PLATFORM（新增） | 不适用 | C 级证据、CTA 未核实、未实现的改造、生命周期未接线 → `needs_human`（任何产物修改都无法消除） |

`location.href=` / `location.assign()` / `<a target=_blank>` 在两种口径下都判 CTA 失败。

## 9. 12 条通用规则与平台口径的关系

12 条通用规则是**基线**，不是 19 个目标以外另起炉灶的口径：

1. **不带 `--platform` 时**：`audit` / `cta` / `network` 直接按 12 条通用规则判定，保守且最严。
2. **带 `--platform <id>` 时**：只有下表这几类换成平台值，其余仍按 12 条执行：
   - S2/Z2/Z3 大小与文件数：上限取 `platforms.json` 的 `size_caps` / `file_count_cap`；zip 的 5MB 计量取 `zip_size_measure`（见 §0）；
   - S3/S5/Z4/C1 外链：只额外放行该平台官方 SDK URL；
   - C1 MRAID 依赖：容器自带 MRAID 的平台不把 `mraid.open` 当依赖；
   - M1 CTA：换成该渠道自己的 CTA 签名；
   - P1_PLATFORM：C 级证据、CTA 未核实、未实现改造、生命周期未接线 → `needs_human`。
3. **具体平台覆盖通用规则示例**：例如 Meta 单 HTML 2MB（比通用 5MB 严）、Google 放行 `exitapi.js`、Yandex 3MB/20 文件且禁音视频、AppLovin/Unity/通用 MRAID 用 `mraid.open`、bid_response 产出 MRAID 片段而非自助上传包。
4. `adapt` 按平台实际包形态的上限**产出**产物；`audit --platform <id>` 按同一份矩阵**验收**产物。两者共用 `platforms.json`，避免“产出按 A 口径、验收按 B 口径”。

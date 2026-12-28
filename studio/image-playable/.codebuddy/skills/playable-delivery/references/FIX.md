# 修复手册（按 audit 的 failed/needs_human 项）

原则：只做能证明等价的修复；修完必须重跑 `audit` + 有界回放（产物哈希绑定）。素材权利绝不自动改。

## M1_CTA failed — CTA 写法不合规

规范 Must：CTA 点击必须 `window.open('<store url>', '_self')`。

- `location.href = url` / `location.assign(url)` / `window.location = url` → `transform` 等价改写为 `window.open(url, '_self')`。
- `window.open(url, '_blank')` → 目标改 `'_self'`。
- `<a target="_blank">` → 改为 click handler 调 `window.open(url,'_self')`（transform 不自动改 a 标签结构，需手工）。
- `mraid.open(url)` 若是**真实非空 CTA 跳转**、且没有原生 `window.open('_self')` 兜底 → 手工改 `window.open(url,'_self')`；但 `mraid.open("")` 这类**空探测不是 CTA**，不要改（audit 已不计入 CTA bad pattern，无守卫时才归 C1_COMMON 的 mraid 依赖判定）。保留 `window.mraid = window.mraid || {...}` 兼容 stub 可以。
- 修完：`audit` 的 `M1_CTA` 必须 passed，再回放点 CTA 验证真的导航（不是只记录 URL）。
- `console.log(function(){ ... }.toString())` 里的调用不会执行。adapt 不会把渠道 CTA 写进去；audit 也不把这里的命中算通过。源码里只剩这种锚点时是 `no_cta_detected`。
- 渠道签名只出现在 brotli / 裸 base64 等编码块里、明文没有可执行调用时，M1 是 `needs_human`，证据 `reason=cta_not_in_cleartext`。这不是 `failed`，也不要为了过扫描往死代码里补一行调用。

**注意**：zip 包里该调用只需一次；多次合规调用不算失败。判定会忽略 mraid/stub/shim 上下文里的 `window.open`，不要为了"凑一次"把它写进 stub。

## C1_COMMON failed — 外部请求 / mraid 依赖 / 竖屏

- `network.scan` 的 `external_requests` 现只列**硬编码外链**（`fetch('http...')`、`xhr.open('GET','http...')`、`src|href="http..."`、CSS `url(http...)`）——这些是真违规，必须删除或内联为 data URI / 相对路径。`window.open(商店URL,'_self')` 是 CTA 导航例外，不会被计入。
- 若 `network.status == needs_human` 且只有 `library_api_tokens`（`fetch`/`XHR`/`@font-face` 等库 API 词，参数是动态变量、无硬编码外链）：这是**引擎库代码**，静态无法证明真在联网。按官方原文（禁的是调用行为而非 API 词本身）不应盲删——删库代码会破坏游戏。人工确认无真实外链后放行即可；`needs_human` 默认仍阻塞 `submit_ready`。
- 注释里的 http 字面量：无需改，`network.scan` 已剥注释不计入。
- `mraid_dependency:true`：代码有**无守卫的裸** `mraid.open/init/start()`（无 stub、无 `typeof mraid` / `window.mraid &&` 守卫），缺 mraid 时会报错，违反官方"must work without mraid.js"。改成守卫调用或 `window.mraid = window.mraid || {}` 后走原生 `window.open`。空探测 `mraid.open("")` 已不计入 CTA bad pattern，但无守卫时仍算此依赖。
- `portrait_evidence:false`（无 viewport 也无响应式信号）：官方未指定实现细节，**不直接判违规**。补 `<meta name="viewport" content="width=device-width,initial-scale=1">` 或确保有 `@media`/缩放适配，并由真机确认竖屏多分辨率观感。仅 `portrait_viewport:false` 但有其它响应式信号时不再硬失败。

## S2_SIZE failed / needs_human — 体积

- `failed`：单文件是文件本身超过上限；zip 在平台按上传文件计量时是 zip 文件超过上限；计量未写明时是 zip 文件和解包成员之和都超过上限。
- `needs_human`（`size_measure_ambiguous`）：zip 文件和解包成员之和一个在限内、一个超了。证据里有 `zip_file_bytes` 和 `uncompressed_bytes`。拿这两个数去对平台上传器，不要把 5MB 阈值改松，也不要只报解包字节就把一个 5MB 以内的 zip 判死。
- 证据 `reason=packed_assets_not_data_uri`（来自 fit）：没有 `data:image` 可压，体积在 brotli 或裸 base64 块里。按 advice 在出包前压块内素材，或改成 data URI / zip 独立文件。不要解开这些块再压。
- base64 涨约 33%，把**原始素材**压到 3.5 MB（3,670,016 字节）内通常能稳过 5 MB。
- 优先用 zip 形态（资源不 base64、按原字节存，且 `index.html ≤2MB` 结构清晰）。
- 不要靠删注释/改换行"过线"——体积主要是素材，压图/压音频才是根治。

## S3/S4/S5 failed — 单文件未全内联

- 把 `<script src=...>` / `<link stylesheet href=...>` 的内容内联进 HTML。
- 图片转 `data:image/<type>;base64,...`；音频转 `data:audio/<type>;base64,...`。
- `audit` 只把真外网引用判 failed；相对路径但文件不存在属 needs_human（需人工核对产物完整性）。

## Z1/Z2/Z3/Z4 failed — zip 结构

- `Z1_INDEX`：根目录必须有 `index.html`（不是子目录里）。
- `Z2_COUNT`：文件数超过上限 → 合并资源。这一条不判体积；整包字节见 `S2_SIZE`。
- `Z3_INDEX_SIZE`：`index.html` >2MB → 把 base64/大段内联脚本移到 `assets/` 子文件、用相对路径引用。
- `Z4_RELPATH`：资源引用改成 `assets/xxx.png` 这类相对路径，不能是 `/abs` 或 `http(s)://`。用 `pack` 打包会自动把 data URI 抽成 `assets/` 相对路径。

## R1_RIGHTS failed / needs_human — 素材权利（绝不自动）

- `failed`（`research_only` / `deployable=false`）：内嵌第三方原版像素，只能内研。**对外投放前必须人工换成自有/授权素材**，重新登记 deployable 清单，再重跑 `rights`。
- `needs_human`（无标记）：人工确认素材来源并补登记；skill 不默认放行。
- 本 skill 的 `transform` 永不改素材权利字段。

## 需要人工确认的项（needs_human，工具不替你判通过）

- 真机多分辨率观感（竖屏适配是否真的好）。
- 素材权利来源与授权链。
- 回放里 CTA 点击是否真的导航到对应商店（iOS App Store / Android Google Play）。

## 回放验证（有界，不自研浏览器）

投放 skill 不自研浏览器，也不借用其它 skill 的脚本（宿主会拒绝未在本会话可见的 skill 脚本）。`report` 输出的 `replay.command` 只给出**原则要求**：由主 Agent 用宿主可用的浏览器能力或各平台官方预览工具，对当前产物生成一份回放 JSON（覆盖 screenshot/replay/anim/cta/audio），再用 `run_skill_script` 调用本 skill 的 `report --replay`。没有可用浏览器质检时，在交付消息里注明「未经自动浏览器质检」，不要伪造回放证据。

回放 JSON 必须带 `artifact_sha256` 且与当前产物一致；`report --replay` 会拒绝哈希不匹配的证据（`stale_hash`）。

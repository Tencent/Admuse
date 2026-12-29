# 多平台适配：一份创意，N 端导出

本报告把 playable-delivery 从"只适配一家联盟"升级为"覆盖海外主流平台"。设计依据：
`overseas_playable_ads_research_2026-11.html`（A-D 证据分级）与
`scenario-playable-ads/references/networks.md`。适配矩阵的唯一真相源是 `platforms.json`。

## 1. 为什么单平台规则远远不够

旧版把一家联盟的规则写死：`window.open(url,'_self')` CTA、禁 MRAID、100 文件、index 2MB。
海外平台与之**直接冲突**：CTA 有十一类互不兼容的写法，多家**强制 MRAID**（Unity/AppLovin/InMobi/
ironSource Exchange/通用 MRAID 走 `mraid.open`；Liftoff 走 `parent.postMessage('download','*')`；Meta/Moloco 明确**禁止** mraid），单文件 vs zip 形态、大小上限、config.json
方向字段都不同。一份创意不可能"一套代码走天下"，必须经过适配层。

## 2. 架构：平台无关内核 + 适配层

```
                   ┌─ 平台无关内核（玩法/美术/交互，绝不改）──┐
   输入一条创意 ────┤                                          ├── 适配层 → N 端产物
                   └─ 打包/CTA/声明/钩子/脚本白名单/合规前置 ─┘
```

**先判需求与输入**：仅衍生用 `playable-to-playable`；仅格式/打包/平台适配用本 skill；组合由主 Agent 先衍生、再适配衍生 HTML。两包实现各自自包含，可选编排不增加脚本依赖。仅打 ZIP 用 `pack`，不走本节平台 `adapt`，不默认全平台或顺手改 CTA。

`adapt/transform/pack` 读取 HTML；`audit/cta/network/rights` 可验 HTML 或 ZIP。ZIP 验收能力不等于任意 ZIP 适配能力：唯一 HTML 已自包含时可取出验证后使用；多文件包须保留全部依赖并取得或重建经验证的自包含 HTML，不能只抽 `index.html` 或直接传 ZIP 二进制。只有录屏时先补可执行源。

组合任务在完整衍生方案中说明后续平台/格式；同一方案已确认就不再加成品验收前置。上游 `draft`/失败/证据缺失或过期先修正，门通过且当前衍生 HTML 有效才交接。交接记录在 delivery 工作目录保存来源/哈希、衍生路径/哈希、spec/plan/证据/报告路径与哈希、三态、CTA URL/包名/双端映射与 `internal_research_only`；不修改上游文件或报告。适配后每包独立 audit/回放/报告；用途限制继承，见 [DELIVERY.md](DELIVERY.md)。

适配层只做六件事（`scripts/adapt.py` 实现），**不动游戏逻辑**：
1. **打包器**：按平台选单 HTML（全内联）或 zip（index.html + `assets/` 资源 + config.json）。zip 形态会把内联的 data URI 图片/音频拆成 `assets/NNN.ext` 真实文件写进包里，同内容只存一份。
2. **CTA 注入**：识别已知调用，按矩阵改 API、保留目的地语义。`mraid.open(url)` 等有参 API 保留 URL/变量与双端映射；Meta `FbPlayableAd.onCTAClick()`、Google `ExitApi.exit()` 等无参回调依赖平台目的地配置，需配置与容器点击证据。不能用源码 URL 计数、守卫不报错或 `--store-url` 证明无参回调目的地，也不能随意选一端代替双端映射；未知时记 `needs_human`。`--store-url` 仅用于已获用户明确授权且核实映射的目标变更。注入调用有守卫与 `/*adk-cta*/…/*adk-cta-end*/`，可重复 adapt；游戏自定义同名函数不改。`console.log(function(){...}.toString())` 里的调用不会执行，不作为锚点；`eval(function(){...}.toString())` 会执行，仍然改写。只剩死锚点时标 `no_cta_detected`。
3. **方向声明**：写 `config.json` 的 `playable_orientation`（Snapchat 按矩阵 `force_orientation` 锁定）、Google 的 `ad.orientation` meta。
4. **生命周期分发器**：为要求事件钩子的平台注入 `window.__adkLifecycle('<hook>')`。**只是分发器，游戏需在对应时机自行调用**，因此产物标 `lifecycle_not_wired`（`needs_human`）。
5. **脚本白名单**：注入官方 `exitapi.js`（`<head>`）或 Pangle `playable-sdk.js`（`<body>` 内、开发者第一个脚本之前），完整地址见 `cta_api_catalog.*.script_url`；或剥离 mraid.js，或补 MRAID stub。
6. **合规前置**：按证据等级与大小上限判定，超限或证据不足的标 `needs_human`，不声称通过或交可投放终版；可交问题报告与限制允许的内部研究材料。

**已知未自动化**：Yandex standalone 重建（`unimplemented:standalone_rebuild`，需按 Yandex 规范人工重建）。

## 3. 适配矩阵（`platforms.json`）

20 个 adapt 目标，字段包括：证据等级、打包形态、大小上限、文件上限、CTA API、MRAID 要求、
方向/尺寸、禁用项、预览工具、前置条件、transform 配方、交付形态。

| 平台 | 形态 | 大小上限 | CTA API | 证据 |
|---|---|---|---|---|
| Meta | 单HTML/zip | 单2MB/zip5MB | `FbPlayableAd.onCTAClick` | A |
| Google Ads | zip | 5MB/512文件 | `ExitApi.exit` | A |
| AppLovin | 单HTML | 5MB | `mraid.open` 2.0 | A |
| Unity | 单HTML | 5MB | `mraid.open` 3.0 | A |
| TikTok/Pangle | zip+config | 5MB | `window.openAppStore` | A |
| Snapchat | zip+config | 5MB | `ScPlayableAd.onCTAClick` | A |
| Moloco | 单HTML | 5MB | `FbPlayableAd.onCTAClick` | **C**（scenario：全部未确认） |
| Mintegral | 单HTML | 5MB | `install()` | A(5MB)/C(CTA+hook) |
| InMobi | 单/zip | 5MB | `mraid.open` 3.0 | A |
| Liftoff | zip | 5MB | `parent.postMessage('download','*')` | **C**（scenario：全部未确认） |
| mraid_generic | 单HTML | 5MB | `mraid.open` | A |
| Vungle Adaptive | 单HTML | 5MB | `postMessage('download')` | A(行为)/C(阈值) |
| Yandex | zip | 3MB/20文件 | `yandex.getClickURLNum` | A |
| Kwai | zip+config | 口径冲突 | `playableSDK.openAppStore` | **C** |
| BIGO | zip+config | 5MB | 未公开 | **C** |

**程序化 / Exchange 侧（`delivery_mode=bid_response`，非自助上传，产物为 `.snippet.html` MRAID 片段）**：

| Exchange | MRAID | CTA | 证据 | 说明 |
|---|---|---|---|---|
| DT Exchange | 2.0 | `mraid.open` | B/C | OpenRTB bid response 交付 |
| Chartboost Exchange | 1.0/2.0 | `mraid.open` | B/C | 关闭按钮时序由平台提供 |
| Vungle Exchange | 2.0 | `mraid.open` | B/C | — |
| AppLovin RTB | 1.0/2.0/3.0 | `mraid.open` | B | HTML snippet 非完整文档，需自绘 loading |

共 **19 个 adapt 目标**（15 自助 + 4 程序化）。`ironSource Exchange` 因 2026-12-31 停服不纳入导出，
只在 `exchange_channels` 元数据保留。`--delivery self_serve|bid_response|all` 可过滤交付形态，
避免把 bid-response 片段误当自助上传包。

证据等级含义见 `platforms.json.evidence_levels`。**A 级仍需跑平台预览工具；C 级一律不自动出可信 CTA；
B/C 的程序化片段必须在 DSP/bidder 里验证。**

## 4. 全平台通用内核（报告 §7.1，D 级工程收敛）

这些是共性，作为默认，具体平台更严的值覆盖它：
- ≤5MB（硬上限）、目标 2-3MB；完全离线自包含，禁 XHR/fetch/CDN 运行时加载/JS 跳转。
  Google 例外白名单：Google Fonts / Google-hosted jQuery / cdnjs / GreenSock / CreateJS。
- 音频首次交互前静音、切后台停；计时器首次交互后再起；闭合按钮归平台；安全区 50dp。
- **首次点击永不跳商店**（先进入玩法），结束卡必须有显式 CTA；无第三方追踪像素。

## 5. 工作流

以下命令均经宿主 `run_skill_script` 调用（`{"skill":"playable-delivery","script":"toolkit.py","args":["<命令>",…],"timeout":120}`），`args` 首参为命令名；不要用 Bash 直接跑 python。路径写相对 session workspace 的形式，`<创意.html>` 必须先放进 workspace（如 `downloads/playable-delivery/`）。

```text
# 1) 先了解平台矩阵
["platforms"]
["platforms", "--platform", "meta"]

# 2) 仅格式打包：不改内容/CTA，不触发全平台
["pack", "--path", "downloads/playable-delivery/creative.html", "--out", "outputs/playable-delivery/creative.zip"]
["audit", "--path", "outputs/playable-delivery/creative.zip", "--mode", "zip"]

# 已明确要平台适配但未指定子集时才全导；组合任务把 --path 换成当前衍生 HTML
["adapt", "--path", "downloads/playable-delivery/creative.html", "--out", "outputs/playable-delivery/adapt"]

# 3) 或用户指定哪几个平台（去重、不区分大小写）
["adapt", "--path", "<创意.html>", "--out", "<dir>", "--platforms", "meta,google_ads,applovin"]

# 4) 只导自助平台 / 只导程序化 exchange（避免 bid response 片段混进自助交付）
["adapt", "--path", "<创意.html>", "--out", "<dir>", "--platforms", "all", "--delivery", "self_serve"]
["adapt", "--path", "<创意.html>", "--out", "<dir>", "--platforms", "all", "--delivery", "bid_response"]
# 7) 素材太大时：默认已自动压缩；不够再显式放开缩放（会改图片像素尺寸）
["adapt", "--path", "<创意.html>", "--out", "<dir>", "--platforms", "meta", "--fit", "aggressive"]

# 5) 每个产物按自己平台的口径验收
["audit", "--path", "<dir>/google_ads.zip", "--platform", "google_ads"]

# 6) 对最终字节做平台预览/有界回放并绑定 sha256；仅用途授权的独立 delivery 任务可做真实投放，研究包禁止投放
```

`adapt` 的 stdout 只给每个平台一行摘要（`platform / status / reasons / file / bytes / within_cap / package / notes / fit / audit_failed`），
完整详情写在 `<dir>/adapt_manifest.json`：每个产物含 `platform / artifact_sha256 / bytes / size_cap_bytes /
within_cap / index_within_cap / file_count / package / files / cta_mode / cta_rendered / status /
needs_human_reasons / qa_tool`。`--platforms all` 走矩阵 `auto_export_platforms`（含 C 级平台，但它们恒为 `needs_human`）。

`audit --platform <id>` 与通用口径的区别：大小/文件数上限取该平台值；只放行该平台官方 SDK 外链
（`exitapi.js` / `playable-sdk.js`）；容器自带 MRAID 的平台不把 `mraid.open` 当依赖；CTA 必须是该渠道自己的调用；
另加 `P1_PLATFORM`：C 级证据、CTA 未核实、未实现改造、生命周期未接线的平台一律 `needs_human`。
不带 `--platform` 时保持通用严格口径（例如 Google 产物里的 `exitapi.js` 会判 `Z4_RELPATH` 失败）。

## 6. 诚实边界（不可越过）

- `adapt` **不生成游戏玩法**，只做适配层改写；玩法缺陷需回上游 skill 修。
- **不自行宣布 `submit_ready`**：每个产物都需适用的平台预览与最终字节回放证据。真实投放验证只用于用途已获授权的独立 delivery 任务；组合衍生包继承 `internal_research_only`，只做允许范围内的预览/回放，不为解除阻塞进行投放，缺证据如实记录。
- **证据 C 级平台（Kwai/BIGO/Moloco/Liftoff、Mintegral CTA+hook）只能标 `needs_human`**：CTA 函数名未公开或口径冲突，
  必须向平台/代理确认后再手填，禁止猜测。
- **按平台上限产出，而不是只报超限**：`adapt` 对每个目标按它**实际包形态**的上限（Meta 单 HTML 2MB / zip 5MB、
  Yandex 3MB、Google/TikTok 等 5MB）先量、超了就压缩内联图片（`fit.py`），一达标就停；其余不动。
  - 默认 `--fit safe`：只重编码（无损优先，再逐级有损 WebP/JPEG/调色板 PNG），**不改像素尺寸**（玩法代码可能按图片宽高取坐标）。
  - `--fit aggressive`：safe 仍不够时才缩放像素，输出里 `fit.scaled=true` 明示。`--fit off`：只检测不压缩。
  - 音频/视频/SVG/GIF/动图不动。压不下去时 `fit.breakdown` 给出 代码/图片/音频 字节占比，说明该砍什么。没有 `data:image`、资源在 brotli 或裸 base64 块里时，`fit.reason=packed_assets_not_data_uri`，并给出编码和大约字节；不解开这些块。
  - zip 的 5MB：Meta、Google 按上传 zip 文件（`zip_size_measure=zip_file`）。没写明的平台同时看 zip 文件和解包成员之和，两个数不一致标 `size_measure_ambiguous`，不把解包超限写成 `failed`。index.html 的 2MB 仍按成员字节。
  - 同时支持单 HTML 与 zip 的平台（Meta、InMobi）：先试单 HTML（含压缩），仍超限才改出 zip（zip 内素材不再 base64，约省 25%），
    并在 `notes` 说明回退；Meta zip 的 `index.html` 须在 zip 根这一点文档未明确，记 `package_layout_unconfirmed`，永不自动放行。
  - 每个产物写出后自动用**该平台**的 `audit --platform` 自检；有 `failed` 就加 `audit_failed:<规则>` 理由，不会被报成 `exported`。
  - 一切有损处理都会落在 `needs_human_reasons`/`notes`/`fit` 里，**源文件不改**；压缩过的图必须目视复核，并对新产物重跑 audit + 回放。
  - 仍超限（`size_or_count_over_cap`）时强制 `needs_human`，例如 `--fit off`，或大头是音频无法再压。
- 源里找不到任何已知 CTA 调用时标 `no_cta_detected`；没有商店链接、渠道又需要 URL（如 `mraid.open`）时标 `store_url_missing`。
- TikTok `Playable_orientation` 大小写冲突、BIGO/Kwai 大小口径冲突：矩阵如实并存，由平台校验器定夺。
- exchange 渠道（DT/Chartboost/Vungle Exchange/AppLovin RTB）是 MRAID 竞价回传、非自助上传：作为 `bid_response`
  目标导出 `.snippet.html`，一律 `needs_human`，必须在 DSP/bidder 里验证。

## 7. 证据来源与时效

- 主报告 `overseas_playable_ads_research_2026-11.html`，证据章节见各平台的 §。
- **`scenario-labs/skills/.../networks.md` 已读完整 255 行原文并逐条对齐（2026-11-24）**。它覆盖
  Meta/Google/AppLovin/Unity/通用MRAID/Moloco/Mintegral/Liftoff/Pangle 九个目标，**冲突时以它为准**。
  本次据它修正了 3 处实质错误 + 4 处标注：
  1. Liftoff CTA：原写 `window.Liftoff.open`（原文无此 API）→ 改为 `parent.postMessage('download','*')`，证据降 C；
  2. Mintegral：原写 zip → 改为 **single HTML**，CTA `install()`，CTA/hook 证据降 C；
  3. Moloco：原标 A → 降 **C**（原文 everything unconfirmed）；
  4. Google `exitapi.js` 标可选；Meta index-at-zip-root 标未确认；Pangle 字段确认小写 `playable_orientation`；
  5. 补通用 `mraid` 目标与 ironSource Exchange（MRAID 2.0 / 4MB）。
- 真实平台工具测试范围（原文自述）：仅 Meta / AppLovin / Google 在 2026-02-11 跑过各自预览工具并点过 CTA；
  其余目标只在假容器里做 QA，**没有任何一个网络声称已通过真实投放**。不要夸大验证程度。
- 平台政策会变：A 级条目生产前仍需读原文并跑平台校验器；本报告生成日 2026-11-24。

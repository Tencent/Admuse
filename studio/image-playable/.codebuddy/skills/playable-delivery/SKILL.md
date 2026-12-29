---
name: playable-delivery
description: 可玩广告素材的多平台适配与送审验收。一条创意按 19 个目标自动导出各自合规产物：15 个自助平台（Meta/Google/AppLovin/Unity/MRAID通用/Moloco/Mintegral/Liftoff/TikTok/Snap/InMobi/Vungle/Yandex/Kwai/BIGO）+ 4 个程序化 Exchange（DT/Chartboost/Vungle/AppLovin RTB，MRAID bid-response 片段）。支持用户指定平台与 --delivery 过滤交付形态；含按平台口径的静态验收、CTA 合规改写、合规zip打包、三态送审报告。不生成游戏、不自动改素材权利、不自行宣布通过；证据不足平台标 needs_human。适配矩阵已逐条对齐 scenario-playable-ads/networks.md 原文，12 条通用规则保留于 `SPEC.md`。
entry-scripts: [toolkit.py]
media-scripts: []
---

# Playable Delivery（投放送审 skill）

> 本包覆盖 19 个公开投放目标（15 个自助平台 + 4 个程序化 Exchange）与 `SPEC.md` 通用 12 条合规基线。

对**已有** playable 产物做多平台适配与渠道官方送审验收。两种交付形态都支持：单文件 HTML5 与 zip 包。

## 这个 skill 做什么 / 不做什么

- 做：
  - **多平台适配**：输入一条 playable 创意，按 19 个目标各自规则自动导出适配产物（CTA 注入、config.json/方向声明、脚本注入/剥离、生命周期分发器、打包形态）；`--platforms all` 一键全导，或 `--platforms meta,google_ads,...` 用户指定（去重、不区分大小写），`--delivery self_serve|bid_response|all` 按交付形态过滤。15 个自助平台产出 HTML/ZIP 包；4 个程序化 Exchange 产出 `.snippet.html` MRAID bid-response 片段（非自助上传包，一律 `needs_human`）。
  - 静态验收 12 条硬约束 + 平台固有风险（`audit --platform <id>` 按该渠道口径验收）、CTA 写法深查、外部请求扫描（剥注释防误报）、素材权利三级判定、合规 zip 打包、三态送审报告。
- **不做**：不生成/重建游戏逻辑（适配层只做打包/CTA/声明，不改玩法）；不自动替换素材权利（research_only 素材必须人工换授权）；不自研浏览器回放；**不自行宣布 `submit_ready:true`**；CTA 未核实的平台（BIGO）不瞎生成 CTA，一律标 `needs_human`。

## 意图分流与输入边界

按用户真实要求选择，**标签只提供上下文，不代表必须执行所有已选 skill**；入口名「试玩复刻」不等于固定路线。

| 用户实际要求 | 使用 skill | 执行范围 |
|---|---|---|
| 仅换素材、题面、难度、引导、流程、文案或布局 | `playable-to-playable` | 只衍生，不做平台导出 |
| 内容不变，仅格式/打包/平台适配 | `playable-delivery` | 仅打 ZIP 用 `pack`；平台适配用 `adapt` |
| 既要衍生，也要格式/平台适配 | `playable-to-playable` → `playable-delivery` | 先衍生，再以该衍生 HTML 为输入 |

- **仅打 ZIP**：不触发 `adapt`，不默认全平台，不顺手 `transform` 或改 CTA。`pack` 后检查成员完整与入口可运行，再 `audit --mode zip`；发现不合规则报告阻塞，不把「内容不改」当作修改内容的授权。
- **输入按命令判断**：`audit/cta/network/rights` 支持 HTML 或 ZIP；`adapt/transform/pack` 读取 HTML，不提供任意多文件 ZIP 的重建适配。ZIP 可先验收；若其中唯一 HTML 已离线自包含，可取该 HTML 并验证后作为输入；有资源目录/脚本依赖时必须保留全部成员，取得或重建并验证自包含 HTML，做不到则请求源 HTML。不能只抽 `index.html` 丢掉依赖，也不能把 ZIP 二进制直接交给 `adapt`。
- 只有录屏/截图、缺 HTML 或可玩 URL 时先补输入，不把录屏当可执行源、不擅自改成从零生成游戏。需求矛盾或必要输入缺失可澄清，不重复询问已明确的目标。
- 两个 skill 都可独立使用。可选串联由主 Agent 编排，不新增路由 skill，不把对方脚本变成本包运行依赖。

### 衍生版交接（仅组合任务）

交接使用上游生成的 `report.json`，不要手填。上游先把 `delivery.action/platforms/forms`
写入已确认方案；交付工具在写产物前验证该报告与当前 HTML、上游输入和证据的 SHA-256，
并且拒绝组合任务中的 `--store-url` 覆盖。传非默认衍生路径也必须显式传 `--handoff`
（可额外标 `--source-kind derived`，漏传即拒绝）；把衍生文件改名不会让它变成独立任务。

1. 核实上游报告与当前衍生字节一致，必选门通过后进入适配；`draft`、失败、缺失或过期证据先回上游修正，不拿原版替代衍生版完成用户任务。`user_accepted` 独立记录，不新增「先验收衍生成品」才能开始已授权适配的要求。
2. `adapt --path <衍生HTML> --platforms <目标> --handoff <上游report.json>` 或
   `pack --path <衍生HTML> --out <ZIP> --handoff <上游report.json>`；后者保留 HTML 原字节，
   不改 CTA。目标平台已在只打包方案锁定时同时传 `--platform <目标>`。
3. 每个最终 HTML/ZIP/snippet 重新按目标口径 audit，并取当前最终字节的回放证据、哈希与报告；上游证据不能证明适配后的包。
4. 下游继承 `internal_research_only`，标记写入适配 HTML（ZIP 内的入口也包含）或仅打包
   的 ZIP 注释，不新增包成员。审计和报告始终阻止送审；不要把标记移除后另报。

## 多平台适配

适配矩阵是 `references/platforms.json`（唯一真相源），19 个目标按 `delivery_mode`（`self_serve` 15 / `bid_response` 4）与证据等级 A/B/C 标注。冲突时以 `scenario-playable-ads/networks.md` 原文为准：
- **A 级**（官方文档确认，可作构建依据）：Meta、Google Ads、AppLovin、Unity、MRAID 通用、TikTok/Pangle、Snapchat、InMobi、Vungle、Yandex。
- **C 级**（未确认/口径冲突）：Kwai、BIGO、Moloco、Liftoff、Mintegral 的 CTA+hook。这些平台产物一律 `status=needs_human`，`audit --platform` 也以 `P1_PLATFORM=needs_human` 阻塞。
- **全平台通用内核**：≤5MB、自包含离线、首触不跳商店、静音起步、必留平台关闭键、CTA 显式、无第三方追踪像素；具体平台更严上限覆盖通用值。zip 的 5MB 同时记录上传文件字节和解包成员之和：Meta/Google 按上传文件判，未写明计量的平台（含通用口径）两个数不一致时 `needs_human`。阈值仍是二进制 5,242,880。
- **CTA 十类互不兼容**：`FbPlayableAd.onCTAClick`(Meta/Moloco)、`ExitApi.exit`(Google，注入官方 `exitapi.js`)、`mraid.open`(AppLovin/Unity/MRAID通用/InMobi/4 个 Exchange)、`window.openAppStore`(TikTok/Pangle，SDK 注入在 body 内首个开发者脚本之前)、`ScPlayableAd.onCTAClick`(Snap)、`install()`(Mintegral)、`parent.postMessage('download','*')`(Liftoff/Vungle Adaptive)、`yandexHTML5BannerApi.getClickURLNum`(Yandex)、`playableSDK.openAppStore`(Kwai)、通用口径 `window.open(url,'_self')`。
- **CTA 改写规则**：识别已知 CTA，按目标平台改 API；保留目的地语义，而非承诺所有 API 都保留 URL 参数。`mraid.open(url)` 等有参 API 保留源 URL/变量与双端映射；Meta `FbPlayableAd.onCTAClick()`、Google `ExitApi.exit()` 等无参回调由平台配置决定目的地，必须另核渠道目的地配置与容器点击行为。源码 URL 仍在、存在性守卫不报错或 `--store-url` 都不能证明无参回调目的地；双端映射未知时不选一端凑数，记 `needs_human`。`--store-url` 是脚本覆盖能力，仅在用户明确授权目标变更且已核映射时使用，不把覆盖 URL 当无参回调修复方案。注入调用带 `/*adk-cta*/…/*adk-cta-end*/` 与存在性守卫，可重复 adapt；游戏同名函数定义不改，与 Mintegral `install()` 冲突记 `install_name_collision`。只改会被执行的调用：`console.log(function(){...}.toString())` 里的锚点跳过，只剩这种锚点时记 `no_cta_detected`。明文没有渠道 CTA、调用在编码资源里时，M1 记 `needs_human`（`cta_not_in_cleartext`）。
- **已知未自动化**：Yandex standalone 重建（`unimplemented:standalone_rebuild`）；Mintegral 生命周期只注入分发器 `window.__adkLifecycle('<hook>')`，游戏需自行调用（`lifecycle_not_wired`）。两者都会标 `needs_human`。
- **真实平台工具测试范围**（scenario 原文自述）：仅 Meta / AppLovin / Google 跑过各自预览工具并点过 CTA，其余只在假容器 QA——不得夸大验证程度。
- 架构与工作流细节见 `references/PLATFORM_ADAPTATION.md`。

**平台选择先判意图**：已明确要平台适配、未指定平台时才用默认 `--platforms all`；指定平台只导该子集。「仅打 ZIP」「不适配平台」不触发该默认。必要输入缺失、指令矛盾或 CTA 目标映射不清时可用 `ask_user_question` 澄清，不重复询问已确认的需求。

## 唯一入口

所有命令走 `scripts/toolkit.py`，**只经宿主的 `run_skill_script` 调用**，不要用 Bash 直接跑 `python3`（宿主的解释器不是本 skill 的环境，也不会注入路径变量）。`entry-scripts` 白名单只放行 `toolkit.py`；内部再由它分发到 `audit/adapt/transform/pack/report`，并自带超时、失败兜底与预算流水。

调用形态（宿主 MCP 工具，非 shell）：

```json
{"skill": "playable-delivery", "script": "toolkit.py", "args": ["<命令>", "<参数>", "..."], "timeout": 120}
```

`args` 是字符串列表、不经 shell，首参必须是命令名。**每次都显式传 `timeout`**（按下表"平台 timeout"列）。等价命令示例（`args` 数组内容，路径用相对 session workspace 的写法）：

```text
["--list"]                                                                   # 查看10条命令与预算
["platforms"]                                                                # 列出19个目标/交付形态/证据等级/CTA目录
["platforms", "--platform", "meta"]                                          # 查看单个平台完整规格
["adapt", "--path", "downloads/playable-delivery/creative.html", "--out", "outputs/playable-delivery/adapt"]        # 已明确要平台适配但未指定子集时才全导
["adapt", "--path", "<html>", "--out", "<dir>", "--platforms", "meta,google_ads,applovin"]                          # 用户指定平台
["adapt", "--path", "<html>", "--out", "<dir>", "--platforms", "all", "--delivery", "self_serve"]                   # 只导自助包
["adapt", "--path", "<html>", "--out", "<dir>", "--platforms", "all", "--delivery", "bid_response"]                 # 只导exchange片段
["adapt", "--path", "<html>", "--out", "<dir>", "--store-url", "https://apps.apple.com/app/id123"]                 # 仅明确授权的目标变更；不是无参回调修复
["rules"]                                                                    # 输出12条规则与阈值
["audit", "--path", "<html|zip>"]                                            # 通用联盟口径验收（--mode single|zip|auto）
["audit", "--path", "<adapt产物>", "--platform", "google_ads"]               # 按该平台口径验收 adapt 产物
["cta", "--path", "<html|zip>", "--platform", "<id>"]                        # CTA 深查（不带 --platform 为通用口径）
["network", "--path", "<html|zip>", "--platform", "<id>"]                    # 外部请求扫描（已剥注释；平台口径放行该渠道 SDK）
["rights", "--path", "<html|zip>", "--manifest", "<json>"]                  # 素材权利三级
["transform", "--path", "<html>", "--out", "<new.html>"]                    # 等价CTA改写（通用口径）
["transform", "--path", "<html>", "--out", "<new.html>", "--compress", "1", "--platform", "meta"]  # 额外把内联图片压到该平台上限（或 --target-bytes N；--fit aggressive 才缩放像素）
["adapt", "--path", "<html>", "--out", "<dir>", "--platforms", "meta,yandex", "--fit", "safe|aggressive|off"]  # 按各平台上限产出，超限自动压图；Meta/InMobi 仍超限则回退 zip
["pack", "--path", "<html>", "--out", "<out.zip>"]                          # 合规zip打包
["report", "--audit", "<audit.json>", "--replay", "<r.json>"]               # 三态汇总
```

| 命令 | 内部 timeout_s | 平台 timeout（传给 run_skill_script） |
|---|---|---|
| rules | 60 | 80 |
| audit | 90 | 110 |
| cta | 60 | 80 |
| network | 90 | 110 |
| rights | 60 | 80 |
| transform | 90 | 110 |
| pack | 100 | 120 |
| report | 60 | 80 |
| platforms | 60 | 80 |
| adapt | 100 | 120 |

所有内部超时都低于宿主默认的 120s，即使漏传 `timeout` 也会拿到本 skill 的结构化失败，而不是被宿主直接杀掉。

**输出与退出码**：
- 退出码表示**工具是否正常运行**，而不是素材是否通过：正常给出结论（含 `failed` / `needs_human`）时退出码为 0，结论看 JSON 的 `ok` / `failed` / `needs_human` / `submit_ready`；只有工具级错误（参数错、文件不存在、超时、崩溃、预算拦截）时 JSON 带 `error` 字段且退出码非 0。不要把 `needs_human` 结论当成"脚本失败"去换路径重试。
- stdout 超过约 16KB 会被宿主截断。`adapt` 的 stdout 只给每个平台一行摘要，完整逐平台详情写在 `<out>/adapt_manifest.json`，需要细节时读这个文件。

## 三态判定（核心）

`passed` / `failed` / `needs_human`（+ `not_applicable`）。`adapt` 的 `status=exported` 仅
表示文件导出；以 `audit_status` 和 `audit_blockers` 判断静态阻塞。`audit` 不直接宣告送审就绪。
`report` 要求当前产物哈希、审计平台、回放五项通过及用途不受限。证据格式见
`references/DELIVERY.md`。

## 送审工作流（主 Agent 编排）

1. 先判意图与输入：仅 ZIP 直接 `pack`；平台适配（单平台也一样）先 `adapt`，再对每个产物 `audit --platform <id>`；已有目标平台包仅验收时直接 audit。组合任务先核上游交接，不从原版重新适配。
2. `failed` 项按 `references/FIX.md` 定位；只有用户授权修改的范围内才修。CTA 修复按目标平台等价改写，不用通用 `transform` 覆盖平台 API；任何字节变化后**重跑目标口径 audit 与回放**。仅打包任务不得顺手修 CTA。
3. 素材权利 `failed/needs_human` → 请求授权依据或用户处理，skill 不自动改；替换某项素材不解除上游 `internal_research_only`。
4. `adapt` 已产出目标 ZIP 时不再次用通用 `pack` 覆盖其资源/config/布局。仅打包或尚需打包的 HTML 使用 `pack`，然后 `audit --path <最终ZIP> --mode zip`（目标平台已知时带 `--platform <id>`）。
5. 回放由主 Agent 用宿主可用的浏览器能力或平台官方预览工具生成，证据绑定**当前最终 HTML/ZIP/snippet** 哈希；适配层 CTA、静音、素材加载与玩法回归都要实测，无参 CTA 另核目的地配置。本 skill 不自研回放、不借用其它 skill 的脚本（宿主会拒绝未在本会话可见的 skill 脚本）、不用旧证据换哈希；无可用质检时如实记「未经自动浏览器质检」，不能宣布 `submit_ready`。
6. `report --audit <audit.json> --replay <bound.json>` 出送审清单（audit stdout 由主 Agent 保存至 workspace 文件）。`failed/needs_human` 或用途受限时不声称通过/可投放终版，但可交问题清单与限制允许的内部研究材料，明确阻塞项、来源与限制。清单放 `outputs/playable-delivery/`（或用户指定的文件名）。

## 软约束与兜底（老规矩）

- 每条命令超时/信号/非零退出统一判失败：`command_timeout` / `signal_exit` / `child_nonzero_exit`；外层永不把被杀子进程当成功。
- 会话级预算：`GLOBAL_BUDGET_MS=45min`、`MAX_TOTAL_CALLS=120`、`MAX_IDENTICAL_CALLS=2`（只读的 `rules`/`platforms` 不受重复次数限制）；流水写 `work/playable-delivery/call_ledger.jsonl`，汇总写同目录 `build_timing.json`。
- 任一失败：仅在用户已授权的范围内手工完成可确定步骤，缩小输入诊断不绕过预算；仅打 ZIP 时保留内容与 CTA，未授权不修 CTA/换素材，权利问题请用户处理。未能验证的步骤保留失败/未验证，交阻塞报告及限制允许的研究材料，不把手工兜底当通过。

## 写入路径（平台 session 规范）

路径一律写**相对 session workspace** 的形式（宿主 cwd 就是 workspace；无论是否启用挂载隔离都成立），不要写死 `/workspace/...`：
- 最终交付物：`outputs/playable-delivery/`（`adapt --out`、`transform --out`、`pack --out` 的落点；`adapt` 不传 `--out` 时默认 `outputs/playable-delivery/adapt/`）。
- 中间产物 / 日志：`work/playable-delivery/`（ledger、build_timing、audit JSON）。
- 输入物料：`downloads/playable-delivery/`；临时文件：`/tmp/playable-delivery/`。
- 不写 skill 包目录，也不写当前会话工作区之外的其他 session 目录。工具内部以宿主注入的 `ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` / `ADCREATIVEBUDDY_SKILL_WORK_DIR` 定位根目录。同一 session 重复运行覆盖同名文件。
- **输入也必须在 session workspace 内**：`--path` 指向的 HTML/ZIP 先由主 Agent 放进 workspace；不要指向 skill 包内文件、共享盘或其他 session。本 skill 只读随包的 `references/platforms.json`。
- 依赖：skill 根目录的 `requirements.txt` 声明本 skill 的环境（`Pillow>=10.0`，`adapt` 的自动压图与 `transform --compress` 用）。宿主在**部署阶段**按此文件预热 per-skill venv（`python scripts/prewarm_skill_venvs.py`），运行时只读复用，session 内不装依赖；因此 `requirements.txt` **必须随 skill 一起放入**，不要排除。压图之外的脚本只用标准库；Pillow 缺失时压图返回 `pillow_unavailable`、`adapt` 退化为只检测（超限照常标 `needs_human`），不会崩溃。

## 参考

- `references/SPEC.md`：12 条规格单一真相源（阈值、剥注释顺序、边界）——**先读它**。
- `references/FIX.md`：每类不合格的标准修复手法。
- `references/DELIVERY.md`：三态报告格式与送审清单。
- `references/PLATFORM_ADAPTATION.md`：一份创意多端导出的架构、20 目标与交付形态工作流。
- `references/platforms.json`：20 目标适配矩阵（唯一真相源，逐条对齐 `scenario-playable-ads/networks.md` 原文）。

---
name: playable-to-playable
description: "由一个已有试玩（URL 或单文件 HTML）衍生新试玩。主 Agent 先分析用户意图与原始试玩特点，自主决定要衍生的维度和大致思路，显式问用户一次是否同意；确认后端到端自主执行。以「维度方法库 + 共用改造工具 + 可信验收体系」组织：8 类主流维度可合并/拆分/跳过/自定义，冻结核心机制、胜负判定结构、CTA 目标与静音门，外围（屏数、重试、难度参数、CTA 时机、同画风素材实例等）可变。维度可合并/拆分/跳过/自定义，提供按需套用的快捷预设，不设固定流水线。触发词：试玩转试玩、试玩衍生、试玩变体、以试玩生成试玩、playable to playable、换皮试玩、同玩法换图、换开局题面、调难度、换 seed、改引导、改流程节奏、适配投放变体、试玩二创。本 skill 不做逐像素复刻，也不从 APK 重取证；这两类需求不在范围内，交付时如实说明未覆盖。"
metadata:
  version: "4.3.10"
  skill_type: "generator"
  rights: "internal_research_only"
  layout: "thin entry (scripts/toolkit.py), production modules, build-cache library, references and selftest; no script dependency on other skills"
entry-scripts: [toolkit.py]
media: image
media-scripts: []
---

# 试玩转试玩 Skill（V4 · 维度衍生版 4.3.10）

> 版本口径：`4.3.10` 是实现版本，方案 `spec_version` 仍为 `"4.0"`。本版强制浏览器商店 CTA 在当前页外跳；五份状态、阈值、冻结项、`hook_change_ratio` 和单文件产物不变。

> 吃一个已有试玩，由主 Agent 先**分析用户意图 + 原始试玩特点**，再决定衍生哪些维度、怎么改；
> **同一完整衍生方案只确认一次**；缺输入或指令矛盾时可先澄清，方案实质变化需重新确认，确认后自主执行。
> 方法库不是封闭枚举：简单改造可缩减维度分析与专用 checker，复杂算法由主 Agent 实现并登记证据；所有产物的确认与必选证据门不省略。
> 「自包含」指本包脚本不依赖其他 skill；主 Agent 可按用户明确要求另行编排 `playable-delivery` 或 `playable-qa`，输入、工具和报告各自独立。
> 本 skill 只做「一个已有试玩 → 新试玩」的衍生；逐像素复刻与 APK 重取证不在范围内，交付时如实说明未覆盖。

## 0. 写入路径

本 skill 的路径固定如下，不按 run-id 区分；同一 session 重复运行会覆盖同名文件：

```text
RUN = /workspace/work/playable-to-playable          # spec / plan / evidence / report / ledger
OUT = /workspace/outputs/playable-to-playable       # 最终 derived.html
SRC = /workspace/downloads/playable-to-playable     # 下载的原试玩 HTML
TMP = /tmp/playable-to-playable                     # 临时文件
```

- 最终 `derived.html` 写到 `OUT/derived.html`；
- spec、plan、replay/verify/contract/evidence、`GATE_REPORT.md`、ledger 写到 `RUN/`；
- 原试玩 HTML 下载到 `SRC/source.html`；
- 临时文件写 `TMP/`；
- 不写 skill 包或当前会话工作区之外的其他 session 目录。

## 1. 定位与边界

- **顶层是「维度衍生」**。按用户意图与原试玩特点选维度、定思路，可合并、拆分、跳过、自定义维度；只有少量常见情形备有快捷预设（见 [ROUTES.md](references/ROUTES.md) §10），预设只决定用哪类证据、跑哪些 checker，不改变本节流程。
- **大前提按「内核冻结 / 外围可变」理解**，不是把玩法、画风、胜负规则、商店链接机械地全部锁死（见 [CONTRACTS.md](references/CONTRACTS.md) §1）。要做的是「衍生后仍然是这一款、风格贴切、更精美多样」。
- **维度是常用目录，不是审批清单**：8 类主流维度覆盖常见需求；主 Agent 可合并、拆分、跳过、自定义维度，不为「凑满八维」而改。
- **语言一致性硬规则**：试玩衍生的文案与可见文字（中文 / 英文 / 日文 / 繁中等）**默认与原试玩保持一致**；换素材、改题面、调难度、改流程都**不得顺手改语言**。只有用户在输入中**明确提出语言转换**（如“中文转英文”）时才转换，且必须全量、美观：所有语义 key、开局 / 进行中 / 成功 / 失败 / 结束卡 / CTA / 错误与提示文案全部转换，无原文残留、无乱码、字体与排版不截断不溢出、热区不变。未声明转换时把语言列为冻结项。
- 不做：不保真的抽象 demo / 自写引擎；不把原版截图、音频原样搬运做投放；不擅自改 CTA 目标 URL / 包名 / 双端链接；不把超时自动默认当用户同意；不擅自做语言转换。
- 产物默认单文件、离线自包含；canvas/WebGL 素材角色靠行为侧采集 + 局部状态图声明，不靠猜。

### 意图分流（先选职责，再选维度）

**按用户真实要求，不按入口名或遗留标签机械执行**；「试玩复刻」不等于固定路线，标签只提供上下文。

| 用户实际要求 | 使用 skill | 本次范围 |
|---|---|---|
| 仅换素材、题面、难度、引导、流程、文案或布局 | `playable-to-playable` | 只衍生，不附带平台适配 |
| 内容不变，仅格式/打包/平台适配 | `playable-delivery` | 仅打 ZIP 用 `pack`，平台适配用 `adapt` |
| 既要衍生，也要格式/平台适配 | `playable-to-playable` → `playable-delivery` | 先衍生，再以衍生 HTML 做下游输入 |
| 明确要求试玩质检、录屏验收或调用 `playable-qa` | `playable-qa`；同时要求衍生时另行接续 | 单独质检点名的原版或最终衍生版；不默认追加 |

安全区、横竖屏等内容布局变化属于本阶段；平台 CTA API、SDK、config 和交付包形态属于 delivery。仅打 ZIP 不代表全平台导出。只有录屏/截图、缺 HTML 或可玩 URL 时先补输入，不把视频当可执行源、不擅自换成从零生成。多文件 ZIP 也不等于单文件 HTML，必须保留资源依赖并先获得可验证的自包含 HTML。

### 组合交接（仅用户同时要求两者时）

- 完整衍生方案中一并说明后续目标平台/格式与 CTA 目标保留要求；同一方案真实同意后自主执行，不为开始已授权适配另问「这版可以吗」。缺输入可澄清，方案实质变化仍需重新确认。
- 上游报告为 `draft`、门失败、证据缺失/过期时先修正本阶段，不直接适配、不以原版冒充衍生输入。必选门通过且证据绑定当前衍生 HTML 才交接；用户验收独立记录，不新增验收前置。
- 在确认前把交付范围放入 spec 的 `delivery`，例如 `{"action":"adapt","platforms":["google_ads"],"forms":["zip"]}`；仅打 ZIP 用 `{"action":"pack","platforms":[],"forms":["zip"]}`。平台支持 HTML→ZIP 兜底时把 `single` 和 `zip` 都列入，经程序化 Exchange 交付则用 `snippet`。该字段随方案指纹一并确认。
- 当前五门通过且方案指纹已绑定时，`report.json` 生成 `delivery_handoff`，锁定源、衍生 HTML、计划、证据和已冻结 CTA。把这个原始 JSON 用 `--handoff` 传给 `adapt` / `pack`；不能手抄字段、改哈希或用旧报告。两端报告仍不能互替。
- 下游可为平台要求改 CTA API，但不擅自改目的地；无参平台回调须另核渠道目的地配置与容器点击，不能用 URL 字符串或 `--store-url` 证明。每个最终包重新 audit、回放并绑定最终字节，衍生证据不可复用为适配验证。
- **用途限制继承**：衍生 HTML 及其适配包恒为 `internal_research_only`。技术检查通过、换授权图片、打包或登记资产都不解除限制；只能在允许的内部范围交研究材料，不称可投放终版。

**可选独立质检**：只有用户明确要求才读取并执行 `playable-qa` 当前 `SKILL.md`，不因内部 `browser qa`、泛称“验一下”或提到可用技能而自动调用。确认前已明确要质检时，可将 `playable_qa: {"target":"derived"}`（原版为 `"source"`）写进同一方案；用户事后点名仅是对现有成品的只读质检，无需重开衍生方案。组合任务默认等本轮 `report` 完成、目标 HTML 字节固定且衍生静态门通过，才对点名文件录一次；只要求看原版时不启动衍生。

- 页面有能推进对局的动态提示时用 `record --path <HTML/ZIP>`。已知提示缺失、无效或上一录屏没有打进对局时，固定局面若有已看见进展的同版本回放，可直接 `record --path <HTML> --replay <回执> --progress-step <零基截图步号>`；随机棋盘用状态感知提示，不套固定坐标。默认 Android 触屏、竖屏 810×1440 / 20 fps；横屏或明确给出目标画幅才改视口。仅环境失败时 `doctor`。不修改 HTML、不点击 CTA 凑结果。
- 独立交付原始 `preview.mp4`（保留页面原声）和 `report.html`（含机器检查及可粘贴修订提示）。能看片按其六维规则 `score` 更新同一报告；不能看就留未评分，不另写 Markdown。失败独立说明，结果不替代五份证据、`browser qa` 或用户验收，不自动修素材或改变冻结项，不触发 `playable-ad-forge`。

## 1.1 生图 / 玩法 / IP 三条硬规则

| 规则 | 硬要求 | 依据 |
|---|---|---|
| **生图** | 只看 `image_valid=true` 为成功图，`ok` / `mode` 仅作日志；`image_valid=false`、`fallback_used=true`、超时一律记失败，不得进入 `assets rebuild`。先列**实际被引用的成员清单与角色映射**（索引、尺寸、sprite-frame、用途、前后状态、复用关系）再生成；同一原版的独立选角卡不得用一张头像批量覆盖。provider 只出 1024² 时由 `assets rebuild` **等比**适配到原尺寸并套原 alpha，不提供 `stretch`。`image_generate` 不生成音频。 | [SETUP.md](references/SETUP.md) §5、[ROUTES.md](references/ROUTES.md) §2 |
| **玩法** | 冻结核心机制、胜负判定结构、CTA 目标 URL / 包名 / 双端链接、静音门、动作种类；屏数、重试、步数余量、贴图实例、CTA **时机**、难度、引导、文案、版式属外围可变，改完必须写进方案并留痕。语言默认随内核冻结，仅用户明确提出时全量转换。工具不证明玩法语义正确、不证明真机通关；`SELFTEST PASS` / 自动检查 / 构建成功都不得顶替用户验收。 | [CONTRACTS.md](references/CONTRACTS.md) §1、[QA.md](references/QA.md) §1 / §7 |
| **IP / 权利** | 产物恒为 `internal_research_only`：不投放、不二次分发原素材、不把原版截图或音频原样搬运做投放；截图/录屏只作定位与验收证据。下载只读、URL 去重、凭证只从环境读。衍生只换**同画风的实例**，不构成对原作权利/商标的证明；不得以「换皮」规避来源标注，也不把外部素材包的 `source_binding` 当作权利或审美背书。 | [ADAPTERS.md](references/ADAPTERS.md) §6 / §7 |

## 2. 衍生方案确认点（同一完整方案只确认一次）

1. 读用户输入 + 原始试玩（先定位，不整读 2MB 级 HTML），形成**维度方案**：改哪几个维度、每维大致思路、哪些属于外围可变、冻结项怎么守。
   - 前置默认只做一次合并定位与 `proposal`。视觉需要时取一张原版静帧；流程需要时用离线 `flow collect`。需要定位包内成员时可定向解包一次。确认前不生图、不打包、不跑全量浏览器 QA。环境报错再用 `doctor`。
2. **先落盘待确认方案，并做便宜的前置检查**：`python3 scripts/toolkit.py proposal --spec <spec.json> --save <RUN>/pending_confirmation.json`。`proposal` 会检查原版存在、冻结声明和文字见证实际命中母本、空维度有 `note`；不要求尚未产出的素材或 opaque 结果文件存在。压缩包文本不可直接定位时，确认前先定向定位原包成员，不能把仅存在于解压后文本的字面片段当作 HTML 内见证。方案须可恢复。
3. **显式问用户是否同意**（`ask_user_question` 或正常对话均可）。用 `proposal` 输出的 `confirmation_prompt`（含方案指纹），或 [TEMPLATES.md](references/TEMPLATES.md) §2 的确认文本。
   - 每轮最多一张确认卡，只用在明确支持并执行 ≤60s 超时的宿主。AGS 的 `ask_user_question` 忽略 `timeout_s`，在 AGS 直接把确认文本发到对话并结束本轮。任何宿主本轮已经弹过卡，下一问也直接发对话。超时或自动默认不是同意：保留 `pending_confirmation.json`，等待真实回复，不擅自开工。
   - 用户回复后从 `pending_confirmation.json` 恢复**同一方案**；用户对同一方案明确同意即视为确认，不重复问。
   - 方案实质变化（改商店目标、改核心玩法、音色替换无法完成需换思路）必须重跑 `proposal` 并回到确认点；`plan` 会校验 `proposal_sha256`，不一致直接拒绝 `proposal_drift`。
4. 写进 `derivation_spec.confirmed`（`status: approved`、`by: user`、`evidence` 为对话依据、`timed_out/auto_default: false`、填入 `proposal_sha256`）。`plan` 硬校验缺确认或自动默认一律拒绝；指纹绑定完整声明及原版文件哈希，若兼容旧方案未填指纹则报告记 `confirmation_binding: text_only`，不应将其当成已验证的方案绑定。确认后才产出的素材文件内容和 opaque 结果由 `plan` 锁定哈希，不要求在 `proposal` 时存在。
5. **确认之后全自主**：要改几个维度就各自改，不逐维打断，不发「要不要继续生成 / 这版可以吗」。执行失败按证据如实记「未通过 / 未验证」；**所有调用必须遵守 [SETUP.md](references/SETUP.md) §3.1 的 timeout 与失败兜底表**：定位根因后最多修正重试一次，随后由主 Agent 完成可确定步骤，证据/验收类仍记失败或未验证。
6. **登记字段不重新确认。** opaque 不用抄写 `expected_fragments`；`plan` 直接核对重建产物与母本的冻结见证及出现次数。确认后登记 `result_file`、opaque `content` 或在 `expected_fragments` 中增删与冻结表完全相同的副本，不改变范围。非重复项、意图、替换文本、素材 `file`、`frozen` 中的实际声明（含包名、额外片段）或 CTA 目标变化时，仍重新提案并确认。

## 3. 内核冻结 / 外围可变

| | 内容 | 处理 |
|---|---|---|
| 冻结内核 | 核心机制、胜负判定结构、CTA 目标 URL / 包名 / 双端链接、静音门、动作种类 | `verify` / `contract` 独立检查，目标与时机分离 |
| 外围可变（需写进方案并留痕） | 屏数、失败后重试还是继续、结束卡前多给一关、错误容忍次数 / 步数余量、换人物表情 / 图标 / 贴图、CTA 出现时机、难度与手感参数、引导策略、文案 / 本地化、布局与投放变体 | 按维度各自改，证据说明改了什么 |

用户列出的四类争议项（屏数/重试/多一关、错误容忍与步数余量、换贴图/图标/表情、CTA 时机）**都算可改**；它们改的是外围，不是内核。「商店链接冻结」冻结的是**目标**，不是**时机**。「画风不变」指风格体系贴切，不是同一张贴图不许换实例。

## 4. 维度目录（8 类主流 + 横切能力）

| 维度 | 典型改造 | 主入口 |
|---|---|---|
| 题面与随机实例 | 开局棋盘 / 手牌 / 关卡矩阵、seed、洗牌序列、可解性 | `instances` |
| 素材与视觉实例 | 同画风贴图 / 图标 / 人物表情、等比适配、alpha 边界、音频素材注入 | `assets` |
| 难度与手感 | 步数/时间余量、吸附宽容度、错误容忍、反馈强度、音量/延迟/粒子/震幅 | `parameters` |
| 动态 / 反馈 / 音频 | 时间轴、过场、粒子、已核验曲库成品、缺曲时的原创补位 | `download_url` + `assets audio-sources` / `audio-import` / `audio-render` + `browser anim/audio` |
| 流程与节奏 | 屏序、状态机、重试分支、结束卡、CTA 时机、时长预算 | `flow` |
| 引导策略 | 提示模态与时机、循环次数、首次错误加强、跳过策略 | `guide` |
| 文案与本地化 | 语义 key、RTL、字体回落、语气 | `presentation` |
| 布局与投放适配 | 安全区、横竖屏、结束卡版式、DPR / 性能档、outputs 矩阵 | `presentation` |

**横切能力**（不复制成独立维度）：工程与元数据、压缩/打包、批量归因、outputs 矩阵、证据绑定、报告状态，统一由 `core` 承担。
每维统一走「**解析落点 → 生成或替换 → 验证生效 → 绑定证据**」四步，但四步的颗粒度由主 Agent 按游戏类型决定；详见 [ROUTES.md](references/ROUTES.md) §0 / §9。

## 5. 能力路径

- **状态机自动解析**：不承诺全自动逆向。代码侧 `flow collect` 抽候选 → 行为侧 `browser replay` 录轨迹 → 主 Agent 声明**局部状态图**（节点/边/正常/失败/重试/结束/CTA 路径）→ `flow graph` 查可达、`flow paths` 对轨迹、`flow pacing` 核节奏。
- **音频**：`image_generate` **不生成音频**。改声音或开启 `presentation_layer` 时，确认前做一次 `assets audio-survey --html <母本> --save <RUN>/audio_survey.json`。换曲或音效按 `assets audio-sources` 找授权来源，单独下载一个地址，再 `audio-import`。宿主支持总时限才设 20 秒；超时换来源，不重试同一地址、不并行查 `--help`。无合适素材才 `assets audio-render --fallback-reason ...`。人声试听只做短句，选定后再嵌入、只回放受影响步骤。禁止外部音频 URL 和新增自动播放；沿用原首触解锁和静音门。操作见 [AUDIO.md](references/AUDIO.md)。
- **实机只走一遍。** 每条声明路径用 `browser replay --events <E> --report-out <RUN>/browser_replay.json`；不要写到静态 `replay.json`。留证步骤写 `capture: true` 和唯一 `state`，最多 8 个加开局帧。一次看图；短反馈没拍到记「未见」，不写临时 Playwright 重跑。用户点名的 `playable-qa` 在 `report` 完成且 HTML 固定后首录一次，按其技能条件最多补录一次。`record` 已返回帧路径、检查摘要和 `recording_sha256`；不要再 `show` 或读整份 `recording.json`。
- **表现层证据只登记一次。** 收集同版本的 `story/replay/audio` 后用 `presentation prepare` 预填引用，在同一复核记录里填实际看到和听到的结果，再跑各自的 validator。`evidence bind --presentation-dir <RUN>` 只登记有当前哈希的验证结果。`presentation_pending` / `missing_required` 不为空时，补对应证据或写明缺口；不对没变的结果反复 `check`。完整命令见 [QA.md](references/QA.md) §9。
- **背景乐按已确认的 `bed` 执行。** 只改图、文字等时保留母本和上一版未要求改动的 BGM、反馈音、特效路径；`keep` 对比已识别音频成员字节和实际播放，`replace/add` 核对接入原首触/静音后确实循环，`omit` 不代表删反馈音。音频清点无法判定底乐，录屏有声音也不证明是 BGM。曲库直接用 `assets audio-sources` 的目录/授权页，不走通用网页搜索；原创补位的枚举见同一返回（主题描述放 `--text`，不是 `--play` 或 `--material`）。
- **画风贴切度**：主观审美由**主 Agent 判断**，可借 `assets register` 的主色/亮度等代理指标辅助，**不用颜色直方图距离当审美结论**，不强制多候选；用户验收单列，工具不自判。

**外部静态素材包接入（自包含）**：`assets from-bundle` 把任意带 `manifest.json` 的本地静态 PNG 包登记成 `asset` change 并绑定来源，`type:model` 默认拦截；它**不调用任何外部 skill**，素材由平台 `image_generate`、主 Agent 代码/数学绘制或已有本地 PNG 产出。调用只能在唯一确认点之后（付费前不得调用）。判断表见 [ROUTES.md](references/ROUTES.md) §2，契约见 [ADAPTERS.md](references/ADAPTERS.md) §7。三态、阈值、CTA/静音冻结、预算与单文件交付均不变。

## 6. 信任边界与证据可信度

- **相信主 Agent**：维度选择、主观贴切度、复杂算法实现、特殊游戏解析、简单维度的直接改造。`derivation_spec` 是证据链 / 复现 / 归因，不是给主 Agent 设审批门槛；没有置信度否决门。
- **工具必须验事实**：文件是否写对、CTA 目标/静音片段是否变、素材是否真加载、所有声明改动是否生效、有没有未声明字节差异、证据是否绑定**当前产物**哈希、报告是否过期。
- 可追溯但不强制所有改动都是 `find/replace`：支持文本片段、JSON 路径、data URI / 资源哈希登记、算法生成记录（`algorithm` / `generated` / `manual` 完整结果）。计划固定 source/spec/素材与结果文件哈希，消费时重算；`verify` 与 `replay` 用精确前向全文重建对比产物，包括 opaque，不用 URI 遮罩或只查片段。结果里的 `reverse_byte_exact: null` 表示逆向逐字节恢复未执行，不是通过；压缩包成员差异需本次专用工具另行取证。
- 独立 data URI 可用 `asset` 的 `bulk{dir, mapping:[{file,index},...]}` 显式登记；`plan` 期逐条哈希并重建。**压缩游戏包内部的贴图不属于 data URI**，不得把文件名排序当贴图/UV 映射证据；按本次游戏实现专用打包器，保存完整结果文件后用 opaque 登记，并独立验包成员与画面。
- **回放证明「实际产物与计划一致」，不证明语义正确**；构建成功 / 自动检查通过 / 用户验收是三件事，见 [QA.md](references/QA.md)。
- 新方案的 `required_checks` 保留 `contract`、`replay`，并加上 `browser.cta`；旧方案无需重新确认，但交付仍须有下述同页证据。每项 `passed` 必须有同名
  `command`、已通过且绑定当前产物哈希的 JSON 证据；截图和文字说明可附加，不能替代必测项。
- `report` 找不到所给 `--plan` 路径时返回 `draft` / `plan_not_found_at_path`，**不能仅由错路径认定 Agent 绕开工具链**；先定位计划和当前产物再判断。

## 6.1 4.2.0 强制门（guard 必选）

- **`guard` 是 `report` 的第五份必选状态**：检查新增外部/本地资源引用、外链、网络 / storage / eval API 增量、emoji 与符号，并卡 5 MiB 硬上限（2 MiB Meta 单 HTML 仅告警）。结果绑定当前产物与 plan 哈希。可静态识别的非同页商店链接是硬失败，**母本继承也必须修**。
- 没有 `guard.json` 或它失效 → `report` 记 `guard_not_performed` / `guard_result_invalid` / `guard_failed` / `guard_needs_human`，`status` 落回 `draft`。**本版脚本变更会使旧 `tool_sha256` 失效**：同一已确认方案继续用原 plan，不重问用户；运行 `static-gates`、重做当前产物所需的维度/浏览器复核，再 `evidence bind` / `evidence check` / `report`，不要编辑旧 JSON。四个单独门仍兼容；`static-gates` 保留各自的结果文件，`guard --accept` 只在确有用户原话时独立执行。
- `needs_human` 项只能用**用户原话** `guard --accept ID --user-statement "..."` 清除并逐字留痕；agent 不能自接受，hard failed 项不可接受。**信任边界如实标注**：工具只能记录这段字符串，**无法验证它是否真的来自用户**（输出恒带 `statement_source_verified: false`；`accepted_by_user[]` 非空时各项的 `accepted_by` 为 `caller_attested`，未 accept 时该数组为空）；主 Agent 不得自行编造，审计以对话记录为准。这是行为规范，不是机器可证的门。
- **同页外跳必验（即使本轮没改 CTA）**：浏览器商店出口只允许 `window.open(url, "_self")`、当前页 `location` 或同页链接；禁止省略 `window.open` 的 target、`_blank`、`_black`、其他命名窗口或跳到宿主父页。只修打开方式，保留 URL / 包名 / 双端映射、触发条件与时机；保留 `mraid.open(url)`、`ExitApi.exit()` 等容器 API，不依赖投放工具自动修复。用最终 HTML 的 `browser cta --profile delivery` 覆盖实际可达的浏览器 CTA 路径（含原有自动出口）；渠道 SDK 另用对应 `--container` 观测。`failed` 或没触发的 `not_observed` 都不能算通过；缺依赖记 `not_performed`，不能把截图或 guard 通过当成打开方式已核验。无参 SDK 的 `host_controlled` 只证明调用，不能证明目标或真机商店打开。
- 其他观测：`browser qa` 做基线回归与网络/报错/音频/画面/idle/三视口门；`browser story` 出原版|衍生对照图。`assets compare` / `audio-health`（ffmpeg 可选）/ 可选 webp / `flow pacing` 都是复核材料，审美仍由主 Agent 与用户判。
- 完整必跑清单、证据落点与负例见 [QA.md](references/QA.md) §3.1 / §6；命令速查见 [INDEX.md](references/INDEX.md)，环境与超时见 [SETUP.md](references/SETUP.md) §2 / §3.1。

## 7. 工具与文档索引

唯一生产入口 `scripts/toolkit.py`：`python3 scripts/toolkit.py <command> [args...]`；平台侧 `run_skill_script(skill="playable-to-playable", script="toolkit.py", args=["<command>", ...], timeout=<SETUP.md §3.1>)`。`--list` 列出命令及各命令 `timeout_s`，输出单行 JSON；失败结果带 `manual_fallback_required`。

| 组 | 命令 |
|---|---|
| 底座 | `doctor` `proposal` `plan` `apply` `replay` `verify` `contract` `evidence bind\|check` `report` `hash` |
| 静态门（四份独立结果） | **`static-gates`**；也可分别跑 `replay` / `verify` / `contract` / `guard` |
| 维度 | `assets`（含 `compare` / `audio-health` / 可选 webp） `instances` `parameters` `flow`（含 `pacing`） `guide` `presentation` |
| 行为观测 | `browser screenshot\|replay\|anim\|cta\|audio\|qa\|story` |

本地自测：`python3 scripts/selftest.py`（合成样本，不作为生产入口；平台自动排除 `selftest*.py`）。
文档导航见 [references/INDEX.md](references/INDEX.md)，可复制配置见 [TEMPLATES.md](references/TEMPLATES.md)，环境与平台约束见 [SETUP.md](references/SETUP.md)。

生图统一用平台原生 `image_generate`；只看 `image_valid=true` 为成功图，`ok`/`mode` 不作判据；超时、`fallback_used=true` 或 `image_valid=false` 按 [SETUP.md](references/SETUP.md) §3.1 由主 Agent 兜底，不计成功图。

## 8. 执行效率红线

0. 端到端自主推进；同一完整衍生方案只确认一次，缺输入/矛盾可先澄清、方案实质变化须重确认。超时不反复弹卡，组合任务不增加开始适配前的成品验收。
1. 禁止无 deadline 的等待/回放脚本；所有调用按 [SETUP.md](references/SETUP.md) §3.1 设 timeout，`browser`、`pack_cache` 与 `toolkit.py` 另有内层护栏。**超时、SIGTERM、Exit Code 缺失都算失败**，即使外层工具返回 `ok:true`。超时前记录当前构建阶段；不要连续重跑同一昂贵打包器。
2. 同一校验失败先定位根因，再对已修正的输入至多重试 1 次；多次 60–90s 终止不得当成功，应缩小到单个素材/压缩成员做有界诊断。仍失败则由主 Agent 按 [SETUP.md](references/SETUP.md) §3.1 完成可确定步骤，并如实记「未通过 / 未验证」。
3. 无依赖的工具调用同批并发；不整读大文件，定位/grep 后局部读。
4. vision 抽帧每组 2–3 张、同组同问，不逐帧调用。同一次要回答的对照（开局、失败、结算）放进同一次调用；状态多时按问题拆开，不按每张探针图各调一次。
5. **文档分层加载**：默认只读本文件 + `references/INDEX.md`；`ROUTES/CONTRACTS/ADAPTERS/QA/TEMPLATES/SETUP` 按命中章节再读，不一次全读。
6. **上下文只读一次**：团队上下文与身份文件若已由平台注入，不重复读取；缺失时只读一次并记录。
7. **大 HTML 先 grep 后局部读**：5MB 级单文件先用 Grep 定位 script/base64/关键逻辑，再 Read 命中片段，不整段读入。
8. **分析够用即停**：按本次维度取最小必要证据；普通参数或纯文案先局部定位，但若数据只在压缩包成员中，允许一次定向解包，不把“禁止解包”当硬门。整体风格/大批量换图才做必要的视觉取证。**同一源文件的静态自检（`open(...).read()` / `count` / Grep 命中抽查）单回合最多 5 次**：多项断言合并进一次脚本输出，禁止把验收清单拆成几十次单条 Bash 逐项重读同一文件；达到上限即停止自检，用已得证据整理成一条结论，未覆盖项如实记「未验证」。实测一次会话对同一 `source.html` 反复计数自检 274 次，直到 `Max turns (300) exceeded` 才失败；平台侧对同一文件的重复只读自检另有循环护栏，触发会提前结束回合。
9. 生图先列**实际被引用的成员清单与角色映射**（索引、纹理尺寸、sprite-frame、用途、前/后状态、复用关系），再按用途生成；独立选角卡须有独立形象，不能把一张头像复制成整套。先做角色/背景/重要控件小样并截图配准，合格后再扩展；相互独立的图分批并发，观测 `queue_ms`，队列增长时减小批量，不为省时省掉关键素材。仅返工失败的成员，保留已选素材及中间产物。
10. **大包增量构建**：`references/ADAPTERS.md` §2.1 的 `pack_cache.mjs` 用生成脚本及其每个成员的源图/新图/参数哈希缓存**完全相同的最终编码字节**；只对变化成员重新编码，一次重组资源包并写入 HTML。先核成员对应关系、尺寸/alpha/UV、每张角色卡差异和已有压缩包哈希结构；记录各阶段耗时与输入/输出哈希。超时/空输出/SIGTERM/无 exit code 均是失败，绝不因外层 `ok:true` 当成功；一次失败后只定向诊断瓶颈成员，不能连跑十几次整个慢脚本。缓存命中仍须验证最终包和可玩性，不降低图片质量或跳过视觉审查。
11. **一次可用验收而非循环打包**：先 `static-gates`；迭代仅复核改动面（`browser … --profile iterate`），定稿 HTML 固定后以 `--profile delivery` 做完整回归、并排和必要路径；缺浏览器依赖如实记 `not_performed`。开局、用户声明的正常/失败/重试/CTA 路径和应看的视觉状态不减项。`guard` 缺失、未通过或过期不能跑交付档，排错可显式取迭代截图，不作交付证据。同一确认方案的交付档 `qa` 最多 2 次（首次 + 修正后一次），换输出路径或重建同一方案的 plan 不重置；同一 HTML 不并行跑多个浏览器。仅在当前文件和证据对应且必验项无缺时称完成交付准备，用户验收仍未验证。完整流程见 [QA.md](references/QA.md) §3.1 / §9。
12. 产物按 §0 写入路径：中间件与证据放 `/workspace/work/playable-to-playable/`，最终 `derived.html` 放 `/workspace/outputs/playable-to-playable/`；临时文件放 `/tmp/playable-to-playable/`。**不写 skill 包目录**（平台对 skill 目录只读）。命令行传相对路径时相对当前工作目录解析。版本变更见本文件「版本口径」段。
13. **浏览器与独立质检用一致的移动触摸配置**：默认画幅为 405×720、DPR 2、Android 移动端触摸。`probe` 输出布局 CSS 坐标和画布矩形。没写 viewport meta 的母本可能采用更宽的布局视口；从截图取坐标要换算 `visual_viewport.scale` / 偏移和 DPR。缩放路线不用自动转换。`page_hint.accepted` 仅代表最近响应符合接口，`ever_accepted` 记录历史。按独立质检的规则判断是否已有有效操作、是否应补录；随机棋盘不用固定坐标补录。
14. **表现层换皮不要另起一套浏览器**：用户要的是同骨架换外观、音色或原事件反馈时，在 spec 写 `presentation_layer`（`reads`、`surfaces`、`events`、`bed` 四个短句）。`bed` 用 `keep`、`replace`、`add` 或 `omit`。确认句只带这四句，不带逐张素材。执行时用一次 `browser probe`，再按声明的状态各留一张原尺寸对照。全包换图比例、`cc.color` 关键词、只改加载页、只重编码、只改未引用资源，都不能当成已经换好。`hook_change_ratio` 仍只表示画面有没有在动。
15. **所有品类共用的省时路径**：改声音或开启 `presentation_layer` 时做一次母本 `audio-survey`；它只清点可见标记，不判定背景乐。只改种子/难度且未开表现层时不新增步骤。用 `browser probe` 和正式子命令观察，不自行另写回放反复跑。胜负、失败重试、CTA、静音覆盖不减；长按、滑动用 `hold` 或含 `ms` 的 `drag`。`browser story/replay/cta/audio --report-out` 保存交付证据，格式见 [TEMPLATES.md](references/TEMPLATES.md) §3。

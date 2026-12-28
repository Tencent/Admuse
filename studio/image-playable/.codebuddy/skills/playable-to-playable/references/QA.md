# QA：状态分层、证据绑定与验收（4.3.0）

> 一句话：**构建成功 / 自动检查通过 / 用户验收是三件事**，工具只覆盖前两件。
> 自动检查不证明玩法语义正确，也不代替真机通关与用户验收。

## 1. 三层状态（不可越级自称）

| 状态 | 含义 | 谁判定 |
|---|---|---|
| `build_ok` | `apply` 成功、产物存在且哈希确定；`replay` 能由计划重建 | 工具 |
| `checks_passed` | replay / `verify` / `contract` / `evidence check` / **`guard`** 五份状态都在且通过，且证据绑定当前产物 | 工具 |
| `user_accepted` | 用户按自己标准真机验收通过 | **仅用户**；工具恒写 `NOT VERIFIED` |

`report` 的 `status` 只有两种：`draft` 或 `checks_passed_pending_user_acceptance`；
**永远不写 `pass` / `ready` / `complete`**。回放未过、检查缺失、证据过期、**或没跑 `guard`** 都落回 `draft`。
`build_ok` 要求 `apply_receipt.json` 与 `replay.json` 都在且通过；`checks_passed` 要求 replay / verify / contract /
evidence_check / **guard** 五份状态都在且 `ok:true`、**绑定当前产物与 plan 哈希**、**清单至少一项 `status: passed`**、且无 `failed` 项。
`guard` 是 4.2.0 起的第五份必选状态：缺 `guard.json`、文件里 `command` 不是 `guard`、`status` 不是 `passed`、
或 `requires_human_review` 未清，都会阻塞。
否则 `report` 输出 `blocking_reasons`（如 `build_or_replay_not_current`、`state_missing_failed_or_stale`、
`guard_not_performed` / `guard_result_invalid` / `guard_failed` / `guard_needs_human`、
`evidence_or_reference_changed`、`checklist_failed_or_required_not_passed`、`checklist_has_no_passed_items`）与 `checks_summary`，并落回 `draft`。`spec.required_checks` 为本次必测 ID；必测 `not_performed` 阻塞，非必测项保留原状态。
报告另留痕 `states.guard`、`guard_status`、`guard_needs_human`、`guard_warnings`（字段清单见 [TEMPLATES.md](TEMPLATES.md) §8 报告状态模板；必跑清单见本文件 §3.1）。
报告同时留痕 `confirmation_binding`（`proposal_hash` 或 `text_only`）。
`contract.semantic_attestations` 与 `report.unverified_dimensions` 只是**展示字段**：前者是主 Agent 的语义见证（`auto_pass:false`），后者列出只有 `note`、无 `changes` 的维度。二者都不计 passed、不改变 `build_ok` / `checks_passed` / `status`；语义见证也不能替代 CTA / 静音 / 胜负的字面检查。要把一个维度变成"通过"，只能补真实执行的文件型 check 项并绑定进 `evidence`。

## 2. 标准交付序列

所有命令的 `timeout`、失败字段和主 Agent 兜底见 [SETUP.md](SETUP.md) §3.1；外层 `ok:true` 不能覆盖内层 `ok:false` / `manual_fallback_required`。

以下为本地等价写法；平台执行必须包装为 `run_skill_script(... timeout=SETUP.md §3.1 的平台值)`。

```bash
RUN=/workspace/work/playable-to-playable
OUT=/workspace/outputs/playable-to-playable
SRC=/workspace/downloads/playable-to-playable

# 先落盘待确认方案并显式问用户一次；超时不算同意，用户回复后从 pending_confirmation.json 恢复
python3 scripts/toolkit.py proposal --spec $RUN/spec.json --save $RUN/pending_confirmation.json
python3 scripts/toolkit.py plan   --spec $RUN/spec.json --source $SRC/source.html --out-dir $RUN --plan-out $RUN/plan.json
python3 scripts/toolkit.py apply  --plan $RUN/plan.json --out $OUT/derived.html --run-dir $RUN
python3 scripts/toolkit.py static-gates --plan $RUN/plan.json --out $OUT/derived.html --run-dir $RUN
# STORE_URL 是 spec 里当前回放分支的冻结目标；把 cta.json 登记到 checks.json 的 browser.cta 项。
python3 scripts/toolkit.py browser cta --profile delivery --plan $RUN/plan.json --guard $RUN/guard.json \
    --file $OUT/derived.html --expect "$STORE_URL" --events $RUN/cta_events.json --report-out $RUN/cta.json
# 按维度叠加 checker，例如：
python3 scripts/toolkit.py assets check --plan $RUN/plan.json --out $OUT/derived.html --save $RUN/assets_check.json
python3 scripts/toolkit.py presentation check --spec $RUN/spec.json --out $OUT/derived.html --save $RUN/presentation.json
# 有浏览器时按 §3.1 完成交付档 QA / story；有声明的路径再产轨迹
python3 scripts/toolkit.py browser replay --profile delivery --plan $RUN/plan.json --guard $RUN/guard.json \
    --file $OUT/derived.html --events $RUN/events.json --out $RUN/replay_last.png --trajectory-out $RUN/trajectory.json
python3 scripts/toolkit.py flow paths --spec $RUN/spec.json --out $OUT/derived.html --trajectory $RUN/trajectory.json --save $RUN/flow_paths.json
# 不需要轨迹时，省略 replay / flow paths 和 bind 的 --trajectory
python3 scripts/toolkit.py evidence bind --plan $RUN/plan.json --out $OUT/derived.html \
    --evidence $RUN/evidence.json --checks $RUN/checks.json --trajectory $RUN/trajectory.json
python3 scripts/toolkit.py evidence check --plan $RUN/plan.json --out $OUT/derived.html \
    --evidence $RUN/evidence.json --save $RUN/evidence_check.json
python3 scripts/toolkit.py report --plan $RUN/plan.json --out $OUT/derived.html --run-dir $RUN \
    --guard $RUN/guard.json
```

`report` 生成 `GATE_REPORT.md` + `report.json`；`states` 里未跑的检查标 `not_performed`，不冒充通过。
若传入的 `--plan` 路径不存在，`report` 只输出 `plan_not_found_at_path`、`toolkit_bypassed:null`、`status:draft`；这不证明 Agent 绕开工具链，亦不证明其他位置没有检查结果。请先找到真实计划，缺失则如实报告未验，**不要以自写脚本的 `ok` 代替正式证据**。
`presentation check` 的本地化扫描只做**声明内 key 的 present/count**（spec 的 `locale_keys.source/target`）：显式要求转换时 source/target 语言及两侧非空清单必填，`conversion_requested=false` 只要求 source key 存在；`true` 要求 target key 存在且 source key 不再残留，缺失/残留 → `ok:false`。空清单和空片段不能通过，结果带当前产物 SHA-256。它**不能保证清单覆盖全部实际画面**，不会自动发现 Cocos/压缩包内文案，原始脚本保留已不用的语言字段也可能出现假红；不能拿静态字串命中作为字体、截断、完整翻译或视觉可用性的证明。必须另对所有可达场景截图/交互复核，来源和结果证据与当前产物绑定，再写入文件型 `checks.json`；无真实证据只能标 `not_performed`。

## 3. 证据绑定清单（`evidence bind`）

```text
bound_to.artifact_sha256   当前产物 HTML 哈希（错哈希 / 过期证据一律拒绝）
bound_to.plan_sha256       plan.json 哈希
bound_to.spec_sha256       derivation_spec 哈希
source_sha256              改造前原版基线哈希（前后基线必须一致）
assets[]                   每个素材 change 的路径 + sha256
checks[]                   每项检查的 id / status / 证据文件 sha256（清单不得为空）
outputs[]                  outputs 矩阵每个产物的路径 + sha256 + dimension_values
trajectory                 行为轨迹文件 + sha256（若有）
env                        Python / Node / Pillow / skill_version / schema_version
user_accepted              NOT VERIFIED
```

`evidence check` 会重新算当前哈希逐项比对，输出 `stale[]`、`bad_outputs[]`、`stale_report`：

- 产物被改过但证据没重绑 → `stale: ["artifact_sha256", ...]`，拒绝。
- `report.json` 里的 `artifact_sha256` 与当前产物不符 → `stale_report: true`，拒绝（过期报告）。
- `checks` 为空数组 → `empty_checklist`，拒绝。
- evidence 文件不存在 → `evidence_file_missing`，拒绝。
- 证据里自写 `user_accepted: true` 而无 `user_statement` → `acceptance_cannot_be_self_declared`，拒绝。
- `checks.json` 里任一项 `status: failed` → `report` 记 `failed_checks`、`checks_passed=false`、`status=draft`；
  状态取值只允许 `passed` / `failed` / `not_performed`，声明了轨迹文件但文件不存在 → `evidence_file_missing`。
- `passed` 引用的 JSON 若 `ok:false`、`status:failed/not_performed/draft`、不含有效结果，或 `artifact_sha256` 不是当前 HTML，`evidence bind` 拒绝；`evidence check` 再复核。产物相关检查与轨迹必须绑定当前产物哈希；表现层还核创建时的方案、工具与底层回执/原帧哈希。图片/视频人工判读仍需逐项记录依据，文件存在本身不证明质量。

## 3.1 必跑检查清单（按序执行；缺项如实记 `not_performed`）

正式生产用 `static-gates --plan P --out H --run-dir RUN` 取代单跑四个静态门。下表的无 `--profile` 浏览器写法是旧版单项诊断命令；4.3.0 的交付档命令见下方。

| # | 命令 | 必选性 | 证据落点 | 门 / 判据 |
|---|---|---|---|---|
| 1 | `guard --plan P --out H --save RUN/guard.json` | **必选**、离线，`report` 硬门 | `guard.json` | 新增外部/本地资源引用或 emoji → `failed`；新增外链、网络 / storage / eval API 增量、U+2600–27BF 符号 → `needs_human`（须用户原话）；>5 MiB `failed`，>2 MiB 仅 `warning`。可识别的非同页商店链接即使从母本继承也 `failed`。工具无法验证 `--user-statement` 来源 |
| 2 | `browser qa --file ORIG --events E --idle-ms 15000 --out-dir RUN/qa_orig --report-out RUN/baseline_qa.json`，再 `browser qa --file H --baseline RUN/baseline_qa.json --source ORIG --events E --idle-ms 15000 --out-dir RUN/qa_derived --report-out RUN/qa.json` | 有 Node+Playwright 时**必跑**；否则 `not_performed` | `baseline_qa.json` / `qa.json` | 两次用不同 `--out-dir`；`--baseline` 需绑定 `--source`。检查网络/本地引用、console、首触前音频、无输入 CTA、已观测商店 CTA 打开方式、`hook_change_ratio ≥ 0.03` 与三视口渲染；无输入自动推进仍需人工观察。原版静止时 hook 门可为 `inherited` |
| 3 | `browser story --file H --baseline-file ORIG --events E --out RUN/story.png --at 0,2,4` | 有浏览器时**建议跑** | `story.png`（stdout 单行 JSON） | 同输入同帧的原版 / 衍生并排图，`frames ≤ 9`；`aesthetic_judgement: main_agent_only`，只是复核材料 |
| 4 | `browser cta --profile delivery --plan P --guard G --file H --expect URL --events E --report-out RUN/cta.json` | 交付必跑，含继承的 CTA | JSON + 回放末帧 | 浏览器分支不加 `--container`；SDK 分支用 mraid / fb / exitapi / pangle / mintegral / liftoff。`--expect` 使用冻结目标；可用同一事件轨迹覆盖多入口。坐标默认 405×720 CSS、DPR 2 |
| 4a | `browser probe --file H --width 405 --height 720`（可选，`--selector CSS` 收窄） | 写 `events.json` 前**建议先跑一次** | stdout 单行 JSON：`elements[]` 含真实 `id`/`class`/`text`/视口相对 `x,y` | 用于拿真实可点击元素，不要另写临时脚本猜 `#startTitle` 这类 ID（猜错得到 null）。把结果里的 `x,y` 直接填进 `events.json` 的 tap/click；`--selector` 只在你已知道 CSS 时用 |
| 5 | `assets compare --plan P --out H --save-png RUN/compare.png` | 换了静态素材时必跑 | 并排 PNG（stdout 单行 JSON） | 逐张 original vs replacement 人工复核；`aesthetic_judgement: main_agent_only`；输出覆盖产物会被 `path_collision` 拒绝 |
| 6 | `assets audio-health --file AUDIO --save RUN/audio_health.json`（或 `--html H --index N`） | 改了音频时建议跑 | `audio_health.json` | 无 ffmpeg → `not_performed / ffmpeg_missing`；有则查 `clipping` / `too_quiet` / `leading_silence` |
| 7 | `assets rebuild --source A --new B --out B.webp --format webp --quality 82`（可选） | 需要压体积时 | 输出图片 `B.webp` + stdout 单行 JSON（无 `--save` 落盘参数） | `mime: image/webp` + `requires_browser_recheck: true`；压缩后必须重跑浏览器复核**与 guard** |
| 8 | `flow pacing --spec S --save RUN/pacing.json` | 改了流程/节奏时建议跑 | `pacing.json` | `evidence_level: "D"` 启发式时长预算；**参考值不参与 `ok`**，但 `ok` 仍由声明的 `stages` 与 `budget_ms` 决定（`bool(stages) and not over`），只作方向参考 |
| 9 | `report --plan P --out H --run-dir RUN [--guard RUN/guard.json]` | **必选** | `GATE_REPORT.md` + `report.json` | 五份 state（replay / verify / contract / evidence_check / **guard**）全在、`ok:true` 并绑定当前产物与 plan 哈希；否则 `draft` |

`guard` 的 `--save` 必须指向 `report` 读取的同一路径，也可用 `report --guard FILE` 显式指定。`guard` / `assets.compare` / `browser.qa` / `browser.story` 等产物观察**必须带当前 `artifact_sha256`**；表现层三份检查还绑定 plan、工具和引用文件哈希。产物一改就重跑，不复用旧 JSON。`report.ok: true` 只表示成功生成报告；`status: draft` 或 `checks_passed: false` 仍不可交接，即使四份静态门都通过。
**信任边界**：`guard --accept` 只把 `--user-statement` 逐字记进 JSON，`statement_source_verified` 恒为 `false`、`accepted_by` 为 `caller_attested` —— 工具**不能证明**这句话来自用户。主 Agent 不得自行编造用户原话，审计以对话记录为准；这是行为规范，不是机器可证的门。
**旧 run 迁移**：4.2.0 之前没有 `guard.json` 的 run 在 `report` 时落回 `draft`（`guard_not_performed`）。但**只补 guard 不够**：`binding()` 的 `tool_sha256` 覆盖 scripts 目录下所有 `.py` / `.mjs` 与包根 `requirements.txt`，4.2.0 改了脚本、新增 `guard.py` 后该值必变，旧 run 的 replay / verify / contract / evidence_check 会被 `state_missing_failed_or_stale` 判过期，`evidence check` 也会报 `stale`。必须用新脚本**重跑全部五份状态文件**（replay / verify / contract / evidence check / guard）并重新 `evidence bind` 后再 `report`，**不要编辑旧 JSON 伪造状态**。
**复核材料不改变三态**：第 2–8 项的 `story` 图、`compare` 图、`pacing` 参考、音频体检都只是观察与人工判断依据，`aesthetic_judgement: main_agent_only`；它们不会把 `user_accepted` 变成 `VERIFIED`。

4.3.0 定稿浏览器命令（`P`、`H`、`ORIG`、`E`、`RUN` 依次为计划、当前衍生 HTML、原版 HTML、同一份事件 JSON 和运行目录）：

```bash
python3 scripts/toolkit.py browser qa --profile baseline --file "$ORIG" --events "$E"
# BASE 取上一条返回的 report_out；不要用衍生版或迭代结果当基线
python3 scripts/toolkit.py browser qa --profile delivery --plan "$P" --guard "$RUN/guard.json" \
    --file "$H" --baseline "$BASE" --source "$ORIG" --events "$E" \
    --out-dir "$RUN/qa_derived" --report-out "$RUN/qa.json"
python3 scripts/toolkit.py browser story --profile delivery --plan "$P" --guard "$RUN/guard.json" \
    --file "$H" --baseline-file "$ORIG" --events "$E" --out "$RUN/story.png" --report-out "$RUN/story.json"
```

完整 QA 保持**竖屏空闲 15 秒 + 三视口渲染**和原判据。容器如有指定，两侧使用同一值。缺浏览器依赖标 `not_performed`；guard 未通过、缺失或过期，不能运行交付档。交付档 `qa` 按同一方案指纹最多两次；错误基线、依赖缺失或输出路径冲突不算一次实际回归，换输出名或重建同一方案的 plan 不增加次数。

原版在本会话工作区复用：原版字节与真实路径、Chromium 版本/运行器、容器、事件、空闲窗口和视口/DPR 一致才命中；截图缺失/变动或观察到本地依赖时不复用。健康命中不消耗基线重复构建次数。衍生版不缓存。零输入 QA 仍可用于无输入渲染和空闲回归，`interaction_coverage: not_performed`；有输入也不自动证明玩法结果。旧版本的证据因 `tool_sha256` 变化要重新跑四份静态门、所需浏览器/维度复核和 `evidence bind/check`，无需对同一方案重新确认。

## 4. CTA 与静音必须独立检查

- `contract` 单独跑，不因 `verify` 通过就省略；它只核 CTA 目标 URL / 包名 / 双端链接、静音门、
  胜负判定结构与额外冻结片段，逐项给 `ok` / `out_count` / `source_count`。
- **目标、时机、打开方式分开检查**：仅修同页外跳时保留原触发时机；另有已确认的节奏改动才调整出现条件。目标字符串须在产物中存在且计数与原版一致。
- `browser cta` 同时记录 `target_matched` 和 `cta_navigation`：`same_page` 表示观察到当前页的冻结目标，`failed` 表示观察到非当前页出口（包括未给 target、命名窗口、链接的 `<base target>`），`not_observed` 表示未复现，`host_controlled` 表示观察到 SDK 出口。复核逐步 `observations`，不能以一处同页代替其他可达入口；延迟或自动出口在轨迹里加对应等待步。`guard` 静态卡已知商店/冻结 URL 的非同页 `<a>` / `<area>`；脚本及压缩包分支必须实际回放。衍生回归 QA 发现已知商店的非同页出口也会失败，即使母本同样违规。
- 外部导航被阻断，`browser_navigation_completed: false`、`real_host: not_tested`。有参 SDK 如 `mraid.open` 核对 URL；无参 SDK 的 `target_matched: false` 不代表配错，但必须把真实目的地标为未验证。登记 `browser.cta` 必测项只收当前产物的交付档，不能用截图、迭代报告或投放工具自动修复代替。
- `browser audio --events E --report-out RUN/audio.json` 记录原生媒体进度或连到输出、增益非零的音源；断开的音源与无关增益不当作起声/静音。`mute_gate_observed: null` 表示没跑静音动作；`false` 表示探针没观察到对应输出受控，不代表所有引擎都未静音。表现层复核同时引用原版和衍生件，先核首触，再分开判断 BGM、反馈和静音。默认用同一事件文件；如果热区移动，两侧可使用不同坐标，但每个非等待动作须有唯一且对应的 `state` 标签，动作类型、等待和长按/拖动时长、按键须一致。标签只用于对齐，仍须核对两侧实际触发了同一游戏步骤。特殊引擎用绑定当前产物和事件、可解码的原声片段复核；工具不替人听音色或评估混音。
- 仅显式启用 `presentation_layer` 时追加 `presentation visual/route/audio`。`visual` 引用交付档 `browser story --report-out` 的原尺寸配对，核对开局及至少一个不同状态；小字可在原帧上局部放大看。`route` 分别引用胜利、失败重试（母本无此路径可说明）、CTA 出现条件的具体回放与步号；常驻 CTA 不要求自动打开。`audio` 分开登记背景乐和反馈，不能拿一个音源的出现同时抵两项。完整 JSON 见 [TEMPLATES.md](TEMPLATES.md) §3。

## 5. outputs 矩阵与增量回归

- 多变体（seed / 难度 / 地区 / 横竖屏 / 性能档）写进 `spec.outputs[]`，每项 `id` + `file` + `dimension_values`。
- `evidence bind` 自动把矩阵内每个产物哈希绑定；`evidence check` 逐一核对，缺文件或哈希不符 → `bad_outputs`。
- `instances diversity` 核开局指纹互异；`presentation variants` 核变体文件存在；
  增量回归只重跑**受影响变体**（依赖哈希变化决定），不把某变体的证据套给另一变体。
- 批量归因：`plan_sha256` + `dimension_values` 定位「哪个产物由哪套维度值生成」。

## 6. 负例清单（本地自测已覆盖）

| 负例 | 期望结果 |
|---|---|
| 未确认 / 超时自动默认的方案 | `plan` 拒绝 `plan_not_user_approved` / `timeout_auto_default_is_not_consent` |
| 两个维度改同一 `find` | `conflicting_change` |
| 产物 CTA 目标被改 | `verify` 与 `contract` 均失败 |
| 产物出现未声明字节改动 | `undeclared_diff: true`，拒绝 |
| 用错哈希的产物去核验证据 | `stale: ["artifact_sha256"]` |
| 空检查清单 | `empty_checklist` |
| 过期报告 | `stale_report: true` |
| 自声明用户验收 | `acceptance_cannot_be_self_declared` |
| 把 `selftest.py` 当生产入口 | `test_entries_are_not_production_commands` |
| opaque 与可逆 change 混用 | `mixed_opaque_and_reversible_not_supported` |
| 确认后偷偷改了维度 | `plan` 拒绝 `proposal_drift` |
| 声明改动抹掉胜负/CTA/静音片段 | `frozen_fragment_overwritten` |
| 提案的冻结字面见证没在母本中找到 | `proposal_preflight_failed` / `frozen_witness_not_in_source` |
| opaque 重建产物丢失冻结片段或出现次数改变 | `opaque_frozen_contract_failed` |
| 检查清单全是 `not_performed` | `report` 落回 `draft`，`blocking_reasons` 记 `checklist_has_no_passed_items` |
| 短 `find` 归一化掩盖未声明新增实例 | `verify` 仍报 `undeclared_diff: true` |
| 声明轨迹文件但不存在 | `evidence_file_missing` |
| 衍生版新增外部 `<script src>` / 本地文件引用 | `guard` 记 `failed`（`new_external_resource_reference` / `new_local_resource_reference`） |
| 衍生版新增 emoji | `guard` 记 `failed`（`new_emoji`），hard 项不可 `--accept` |
| 新增外链 / `fetch` / `localStorage` 等 API 增量 | `guard` 记 `needs_human`，需用户原话 `--accept ... --user-statement` |
| 产物 >5 MiB / >2 MiB | `guard` 记 `failed`（`artifact_over_5mib`）/ 仅 `warning`（`over_meta_single_html_2mib`） |
| 用别的命令结果顶替 `guard.json` | `report` 记 `guard_result_invalid`，落回 `draft` |
| **没跑 `guard` 就出报告** | `report` 记 `guard_not_performed`，`status=draft`（4.2.0 旧 run 的预期行为） |
| `needs_human` 未清就出报告 | `report` 记 `guard_needs_human`，`status=draft` |
| `guard --accept` 不给用户原话 / 想接受 hard 项 | `user_statement_required` / `failed_items_cannot_be_accepted` |
| `browser qa` 基线不是原版产出的 | `baseline_not_from_source` 拒绝 |
| `browser qa` 给了 `--baseline` 却不给 `--source` | `baseline_source_required` 拒绝（防止自造基线把新增请求判成 `inherited`） |
| 把 agent 自编的 `--user-statement` 当用户原话 | 工具**无法识别**；结果恒带 `statement_source_verified:false`，审计须查对话记录 |
| 旧 run 只补 `guard.json` 就想恢复 | `state_missing_failed_or_stale`（`tool_sha256` 变了），须按 §3.1 重跑全部五份状态 |
| `assets compare` 输出路径指向产物本身 | `path_collision` 拒绝 |

## 7. 主观项与用户验收

- 画风贴切度、手感、引导是否有效、状态机语义是否正确：由**主 Agent 判断**并写入证据说明；
  工具可给代理指标与轨迹，但不设置信度门、不自动判通过。
- 玩法完成（真机通关 / 达成目标）由用户按自己标准定义；类目不同标准不同（拼图、消除、排序、合并各有各的完成条件），
  skill 不预设唯一形态。
- 未交用户证据时状态恒为 `NOT VERIFIED`，**不得**写 `pass` / `ready`，也不得用 `SELFTEST PASS` 顶替。

## 8. `SELFTEST PASS` 的边界

`python3 scripts/selftest.py` 是**合成样本 + 本地假图**的工具链自测，覆盖计划/确认/冲突/应用/精确前向重建/
冻结内核/未声明差异/证据绑定/负例/各维度 checker/json_path/opaque 路径/命令分发，
并覆盖 proposal 方案指纹与漂移、冻结片段被覆盖、opaque 重建丢失冻结见证、短 `find` 掩盖、
清单全 `not_performed` 空转、素材等比重建与 registered 降级、solver hook 与音频声明。
4.2.0 另覆盖 `guard` 静态退化（含**无引号 HTML 属性**）/ 体积门 / 缺 guard 落回 draft / 非 guard 文件顶替 / accept 需用户原话、
`assets compare|webp|audio-health`、`flow pacing` 的 D 级参考，以及 **Node + Playwright + Chromium 都可用时**的 `browser qa|story|cta` 实跑。

它**不覆盖**：真机通关与目标完成、CTA 真实跳转（设计上被拦截）、真实广告网络 SDK（容器桩只是替身）、
音频音色生成、画风审美贴切度、用户验收。`guard` 也**不解码 base64 / `data:` 内嵌载荷**：`data:text/html` 之类内容内部的外部引用不会被静态发现，需靠 `browser qa` 观察实际请求。`SELFTEST PASS` 只表示本地工具链按文档工作。
`browser` 层未真实运行时一律记 `not_performed`，不算失败也不算通过：Node 不在 PATH 时 `node_layer` 记 `not_performed (node not on PATH; browser runtime untested)`；Node 可用但 Playwright/浏览器缺失记 `entry_dispatched; browser runtime untested (dependency_missing)`；其他启动失败记 `entry_dispatched; browser runtime untested (<error>)`。以上情形都会把 `real browser boot` 写进 `not_covered`。
本机已装 Node + Playwright + Chromium 时，`browser qa/story/cta` 会**真实启动浏览器**，`node_layer` 以 `browser runtime exercised` 开头（完整值 `browser runtime exercised (qa/story/cta container)`），此时 `real browser boot` 不再列入 `not_covered`；但这仍不等于真机 / 用户验收。本机实测状态见 [SETUP.md](SETUP.md) §2。

## 9. 耗时有界的制作与验收（质量不降级）

1. 记录 `source_sha256`，先清点原版实际流程和**每一张被引用**的纹理/角色卡/状态图、原版 CTA、语言包。这次会改声音，或方案含 `presentation_layer` 时，对这份母本跑一次 `assets audio-survey` 再确认；消除、跑酷、合成、塔防同一条命令。它不代替播放验收。保存索引→用途→新文件显式映射；同一个原版的 12 张不同选角卡不能用一个人物头像批量覆盖。
2. 用户同意后先用关键场景小样检查新背景、主角前后状态、独立角色卡、遮罩、工具和 UI 是否配准：检查原版对照、alpha 边界、发丝/服饰位置、可见英文与热区；失败只重做问题成员，成功成员保留。不凭缩略图哈希不同就声称角色设计不同，必须人工并排确认。
3. 用 `pack_cache.mjs` 缓存逐成员最终编码；只改变更成员，保留同质量编码参数，运行单次正式打包。将解包/生图（含 `queue_ms`）/编码/重组/浏览器各阶段的起止时间、成员数、缓存命中率、失败码写入 `work/playable-to-playable/build_timing.json`；并发的 `duration_ms` 不能简单相加等于墙钟时间。压缩/重包超时或失败须记录为失败；查具体成员后最多再重试一次修复后的输入。
4. 完整 HTML 稳定后，做**一轮**有界的完整回归组合：先跑 `guard`（§3.1 第 1 项，离线硬门），再 `browser replay` + `browser qa`（先原版基线、后衍生版）+ `browser story` 并排图 + 必要的 `screenshot` / `anim` / `cta` / `audio`，各步按 [SETUP.md](SETUP.md) §3.1 设 timeout，并用真人指针或等效轨迹覆盖正常通关、失败/重试、CTA 目标及音频门。路径回放就是这一次 `browser replay`：要留证的步骤写 `capture: true` 和 `state`，最多 8 张，开局帧一并返回。不要再写临时 Playwright 脚本，也不要读 `browser.mjs` 或用 `--help` 查用法。看图一次覆盖这组帧；没拍到的短反馈记「未见」。逐场景比较原版/衍生版。节点、人物卡和英文覆盖应有成员表及截图证据；任一步失败不能只靠源码片段或合成 selftest 代替。产物只要在 `guard` 之后又被改动过，必须重跑 `guard` 与浏览器复核，不复用旧证据。
5. 文件型机器检查只有真实 `ok:true` 且绑定当前产物才填 `passed`，否则填 `failed` 或 `not_performed`。人工视觉/玩法复核也要落成文件型 check 项，失败或未完成写 `failed` / `not_performed`，不写成 inline 自声明。所有**用户指定的必验项**未满足时不以“可试玩”上传充当终版；报告未完成项及证据，若需要预览版须与最终交付明确区分。最终本地 SHA-256 与 COS 下载回读哈希相同才报告已上传（上传 / 回读是主 Agent 借平台能力完成的交付动作，本包代码不调用 COS，非运行依赖）。

**可选表现层**：spec 写了 `presentation_layer` 时，`plan` 才把 `presentation.visual`、`presentation.route`、`presentation.audio` 加进必测。画面用同一 405×720 CSS、DPR 2 触摸，对齐原版和衍生版的开局以及至少一个选中、提示、错误或反馈状态；对照图长边至少 320，缩略动检帧不能过关。对比度只记录，不单独决定通过。只改加载页、只重编码、只改未引用资源、全包换图比例或 `cc.color` 关键词都不过关。跳转引用交付档的 `browser replay/cta`，按母本真实出现条件回放，不要求自动打开商店，并排图不能代替。音频按 §4 比较原版和衍生版的实际输出，指定 `mute` 操作并验证它控制了正出声的音频路径；单靠全局标志翻转或登记清单不能代替。没写 `presentation_layer` 时这些项不加入默认必测。

**迭代档只验证改动面**：只换图时看成员并排、开场、第一次有效操作及对应热区；文案/布局看改动画面、溢出/安全区及热区；题面、难度、流程和引导只跑改动路径。使用 `browser story/replay/screenshot --profile iterate`，短事件清单缩小范围（`--at` 只选帧，不会删掉中间事件）。迭代和交付都在 405×720 CSS、DPR 2、移动端触摸上跑，一次真实触摸通过后再扩大路径。guard 未通过时可做单次诊断截图，不作交付证据；迭代轨迹不得代替定稿 `flow paths`。定稿仍覆盖声明的胜、败、重试、CTA 和必要音频/视觉状态。同一 HTML 不并行跑多个浏览器。

**复用表现层回执**（没有 `presentation_layer` 时跳过）：以已有文件建一个复核记录，没收集的回执不传。

```bash
python3 scripts/toolkit.py presentation prepare --plan "$P" --out "$H" --save "$RUN/presentation_review.json" \
  --story "$RUN/story.json" --route "$RUN/browser_replay.json" \
  --audio "$RUN/audio.json" --source-audio "$RUN/source_audio.json"
```

按 [TEMPLATES.md](TEMPLATES.md) §3 填 `reviews.visual`、`reviews.route` 和 `reviews.audio` 中真实复核的字段。对每个已完成的 `K=visual|route|audio` 执行 `presentation "$K" --plan "$P" --out "$H" --record "$RUN/presentation_review.json" --save "$RUN/presentation.$K.json"`；在原 `evidence bind` 命令加 `--presentation-dir "$RUN"`。未完成项看 `presentation_pending`，报告看 `missing_required`。任何一项没过可保留草稿，只有输入、证据或结论确实改变才重跑检查。核对用户明确提到的元素实际在对局可见（如横屏 IQ 列表）；不能拿全屏图有变化代替确认目标元素。

**选用 `playable-qa`**：仅用户点名，组合衍生放在 `report` 完成、目标 HTML 固定之后。页面动态提示能推进就优先使用；已知不可用且固定局面有同哈希、同视口、判读过的触摸回放时，用 `record --path "$H" --replay "$RUN/browser_replay.json" --progress-step N`，`N` 为真正看到进展的零基截图步号。随机棋盘或严格依赖时序的操作不要盲转。同一 HTML 首录一次，整段未入局只允许对有明确修正的路径补录一次。`record` 返回帧路径、检查摘要和 `recording_sha256`，不要再 `show` 或读整份 `recording.json`。结果不计入交付档次数、不替代任何门、不触发自动修订。详见 [SKILL.md](../SKILL.md) §1。

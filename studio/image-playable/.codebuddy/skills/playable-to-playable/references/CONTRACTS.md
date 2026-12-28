# CONTRACTS：冻结内核、维度方案契约与门控组装（4.3.0）

> `derivation_spec` 是**证据链 / 复现 / 归因**，不是给主 Agent 设审批门槛。
> 维度选择、主观贴切度、复杂算法实现都相信主 Agent；工具只核事实与当前产物绑定。

## 1. 内核冻结 / 外围可变

### 冻结内核（`verify` / `contract` 硬检查）

| 项 | 检查方式 |
|---|---|
| 核心机制 | `frozen.core_mechanic.fragment` 在产物中存在且出现次数与原版一致（可选声明） |
| 胜负判定结构 | `frozen.win_lose.fragment` 逐字节存在且计数一致；只声明 `declared_unchanged: true` 而无片段时判为证据不足 |
| CTA 目标 | `frozen.cta.urls` + `package_names` 每个字符串在产物中存在且计数一致；**目标与时机分离** |
| 静音门 | `frozen.mute.fragment` 逐字节存在且计数一致，独立于 CTA 检查 |
| 额外片段 | `frozen.extra_fragments[]` 同上 |
| 语义见证（advisory） | `frozen.semantic = {kind:"semantic", description, evidence_ref}`，主 Agent 判断留痕并绑定证据文件；**不计入 `contract.ok`**，不替代任何字面片段 |

`contract` 是**独立命令**，只证明声明片段在产物中的出现次数与原版相同；不证明 CTA 真实跳转、JS 静音行为或玩法语义。主 Agent 须另做相关行为检查。
**语义见证只作展示**：`contract` 会在 `semantic_attestations` 里回显它、`report` 会展示它，但 CTA URL / 包名、静音门、胜负结构仍必须有字面片段并逐字节核对；不得因为写了 `semantic` 就省掉字面声明，也不得把 semantic 写成 passed 检查。
**frozen 须在 proposal 前定稿**：`frozen` 整体计入 `proposal_sha256`，确认后再改成 semantic 结构会触发 `proposal_drift`。确认前就把"哪些能字面给、哪些只能语义见证"想清楚。

### 外围可变（写进方案并留痕即可）

屏数；失败后重试还是继续；结束卡前多给一关；错误容忍次数 / 步数余量；换人物表情、图标、贴图；
CTA 出现时机；难度与手感参数；引导策略；动态 / 反馈强度与音频；文案与本地化；布局与投放变体。

**语言是例外**：可见文案语言（中文 / 英文 / 日文 / 繁中等）默认随内核冻结，必须与试玩前一致；只有用户输入明确要求语言转换时，才作为 `presentation` 的显式改造目标写入方案（`source_language` / `target_language` / `conversion_requested: true`），并要求全量转换与版式复核。

这些**都算可改**。旧口径把它们当成「与玩法/画风/胜负/链接冻结冲突」是误判：
改的是外围实例与编排，不是核心机制与 CTA 目标；「画风不变」指风格体系贴切，不是同一张贴图不许换实例。
唯一要求：分析完方案后**显式问用户是否同意**，确认后按维度各自改并留证。

## 2. `derivation_spec` schema

```json
{
  "spec_version": "4.0",
  "user_request": "用户原话",
  "confirmed": {
    "status": "approved",
    "by": "user",
    "evidence": "对话中用户回复：同意该方案",
    "timed_out": false,
    "auto_default": false,
    "proposal_sha256": "<由 proposal 命令生成；方案改动必须重跑>"
  },
  "source": {"path": "source/source_original.html"},
  "frozen": {
    "core_mechanic": {"fragment": "if (score >= 10) { win(); }"},
    "win_lose": {"fragment": "if (score >= 10) { win(); }"},
    "cta": {
      "urls": ["https://apps.apple.com/app/id123",
               "https://play.google.com/store/apps/details?id=com.demo"],
      "package_names": ["com.demo"]
    },
    "mute": {"fragment": "var AUDIO_MUTED = true;"},
    "extra_fragments": []
  },
  "dimensions": [
    {"id": "instances", "intent": "换开局题面", "method": "find_replace",
     "fingerprint_regex": "var SEED = \\d+;", "seed": 67890,
     "changes": [{"kind": "text", "find": "var SEED = 12345;",
                  "replace": "var SEED = 67890;", "expect": 1}]}
  ],
  "state_graph": {"nodes": [], "edges": [], "entry": "", "exits": [],
                  "cta_path": [], "paths": {}},
  "flow": {"stages": [], "budget_ms": 12000},
  "required_checks": ["instance_opening", "cta_target"],
  "outputs": [{"id": "v1", "file": "/workspace/outputs/playable-to-playable/derived.html",
               "dimension_values": {"seed": 67890}}]
}
```

### 2.1 `confirmed`（唯一确认点）

- `status` 必须 `approved`、`by` 必须 `user`/`operator`、`evidence` 必须是非空对话依据。
- `timed_out` 或 `auto_default` 为 true 一律拒绝：平台 `ask_user_question` 有硬上限（默认 60s），
  **有选项超时会自动选第一项**；显式传更大的 `timeout_s` 也不能突破该硬上限。超时自动默认**不是用户同意**；
  保留方案等待回复，不反复弹卡。
- 「一次确认」指同一完整衍生方案，不禁止缺 HTML/可玩 URL、目标不清或指令矛盾时先澄清。
  组合任务把后续平台/格式与 CTA 目标保留要求一并说明；已有同一方案的真实同意不再重问，
  衍生用户验收不成为进入已授权适配阶段的额外前置条件。
- 正常对话里用户明确同意**同一方案**即视为确认，不重复问。方案实质变化（改商店目标、改核心玩法、
  音色替换无法完成需换思路）才回到确认点。
- **方案必须可恢复**：先跑 `proposal --spec S --save RUN/pending_confirmation.json`，它把待确认方案、
  维度清单、确认文本、`proposal_sha256` 和超时策略落盘。超时后主 Agent 输出方案并结束回合；
  用户回复时从该文件恢复，不从记忆重建。
- `confirmed.proposal_sha256` 由 `proposal` 生成并在确认后填入。`plan` 若发现该字段与当前 spec 的方案指纹
  不一致，拒绝 `proposal_drift` 并回到确认点；未填时仅兼容旧用法，计划/报告记 `confirmation_binding: text_only`，不视作已验证绑定。
  指纹覆盖改造范围、`frozen`、`presentation_layer`、输出计划及原版源文件 SHA-256。不含 `confirmed`、`audio_survey`、生成结果登记及 `expected_fragments` 中冻结表的完全相同副本。素材 `file`、非重复预期和实际冻结项仍绑定；生成结果字节由 `plan` 的输入/产物哈希固定。清点回执必须匹配 `plan` 实际使用的源。匹配旧规则的已批准指纹可沿用，不重置交付次数。
- `plan` 输出的 `confirmation_prompt` 可直接复制去问用户。

### 2.2 `dimensions[].changes[]` 的证据类型

| kind | 必填 | 语义 | 重建/可逆性 |
|---|---|---|---|
| `text` | `find`, `replace`, `expect`（默认 1） | 精确文本片段；允许删除（空替换）；需要连续修改时声明 `after_change` | 前向精确重建 |
| `json_path` | `container_find`, `path`, `old`, `new`, 可选 `container_kind: base64` | 内嵌 JSON / base64 JSON 的指定路径 | 前向精确重建 |
| `asset` / `data_uri` | `index`, `file` 或 `replace_with`, 可选 `mime`；多文件批量用 `bulk{dir, mapping:[{file,index},...]}` | 仅针对 HTML 可见的第 N 个 `data:(image\|audio\|video)/...;base64,...`；不能直接定位压缩包内部成员。旧的 `pattern + target_uri_list` 只接受单文件，多文件字典排序被拒绝 | 前向精确重建 |
| `resource_hash` | `record{before, after, member}` | 外部资源 / 压缩包成员对比，纯证据登记 | 不改产物 |
| `algorithm` / `generated` / `manual` | `content` 或 `result_file`, `note`, 可选 `expected_fragments[]` | 主 Agent 算法/生成/手工得到完整产物 | 否（opaque） |

### 2.3 计划硬约束（`plan` 校验）

1. 缺 `confirmed` / 缺冻结内核 / 无维度 / 维度缺 `id` 或 `intent` → 拒绝。
2. 重复定位键默认拒绝；显式 `after_change` 引用上一同位置修改时按顺序执行。重复 `id` 或引用尚未执行的修改一律拒绝。
3. `text.replace` 可为空串，支持删除；逆向恢复尚未提供，不把重复片段的全局逆替换当证明。
4. **opaque 与精确片段修改不能混用**，且最多一个 opaque：算法整体登记一次，工具以登记的完整结果文件/内容做逐字节对照，`expected_fragments` 仅作辅助；独立审美/玩法判断仍须主 Agent 提供证据。
5. `asset.file` / `result_file` 必须存在（相对 spec 所在目录解析）。
6. **冻结片段不可被声明改动抹掉**：`text.find` 含 CTA 目标 / 静音门 / 胜负结构片段而 `replace` 不含 →
   `frozen_fragment_overwritten` 拒绝。合法改 CTA **时机**时，目标字符串必须保留在 `replace` 里。
7. **opaque 直接核对产物**：不要求在 `expected_fragments` 重抄 `frozen`。`proposal` 核对母本的字面见证，`plan` 用 `contract` 规则核对重建产物；冻结片段丢失或出现次数改变报 `opaque_frozen_contract_failed`。这只证明字面保持，不能代替行为证据。包名与额外冻结片段仍绑定方案；仅 `expected_fragments` 里的完全相同副本从新指纹排除，其他声明仍绑定。
8. 声明了 `confirmed.proposal_sha256` 但不匹配当前方案 → `proposal_drift` 拒绝，回到唯一确认点。

## 3. 门控组装（按维度，不按固定路线）

```
必做（所有产物）：proposal（确认前）→ 用户确认 → plan → apply → static-gates（独立保存 replay / verify / contract / guard）→ 按已声明范围复核 → evidence bind/check → report。需要行为轨迹时，先用交付档浏览器取得轨迹再绑定；明确要求 `playable-qa` 的独立质检不能替代任何门。
按维度叠加：assets.check / instances.validate+solvability+diversity / parameters.check /
            flow.graph+paths+pacing / guide.check / presentation.check+variants / browser.*
```

- 每维的门控是**该维声明了什么就验什么**；没声明该维就不跑对应 checker，不因「八维没凑齐」而失败。
- 主观项（画风贴切度、手感、引导是否有效）由主 Agent 判断并写入证据说明；工具不设置信度否决门，也不自动判通过。
- **用户验收永远独立**：`report` 里 `user_accepted` 恒为 `NOT VERIFIED`，`evidence check` 拒绝自声明的 `user_accepted: true`。
- CTA 与静音必须**独立检查**：`contract` 单独跑，不因为 `verify` 通过就省略。
- 门结论由证据写回，禁止外部配置回填 `pass` / `ready`。

## 4. 证据可信度

- **可追溯 ≠ 逆向逐字节恢复**：文本片段、JSON 路径、资源哈希登记、完整算法结果都可精确前向重建；逆向恢复未执行，不把重复片段的全局逆替换当证明。压缩包内部成员差异须另写专用检查，不由 `resource_hash` 自动证明。
  `replay` 对所有计划采用精确前向全文重建；`reverse_byte_exact: null` 代表独立逆向未执行，不是通过。
- **回放证明「实际产物与计划一致」，不证明语义正确**：所有 `replay` / `verify` 结果都带 `semantic_proof: false`，
  通关、手感、CTA 实际跳转、静音真实行为需行为侧证据与用户验收。
- **缺计划不是绕开的证明**：`report` 对不存在的 `--plan` 路径只确认该路径无法验收，返回 `draft`、`ok:false`、`plan_not_found_at_path`、`toolkit_bypassed:null`；不能据此断言没有其他 plan/receipt，也不能把未知检查说成 `not_performed`。找到真实 plan 后再检查；若本次改造由专用脚本生成，可在确认前登记整体结果路径，产出后用 opaque 全文绑定，配合独立的包成员、玩法、视觉检查。
- **绑定当前产物**：`evidence bind` 记录 `artifact_sha256` / `plan_sha256` / `spec_sha256`、素材哈希、
  checks 证据文件哈希、outputs 矩阵、轨迹哈希、环境与工具版本；`evidence check` 对不上即 `stale` 拒绝，
  同时拒绝过期报告（`stale_report`）与空检查清单（`empty_checklist`）。
- **可复现分层**：① 题面与随机过程按 seed 可复现；② 已保存素材与参数可重建相同产物；
  ③ 完整重新调用生成模型**不默认承诺逐字节一致**。报告要写清属于哪一层。

## 4.1 与格式 / 平台适配交接

- 三路选择以用户意图为准：仅衍生留在本 skill；仅格式/打包/平台适配交给 `playable-delivery`；两者都有时由主 Agent 先本 skill、后 `playable-delivery`。标签或入口名不增加用户未要求的工作。
- 「自包含」约束实现依赖，不阻止可选编排；不新增固定维度路线，不用第三个 skill 路由。
- 上游报告为 `draft`、门失败、证据缺失/过期时先修上游。必选门通过、证据绑定当前衍生 HTML 后才交接；`user_accepted` 仍独立，不为开始适配重复询问验收。
- 保存原始来源与哈希、衍生 HTML 路径/哈希、spec/plan/证据/报告路径与哈希、三态原值、CTA URL/包名/双端映射及 `internal_research_only`；由主 Agent 写在 delivery 工作目录，不扩充本 schema、不修改旧报告。
- **CTA 契约分阶段**：URL、包名、目标片段及触发时机保持冻结。浏览器路径必须在当前页外跳（`window.open(url, "_self")` / 当前页 `location` / 同页链接），母本若开新页，只修目标窗口并登记该变更。下游可按平台选 SDK，目标语义不变。`mraid.open(url)` 等有参目标需保留 URL/双端映射；Meta/Google 等无参回调须另核渠道目的地配置与容器点击行为，字符串相同或 `--store-url` 不能证明目的地。未知映射记未验证，不随意选其中一端。
- 适配后字节变化，须对每个最终 HTML/ZIP/snippet 重跑下游 audit、回放与报告，不能沿用衍生证据冒充包验证。`internal_research_only` 继承到包与交付说明，技术通过、换授权素材或登记资产均不解除用途限制。

## 5. 明确不做

- 不为维度衍生设固定改造路线或二选一分类；不影响按用户意图选择衍生/适配/组合三路。
- 不设置维度能力探测 / 置信度门槛来否决主 Agent 的维度选择。
- 不强制八个维度、固定维度加工顺序、单一字段归属、所有改动都 `find/replace`；不省略 §3 的必选证据门。
- 不让 AI 自判玩法完成、风格贴切度或用户验收；不把 `SELFTEST PASS` 当成真实浏览器验收。
- 不改 CTA 目标，不把超时自动默认当用户同意，不把「没做」写成 `not_applicable/pass`。

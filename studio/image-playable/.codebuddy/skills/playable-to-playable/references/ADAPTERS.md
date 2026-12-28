# ADAPTERS：容器、落点与资源适配（4.3.0）

> 脚本是常驻真实文件，**不运行时解包**；
> 也**不再内置 ZIP / gzip / Brotli 解包器**。解包这类容器由主 Agent 用平台工具或自写算法完成，
> 结果按 `resource_hash` / opaque 登记，工具负责核对与绑定，不虚构能力。

## 1. 落点清单（解析阶段）

| 容器 / 落点 | 怎么定位 | 工具支持 |
|---|---|---|
| 单文件 HTML 文本字面量 | 定位 / grep 到片段后局部读，不整读 2MB 级 HTML | `text`（`find`/`replace`/`expect`） |
| 内嵌 JSON | `container_find` 精确匹配一段 JSON，按 `path` 改 `old`→`new` | `json_path` |
| base64 包装的配置 | 同上，加 `container_kind: base64`，工具解码→改→重编码 | `json_path` |
| `data:image/...;base64,...` | `assets probe` 按出现序号编号 | `asset` / `data_uri` |
| `data:audio/...;base64,...` | 同上（正则覆盖 image/audio/video） | `asset`（外部音频素材注入） |
| ZIP / gzip / Brotli / ArrayBuffer 内成员 | 主 Agent 解包，记录成员名与前后哈希 | `resource_hash`（登记型）+ opaque 结果 |
| canvas / WebGL 绘制素材 | 行为侧 `browser replay/anim` + 红标配准，不靠文本猜 | 轨迹 + `assets register` 代理指标 |
| 运行时状态 / 屏幕 | `flow collect` 代码侧候选 + `browser replay` 轨迹 | `flow graph` / `flow paths` |

`assets probe` 的正则只覆盖 `data:(image|audio|video)/<mime>;base64,<b64>`；
SVG 的 url-encoded data URI、`url(...)`、外链资源**不会**被自动编号，需主 Agent 单独处理并在证据里注明覆盖范围。

## 2. 五类证据类型

| 类型 | 落地 | 可信度边界 |
|---|---|---|
| 文本片段 | `text`；`apply` 核 `expect`，`replay` 精确前向重建 | 只能说明片段变了，不说明语义 |
| JSON 路径 | `json_path`；重新序列化后替换 container | 容器必须唯一；格式变化属于声明改动 |
| 资源哈希 | `asset`；产物内嵌字节 sha256 == 登记文件 sha256 | 能证明「新素材确实进了产物」，不证明版权/审美 |
| 批量 data URI | `asset` / `data_uri` + `bulk{dir, mapping:[{file,index},...]}`；`plan` 期展开为逐 URI 标准 change | 文件名→目标索引显式一对一，不按字典排序猜测；逐条进 `input_files` 哈希与证据绑定；不适用于 Brotli/ZIP/JSON 内部纹理成员 |
| 压缩包成员对比 | `resource_hash`；`record{before,after,member}` 登记 | 工具不自己解包，只核对成员哈希记录完整 |
| 算法 / 生成记录 | `algorithm` / `generated` / `manual`；`content` 或 `result_file` + `note` | 产物可由登记结果精确前向重建；不承诺逆向逐字节恢复 |

`assets check` 检查最终产物与完整计划重建一致、最终登记素材的嵌入字节和可解码性；原素材复用本身不判失败，且中间素材可以被后续合法修改覆盖。
`verify` 精确重建整份 HTML 并逐字节比较（`undeclared_diff`）；未声明 data URI 改动也拒绝。

### 2.1 压缩资源包的增量构建（不降画质）

处理 Cocos/Brotli 等内嵌包时，**只做一次定向解包和成员用途映射**；列出所有实际被场景引用的成员及其尺寸、sprite-frame/UV、人物卡与前后状态。先用少量关键成员出局部预览，确认配准与独立角色差异，再让本次专用脚本构建全包。资源包内部成员不能用 data URI 的序号冒充映射。

专用 Node 构建脚本可引用同目录 `scripts/pack_cache.mjs` 的 `createBuildCache`。例如在会话工作区的 `work/playable-to-playable/build.mjs` 内：

```js
import { createBuildCache } from '/absolute/path/to/this-skill/scripts/pack_cache.mjs'; // 换成实际 skill 安装目录（只读）
const cache = createBuildCache({ dir: 'work/playable-to-playable/cache', revisionFile: 'work/playable-to-playable/build.mjs' });
const encoded = await cache.get('sprite-27', {
  inputs: ['work/playable-to-playable/derived/asset_27.webp', 'work/playable-to-playable/derived/new_character.png'],
  params: { width: 1920, height: 1920, format: 'webp', lossless: true, alpha: 'original' },
  build: encodeSprite27,
});
```

示例中的 `encodeSprite27` 是本次专用脚本中实际生成该成员的函数，必须返回有内容的 Buffer。`revisionFile` 必须是实际构建脚本；每个 `inputs` 必须包含所有决定该成员结果的原图/新图/参数/上游产物文件（参数更改会自动失效缓存；上游更改后也要落盘并列入 inputs），`params` 包括尺寸、alpha、编码设置及外部依赖版本。`createBuildCache({ build_timeout_ms: 90000 })` 或在任务内传 `build_timeout_ms`；默认 150000ms 给整包平台 180s 留余量；超时不写缓存，所有并发等待者收到同一 `build_timeout` 错误，由主 Agent 按 [SETUP.md](SETUP.md) §3.1 手工兜底。元数据与最终字节在同一个文件中原子发布；命中缓存会校验保存字节的 SHA-256，返回**与首次编码完全相同的 Buffer**；相同签名的并发调用共享一次构建，不同输入/脚本/参数重算。缓存只能存放在本次 `work/playable-to-playable/`，不写 skill 目录；无需自动清理或覆盖原图。最后只重组一次包并更新引用与校验，依然要核成员哈希、素材配准、玩法、CTA 与当前 HTML 的浏览器证据。`cache.totals` 的命中率和 `build_ms` 与各阶段耗时一起写入构建记录；外层 `ok` 或脚本空输出不代表构建成功。

## 3. opaque 路径（算法 / 生成 / 手工整体改造）

只对能独立编码、输入完整可哈希的成员使用增量缓存。整体压缩且无法独立编码的包保留获选素材，按现有参数定稿重组一次；不要把整包步骤伪装成逐成员缓存，也不要降画质来换耗时。

适用于「题面由算法生成」「整体重排状态机」「主 Agent 直接写出整份新 HTML」等场景：

```json
{"kind": "algorithm", "content": "<完整产物文本>",
 "note": "主 Agent 用 XX 算法生成；维度：题面实例 + 流程节奏；生成参数与随机种子见 spec",
 "expected_fragments": ["var SEED = 99999;", "https://apps.apple.com/app/id123"]}
```

- 一个 plan 最多一个 opaque，且**不能与其他字节修改 change 混用**（否则证据归属不清）；维度仍可在 `dimensions` 里逐个声明，思路写在 `note`。对 Cocos/Brotli 等内嵌纹理，先一次定向提取真实成员清单和映射，由本次专用脚本修改；在 spec 中声明该脚本将产生的完整结果文件路径，确认后生成，`plan` 读取并锁定结果文件哈希；另记录成员级哈希/尺寸、实际热区、视觉和玩法证据。
- `apply` 把登记内容原子写成产物；`replay` 只做正向重建一致性，`reverse_byte_exact: null` 并把该 change 列入 `non_reversible`。
- `verify` 对 opaque 也完整前向重建并逐字节核对（`diff_scope: exact_forward_rebuild_whole_file`）；冻结片段另独立检查。
- 这是对证据可信度的处理，**不是限制主 Agent 怎么实现**：复杂算法、特殊游戏解析、简单维度直接改都允许。
- **opaque / resource_hash 不自动算通过**：资产差异（`resource_hash`）与行为测试（流程 / CTA / 音频）必须作为**文件型 check 项**写进 `checks.json` 并绑定进 `evidence`，状态由实际结果决定；工具不会因"登记了差异"就把 verify/report 判绿。`assets.check` 会为 `resource_hash` 输出独立证据行（member/before/after），`checked:0` 不再算完成。
- 若 manifest 写的是语义描述而非字面片段，用 `frozen.semantic` 见证（见 CONTRACTS.md），但 CTA / 静音 / 胜负仍必须字面声明；语义见证不会换取 `contract.ok`。

## 4. 冲突检测、原子写与哈希

- `plan` 按定位键查重：`text.find`、`asset.index`、`json_path(container_find, path)`、`resource_hash.member`、opaque 唯一性。
  未声明依赖的重复修改 `conflicting_change` 拒绝；显式 `after_change` 指向前一次时允许按序联动。
- `apply` 从 `source` 重新按计划构建，`source_sha256` 与计划不一致即 `source_changed_since_plan` 拒绝。
- 写文件用同目录临时文件 + `os.replace` 原子发布；`plan.json` / `apply_receipt.json` / `evidence.json` / `report.json` 同理。
- `evidence` 绑定 `artifact_sha256` / `plan_sha256` / `spec_sha256`、素材哈希、outputs 矩阵哈希、轨迹哈希、环境（Python / Node / Pillow / skill 版本）。
- `hash` 命令可单独核对任意文件。

## 5. 素材等比适配与风格边界

- `assets rebuild --mode contain|cover|registered` 只允许等比缩放，输出 `scale_x == scale_y`；
  非等比 `stretch` 不提供。`--protect` **只记录**保护区坐标（`protect_box_recorded_only: true`），
  不自动判定主体是否被裁切，需主 Agent 视觉复核。
- 原图集 alpha 边界套用到新图；provider 只出 1024² 而原图集 4096² 时，等比适配 ≠ 拉伸主体，
  在证据里记录 fit mode、实际宽高、原 alpha 套用方式。
- `registered` 是**意图登记**，本工具不实现逐 sprite 配准：无论是否传 `--anchors`，实际都按 `contain`
  等比适配。结果显式写 `requested_fit_mode: registered`、`fit_mode: contain`、
  `anchors_applied: false`、`degraded: true`，绝不把等比适配说成「已配准」。
  真正需要配准时由主 Agent 产出结果，再用 `asset` 回写并登记证据。
- `style_proxy`（主色、平均亮度）只是代理指标；**画风贴切度由主 Agent 判断**，不用颜色直方图距离当审美结论。

## 6. 路径与平台约定

- spec / plan 里的相对路径相对**该文件所在目录**解析；交付时一律用工具返回的**绝对/规范路径**，不硬拼 `/workspace` 实体路径。
- 运行产物放 skill 同级 `work/playable-to-playable/`，不进包；`--run-dir` 决定中间 JSON / `GATE_REPORT.md` 的落点。
- `run_skill_script` 的 `cwd` 在 session workspace 内；`args` 是字符串列表、不经过 shell。
- 只读下载、单文件限额、URL 去重；凭证只从环境变量读，不写死在脚本或文档。
- **IP / 权利硬规则**：产物用途锁定 `internal_research_only`，不投放、不二次分发原素材、不把原版截图/音频原样搬运做投放；截图/录屏只作定位与验收证据。衍生只换**同画风的实例**，不构成对原作权利 / 商标的证明；不得以「换皮」规避来源标注，也不把 `source_binding` 或 `assets register` 的代理指标当作权利或审美背书。完整三条规则见 [SKILL.md](../SKILL.md) §1.1。

## 7. 外部静态 PNG 素材包（assets from-bundle）

`assets from-bundle` 把任意带 `manifest.json` 的静态 PNG 包登记成当前 schema 的 `asset` changes，只做路径与来源绑定，不改三态/阈值/CTA/权利策略。它是本 skill 自包含的通用适配器，**不依赖、也不调用任何其他 skill**；素材来源可以是平台 `image_generate`、主 Agent 代码/数学绘制或已有本地 PNG。

```text
assets from-bundle --manifest M.json --bundle DIR --source 原试玩.html \
                   --mapping key=index,... [--review review.json] [--save handoff.json]
```

- `--source` 必填：`asset.index` 是 `DATA_URI_RE` 在原 HTML 中的出现序号，工具用同一正则重编号，拒绝越界、重复映射与 media 不兼容（如把图片塞进 `data:audio`）。
- `--mapping` 显式 `key=index`：key 必须是 manifest 里实际存在的 key（含 `key__state` 展开形式），不按文件名/字典序自动配对。
- `type: model` 拦截：被映射的 GLB 直接失败（`model_assets_excluded`）；未映射的 3D 资产写入 `excluded`（`model_not_mapped_or_delivered`），不阻断 2D。
  **3D 理由修正**：不是「单文件 HTML 没有 glTF loader」——内联 3D 引擎与 `data:` 中的 GLB 都做得到，旧说法是错的。真实原因是本通道只按原 HTML 中 `DATA_URI_RE` 的出现序号替换**静态图片**：3D 模型没有对应的替换语义、UV / 材质 / 动画校验与画面取证路径，塞进 `data:image/png` 槽会被 media 兼容检查拒绝或破坏产物。这是**能力与证据边界**，不是对 3D 承载能力的否定；确需 3D 改造时按 opaque / 算法生成路径另行取证，不得借本通道冒充已验证。
- 每个 PNG 校验真实存在、`file` 解析后不越出 bundle；**仅当 manifest 声明了 `sha256`** 才与该值比对，未声明则跳过（不是"每个 PNG 都强制校验 sha256"）。
- 输出 `changes`（可直接粘进 `derivation_spec` 的 assets 维度）+ `source_binding`（manifest/source/review 哈希、generator、plan_digest、逐 key sha256/source）+ `needs_review`。
- `--review` 只有 `decision=approved` 且 `bundle_digest` 与 manifest 相等、reviewer ∈ {human,vlm} 才算已审；否则 `needs_review=true`。
- **资产生命周期**：映射的 PNG 会从上游 bundle 复制到本 skill 的稳定工作目录 `work/playable-to-playable/from_bundle/<plan_digest>/`，`changes[].file` 指向该副本（并记录 `bundle_path` / `staged_path` / sha256）。plan/apply/verify 锁的是副本，bundle 被清理不影响已生成的 plan。
- **needs_review 闸门**：`needs_review=true` 时 handoff 写 `requires_human_review: true`。把它作为 evidence 挂到某条 `passed` check 上时，`evidence.check` 会把该 check 判为 `needs_human_review`（evidence 级校验，不改三态阈值），从而让 `report` 落回 `draft` / `checks_passed=false`，无法静默通过。缺 review 不让 `from-bundle` 本身失败，但正式发布必须补 review 或由主 Agent 明确记 needs_human。
- `handoff.json` 用 `--save` 落盘后，作为**普通 check 的 file evidence** 传进 `evidence bind`（无 `artifact_sha256` 字段，不触发 stale）；不修改 evidence 结构本身。
- 来源绑定只证明「用了哪批素材」，不证明视觉/权利/玩法；画风贴切度仍由主 Agent 判断，仍需 `browser replay` 绑当前产物哈希。

## 8. 本包明确不内置的能力

| 能力 | 由谁做 |
|---|---|
| 生成图片 | 平台 `image_generate`、本地静态 PNG 包（见 §7）或主 Agent 代码 / 数学绘制 |
| 生成视频 / 动画 | 不支持：本 skill 只处理静态图片与单帧输入；动态与反馈归「难度与手感」维度 |
| 生成音频 | 外部素材注入 / 参数档 / 简单合成；`image_generate` 不管音频 |
| ZIP / gzip / Brotli 解包 | 主 Agent 用平台工具或自写算法，结果按 `resource_hash` / opaque 登记 |
| 真实浏览器渲染 | 可选层 `browser.mjs`（Node + Playwright） |
| 全自动状态机逆向 | 代码侧候选 + 行为侧轨迹 + 主 Agent 局部状态图声明 |
| 玩法完成 / 风格贴切 / 用户验收 | 用户与主 Agent 判断，工具不自判 |

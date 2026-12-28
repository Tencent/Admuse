# SETUP：环境、平台约束与能力路径（4.3.10）

## 1. Python 层

- 运行时：Python **3.10+**（`from __future__ import annotations`、内置泛型标注）。
- 依赖：标准库 + `pillow>=10`（`requirements.txt`）。Pillow 只用于 `assets probe/register/rebuild` 的尺寸、alpha 与等比适配；
  缺 Pillow 时这些字段标 `not_available` 或 `dependency_missing`，**不影响** `core` 的 plan/apply/replay/verify/evidence/report。
- 平台 `run_skill_script` 发现 `requirements.txt` 会自动创建/复用 per-skill venv（`var/venvs/<slug>-<hash12>/`），
  同名包以 skill 声明版本为准；`requirements.txt` 内容变化会触发新 venv。
  **`requirements.txt` 不能升级 Python 解释器版本**：系统 python 若低于 3.10，需要平台/运维先换解释器，
  `pip install` 装不进会话解释器。`doctor` 会给出 `python_ok=false` 与下一步说明，且**只报告不安装**。
- Python 命令由 `toolkit.py` 用 `sys.executable` 在隔离子进程里启动（venv python 会自动继承），
  不污染 `sys.path` / `sys.modules`，也不会让 `SystemExit` 泄漏。

## 2. Node 层（可选，不是 Python venv 的一部分）

- `browser.mjs` 需要 **Node + Playwright**，这与 `requirements.txt` 的 Python venv 是两套环境：**Python venv 不会带上 Playwright**。
- `toolkit.py` 按解释器类型分发：Python 模块用当前解释器启动，`.mjs` 用找到的 Node 启动。
- 缺 Node → 结构化返回 `interpreter_unavailable`；有 Node 但缺 Playwright → `browser` 返回 `dependency_missing`，
  两种情况都**不冒充浏览器验证通过**，Python 侧命令仍可全用。
- 无 Docker 也能用平台原生 Playwright；有 Docker 的环境可自行用镜像渲染，但本版本不自带 `shot_run.sh`，
  统一走 `browser screenshot|replay|anim|cta|audio|probe|qa|story`。这些命令使用 **405×720 CSS、DPR 2、移动端触摸**，与 `playable-qa` 的录屏表面一致。`probe` 列出 DOM 元素的 `id`/`class`/`text` 与视口 CSS `x,y`，并给出 `canvases[]`、`device_pixel_ratio` 和 Cocos 的 `engine.graphics` / `tween` / `camera_main`。画布玩法没有 DOM 格子，坐标用这份 CSS 视口，不沿用世界坐标。`--html` 等同 `--file`，`--save` 等同 `--out`；两者同时给出且不一致时拒绝。未知 `--flag` 会在 stderr 打 `@@WARN ignored_unknown_flags`，不要以为参数已生效（如 `--ua` 不被支持）。`doctor` 会创建浏览器临时目录并解析 `playwright-core`；自定义脚本加载这个模块，不查找单独的 `playwright` 包。
- `browser` 每个命令有硬超时（默认 90s，`--timeout` 必须 10–150s）；仅拦截页面加载后的主帧外部导航，同时单列外部资源请求；默认保留浏览器 autoplay 策略，最后一行输出单行 JSON。
  `--help` 的 `common_flags` 列出各子命令共用参数：`--timeout`、`--settle-ms`（通用 run 路径 0–30000，`story` 上限 10000；`qa` 用 `--idle-ms` 3000–30000，默认 15000）。
  **三层超时必须对齐**：`browser.mjs` 内部上限 150s，`close()` 最多再给 3s；`toolkit.py` 对 `browser` 的 subprocess 超时是 180s；平台 `run_skill_script` 的 `timeout` 用 200s。
  否则外层先杀进程而内部计时还没到。任何失败 JSON 自动带 `timeout_s`、`elapsed_ms`、`manual_fallback_required`、`fallback`。要更长等待必须同时调三层，不能只调 `--timeout`。
- **`qa` / `story` 观测层**：先 `qa --profile baseline` 取得原版结果，再传 `--baseline + --source ORIG` 给 `qa --profile delivery`；同一事件清单和容器，交付档须带当前 `--plan` 和已通过的 `--guard`。`story` 出原版|衍生同帧并排图。详见 [QA.md](QA.md) §3.1。无 profile 的单项命令保留用于诊断，不是交付档。
- Playwright 解析顺序：ESM 裸导入 → CommonJS `createRequire` 回退（`NODE_PATH` 指向全局或侧装的 `playwright` / `playwright-core`）；Node 本身取 `ADCREATIVEBUDDY_NODE_BIN` 或 `PATH`。全都没有时返回 `dependency_missing`，不冒充通过。

### 本机验证状态（如实标注）

本机实测（4.2.0 交付前）：Python 3 可用；本地安装 Node 20 + Playwright 并下载 Chromium 后，`selftest.py` 的 `browser qa`（基线 / 干净衍生 / 四类回归）、`browser story`（3 帧并排）、`browser cta`（mraid 容器桩）**全部实跑通过**，输出 `node_layer: browser runtime exercised (qa/story/cta container)` 与 `SELFTEST PASS`。
仍**不覆盖**：真机通关与目标完成、CTA 真实跳转（设计上被拦截）、真实广告网络 SDK（容器桩只是替身）、音色生成、画风审美贴切度、用户验收；这些只能到平台 / 真机验。若目标机器没有 Node / Playwright，以上几项记 `not_performed`，不得据合成自测声称浏览器已验。

## 3. 平台脚本契约

`SKILL.md` frontmatter 声明：

```yaml
entry-scripts: [toolkit.py]   # 只有薄入口可被 run_skill_script 执行
media: image
media-scripts: []             # 脚本不重复弹确认卡；生图确认交给 image_generate 工具级确认卡
```

- `run_skill_script` 只接受 `skill` / `script` / `args` / `timeout` / `cwd`；
  **没有 `env` / `command` 字段**，脚本不依赖注入环境变量。
- `args` 是字符串列表、不经过 shell；`cwd` 在 session workspace 内。
- 最后一行输出**单行 JSON**（`toolkit.py` 的 `--list`、错误信息、各子命令都遵守）；进度用 `@@EVENT` 行。
- 测试脚本 `selftest*.py` 被 loader / `Skill` 工具 / `/api/skills` / `run_skill_script` 统一排除；
  `toolkit.py selftest.py` 还会显式返回 `test_entries_are_not_production_commands`。
- 历史脚本名别名已删除，生产调用一律用注册表命令名与当前 schema。

### 3.1 所有调用入口的 timeout 与失败兜底（强制）

`manual_fallback_required` 表示本次工具调用失败后，主 Agent 必须自行完成对应确定性步骤或明确记为失败；**不能把工具超时/信号退出写成通过**。统一失败处理：定位根因 → 只修一个输入 → 最多重试一次 → 仍失败则主 Agent 手动完成可确定部分，证据类结果记 `failed` / `not_performed`，不替代用户验收。

| 调用入口 | 必须设置的 timeout | 失败识别 | 主 Agent 兜底 |
|---|---|---|---|
| `run_skill_script` / `toolkit.py` | 平台 `timeout` 取 `--list` 中 `timeout_s` + 20s：通常 80s 或 110s；`hash` 50s，`browser` 200s，`static-gates` 300s（内部 280s，平台上限 300s）。合并命令共享一次重建，超时后可按单门定位，不当作已执行 | 最后一行 JSON `ok:false`、`command_timeout` / `signal_exit` 等、`manual_fallback_required:true`、非零退出或无退出码均不能当成功 | 读错误阶段并修正具体输入；真实证据未生成记 `not_performed` |
| 直接 `python3 scripts/*.py` / `node scripts/*.mjs` | 生产环境禁止；文档中的 `python3 scripts/toolkit.py ...` 是本地等价写法，平台必须改为 `run_skill_script(... timeout=<下表的平台值>)`；仅 `--help` / selftest 可本地直跑，Bash 包一层 30s（help）或 120s（selftest） | 非零退出、无最后一行 JSON、`SIGTERM` | 改回 `toolkit.py` / `run_skill_script` 入口；不把直跑结果当生产证据 |
| `ask_user_question` | 只在确实执行 ≤60s 超时的宿主用，每轮最多一张；AGS 忽略 `timeout_s`，用对话确认 | 平台显示超时/自动默认，或无有界提问能力 | 把 pending proposal 发到对话并结束本轮等待真实回复，不能代答 |
| `image_generate` | 平台若暴露 timeout 设 120000ms；否则以 120s 为观察阈值；一次只提交当前必需素材成员 | `fallback_used:true`、`image_valid:false`、队列持续增长、超过阈值未完成 | 主 Agent 用数学绘图/局部重绘/已授权素材补齐；若达不到“明显换新”必须报告未达标，不能靠换色冒充 |
| `vision_analyze` | 每批 ≤3 图、观察阈值 120s；失败不自动重发整批 | `image_valid:false` 或超时 | 拆成单图/缩略图由主 Agent 人工核对；仍失败记 `not_performed` |
| `download_url` | AGS 当前 HTTP 读超时 60s，不是端到端截止；宿主支持总时限时，曲库单地址设 20s | 超时、空文件、大小异常 | 音频不重试同一 URL；源 HTML 可换本地副本等已授权来源，不得把失败下载当源 HTML |
| 自定义 Bash/Node 打包 | 平台工具 timeout：成员级/小样 90s，整包 180s；脚本内部记录 `started_at/end_at` 与真实 `exit_code/signal` | `SIGTERM`、无 exit code、空输出、哈希不匹配、外层 `ok:true` 但内层失败 | 先按成员哈希定位单个耗时点，只修一个输入；最多重试一次；仍失败由主 Agent 手工拆包/重组可确定部分并记该检查失败 |
| `pack_cache.mjs` 的 `build()` | 默认 150000ms，单任务可传 `build_timeout_ms`（1000–600000ms），建议成员级 90000ms；默认给整包平台 180s 留 30s 余量；并发同签名共享一次构建和同一个超时结果 | `error.code === 'build_timeout'`、`cache:'timeout'` 日志 | 主 Agent 用更小成员/更简单等价编码手工生成；超时结果不写缓存，不把部分输出当成功 |
| 会话级调用预算（`toolkit.py` ledger） | 单会话累计 `GLOBAL_BUDGET_MS=45min`、`MAX_TOTAL_CALLS=120`、`MAX_IDENTICAL_CALLS=2`；流水写 `work/playable-to-playable/call_ledger.jsonl`，汇总写 `work/playable-to-playable/build_timing.json` | 错误 `global_budget_exceeded` / `call_count_budget_exceeded` / `duplicate_call_blocked`；同签名第 3 次直接拦截 | 停止重复调用，主 Agent 以已落盘哈希定位单个昂贵阶段并手工完成；不换签名绕过预算 |
| 会话级构建预算（`pack_cache.mjs`） | `session_budget_ms=15min`、`max_attempts=12`；build 开始时原子占位，成功再累计耗时，写 `build_budget.json` | `error.code === 'build_budget_exceeded'`、`manual_fallback_required:true` | 停止整包重打包；主 Agent 定向诊断单个成员后最多修复一次，仍失败则手工生成并记录失败 |
| `browser.*` | 平台 `run_skill_script` timeout=200s；脚本内部 `--timeout` 默认 90000ms，上限 150000ms；`close()` 再给 3s 兜底 | `ok:false`、`error:hard_timeout/signal_exit`、`manual_fallback_required:true` | 主 Agent 缩小为单个可复现场景、检查产物哈希；仍失败记 `failed/not_performed`，不声称视觉/玩法验收 |
| 显式请求的 `playable-qa record` | 独立调用按其默认录制参数，平台建议 `timeout=160`，覆盖当前脚本内部 140s deadline 并留余量 | 以 `playable-qa` 的独立状态为准 | 只按其默认环境诊断和补录规则，不能用衍生证据代替 |
| COS 上传 / 下载回读（交付动作，非本包运行依赖） | 每步 120s；下载回读 SHA-256 必须与本地成品一致 | 超时、空响应、哈希不一致 | 主 Agent 从本地产物重新执行上传/回读一次；仍失败明确“未上传/未验证”，不能返回未验证链接。本包代码不调用 COS；由主 Agent 借平台能力完成，属交付动作 |
| `instances solvability` 的 solver 子进程 | 内层 75s，外层 `instances` 90s / 平台 110s（同 `timeout_s + 20s`）；留 15–35s 余量 | `error:solver_timeout/solver_failed`、真实 `elapsed_ms`、`manual_fallback_required:true` | 主 Agent 简化 solver 输入或手工完成可确定步骤；无独立解验证时 `proof:false`，不能当已证明可解 |
| `selftest.py` | 子进程默认 120s；浏览器实跑用例显式用 170s（低于 toolkit 对 `browser` 的 180s）；Node 缓存用例 30s | 非零退出、超时、失败项 | 本地修复后重跑；selftest 不是生产入口，不能替代真实浏览器/用户验收 |

所有超时与失败必须在 `work/playable-to-playable/build_timing.json` 或对应检查 JSON 中记录：工具、调用时间、timeout、实际耗时、退出码/信号、输入/输出哈希、错误类型。重试只能发生在**修正具体输入之后**。

用户明确要求的独立录屏从主 Agent 执行 `run_skill_script(skill="playable-qa", script="toolkit.py", args=["record", "--path", "<已确定的 HTML 或 ZIP>"], timeout=160)`。本地等价命令是 `python3 <playable-qa 目录>/scripts/toolkit.py record --path <HTML 或 ZIP>`。输出交给 `playable-qa` 自己的默认目录；该 skill 缺失或当前会话不可用就说明未执行，不以内部 `browser qa` 冒充。

#### 防止“64 分钟长跑”重现的三层硬闸（代码级，不依赖自觉）

历史上 64 分钟来自同一昂贵调用被反复重跑（整包 `build` 十几次、`qa/fullqa` 与 `solvability` 多次失败重试）。现在三层拦截止到代码里，光靠“文档写最多重试一次”不够：

1. **单次上限**：每个 `toolkit.py` 命令有 `timeout_s`，平台 `timeout` 取该值 +20s；超时进程组被杀并按失败处理，外层 `ok:true` 也不能翻案。
2. **调用预算**：`toolkit.py` 每次调用先读 `work/playable-to-playable/call_ledger.jsonl`，累计耗时 >45min、调用数 >120、或同一输入签名第 3 次，直接返回 `*_budget_exceeded` / `duplicate_call_blocked`，不再真正执行。
3. **构建预算**：`pack_cache.mjs` 同签名构建并发共享、失败签名永久短路（`cached_build_failure`），且会话内整包构建累计 >15min 或 >12 次即返回 `build_budget_exceeded`。

三层任一触发都要求主 Agent 用已落盘哈希定点诊断、最多修一次输入；仍失败则主 Agent 手工完成确定性部分并如实记为失败/未执行，绝不靠重复整包调用“碰运气”。

调用示例：

```text
run_skill_script(skill="playable-to-playable", script="toolkit.py",
                 args=["plan", "--spec", "<spec.json>", "--source", "<source.html>"],
                 timeout=80)
```

## 4. 三条补强能力的实际路径

| 能力 | 路径 | 明确不做的事 |
|---|---|---|
| 状态机 | `flow collect` 只抽候选；`browser replay` 记录输入与实际观测，`flow paths` 仅使用 `observed_playable_state`（没有状态探针则失败） | 输入标签、截图变化不能充当状态迁移证明 |
| 音频音色 | 宿主 `download_url` 取 OpenGameArt / 可核验 FreePD.cn / 可署名 Incompetech，`assets audio-import` 编成 MP3；缺曲才 `audio-render` | 脚本自己不下载；不把曲库 URL 写进 HTML；`fulfilled: null`，播放另验 |
| 画风贴切度 | 主 Agent 视觉判断 + `assets register` 的 `style_proxy`（主色/亮度）代理指标 | 不用颜色直方图距离当审美结论，不强制多候选，用户验收另列 |

## 5. 生图（平台原生 `image_generate`）

本 skill 不自带生图脚本、不读生图凭证。

- 文生图：`image_generate(prompt=..., size=WxH)`；图生图加 `input_images=[原图]`。
- 判据只看三个正交事实：**`image_valid`**（有可写盘的像素字节，只有它为 true 才算成功图）、
  `reference_applied`（参考图是否真被采用）、`fallback_used`（是否降级）；`ok` / `mode` 仅作日志。
  记录 `actual_width` / `actual_height`（下载解码后的真实尺寸）。
- `image_valid=false` 或 `fallback_used=true` 不得当成功图继续 `rebuild`：记生图失败，换 prompt 或经用户批准的替代方案（数学绘制 / 局部 RGB 重绘）。
- provider 常只稳定支持 1024²：先生成，再 `assets rebuild` **等比**适配到原图集尺寸并套原 alpha；
  记录 fit mode、实际宽高、原 alpha 套用方式。非等比 `stretch` 不提供。

## 6. 自测与迁移

```bash
python3 scripts/toolkit.py --list       # 18 命令注册表（单行 JSON）
python3 scripts/toolkit.py doctor       # 环境预检，只报告不安装
python3 scripts/selftest.py             # 合成样本自测：SELFTEST PASS (N checks)；N 随 Node/PIL/ffmpeg 环境浮动
```

- 自测不需要真实试玩、不需要联网、不需要 Docker/Node，覆盖计划、确认、冲突、应用、精确前向重建、
  冻结内核、未声明差异、证据绑定、负例、opaque 路径与各维度 checker；4.2.0 另覆盖 **`guard` 静态回归 / 体积门 /
  缺 guard 落回 draft / needs_human 与 accept**、`assets compare|webp|audio-health`、`flow pacing`。
- Node + Playwright + Chromium 可用时，自测会**实跑** `browser qa`（基线 / 干净衍生 / 四类回归）、
  `browser story`（并排图）、`browser cta`（mraid 容器桩），输出 `node_layer: browser runtime exercised`；
  缺依赖时结构化记 `dependency_missing` / `interpreter_unavailable` 并在 `not_covered` 里列出，不算失败也不算通过。
- `SELFTEST PASS` **不等于**真实浏览器启动 / 通关 / CTA 跳转 / 静音行为 / 用户验收（见 [QA.md](QA.md) §8）。
- 跨平台：Linux / macOS / Windows 的 CPython 3.10+ 均可；路径用 `os.path` / `pathlib`，不硬编码绝对路径。
- 整个目录复制到目标 agent 平台的 skills 目录即可识别（标准 YAML frontmatter + Markdown 正文）。

## 7. 权利与网络边界

- 产物锁定 `internal_research_only`，不投放、不二次分发原素材；截图/录屏只作定位与验收证据。
- `core` / 各维度 checker / selftest 不联网；仅用户给的 URL 取源、`image_generate`、`browser` 的导航拦截按需触网。
- 下载只读、单文件限额、URL 去重；凭证只从环境变量或平台能力读，不写死在脚本或文档。
- 中间 JSON、证据与 `GATE_REPORT.md` 放 `/workspace/work/playable-to-playable/`；最终 `derived.html` 放 `/workspace/outputs/playable-to-playable/`；临时文件放 `/tmp/playable-to-playable/`；不写只读的 skill 包。
- `run_skill_script` 的 `cwd` 取 session workspace 相对目录；`toolkit.py` 不覆盖 cwd，命令行相对路径均相对该目录解析。
- Node 优先取环境变量 `ADCREATIVEBUDDY_NODE_BIN`，其次 `PATH`；平台若已注入该变量，浏览器层无需额外配置。
- Playwright 若装在 skill 包之外（全局 / 侧装），ESM 裸导入找不到时 `browser.mjs` 会用 `createRequire` 回退读 `NODE_PATH`（CommonJS 会解析它，ESM 不会）；仍找不到才返回 `dependency_missing`。这只影响可选观测层，Python 侧命令全部可用。

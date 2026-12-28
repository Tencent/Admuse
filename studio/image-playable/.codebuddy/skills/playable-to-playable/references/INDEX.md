# 文档与工具索引

`SKILL.md` 只做入口；细节按需读。所有生产命令由 `scripts/toolkit.py` 统一分发。

## 文档

| 文件 | 读它的时机 |
|---|---|
| [ROUTES.md](ROUTES.md) | 决定改哪些维度、每维怎么解析/生成/验证；快捷预设 |
| [CONTRACTS.md](CONTRACTS.md) | 写 `derivation_spec`、判冻结项、组装维度门控 |
| [ADAPTERS.md](ADAPTERS.md) | 落点找不到、内嵌 JSON / base64 / ZIP / Brotli / canvas 素材、opaque 改造 |
| [QA.md](QA.md) | 验收、证据绑定、CTA 与静音、outputs 矩阵增量回归 |
| [SETUP.md](SETUP.md) | 环境、平台 `run_skill_script` 限制、`image_generate` 口径 |
| [TEMPLATES.md](TEMPLATES.md) | 复制 spec / 确认文本 / checks / 状态图 / 命令序列 |
| [AUDIO.md](AUDIO.md) | 母本音频清点、开放授权素材导入、合成补位 |

## 命令速查（`python3 scripts/toolkit.py <command> ...`）

```text
doctor                                  环境预检（只报告不安装）
proposal  --spec S [--save P]            落盘待确认方案 + proposal_sha256（超时可恢复）
plan      --spec S [--source H] [--out-dir D] [--plan-out P]
apply     --plan P [--out H] [--run-dir D]
replay    --plan P --out H [--save J]
verify    --plan P --out H [--save J]
contract  --plan P --out H [--source H] [--save J]
guard     --plan P --out H [--save J]    静态回归 + 体积门；report 硬必选（4.2.0）
static-gates --plan P --out H --run-dir RUN   一次运行 replay/verify/contract/guard，仍落四份 JSON
          [--accept ID,ID --user-statement "用户原话"]
evidence  bind  --plan P --out H --evidence E --checks C [--outputs M] [--trajectory T] [--save J]
evidence  check --plan P --out H --evidence E --report R [--save J]
report    --plan P --out H --run-dir D [--replay J] [--verify J] [--contract J] [--evidence_check J] [--guard J]
hash      FILE [FILE...]
assets    probe|register|rebuild|check|audio|audio-survey|audio-sources|audio-import|audio-render|from-bundle|compare|audio-health ...
instances validate|solvability|diversity ...
parameters check|profile ...
flow      collect|graph|paths|pacing ...
guide     check|profile ...
presentation check|variants|visual|route|audio ...
browser   probe|screenshot|replay|anim|cta|audio|qa|story ... [--report-out JSON]  (Node 可选层)
```

平台侧：`run_skill_script(skill="playable-to-playable", script="toolkit.py", args=["<command>", ...], timeout=<SETUP.md §3.1>)`。
只接受 `skill` / `script` / `args` / `timeout` / `cwd`；**没有 `env` / `command` 参数**。所有命令最后一行输出单行 JSON。
`--list` 可查命令模块、解释器和超时；平台 timeout 取 `timeout_s` + 20s。浏览器 `baseline` / `iterate` / `delivery` 用法见 [QA.md](QA.md) §3.1 / §9。
路径回放用 `browser replay --file HTML --events E --report-out browser_replay.json`；事件写 `capture:true` 和唯一 `state` 留检查点。已启用表现层时，`presentation prepare` 预填当前回执，复核后以 `evidence bind --presentation-dir DIR` 登记验证结果，见 [QA.md](QA.md) §9。

## 维度 → 文档 / 脚本

| 维度 | 文档 | 脚本 |
|---|---|---|
| 题面与随机实例 | ROUTES §1 / QA §5 | `instances` |
| 素材与视觉实例 | ROUTES §2 / ADAPTERS §2 | `assets probe/register/rebuild/check/compare/audio-health` |
| 难度与手感 | ROUTES §3 / CONTRACTS §1 | `parameters` |
| 动态 / 反馈 / 音频 | ROUTES §4 / SETUP §4 | `parameters`, `assets audio`, `browser anim/audio` |
| 流程与节奏 | ROUTES §5 / ADAPTERS §4 | `flow`, `flow pacing`, `browser replay` |
| 引导策略 | ROUTES §6 | `guide` |
| 文案与本地化 | ROUTES §7 | `presentation` |
| 布局与投放适配 | ROUTES §8 / QA §5 | `presentation variants` |
| 横切工程 / 元数据 / 归因 | CONTRACTS §3 / QA §3 | `core`（plan/apply/replay/verify/evidence/report） |
| **横切静态回归（必选）** | SKILL §6.1 / QA §3.1 | `guard` |
| 行为观测 / 画面复核（可选层） | QA §3.1 / SETUP §2 | `browser qa\|story\|cta`, `assets compare` |

## 测试入口（非流程）

历史脚本名别名已删除，生产调用只用上表命令名和当前 schema。
`selftest.py` 不是生产入口（`test_entries_are_not_production_commands`），仅本地直接 `python3 scripts/selftest.py` 运行。

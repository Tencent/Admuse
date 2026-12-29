# playable-to-playable V4（维度衍生版 4.3.10）

由一个已有试玩衍生新试玩：主 Agent 分析用户意图 + 原试玩特点 → 自主选维度与思路 → **显式问用户一次是否同意** → 确认后端到端自主执行。
方案 schema 仍为 `4.0`。`audio-survey` 是母本诊断资料，不改变已确认范围；正式表现层复核引用原尺寸画面对、具体路径回放和分开的音频观察。

> 定位、确认点及本版变更见 [SKILL.md](SKILL.md)，文档导航见 [references/INDEX.md](references/INDEX.md)。

## 当前设计要点

- **顶层是维度衍生**：按用户意图与原试玩特点选维度、定思路；常用维度可合并/拆分/跳过/自定义，不设固定流水线。
- **唯一确认点**：分析完维度方案显式问一次用户；平台 `ask_user_question` 超时自动默认**不算同意**；确认后端到端自主执行。
- **内核冻结 / 外围可变**：冻结核心机制、胜负判定结构、CTA 目标与静音门；屏数、失败后重试、错误容忍、换贴图/图标/表情、CTA 时机按方案可变。
- **8 类主流维度 + 横切工程能力**：补上状态机、音频音色、画风贴切度三条能力路径；工程、元数据、归因由共用底座承担。
- **少做重复工作**：`static-gates` 共享一次确定性重建，保留四份静态门；浏览器分迭代与交付档，原版基线按相同环境复用。一条玩法路径只跑一次带 `capture` 的 `browser replay`。只有明确要求时才对固定成品录一次 `playable-qa`，并使用它返回的摘要。
- **证据可信度**：改动可追溯但不强制全局 find/replace，也不承诺逆向逐字节恢复；支持文本片段 / JSON 路径 / 资源哈希 / 压缩包成员 / 算法生成记录；证据绑定当前产物哈希、配置/素材哈希、轨迹与环境；构建成功 / 检查通过 / 用户验收分离。`guard` 是 `report` 的第五份必选状态，缺它一律 `draft`。
- **文件组织**：维度由文档与配置表达；逐成员无损构建缓存和音频工具库不增加生产入口。

## 目录

```text
playable-to-playable-v4/
├── SKILL.md                 入口：唯一确认点 / 冻结边界 / 维度目录 / 生图·玩法·IP 红线 / 强制门
├── README.md                本文件
├── requirements.txt         pillow>=10（只管 Python 依赖）
├── references/
│   ├── INDEX.md             导航 + 命令速查 + 维度映射
│   ├── ROUTES.md            8 类维度方法库 + 统一改造思路 + 快捷预设
│   ├── CONTRACTS.md         内核冻结/外围可变 + derivation_spec + 门控组装
│   ├── ADAPTERS.md          容器/落点/资源适配 + 证据类型 + 3D 理由 + opaque 路径
│   ├── QA.md                状态分层 / 迭代与交付 / 证据绑定 / CTA 与静音 / outputs 矩阵
│   ├── SETUP.md             Python venv / Node+Playwright 可选层 / run_skill_script 约束
│   ├── AUDIO.md             音乐与音效清点、授权、导入和验收
│   └── TEMPLATES.md         spec / 确认文本 / checks / 状态图 / 含 guard 的命令序列
└── scripts/
    ├── toolkit.py           薄入口（唯一生产入口）
    ├── core.py              共用底座：proposal/plan/apply/replay/verify/contract/evidence/report/hash/doctor
    ├── guard.py             静态回归门：新增外链 / API / emoji + 5 MiB 体积（report 硬必选）
    ├── assets.py            素材与视觉实例 / compare / audio-health / 可选 webp
    ├── audio_license.py     音频清点、授权声明与本地编码
    ├── audio_pack.py        音乐和提示音的原创补位
    ├── instances.py         题面与随机实例 / 可解性 hook / 多样性
    ├── parameters.py        难度与手感 / 动态反馈参数
    ├── flow.py              状态机 / 流程 / pacing 节奏参考
    ├── guide.py             引导策略
    ├── presentation.py      文案 / 本地化 / 布局 / 投放适配
    ├── browser.mjs          Node 行为观测（截图/回放/动画/CTA/音频/qa/story）
    ├── pack_cache.mjs       会话内的逐成员无损构建缓存库（非独立入口）
    └── selftest.py          本地合成自测（平台自动排除，非生产入口）
```

## 最小使用

```bash
python3 scripts/toolkit.py --list                 # 命令和超时，单行 JSON
python3 scripts/toolkit.py static-gates --plan PLAN.json --out derived.html --run-dir RUN
python3 scripts/selftest.py                      # 合成自测：SELFTEST PASS
```

平台侧：`run_skill_script(skill="playable-to-playable", script="toolkit.py", args=["plan", "--spec", "<spec.json>"], timeout=80)`；其他命令的 timeout 见 [SETUP.md](references/SETUP.md) §3.1（取 `--list` 的 `timeout_s` + 20s）。
`entry-scripts: [toolkit.py]` 保证只有薄入口可被直接执行；`selftest.py` 由平台自动排除；`media-scripts: []` 让脚本不重复弹确认卡，生图确认交给 `image_generate` 工具级确认卡。

运行产物按统一规范写入：中间件/证据放 `/workspace/work/playable-to-playable/`，最终 `derived.html` 放 `/workspace/outputs/playable-to-playable/`，临时文件放 `/tmp/playable-to-playable/`；不写只读的 skill 包目录。

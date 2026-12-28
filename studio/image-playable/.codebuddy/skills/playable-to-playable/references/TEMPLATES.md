# TEMPLATES：可复制配置与命令序列（4.3.0）

命令行相对路径默认按当前工作目录解析（`core` 的结果/`--save` 相对 plan 所在目录，维度模块相对 cwd）；`RUN` 用绝对路径更稳。

## 1. `derivation_spec.json`（完整模板）

```json
{
  "spec_version": "4.0",
  "user_request": "换开局题面、放宽步数、结束卡前多给一关、换主图、改引导提示",
  "confirmed": {
    "status": "approved",
    "by": "user",
    "evidence": "对话中用户回复：同意该方案",
    "timed_out": false,
    "auto_default": false,
    "proposal_sha256": "<由 proposal 命令生成；方案改动必须重跑>"
  },
  "source": {"path": "source.html"},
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
    {"id": "instances", "intent": "换开局 seed", "method": "find_replace",
     "fingerprint_regex": "var SEED = \\d+;", "seed": 67890,
     "changes": [{"kind": "text", "find": "var SEED = 12345;",
                  "replace": "var SEED = 67890;", "expect": 1}]},
    {"id": "parameters", "intent": "放宽步数余量", "method": "find_replace",
     "params": [{"id": "moves", "fragment": "var MOVES = 25;",
                 "min": 10, "max": 40, "unit": "steps"}],
     "negative_controls": ["bare_tap", "wrong_target"],
     "trigger_points": ["cta_after_nth_clear"],
     "feedback_channels": ["particle", "shake", "volume"],
     "changes": [{"kind": "text", "find": "var MOVES = 20;",
                  "replace": "var MOVES = 25;", "expect": 1}]},
    {"id": "flow", "intent": "结束卡前多给一关 + 失败可重试", "method": "find_replace",
     "changes": [{"kind": "text", "find": "var SCREENS = 3;",
                  "replace": "var SCREENS = 4;", "expect": 1}]},
    {"id": "guide", "intent": "首次错误加强提示", "modality": "modal_hint",
     "timing": "before_first_input", "repeat_limit": 2,
     "first_error_reinforcement": true, "skip_policy": "after_2_attempts",
     "checks": [{"id": "hint_landed", "fragment": "var TUTOR_HINT = \"try again\";",
                 "verdict": "main_agent"}],
     "changes": [{"kind": "text", "find": "var TUTOR_HINT = \"tap to start\";",
                  "replace": "var TUTOR_HINT = \"try again\";", "expect": 1}]},
    {"id": "assets", "intent": "换主图（同画风实例）", "method": "asset_swap",
     "changes": [{"kind": "asset", "index": 0, "file": "new.png", "mime": "image/png"}]},
    {"id": "presentation", "intent": "改结束卡文案（本轮仅复核）",
     "source_language": "zh-CN", "target_language": "zh-CN", "conversion_requested": false,
     "semantic_keys": ["end_card_title"], "rtl": false,
     "font_fallback": ["sans-serif"], "safe_area": "top_64px",
     "orientation": "portrait", "end_card_layout": "center",
     "dpr_or_performance_profile": "dpr_2",
     "checks": [{"id": "end_card_region",
                 "fragment": "if (score >= 10) { win(); }", "verdict": "main_agent"}],
     "changes": [], "note": "主 Agent 视觉复核，无字节改动"}
  ],
  "state_graph": {
    "nodes": ["start", "play", "fail", "retry", "end", "cta"],
    "edges": [{"from": "start", "to": "play"}, {"from": "play", "to": "end"},
              {"from": "play", "to": "fail"}, {"from": "fail", "to": "retry"},
              {"from": "retry", "to": "play"}, {"from": "end", "to": "cta"}],
    "entry": "start", "exits": ["cta"], "cta_path": ["end", "cta"],
    "paths": {"normal": ["start", "play", "end"],
              "failure": ["start", "play", "fail"],
              "retry": ["start", "play", "fail", "retry"],
              "end": ["start", "play", "end"],
              "cta": ["start", "play", "end", "cta"]}
  },
  "flow": {"stages": [{"id": "intro", "duration_ms": 1200},
                      {"id": "play", "duration_ms": 6000},
                      {"id": "end_card", "duration_ms": 1500}],
           "budget_ms": 12000},
  "required_checks": ["contract", "replay", "browser.cta"],
  "outputs": [{"id": "v1", "file": "/workspace/outputs/playable-to-playable/derived.html",
               "dimension_values": {"seed": 67890, "moves": 25, "screens": 4}}]
}
```

## 2. 方案确认文本（唯一一次提问）

```text
我分析了你的需求和原始试玩，计划衍生这些维度：
- 题面与随机实例：换开局 seed，保证开局画面不同；
- 难度与手感：步数余量 20 → 25；
- 流程与节奏：结束卡前多给一关，失败后可重试；
- 引导策略：首次错误加强提示；
- 素材与视觉实例：换同画风主图，等比适配原 alpha；
- 文案/本地化/布局：本轮只复核，不字节改动。

内核冻结不变：核心机制、胜负判定结构、CTA 目标（iOS/Android 链接与包名）、静音门。
CTA 出现时机、屏数、步数余量、贴图实例属于外围，按上述思路改。
是否同意？不同意请给新的要求。
```

先跑 `python3 scripts/toolkit.py proposal --spec <RUN>/spec.json --save <RUN>/pending_confirmation.json`，
用返回的 `confirmation_prompt`（含方案指纹）提问；`plan` 也会输出同字段。**超时自动默认不算同意**：
保留 `pending_confirmation.json`、输出方案原文、结束回合等待真实回复；用户同意后把返回的
`proposal_sha256` 填进 `confirmed.proposal_sha256` 再跑 `plan`。方案改动必须重跑 `proposal`。
确认后不再逐维打断。

同骨架只换外观、音色或原事件反馈时，在 spec 顶层加短字段，不要把素材路径写进去：

```json
"presentation_layer": {"reads": "分数和格子数字", "surfaces": "棋盘和提示箭头", "events": "消除和胜负", "bed": "add"}
```

`bed` 取 `keep`、`replace`、`add`、`omit`。母本没有连续背景乐、这次要加，就写 `add`。确认句只复述这四句。表现层或音频维度方案需先 `assets audio-survey --html source.html --save <RUN>/audio_survey.json`，将返回的 `survey` 路径作为顶层 `audio_survey`。

## 3. `checks.json`（证据清单，不得为空）

```json
[
  {"id": "contract", "status": "passed", "evidence": ["<RUN>/contract.json"]},
  {"id": "replay", "status": "passed", "evidence": ["<RUN>/replay.json"]},
  {"id": "assets", "status": "passed", "evidence": ["<RUN>/assets_check.json"]},
  {"id": "flow_paths", "status": "passed", "evidence": ["<RUN>/flow_paths.json"]},
  {"id": "visual_fit", "status": "passed",
   "evidence": ["<RUN>/visual_review.json", {"inline": "主 Agent 视觉复核：同画风、贴切"}],
   "note": "主观判断，用户验收另列；visual_review.json 必须含实际截图/复核记录引用"}
]
```

`status` 用 `passed` / `failed` / `not_performed`。`evidence` 可含文件路径和内联对象，但**每个 `passed` 项至少有一条文件路径证据**；内联对象只能补充说明。产物相关 JSON 检查结果须带与当前 HTML 一致的 `artifact_sha256`，否则不能登记为 `passed`。

只在 `presentation_layer` 开启时，按 [QA.md](QA.md) §9 的 `presentation prepare` 预填引用。下面三个示例分别填到同一个 `REVIEW.json` 的 `reviews.visual` / `reviews.route` / `reviews.audio` 中；旧版分开的三个记录仍可用。`presentation visual|route|audio --plan P --out H --record REVIEW.json --save CHECK.json` 仍单独核对每项。衍生浏览器回执用 `--profile delivery --plan P --guard G --report-out ...`；原版回执对原版 `--file ORIG --report-out ...`，不用 `delivery`。相对路径从记录所在目录解析。

```json
{"evidence":"story.json","change_basis":"declared_objects_in_play","states":[
  {"id":"opening","pair":0,"focus":"surfaces","alignment":"同一棋盘开局","glyphs":"readable","occlusion":"clear","truncation":"none"},
  {"id":"feedback_after","pair":1,"focus":"events","alignment":"落子后同一反馈时点","glyphs":"readable","occlusion":"clear","truncation":"none"}
]}
```

`browser story` 的 `pairs[0]` 是开局；选 `--at` 指定后续取帧的事件下标。`focus` 对应确认的 `reads/surfaces/events`，`alignment` 说明对齐依据，可加 `region: [x,y,width,height]` 指明原始截图像素区。确认两帧是同一局面/视角再登记；不能用同一对图重复充当两个状态。变化只核区域像素是否完全相同，不设改动比例门。音频改造明确保留原画时，将 `surfaces` 写为「保留原画面…」，用 `declared_visual_preservation` 复核可读性。

```json
{"win":{"observed":true,"condition":"达到母本胜利阈值","evidence":"win.json","step":3,"expected_state":"won"},
 "fail_retry":{"observed":true,"condition":"失败后可重新开始",
   "failure":{"evidence":"retry.json","step":2,"outcome_note":"失败弹层出现"},
   "retry":{"evidence":"retry.json","step":4,"outcome_note":"关闭失败层并恢复可玩的棋盘"}},
 "cta":{"control_observed":true,"target_unchanged":true,"condition":"结束后 CTA 可见","evidence":"win.json","step":3,"selector":"#install"}}
```

`step` 是回执内 `observations` 的零基下标。最后一步自带末帧，中间检查点用 `browser replay --at 2,4 --report-out retry.json` 保存。有状态接口时用 `expected_state`；否则结合开局和该步截图写 `outcome_note`，不能用没变化的画面或无效输入充当胜负结果。不适用路径写 `{"applicable":false,"reason":"只有无限循环，不会胜利","source_evidence":"original-replay.json"}` 并引用已实际操作母本的回执。DOM CTA 在 `browser replay` 用同一 `--selector` 确认可见；画布 CTA 用回放截图标明出现条件。可见性不证明同页外跳：另登记 `browser cta --profile delivery`；浏览器路径的冻结目标必须在对应动作或等待步里以 `same_page` 被观察到，不真开商店。

```json
{"evidence":"audio.json","source_evidence":"original-audio.json","feedback_event":"消除提示","feedback_step":4,"feedback_masked":false,
 "bed_review":{"original":"absent","derived":"present","step":1,"note":"首触后可听到持续背景乐，未盖过消除提示"}}
```

母本和衍生件都跑 `browser audio --events E --report-out FILE`，保持视口和容器一致。默认共用事件文件；如果热区移动，可用相同的唯一 `state` 标签逐项对齐两侧非等待动作，详见 [QA.md](QA.md) §4。`bed_review` 写实听结论，`step` 和 `feedback_step` 指向不同观察。特殊引擎确需人工听证时，`recording` 指向 JSON manifest：`{"schema":"p2p-audio-recording-v1","bound_to":{...},"event_sha256":"...","media":{"path":"原声回放.webm","sha256":"..."}}`，`bound_to` 和 `event_sha256` 对应衍生回执；`mute_review` 另填 `note`、`feedback:[开始毫秒,结束毫秒]`、`mute:[开始毫秒,结束毫秒]`。工具检查哈希与片段可解码，实听结论由复核者承担。确认本次仍静默时，`bed` 为 `omit`，记录 `source_silent:true`、前后 `absent`、实际操作过的两份回执和静音说明。不要拿空跑或素材登记代替播放。

## 4. `trajectory.json`（行为侧轨迹）

```json
{"artifact_sha256": "<当前 derived.html 的 SHA-256>",
 "observations": [{"observed_playable_state": "start"}, {"observed_playable_state": "play"},
                  {"observed_playable_state": "fail"}, {"observed_playable_state": "retry"},
                  {"observed_playable_state": "play"}, {"observed_playable_state": "end"},
                  {"observed_playable_state": "cta"}]}
```

由 `browser replay --trajectory-out <RUN>/trajectory.json` 生成后可直接给 `flow paths` 与 `evidence bind --trajectory`。

## 5. 音频维度声明示例

```json
{"id": "dynamics_audio", "intent": "换成功音效音色（外部素材注入）",
 "audio": {"method": "asset_injection", "evidence": "assets/audio/win.ogg"},
 "changes": [{"kind": "asset", "index": 2, "file": "assets/audio/win.ogg", "mime": "audio/ogg"}]}
```

`assets audio` 支持 `parameter_profile` / `asset_injection` / `synth` / `licensed_import` / `open_pack`。后两种的 `evidence` 指向导入/合成 manifest，必须能校验输出音频哈希。
**`image_generate` 不生成音频**；登记成功只记 `declaration_complete:true`，`fulfilled` 仍为 `null`。

## 6. opaque（算法整体生成）模板

```json
{
  "spec_version": "4.0",
  "confirmed": {"status": "approved", "by": "user",
                "evidence": "对话中用户回复：同意", "timed_out": false, "auto_default": false},
  "source": {"path": "source.html"},
  "frozen": {"win_lose": {"fragment": "if (score >= 10) { win(); }"},
             "cta": {"urls": ["https://apps.apple.com/app/id123"], "package_names": []},
             "mute": {"fragment": "var AUDIO_MUTED = true;"}},
  "dimensions": [
    {"id": "algorithm", "intent": "算法整体重排题面与难度",
     "changes": [{"kind": "algorithm", "content": "<完整产物文本>",
                  "note": "主 Agent 用 XX 算法生成；维度：题面实例 + 难度；参数与种子见 spec",
                  "expected_fragments": ["var SEED = 99999;",
                                         "https://apps.apple.com/app/id123"]}]}
  ],
  "outputs": []
}
```

## 7. 命令序列（可直接替换 `<RUN=work/playable-to-playable>` / `<OUT=outputs/playable-to-playable>` / `<SRC=downloads/playable-to-playable>`）

下列 `python3 scripts/toolkit.py ...` 是本地等价写法；平台 `run_skill_script` 必须为每条命令设置 `timeout`，数值见 [SETUP.md](SETUP.md) §3.1；确认卡超时不能自动默认，生成/视觉/打包/浏览器失败由主 Agent 按该表兜底，不得标为通过。

```bash
python3 scripts/toolkit.py --list
# 确认前：落盘待确认方案 -> 显式问用户一次 -> 把 proposal_sha256 填回 spec.confirmed
python3 scripts/toolkit.py proposal --spec <RUN>/spec.json --save <RUN>/pending_confirmation.json
# 用户同意后，按实际引用完成成员清点、小样复核和素材准备
python3 scripts/toolkit.py plan --spec <RUN>/spec.json --source <SRC>/source.html \
    --out-dir <RUN> --plan-out <RUN>/plan.json
python3 scripts/toolkit.py apply --plan <RUN>/plan.json --out <OUT>/derived.html --run-dir <RUN>
python3 scripts/toolkit.py static-gates --plan <RUN>/plan.json --out <OUT>/derived.html --run-dir <RUN>
# 只运行本方案声明的维度 checker
python3 scripts/toolkit.py assets check --plan <RUN>/plan.json --out <OUT>/derived.html --save <RUN>/assets_check.json
python3 scripts/toolkit.py instances validate --plan <RUN>/plan.json --out <OUT>/derived.html
python3 scripts/toolkit.py parameters check --plan <RUN>/plan.json --out <OUT>/derived.html
python3 scripts/toolkit.py flow graph --spec <RUN>/spec.json
python3 scripts/toolkit.py guide check --spec <RUN>/spec.json --out <OUT>/derived.html
python3 scripts/toolkit.py presentation check --spec <RUN>/spec.json --out <OUT>/derived.html
# 按 QA.md §3.1 完成交付档浏览器验证；若方案声明流程路径，则先用交付档 browser replay 产轨迹
python3 scripts/toolkit.py flow paths --spec <RUN>/spec.json --out <OUT>/derived.html --trajectory <RUN>/trajectory.json --save <RUN>/flow_paths.json
# 无声明轨迹时，省略 flow paths 和 bind 的 --trajectory
python3 scripts/toolkit.py evidence bind --plan <RUN>/plan.json --out <OUT>/derived.html \
    --evidence <RUN>/evidence.json --checks <RUN>/checks.json --trajectory <RUN>/trajectory.json
python3 scripts/toolkit.py evidence check --plan <RUN>/plan.json --out <OUT>/derived.html \
    --evidence <RUN>/evidence.json --save <RUN>/evidence_check.json
python3 scripts/toolkit.py report --plan <RUN>/plan.json --out <OUT>/derived.html --run-dir <RUN> \
    --guard <RUN>/guard.json
```

平台侧把每条换成 `run_skill_script(skill="playable-to-playable", script="toolkit.py", args=[...], timeout=<SETUP.md §3.1>)`。

用户确认前明确要求独立质检时，可在 spec 顶层加 `"playable_qa": {"target": "derived"}`（原版用 `"source"`）。此字段随方案指纹；不要求时省略。生成 `report` 后才单独用 `playable-qa` 的入口对已确定文件 `record --path <HTML>`，不得把它的报告当成衍生的 `evidence_check`。

## 8. 报告状态模板

```text
# 衍生交付报告
- status: checks_passed_pending_user_acceptance | draft
- build_ok: true | false
- checks_passed: true | false
- user_accepted: NOT VERIFIED   （仅用户可判，AI 不自判）
- artifact_sha256: <当前产物哈希>
- plan_sha256: <plan 哈希>
- states: replay / verify / contract / evidence_check / guard = performed | not_performed
- guard_status: passed | failed | needs_human | invalid | not_performed
- guard_needs_human: []          （需用户原话 --accept 后清除）
- blocking_reasons: []           （含 guard_not_performed 时必为 draft）

构建成功 / 自动检查通过 / 用户验收是三件事；自动检查不证明玩法语义正确，
也不代替真机通关与用户验收。
```

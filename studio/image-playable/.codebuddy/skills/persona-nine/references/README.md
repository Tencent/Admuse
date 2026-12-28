# persona-nine 参考资料说明

人群个性化九图（架构与设计原则见同目录 `design.md`）用到的规划与评测提示词规范：

| 文件 | 用途 |
|---|---|
| `strategy.md` | 人群策略卡方法：一次产出 1–5 张目标人群策略卡 |
| `nine-plan.md` | **默认使用**的单人群九图规划规则与 `plan.json` 格式 |
| `planning.md` | 详细九格规划规则全文，排查细则或边界条件时查阅 |
| `judge_match.md` | 评测：盲配，把打乱的多套九图配回策略卡 |
| `judge_match_visual.md` | 评测：只看画面的盲配，忽略所有文字 |
| `judge_score.md` | 评测：单套图的人群符合度打分与硬伤检查 |
| `design.md` | 整体流程与核心设计约束概览 |

## 确定性校验分工

- 策略卡：按 `strategy.md` 产出 JSON，由 `scripts/persona_nine.py check-strategy` 做必填字段、数量、画面标识差异与合规边界校验。
- 九格规划：按 `nine-plan.md` 规划每格独立 1:1 生图提示词与文案，由 `scripts/persona_nine.py check-plan` 校验格位完整性、首图人物与钩子、有字格 ≥3、人物格 ≥4、字数上限、禁语及参考图范围。

# 送审报告与三态口径

## 报告结构（report 命令输出）

```json
{
  "ok": true/false,
  "command": "report",
  "artifact_sha256": "<当前产物哈希>",
  "mode": "single|zip",
  "checks": [{"id": "S2_SIZE", "status": "failed|passed|needs_human|not_applicable"}],
  "passed": ["S1_EXT", "..."],
  "failed": ["M1_CTA"],
  "needs_human": ["R1_RIGHTS"],
  "blocked": ["M1_CTA", "R1_RIGHTS"],
  "replay": {
    "state": "not_run|bound|stale_hash|stale_artifact|unbound_no_hash|failed|platform_mismatch|coverage_incomplete|destination_unverified",
    "evidence": {"ok": true, "artifact_sha256": "...", "expected_artifact_sha256": "..."},
    "command": "<由主 Agent 用宿主浏览器能力或平台官方预览工具生成绑定当前产物哈希的回放 JSON；本 skill 不自研、不跨 skill 借用回放脚本>"
  },
  "needs_replay": true,
  "submit_ready": false,
  "user_accepted": "NOT VERIFIED",
  "manual_fallback_required": true,
  "fallback": "..."
}
```

## 三态定义

| 状态 | 含义 | 能否进 submit_ready |
|---|---|---|
| `passed` | 机器可证或证据充分 | 是（还需无 failed/needs_human + 回放绑定） |
| `failed` | 机器确认违反硬约束 | 否 |
| `needs_human` | 需人工判断/提供证据 | 否 |
| `not_applicable` | 该形态不适用 | 不计入 |

**`submit_ready` 为真需同时满足**：
1. 所有适用检查 `passed`（无 `failed`、无 `needs_human`）；
2. 有回放证据且 `replay.state == "bound"`（哈希绑定当前产物）；
3. 素材权利 `R1_RIGHTS == passed`，且没有 `internal_research_only` 用途限制。

工具**永远**输出 `user_accepted: NOT VERIFIED`——是否送审由用户决定，skill 不替用户宣布。

## 回放证据绑定

- `report --replay <json>` 读取回放结果，取其 `artifact_sha256`（或 `evidence.artifact_sha256`）。
- 回放 JSON 缺 `artifact_sha256`（或 audit 缺哈希）→ `state: "unbound_no_hash"`，无法绑定，拒绝作为通过依据。
- 与 audit 的 `artifact_sha256` 不一致 → `state: "stale_hash"`，拒绝作为通过依据。
- 还需重新读取产物，确认尚未改变。回放 `platform` 必须等于 audit 的 profile，
  如 `google_ads`（不带平台的通用审计使用 `generic_union`）。
- `checks` 是以 `gameplay`、`assets`、`mute`、`cta`、`destination` 为键的对象。
  每项须有 `status: "passed"` 和 `evidence: {"path":"<实际回放输出>","sha256":"<文件哈希>"}`，
  相对路径基于回放 JSON 所在目录。`destination` 还须有 `expected` / `observed`，
  两者非空且一致；双端分别记录。缺覆盖/证据为 `coverage_incomplete`，目标未证实为
  `destination_unverified`。文件哈希证明证据未变化，不替渠道或用户背书。
- 回放 `ok:false` → `state: "failed"`。

## 组合交接与研究材料

- 输入来源按真实意图选择：仅衍生不调用本 skill；仅格式/打包/平台适配独立调用；组合使用 `playable-to-playable` 产出的衍生 HTML，不能改回原版。仅 ZIP 用 `pack`，不触发全平台 `adapt` 或 CTA 改写。
- 上游 `draft`、门失败、证据缺失/过期先修正；上游门通过后可开始已授权适配，不要求额外的衍生成品验收。用户验收与衍生技术检查、delivery 技术检查是三个独立结论。
- 传上游原始 `report.json` 作为 `--handoff`。组合校验先于写包；独立任务不要求上游报告。
  它检查会话内可信工具输出的一致性，不是签名或平台授权凭据。
- 适配/压缩/打包后，原衍生 HTML 的哈希与回放仅为上游历史证据。每个最终 HTML/ZIP/snippet 都须以其当前字节重跑 audit、生成适用的回放并绑定哈希，不能把旧回放的哈希改成新包哈希冒充验证。
- **权利与用途分开**：`R1_RIGHTS` 检查素材权利，不保证游戏/IP/商标与用途授权。来自 `playable-to-playable` 的 `internal_research_only` 恒继承，静态 audit 通过、换授权图片、打包或登记资产均不解除限制；即使工具未识别该限制，也不能据 `submit_ready` 声称可投放或改写工具结果为通过。
- `failed/needs_human` 或用途受限时可交问题报告及限制允许的内部研究包，明确「未通过 / 未验证 / 仅内部研究，不可投放」，保留来源与阻塞项；不是禁止交任何材料，也不是允许对外分发原素材或投放。可投放终版仍必须满足技术证据与完整用途授权。

## 交付清单（送审前人工过一遍）

- [ ] `audit` 全项 passed（或仅 not_applicable），无 failed / needs_human；多平台产物用 `audit --platform <id>`
- [ ] 素材为自有/授权，且来源/IP/商标及用途允许送审投放；继承 `internal_research_only` 时本项不满足
- [ ] CTA 是目标渠道调用；有参 API 核 URL/双端映射，无参平台回调核目的地配置与容器点击行为，不用 `--store-url` 或字符串计数替代
- [ ] 体积：不超过该平台上限（通用：文件/整包 ≤5MB；zip 时 index.html ≤2MB、文件 ≤100）
- [ ] 0 外部网络请求（剥注释后扫描）
- [ ] 竖屏 + 多分辨率真机观感已人工确认
- [ ] 有界回放 JSON 的 `artifact_sha256` 与当前产物一致
- [ ] `report.submit_ready == true`（否则不标通过、不上传终版）

## 失败兜底（老规矩）

任一命令 `timeout` / `signal_exit` / `child_nonzero_exit` / `*_budget_exceeded`：仅在用户已授权的范围内手工完成可确定步骤，不换签名绕过预算，不把被杀子进程或手工兜底当验证通过。仅打 ZIP 不改内容/CTA；未授权不修 CTA/换素材，权利问题请用户处理。无法验证则保留失败/未验证，交阻塞报告及限制允许的研究材料，研究包不为补验证去真实投放。详见 `SKILL.md` 软约束段。

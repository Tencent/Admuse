# 新增 Skill 指南（AdCreativeBuddy 架构）

本仓的 skill 是**自包含目录**，没有 per-skill Python handler。新增 skill 只需要：

```text
.codebuddy/.codebuddy/skills/<slug>/
  SKILL.md              # 必需：name / description / 正文
  scripts/              # 可选：由 run_skill_script 执行
  references/ prompts/ schemas/ ...   # 可选：正文按需引用的资料
```

`server/` 核心代码**不需要**为新增 skill 改动。

## 1. SKILL.md

```yaml
---
name: my-skill
description: 一句话说明能力与触发场景（Skill 工具和 system prompt 会用到）。
scope: project
media: image        # 可选：image | video；配合 media-scripts 决定哪些脚本执行前弹确认卡
media-scripts: []   # 可选：需要弹确认卡的脚本清单；未声明=media 生效时所有脚本都弹（旧行为）
entry-scripts: [run.py, check.py]   # 可选：可执行入口白名单；未声明=全部非测试脚本
---

# 正文（权威执行协议）

告诉主 Agent：
- 什么时候用、边界是什么；
- 先读哪些 references/prompts/schemas（用 read_skill_resource）；
- 用哪个平台工具、执行哪个脚本、参数怎么填；
- 每个阶段要向用户输出什么。
```

**不要**再写 `tools:` / `allowed-tools:`（已废弃，loader 会忽略并打印 warning）。
工具 schema 由内核固定提供，不再按 skill 注入。

### frontmatter 字段说明

| 字段 | 作用 |
|---|---|
| `media: image\|video` | 标记媒体类 skill；配合 `media-scripts` 决定确认卡行为 |
| `media-scripts:` | 精确声明需要弹确认卡的脚本（对标 tcs「hook 只拦 edit_image」）。`[]` = 脚本全不弹，生图确认交给 `image_generate` 工具级确认卡；未声明 = media 生效时所有脚本都弹（旧默认） |
| `entry-scripts:` | 可执行入口白名单（对标 tcs guard 的「已审核固定入口」）。声明后 `run_skill_script` 只允许执行清单内脚本；未声明 = scripts/ 下全部非测试脚本 |

**测试脚本一律不是入口**：`test_*.py`、`*_test.py`、`selftest*.py`、`*.test.mjs`
会被 loader / `Skill` 工具 / `/api/skills` / `run_skill_script` 统一排除（不可见也不可执行）。

## 工作台归属（studio）

frontmatter 可声明：

```yaml
studio: image
```

声明后会出现在左侧「图片制作」的动态技能卡片区；`GET /api/skills?studio=image`
可过滤。当前只有 `image` 一个取值，其它值会被 loader 忽略并告警。


## 2. 可用工具

平台工具（所有会话可用，无需声明）：

| 工具 | 用途 |
|---|---|
| `read_file` / `write_file` / `list_dir` / `glob_files` / `grep_text` | workspace 内文件操作 |
| `http_fetch` / `download_url` | 网络抓取 / 下载（禁 SSRF 内网段；download_url 可选 `dest_dir`） |
| `bash_readonly` | 只读命令白名单（ls/cat/sha256sum/file/stat/…） |
| `image_generate` | 生图（可选 `input_images` 参考图 → 图生图，网关不支持自动回退纯文生图并标注 `mode`；执行前确认卡） |
| `run_skill_script` | 执行 `.codebuddy/skills/<slug>/scripts/` 下的可执行入口脚本 |
| `read_skill_resource` | 读 skill 包内 references/prompts/schemas 等文本资源（对标 tcs「Skill 只载正文，资源按阶段 Read」） |
| `memory_recall` | 检索系统长期记忆（用户偏好 / 本会话项目状态） |
| `Skill` | 懒加载某个 SKILL.md 正文（返回 body + scripts + resources + workspace_root） |
| `delegate_to_subagent` | 委派子代理 |

## 3. 脚本契约

`run_skill_script` 入参：

```json
{
  "skill": "my-skill",
  "script": "run.py",
  "args": ["--json", "{\"foo\":\"bar\"}"],
  "timeout": 120,
  "cwd": "outputs"
}
```

脚本要求：

- 路径必须在 `.codebuddy/skills/<slug>/scripts/` 内；只允许 `.py/.js/.mjs/.cjs`；
- `args` 是字符串列表，不经过 shell；
- cwd 在 session workspace 内；
- 最后一行输出 JSON 结果（会被解析成 `result`）；
- 阶段进度用 stdout 的 `@@EVENT` 行：

```text
@@EVENT {"type":"skill_stage","label":"[1/3] 准备","stage":1,"total":3,"title":"准备","status":"start"}
```

### 依赖声明与 AGS 镜像

本地 per-skill venv 已移除。Skill 依赖必须预装在 AGS 定制镜像里：

- Python 依赖：加入 `docker/ags/Dockerfile` 的全局 pip 依赖；
- Node 依赖：加入镜像的全局 npm 依赖；
- 系统工具：在镜像里安装（ffmpeg/Blender/apktool 等）；
- 新增依赖后重建镜像并更新 `E2B_TEMPLATE`。

脚本在沙箱内由 `python3` / `node` 直接执行，宿主的 `requirements.txt` 不参与
Skill 运行。

脚本可用的环境变量（由宿主 HTTP MCP 注入）：

| 变量 | 说明 |
|---|---|
| `ADCREATIVEBUDDY_SESSION_WORKSPACE` | `/workspace`（本地模式映射到每会话隔离目录） |
| `ADCREATIVEBUDDY_SKILL_OUTPUT_DIR` | `/workspace/outputs` |
| `ADCREATIVEBUDDY_SKILL_WORK_DIR` | `/workspace/work` |
| `ADCREATIVEBUDDY_SKILL_DOWNLOAD_DIR` | `/workspace/downloads` |
| `ADCREATIVEBUDDY_SCRATCH_DIR` | `/tmp` |
| `ADCREATIVEBUDDY_SKILL_CACHE_DIR` | `/tmp/.runtime/<slug>-cache` |
| `TMPDIR` / `TMP` / `TEMP` | `/tmp/.runtime` |
| `ADCREATIVEBUDDY_CHAT_SESSION_ID` / `ADCREATIVEBUDDY_USER_ID` | 会话/用户标识 |

需要调用 LLM 的脚本会额外拿到本轮临时代理：

| 变量 | 说明 |
|---|---|
| `OPENAI_BASE_URL` | 宿主 LLM 代理地址（含本轮 token） |
| `OPENAI_API_KEY` | 本轮临时 token（非永久密钥） |

脚本不得依赖宿主机路径或宿主 venv；输入输出统一使用 `/workspace` 约定路径。

## 4. 媒体生成确认

- SKILL.md 未声明 `media-scripts` 且有 `media: image|video`：执行该 skill 的任何脚本前都会弹确认卡（旧行为）。
- 声明 `media-scripts: []`：脚本不弹卡；生图确认由 `image_generate` 工具级确认卡承担
  （模型/prompt/参考图都会展示，对标 tcs 的 edit_image 确认门）。
- 声明 `media-scripts: [gen.py]`：只对 gen.py 弹卡，其余脚本不弹。
- 平台工具 `image_generate` 始终弹确认卡（不需要 `media:`）。

## 5. 参考实现

- `skills/ad-image-replica/`：纯平台 MCP 工具编排协议（主 Agent 直接调用 `vision_analyze` / `image_generate` / `ask_user_question` 完成 1:1 复刻与四策略裂变）；
- `skills/ad-creative-derive/scripts/creative.py`：结构化 CLI 脚本（JSON 参数 + JSON 结果）；
- `skills/playable-ad-forge/scripts/run_forge.py`：包装第三方脚本 `forge.py`，映射子命令。

## 6. 自检

```bash
# 1) skill 能被发现
curl -s localhost:9092/api/skills | jq '.skills[] | {name, media, scripts}'

# 2) 脚本能跑（也可在对话里让 Agent 调 run_skill_script）
python - <<'PY'
from server.agent.sandbox import SandboxSession
from server.agent.platform_tools import execute_platform_tool
sbx = SandboxSession(id="sbx-t", chat_session_id="sess-t", user_id="me",
                     user_message_idx=0, webhook_token="", webhook_secret="",
                     allowed_skills=["my-skill"])
print(execute_platform_tool("run_skill_script",
      {"skill": "my-skill", "script": "run.py", "args": ["--json", "{}"]}, sbx))
PY
```

## 7. 安全说明

`run_skill_script` 只限制“跑哪个脚本”，不是 OS 级沙箱。脚本是仓库内受信任代码，
仍可读写任意路径、访问网络、读取进程环境变量。不要执行用户上传的脚本。
可用 `ADCREATIVEBUDDY_ENABLE_RUN_SKILL_SCRIPT=0` 关闭该工具，
`ADCREATIVEBUDDY_SCRIPT_SKILL_ALLOWLIST=slug1,slug2` 限制可执行脚本的 skill。

### 会话级授权（`allowed_skills`）

前端“选一个 skill 新建会话”会把 slug 写进 `session.allowed_skills`（空 = 不限制）。
它有三道闸门，缺一层都会让只选 A 的会话跑 B 的技能：

1. **打包**：AGS 资产 tar 只包含授权的
   skill；native `Skill` 工具和 Read/Glob/Grep 都看不到其它技能。
2. **执行**：MCP 进程通过 `TCS_MCP_ALLOWED_SKILLS` 拿到清单，
   `run_skill_script` / `read_skill_resource` 对未授权 skill 返回
   `当前会话未授权 skill：…；本会话只允许：…`。
3. **提示**：manifest 与运行时 `CODEBUDDY.md` 只按“本会话可见技能”给路由建议。

回归脚本：`python3 tests/test_skill_allowlist.py`（或 `pytest tests/test_skill_allowlist.py`）
（校验 allowed_skills、路径穿越、argv/env 白名单与 `/workspace` 脚本路径）。

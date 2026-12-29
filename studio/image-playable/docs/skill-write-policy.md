# Skill 写入与执行边界（AGS-only）

本地沙箱方案已移除。Skill 脚本与 CodeBuddy CLI 全部运行在腾讯云 AGS 沙箱内；
宿主只负责控制面、数据面与宿主侧 MCP 工具。

## 1. 会话工作区

沙箱内固定路径：

```text
/workspace/
├── outputs/        # 交付产物（轮末打包回宿主 session workspace）
├── work/           # 中间工程（不持久化）
├── downloads/      # 下载素材（宿主镜像在会话目录）
├── tmp/            # scratch
└── .codebuddy/skills/   # 按 allowed_skills 过滤后的 skill 包
```

宿主镜像：

```text
$ADCREATIVEBUDDY_DATA_ROOT/workspaces/<uid>/<sid>/
├── outputs/
├── downloads/
└── tmp/
```

## 2. 可写范围

- 沙箱内：只有 `/workspace/**` 与 `/tmp/**` 是常规可写区；镜像内系统目录只读。
- 宿主侧：平台工具通过 `resolve_host_path()` 限制在会话 workspace 内；
  上传原件写入 `$ADCREATIVEBUDDY_DATA_ROOT/uploads/`。
- Skill 脚本不能依赖宿主机路径；所有输入输出使用 `/workspace` 约定路径或
  宿主 MCP 工具（`download_url`、`open_result_view` 等）。

## 3. 持久化

| 目录 | 是否持久化 | 说明 |
|---|---|---|
| `/workspace/outputs` | ✅ | 每轮 `pull_outputs` 回传宿主 |
| `/workspace/downloads` | ✅ | 宿主保留，沙箱重建时恢复 |
| `/workspace/work` | ❌ | 中间产物，沙箱重建后丢失 |
| `/tmp` | ❌ | scratch，沙箱重建后丢失 |

必须留存的产物请放 `outputs/`，或通过 `open_result_view` / COS 交付。

## 4. 执行链

1. 沙箱内 CLI 调用宿主 HTTP MCP `run_skill_script`；
2. 宿主 `skill_script._skill_dir/_resolve_script` 校验 skill 授权、路径与入口；
3. 宿主 `ags_manager.run_command()` 在沙箱内执行
   `python3|node /workspace/.codebuddy/skills/<slug>/scripts/<x>`；
4. stdout 的 `@@EVENT` 行转为前端阶段事件；
5. 超时/取消由宿主终止沙箱进程。

## 5. 安全边界

- 沙箱只持有本轮一次性 `webhook_token`；OpenAI API Key 与可选 COS 永久凭据不出宿主。
- `allowed_skills` 决定资产包内容，未授权 skill 不会出现在沙箱内。
- 宿主写路径由 `resolve_host_path()` 校验；`.env` 对工具读取被拒绝。

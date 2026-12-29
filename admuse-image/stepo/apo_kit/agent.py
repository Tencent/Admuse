"""只读文字 agent（校验员 / 选基准员 / 聚类 / 无工具优化器与压缩器共用）：给 system + user，拿回一段文字，不改任何文件。

- `backend: llm`：走 llm.py 的 chat 接口（模型在该段 `model` 或 llm 段）。
- `backend: command`：跑外部命令（如 `cursor-agent -p --model ... --output-format text`），
  自动锁定为无工具纯文本问答模式，system + user 拼成一份从 stdin 送入，stdout 就是回答。
- `APO_LLM_BACKEND=mock` 时两种都走调用方给的 mock。
每次调用的输入输出都存在 workspace/agents/ 下，便于复查。
"""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any

from .config import Config
from .llm import LLMError, MockFn, chat, settings_for
from .runner import subprocess_env
from .templating import fill, unfilled


class AgentError(Exception):
    pass


def agent_section(cfg: Config, name: str, inherit: str | None = None) -> dict[str, Any]:
    base = dict(cfg.section(inherit)) if inherit else {}
    own = cfg.section(name)
    for key in ("backend", "model", "command", "timeout_s", "max_tokens", "llm"):
        if own.get(key) not in (None, ""):
            base[key] = own[key]
    return base


def call_agent(
    cfg: Config,
    name: str,
    *,
    system: str,
    user: str,
    log_stem: str,
    mock: MockFn,
    inherit: str | None = None,
    cwd: Path | str | None = None,
    max_attempts: int = 1,
) -> str:
    sec = agent_section(cfg, name, inherit)
    backend = str(sec.get("backend") or "llm")
    log_dir = cfg.workspace / "agents"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / f"{log_stem}.prompt.md").write_text(system + "\n\n---\n\n" + user, encoding="utf-8")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    if str(cfg.env.get("APO_LLM_BACKEND") or "").lower() == "mock":
        out = mock(messages)
    elif backend == "command":
        out = _run_command(
            cfg,
            sec,
            system + "\n\n---\n\n" + user,
            name,
            cwd=cwd,
            max_attempts=max_attempts,
        )
    elif backend == "llm":
        settings = settings_for(cfg, name, inherit=inherit)
        if sec.get("model"):
            settings.model = str(sec["model"])
        try:
            out = chat(settings, messages, purpose=name, mock=mock)
        except LLMError as exc:
            raise AgentError(str(exc)) from exc
    else:
        raise AgentError(f"{name}.backend={backend} 不认识（llm | command）")
    (log_dir / f"{log_stem}.out.md").write_text(out, encoding="utf-8")
    return out


def _enforce_toolless_cursor_agent(cfg: Config, command: str) -> tuple[str, Path]:
    """将 cursor-agent 强制锁定为『零工具纯文本问答模式（tools 为空）』：
    1. 注入 `--allowed-tools ""` 与全量 `--exclude-tools`，在协议头层清空可用工具列表；
    2. 强制切换为 `--mode ask`（移除 `--force` / `--yolo`），同时自动剔除不兼容的标志；
    3. 将工作目录隔离至本地空沙箱目录 `/tmp/apo_empty_agent_sandbox`（并在沙箱内写入 `.cursor/cli.json` 拒绝一切 Read/Write/Shell），避免扫描外部磁盘目录。
    """
    import json
    import re

    cli_payload = (
        json.dumps(
            {
                "permissions": {
                    "allow": [],
                    "deny": ["Read(**)", "Read(/**)", "Write(**)", "Write(/**)", "Shell(*)"],
                }
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
    for sb in (cfg.workspace / "_empty_agent_sandbox", Path("/tmp/apo_empty_agent_sandbox")):
        cursor_cfg_dir = sb / ".cursor"
        cursor_cfg_dir.mkdir(parents=True, exist_ok=True)
        cli_json_path = cursor_cfg_dir / "cli.json"
        if not cli_json_path.is_file():
            cli_json_path.write_text(cli_payload, encoding="utf-8")
    sandbox_dir = Path("/tmp/apo_empty_agent_sandbox")
    if "cursor-agent" not in command:
        return command, sandbox_dir

    # 移除写/执行权限标志与不兼容的 workspace-context 排除标志，统一收敛为 --mode ask
    command = re.sub(
        r"\s+(?:--force|-f|--yolo|--exclude-workspace-context|--disable-indexing|--disable-codebase-ref)\b",
        "",
        command,
    )
    if "--mode " not in command and "--mode=" not in command and "--plan" not in command:
        command = command.replace("cursor-agent", "cursor-agent --mode ask", 1)
    if "--trust" not in command:
        command = command.replace("cursor-agent", "cursor-agent --trust", 1)
    if "--allowed-tools" not in command:
        command = command.replace("cursor-agent", 'cursor-agent --allowed-tools ""', 1)
    if "--exclude-tools" not in command:
        excluded = (
            "shell_tool_call,delete_tool_call,glob_tool_call,grep_tool_call,read_tool_call,"
            "update_todos_tool_call,read_todos_tool_call,edit_tool_call,ls_tool_call,read_lints_tool_call,"
            "mcp_tool_call,sem_search_tool_call,create_plan_tool_call,web_search_tool_call,task_tool_call,"
            "list_mcp_resources_tool_call,read_mcp_resource_tool_call,apply_agent_diff_tool_call,"
            "ask_question_tool_call,fetch_tool_call,switch_mode_tool_call,generate_image_tool_call,"
            "record_screen_tool_call,computer_use_tool_call,write_shell_stdin_tool_call,web_fetch_tool_call"
        )
        command = command.replace("cursor-agent", f"cursor-agent --exclude-tools {excluded}", 1)
    return command, sandbox_dir


def _run_command(
    cfg: Config,
    sec: dict[str, Any],
    payload: str,
    name: str,
    *,
    cwd: Path | str | None = None,
    max_attempts: int = 1,
) -> str:
    template = sec.get("command")
    if not template:
        raise AgentError(f"{name}.backend=command 但没写 command")
    command = fill(
        str(template),
        {
            "model": str(sec.get("model") or ""),
            "project_root": str(cfg.root),
            "versions_dir": str(cfg.versions_dir),
        },
    )
    left = unfilled(command)
    if left:
        raise AgentError(f"{name}.command 有无法填充的占位符 {left}")
    command, sandbox_cwd = _enforce_toolless_cursor_agent(cfg, command)
    timeout = float(sec.get("timeout_s") or 1800)
    work_cwd = sandbox_cwd if "cursor-agent" in command else (Path(cwd) if cwd is not None else cfg.root)
    tries = max(1, int(max_attempts))
    last_err: Exception | None = None
    for attempt in range(1, tries + 1):
        print(f"[apo-kit] {name} (attempt {attempt}/{tries}): {command}", flush=True)
        try:
            proc = subprocess.run(
                command,
                shell=True,
                cwd=work_cwd,
                env=subprocess_env(cfg),
                input=payload,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            last_err = AgentError(f"{name} 超时 {timeout:.0f}s")
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            raise last_err from exc
        if proc.returncode != 0:
            last_err = AgentError(f"{name} 命令失败（exit {proc.returncode}）：{(proc.stderr or proc.stdout)[-800:]}")
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            raise last_err
        if not proc.stdout.strip():
            last_err = AgentError(f"{name} 没有输出")
            if attempt < tries:
                time.sleep(5 * attempt)
                continue
            raise last_err
        return proc.stdout
    raise last_err or AgentError(f"{name} 调用失败")

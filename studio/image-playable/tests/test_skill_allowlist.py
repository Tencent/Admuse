"""Regression: session allowed_skills + script governance in AGS-only mode.

Run:  python3 tests/test_skill_allowlist.py

本地沙箱执行栈已移除；这里验证宿主侧治理函数（server/agent/skill_script.py）
与 AGS run_skill_script 的投递路径：
  - 会话 allowed_skills 限制 skill；
  - script 路径穿越/后缀校验；
  - argv / env 白名单；
  - 沙箱内脚本路径必须是 user 可读的 /workspace/.codebuddy/skills/**。

Exit code 0 = pass.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import traceback
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

TMP = tempfile.mkdtemp(prefix="wbt-allowlist-")
os.environ.setdefault("ADCREATIVEBUDDY_DATA_ROOT", str(Path(TMP) / "data_root"))
os.environ.setdefault("E2B_API_KEY", "e2b_test")
os.environ.setdefault("E2B_TEMPLATE", "test-template")

failures: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
        print(f"PASS {name}")
    except Exception:
        failures.append(name)
        print(f"FAIL {name}")
        traceback.print_exc()


def _sandbox(allowed: list[str], sid: str):
    from server.agent.sandbox import SandboxSession
    return SandboxSession(
        id=f"sbx-{sid}", chat_session_id=sid, user_id="default",
        user_message_idx=0, webhook_token="tok-test", webhook_secret="",
        allowed_skills=list(allowed), ags_sandbox_id="sbx-test",
    )


def case_allowed_skill_resolves() -> None:
    from server.agent.skill_script import _resolve_script, _skill_dir
    skill_dir, skill = _skill_dir("playable-ad-forge", _sandbox(["playable-ad-forge"], "a"))
    assert skill.name == "playable-ad-forge"
    script = _resolve_script(skill_dir, "frames.py")
    assert script.name == "frames.py" and script.is_file()


def case_unallowed_skill_rejected() -> None:
    from server.agent.skill_script import _skill_dir
    try:
        _skill_dir("playable-ad-forge", _sandbox(["ad-image-replica"], "b"))
    except ValueError as exc:
        assert "未授权" in str(exc), str(exc)
    else:
        raise AssertionError("unallowed skill resolved")


def case_path_traversal_rejected() -> None:
    from server.agent.skill_script import _resolve_script, _skill_dir
    skill_dir, _ = _skill_dir("playable-ad-forge", _sandbox([], "c"))
    for bad in ("../../ad-image-replica/scripts/x.py", "/etc/passwd", "nope.sh"):
        try:
            _resolve_script(skill_dir, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted bad script path: {bad}")


def case_args_and_env_validation() -> None:
    from server.agent.skill_script import _validate_args, _validate_extra_env
    assert _validate_args(None) == []
    assert _validate_args(["a", "b"]) == ["a", "b"]
    for bad in ("not-a-list", [1, 2], ["a\x00b"], ["x" * 9000]):
        try:
            _validate_args(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted bad args: {bad!r}")
    assert _validate_extra_env({"MY_FLAG": "1"}) == {"MY_FLAG": "1"}
    for bad in ({"PATH": "/tmp"}, {"LD_PRELOAD": "x"}, {"OPENAI_API_KEY": "x"}):
        try:
            _validate_extra_env(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted reserved env: {bad!r}")


def case_ags_uses_workspace_skill_path() -> None:
    """AGS 沙箱内的脚本路径必须走 /workspace（/root 是 0700，user 不可读）。"""
    from server.agent.ags_sandbox import ags_manager
    from server.routes import ags_mcp

    captured: dict[str, object] = {}

    def _fake_run(sandbox_id, argv, **kwargs):
        captured["sandbox_id"] = sandbox_id
        captured["argv"] = list(argv)
        captured["cwd"] = kwargs.get("cwd")
        return 0, "", "", False

    original = ags_manager.run_command
    prev_mode = os.environ.get("SANDBOX_MODE")
    os.environ["SANDBOX_MODE"] = "ags"
    ags_manager.run_command = _fake_run
    try:
        raw = ags_mcp._exec_run_skill_script(
            {"skill": "playable-ad-forge", "script": "frames.py",
             "args": ["/workspace", "--video", "/workspace/x.mp4"], "timeout": 30},
            _sandbox(["playable-ad-forge"], "d"),
        )
    finally:
        ags_manager.run_command = original
        if prev_mode is None:
            os.environ.pop("SANDBOX_MODE", None)
        else:
            os.environ["SANDBOX_MODE"] = prev_mode

    payload = json.loads(raw)
    assert payload["ok"] is True, payload
    argv = captured["argv"]
    assert argv[0] == "python3"
    assert argv[1].startswith("/workspace/.codebuddy/skills/playable-ad-forge/scripts/"), argv
    assert captured["cwd"] == "/workspace"


if __name__ == "__main__":
    check("allowed skill resolves", case_allowed_skill_resolves)
    check("run_skill_script rejects unallowed skill", case_unallowed_skill_rejected)
    check("script traversal/suffix rejected", case_path_traversal_rejected)
    check("args/env validation", case_args_and_env_validation)
    check("AGS script path uses /workspace skills", case_ags_uses_workspace_skill_path)

    print()
    if failures:
        print(f"{len(failures)} FAILED: {', '.join(failures)}")
        sys.exit(1)
    print("all skill governance checks passed")


def test_skill_allowlist_suite() -> None:
    case_allowed_skill_resolves()
    case_unallowed_skill_rejected()
    case_path_traversal_rejected()
    case_args_and_env_validation()
    case_ags_uses_workspace_skill_path()

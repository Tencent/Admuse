"""Regression: 纯文生图（无参考图）不能被 images 空列表校验拦截。

背景：MCP 路径 _exec_image_generate 无参考图时把 input_images=[] 传给
handle_image_generate，_collect_input_images 原先只放行 None，空列表被判
"images 必须是 1-8 个条目的列表"，导致所有纯文生图失败。

Run:  /root/.venvs/adcreative/bin/python tests/test_image_generate_empty_refs.py
Exit code 0 = pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server.agent.tool_confirm as tool_confirm  # noqa: E402
from server.agent import platform_tools  # noqa: E402
from server.routes import ags_mcp  # noqa: E402


class FakeSandbox:
    chat_session_id = "test"
    user_id = "default"
    auto_mode = True
    preferred_image_model = "gpt-image-1"
    cancel_event = None
    emitter = None

    def emit(self, *args, **kwargs):  # confirm_media_use 在 auto_mode 下会调用
        pass


_approve = lambda *args, **kwargs: (True, "")  # noqa: E731
_stub_generate = lambda *args, **kwargs: {  # noqa: E731
    "ok": True, "image_url": "stub://image", "image_model": "gpt-image-1",
}

tool_confirm.confirm_media_use = _approve
ags_mcp.confirm_media_use = _approve
platform_tools._generate_with_retry = _stub_generate


def main() -> int:
    # 1) 空列表 == 无参考图：必须放行
    local, urls, keys, err = platform_tools._collect_input_images([], FakeSandbox())
    assert err is None, f"空列表被拒: {err}"
    assert (local, urls, keys) == ([], [], [])
    print("PASS 空列表按无参考图处理")

    # 2) 显式 None 仍放行
    assert platform_tools._collect_input_images(None, FakeSandbox())[3] is None
    print("PASS None 仍放行")

    # 3) 真正的非法输入仍拒绝
    assert platform_tools._collect_input_images(
        [f"http://example.com/{i}.png" for i in range(9)], FakeSandbox())[3]
    assert platform_tools._collect_input_images("not-a-list", FakeSandbox())[3]
    print("PASS 9 张 / 非列表仍拒绝")

    # 4) handle_image_generate 与 MCP 工具路径都能走到生图
    direct = platform_tools.handle_image_generate(
        {"prompt": "white background apple", "input_images": [], "model": ""},
        FakeSandbox())
    assert direct.get("ok") is True, f"handler 仍失败: {direct}"
    print("PASS handle_image_generate 纯文生图")

    via_mcp = ags_mcp._exec_image_generate(
        {"prompt": "white background apple", "size": "1:1"}, FakeSandbox())
    assert '"ok": true' in via_mcp, f"MCP 路径仍失败: {via_mcp}"
    print("PASS MCP image_generate 纯文生图")

    print("all image_generate empty-refs checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())

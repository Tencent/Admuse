"""AGS 运行时（方案 B：宿主 Streamable HTTP MCP + LLM 代理）单元测试。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


class TestAgsRuntimeUnit(unittest.TestCase):
    def test_normalize_sandbox_path(self) -> None:
        from server.agent.ags_sandbox import normalize_sandbox_path

        self.assertEqual(normalize_sandbox_path(""), "/workspace")
        self.assertEqual(normalize_sandbox_path("."), "/workspace")
        self.assertEqual(normalize_sandbox_path("outputs/a.html"), "/workspace/outputs/a.html")
        self.assertEqual(normalize_sandbox_path("/workspace/outputs/a.html"), "/workspace/outputs/a.html")
        self.assertEqual(normalize_sandbox_path("/tmp/sub/x.png"), "/tmp/sub/x.png")
        with self.assertRaises(ValueError):
            normalize_sandbox_path("../etc/passwd")
        with self.assertRaises(ValueError):
            normalize_sandbox_path("/etc/passwd")
        with self.assertRaises(ValueError):
            normalize_sandbox_path("/workspace/../../etc/passwd")

    def test_sandbox_token_lookup_and_expiry(self) -> None:
        from server.agent.sandbox import SandboxSessionManager

        mgr = SandboxSessionManager()
        sbx = mgr.open("sess-1", 0, user_id="u1", ags_sandbox_id="ags-xyz")
        self.assertEqual(sbx.ags_sandbox_id, "ags-xyz")
        self.assertIs(mgr.get_by_token(sbx.webhook_token), sbx)
        self.assertIsNone(mgr.get_by_token("wrong-token"))
        self.assertIsNone(mgr.get_by_token(""))
        mgr.close(sbx.id)
        self.assertIsNone(mgr.get_by_token(sbx.webhook_token))

    def test_session_persists_ags_sandbox_id(self) -> None:
        from server.agent.manifest import AgentManifest
        from server.agent.session import SessionManager

        def _mf() -> AgentManifest:
            return AgentManifest(id="test", name="test", system_prompt="test", skills=[])

        with tempfile.TemporaryDirectory() as tmp:
            mgr = SessionManager(store_dir=tmp)
            s = mgr.create(_mf(), user_id="tester")
            s.ags_sandbox_id = "sbx-ags-001"
            mgr.save(s)

            mgr2 = SessionManager(store_dir=tmp)
            loaded = mgr2.load_from_disk(_mf)
            self.assertEqual(loaded, 1)
            s2 = mgr2.get(s.id)
            self.assertIsNotNone(s2)
            assert s2 is not None
            self.assertEqual(s2.ags_sandbox_id, "sbx-ags-001")

    def test_ags_mcp_http_protocol_and_auth(self) -> None:
        os.environ["AUTH_DISABLED"] = "1"
        from fastapi.testclient import TestClient

        from server.agent.sandbox import sandboxes
        from server.app import app

        client = TestClient(app)

        # 非法 token 必须 401
        r_bad = client.post("/api/ags-mcp/bad-token", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(r_bad.status_code, 401)
        r_bad_llm = client.post("/api/ags-llm/bad-token/v1/chat/completions", json={})
        self.assertEqual(r_bad_llm.status_code, 401)

        sbx = sandboxes.open("sess-mcp-test", 0, user_id="tester")
        try:
            url = f"/api/ags-mcp/{sbx.webhook_token}"

            # initialize
            r_init = client.post(url, json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            })
            self.assertEqual(r_init.status_code, 200)
            self.assertEqual(r_init.headers.get("mcp-session-id"), sbx.webhook_token)
            self.assertEqual(r_init.json()["result"]["serverInfo"]["name"], "adcreativebuddy-tools")

            # notifications/initialized -> 202
            r_notif = client.post(url, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            self.assertEqual(r_notif.status_code, 202)

            # tools/list -> 9 core tools (deprecated persona_nine_* bridge removed)
            r_list = client.post(url, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            self.assertEqual(r_list.status_code, 200)
            tools = r_list.json()["result"]["tools"]
            names = {t["name"] for t in tools}
            self.assertEqual(names, {
                "run_skill_script", "image_generate", "vision_analyze",
                "download_url", "ask_user_question", "open_result_view",
                "show_media", "media_model_params", "memory_recall",
            })

            # tools/call -> media_model_params
            r_call = client.post(url, json={
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "media_model_params", "arguments": {"model": "gpt-image-1"}},
            })
            self.assertEqual(r_call.status_code, 200)
            body = r_call.json()["result"]
            self.assertFalse(body["isError"])
            self.assertIn("text", body["content"][0])

            # GET -> 405, DELETE -> 200
            self.assertEqual(client.get(url).status_code, 405)
            self.assertEqual(client.delete(url).status_code, 200)
        finally:
            sandboxes.close(sbx.id)

        # close 后 token 立即失效
        r_exp = client.post(f"/api/ags-mcp/{sbx.webhook_token}", json={"jsonrpc": "2.0", "id": 4, "method": "ping"})
        self.assertEqual(r_exp.status_code, 401)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for open-source runtime: SANDBOX_MODE=local, process-group kill,
local uploads fallback, single OPENAI_API_KEY config, CLI discovery, and bug fixes."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient


class TestDualModeAndConfig(unittest.TestCase):
    def test_default_sandbox_mode_is_local(self) -> None:
        from server.config import callback_base, is_ags_mode, is_local_mode, sandbox_mode

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SANDBOX_MODE", None)
            os.environ.pop("AGS_CALLBACK_BASE", None)
            os.environ["PORT"] = "9123"
            self.assertEqual(sandbox_mode(), "local")
            self.assertTrue(is_local_mode())
            self.assertFalse(is_ags_mode())
            self.assertEqual(callback_base(), "http://127.0.0.1:9123")

    def test_ags_mode_requires_credentials(self) -> None:
        from server.config import is_ags_mode, require_ags_config, sandbox_mode

        with mock.patch.dict(os.environ, {"SANDBOX_MODE": "ags"}, clear=False):
            os.environ.pop("E2B_API_KEY", None)
            os.environ.pop("E2B_TEMPLATE", None)
            self.assertEqual(sandbox_mode(), "ags")
            self.assertTrue(is_ags_mode())
            with self.assertRaises(RuntimeError):
                require_ags_config()

    def test_single_openai_key_and_overrides(self) -> None:
        from server.config import (
            DEFAULT_OPENAI_BASE_URL,
            DEFAULT_TOKENHUB_BASE_URL,
            resolve_openai_api_key,
            resolve_openai_base_url,
        )

        with mock.patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-unified-123",
                "OPENAI_BASE_URL": "https://gateway.example.com/v1/",
            },
            clear=False,
        ):
            for k in (
                "TOKENHUB_API_KEY",
                "TOKENHUB_BASE_URL",
                "TOKENHUB_IMAGE_API_KEY",
                "TOKENHUB_IMAGE_BASE_URL",
                "OPENAI_IMAGE_API_KEY",
                "OPENAI_IMAGE_BASE_URL",
            ):
                os.environ.pop(k, None)
            self.assertEqual(resolve_openai_api_key(), "sk-unified-123")
            self.assertEqual(resolve_openai_api_key("OPENAI_IMAGE_API_KEY"), "sk-unified-123")
            self.assertEqual(resolve_openai_base_url(), "https://gateway.example.com/v1")
            self.assertEqual(
                resolve_openai_base_url("OPENAI_IMAGE_BASE_URL"),
                "https://gateway.example.com/v1",
            )

            os.environ["OPENAI_IMAGE_API_KEY"] = "sk-img-override"
            os.environ["OPENAI_IMAGE_BASE_URL"] = "https://images.example.com/v1/"
            self.assertEqual(resolve_openai_api_key("OPENAI_IMAGE_API_KEY"), "sk-img-override")
            self.assertEqual(
                resolve_openai_base_url("OPENAI_IMAGE_BASE_URL"),
                "https://images.example.com/v1",
            )

        # OpenAI-only key without explicit base URL -> OpenAI default
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-oa-only"}, clear=False):
            for k in ("TOKENHUB_API_KEY", "TOKENHUB_BASE_URL", "OPENAI_BASE_URL"):
                os.environ.pop(k, None)
            self.assertEqual(resolve_openai_base_url(), DEFAULT_OPENAI_BASE_URL)

        # No keys or TokenHub key -> TokenHub default
        with mock.patch.dict(os.environ, {}, clear=False):
            for k in ("TOKENHUB_API_KEY", "TOKENHUB_BASE_URL", "OPENAI_API_KEY", "OPENAI_BASE_URL"):
                os.environ.pop(k, None)
            self.assertEqual(resolve_openai_base_url(), DEFAULT_TOKENHUB_BASE_URL)

    def test_healthz_and_sandboxes_in_local_mode(self) -> None:
        with mock.patch.dict(os.environ, {"SANDBOX_MODE": "local", "AUTH_DISABLED": "1"}, clear=False):
            from server.app import app

            client = TestClient(app)
            r = client.get("/healthz")
            self.assertEqual(r.status_code, 200)
            body = r.json()
            self.assertEqual(body["sandbox_mode"], "local")
            self.assertEqual(body["runtime"], "local")
            self.assertFalse(body["capability"]["ags"]["enabled"])

            r_sbx = client.get("/api/sandboxes")
            self.assertEqual(r_sbx.status_code, 200)
            self.assertEqual(r_sbx.json(), {"mode": "local", "count": 0, "sandboxes": []})


class TestLocalIsolationAndProcessGroup(unittest.TestCase):
    def test_session_workspace_isolation_and_traversal_guard(self) -> None:
        from server.agent import local_kernel, local_script

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"ADCREATIVEBUDDY_WORKSPACE": tmp}, clear=False):
                ws = local_kernel.session_workspace("alice", "sess-123")
                self.assertTrue(ws.is_dir())
                for sub in ("work", "outputs", "downloads", "tmp"):
                    self.assertTrue((ws / sub).is_dir())
                self.assertTrue(str(ws).startswith(str(Path(tmp).resolve())))

                with self.assertRaises(ValueError):
                    local_kernel.session_workspace("../evil", "sess-123")
                with self.assertRaises(ValueError):
                    local_kernel.session_workspace("alice", "../../etc")

                with self.assertRaises(ValueError):
                    local_script.map_remote_path(
                        "/workspace/../../etc/passwd",
                        session_id="sess-123",
                        user_id="alice",
                    )

    def test_sanitized_subprocess_env_strips_host_secrets(self) -> None:
        from server.agent.local_kernel import sanitized_subprocess_env

        with mock.patch.dict(
            os.environ,
            {
                "OPENAI_API_KEY": "sk-real-secret",
                "COS_SECRET_KEY": "cos-secret",
                "E2B_API_KEY": "e2b_secret",
                "SAFE_TEST_VAR": "keep-me",
            },
            clear=False,
        ):
            clean = sanitized_subprocess_env({"CODEBUDDY_API_KEY": "ephemeral-turn-token"})
            self.assertNotIn("OPENAI_API_KEY", clean)
            self.assertNotIn("COS_SECRET_KEY", clean)
            self.assertNotIn("E2B_API_KEY", clean)
            self.assertEqual(clean.get("SAFE_TEST_VAR"), "keep-me")
            self.assertEqual(clean.get("CODEBUDDY_API_KEY"), "ephemeral-turn-token")

    def test_process_group_kill_terminates_grandchild_no_orphans(self) -> None:
        """Cancellation via os.killpg must kill both parent and spawned child process."""
        from server.agent.local_script import run_local

        with tempfile.TemporaryDirectory() as tmp:
            child_pid_file = Path(tmp) / "grandchild.pid"
            script_code = (
                "import subprocess, sys, time\n"
                "from pathlib import Path\n"
                f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
                f"Path({str(child_pid_file)!r}).write_text(str(p.pid))\n"
                "print('READY', flush=True)\n"
                "time.sleep(60)\n"
            )
            cancel = threading.Event()

            def _on_line(line: str) -> None:
                if "READY" in line:
                    cancel.set()

            with mock.patch.dict(os.environ, {"ADCREATIVEBUDDY_WORKSPACE": tmp}, clear=False):
                rc, _out, _err, timed_out = run_local(
                    [sys.executable, "-c", script_code],
                    cwd="/workspace",
                    envs={},
                    timeout=30,
                    on_stdout_line=_on_line,
                    cancel_event=cancel,
                    session_id="sess-pg",
                    user_id="tester",
                )

            self.assertFalse(timed_out)
            self.assertNotEqual(rc, 0)
            self.assertTrue(child_pid_file.is_file())
            grandchild_pid = int(child_pid_file.read_text().strip())

            # Wait briefly for OS to reap the killed grandchild
            dead = False
            for _ in range(30):
                try:
                    os.kill(grandchild_pid, 0)
                except ProcessLookupError:
                    dead = True
                    break
                time.sleep(0.05)
            self.assertTrue(dead, f"Grandchild pid {grandchild_pid} survived killpg!")

    def test_find_cli_discovery_and_missing_message(self) -> None:
        from server.agent import local_kernel

        with tempfile.TemporaryDirectory() as tmp:
            js_file = Path(tmp) / "codebuddy-headless.js"
            js_file.write_text("console.log('ok');\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"ADCREATIVEBUDDY_CLI_BIN": str(js_file)}, clear=False):
                cmd = local_kernel.find_cli()
                self.assertEqual(len(cmd), 2)
                self.assertTrue(cmd[0].endswith("node"))
                self.assertEqual(cmd[1], str(js_file))

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ADCREATIVEBUDDY_CLI_BIN", None)
            os.environ.pop("CODEBUDDY_BIN", None)
            with (
                mock.patch("server.agent.local_kernel.shutil.which", return_value=None),
                mock.patch("server.agent.local_kernel._headless_candidates", return_value=[]),
                mock.patch("server.agent.local_kernel.Path.home", return_value=Path("/nonexistent-home-xyz")),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    local_kernel.find_cli()
                self.assertIn("@tencent-ai/codebuddy-code", str(ctx.exception))


class TestLocalUploadsFallback(unittest.TestCase):
    def test_upload_saves_and_serves_locally_without_cos(self) -> None:
        from server.app import app
        from server.routes import uploads as uploads_mod

        with tempfile.TemporaryDirectory() as tmp:
            tmp_uploads = Path(tmp) / "uploads"
            tmp_uploads.mkdir(parents=True, exist_ok=True)
            with (
                mock.patch.dict(os.environ, {"AUTH_DISABLED": "1"}, clear=False),
                mock.patch.object(uploads_mod, "UPLOADS_DIR", tmp_uploads),
                mock.patch.object(uploads_mod, "cos_ready", return_value=False),
            ):
                client = TestClient(app)
                payload = b"\x89PNG\r\n\x1a\nfake-png-bytes"
                resp = client.post(
                    "/api/uploads?filename=hero.png&session_id=sess-local-up",
                    content=payload,
                    headers={"content-type": "image/png"},
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                data = resp.json()
                self.assertTrue(data["ok"])
                self.assertEqual(data["storage"], "local")
                self.assertTrue(data["url"].startswith("/api/uploads/files/"))

                # Serve the locally uploaded file back
                r_get = client.get(data["url"])
                self.assertEqual(r_get.status_code, 200)
                self.assertEqual(r_get.content, payload)

                # Reject metadata sidecar / invalid segments
                self.assertEqual(
                    client.get(data["url"] + ".json").status_code,
                    400,
                )
                self.assertIn(
                    client.get("/api/uploads/files/not-a-date/sid/a.png").status_code,
                    (400, 404),
                )


class TestBugFixRegressions(unittest.TestCase):
    def test_llm_stream_probe_finish_no_unbound_local_error(self) -> None:
        from server.agent.sandbox import SandboxSession
        from server.routes.ags_mcp import _LLMStreamProbe

        sbx = SandboxSession(
            id="sbx-probe",
            chat_session_id="sess-probe",
            user_id="tester",
            user_message_idx=0,
            webhook_token="tok-probe",
            webhook_secret="",
        )
        probe = _LLMStreamProbe(
            sandbox=sbx,
            path="chat/completions",
            request_meta={"model": "gpt-4o", "stream": True},
            started_at=time.time() - 0.1,
        )
        probe.set_response(200, "text/event-stream")
        # Previously raised UnboundLocalError: cannot access local variable 'usage'
        probe.finish()
        self.assertTrue(probe.finished)
        self.assertEqual(probe.status, "partial")
        self.assertEqual(len(sbx.llm_calls), 1)
        self.assertEqual(sbx.llm_calls[0]["status"], "partial")


if __name__ == "__main__":
    unittest.main()

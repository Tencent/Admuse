"""Comprehensive offline unit tests for Tencent Cloud TokenHub unification
and protocol/compatibility audit fixes."""
from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


# Minimal valid 1x1 PNG bytes for offline mocked image responses
_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)

_ALL_KEY_ENVS = (
    "TOKENHUB_API_KEY",
    "TOKENHUB_BASE_URL",
    "TOKENHUB_MODEL",
    "TOKENHUB_VISION_MODEL",
    "TOKENHUB_VISION_API_KEY",
    "TOKENHUB_VISION_BASE_URL",
    "TOKENHUB_IMAGE_MODEL",
    "TOKENHUB_IMAGE_API_KEY",
    "TOKENHUB_IMAGE_BASE_URL",
    "TOKENHUB_TTS_MODEL",
    "TOKENHUB_TTS_API_KEY",
    "TOKENHUB_TTS_BASE_URL",
    "TOKENHUB_HOTSPOT_MODEL",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "OPENAI_MODEL",
    "OPENAI_VISION_MODEL",
    "OPENAI_VISION_API_KEY",
    "OPENAI_VISION_BASE_URL",
    "OPENAI_IMAGE_MODEL",
    "OPENAI_IMAGE_API_KEY",
    "OPENAI_IMAGE_BASE_URL",
    "CODEBUDDY_MODEL",
    "CODEBUDDY_API_KEY",
    "ADCREATIVEBUDDY_IMAGE_API_KEY",
    "ADCREATIVEBUDDY_IMAGE_BASE_URL",
    "ADCREATIVEBUDDY_IMAGE_MODEL",
    "ADCREATIVEBUDDY_TTS_URL",
    "ADCREATIVEBUDDY_TTS_API_KEY",
    "ADCREATIVEBUDDY_TTS_MODEL",
    "FORGE_TTS_URL",
    "FORGE_TTS_API_KEY",
    "FORGE_TTS_MODEL",
    "DR_LLM_API_KEY",
    "DR_LLM_BASE_URL",
    "DR_LLM_MODEL",
    "DR_JUDGE_MODEL",
)


def _clean_env(**overrides: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _ALL_KEY_ENVS}
    env.update(overrides)
    return env


def _load_script_module(rel_path: str, module_name: str):
    full = REPO_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(module_name, full)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    parent_dir = str(full.parent)
    added = False
    if parent_dir not in sys.path:
        sys.path.insert(0, parent_dir)
        added = True
    try:
        spec.loader.exec_module(mod)
    finally:
        if added and parent_dir in sys.path:
            sys.path.remove(parent_dir)
    return mod


class _FakeRequestsResponse:
    def __init__(self, status_code: int = 200, json_data=None, content: bytes = b"", headers=None):
        self.status_code = status_code
        self._json = json_data
        self.content = content
        self.text = json.dumps(json_data) if json_data is not None else content.decode("utf-8", errors="replace")
        self.headers = headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("no json")
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text}")


class _FakeUrlopenResp:
    def __init__(self, data: bytes):
        self._data = data

    def read(self) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestProxySanitization(unittest.TestCase):
    def test_strip_codebuddy_fields_top_level_and_messages(self) -> None:
        from server.routes.ags_mcp import _sanitize_llm_proxy_body

        raw_payload = {
            "model": "hy4",
            "stream": True,
            "extra_vars": {"workspace": "/tmp", "session": "abc"},
            "cache_retention": "5m",
            "messages": [
                {
                    "role": "system",
                    "content": "You are helpful.",
                    "agent": "codebuddy",
                    "conversationRequestId": "req-1",
                },
                {
                    "role": "user",
                    "content": "hello",
                    "agent": "codebuddy",
                    "conversationRequestId": "req-2",
                },
            ],
        }
        cleaned_bytes = _sanitize_llm_proxy_body(
            "chat/completions", json.dumps(raw_payload).encode("utf-8")
        )
        cleaned = json.loads(cleaned_bytes.decode("utf-8"))
        self.assertNotIn("extra_vars", cleaned)
        self.assertNotIn("cache_retention", cleaned)
        self.assertEqual(cleaned["model"], "hy4")
        self.assertTrue(cleaned["stream"])
        for msg in cleaned["messages"]:
            self.assertNotIn("agent", msg)
            self.assertNotIn("conversationRequestId", msg)
            self.assertIn("role", msg)
            self.assertIn("content", msg)

    def test_strip_sensitive_and_codebuddy_headers(self) -> None:
        from server.routes.ags_mcp import _sanitize_llm_proxy_headers

        incoming = {
            "Host": "127.0.0.1:8080",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Authorization": "Bearer ephemeral-turn-token",
            "X-API-Key": "ephemeral-turn-token",
            "X-User-Id": "ephemeral-turn-token",
            "X-CodeBuddy-Session": "cb-123",
            "X-Agent-Id": "agent-99",
            "Content-Length": "999",
            "User-Agent": "codebuddy/2.0",
        }
        out = _sanitize_llm_proxy_headers(incoming, "sk-real-upstream")
        lower_keys = {k.lower() for k in out}
        self.assertEqual(out["Authorization"], "Bearer sk-real-upstream")
        self.assertNotIn("x-user-id", lower_keys)
        self.assertNotIn("x-api-key", lower_keys)
        self.assertNotIn("x-codebuddy-session", lower_keys)
        self.assertNotIn("x-agent-id", lower_keys)
        self.assertNotIn("host", lower_keys)
        self.assertNotIn("content-length", lower_keys)
        self.assertIn("content-type", lower_keys)
        self.assertIn("accept", lower_keys)

    def test_normalize_upstream_error_402_and_int_code(self) -> None:
        from server.routes.ags_mcp import _normalize_upstream_error

        body_402 = json.dumps({"error": {"code": 402001, "message": "model not enabled"}}).encode("utf-8")
        out_402 = json.loads(_normalize_upstream_error(402, body_402, "hy4").decode("utf-8"))
        self.assertEqual(out_402["error"]["code"], "402001")
        self.assertIn("console.cloud.tencent.com/tokenhub", out_402["error"]["message"])
        self.assertIn("hy4", out_402["error"]["message"])

        body_429 = json.dumps({"error": {"code": 429001, "message": "rate limited"}}).encode("utf-8")
        out_429 = json.loads(_normalize_upstream_error(429, body_429, "hy4").decode("utf-8"))
        self.assertIsInstance(out_429["error"]["code"], str)
        self.assertEqual(out_429["error"]["code"], "429001")


class TestSingleKeyResolution(unittest.TestCase):
    def test_single_tokenhub_key_across_all_roles(self) -> None:
        from server.config import (
            DEFAULT_TOKENHUB_BASE_URL,
            resolve_api_key,
            resolve_base_url,
            resolve_role_api_key,
            resolve_role_base_url,
        )

        with (
            mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th-single"), clear=True),
            mock.patch("server.config._read_env_file_map", return_value={}),
        ):
            self.assertEqual(resolve_api_key(), "sk-th-single")
            self.assertEqual(resolve_base_url(), DEFAULT_TOKENHUB_BASE_URL)
            for role in ("agent", "vision", "image", "tts", "hotspot"):
                self.assertEqual(resolve_role_api_key(role), "sk-th-single")
                self.assertEqual(resolve_role_base_url(role), DEFAULT_TOKENHUB_BASE_URL)

    def test_openai_fallback_without_tokenhub(self) -> None:
        from server.config import (
            DEFAULT_OPENAI_BASE_URL,
            resolve_api_key,
            resolve_base_url,
            resolve_role_api_key,
            resolve_role_base_url,
        )

        with (
            mock.patch.dict(os.environ, _clean_env(OPENAI_API_KEY="sk-oa-only"), clear=True),
            mock.patch("server.config._read_env_file_map", return_value={}),
        ):
            self.assertEqual(resolve_api_key(), "sk-oa-only")
            self.assertEqual(resolve_base_url(), DEFAULT_OPENAI_BASE_URL)
            self.assertEqual(resolve_role_api_key("image"), "sk-oa-only")
            self.assertEqual(resolve_role_base_url("image"), DEFAULT_OPENAI_BASE_URL)

        with (
            mock.patch.dict(
                os.environ,
                _clean_env(
                    OPENAI_API_KEY="sk-custom",
                    OPENAI_BASE_URL="https://custom-gw.example.com/v1/",
                ),
                clear=True,
            ),
            mock.patch("server.config._read_env_file_map", return_value={}),
        ):
            self.assertEqual(resolve_base_url(), "https://custom-gw.example.com/v1")
            self.assertEqual(resolve_role_base_url("vision"), "https://custom-gw.example.com/v1")

    def test_hotspot_and_interactive_ad_single_key_and_no_gpt61(self) -> None:
        llm_cfg = _load_script_module(
            ".codebuddy/skills/hotspot-fetch/scripts/llm_config.py", "test_hotspot_llm_cfg"
        )
        judge = _load_script_module(
            ".codebuddy/skills/hotspot-fetch/scripts/hotspot_judge.py", "test_hotspot_judge"
        )
        hmap = _load_script_module(
            ".codebuddy/skills/hotspot-fetch/scripts/hotspot_map.py", "test_hotspot_map"
        )
        hinsight = _load_script_module(
            ".codebuddy/skills/hotspot-fetch/scripts/hotspot_insight.py", "test_hotspot_insight"
        )
        prep = _load_script_module(
            ".codebuddy/skills/interactive-creative-ad/scripts/prepare_input.py", "test_prepare_input"
        )

        with tempfile.TemporaryDirectory() as tmp:
            fake_env_file = Path(tmp) / "no_llm.env"
            with (
                mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th-1"), clear=True),
                mock.patch.object(llm_cfg, "USER_ENV_FILE", fake_env_file),
                mock.patch.object(llm_cfg, "PLATFORM_ENV_FILE", None),
            ):
                base, key, model, source = llm_cfg.resolve()
                self.assertEqual(key, "sk-th-1")
                self.assertEqual(base, "https://tokenhub.tencentmaas.com/v1")
                self.assertEqual(model, "hy4-flash")
                self.assertEqual(source, "tokenhub_env")
                self.assertNotIn("GPT-6.1-Sol", model)

                for rel in (
                    ".codebuddy/skills/hotspot-fetch/scripts/llm_config.py",
                    ".codebuddy/skills/hotspot-fetch/scripts/hotspot_judge.py",
                    ".codebuddy/skills/hotspot-fetch/scripts/hotspot_map.py",
                    ".codebuddy/skills/hotspot-fetch/scripts/hotspot_insight.py",
                ):
                    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
                    self.assertNotIn("GPT-6.1-Sol", text, f"stale model in {rel}")
                self.assertEqual(llm_cfg.DEFAULT_MODEL, "hy4-flash")
                self.assertEqual(llm_cfg.model_name(), "hy4-flash")
                self.assertEqual(judge.llm_config.model_name(), "hy4-flash")
                self.assertEqual(hmap.llm_config.model_name(), "hy4-flash")
                self.assertEqual(hinsight.llm_config.model_name(), "hy4-flash")

                seen_prep = []

                def fake_prep_urlopen(req, timeout=None):
                    seen_prep.append((req.full_url, json.loads(req.data.decode("utf-8"))))
                    return _FakeUrlopenResp(
                        json.dumps({"choices": [{"message": {"content": '{"name":"测试","selling_points":["好"]}'}}]}).encode("utf-8")
                    )

                with (
                    mock.patch.object(prep, "_engine_root", return_value=None),
                    mock.patch("urllib.request.urlopen", side_effect=fake_prep_urlopen),
                ):
                    out_th = prep._llm_extract("测试商品，好用", "测试", "")
                self.assertIsInstance(out_th, dict)
                self.assertEqual(seen_prep[-1][0], "https://tokenhub.tencentmaas.com/v1/chat/completions")
                self.assertEqual(seen_prep[-1][1]["model"], "hy4-flash")

            with (
                mock.patch.dict(os.environ, _clean_env(OPENAI_API_KEY="sk-oa-1"), clear=True),
                mock.patch.object(llm_cfg, "USER_ENV_FILE", fake_env_file),
                mock.patch.object(llm_cfg, "PLATFORM_ENV_FILE", None),
            ):
                base_oa, key_oa, _model_oa, source_oa = llm_cfg.resolve()
                self.assertEqual(key_oa, "sk-oa-1")
                self.assertEqual(base_oa, "https://api.openai.com/v1")
                self.assertEqual(source_oa, "openai_env")

                with (
                    mock.patch.object(prep, "_engine_root", return_value=None),
                    mock.patch("urllib.request.urlopen", side_effect=fake_prep_urlopen),
                ):
                    out_oa = prep._llm_extract("测试商品，好用", "测试", "")
                self.assertIsInstance(out_oa, dict)
                self.assertEqual(seen_prep[-1][0], "https://api.openai.com/v1/chat/completions")
                self.assertEqual(seen_prep[-1][1]["model"], "gpt-4o-mini")


class TestTokenHubImageAdapters(unittest.TestCase):
    def test_normalize_image_size_ratios_and_wxh(self) -> None:
        from server.tools.image_generator import normalize_image_size

        # Hy-Image-3.5
        self.assertEqual(normalize_image_size("1:1", "hy-image-v3.5-preview"), "1536x1536")
        self.assertEqual(normalize_image_size("3:4", "hy-image-v3.5-preview"), "1344x1792")
        self.assertEqual(normalize_image_size("16:9", "hy-image-v3.5-preview"), "1920x1080")
        self.assertEqual(normalize_image_size("2048x2048", "hy-image-v3.5-preview"), "2048x2048")

        # HiDream native 2K presets
        self.assertEqual(normalize_image_size("1:1", "hidream-image-o1-1.5"), "2048x2048")
        self.assertEqual(normalize_image_size("3:4", "hidream-image-o1-1.5"), "1728x2304")
        self.assertEqual(normalize_image_size("16:9", "hidream-image-o1-1.5"), "2560x1440")
        self.assertEqual(normalize_image_size("1024x1024", "hidream-image-o1-1.5"), "2048x2048")

        # Seedream / MiniMax
        self.assertEqual(normalize_image_size("16:9", "seedream-image-v5.5"), "2560x1440")
        self.assertEqual(normalize_image_size("9:16", "minimax-image-h3"), "1440x2560")

        # OpenAI gpt-image-1
        self.assertEqual(normalize_image_size("1:1", "gpt-image-1"), "1024x1024")
        self.assertEqual(normalize_image_size("3:4", "gpt-image-1"), "1024x1536")
        self.assertEqual(normalize_image_size("16:9", "gpt-image-1"), "1536x1024")

    def test_hy_image_v35_sync_with_refs_and_url_download(self) -> None:
        from server.tools.image_generator import generate_image_with_refs

        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            captured["url"] = url
            captured["json"] = json
            captured["timeout"] = timeout
            return _FakeRequestsResponse(
                200,
                json_data={
                    "choices": [
                        {"delta": {"image": {"url": "https://cdn.example.com/hy-result.png"}}}
                    ],
                    "usage": {"total_tokens": 120},
                },
            )

        def fake_get(url, timeout=None, **kwargs):
            captured["download_url"] = url
            return _FakeRequestsResponse(200, content=_PNG_1X1)

        with tempfile.TemporaryDirectory() as tmp:
            ref_img = Path(tmp) / "ref.png"
            ref_img.write_bytes(_PNG_1X1)
            with (
                mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True),
                mock.patch("server.config._read_env_file_map", return_value={}),
                mock.patch("server.tools.image_generator.requests.post", side_effect=fake_post),
                mock.patch("server.tools.image_generator.requests.get", side_effect=fake_get),
            ):
                tmp_path, source_url, mode = generate_image_with_refs(
                    "luxury perfume ad",
                    image_paths=[ref_img],
                    model="hy-image-v3.5-preview",
                    size="3:4",
                )
            try:
                self.assertEqual(captured["url"], "https://tokenhub.tencentmaas.com/v1/wand/hunyuan-image/v35-generation")
                self.assertGreaterEqual(captured["timeout"], 300)
                self.assertEqual(captured["json"]["model"], "hy-image-v3.5-preview")
                self.assertEqual(captured["json"]["size"], "1344x1792")
                content_parts = captured["json"]["messages"][0]["content"]
                self.assertEqual(content_parts[0]["type"], "text")
                self.assertEqual(content_parts[1]["type"], "image_url")
                self.assertTrue(content_parts[1]["image_url"]["url"].startswith("data:image/png;base64,"))
                self.assertEqual(captured["download_url"], "https://cdn.example.com/hy-result.png")
                self.assertEqual(source_url, "https://cdn.example.com/hy-result.png")
                self.assertEqual(tmp_path.read_bytes(), _PNG_1X1)
                self.assertEqual(mode, "image_edit")
            finally:
                tmp_path.unlink(missing_ok=True)

    def test_hidream_t2i_and_auto_edit_i2i(self) -> None:
        from server.tools.image_generator import generate_image_with_refs

        calls = []

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            calls.append((url, json))
            return _FakeRequestsResponse(200, json_data={"data": [{"url": "https://cdn.example.com/hd.png"}]})

        with tempfile.TemporaryDirectory() as tmp:
            ref_img = Path(tmp) / "ref.png"
            ref_img.write_bytes(_PNG_1X1)
            with (
                mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True),
                mock.patch("server.config._read_env_file_map", return_value={}),
                mock.patch("server.tools.image_generator.requests.post", side_effect=fake_post),
                mock.patch(
                    "server.tools.image_generator.requests.get",
                    return_value=_FakeRequestsResponse(200, content=_PNG_1X1),
                ),
            ):
                p1, _u1, m1 = generate_image_with_refs("poster", model="hidream-image-o1-1.5", size="1:1")
                p2, _u2, m2 = generate_image_with_refs(
                    "edit poster",
                    image_paths=[ref_img],
                    model="hidream-image-o1-1.5",
                    size="3:4",
                )
            try:
                self.assertEqual(calls[0][0], "https://tokenhub.tencentmaas.com/v1/wand/hidream-image/images/generations")
                self.assertEqual(calls[0][1]["model"], "hidream-image-o1-1.5")
                self.assertEqual(calls[0][1]["size"], "2048x2048")
                self.assertEqual(m1, "prompt_only")

                self.assertEqual(calls[1][0], "https://tokenhub.tencentmaas.com/v1/wand/hidream-image/images/edits")
                self.assertEqual(calls[1][1]["model"], "hidream-image-o1-1.5-edit")
                self.assertEqual(calls[1][1]["size"], "1728x2304")
                self.assertEqual(len(calls[1][1]["images"]), 1)
                self.assertEqual(m2, "image_edit")
            finally:
                p1.unlink(missing_ok=True)
                p2.unlink(missing_ok=True)

    def test_seedream_and_minimax_adapters(self) -> None:
        from server.tools.image_generator import generate_image_with_refs

        calls = []

        def fake_post(url, headers=None, json=None, timeout=None, **kwargs):
            calls.append((url, json))
            return _FakeRequestsResponse(
                200,
                json_data={"data": [{"b64_json": base64.b64encode(_PNG_1X1).decode("ascii")}]},
            )

        with tempfile.TemporaryDirectory() as tmp:
            ref_img = Path(tmp) / "ref.png"
            ref_img.write_bytes(_PNG_1X1)
            with (
                mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True),
                mock.patch("server.config._read_env_file_map", return_value={}),
                mock.patch("server.tools.image_generator.requests.post", side_effect=fake_post),
            ):
                ps, _us, ms = generate_image_with_refs(
                    "bottle shot",
                    image_paths=[ref_img],
                    model="seedream-image-v5.5",
                    size="16:9",
                )
                pm1, _um1, mm1 = generate_image_with_refs(
                    "hero banner",
                    model="minimax-image-h3",
                    size="1:1",
                )
                pm2, _um2, mm2 = generate_image_with_refs(
                    "restyle hero",
                    image_paths=[ref_img],
                    model="minimax-image-h3",
                    size="3:4",
                )
            try:
                self.assertEqual(calls[0][0], "https://tokenhub.tencentmaas.com/v1/wand/si-image/generation")
                self.assertEqual(calls[0][1]["size"], "2560x1440")
                self.assertEqual(len(calls[0][1]["images"]), 1)
                self.assertEqual(ms, "image_edit")

                self.assertEqual(calls[1][0], "https://tokenhub.tencentmaas.com/v1/wand/minimax-image/generation")
                self.assertEqual(calls[1][1]["aspect_ratio"], "1:1")
                self.assertEqual(calls[1][1]["area"], "2K")
                self.assertNotIn("size", calls[1][1])
                self.assertEqual(mm1, "prompt_only")

                self.assertEqual(calls[2][0], "https://tokenhub.tencentmaas.com/v1/wand/minimax-image/edits")
                self.assertEqual(calls[2][1]["aspect_ratio"], "3:4")
                self.assertEqual(calls[2][1]["area"], "2K")
                self.assertNotIn("size", calls[2][1])
                self.assertIsInstance(calls[2][1]["images"][0], dict)
                self.assertIn("image_url", calls[2][1]["images"][0])
                self.assertEqual(mm2, "image_edit")
            finally:
                ps.unlink(missing_ok=True)
                pm1.unlink(missing_ok=True)
                pm2.unlink(missing_ok=True)

    def test_looks_edit_unsupported_does_not_blacklist_generic_invalid_request(self) -> None:
        from server.tools.image_generator import _looks_edit_unsupported

        class _FakeApiErr(Exception):
            def __init__(self, msg: str, status_code: int = 400):
                super().__init__(msg)
                self.status_code = status_code

        self.assertFalse(
            _looks_edit_unsupported(
                _FakeApiErr('{"error":{"type":"invalid_request_error","message":"safety system rejected prompt"}}', 400)
            )
        )
        self.assertFalse(_looks_edit_unsupported(_FakeApiErr("content policy violation moderation", 400)))
        self.assertTrue(_looks_edit_unsupported(_FakeApiErr("route not found", 404)))
        self.assertTrue(_looks_edit_unsupported(_FakeApiErr("Method Not Allowed", 405)))
        self.assertTrue(_looks_edit_unsupported(_FakeApiErr("model does not support edits", 400)))

    def test_platform_tools_forwards_size_and_supports_all_tokenhub_refs(self) -> None:
        from server.agent import platform_tools

        for m in (
            "hy-image-v3.5-preview",
            "hidream-image-o1-1.5",
            "seedream-image-v5.5",
            "minimax-image-h3",
            "gpt-image-1",
        ):
            self.assertTrue(platform_tools._image_supports_reference(m), f"expected ref support for {m}")
        self.assertFalse(platform_tools._image_supports_reference("dall-e-3"))

        captured_kwargs = {}

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            def fake_gen(*args, **kwargs):
                captured_kwargs.update(kwargs)
                out_file = tmp_dir / "gen_tmp.png"
                out_file.write_bytes(_PNG_1X1)
                return out_file, "https://cdn.example.com/gen.png", "prompt_only"

            sbx = SimpleNamespace(
                chat_session_id="sess-sz",
                session_id="sess-sz",
                user_id="tester",
                preferred_image_model="hy-image-v3.5-preview",
                cancel_event=None,
                emitter=None,
                emit=lambda *a, **kw: None,
            )
            with (
                mock.patch("server.tools.image_generator.generate_image_with_refs", side_effect=fake_gen),
                mock.patch("server.agent.platform_tools.upload_to_cos", side_effect=RuntimeError("no cos")),
                mock.patch("server.agent.platform_tools._session_workspace", return_value=tmp_dir),
            ):
                res = platform_tools._generate_and_upload(
                    prompt="product banner",
                    model="hy-image-v3.5-preview",
                    local_imgs=[],
                    sandbox=sbx,
                    requested_size="16:9",
                )
        self.assertTrue(res["ok"])
        self.assertEqual(captured_kwargs.get("size"), "16:9")


class TestInteractiveAdToolkit(unittest.TestCase):
    def test_toolkit_image_tokenhub_and_openai_gpt_image_omits_response_format(self) -> None:
        tk = _load_script_module(
            ".codebuddy/skills/interactive-creative-ad/scripts/agent_toolkit.py",
            "test_agent_toolkit_img",
        )
        seen = []

        def fake_urlopen(req, timeout=None):
            if isinstance(req, str):
                return _FakeUrlopenResp(_PNG_1X1)
            body = json.loads(req.data.decode("utf-8"))
            seen.append((req.full_url, body))
            if "hunyuan-image/v35-generation" in req.full_url:
                return _FakeUrlopenResp(
                    json.dumps(
                        {"choices": [{"delta": {"image": {"url": "https://cdn.example.com/a.png"}}}]}
                    ).encode("utf-8")
                )
            return _FakeUrlopenResp(
                json.dumps({"data": [{"b64_json": base64.b64encode(_PNG_1X1).decode("ascii")}]}).encode("utf-8")
            )

        with mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True):
            with mock.patch.object(tk.urllib.request, "urlopen", side_effect=fake_urlopen):
                img = tk._generate_image_openai("red sneaker")
            self.assertEqual(img, _PNG_1X1)
            self.assertEqual(seen[-1][0], "https://tokenhub.tencentmaas.com/v1/wand/hunyuan-image/v35-generation")

        with mock.patch.dict(os.environ, _clean_env(OPENAI_API_KEY="sk-oa"), clear=True):
            with mock.patch.object(tk.urllib.request, "urlopen", side_effect=fake_urlopen):
                img2 = tk._generate_image_openai("blue sneaker")
            self.assertEqual(img2, _PNG_1X1)
            self.assertEqual(seen[-1][0], "https://api.openai.com/v1/images/generations")
            self.assertEqual(seen[-1][1]["model"], "gpt-image-1")
            self.assertNotIn("response_format", seen[-1][1])

    def test_toolkit_tts_minimax_fallback_and_openai_without_base_url(self) -> None:
        tk = _load_script_module(
            ".codebuddy/skills/interactive-creative-ad/scripts/agent_toolkit.py",
            "test_agent_toolkit_tts",
        )
        fake_mp3 = b"ID3" + b"\x00" * 500
        seen_urls = []

        def fake_urlopen_minimax(req, timeout=None):
            url = req if isinstance(req, str) else req.full_url
            seen_urls.append(url)
            if url.endswith("/wand/minimax-tts/sync_tts"):
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, io.BytesIO(b""))
            if url.endswith("/wand/minimax-tts/sync-tts"):
                return _FakeUrlopenResp(
                    json.dumps({"data": {"audio": fake_mp3.hex()}}).encode("utf-8")
                )
            return _FakeUrlopenResp(fake_mp3)

        with mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True):
            with mock.patch.object(tk.urllib.request, "urlopen", side_effect=fake_urlopen_minimax):
                audio = tk._synthesize_tts_bytes("限时抢购", "alloy")
            self.assertEqual(audio, fake_mp3)
            self.assertEqual(
                seen_urls,
                [
                    "https://tokenhub.tencentmaas.com/v1/wand/minimax-tts/sync_tts",
                    "https://tokenhub.tencentmaas.com/v1/wand/minimax-tts/sync-tts",
                ],
            )

        seen_oa = []

        def fake_urlopen_oa(req, timeout=None):
            seen_oa.append((req.full_url, json.loads(req.data.decode("utf-8"))))
            return _FakeUrlopenResp(fake_mp3)

        # Setting ONLY OPENAI_API_KEY (without OPENAI_BASE_URL) must NOT skip TTS!
        with mock.patch.dict(os.environ, _clean_env(OPENAI_API_KEY="sk-oa-tts"), clear=True):
            with mock.patch.object(tk.urllib.request, "urlopen", side_effect=fake_urlopen_oa):
                audio_oa = tk._synthesize_tts_bytes("Buy now", "alloy")
            self.assertEqual(audio_oa, fake_mp3)
            self.assertEqual(seen_oa[0][0], "https://api.openai.com/v1/audio/speech")
            self.assertEqual(seen_oa[0][1]["model"], "gpt-4o-mini-tts")

    def test_toolkit_tts_402_surfaces_tokenhub_hint_and_catalog_classifies_audio(self) -> None:
        from server.agent.model_catalog import _classify

        self.assertEqual(_classify("minimax-speech-2.8-turbo"), "audio")
        self.assertEqual(_classify("minimax-music-v3.0"), "audio")
        self.assertEqual(_classify("tenlai-tts-v1.0"), "audio")
        self.assertEqual(_classify("hy-asr-3.0"), "audio")
        self.assertEqual(_classify("hy4"), "llm")
        self.assertEqual(_classify("hy-image-v3.5-preview"), "image")

        tk = _load_script_module(
            ".codebuddy/skills/interactive-creative-ad/scripts/agent_toolkit.py",
            "test_agent_toolkit_tts_402",
        )

        def fake_402(req, timeout=None):
            err_body = json.dumps(
                {"error": {"code": 401007, "message": "No free trial quota"}}
            ).encode("utf-8")
            raise urllib.error.HTTPError(req.full_url, 402, "Payment Required", {}, io.BytesIO(err_body))

        with mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True):
            with mock.patch.object(tk.urllib.request, "urlopen", side_effect=fake_402):
                with self.assertRaises(RuntimeError) as ctx:
                    tk._synthesize_tts_bytes("你好", "alloy")
        self.assertIn("HTTP 402", str(ctx.exception))
        self.assertIn("401007", str(ctx.exception))
        self.assertIn("console.cloud.tencent.com/tokenhub/inference", str(ctx.exception))


class TestMemoryAndKernelSecurity(unittest.TestCase):
    def test_memory_writer_includes_user_message(self) -> None:
        from server.agent import memory

        captured_messages = {}

        class FakeResp:
            choices = [SimpleNamespace(message=SimpleNamespace(content='{"decisions": []}'))]

        class FakeCompletions:
            def create(self, **kwargs):
                captured_messages["messages"] = kwargs["messages"]
                captured_messages["model"] = kwargs["model"]
                return FakeResp()

        class FakeClient:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=FakeCompletions())

        with (
            mock.patch.dict(os.environ, _clean_env(TOKENHUB_API_KEY="sk-th"), clear=True),
            mock.patch("server.config._read_env_file_map", return_value={}),
            mock.patch.object(memory.store, "entries", return_value=[]),
            mock.patch("openai.OpenAI", FakeClient),
        ):
            memory._writer_decisions("alice", "s1", "偏好简约风", "好的，已记住")

        roles = [m["role"] for m in captured_messages["messages"]]
        self.assertIn("user", roles)
        self.assertEqual(roles[-1], "user")
        self.assertEqual(captured_messages["model"], "hy4-flash")

    def test_local_kernel_strips_tokenhub_and_role_secrets(self) -> None:
        from server.agent.local_kernel import sanitized_subprocess_env

        secrets = {
            "TOKENHUB_API_KEY": "sk-th-secret",
            "TOKENHUB_VISION_API_KEY": "sk-th-vis",
            "TOKENHUB_IMAGE_API_KEY": "sk-th-img",
            "TOKENHUB_TTS_API_KEY": "sk-th-tts",
            "CODEBUDDY_API_KEY": "sk-cb-host",
            "ADCREATIVEBUDDY_IMAGE_API_KEY": "sk-img-host",
            "ADCREATIVEBUDDY_TTS_API_KEY": "sk-tts-host",
            "FORGE_TTS_API_KEY": "sk-forge-tts",
            "OPENAI_API_KEY": "sk-oa-host",
        }
        with mock.patch.dict(os.environ, {**secrets, "SAFE_FLAG": "1"}, clear=False):
            clean = sanitized_subprocess_env()
        for k in secrets:
            self.assertNotIn(k, clean, f"secret env {k} leaked to subprocess")
        self.assertEqual(clean.get("SAFE_FLAG"), "1")


if __name__ == "__main__":
    unittest.main()

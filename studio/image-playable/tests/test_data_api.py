"""共享数据只读接口（server/routes/data_api.py）的回归测试。

覆盖：鉴权 fail-closed、路径越界、分页、大文件保护、指纹。
不依赖真实共享盘：用临时目录伪造数据根。
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))


class TestDataApi(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "source"
        (self.root / "04_hot_library" / "2277").mkdir(parents=True)
        (self.root / "04_hot_library" / "2277" / "current").write_text('{"base_date":"20261026"}')
        (self.root / "00_meta").mkdir()
        for i in range(5):
            (self.root / "00_meta" / f"2026110{i}.csv").write_text("a,b\n1,2\n")
        # 超过直读上限的假大文件
        (self.root / "big.bin").write_bytes(b"x" * 64)
        self._env = {k: os.environ.get(k) for k in
                     ("DATA_API_ROOTS", "DATA_API_TOKEN", "DATA_API_INLINE_MAX")}
        os.environ["DATA_API_ROOTS"] = f"source={self.root}"
        os.environ.pop("DATA_API_TOKEN", None)
        os.environ.pop("DATA_API_INLINE_MAX", None)

    def tearDown(self) -> None:
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    # ── 辅助 ──
    def _client(self, host: str = "127.0.0.1"):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from server.routes import data_api

        app = FastAPI()
        app.include_router(data_api.router, prefix="/api/data")
        # TestClient 的 client.host 固定为 testclient，用 scope 覆盖成回环
        return TestClient(app, client=(host, 12345))

    # ── 鉴权 ──
    def test_no_token_allows_loopback_only(self) -> None:
        self.assertEqual(self._client("127.0.0.1").get("/api/data/healthz").status_code, 200)
        blocked = self._client("10.0.0.9").get("/api/data/healthz")
        self.assertEqual(blocked.status_code, 401)

    def test_token_required_when_configured(self) -> None:
        os.environ["DATA_API_TOKEN"] = "s3cret"
        c = self._client("10.0.0.9")
        self.assertEqual(c.get("/api/data/healthz").status_code, 401)
        self.assertEqual(
            c.get("/api/data/healthz", headers={"Authorization": "Bearer s3cret"}).status_code, 200)
        self.assertEqual(
            c.get("/api/data/healthz", headers={"X-Data-Token": "s3cret"}).status_code, 200)
        self.assertEqual(
            c.get("/api/data/healthz", headers={"Authorization": "Bearer wrong"}).status_code, 401)

    # ── 路径安全 ──
    def test_path_traversal_rejected(self) -> None:
        c = self._client()
        for bad in ("/api/data/get/source/../../etc/passwd",
                    "/api/data/get/source/%2e%2e/%2e%2e/etc/passwd",
                    "/api/data/stat/source/..%2f..%2fetc"):
            self.assertIn(c.get(bad).status_code, (403, 404), msg=bad)

    def test_hidden_path_rejected(self) -> None:
        (self.root / ".secret").write_text("x")
        self.assertEqual(self._client().get("/api/data/get/source/.secret").status_code, 403)

    def test_unknown_root(self) -> None:
        self.assertEqual(self._client().get("/api/data/get/nope/a.txt").status_code, 404)

    # ── 读取 ──
    def test_get_small_file(self) -> None:
        r = self._client().get("/api/data/get/source/04_hot_library/2277/current")
        self.assertEqual(r.status_code, 200)
        self.assertIn("20261026", r.text)
        self.assertIn("etag", {k.lower() for k in r.headers})

    def test_large_file_requires_range(self) -> None:
        os.environ["DATA_API_INLINE_MAX"] = "16"
        c = self._client()
        r = c.get("/api/data/get/source/big.bin")
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["bytes"], 64)
        # 带 Range 时放行，并由框架返回 206
        r2 = c.get("/api/data/get/source/big.bin", headers={"Range": "bytes=0-7"})
        self.assertEqual(r2.status_code, 206)
        self.assertEqual(len(r2.content), 8)

    def test_head_returns_metadata_without_body(self) -> None:
        os.environ["DATA_API_INLINE_MAX"] = "16"
        r = self._client().head("/api/data/get/source/big.bin")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.headers["content-length"], "64")
        self.assertEqual(r.content, b"")

    # ── 列举 ──
    def test_list_pagination(self) -> None:
        c = self._client()
        first = c.get("/api/data/list/source/00_meta?limit=2&suffix=.csv").json()
        self.assertEqual(first["count"], 2)
        self.assertTrue(first["truncated"])
        second = c.get("/api/data/list/source/00_meta?limit=2&offset=2&suffix=.csv").json()
        self.assertEqual(second["offset"], 2)
        names = {e["name"] for e in first["entries"]} | {e["name"] for e in second["entries"]}
        self.assertEqual(len(names), 4)

    def test_list_rejects_file(self) -> None:
        self.assertEqual(
            self._client().get("/api/data/list/source/04_hot_library/2277/current").status_code, 404)

    # ── 指纹与清单 ──
    def test_sha256_matches(self) -> None:
        import hashlib
        expected = hashlib.sha256((self.root / "big.bin").read_bytes()).hexdigest()
        r = self._client().get("/api/data/sha256/source/big.bin").json()
        self.assertEqual(r["sha256"], expected)
        self.assertEqual(r["bytes"], 64)

    def test_manifest_depth_and_limit(self) -> None:
        r = self._client().get("/api/data/manifest/source/00_meta?depth=1").json()
        self.assertEqual(r["files"], 5)
        self.assertFalse(r["truncated"])
        small = self._client().get("/api/data/manifest/source/00_meta?depth=1&limit=2").json()
        self.assertTrue(small["truncated"])
        self.assertEqual(small["files"], 2)

    # ── 同步支持 ──
    def test_conditional_get_returns_304(self) -> None:
        c = self._client()
        first = c.get("/api/data/get/source/04_hot_library/2277/current")
        etag = first.headers["etag"]
        again = c.get("/api/data/get/source/04_hot_library/2277/current",
                      headers={"If-None-Match": etag})
        self.assertEqual(again.status_code, 304)
        self.assertEqual(again.content, b"")
        stale = c.get("/api/data/get/source/04_hot_library/2277/current",
                      headers={"If-None-Match": '"nope"'})
        self.assertEqual(stale.status_code, 200)

    def test_changes_lists_only_newer_files(self) -> None:
        c = self._client()
        all_rows = c.get("/api/data/changes/source/00_meta?since_mtime_ns=0&suffix=.csv").json()
        self.assertEqual(all_rows["count"], 5)
        # 用一个远超所有文件的时间戳，应当返回空
        empty = c.get("/api/data/changes/source/00_meta?since_mtime_ns=9999999999999999999").json()
        self.assertEqual(empty["count"], 0)

    def test_pack_streams_tar_with_error_entries(self) -> None:
        import io
        import tarfile

        c = self._client()
        r = c.post("/api/data/pack", json={"refs": [
            "source/04_hot_library/2277/current", "source/nope/missing.json"]})
        self.assertEqual(r.status_code, 200)
        with tarfile.open(fileobj=io.BytesIO(r.content), mode="r") as tar:
            names = tar.getnames()
            self.assertIn("04_hot_library/2277/current", names)
            self.assertIn("source/nope/missing.json.error", names)
            body = tar.extractfile("04_hot_library/2277/current").read().decode()
            self.assertIn("20261026", body)


if __name__ == "__main__":
    unittest.main()

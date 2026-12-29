"""server/routes/creative_assets.py 进度与资产读取接口测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from server.auth import require_user
from server.routes import creative_assets


class TestCreativeAssetsRoute(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        creative_assets._PLATFORM_ROOT_OVERRIDE = str(self.root)

        app = FastAPI()
        app.dependency_overrides[require_user] = lambda: {"username": "tester"}
        app.include_router(creative_assets.router, prefix="/api")
        self.client = TestClient(app)

        self.run_id = "cr20261201-deadbeef"
        self.run_dir = self.root / "creative_derive" / "runs" / self.run_id
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "state.json").write_text(json.dumps({
            "run_id": self.run_id,
            "output_mode": "ad_deliverable",
            "stage": "render",
            "stage_label": "生图进度 1/2",
            "total": 2,
            "done": 1,
            "failed": 0,
            "percent": 75.0,
            "finished": False,
        }), encoding="utf-8")

        img = self.run_dir / "sample.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16)
        outside = self.root / "secret.png"
        outside.write_bytes(b"SECRET")
        (self.run_dir / "assets.json").write_text(json.dumps({
            "a_ok": {"asset_id": "a_ok", "path": str(img)},
            "a_escape": {"asset_id": "a_escape", "path": str(outside)},
        }), encoding="utf-8")

    def tearDown(self) -> None:
        creative_assets._PLATFORM_ROOT_OVERRIDE = None
        self.tmp.cleanup()

    def test_progress_endpoint(self) -> None:
        r = self.client.get(f"/api/creative/runs/{self.run_id}/progress")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["done"], 1)
        self.assertEqual(body["total"], 2)
        self.assertEqual(body["percent"], 75.0)
        self.assertFalse(body["finished"])

    def test_asset_endpoint_and_escape_guard(self) -> None:
        r_ok = self.client.get(f"/api/creative/runs/{self.run_id}/assets/a_ok")
        self.assertEqual(r_ok.status_code, 200)
        self.assertTrue(r_ok.content.startswith(b"\x89PNG"))

        r_esc = self.client.get(f"/api/creative/runs/{self.run_id}/assets/a_escape")
        self.assertEqual(r_esc.status_code, 403)

        r_404 = self.client.get(f"/api/creative/runs/{self.run_id}/assets/a_missing")
        self.assertEqual(r_404.status_code, 404)

        r_bad = self.client.get("/api/creative/runs/bad!id/progress")
        self.assertEqual(r_bad.status_code, 400)


if __name__ == "__main__":
    unittest.main()

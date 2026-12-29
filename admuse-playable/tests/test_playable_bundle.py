#!/usr/bin/env python3
"""Offline unit tests for the standalone admuse-playable bundle."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

BUNDLE_ROOT = Path(__file__).resolve().parent.parent
TOOLKIT_PY = BUNDLE_ROOT / "skills" / "interactive-creative-ad" / "scripts" / "agent_toolkit.py"


class PlayableBundleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _run_toolkit(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(TOOLKIT_PY), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_frontmatter_and_self_containment(self) -> None:
        root_md = (BUNDLE_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(root_md.startswith("---\n"))
        self.assertIn("name: admuse-playable\n", root_md)
        self.assertIn("skills/interactive-creative-ad/SKILL.md", root_md)
        self.assertNotIn("tokenhub_image.py", root_md)

        sub_md = (BUNDLE_ROOT / "skills" / "interactive-creative-ad" / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(sub_md.startswith("---\n"))
        self.assertIn("name: interactive-creative-ad\n", sub_md)
        self.assertNotIn("tokenhub_image.py", sub_md)
        self.assertNotIn("admuse-image-playable", sub_md)

    def test_doctor_cutout_pack_deliver_end_to_end(self) -> None:
        from PIL import Image, ImageDraw

        # 1. doctor
        res_doc = self._run_toolkit("doctor")
        self.assertEqual(res_doc.returncode, 0, res_doc.stderr)
        doc_payload = json.loads(res_doc.stdout)
        self.assertTrue(doc_payload["ok"])
        self.assertTrue(doc_payload["assets_ready"])

        # 2. cutout (white background with centered product box) + --make-after
        work_dir = self.dir / "run_smoke"
        (work_dir / "assets").mkdir(parents=True, exist_ok=True)
        raw_img = self.dir / "raw_product.png"
        canvas = Image.new("RGB", (256, 256), (255, 255, 255))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([64, 48, 192, 208], fill=(210, 75, 45))
        canvas.save(raw_img)

        out_sprite = work_dir / "assets" / "product.png"
        out_after = work_dir / "assets" / "product_after.png"
        res_cut = self._run_toolkit(
            "cutout",
            "--in",
            str(raw_img),
            "--out",
            str(out_sprite),
            "--make-after",
            str(out_after),
        )
        self.assertEqual(res_cut.returncode, 0, res_cut.stderr)
        self.assertTrue(out_sprite.is_file())
        self.assertTrue(out_after.is_file())
        with Image.open(out_sprite) as im:
            self.assertEqual(im.mode, "RGBA")
            self.assertEqual(im.getpixel((0, 0))[3], 0)

        # 3. pack single-file playable.html
        game_js = work_dir / "game.js"
        game_js.write_text(
            """
window.PlayableKit.installGame({
  fullTakeover: true,
  init(k) { k.state.score = 0; },
  draw(k) {
    const ctx = k.ctx;
    ctx.fillStyle = "#FFF8F0";
    ctx.fillRect(0, 0, k.W, k.H);
    if (k.assets && k.assets.product) {
      window.PlayableComponents.drawContainImage(ctx, k.assets.product, k.W * 0.2, k.H * 0.25, k.W * 0.6, k.H * 0.45);
    }
  },
  moves() { return [{ action: "tap" }]; },
  apply(k) { k.addScore(1); },
});
""".strip(),
            encoding="utf-8",
        )

        res_pack = self._run_toolkit(
            "pack",
            "--work-dir",
            str(work_dir),
            "--game-js",
            str(game_js),
            "--product-name",
            "Citrus Spark Coffee",
            "--selling-point",
            "Zero Sugar Refreshing Brew",
            "--action-hint",
            "Tap to brew",
            "--cta",
            "Shop Now",
            "--target-score",
            "3",
            "--orientation",
            "portrait",
            "--lang",
            "en",
        )
        self.assertEqual(res_pack.returncode, 0, res_pack.stderr)
        playable_html = work_dir / "deliver" / "playable.html"
        self.assertTrue(playable_html.is_file())
        html_bytes = playable_html.read_bytes()
        self.assertLess(len(html_bytes), 5 * 1024 * 1024)
        self.assertIn(b"PlayableKit", html_bytes)
        self.assertIn(b"Citrus Spark Coffee", html_bytes)

        # 4. deliver (generates report.html)
        res_del = self._run_toolkit("deliver", "--run-dir", str(work_dir))
        self.assertEqual(res_del.returncode, 0, res_del.stderr)
        self.assertTrue((work_dir / "deliver" / "report.html").is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)

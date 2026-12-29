import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/youtube_intake.py"


class YouTubeIntakeTests(unittest.TestCase):
    def test_host_plan_and_import(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stage = root / "stage"
            stage.mkdir()
            trailer, gameplay, other = "abcdefghijk", "lmnopqrstuv", "12345678901"
            store = root / "store.json"
            store.write_text(json.dumps({"reference_only": True, "developer": "Example Studio",
                                         "videos": [{"video_id": trailer}, {"video_id": "../bad"}]}))
            original = store.read_bytes()

            def cli(*args):
                result = subprocess.run([sys.executable, "-B", str(SCRIPT), "--out", str(root),
                                         "--youtube-search", "Tile Game", "--youtube-videos", "1",
                                         *args], check=True, capture_output=True, timeout=10)
                return json.loads(result.stdout)

            requests = cli()["search_requests"]
            self.assertEqual(len(requests), 3)
            self.assertIn("search_query=", requests[0]["url"])
            (stage / requests[0]["filename"]).write_text("<html>Blocked</html>")
            renderers = [{"videoRenderer": {"videoId": vid, "title": {"runs": [{"text": title}]},
                                            "lengthText": {"simpleText": duration}}}
                         for vid, title, duration in [(other, "Other Game", "0:12"),
                                                     (gameplay, "Tile Game Gameplay", "2:55")]]
            (stage / requests[1]["filename"]).write_text(
                "<script>var ytInitialData = " + json.dumps({"contents": renderers}) + ";</script>")
            plan = cli("--search-dir", str(stage))
            self.assertEqual(plan["query_used"], requests[1]["query"])
            self.assertEqual(len(plan["image_requests"]), 5)
            self.assertEqual({group["video_id"] for group in plan["image_requests"]}, {trailer, gameplay})
            req = plan["metadata_requests"][0]
            (stage / req["filename"]).write_text(json.dumps({"type": "video", "title": "Official trailer"}))
            for group in plan["image_requests"][:3]:
                first, fallback = group["download_options"]
                (stage / first["filename"]).write_text("not an image")
                Image.new("RGB", (4, 4), "red").save(stage / fallback["filename"], format="JPEG")

            result = cli("--search-dir", str(stage), "--media-dir", str(stage))
            self.assertEqual(result["status"], "ok")
            data = json.loads((root / "youtube.json").read_text())
            self.assertFalse(data["video_downloaded"])
            self.assertFalse(data["videos"][0]["identity_verified"])
            self.assertEqual(data["videos"][0]["duration_seconds"], 175)
            self.assertEqual(data["trailers"][0]["title"], "Official trailer")
            self.assertEqual({file["role"] for file in data["files"]},
                             {"trailer_poster", "youtube_thumbnail", "youtube_preview_frame"})
            self.assertTrue(all(len(file["sha256"]) == 64 for file in data["files"]))
            self.assertEqual(store.read_bytes(), original)

    def test_failed_search_never_needs_network(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "store.json").write_text('{"reference_only": true, "videos": []}')
            command = [sys.executable, "-B", str(SCRIPT), "--out", temp, "--youtube-search", "Game",
                       "--search-dir", temp, "--media-dir", temp]
            result = subprocess.run(command, check=True, capture_output=True, timeout=10)
            self.assertEqual(json.loads(result.stdout)["status"], "unavailable")
            self.assertEqual(subprocess.run(command, capture_output=True, timeout=10).returncode, 1)

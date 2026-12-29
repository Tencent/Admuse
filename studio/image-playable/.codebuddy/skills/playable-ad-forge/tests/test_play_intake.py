import base64
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from PIL import Image

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import play_intake

URL = "https://play.google.com/store/apps/details?id=com.example.game&hl=es"
SHOT = "https://play-lh.googleusercontent.com/shot=w300"


class StoreIntakeTests(unittest.TestCase):
    def test_listing_evidence_and_no_overwrite(self):
        body = f"""<meta property="og:title" content="Game – Apps on Google Play">
          <div data-g-id="description"><div>Match tiles</div> to score</div>
          <img alt="Screenshot image" src="{SHOT}">
          <img alt="Screenshot image" src="{SHOT.replace('w300', 'w512')}">
          <video poster="https://i.ytimg.com/vi/abcdefghijk/default.jpg"></video>"""
        pic = io.BytesIO()
        Image.new("RGB", (4, 4), "red").save(pic, "PNG")

        def fake(url, hosts):
            return body.encode() if hosts == {play_intake.PAGE_HOST} else pic.getvalue()

        with tempfile.TemporaryDirectory() as temp, patch.object(play_intake, "fetch", side_effect=fake):
            out = Path(temp)
            result = play_intake.run(URL, out, direct=True)
            self.assertEqual(result["title"], "Game")
            self.assertIn("Match tiles", result["description"])
            self.assertTrue(result["reference_only"])
            self.assertIn("hl=es", result["source_url"])
            self.assertEqual(result["screenshot_urls"], [SHOT])
            self.assertEqual(result["videos"][0]["video_id"], "abcdefghijk")
            self.assertTrue((out / result["files"][0]["path"]).exists())
            self.assertFalse((out / "intake.json").exists())
            with self.assertRaisesRegex(play_intake.IntakeError, "already exists"):
                play_intake.run(URL, out, direct=True)

    def test_host_download_plan_and_offline_import(self):
        icon = "https://play-lh.googleusercontent.com/icon=w300"
        second = "https://play-lh.googleusercontent.com/second=w300"
        with tempfile.TemporaryDirectory() as temp, patch.object(play_intake, "fetch") as fetch:
            root = Path(temp)
            out = root / "intake"
            with self.assertRaisesRegex(play_intake.IntakeError, "download_url"):
                play_intake.run(URL, out)
            listing_plan = play_intake.run(URL, out, plan_only=True)
            self.assertEqual(listing_plan["downloads"], [
                {"url": URL + "&gl=US", "filename": "listing.html"},
            ])
            listing = root / "listing.html"
            listing.write_text(f"""<meta property="og:title" content="Game">
                <meta property="og:image" content="{icon}">
                <img alt="Screenshot image" src="{SHOT}">
                <img alt="Screenshot image" src="{second}">
                <img alt="Screenshot image" src="https://example.invalid/image.png">
                <video poster="https://i.ytimg.com/vi/abcdefghijk/default.jpg"></video>""")
            media_plan = play_intake.run(URL, out, listing_html=listing, plan_only=True)
            self.assertEqual([(item["url"], item["filename"]) for item in media_plan["downloads"]],
                             [(icon, "icon.bin"), (SHOT, "shot-00.bin"), (second, "shot-01.bin")])
            self.assertFalse(out.exists())
            Image.new("RGB", (4, 4), "red").save(root / "shot-00.bin", format="PNG")
            (root / "icon.bin").write_text("<html>error page</html>")
            result = play_intake.run(URL, out, listing_html=listing, media_dir=root)
            self.assertEqual(result["status"], "ok")
            self.assertEqual([item["source_url"] for item in result["files"]], [SHOT])
            self.assertTrue(any(message.startswith("icon:") for message in result["warnings"]))
            self.assertTrue(any(message.startswith("shot-01:") for message in result["warnings"]))
            self.assertEqual(result["videos"][0]["video_id"], "abcdefghijk")
            fetch.assert_not_called()

    def test_v21_combined_play_and_youtube_offline_workflow(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(play_intake, "fetch") as fetch:
            root = Path(temp)
            out = root / "intake"
            listing = root / "play-listing.html"
            listing.write_text(f'<title>Demo Quest</title><img alt="Screenshot image" src="{SHOT}">')
            self.assertEqual(play_intake.run_host(URL, out, plan_only=True)["listing"]["filename"], listing.name)
            args = {"listing_html": listing, "media_dir": root, "youtube_name": "Demo Quest"}
            plan = play_intake.run_host(URL, out, plan_only=True, **args)
            request = plan["search_requests"][0]
            (root / request["filename"]).write_text("var ytInitialData = " + json.dumps(
                {"contents": [{"videoRenderer": {"videoId": "abcdefghijk",
                    "title": {"simpleText": "Demo Quest Gameplay"}}}]}))
            plan = play_intake.run_host(URL, out, plan_only=True, **args)
            self.assertEqual(plan["query_used"], request["query"])
            for group in plan["image_requests"]:
                image = root / group["download_options"][0]["filename"]
                Image.new("RGB", (8, 8)).save(image, format="PNG")
            data = play_intake.run_host(URL, out, **args)
            self.assertEqual(data["status"], "text_only")
            self.assertEqual(data["youtube"]["preview_frame_count"], 3)
            self.assertFalse(data["youtube"]["video_downloaded"])
            self.assertEqual(len(data["files"]), 4)
            self.assertEqual(json.loads((out / "store.json").read_text()), data)
            self.assertFalse((out / "youtube.json").exists())
            fetch.assert_not_called()

    def test_local_sfx_pack_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            payload = b"fixture audio payload"
            item = {"id": "click", "synth_src": "data:audio/mpeg;base64," +
                    base64.b64encode(payload).decode("ascii")}
            listing = root / "sfx.html"
            listing.write_text(f"<script>const ITEMS = {json.dumps([item])};</script>")
            library = root / "library"
            source = "https://example.invalid/sfx/"
            subprocess.run([sys.executable, "-B", str(SKILL / "scripts/synth_audio.py"),
                            "--sfx-pack-file", str(listing), "--sfx-pack-source", source,
                            "--library", str(library)], check=True, capture_output=True, timeout=30)
            self.assertEqual((library / "click.mp3").read_bytes(), payload)
            self.assertEqual(json.loads((library / "catalog.json").read_text())[0]["source_url"], source)

    def test_rejects_nonlisting_urls_and_cross_host_redirect(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(play_intake, "fetch") as fetch:
            for url in (URL.replace("play.google.com", "play.google.com.invalid"),
                        URL + "&id=com.other.game", URL.replace("https:", "http:")):
                with self.assertRaises(play_intake.IntakeError):
                    play_intake.run(url, Path(temp))
            fetch.assert_not_called()
        redirect = play_intake.CheckedRedirect({play_intake.PAGE_HOST})
        with self.assertRaises(play_intake.IntakeError):
            redirect.redirect_request(None, None, 302, "", {}, "https://example.invalid/")

    def test_default_build_only_google_plus_web(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src = root / "src"
            src.mkdir()
            (src / "index.src.html").write_text(
                "<html><head><!-- network:head --></head><body><script></script></body></html>"
            )
            for args, expected in (([], {"google", "web"}), (["--networks", "web"], {"web"})):
                with self.subTest(args=args), tempfile.TemporaryDirectory() as project:
                    work = Path(project)
                    (work / "src").mkdir()
                    (work / "src/index.src.html").write_bytes((src / "index.src.html").read_bytes())
                    subprocess.run([sys.executable, str(SKILL / "scripts/build.py"), project, *args],
                                   check=True, capture_output=True, timeout=30)
                    self.assertEqual({p.name for p in (work / "dist").iterdir()}, expected)
                    if "google" in expected:
                        with zipfile.ZipFile(work / "dist/google" / (work.name + "-google.zip")) as archive:
                            self.assertIn(b"exitapi.js", archive.read("index.html"))
                    self.assertNotIn(b"exitapi.js", (work / "dist/web/index.html").read_bytes())

    def test_build_uses_skill_runtime_unless_project_has_one(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src/index.src.html").write_text(
                "<html><head><!-- network:head --></head><body>"
                "<!-- include: runtime/runtime.js --></body></html>"
            )
            cmd = [sys.executable, str(SKILL / "scripts/build.py"), temp, "--networks", "web"]
            subprocess.run(cmd, check=True, capture_output=True, timeout=30)
            built = root / "dist/web/index.html"
            self.assertIn("PA.net.hasCTA()", built.read_text())
            (root / "runtime").mkdir()
            (root / "runtime/runtime.js").write_text("window.projectRuntime = true;")
            subprocess.run(cmd, check=True, capture_output=True, timeout=30)
            self.assertIn("window.projectRuntime = true;", built.read_text())
            self.assertNotIn("PA.net.hasCTA()", built.read_text())

    def test_build_orientation_is_separate_from_playfield(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "src/index.src.html").write_text(
                "<html><head><!-- network:head --></head><body><script></script></body></html>")
            web_outputs = []
            for mode, google, pangle in (("portrait", "portrait", 1), ("landscape", "landscape", 2),
                                         ("both", "portrait,landscape", 0)):
                subprocess.run([sys.executable, str(SKILL / "scripts/build.py"), temp,
                                "--networks", "web,google,pangle", "--orientation", mode],
                               check=True, capture_output=True, timeout=30)
                with zipfile.ZipFile(root / "dist/google" / (root.name + "-google.zip")) as archive:
                    self.assertIn(f'name="ad.orientation" content="{google}"'.encode(), archive.read("index.html"))
                with zipfile.ZipFile(root / "dist/pangle" / (root.name + "-pangle.zip")) as archive:
                    self.assertEqual(json.loads(archive.read("config.json"))["playable_orientation"], pangle)
                web_outputs.append((root / "dist/web/index.html").read_bytes())
            self.assertEqual(len(set(web_outputs)), 1)
            (root / "qa_bot.py").write_text("# package-only probe: no fail bot\n")
            for mode, ok in (("both", True), ("portrait", False)):
                qa = subprocess.run([sys.executable, str(SKILL / "scripts/qa.py"), temp,
                                     "--targets", "google,pangle", "--only", "fail",
                                     "--orientation", mode], capture_output=True, text=True, timeout=30)
                self.assertEqual(qa.returncode, 0 if ok else 1, qa.stdout + qa.stderr)
                checks = json.loads((root / "qa/report_fail.json").read_text())["checks"]
                self.assertIs(checks["google_orientation_matches"], ok)
                self.assertIs(checks["pangle_orientation_matches"], ok)

    def test_svg_asset_inlines_without_mime_error(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "src").mkdir()
            (root / "assets/web").mkdir(parents=True)
            (root / "assets/web/bg.svg").write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"></svg>')
            (root / "src/index.src.html").write_text(
                '<html><head><!-- network:head --></head><body><script>window.BG="{{bg.svg}}";</script></body></html>')
            subprocess.run([sys.executable, str(SKILL / "scripts/build.py"), temp, "--networks", "web"],
                           check=True, capture_output=True, timeout=30)
            built = (root / "dist/web/index.html").read_text()
            self.assertIn("data:image/svg+xml;base64,", built)


if __name__ == "__main__":
    unittest.main()

"""Exercise production import, fallback isolation and playback with local audio fixtures."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path


SKILL = Path(__file__).resolve().parents[1]


class AudioSelectionTests(unittest.TestCase):
    def setUp(self):
        project = tempfile.TemporaryDirectory()
        self.addCleanup(project.cleanup)
        self.root = Path(project.name)
        (self.root / "assets/raw").mkdir(parents=True)
        (self.root / "src").mkdir()

    def write_json(self, path, value):
        (self.root / path).write_text(json.dumps(value), encoding="utf-8")

    def script(self, name, *args, status=0):
        result = subprocess.run([sys.executable, str(SKILL / "scripts" / name), str(self.root), *args],
                                capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def fixture(self):
        bed = self.root / "assets/raw/cleared.wav"
        with wave.open(str(bed), "wb") as track:
            track.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            track.writeframes((b"\x20\x01" * 20 + b"\xe0\xfe" * 20) * 400)
        self.write_json("assets/manifest.json", {"audio": [
            {"name": "bed", "src": "assets/raw/cleared.wav"}, {"name": "cue", "src": "assets/raw/cue.wav"},
        ]})
        ledger = {"tracks": [
            {"name": "bed", "kind": "music", "use": "match", "probe": "active", "origin": "licensed",
             "title": "Local test fixture", "author": "Test",
             "source_url": "https://example.invalid/bed", "license": "CC0-1.0",
             "license_url": "https://creativecommons.org/publicdomain/zero/1.0/", "edits": "Encoded only"},
            {"name": "cue", "kind": "sfx", "use": "selection", "probe": "active", "origin": "synthesized",
             "fallback_reason": "No licensed match in fixture"},
        ]}
        self.write_json("assets/audio_sources.json", ledger)
        self.write_json("assets/audio_spec.json", {"sfx": [{"name": "cue", "recipe": "tap"}]})
        index = self.root / "src/index.src.html"
        index.write_text("""<html><head><!-- network:head --></head><body><canvas id="c"></canvas>
<script>window.GAME_CFG={music:'bed',sounds:{bed:'{{bed.mp3}}',cue:'{{cue.mp3}}'}};</script>
<!-- include: runtime/runtime.js -->
<script>
  let score=0;
  PA.boot(GAME_CFG,{
    init(){PA.session.reset(() => {PA.emit("result",{result:"win"}); PA.emit("endcard");});},
    draw(){},update(){},
    onDown(){if(PA.session.ended)return; PA.session.start(); PA.audio.play('cue'); if(++score===3)PA.session.win();},
    qa(){return {progress:score};}
  });
</script></body></html>""", encoding="utf-8")
        (self.root / "qa_bot.py").write_text(
            "# Space real actions so Chromium can decode audio before this short round ends.\n"
            "def active(snap, t):\n"
            "    return {'tap_rel': (.5, .5)} if t > .4 + 1.6 * snap['progress'] else None\n",
            encoding="utf-8")
        return bed, ledger

    def test_selected_bgm_survives_sfx_fallback_and_plays(self):
        bed, _ = self.fixture()
        original = bed.read_bytes()
        self.write_json("overwrite.json", {"music": [{"name": "bed", "recipe": "arcade"}]})
        self.assertIn("fallback cues", self.script("synth_audio.py", "--spec",
                      str(self.root / "overwrite.json"), status=2))
        self.script("synth_audio.py")
        self.assertEqual(original, bed.read_bytes())
        manifest = json.loads((self.root / "assets/manifest.json").read_text())
        self.assertEqual(manifest["audio"][0]["src"], "assets/raw/cleared.wav")
        self.assertEqual(manifest["audio"][1]["src"], "assets/raw/synthesized/cue.wav")
        self.script("prep_assets.py")
        self.script("build.py")
        self.script("qa.py", "--require-bgm", "--only", "hook,active", "--speed", "3", "--timeout", "8")
        report = json.loads((self.root / "qa/report_active+hook.json").read_text())
        self.assertTrue(report["checks"]["selected_audio_bed_plays_active"])
        self.assertTrue(report["checks"]["selected_bgm_starts_during_play"])
        self.assertTrue(report["checks"]["selected_audio_cue_plays_active"])
        self.assertFalse(report["runs"]["hook"]["motion_detected"])
        self.assertNotIn("hook_moves_without_input", report["checks"])
        source = self.root / "dist/web/index.html"
        html = source.read_text()
        source.write_text(re.sub(r"(cue:')data:audio/mpeg;base64,[^']+", r"\1data:audio/mpeg;base64,AA==", html))
        self.script("qa.py", "--require-audio", "--only", "hook,active", "--speed", "3", "--timeout", "8", status=1)
        report = json.loads((self.root / "qa/report_active+hook.json").read_text())
        self.assertFalse(report["checks"]["selected_audio_embedded"])
        bed.write_bytes(original + b"changed")
        self.assertIn("rerun prep_assets.py", self.script("build.py", status=1))

    def test_strict_bgm_rejects_music_that_only_starts_on_ending(self):
        self.fixture()
        index = self.root / "src/index.src.html"
        index.write_text(index.read_text().replace("music:'bed',", "").replace(
            'PA.emit("endcard");', 'PA.emit("endcard"); PA.audio.setMusic("bed"); PA.audio.startMusic();'))
        self.script("synth_audio.py")
        self.script("prep_assets.py")
        self.script("build.py", "--networks", "web")
        self.script("qa.py", "--require-bgm", "--only", "hook,active", "--speed", "3", "--timeout", "8", status=1)
        checks = json.loads((self.root / "qa/report_active+hook.json").read_text())["checks"]
        self.assertTrue(checks["selected_audio_bed_plays_active"])
        self.assertFalse(checks["selected_bgm_starts_during_play"])

    def test_template_builds_silently_without_placeholder_audio(self):
        template = SKILL / "assets/template"
        shutil.copytree(template, self.root, dirs_exist_ok=True)
        font = SKILL / "assets/fonts/fredoka/Fredoka-Bold.woff2"
        subprocess.run([sys.executable, str(template / "make_placeholders.py"), str(self.root),
                        "--font", str(font)], check=True, capture_output=True, timeout=30)
        manifest = json.loads((self.root / "assets/manifest.json").read_text())
        self.assertEqual(manifest["audio"], [])
        self.assertFalse(list((self.root / "assets/raw").glob("*.mp3")))
        self.assertFalse(list((self.root / "assets/raw").glob("*.wav")))
        # Use the shipped WOFF2 unchanged so this smoke test doesn't require the optional subsetter.
        manifest["fonts"] = []
        self.write_json("assets/manifest.json", manifest)
        self.write_json("assets/audio_sources.json", {"tracks": [], "music_omission": "Brief requires silence"})
        self.script("prep_assets.py")
        shutil.copyfile(font, self.root / "assets/web/font.woff2")
        self.script("build.py", "--networks", "web")
        self.assertNotIn("data:audio/", (self.root / "dist/web/index.html").read_text())
        self.assertIn("needs a selected music track", self.script(
            "qa.py", "--require-bgm", "--only", "hook,active", status=2))
        self.script("qa.py", "--require-audio", "--only", "hook,active,fail", "--speed", "2", "--timeout", "16")
        checks = json.loads((self.root / "qa/report_active+fail+hook.json").read_text())["checks"]
        self.assertTrue(checks["active_wins"])
        self.assertTrue(checks["fail_path_loses"])

    def test_cc_by_needs_distributed_attribution(self):
        _, ledger = self.fixture()
        ledger["tracks"][0]["license"] = "CC-BY-4.0"
        self.write_json("assets/audio_sources.json", ledger)
        self.assertIn("attribution accompanies", self.script("prep_assets.py", status=1))

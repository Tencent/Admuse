"""Local QA regression probes; no source recordings, generated assets or external APIs."""
import json
import base64
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

from playwright.sync_api import sync_playwright


SKILL = Path(__file__).resolve().parents[1]
RUNTIME = (SKILL / "assets/runtime/runtime.js").read_text(encoding="utf-8")
GAME = """
let score = 0;
PA.boot(window.GAME_CFG, {
  init() {
    PA.session.reset(reason => {
      PA.emit("result", {result: reason === "win" ? "win" : "fail"});
      PA.emit("endcard");
    });
  },
  draw() {}, update() {},
  onDown(x) {
    if (PA.session.ended) return;
    if (!PA.session.active) PA.session.start();
    if (x >= 360) PA.session.fail();
    else if (++score === 2) PA.session.win();
  },
  qa() { return {progress: score}; },
});
"""
BOT = """
ACTIVE_LENGTH = (0, 5)
def active(snap, t):
    return {"tap_rel": (0.25, 0.5)} if t > 0.35 else None
def fail(snap, t):
    return {"tap_rel": (0.75, 0.5)} if t > 0.35 else None
"""


class RsiTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.bot = self.project / "qa_bot.py"
        self.bot.write_text(BOT, encoding="utf-8")

    def write_html(self, net, *, call_host=True, auto=False, first_tap_win=False, has_store=True):
        folder = self.project / "dist" / net
        folder.mkdir(parents=True, exist_ok=True)
        cfg_data = {"store": {"android": "https://example.invalid/game"} if has_store else {}}
        if auto:
            cfg_data["autoRedirectNetworks"] = [net]
        cfg = json.dumps(cfg_data)
        override = "" if call_host else "window.FbPlayableAd.onCTAClick = () => {};"
        game = GAME.replace("++score === 2", "++score === 1") if first_tap_win else GAME
        (folder / "index.html").write_text(
            '<!doctype html><meta charset="utf-8"><canvas id="c"></canvas>'
            f'<script>window.NETWORK={json.dumps(net)}; window.GAME_CFG={cfg};{override}</script>'
            f"<script>{RUNTIME}</script><script>{game}</script>", encoding="utf-8")
        # Build.py normally writes packages; create the same on-disk contract for the probes.
        if net == "meta":
            import zipfile
            with zipfile.ZipFile(folder / f"{self.project.name}-meta.zip", "w") as archive:
                archive.write(folder / "index.html", "index.html")

    def qa(self, *args, status=0, env=None):
        result = subprocess.run(
            [sys.executable, str(SKILL / "scripts/qa.py"), str(self.project),
             "--speed", "6", "--timeout", "6", *args],
            capture_output=True, text=True, timeout=60, env=env,
        )
        self.assertEqual(result.returncode, status, result.stdout + result.stderr)
        return result

    def report(self, suffix):
        return json.loads((self.project / "qa" / f"report_{suffix}.json").read_text())

    def profile_report(self, result, profile):
        prefix = f"QA report ({profile}): "
        name, = [line[len(prefix):] for line in result.stdout.splitlines() if line.startswith(prefix)]
        path = self.project / name
        report = json.loads(path.read_text())
        self.assertEqual(report["profile"], profile)
        self.assertEqual(self.project / report["evidence_dir"], path.parent)
        return report, path.parent

    def test_iteration_scopes_work_and_preserves_delivery_evidence(self):
        self.write_html("web")
        self.write_html("meta")
        # A stale unrelated package in dist cannot force a Web iteration to run network checks.
        (self.project / "dist/meta/index.html").write_text("stale network build")
        qa_dir = self.project / "qa"
        qa_dir.mkdir()
        (qa_dir / "report.json").write_text("previous report")
        (qa_dir / "story_selected.png").write_bytes(b"previous image")
        self.bot.write_text(BOT + """
STORYBOARD = [("selected", {"time": .16}), ("other", {"time": .24}),
              ("missing", {"event": "never_emitted"})]
""")
        result = self.qa("--profile", "iterate")
        report, first_dir = self.profile_report(result, "iterate")
        self.assertEqual(report["targets"], ["web"])
        self.assertEqual(set(report["runs"]), {"active"})
        self.assertTrue(report["passed"])

        result = self.qa("--profile", "iterate", "--touch", "--only", "active,story",
                         "--story-frames", "selected")
        report, second_dir = self.profile_report(result, "iterate")
        self.assertNotEqual(first_dir, second_dir)
        self.assertTrue(report["touch_input"])
        self.assertTrue(report["checks"]["active_story_captured"])
        self.assertEqual(report["runs"]["active"]["storyboard_frames"], ["selected"])
        self.assertTrue((second_dir / "story_selected.png").is_file())
        self.assertFalse((second_dir / "view_iphone_se.png").exists())
        self.assertEqual((qa_dir / "story_selected.png").read_bytes(), b"previous image")
        self.assertEqual((qa_dir / "report.json").read_text(), "previous report")

        result = self.qa("--profile", "iterate", "--only", "active,story",
                         "--story-frames", "missing", status=1)
        report, _ = self.profile_report(result, "iterate")
        self.assertFalse(report["checks"]["active_story_captured"])
        self.assertFalse(report["passed"])

    def test_profiles_reject_vacuous_or_mislabeled_runs(self):
        self.write_html("web")
        result = self.qa("--profile", "delivery", "--only", "active", status=2)
        self.assertIn("runs the full suite", result.stderr)
        result = self.qa("--profile", "iterate", "--require-reconstruction", status=2)
        self.assertIn("full reconstruction and motion gates", result.stderr)
        result = self.qa("--profile", "iterate", "--only", "timeout", status=2)
        self.assertIn("callable qa_bot.timeout", result.stderr)
        result = self.qa("--profile", "iterate", "--only", "story", status=2)
        self.assertIn("selected idle, active or fail routes", result.stderr)
        result = self.qa("--profile", "iterate", "--only", "gate", status=2)
        self.assertIn("gated container in --targets", result.stderr)
        self.assertFalse((self.project / "qa").exists())

    def test_default_web_endings_and_language(self):
        self.write_html("web")
        self.qa("--targets", "web", "--only", "active,fail,i18n", "--require-fail")
        report = self.report("active+fail+i18n")
        self.assertTrue(report["checks"]["active_calls_terminal_cta"])
        self.assertTrue(report["checks"]["fail_path_loses"])
        self.assertTrue(report["checks"]["i18n_url_over_host"])
        self.assertTrue(report["checks"]["i18n_device_zh_defaults_en"])
        self.assertEqual(report["runs"]["i18n"]["results"]["url_zh_hk"]["lang"], "en")
        self.assertTrue(report["artifacts_sha256"]["dist/web/index.html"])

    def test_scoring_route_checks_progress_and_cta_without_requiring_victory(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        fixture = html.read_text().replace('reason === "win" ? "win" : "fail"', '"score"')
        fixture = fixture.replace('else if (++score === 2) PA.session.win();', '''
        else {
          score++;
          PA.emit("paired", {score});
          PA.session.success();
        }''')
        html.write_text(fixture)
        bot = BOT + '\nACTIVE_EXPECT = {"event": "paired", "data": {"score": 3}, "result": "score"}\n'
        self.bot.write_text(bot)
        self.qa("--only", "active", "--targets", "web")
        checks = self.report("active")["checks"]
        self.assertTrue(checks["active_core_event"])
        self.assertTrue(checks["active_core_progress"])
        self.assertTrue(checks["active_matches_expected_result"])
        self.assertTrue(checks["active_calls_terminal_cta"])
        self.assertNotIn("active_wins", checks)
        self.bot.write_text(bot + "\nfail = active\n")
        self.qa("--only", "active,fail", "--targets", "web", "--require-fail", status=1)
        self.assertFalse(self.report("active+fail")["checks"]["fail_path_counts_real_failures"])
        self.bot.write_text(bot.replace('"paired"', '"unobserved"'))
        self.qa("--only", "active", "--targets", "web", status=1)
        self.assertFalse(self.report("active")["checks"]["active_core_event"])

    def test_custom_layout_with_hud_or_left_download_and_input_filter(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        bg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" width="8" height="8">'
                              b'<rect width="8" height="8" fill="#345"/></svg>').decode()
        cfg = json.dumps({"hintAfter": False, "reconstruction": True, "guideKind": "none",
                          "background": "bg", "images": {"bg": f"data:image/svg+xml;base64,{bg}"}})
        fixture = html.read_text().replace('"store":', cfg[1:-1] + ', "store":', 1)
        fixture = fixture.replace("draw() {}, update() {},", """
        layoutViewport({width, height, hasCTA}) {
          const w = hasCTA && width > height ? 90 : 0;
          return {game:{x:w,y:0,w:width-w,h:height}, card:w ? {x:4,y:18,w:w-8,h:64} : null};
        },
        acceptsPointer(x, y) { return x < 340 && y > 320; },
        drawDownloadCard(c, r) {
          const button = {x:r.x+6,y:r.y+22,w:r.w-12,h:30};
          PA.draw.button(c, button.x, button.y, button.w, button.h, PA.t("cta"));
          return button;
        },
        draw(c) {
          if (!PA.layout.card && PA.net.hasCTA())
            PA.draw.button(c, 410, 15, 290, 76, PA.t("cta"), () => PA.net.cta(), {isCTA:true});
        },
        update() {
          if (!PA.input.touched && PA.idle().timeout && !PA.session.ended) {
            PA.session.ended=true; PA.emit("endcard");
          }
        },""")
        html.write_text(fixture)
        self.qa("--only", "shots,cta", "--targets", "web")
        checks = self.report("cta+shots")["checks"]
        self.assertTrue(checks["reconstruction_iphone_se_single_download"])
        self.assertTrue(checks["reconstruction_landscape_background"])
        self.assertTrue(checks["reconstruction_landscape_card_hit"])
        self.assertTrue(checks["cta_web_single_download_entry"])
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 375, "height": 667}, has_touch=True)
            page.goto(html.as_uri())
            page.wait_for_function("PA.ctaRegions().length === 1")
            page.touchscreen.tap(275, 340)
            self.assertTrue(page.evaluate("PA.audio.ctx === null && !PA.input.touched"))
            page.touchscreen.tap(135, 340)
            self.assertTrue(page.evaluate("PA.input.touched && !!PA.audio.ctx && !PA.idle().hint"))
            page.set_viewport_size({"width": 880, "height": 400})
            page.wait_for_function("PA.layout.card?.x === 4 && PA.ctaRegions().length === 1")
            self.assertEqual(page.evaluate("PA.ctaRegions()[0]"), {"x": 10, "y": 40, "w": 70, "h": 30})
            page.touchscreen.tap(22, 24)  # card art, outside the visible button
            self.assertEqual(page.evaluate("PA.input.taps"), 1)
            self.assertEqual(page.evaluate("window.__qa().progress"), 1)
            browser.close()
        html.write_text(fixture.replace('"background": "bg"', '"background": "missing"'))
        self.qa("--only", "shots", "--targets", "web", status=1)
        self.assertFalse(self.report("shots")["checks"]["reconstruction_landscape_background"])

    def test_explicit_timeout_route_preserves_ending_timing(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        fixture = html.read_text().replace('reason === "win" ? "win" : "fail"',
                                          'reason === "successes" ? "win" : "close"').replace(
            "if (x >= 360) PA.session.fail();\n    else if (++score === 2) PA.session.win();",
            "if (x >= 480) PA.session.fail();\n    else if (x < 240) { ++score; PA.session.success(); }")
        html.write_text(fixture)
        self.bot.write_text("""
def active(snap, t): return {"tap_rel": (.2, .5)} if t > .4 else None
def fail(snap, t): return {"tap_rel": (.8, .5)} if t > .4 else None
def timeout(snap, t): return {"tap_rel": (.5, .5)} if .4 < t < 1 else None
""")
        self.qa("--only", "active,fail,timeout", "--timeout", "36", "--require-fail", "--require-timeout")
        report = self.report("active+fail+timeout")
        for route, reason in (("active", "successes"), ("fail", "fails"), ("timeout", "time")):
            data = next(e["data"] for e in report["runs"][route]["events"] if e["name"] == "sessionEnd")
            self.assertEqual(data["reason"], reason)
            self.assertTrue(report["checks"][f"{route}_terminal_cta_timing"])
            if route != "timeout":
                self.assertEqual(data[reason], 3)
        html.write_text(fixture.replace('"store":', '"timeoutRedirectDelay": 0, "store":', 1))
        self.qa("--only", "timeout", "--timeout", "36", "--require-timeout", status=1)
        self.assertFalse(self.report("timeout")["checks"]["timeout_terminal_cta_timing"])

    def test_optional_locale_aliases_and_placeholder_coverage(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        fixture = html.read_text()
        phrases = {
            "en": "Score {n}", "es": "Puntuación {n}", "pt": "Pontuação {n}",
            "ja": "スコア {n}", "ko": "점수 {n}", "de": "Punktestand {n}", "fr": "Score : {n}",
            "zh-Hant": "分數 {n}", "zh-Hant-HK": "得分 {n}",
        }

        def write_copy():
            dictionary = {locale: {"hud": value} for locale, value in phrases.items()}
            html.write_text(fixture.replace('"store":',
                                            f'"i18n": {json.dumps(dictionary)}, "store":', 1))

        write_copy()
        self.qa("--only", "i18n", "--targets", "web")
        results = self.report("i18n")["runs"]["i18n"]["results"]
        for label, locale, cta in (
            ("ja", "ja", "今すぐダウンロード"), ("ko", "ko", "지금 다운로드"),
            ("de", "de", "JETZT HERUNTERLADEN"), ("fr", "fr", "TÉLÉCHARGER MAINTENANT"),
            ("zh_hk", "zh-Hant-HK", "立即下載"), ("zh_tw", "zh-Hant", "立即下載"),
        ):
            self.assertEqual((results[f"url_{label}"]["lang"], results[f"url_{label}"]["cta"]), (locale, cta))
        phrases["fr"] = "Score"
        write_copy()
        self.qa("--only", "i18n", "--targets", "web", status=1)
        coverage = self.report("i18n")["runs"]["i18n"]["completeness"]
        self.assertEqual(coverage["fr"]["missing_or_invalid"], ["hud"])

    def test_download_only_controls_and_missing_sandbox_tmp(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        fixture = (html.read_text().replace('"store":', '"mute": "bl", "store":', 1)
                   .replace('"android": "https://example.invalid/game"',
                            '"android": "https://example.invalid/game", '
                            '"ios": "https://apps.apple.com/us/app/id123456789"'))
        fixture = fixture.replace(
            "draw() {}, update() {},", """
            draw(c) {
              if (!PA.session.ended) PA.draw.ctaPill(c, 55, 55, 200, 55);
              else PA.drawEndCard(c, {title: "Done", replay: () => {score = 0;}});
            },
            update() { if (PA.realTime > 4 && !PA.session.ended) {score = 3; PA.session.win();} },
            """,
        ).replace("return {progress: score};",
                  'return {progress: score, phase: PA.session.ended ? "end" : "play", '
                  'cta: PA.toClient(PA.view.w / 2, PA.view.safe.top + '
                  '(PA.view.h - PA.view.safe.top - PA.view.safe.bottom) * .76 + 58)};')
        html.write_text(fixture)
        env = {**os.environ, "TMPDIR": str(self.project / "missing" / ".runtime")}
        self.qa("--only", "controls,cta", "--targets", "web", env=env)
        report = self.report("controls+cta")
        self.assertTrue(report["checks"]["no_mute_or_replay_controls"])
        self.assertTrue(report["checks"]["cta_web_endcard_calls_window.open"])
        self.assertTrue(report["checks"]["cta_web_preserves_end_state"])
        self.assertTrue(report["checks"]["cta_web_same_store_same_page"])
        for device in ("android", "iphone", "ipad_desktop_mode"):
            self.assertTrue(report["checks"][f"cta_web_{device}_same_store_same_page"])
        self.qa("--only", "shots", "--targets", "web", status=1)
        self.assertFalse(self.report("shots")["checks"]["reconstruction_iphone_se_persistent_download_layout"])
        html.write_text(fixture + '<button aria-label="Play Again">Restart</button>'
                        '<svg role="img" width="12" height="12"><title>Speaker</title></svg>')
        self.qa("--only", "controls", "--targets", "web", status=1)
        self.assertFalse(self.report("controls")["checks"]["no_mute_or_replay_controls"])
        self.assertIn("Speaker", self.report("controls")["runs"]["controls"]["opening"]["dom"])

    def test_strict_reconstruction_cannot_omit_required_checks(self):
        self.write_html("web")
        result = self.qa("--only", "active", "--require-reconstruction", status=2)
        self.assertIn("needs hook, active, shots, controls and cta checks", result.stderr)
        result = self.qa("--only", "hook,active,shots,controls,cta", "--require-reconstruction", status=2)
        self.assertIn("needs ACTIVE_EXPECT.event", result.stderr)
        self.bot.write_text(BOT + '\nACTIVE_EXPECT = {"event":"merged"}\n')
        result = self.qa("--only", "hook,active,idle,shots,controls,cta", "--require-reconstruction",
                         "--require-motion-evidence", status=2)
        self.assertIn("motion coverage needs opening, action, background and outcome", result.stderr)

    def test_required_fail_cannot_be_omitted(self):
        self.write_html("web")
        self.bot.write_text(BOT.split("def fail")[0], encoding="utf-8")
        result = self.qa("--only", "active,fail", "--require-fail", status=2)
        self.assertIn("callable qa_bot.fail", result.stderr)

    def test_preview_without_store_does_not_claim_cta_verification(self):
        self.write_html("web", has_store=False)
        self.qa("--only", "cta", "--targets", "web")
        report = self.report("cta")
        self.assertEqual(report["runs"]["cta_web"]["skipped"], "no_store_url_for_test_device")
        self.assertNotIn("cta_web_endcard_calls_window.open", report["checks"])

    def test_auto_cta_requires_actual_host_call(self):
        self.write_html("web")
        for call_host in (True, False):
            with self.subTest(call_host=call_host):
                self.write_html("meta", call_host=call_host, auto=True)
                self.qa("--only", "active,fail", "--targets", "meta", "--auto-cta", "meta",
                        "--require-fail", status=0 if call_host else 1)
                report = self.report("active+fail")
                self.assertIs(report["checks"]["active_meta_calls_terminal_cta"], call_host)
                self.assertIs(report["checks"]["fail_meta_calls_terminal_cta"], call_host)

    def write_web_cta_fixture(self):
        self.write_html("web", auto=True)
        html = self.project / "dist/web/index.html"
        fixture = (html.read_text().replace('"store":', '"downloadCard": {}, "store":', 1)
                   .replace("draw() {}, update() {},", """
            draw() {},
            update() { if (PA.realTime > 4 && !PA.session.ended) PA.session.win(); },
            """))
        html.write_text(fixture)
        return html

    def test_web_manual_and_terminal_cta_reject_new_context(self):
        html = self.write_web_cta_fixture()
        fixture = html.read_text()
        self.qa("--only", "active,cta", "--targets", "web")
        for expression in ('window.open(url)', 'window.open(url, "_blank")', 'window.open(url, "_black")'):
            with self.subTest(expression=expression):
                html.write_text(fixture.replace('window.open(url, "_self")', expression))
                self.qa("--only", "active,cta", "--targets", "web", status=1)
                checks = self.report("active+cta")["checks"]
                self.assertFalse(checks["active_terminal_store_same_page"])
                self.assertFalse(checks["cta_web_same_store_same_page"])

    def test_web_store_cta_navigates_the_existing_page(self):
        html = self.write_web_cta_fixture()
        store = "https://example.invalid/game"
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            ctx = browser.new_context(viewport={"width": 405, "height": 720}, has_touch=True)
            ctx.route(store, lambda route: route.fulfill(status=200, body="mock store"))
            page = ctx.new_page()
            page.goto(html.as_uri())
            page.wait_for_function("PA.pillRect", timeout=3000)
            pill = page.evaluate("PA.pillRect")
            page.touchscreen.tap(pill["x"], pill["y"])
            page.wait_for_url(store, timeout=3000)
            self.assertEqual(ctx.pages, [page])
            self.assertEqual(page.locator("body").inner_text(), "mock store")
            browser.close()

    def test_auto_cta_does_not_bypass_first_tap_guard(self):
        self.write_html("web")
        self.write_html("applovin", auto=True, first_tap_win=True)
        self.qa("--only", "active", "--targets", "applovin", "--auto-cta", "applovin", status=1)
        active = self.report("active")["runs"]["active_applovin"]
        self.assertEqual(active["result"], "win")
        self.assertIsNotNone(active["endcard_at"])
        self.assertNotIn("mraid.open", active["calls"])
        self.assertIn("ctaHeld", [event["name"] for event in active["events"]])

    def test_stale_zip_does_not_pass_for_changed_html(self):
        self.write_html("web")
        self.write_html("meta")
        with (self.project / "dist/meta/index.html").open("a", encoding="utf-8") as html:
            html.write("<!-- rebuilt -->")
        self.qa("--only", "active", "--targets", "meta", status=1)
        self.assertFalse(self.report("active")["checks"]["package_ok_meta"])

    def test_long_recording_overview_includes_tail(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        clip = self.project / "sample.mp4"
        subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i",
                        "color=c=red:s=64x64:r=10:d=18", "-pix_fmt", "yuv420p", str(clip)],
                       check=True, timeout=30)
        out = subprocess.check_output([sys.executable, str(SKILL / "scripts/frames.py"),
                                       str(self.project), "--video", str(clip), "--times", "17.8"],
                                      text=True, timeout=30)
        report = json.loads(out)
        self.assertEqual(report["contact_frames"], 48)
        self.assertGreater(report["contact_times_s"][-1], 17)
        self.assertTrue(Path(report["key_frames"][0]).is_file())

    def test_project_defined_pair_drag_and_tray_guides(self):
        html = self.project / "guidance.html"
        fixture = """
          const verb = new URLSearchParams(location.search).get("verb");
          const targets = [[240,480],[480,480],[240,790],[480,790]];
          let selected = false, aim = 0, progress = 0, tray = 0;
          PA.boot({guideKind:"custom"}, {
            init(){}, update(){},
            draw(c) {
              const next = verb === "pair" ? (selected ? 1 : 0) : verb === "tray" ? (tray ? 3 : 2) : 0;
              c.fillStyle="#fff"; c.fillRect(...targets[next], 60, 60);
            },
            onDown(x,y) {
              if (verb==="drag") { aim=1; return; }
              if (verb==="pair" && y<600) {
                if (x<360) selected=true;
                else if (selected) { progress++; selected=false; }
              }
              if (verb==="tray" && y>600 && x<360) { tray++; progress++; }
            },
            onMove(x) { if (verb==="drag" && aim) aim=x; },
            onCancel() { aim=0; },
            onUp() { if (verb==="drag" && aim>360) progress++; aim=0; },
            qa() { return {selected, aim, progress, tray, points:targets.map(p=>PA.toClient(...p))}; }
          });
        """
        html.write_text(f'<canvas id="c" style="touch-action:none"></canvas><script>{RUNTIME}</script>'
                        f'<script>{fixture}</script>')
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 375, "height": 667}, has_touch=True)
            cdp = page.context.new_cdp_session(page)
            for verb in ("pair", "drag", "tray"):
                with self.subTest(verb=verb):
                    page.goto(f"{html.as_uri()}?verb={verb}")
                    page.wait_for_function("PA.realTime > 0.1")
                    snap = page.evaluate("window.__qa()")
                    a, b, tile, _ = snap["points"]
                    self.assertEqual(snap["progress"], 0)
                    if verb == "pair":
                        page.touchscreen.tap(a["x"], a["y"])
                        self.assertTrue(page.evaluate("window.__qa().selected"))
                        page.touchscreen.tap(b["x"], b["y"])
                    elif verb == "drag":
                        for end in ("touchCancel", "touchEnd"):
                            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [a]})
                            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [b]})
                            self.assertGreater(page.evaluate("window.__qa().aim"), 360)
                            cdp.send("Input.dispatchTouchEvent", {"type": end, "touchPoints": []})
                            if end == "touchCancel":
                                self.assertEqual(page.evaluate("window.__qa().progress"), 0)
                    else:
                        page.touchscreen.tap(tile["x"], tile["y"])
                        self.assertEqual(page.evaluate("window.__qa().tray"), 1)
                    self.assertEqual(page.evaluate("window.__qa().progress"), 1)
            browser.close()

    def test_reconstruction_touch_layout_audio_and_endings(self):
        wav = io.BytesIO()
        with wave.open(wav, "wb") as file:
            file.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            file.writeframes(b"\x20\x01" * 800)
        sound = "data:audio/wav;base64," + base64.b64encode(wav.getvalue()).decode()
        cfg = json.dumps({"reconstruction": True, "music": "bed",
                          "sounds": {"bed": sound, "bed2": sound, "cue": sound},
                          "store": {"android": "https://example.invalid/game"}})
        game = """
        window.calls = []; window.open = (...args) => calls.push(args);
        window.moves = []; window.drops = 0; window.cancels = 0;
        PA.boot(CFG, {init() { PA.session.reset(() => PA.emit("endcard")); },
          draw() {}, update() {},
          onDown() { if (!PA.session.active && !PA.session.ended) PA.session.start(); PA.audio.play("cue"); },
          onMove(x, y) { moves.push([x, y]); },
          onUp() { drops++; }, onCancel() { cancels++; },
          qa() { return {progress: drops}; }});
        """
        html = self.project / "demo.html"
        html.write_text(f'<canvas id="c" style="touch-action:none"></canvas><script>window.CFG={cfg};'
                        'document.body.style.margin=0;</script>'
                        f'<script>{RUNTIME}</script><script>{game}</script>', encoding="utf-8")
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 375, "height": 667}, has_touch=True, is_mobile=True)
            cdp = page.context.new_cdp_session(page)
            page.goto(html.as_uri())
            page.wait_for_function("PA.pillRect")
            self.assertTrue(page.evaluate("""() => {
                for (const [w,h] of [[320,568],[393,852],[844,390],[768,1024],[1440,900]])
                    for (let a of [0.5625, 1, 1.7778]) {
                        const {game:g,card:c}=PA.reconstructionLayout(w,h,{},a);
                        if ([g,c].some(r=>r.x<0||r.y<0||r.x+r.w>w||r.y+r.h>h) ||
                            !(g.x+g.w<=c.x||g.y+g.h<=c.y)) return false;
                    }
                return true;
            }"""))
            card = page.evaluate("PA.pillRect")
            page.touchscreen.tap(card["x"], card["y"])
            self.assertEqual(page.evaluate("calls.map(x=>x[1])"), ["_self"])
            self.assertFalse(page.evaluate("PA.input.touched"))
            point = page.evaluate("({x:PA.view.gx+PA.view.gw/2,y:PA.view.gy+PA.view.gh/2})")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            page.wait_for_function("PA.events.some(e=>e.name==='music_start') && "
                                   "PA.events.some(e=>e.name==='audio_play'&&e.data.name==='cue')")
            page.set_viewport_size({"width": 844, "height": 390})
            page.wait_for_function("PA.view.W > PA.view.H && moves.length > 0")
            self.assertTrue(page.evaluate("PA.input.down && PA.session.active && PA.session.playTime > 0"))
            cdp.send("Input.dispatchTouchEvent", {"type": "touchCancel", "touchPoints": []})
            self.assertEqual(page.evaluate("[drops,cancels]"), [0, 1])
            point = page.evaluate("({x:PA.view.gx+PA.view.gw/2,y:PA.view.gy+PA.view.gh/2})")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            page.set_viewport_size({"width": 393, "height": 852})
            page.wait_for_function("PA.view.W < PA.view.H && PA.input.down")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            self.assertEqual(page.evaluate("[drops,cancels]"), [1, 1])
            page.evaluate("PA.audio.setMusic('bed2')")
            page.wait_for_function("PA.events.some(e=>e.name==='music_start'&&e.data.name==='bed2')")
            self.assertEqual(page.evaluate("[PA.session.success(),PA.session.success()]"), [False, False])
            self.assertEqual(page.evaluate("calls.length"), 1)
            self.assertTrue(page.evaluate("PA.session.success()"))
            self.assertEqual(page.evaluate("calls.length"), 2)
            self.assertFalse(page.evaluate("PA.session.success()"))
            self.assertEqual(page.evaluate("[PA.session.fails, PA.session.successes]"), [0, 3])
            page.evaluate("PA.session.start(); PA.session.fail(); PA.session.fail(); PA.session.fail()")
            self.assertEqual(page.evaluate("calls.length"), 3)
            page.evaluate("PA.session.start(); PA.session.playTime=29.9")
            page.wait_for_function("PA.session.ended && calls.length === 4", timeout=4000)
            browser.close()

    def test_recording_contract_v2(self):
        self.write_html("web")
        html = self.project / "dist/web/index.html"
        wav = io.BytesIO()
        with wave.open(wav, "wb") as file:
            file.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            file.writeframes(b"\x20\x01" * 800)
        sound = "data:audio/wav;base64," + base64.b64encode(wav.getvalue()).decode()
        svg = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32">'
                              b'<rect width="32" height="32" fill="#345"/></svg>').decode()
        cfg = {
            "reconstruction": True, "reconstructionContract": 2, "designAspect": 16/9,
            "background": "bg", "images": {"bg": "data:image/svg+xml;base64," + svg},
            "guideKind": "none", "music": "bed", "sounds": {"bed": sound, "cue": sound},
            "maxFails": 1, "downloadCard": {"icon": "bg", "name": "Test Game", "copyKey": "pitch"},
            "i18n": {"en": {"pitch": "Drag to score"}, "es": {"pitch": "Arrastra"},
                     "pt": {"pitch": "Arrasta"}, "zh": {"pitch": "拖动得分"}},
            "store": {"android": "https://example.invalid/game"},
        }
        fixture = """
        document.body.style.margin = "0";
        const cfg = window.GAME_CFG;
        if (location.search === "?no-store") cfg.store = {};
        let held = false, moves = 0, progress = 0, canceled = 0, grab = 0, pieceX = 180, dragStarted = false;
        PA.boot(cfg, {
          init() { PA.session.reset(reason => {
            PA.emit("result", {result:reason === "win" ? "win" : "fail"});
            PA.emit("endcard");
          }); },
          draw(c) {
            c.fillStyle = "white"; c.fillRect(pieceX-20, 180, 40, 40);
            c.fillStyle = "#fc2";
            c.fillRect(100, 100, 120 * Math.min(PA.realTime, 2), 20);
            if (PA.session.ended) {
              c.fillStyle = progress ? "#0f8" : "#f43";
              c.fillRect(180, 300, 240, 40);
            }
          },
          update() { if (!PA.input.touched && PA.realTime > 10) PA.session.trigger("idle"); },
          acceptsPointer(x, y) { return !PA.session.ended && ((Math.abs(x-pieceX) < 33 && Math.abs(y-200) < 30) ||
                                                   (x > 475 && x < 565 && Math.abs(y-200) < 30)); },
          onDown(x) {
            if (!PA.session.active) PA.session.start();
            if (x > 475) { PA.emit("tray_full", {slots:7}); PA.session.fail(); }
            else { held = true; dragStarted = false; grab = x-pieceX; PA.audio.play("cue"); }
          },
          onMove(x, y, meta) { if (held) { pieceX = x-grab; ++moves; if (!meta?.reflow) dragStarted = true; } },
          onCancel() { held = false; ++canceled; pieceX = 180; },
          onUp(x) {
            if (held && dragStarted && x > 300 && x < 460) {
              ++progress; PA.emit("drag_merged", {count:progress}); PA.session.win();
            }
            held = false; pieceX = 180;
          },
          qa() { return {held,moves,canceled,progress,grab,pieceX,
              playTarget:PA.toClient(180,200), drop:PA.toClient(380,200), fail:PA.toClient(520,200)}; }
        });
        """
        html.write_text('<meta name="viewport" content="width=device-width, initial-scale=1">'
                        '<canvas id="c" style="touch-action:none"></canvas>'
                        f'<script>window.NETWORK="web";window.GAME_CFG={json.dumps(cfg)}</script>'
                        f"<script>{RUNTIME}</script><script>{fixture}</script>")
        self.bot.write_text("""
ACTIVE_EXPECT = {"event":"drag_merged", "data":{"count":1}}
FAIL_EXPECT = {"fails":1, "event":"tray_full", "data":{"slots":7}}
def at(s, key):
    p = s[key]
    return p["x"], p["y"]
def active(s, t):
    return {"drag": (at(s,"playTarget"), at(s,"drop"))} if t > .4 else None
def fail(s, t):
    return {"click": at(s,"fail")} if t > .4 else None
""")
        self.qa("--only", "hook,active,fail,controls,cta,shots", "--targets", "web",
                "--require-reconstruction", "--require-fail")
        checks = self.report("active+controls+cta+fail+hook+shots")["checks"]
        for key in ("recording_reconstruction_contract_v2", "viewport_audio_mouse_audio_only",
                    "viewport_audio_touch_audio_only", "reconstruction_sweep_card_anchors",
                    "reconstruction_sweep_lower_right_transition",
                    "cta_web_opening_does_not_start_play", "fail_path_gameplay_event",
                    "active_calls_terminal_cta", "fail_calls_terminal_cta"):
            self.assertTrue(checks[key], key)
        mraid = self.project / "dist/mraid/index.html"
        mraid.parent.mkdir()
        mraid.write_text(html.read_text().replace('window.NETWORK="web"', 'window.NETWORK="mraid"'))
        self.qa("--only", "gate,cta", "--targets", "mraid")
        gated = self.report("cta+gate")["checks"]
        for key in ("gate_mraid_nothing_runs_before_viewable", "gate_mraid_pauses_when_hidden",
                    "gate_mraid_resumes", "cta_mraid_first_tap_never_opens_store",
                    "cta_mraid_opening_audio_activation"):
            self.assertTrue(gated[key], key)
        # Use distinct source frames, an untouched opening, actual drag/clear and a real losing route.
        from PIL import Image
        for i in range(3):
            Image.new("RGB", (20, 30), (i * 90, 40, 0)).save(self.project / f"source-{i}.png")
        with self.bot.open("a") as out:
            out.write("""
STORYBOARD_IDLE = [("open0", {"time":.1}), ("open1", {"time":.5}), ("open2", {"time":.9})]
STORYBOARD = [
    ("drag0", {"time":.15}), ("drag1", {"snap": lambda s: s["held"] and s["moves"] >= 4}),
    ("drag2", {"event":"drag_merged"}), ("win0", {"time":.25}), ("win1", {"event":"endcard"}),
    ("win2", {"event":"endcard", "delay":.7}),
]
STORYBOARD_FAIL = [("loss0", {"time":.15}), ("loss1", {"event":"endcard"}),
                   ("loss2", {"event":"endcard","delay":.7})]
MOTION_NOT_SHOWN = {"background": "0–2s: no separate background object in the test source"}
MOTION_BEATS = {
    "intro": {"kind":"opening","route":"idle","frames":["open0","open1","open2"]},
    "drag_clear": {"kind":"action","route":"active","frames":["drag0","drag1","drag2"]},
    "win": {"kind":"outcome","route":"active","frames":["win0","win1","win2"]},
    "loss": {"kind":"outcome","route":"fail","frames":["loss0","loss1","loss2"]},
}
COMPARE = {name: f"source-{i}.png" for row in MOTION_BEATS.values() for i, name in enumerate(row["frames"])}
""")
        import zipfile
        meta = self.project / "dist/meta/index.html"
        meta.parent.mkdir()
        meta.write_text(html.read_text().replace('window.NETWORK="web"', 'window.NETWORK="meta"'))
        with zipfile.ZipFile(meta.parent / f"{self.project.name}-meta.zip", "w") as archive:
            archive.write(meta, "index.html")
        result = self.qa("--profile", "delivery", "--targets", "web,meta", "--auto-cta", "meta",
                         "--timeout", "38", "--require-reconstruction", "--require-motion-evidence", "--require-fail")
        report, delivery_dir = self.profile_report(result, "delivery")
        self.assertTrue(report["passed"])
        self.assertIn("touch_idle", report["runs"])
        for key in ("i18n_url_over_host", "package_ok_meta",
                    "active_meta_calls_terminal_cta", "fail_meta_calls_terminal_cta"):
            self.assertTrue(report["checks"][key], key)
        self.assertTrue(report["requirements"]["require_motion_evidence"])
        motion = report["motion_evidence"]
        self.assertTrue(motion["visual_review_required"])
        self.assertEqual(set(motion["beats"]), {"intro", "drag_clear", "win", "loss"})
        for data in motion["beats"].values():
            self.assertTrue((delivery_dir / data["comparison"]).is_file())
        delivery_image = delivery_dir / "story_drag1.png"
        original = delivery_image.read_bytes()
        result = self.qa("--profile", "iterate", "--touch", "--only", "active,story",
                         "--story-frames", "drag1")
        iteration, iteration_dir = self.profile_report(result, "iterate")
        self.assertTrue(iteration["checks"]["active_story_captured"])
        self.assertTrue((iteration_dir / delivery_image.name).is_file())
        self.assertEqual(delivery_image.read_bytes(), original)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            page = browser.new_page(viewport={"width": 375, "height": 667}, has_touch=True)
            cdp = page.context.new_cdp_session(page)
            page.goto(html.as_uri() + "?no-store")
            page.wait_for_function("PA.realTime > 0.1")
            self.assertTrue(page.evaluate("!PA.layout.card && !PA.ctaRegions().length"))
            # A tap on the draggable item and a canceled drag are both negative cases.
            point = page.evaluate("window.__qa().playTarget")
            page.touchscreen.tap(point["x"], point["y"])
            self.assertEqual(page.evaluate("window.__qa().progress"), 0)
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [page.evaluate("window.__qa().drop")]})
            cdp.send("Input.dispatchTouchEvent", {"type": "touchCancel", "touchPoints": []})
            self.assertEqual(page.evaluate("[window.__qa().progress, window.__qa().canceled]"), [0, 1])
            point = page.evaluate("PA.toClient(190,200)")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": [point]})
            t = page.evaluate("PA.session.playTime")
            page.set_viewport_size({"width": 844, "height": 390})
            page.wait_for_function("PA.view.W === 844 && window.__qa().held")
            self.assertGreaterEqual(page.evaluate("PA.session.playTime"), t)
            drop = page.evaluate("window.__qa().drop")
            cdp.send("Input.dispatchTouchEvent", {"type": "touchMove", "touchPoints": [drop]})
            self.assertTrue(page.evaluate("Math.abs(window.__qa().pieceX + window.__qa().grab - 380) < 3"))
            self.assertEqual(page.evaluate("window.__qa().progress"), 0)
            cdp.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
            self.assertEqual(page.evaluate("window.__qa().progress"), 1)
            browser.close()


if __name__ == "__main__":
    unittest.main()

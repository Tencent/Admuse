"""Playwright QA for a built playable.

Usage: python3 qa.py <project_dir> [--profile iterate|delivery] [--only active,story]

Needs <project_dir>/qa_bot.py with:
  def active(snap, t) -> action      # a good player
  def fail(snap, t) -> action        # a player who loses (optional)
  STORYBOARD = [(name, trigger)]     # active run; trigger: {"time": s} | {"snap": fn} |
                                     #   {"event": n, "nth": k, "delay": s, "data": {key: value | {">=": v}}}
  STORYBOARD_IDLE = [(name, trigger)]  # optional: frames from the untouched run (near-fail ending)
  STORYBOARD_FAIL = [(name, trigger)]  # optional: frames from real wrong moves and the losing result
  COMPARE = {storyboard_name: real_frame_path}   # paths relative to project_dir (optional)
  CTA_WAIT = "endcard"               # event after which the end-card CTA is clicked
  ACTIVE_LENGTH = (12, 36)           # optional: brief-specific end-card window, in seconds
  ACTIVE_EXPECT = {"event": "paired", "min_progress": 3}  # optional project-specific evidence
  FAIL_EXPECT = {"fails": 1, "event": "tray_full"}       # optional observed terminal rule
Bots may read any field of the snapshot (game state such as vy, rest or ground, not only tap targets).
Actions: {"move": (dx, dy)} joystick-style drag from a fixed origin (unit vector, 0 = hold still),
         {"click": (x, y)} client coords, {"tap_rel": (fx, fy)} fraction of the viewport,
         {"drag": ((x1, y1), (x2, y2))} press, move in steps, release (client coords),
         None = no input (lift the finger).
The game exposes window.__qa() (snapshot with client-coordinate targets) and window.__events.

Checks: the untouched hook stays silent (motion is diagnostic); the idle run and
a touch-once-then-idle run reach the end card (untouched: qa().progress stays 0, end card by 15 s).
The active route proves its gameplay progress and result, the configured fail run loses,
and both the in-play and end-card download entry call the network API. Also checks DOM audio/replay UI, zero network
requests, no console errors, file sizes under each network's limit. Writes qa/report.json and qa/*.png.
A partial run (--only) writes qa/report_<only>.json and leaves the full report.json alone.
With an explicit profile, reports and captures go to a fresh qa/<profile>-*/ directory.
Iteration defaults to the Web active route; delivery runs the full suite.

Every network that was built (dist/<net>/index.html) gets its own fake container (FAKES_BY_NET): FbPlayableAd
(meta, moloco), ExitApi (google), mraid with a delayed ready and viewable (applovin, unity, mraid), Mintegral's
gameReady / gameStart / install / gameEnd, Liftoff's postMessage, the playable SDK's openAppStore (pangle).
  cta    the pill and the end-card button call that network's CTA API (API map below); on applovin, unity and
         mraid the viewer's first tap must not; mintegral also checks
         gameReady at load and gameEnd at the end card; liftoff checks 'complete' at the end card
  gate   (applovin, unity, mraid, mintegral) nothing runs before the container says viewable, it runs after,
         it pauses when the container hides the ad and resumes when it shows it again
  size / package   each built network's deliverable is under its cap; zip networks have index.html at the root
         (pangle also a config.json with playable_orientation)
A fake container proves the wiring, not the network's own validator: test in each network's preview tool.
Needs Playwright for Python with a Chromium build installed (python3 -m playwright install chromium).
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

from audio_contract import LEDGER, prepared_audio

FULL_CHECKS = "hook,idle,touch_idle,active,fail,timeout,controls,cta,gate,shots,i18n"
STORY_MODES = {"idle": "STORYBOARD_IDLE", "active": "STORYBOARD", "fail": "STORYBOARD_FAIL"}

ap = argparse.ArgumentParser()
ap.add_argument("project")
ap.add_argument("--speed", type=float, default=2)
ap.add_argument("--profile", choices=("iterate", "delivery"),
                help="isolated focused Web feedback or an isolated full delivery run")
ap.add_argument("--only", help="comma-separated checks; default active in iterate, full otherwise")
ap.add_argument("--touch", action="store_true", help="drive gameplay routes with touch input")
ap.add_argument("--story-frames", help="comma-separated storyboard names for --profile iterate --only <route>,story")
ap.add_argument("--timeout", type=float, default=95, help="max in-game seconds per run")
ap.add_argument("--targets", help="comma-separated targets; defaults to Web in iterate, built targets otherwise")
ap.add_argument("--orientation", choices=("portrait", "landscape", "both"),
                help="verify Google/Pangle package orientation against the intended placement")
ap.add_argument("--require-fail", action="store_true", help="require a playable losing route in qa_bot.py")
ap.add_argument("--require-timeout", action="store_true", help="require a natural active-play cap route in qa_bot.py")
ap.add_argument("--require-audio", action="store_true", help="require the selected audio ledger and playback probes")
ap.add_argument("--require-bgm", action="store_true",
                help="require selected music to start during active play; implies --require-audio")
ap.add_argument("--require-reconstruction", action="store_true",
                help="require reconstruction mode and its responsive layout checks")
ap.add_argument("--require-motion-evidence", action="store_true",
                help="require paired source/HTML storyboard beats for a new recording replica")
ap.add_argument("--auto-cta", help="comma-separated delivery targets on which a terminal route must call the host CTA")
args = ap.parse_args()
root = Path(args.project).resolve()
iterating = args.profile == "iterate"
default_checks = "active" if iterating else FULL_CHECKS
only = set((default_checks if args.only is None else args.only).split(","))
full_checks = set(FULL_CHECKS.split(","))
known_checks = full_checks | ({"story"} if iterating else set())
if only - known_checks:
    ap.error("unknown --only check")
full = only == full_checks
if args.profile == "delivery" and not full:
    ap.error("--profile delivery runs the full suite; omit --only for delivery")
if iterating and (args.require_reconstruction or args.require_motion_evidence):
    ap.error("full reconstruction and motion gates belong in delivery; use --touch and focused checks to iterate")
touch_input = args.require_reconstruction or args.touch
spec = importlib.util.spec_from_file_location("qa_bot", root / "qa_bot.py")
bot = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bot)
story_filter = set(args.story_frames.split(",")) if args.story_frames is not None else set()
if story_filter and "story" not in only:
    ap.error("--story-frames needs iteration story checks")


def storyboard(mode):
    rows = getattr(bot, STORY_MODES[mode], [])
    return [row for row in rows if not story_filter or row[0] in story_filter]


if iterating:
    for mode in ("active", "fail", "timeout"):
        if mode in only and not callable(getattr(bot, mode, None)):
            ap.error(f"iteration {mode} check needs a callable qa_bot.{mode}")
    if "story" in only:
        story_names = [name for mode in STORY_MODES if mode in only for name, _ in storyboard(mode)]
        if (not story_names or any(not isinstance(n, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", n)
                                   for n in story_names) or len(set(story_names)) != len(story_names) or
                story_filter - set(story_names)):
            ap.error("iteration story needs unique, safe storyboard names on selected idle, active or fail routes")
if args.require_fail and ("fail" not in only or not callable(getattr(bot, "fail", None))):
    ap.error("--require-fail needs the fail check and a callable qa_bot.fail")
fail_expect = getattr(bot, "FAIL_EXPECT", {"fails": 3})
if args.require_fail and (not isinstance(fail_expect, dict) or
        type(fail_expect.get("fails")) is not int or fail_expect["fails"] < 1 or
        (fail_expect["fails"] != 3 and not fail_expect.get("event"))):
    ap.error("FAIL_EXPECT needs a positive fails count and a gameplay event for non-default counts")
if args.require_timeout and ("timeout" not in only or not callable(getattr(bot, "timeout", None))):
    ap.error("--require-timeout needs the timeout check and a callable qa_bot.timeout")
if args.require_reconstruction and not {"hook", "active", "shots", "controls", "cta"} <= only:
    ap.error("--require-reconstruction needs hook, active, shots, controls and cta checks")
if args.require_reconstruction and not getattr(bot, "ACTIVE_EXPECT", {}).get("event"):
    ap.error("--require-reconstruction needs ACTIVE_EXPECT.event for a real completed source action")
if args.require_motion_evidence and (not args.require_reconstruction or "idle" not in only):
    ap.error("--require-motion-evidence needs --require-reconstruction and the idle check")

motion_beats = getattr(bot, "MOTION_BEATS", {})
motion_absent = getattr(bot, "MOTION_NOT_SHOWN", {})
if args.require_motion_evidence:
    if not isinstance(motion_beats, dict) or not isinstance(motion_absent, dict) or any(
        kind not in {"opening", "background", "outcome", "fail_outcome"} or
        not isinstance(note, str) or not note.strip()
        for kind, note in motion_absent.items()
    ):
        ap.error("declare MOTION_BEATS and optional source observations in MOTION_NOT_SHOWN")
    slug = re.compile(r"[a-zA-Z0-9_-]+")
    used = set()
    coverage = set()
    active_outcome = False
    failure_covered = False
    for beat, row in motion_beats.items():
        if (not isinstance(beat, str) or not slug.fullmatch(beat) or not isinstance(row, dict) or
                row.get("kind") not in {"opening", "action", "background", "outcome"} or
                row.get("route") not in STORY_MODES or
                not isinstance(row.get("frames"), (list, tuple)) or len(row["frames"]) != 3 or
                any(not isinstance(n, str) or not slug.fullmatch(n) for n in row["frames"])):
            ap.error(f"invalid motion beat {beat!r}: provide kind, route and [before, peak, after]")
        kind, route, names = row["kind"], row["route"], row["frames"]
        if (route not in only or (route == "fail" and not callable(getattr(bot, "fail", None))) or
                (kind == "opening" and route == "fail") or
                (kind in {"action", "outcome"} and route == "idle") or
                (kind == "action" and route != "active")):
            ap.error(f"motion beat {beat!r} needs an applicable, enabled {route} run")
        story = [n for n, _ in getattr(bot, STORY_MODES[route], [])]
        all_stories = [n for mode, attr in STORY_MODES.items() if mode in only
                       for n, _ in getattr(bot, attr, [])]
        if (any(n not in story or all_stories.count(n) != 1 for n in names) or
                len(set(names)) != 3 or used.intersection(names)):
            ap.error(f"motion beat {beat!r} needs three unique captures in {STORY_MODES[route]}")
        used.update(names)
        coverage.add(kind)
        active_outcome |= route == "active" and kind == "outcome"
        failure_covered |= route == "fail" and kind == "outcome"
    if ((coverage - {"outcome"}) & motion_absent.keys() or
            {"opening", "action", "background"} - coverage - motion_absent.keys() or
            active_outcome == ("outcome" in motion_absent) or
            (failure_covered and "fail_outcome" in motion_absent) or
            (args.require_fail and not failure_covered and "fail_outcome" not in motion_absent)):
        ap.error("motion coverage needs opening, action, background and outcome on the active route; "
                 "a required fail route needs its own outcome beat. An opening, background or "
                 "outcome genuinely missing in the source needs an explicit observation.")

audio_tracks = None
if args.require_audio or args.require_bgm or (full and not iterating and (root / LEDGER).exists()):
    try:
        audio_tracks = prepared_audio(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        ap.error(f"audio sources: {exc}")
    if not {"hook", "active"} <= only:
        ap.error("audio QA needs hook and active checks")
    if args.require_bgm and not any(row["kind"] == "music" for row in audio_tracks.values()):
        ap.error("--require-bgm needs a selected music track in assets/audio_sources.json; "
                 "use --require-audio alone only for an intentional no-music build")
    if any(row.get("probe") == "fail" for row in audio_tracks.values()) and (
        "fail" not in only or not callable(getattr(bot, "fail", None))
    ):
        ap.error("audio sources with a fail probe need the fail check and qa_bot.fail")

PORTRAIT = {"width": 405, "height": 720}
EXITAPI = "https://tpc.googlesyndication.com/pagead/gadgets/html5/api/exitapi.js"
PANGLE_SDK = "https://sf16-muse-va.ibytedtos.com/obj/union-fe-nc-i18n/playable/sdk/playable-sdk.js"
MB = 1024 * 1024
# the call each network's container receives for a CTA tap
API = {"meta": "FbPlayableAd.onCTAClick", "google": "ExitApi.exit", "moloco": "FbPlayableAd.onCTAClick",
       "applovin": "mraid.open", "unity": "mraid.open", "mraid": "mraid.open", "mintegral": "install",
       "liftoff": "postMessage:download", "pangle": "openAppStore"}
CTA_API = {**API, "web": "window.open"}
GATED = ("applovin", "unity", "mraid", "mintegral")  # containers that say when the ad may start
FIRST_TAP_NO_STORE = ("applovin", "unity", "mraid")  # the viewer's first tap must not open the store
LINK_TARGETS = ("web", *FIRST_TAP_NO_STORE)
STORE_DEVICES = {
    "android": ("Mozilla/5.0 (Linux; Android 14; Pixel 8) Chrome/130.0 Mobile Safari/537.36", "android"),
    "iphone": ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Mobile/15E148 Safari/604.1", "ios"),
    "ipad_desktop_mode": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Version/18.0 Safari/605.1.15", "ios"),
}
BASE = """
window.__cta = [];
window.__fake = {};
window.__browserOpens = [];
window.open = function (url, target, features) {
  window.__cta.push('window.open');
  window.__browserOpens.push([url, target, navigator.userActivation.isActive, features ?? null]);
  return null;
};
"""
FB = "window.FbPlayableAd = { onCTAClick: function () { window.__cta.push('FbPlayableAd.onCTAClick'); } };\n"
# a fake MRAID container: loading -> ready at 600 ms, viewable at 2500 ms; setViewable() plays the container hiding the ad
MRAID = """
(function () {
  var L = {}, state = 'loading', viewable = false;
  function fire(e, v) { (L[e] || []).slice().forEach(function (h) { h(v); }); }
  window.mraid = {
    getState: function () { return state; }, getVersion: function () { return '3.0'; },
    getPlacementType: function () { return 'interstitial'; }, isViewable: function () { return viewable; },
    addEventListener: function (e, h) { (L[e] = L[e] || []).push(h); },
    removeEventListener: function (e, h) { L[e] = (L[e] || []).filter(function (x) { return x !== h; }); },
    open: function (u) { window.__cta.push('mraid.open'); window.__storeOpens.push(u); },
    close: function () {}, expand: function () {}, useCustomClose: function () {}
  };
  setTimeout(function () { state = 'default'; fire('ready'); }, 600);
  setTimeout(function () { viewable = true; fire('viewableChange', true); fire('exposureChange', 100); }, 2500);
  window.__storeOpens = [];
  window.__fake.setViewable = function (v) { viewable = v; fire('viewableChange', v); fire('exposureChange', v ? 100 : 0); };
})();
"""
# a fake Mintegral container: it defines gameReady and calls the game's gameStart 2.5 s later
MINTEGRAL = """
window.gameReady = function () {
  window.__cta.push('gameReady');
  setTimeout(function () { if (window.gameStart) window.gameStart(); }, 2500);
};
window.install = function () { window.__cta.push('install'); };
window.gameEnd = function () { window.__cta.push('gameEnd'); };
window.__fake.setViewable = function (v) { if (v) { if (window.gameStart) window.gameStart(); } else if (window.gameClose) window.gameClose(); };
"""
# Liftoff's container listens for postMessage.
LIFTOFF = """
window.addEventListener('message', function (e) {
  if (e.data === 'download') window.__cta.push('postMessage:download');
  if (e.data === 'complete') window.__cta.push('postMessage:complete');
});
"""
FAKES_BY_NET = {
    "web": BASE + "window.__storeOpens = window.__browserOpens;\n",
    "meta": BASE + FB, "moloco": BASE + FB,
    "google": BASE + "window.__fakeExit = function () { window.ExitApi = { exit: function (...args) { "
    "window.__cta.push(args.length ? 'ExitApi.exit_with_args' : 'ExitApi.exit'); } }; };\n",
    "applovin": BASE + MRAID, "unity": BASE + MRAID, "mraid": BASE + MRAID,
    "mintegral": BASE + MINTEGRAL, "liftoff": BASE + LIFTOFF, "pangle": BASE,
}
ALLOWED_EXTERNAL = {EXITAPI, PANGLE_SDK}
report = {"project": root.name, "speed": args.speed, "runs": {}, "checks": {}, "sizes": {}}


def built(net):
    return (root / "dist" / net / "index.html").exists()


def parse_targets(value):
    return {item.strip() for item in value.split(",")} if value else set()


targets = {"web"} if iterating else {net for net in CTA_API if built(net)}
if args.targets is not None:
    targets = parse_targets(args.targets)
auto_targets = parse_targets(args.auto_cta)
if not targets or targets - CTA_API.keys() or any(not built(net) for net in targets) or not built("web"):
    ap.error("build web and every requested target before QA")
if not auto_targets <= targets or (auto_targets and "active" not in only):
    ap.error("--auto-cta needs the active check and built delivery targets")
if iterating and only == {"gate"} and targets.isdisjoint(GATED):
    ap.error("gate-only iteration needs a gated container in --targets")


def artifact_hashes():
    files = [root / "dist" / net / "index.html" for net in sorted(targets | {"web"})]
    for net in sorted(targets - {"web"}):
        if net in ("google", "meta", "pangle", "liftoff"):
            files.append(root / "dist" / net / f"{root.name}-{net}.zip")
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            if path.is_file() else None for path in files}


report["targets"] = sorted(targets)
report["auto_cta_targets"] = sorted(auto_targets)
report["artifacts_sha256"] = artifact_hashes()
report["profile"] = args.profile or "legacy"
report["selected_checks"] = sorted(only)
report["requirements"] = {key: getattr(args, key) for key in
                          ("require_fail", "require_timeout", "require_audio", "require_bgm",
                           "require_reconstruction", "require_motion_evidence")}
report["orientation"] = args.orientation
report["touch_input"] = touch_input
if story_filter:
    report["requested_story_frames"] = sorted(story_filter)
report["fail_route"] = ("required" if args.require_fail else
                        "provided" if callable(getattr(bot, "fail", None)) else "not_provided")
report["timeout_route"] = ("required" if args.require_timeout else
                           "provided" if callable(getattr(bot, "timeout", None)) else "not_provided")
qa_root = root / "qa"
qa_root.mkdir(exist_ok=True)
qa_dir = Path(tempfile.mkdtemp(prefix=f"{args.profile}-", dir=qa_root)) if args.profile else qa_root
report["evidence_dir"] = qa_dir.relative_to(root).as_posix()


def chromium(pw):
    return pw.chromium.launch()


def open_page(browser, net="web", viewport=PORTRAIT, speed=None, locale=None, query="", init="", touch=False,
              user_agent=None):
    options = {"locale": locale} if locale else {}
    if user_agent:
        options["user_agent"] = user_agent
    ctx = browser.new_context(viewport=viewport, device_scale_factor=2, has_touch=touch, **options)
    page = ctx.new_page()
    log = {"errors": [], "requests": []}
    page.on("console", lambda m: log["errors"].append(f"{m.type}: {m.text}") if m.type == "error" else None)
    page.on("pageerror", lambda e: log["errors"].append(f"pageerror: {e}"))
    page.on("request", lambda r: log["requests"].append(r.url)
            if not r.url.startswith(("data:", "file:", "blob:")) else None)
    if net == "google":
        # exitapi.js is google's allowed external file; serve a stand-in so the test stays offline
        page.route(EXITAPI, lambda route: route.fulfill(status=200, content_type="text/javascript",
                                                        body="window.__fakeExit();"))
    if net == "pangle":
        # the playable SDK is pangle's allowed external file; a stand-in that defines openAppStore
        page.route(PANGLE_SDK, lambda route: route.fulfill(
            status=200, content_type="text/javascript",
            body="window.openAppStore = function(){ window.__cta.push('openAppStore'); };"))
    config = json.dumps({"speed": speed or args.speed, "audio": audio_tracks is not None})
    page.add_init_script(f"window.__QA = {config};" + FAKES_BY_NET[net] + init)
    page.goto((root / "dist" / net / "index.html").as_uri() + query)
    page.wait_for_function("typeof window.__qa === 'function'")
    return ctx, page, log


OPS = {">=": lambda a, b: a >= b, ">": lambda a, b: a > b, "<=": lambda a, b: a <= b, "<": lambda a, b: a < b,
       "!=": lambda a, b: a != b, "==": lambda a, b: a == b}


def data_match(data, want):
    """Storyboard filter: {"tier": 3} matches by equality, {"count": {">=": 3}} by comparison."""
    for k, v in want.items():
        got = (data or {}).get(k)
        if isinstance(v, dict):
            if got is None or not all(OPS[op](got, ref) for op, ref in v.items()):
                return False
        elif got != v:
            return False
    return True


def events(page):
    return page.evaluate("window.__events")


def has_event(evs, name):
    return any(e["name"] == name for e in evs)


# DOM semantics are machine-checkable; artwork drawn onto canvas still needs visual review.
CONTROL_SCAN = r"""() => ({
    mute: PA.muteRect != null,
    replay: PA.replayRect != null,
    dom: [...document.querySelectorAll('button,a,[role=button],[role=switch],input,label,img,svg,[aria-label],[title]')]
      .filter(el => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
      .map(el => [el.getAttribute('aria-label'),el.getAttribute('title'),el.getAttribute('alt'),
                  el.tagName.toLowerCase() === 'svg' ? el.querySelector('title')?.textContent : null,
                  el.matches('button,a,[role=button],[role=switch],input,label') ? el.textContent : null,
                  el.value].filter(Boolean).join(' ').trim())
      .filter(text => /^[🔇🔈🔉🔊🎵🎶♫♪]+$|(?:^|[\s:_-])(?:speaker|volume|mute|unmute|music|sound|sfx|audio|replay|play again|retry|reintentar|jugar de nuevo|jogar de novo)(?=$|[\s:_-])|音乐|静音|音效|音量|重玩|再玩|再来一局/i.test(text))
})"""


CTA_TARGET = """ending => {
    if (!PA.game.layoutViewport && PA.cfg.reconstructionContract !== 2)
      return (PA.layout?.card || !ending) ? PA.pillRect : window.__qa().cta;
    const r = PA.ctaRegions()[0];
    return r ? {x:r.x+r.w/2,y:r.y+r.h/2} : null;
}"""
CUSTOM_CTA_FITS = """() => {
    if (!PA.game.layoutViewport && PA.cfg.reconstructionContract !== 2) return true;
    const regions = PA.ctaRegions();
    const box = PA.layout.card || PA.layout.game;
    return regions.length === Number(PA.net.hasCTA()) && regions.every(r =>
        r.w > 0 && r.h > 0 && r.x >= box.x - .01 && r.y >= box.y - .01 &&
        r.x + r.w <= box.x + box.w + .01 && r.y + r.h <= box.y + box.h + .01);
}"""
PLAY_TARGET = """() => {
    const q = window.__qa();
    return q.playTarget || q.pieces?.[0] || PA.toClient(PA.view.w / 2, PA.view.h / 2);
}"""


def sim_time(page):
    return page.evaluate("PA.realTime")


def run(browser, mode, shots=False, net="web"):
    board = storyboard(mode) if shots and mode in STORY_MODES else []
    evidence_run = shots and mode in STORY_MODES and (args.require_motion_evidence or ("story" in only and bool(board)))
    ctx, page, log = open_page(browser, net, speed=1 if evidence_run else None,
                               touch=touch_input)
    if net in GATED:
        page.wait_for_function("window.__events.some(e => e.name === 'viewable')")
    touch = ctx.new_cdp_session(page) if touch_input else None

    def contact(kind, x=0, y=0):
        if touch:
            touch.send("Input.dispatchTouchEvent", {
                "type": {"start": "touchStart", "move": "touchMove", "end": "touchEnd"}[kind],
                "touchPoints": [] if kind == "end" else [{"x": x, "y": y}],
            })
        elif kind == "end":
            page.mouse.up()
        else:
            page.mouse.move(x, y)
            if kind == "start":
                page.mouse.down()

    tap = page.touchscreen.tap if touch else page.mouse.click
    vw, vh = PORTRAIT["width"], PORTRAIT["height"]
    origin = (vw * 0.5, vh * 0.78)
    pressed = False
    once = {"done": False}

    def touch_once(snap, t):
        # one tap on the play area, then hands off: the 2.5 s hint returns and the 10 s idle timeout ends the ad
        if not once["done"] and t >= 0.8:
            once["done"] = True
            point = page.evaluate(PLAY_TARGET)
            return {"click": (point["x"], point["y"])}
        return None
    policy = {"active": getattr(bot, "active", None), "fail": getattr(bot, "fail", None),
              "timeout": getattr(bot, "timeout", None),
              "touch_idle": touch_once}.get(mode)
    taken = {}
    required_frames = {n for row in motion_beats.values() if row["route"] == mode for n in row["frames"]} \
        if args.require_motion_evidence and evidence_run else set()
    if shots and "story" in only:
        required_frames.update(name for name, _ in board)

    def capture_story(evs, snap, t):
        for name, trig in board:
            if name in taken:
                continue
            at = None
            if "time" in trig:
                at = trig["time"]
            elif "event" in trig:
                hits = [e for e in evs if e["name"] == trig["event"]
                        and data_match(e.get("data"), trig.get("data", {}))]
                k = trig.get("nth", 0)
                if len(hits) > k:
                    at = hits[k]["t"] + trig.get("delay", 0)
            elif "snap" in trig and trig["snap"](snap):
                at = t
            if at is not None and t >= at and t - at <= trig.get("within", float("inf")):
                # Freeze after the next painted frame, so input callbacks and their pixels agree.
                frame_t = page.evaluate("""() => new Promise(resolve => requestAnimationFrame(() => {
                    window.__QA.pause = true; resolve(PA.realTime);
                }))""")
                try:
                    if "snap" in trig or frame_t - at <= trig.get("within", float("inf")):
                        page.screenshot(path=str(qa_dir / f"story_{name}.png"))
                        taken[name] = frame_t
                finally:
                    page.evaluate("window.__QA.pause = false")

    def sample_story():
        capture_story(events(page), page.evaluate("window.__qa()"), sim_time(page))

    t0 = time.time()
    max_prog, prog_missing = 0, False
    active_controls = None
    while True:
        evs = events(page)
        snap = page.evaluate("window.__qa()")
        if not has_event(evs, "endcard"):
            if snap.get("progress") is None:
                prog_missing = True
            else:
                max_prog = max(max_prog, snap["progress"])
        if mode == "active" and net == "web" and "controls" in only and active_controls is None and \
                has_event(evs, "firstTouch") and not has_event(evs, "endcard"):
            active_controls = page.evaluate(CONTROL_SCAN)
            page.evaluate("window.__QA.pause = true")
            try:
                page.screenshot(path=str(qa_dir / "controls_play.png"))
            finally:
                page.evaluate("window.__QA.pause = false")
        t = sim_time(page)
        end_elapsed = t - next((e["t"] for e in evs if e["name"] == "endcard"), float("inf"))
        if end_elapsed > (2.2 if required_frames <= taken.keys() else 5):
            break
        if t > args.timeout or time.time() - t0 > args.timeout / (1 if evidence_run else args.speed) + 30:
            break
        capture_story(evs, snap, t)
        if has_event(evs, "endcard"):
            if pressed:
                contact("end")
                pressed = False
            page.wait_for_timeout(16 if evidence_run else 40)
            continue
        act = policy(snap, t) if policy else None
        if act and "click" in act:
            if pressed:
                contact("end"); pressed = False
            tap(*act["click"])
        elif act and "drag" in act:
            # press, travel in steps, release: merge and draw-line games
            if pressed:
                contact("end"); pressed = False
            (x1, y1), (x2, y2) = act["drag"]
            contact("start", x1, y1)
            if evidence_run:
                sample_story()
            for step in range(1, 13):
                contact("move", x1 + (x2 - x1) * step / 12, y1 + (y2 - y1) * step / 12)
                if evidence_run:
                    sample_story()
            contact("end")
        elif act and "tap_rel" in act:
            if pressed:
                contact("end"); pressed = False
            tap(vw * act["tap_rel"][0], vh * act["tap_rel"][1])
        elif act and "move" in act:
            dx, dy = act["move"]
            r = 70 * snap.get("scale", 0.5625)
            if not pressed:
                contact("start", *origin); pressed = True
            contact("move", origin[0] + dx * r, origin[1] + dy * r)
        elif pressed:
            contact("end"); pressed = False
        page.wait_for_timeout(16 if evidence_run else 40)
    evs = events(page)
    final = page.evaluate("window.__qa()")
    res = next((e["data"] for e in evs if e["name"] == "result"), None)
    end = next((e["t"] for e in evs if e["name"] == "endcard"), None)
    out = {"result": res and res.get("result"), "endcard_at": end, "events": evs,
           "reconstruction": page.evaluate("!!PA.cfg.reconstruction"),
           "reconstruction_contract": page.evaluate("PA.cfg.reconstructionContract ?? null"),
           "has_cta": page.evaluate("""() => PA.net.hasCTA?.() ??
                                              (PA.net.name !== 'web' || !!PA.net.store?.())"""),
           "expects_auto": page.evaluate("""() => {
               const nets = PA.cfg.autoRedirectNetworks ?? ['web','google','applovin','unity','mraid','meta','moloco','mintegral','liftoff','pangle'];
               return Array.isArray(nets) && nets.includes(PA.net.name);
           }"""),
           "calls": page.evaluate("window.__cta.slice()"),
           "browser_opens": page.evaluate("window.__browserOpens.slice()"),
           "store_url": page.evaluate("PA.net.store?.() ?? null") if net == "web" else None,
           "errors": log["errors"], "requests": [u for u in log["requests"] if u not in ALLOWED_EXTERNAL],
           "max_progress": max(max_prog, final.get("progress") or 0) if mode != "idle" else max_prog,
           "progress_missing": prog_missing, "storyboard_frames": sorted(taken), "storyboard_times": taken,
           "result_data": res, "play_controls": active_controls}
    if audio_tracks is not None and net == "web" and mode == "active":
        out["audio"] = page.evaluate("""async () => {
            const hashes = {};
            for (const [name, uri] of Object.entries(PA.cfg.sounds || {})) {
                if (!uri.startsWith('data:audio/mpeg;base64,')) { hashes[name] = null; continue; }
                const bytes = Uint8Array.from(atob(uri.split(',')[1]), c => c.charCodeAt(0));
                const hash = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes));
                hashes[name] = Array.from(hash, b => b.toString(16).padStart(2, '0')).join('');
            }
            return {hashes, decoded: Object.keys(PA.audio.bufs), initialMusic: PA.cfg.music || null};
        }""")
    ctx.close()
    return out


def cta_check(browser, net, device="desktop"):
    user_agent, store_os = STORE_DEVICES.get(device, (None, "desktop"))
    init = ("Object.defineProperty(navigator, 'maxTouchPoints', {value: 5});"
            if device == "ipad_desktop_mode" else "")
    ctx, page, log = open_page(browser, net, speed=6, init=init, touch=bool(user_agent),
                               user_agent=user_agent)
    if net in GATED:
        page.wait_for_function("window.__events.some(e => e.name === 'viewable')")
    if net in LINK_TARGETS:
        expected_url = page.evaluate("""os => {
            const store = PA.cfg.store || {};
            const valid = value => {
                if (typeof value !== "string" || !/^https?:[/][/]/i.test(value.trim())) return null;
                try {
                    const {hostname, username, password} = new URL(value.trim());
                    return hostname && !username && !password ? value.trim() : null;
                } catch { return null; }
            };
            return os === "desktop" ? valid(store.android) || valid(store.ios) : valid(store[os]);
        }""", store_os)
        route_ok = page.evaluate("PA.net.store() ?? null") == expected_url
        if not expected_url or not page.evaluate("PA.net.hasCTA()"):
            unavailable = page.evaluate("""() => {
                PA.net.cta();
                return !PA.net.hasCTA() && !PA.pillRect && !PA.ctaRegions?.().length &&
                       window.__storeOpens.length === 0;
            }""")
            ctx.close()
            reason = "no_store_url_for_test_device" if not expected_url else "store_cta_unavailable"
            return {"skipped": reason, "store_route": route_ok,
                    "correct_availability": expected_url is None and unavailable,
                    "errors": log["errors"], "requests": [u for u in log["requests"] if u not in ALLOWED_EXTERNAL]}
    page.wait_for_function(CTA_TARGET, arg=False, timeout=20000)
    page.wait_for_timeout(300)
    tap = page.touchscreen.tap if user_agent else page.mouse.click
    boot_calls = page.evaluate("window.__cta.slice()")  # what the container saw at load (Mintegral: gameReady)
    pill = page.evaluate(CTA_TARGET, False)
    opening_unique = page.evaluate(CUSTOM_CTA_FITS)
    play_state = """() => ({touched:PA.input.touched, active:PA.session.active,
                          time:PA.session.playTime, progress:window.__qa().progress})"""
    opening_state = page.evaluate(play_state)
    first_calls = None
    if net in FIRST_TAP_NO_STORE:  # the first tap only starts the game; the second may open the store
        tap(pill["x"], pill["y"])
        page.wait_for_timeout(200)
        first_calls = page.evaluate("window.__cta.splice(0)")
    tap(pill["x"], pill["y"])
    page.wait_for_timeout(200)
    pill_calls = page.evaluate("window.__cta.splice(0)")
    opening_preserved = opening_state == page.evaluate(play_state)
    opening_audio = page.evaluate("""() => !(PA.cfg.audioUnlock === 'viewport' ||
        (PA.cfg.reconstruction && PA.cfg.reconstructionContract === 2)) ||
        (window.__events.some(e => e.name === 'audioActivation') && !!PA.audio.ctx)""")
    opening_store = page.evaluate("window.__storeOpens.splice(0)") if net in LINK_TARGETS else None
    page.wait_for_function("window.__events.some(e => e.name === %s)" % json.dumps(getattr(bot, "CTA_WAIT", "endcard")),
                           timeout=60000)
    page.wait_for_timeout(500)
    end_calls = page.evaluate("window.__cta.slice()")  # what the container saw when the end card appeared
    target = page.evaluate(CTA_TARGET, True)
    ending_unique = page.evaluate(CUSTOM_CTA_FITS)
    snapshot = "({phase: window.__qa().phase, progress: window.__qa().progress})"
    before = page.evaluate(snapshot)
    if net in LINK_TARGETS:
        page.evaluate("window.__storeOpens.length = 0")
    if target:
        tap(target["x"], target["y"])
    page.wait_for_timeout(300)
    calls = page.evaluate("window.__cta.slice()")[len(end_calls):]
    out = {"boot_calls": boot_calls, "first_calls": first_calls, "pill_calls": pill_calls, "end_calls": end_calls, "calls": calls,
           "unique": opening_unique and ending_unique,
           "opening_state_preserved": opening_preserved, "opening_audio_activation": opening_audio,
           "state_preserved": before == page.evaluate(snapshot), "errors": log["errors"],
           "requests": [u for u in log["requests"] if u not in ALLOWED_EXTERNAL]}
    if net in LINK_TARGETS:
        expected = [[expected_url, "_self", True, None]] if net == "web" else [expected_url]
        out["store_route"] = route_ok
        out["same_store"] = opening_store == expected == page.evaluate("window.__storeOpens")
    if net != "web":
        out["host_exit_no_browser_open"] = not page.evaluate("window.__browserOpens.length")
    if net == "google":
        out["host_exit_only"] = pill_calls == calls == ["ExitApi.exit"]
        page.evaluate("delete window.ExitApi")
        if target:
            tap(target["x"], target["y"])
        out["host_exit_only"] &= page.evaluate("window.__cta.slice()") == end_calls + calls
    ctx.close()
    return out


def gate_check(browser, net):
    """MRAID and Mintegral containers say when the ad may start: nothing may run before, it must run after, it
    must pause when the container hides the ad and resume when it shows it again (fake container timings:
    ready at 0.6 s, viewable or gameStart at 2.5 s). A tap before the start must do nothing, and a tab that turns
    visible while the container still hides the ad must not bring the sound back."""
    ctx, page, log = open_page(browser, net, speed=2)
    cx, cy = page.viewport_size["width"] / 2, page.viewport_size["height"] / 2
    page.wait_for_timeout(800)
    page.mouse.click(cx, cy)
    page.wait_for_timeout(100)
    before = {"real_time": page.evaluate("PA.realTime"),
              "touched": page.evaluate("PA.input.touched"),
              "viewable_event": any(e["name"] == "viewable" for e in events(page)),
              "audio_ctx_null": page.evaluate("PA.audio.ctx === null")}
    try:
        page.wait_for_function("window.__events.some(e => e.name === 'viewable') || PA.realTime > 0", timeout=15000)
    except PlaywrightTimeoutError:
        pass  # the ad never started: t_run stays 0 and gate_*_runs_after_viewable fails below
    page.wait_for_timeout(800)
    t_run = page.evaluate("PA.realTime")
    point = page.evaluate(PLAY_TARGET)
    page.mouse.click(point["x"], point["y"])  # valid play contact unlocks audio for the hold probe
    page.wait_for_timeout(300)
    page.evaluate("window.__fake.setViewable(false)")
    page.wait_for_timeout(200)
    t_hold_a = page.evaluate("PA.realTime")
    page.evaluate("Object.defineProperty(document, 'hidden', {configurable: true, get: () => false});"
                  "document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(800)
    t_hold_b = page.evaluate("PA.realTime")
    audio_held = page.evaluate("PA.audio.ctx ? PA.audio.ctx.state : null")
    page.evaluate("window.__fake.setViewable(true)")
    page.wait_for_timeout(800)
    t_resume = page.evaluate("PA.realTime")
    audio_resumed = page.evaluate("PA.audio.ctx ? PA.audio.ctx.state : null")
    ctx.close()
    return {"before": before, "t_run": t_run, "t_hold_a": t_hold_a, "t_hold_b": t_hold_b, "t_resume": t_resume,
            "audio_held": audio_held, "audio_resumed": audio_resumed,
            "errors": log["errors"], "requests": [u for u in log["requests"] if u not in ALLOWED_EXTERNAL]}


def hook_check(browser):
    """Untouched first seconds: visible motion by 1.5 s, including a fade that ends early."""
    ctx, page, log = open_page(browser, "web", speed=1)
    shots = {}
    for mark in (0, 0.6, 1.5):
        if mark:
            page.wait_for_function(f"PA.realTime >= {mark}")
        path = qa_dir / f"hook_{mark:.1f}s.png"
        page.screenshot(path=str(path))
        shots[mark] = Image.open(path).convert("L").resize((90, 160))
    audio_off = page.evaluate("PA.audio.ctx === null")
    # Verify core i18n plus the legacy Simplified Chinese runtime CTA.
    i18n_ctas = page.evaluate("""() => {
        if (!window.PA || !PA.i18n || !PA.t) return null;
        const orig = PA.i18n.lang;
        const out = {};
        for (const l of ['en', 'es', 'pt', 'zh']) {
            PA.i18n.set(l);
            out[l] = PA.t('cta');
        }
        PA.i18n.set(orig);
        return out;
    }""")
    ctx.close()
    def difference(first, second):
        return sum(1 for p, q in zip(first.tobytes(), second.tobytes()) if abs(p - q) > 12) / (90 * 160)
    changed = max(difference(shots[0], shots[0.6]), difference(shots[0], shots[1.5]),
                  difference(shots[0.6], shots[1.5]))
    return {"changed_pixels": round(changed, 4), "audio_off_before_touch": audio_off,
            "i18n_ctas": i18n_ctas,
            "errors": log["errors"], "requests": log["requests"]}


def controls_check(browser):
    """Reject known runtime/DOM controls. Review custom canvas controls visually as well."""
    ctx, page, log = open_page(browser, "web", speed=6)
    page.wait_for_function("PA.realTime > 0.1")
    opening = page.evaluate(CONTROL_SCAN)
    page.screenshot(path=str(qa_dir / "controls_opening.png"))
    page.wait_for_function("window.__events.some(e => e.name === 'endcard')", timeout=90000)
    page.wait_for_timeout(400)
    ending = page.evaluate(CONTROL_SCAN)
    page.screenshot(path=str(qa_dir / "controls_ending.png"))
    ctx.close()
    return {"opening": opening, "ending": ending,
            "errors": log["errors"], "requests": log["requests"]}


def i18n_check(browser):
    results = {}
    errors, requests = [], []
    probes = [
        ("device_zh_defaults_en", "zh-CN", "", None, "en"),
        ("device_pt_defaults_en", "pt-BR", "", None, "en"),
        ("url_zh", "en-US", "?lang=zh", None, "zh"),
        ("invalid_override", "pt-BR", "?lang=en-!", None, "en"),
        ("unsupported_device", "qaa", "", None, "en"),
        ("host_over_device", "pt-BR", "", "es", "es"),
        ("url_over_host", "pt-BR", "?lang=en", "es", "en"),
    ]
    ctx, page, log = open_page(browser)
    localization = page.evaluate(r"""() => {
        const dict = PA.cfg.i18n || {};
        const keys = Object.keys(dict.en || {});
        const placeholders = s => [...s.matchAll(/\{(\w+)\}/g)].map(m => m[1]).sort().join(",");
        const locales = Object.keys(dict);
        const completeness = {};
        for (const locale of new Set([...(keys.length ? ["es", "pt"] : []),
                                     ...locales.filter(l => l !== "en")])) {
            const missing = keys.filter(key => {
                const text = dict[locale]?.[key];
                return typeof text !== "string" || !text.trim()
                    || (typeof dict.en[key] === "string" && placeholders(text) !== placeholders(dict.en[key]));
            });
            completeness[locale] = {missing_or_invalid: missing, has_base_keys: keys.length > 0};
        }
        return {locales, completeness};
    }""")
    ctx.close()
    errors.extend(log["errors"])
    requests.extend(log["requests"])
    locales = {key.lower(): key for key in localization["locales"]}
    probes.extend((f"url_{locale}", "zh-CN", f"?lang={regional}", None,
                   locales.get(regional.lower(), locale))
                  for locale, regional in (("es", "es-ES"), ("pt", "pt-PT")))
    for locale, regional in (("ja", "ja-JP"), ("ko", "ko-KR"), ("de", "de-DE"), ("fr", "fr-FR")):
        expected = locales.get(regional.lower(), locales.get(locale, "en"))
        probes.append((f"url_{locale}", "en-US", f"?lang={regional}", None, expected))
    for region in ("HK", "TW"):
        expected = (locales.get(f"zh-{region.lower()}") or
                    locales.get(f"zh-hant-{region.lower()}") or locales.get("zh-hant", "en"))
        probes.append((f"url_zh_{region.lower()}", "en-US", f"?lang=zh-{region}", None, expected))
    for label, locale, query, host, expected in probes:
        init = ("""Object.defineProperty(window, 'GAME_CFG', {
            configurable: true, set(cfg) {
                cfg.lang = %s;
                Object.defineProperty(window, 'GAME_CFG', {value: cfg, writable: true, configurable: true});
            }
        });""" % json.dumps(host)) if host else ""
        ctx, page, log = open_page(browser, locale=locale, query=query, init=init)
        actual = page.evaluate("""() => {
            const cfg = PA.cfg;
            const previous = cfg.i18n;
            const key = '__qa_missing_translation';
            try {
                cfg.i18n = {...previous, en: {...previous?.en, [key]: 'English fallback'}};
                return {lang: PA.i18n.lang, html_lang: document.documentElement.lang,
                        fallback: PA.t(key), cta: PA.t("cta")};
            } finally { cfg.i18n = previous; }
        }""")
        results[label] = {**actual, "expected": expected}
        ctx.close()
        errors.extend(log["errors"])
        requests.extend(log["requests"])
    return {"results": results, "completeness": localization["completeness"],
            "errors": errors, "requests": requests}


def viewport_audio_check(browser):
    results = {}
    for touch in (False, True):
        ctx, page, log = open_page(browser, speed=1, touch=touch)
        try:
            if not page.evaluate("""() => PA.cfg.audioUnlock === 'viewport' ||
                    (PA.cfg.reconstruction && PA.cfg.reconstructionContract === 2)"""):
                return None
            page.wait_for_function("PA.realTime > 0.1")
            blank = page.evaluate("""type => {
                const {W,H,gx,gy,gw,gh} = PA.view;
                const inside = (x,y,r) => x >= r.x && x <= r.x+r.w && y >= r.y && y <= r.y+r.h;
                const ctas = PA.ctaRegions();
                for (const fx of [.01,.99,.1,.9,.25,.5,.75]) for (const fy of [.01,.99,.1,.9,.25,.5,.75]) {
                    const x = Math.round(W*fx), y = Math.round(H*fy);
                    if (ctas.some(r => inside(x,y,r))) continue;
                    const p = PA.toLogical(x,y);
                    if (((PA.layout || PA.game.acceptsPointer) &&
                        !inside(x,y,{x:gx,y:gy,w:gw,h:gh})) ||
                        (PA.game.acceptsPointer && !PA.game.acceptsPointer(p.x,p.y,type))) return {x,y};
                }
                return null;
            }""", "touch" if touch else "mouse")
            label = "touch" if touch else "mouse"
            if not blank:
                # Strict recordings have an outside-board margin; a creative may play anywhere.
                if page.evaluate("PA.cfg.reconstruction && PA.cfg.reconstructionContract === 2"):
                    results[f"{label}_blank_found"] = False
                continue
            snapshot = "() => [window.__qa().progress, PA.session.playTime, PA.session.active, PA.input.taps]"
            before = page.evaluate(snapshot)
            (page.touchscreen.tap if touch else page.mouse.click)(blank["x"], blank["y"])
            expects_music = page.evaluate("!!PA.cfg.music")
            try:
                page.wait_for_function("""music => PA.audio.ctx?.state === 'running' &&
                    (!music || window.__events.some(e => e.name === 'music_start'))""",
                                       arg=expects_music, timeout=2500)
                running = True
            except PlaywrightTimeoutError:
                running = False
            evs = events(page)
            results[f"{label}_audio_only"] = (running and has_event(evs, "audioActivation") and
                not has_event(evs, "firstTouch") and not has_event(evs, "audio_play") and
                not page.evaluate("window.__cta.length") and before == page.evaluate(snapshot))
            results[f"{label}_page_clean"] = not log["errors"] and not log["requests"]
        finally:
            ctx.close()
    return results


def reconstruction_sweep(page):
    prev = None
    continuous = True
    coherent = True
    lower_right = False
    portrait = None
    for width in range(360, 1441, 24):
        page.set_viewport_size({"width": width, "height": 667})
        page.wait_for_function("w => PA.view.W === w && (!PA.net.hasCTA() || PA.ctaRegions().length > 0)",
                               arg=width, timeout=5000)
        sample = page.evaluate("""() => {
            const {game, card} = PA.layout;
            const inside = r => r.x >= 0 && r.y >= 0 && r.w > 0 && r.h > 0 &&
                r.x+r.w <= PA.view.W+.01 && r.y+r.h <= PA.view.H+.01;
            const disjoint = !card || game.y+game.h <= card.y+.01 || game.x+game.w <= card.x+.01;
            return {game, card, ok:inside(game) && (!card || inside(card)) && disjoint &&
                (!!card === PA.net.hasCTA())};
        }""")
        coherent &= sample["ok"] and page.evaluate(CUSTOM_CTA_FITS)
        game, card = sample["game"], sample["card"]
        if card:
            lower_right |= (card["x"] + card["w"]/2 > game["x"] + game["w"]/2 + 12 and
                            card["y"] + card["h"]/2 > game["y"] + game["h"]/2 + 24)
        if prev is not None:
            for key in ("game", "card"):
                if sample[key]:
                    continuous &= all(abs(sample[key][axis] - prev[key][axis]) <= 60 for axis in ("x", "y", "w", "h"))
        else:
            portrait = sample
        prev = sample
    a, b = portrait, prev
    edges = not a["card"] or (
        a["card"]["y"] >= a["game"]["y"] + a["game"]["h"] - .01 and
        b["card"]["x"] >= b["game"]["x"] + b["game"]["w"] - .01 and
        abs((b["card"]["y"] + b["card"]["h"]/2) - (b["game"]["y"] + b["game"]["h"]/2)) <= 1
    )
    return {"disjoint_and_aligned": coherent, "continuous": continuous, "card_anchors": edges,
            "lower_right_transition": not a["card"] or lower_right}


def orientation_shots(browser):
    results = {}
    viewports = [("iphone_se", {"width": 375, "height": 667}),
                     ("iphone_15", {"width": 393, "height": 852}),
                     ("android_tall", {"width": 412, "height": 915}),
                     ("landscape", {"width": 844, "height": 390}),
                     ("tablet", {"width": 768, "height": 1024})]
    for name, vp in viewports:
        ctx, page, log = open_page(browser, "web", vp, speed=1, touch=name != "desktop")
        page.wait_for_function("PA.realTime > 0.3")
        page.screenshot(path=str(qa_dir / f"view_{name}.png"))
        results[name] = page.evaluate("""() => {
            if (PA.cfg.reconstruction && PA.cfg.reconstructionContract === 2) {
                const {game, card} = PA.layout;
                const cfg = PA.cfg.downloadCard || {};
                const guide = PA.cfg.hand || {};
                const hasCTA = PA.net.hasCTA();
                return {reserved_card: !!card === hasCTA, inside: game.w > 0 && game.h > 0 &&
                          game.x >= 0 && game.y >= 0 && game.x + game.w <= PA.view.W + .01 &&
                          game.y + game.h <= PA.view.H + .01,
                        background: !!PA.img[PA.cfg.background]?.naturalWidth,
                        hint: ["custom","none"].includes(PA.cfg.guideKind) ||
                              (!!PA.img.__hand?.naturalWidth &&
                               [guide.tipX,guide.tipY].every(v => Number.isFinite(v) && v >= 0 && v <= 1)),
                        icon: !hasCTA || !!PA.img[cfg.icon]?.naturalWidth,
                        copy: !hasCTA || (!!cfg.name?.trim() && !!cfg.copyKey &&
                              !!PA.cfg.i18n?.en?.[cfg.copyKey]?.trim()),
                        valid_play_contact: typeof PA.game.acceptsPointer === 'function'};
            }
            if (PA.game.layoutViewport) {
                const regions = PA.ctaRegions();
                const inside = (r, box) => r.w > 0 && r.h > 0 && r.x >= box.x - .01 && r.y >= box.y - .01 &&
                    r.x + r.w <= box.x + box.w + .01 && r.y + r.h <= box.y + box.h + .01;
                const {game, card} = PA.layout;
                const within = {x:0, y:0, w:PA.view.W, h:PA.view.H};
                return {inside: inside(game, within), single_download: regions.length === Number(PA.net.hasCTA()),
                        download_bounds: regions.every(r => inside(r, card || game)),
                        background: !PA.cfg.reconstruction || !!PA.img[PA.cfg.background]?.naturalWidth,
                        hint: !PA.cfg.reconstruction || ["custom","none"].includes(PA.cfg.guideKind) ||
                              !!PA.img.__hand?.naturalWidth};
            }
            if (!PA.layout)
                return /^https?:\\/\\//i.test(PA.net.store() || '') ? {persistent_download_layout: false} : null;
            const {game, card} = PA.layout;
            const inside = r => r.x >= 0 && r.y >= 0 && r.x + r.w <= PA.view.W + .01 &&
                                r.y + r.h <= PA.view.H + .01;
            return {inside: inside(game) && inside(card),
                    disjoint: game.x + game.w <= card.x || card.x + card.w <= game.x ||
                              game.y + game.h <= card.y || card.y + card.h <= game.y,
                    background: !!PA.img[PA.cfg.background]?.naturalWidth,
                    hint: ["custom", "none"].includes(PA.cfg.guideKind) || !!PA.img.__hand?.naturalWidth,
                    icon: !!PA.img[PA.cfg.downloadCard?.icon]?.naturalWidth,
                    copy: !!PA.cfg.downloadCard?.name && !!(PA.cfg.downloadCard.copy || PA.cfg.downloadCard.copyKey),
                    music: !!PA.cfg.music && !!PA.cfg.sounds?.[PA.cfg.music]};
        }""")
        if results[name] is not None and audio_tracks is not None:
            results[name].pop("music", None)  # Audio may intentionally start in a later scene or be omitted.
        if results[name] is not None and results[name].get("persistent_download_layout") is not False and \
                page.evaluate(r"/^https?:\/\//i.test(PA.net.store() || '')"):
            card = page.evaluate(CTA_TARGET, False)
            if card:
                tap = page.mouse.click if name == "desktop" else page.touchscreen.tap
                tap(card["x"], card["y"])
            results[name]["card_hit"] = bool(card) and page.evaluate(
                "window.__cta.filter(call => call === 'window.open').length === 1 && !PA.input.touched")
        ctx.close()
        if name == "iphone_se" and results[name] is not None:
            viewports.extend([("transition", {"width": 820, "height": 768}),
                              ("desktop", {"width": 1440, "height": 900})])
    if "reserved_card" in (results.get("iphone_se") or {}):
        ctx, page, log = open_page(browser, "web", speed=1)
        try:
            results["sweep"] = reconstruction_sweep(page)
            results["sweep"]["blank_audio_probed"] = (
                "hook" not in only or all(report.get("viewport_audio", {}).get(f"{p}_audio_only")
                                          for p in ("mouse", "touch")))
            results["sweep"]["page_clean"] = not log["errors"] and not log["requests"]
        except PlaywrightTimeoutError:
            results["sweep"] = {"layout_renders": False}
        finally:
            ctx.close()
    return results


def compare_sheet(names=None, output="storyboard_vs_real.jpg"):
    pairs = getattr(bot, "COMPARE", {})
    if names is None:
        captured = {name for mode in STORY_MODES
                    for name in report["runs"].get(mode, {}).get("storyboard_frames", [])}
        names = [n for attr in STORY_MODES.values() for n, _ in getattr(bot, attr, []) if n in captured]
    if not names:
        return
    H = 640
    font = ImageFont.load_default(size=26) if hasattr(ImageFont, "load_default") else None
    tiles = []
    for n in names:
        ad = Image.open(qa_dir / f"story_{n}.png").convert("RGB")
        ad = ad.resize((round(ad.width * H / ad.height), H))
        real = pairs.get(n)
        if real and (root / real).exists():
            im = Image.open(root / real).convert("RGB")
            im = im.resize((round(im.width * H / im.height), H))
            tile = Image.new("RGB", (ad.width + im.width + 12, H + 44), "white")
            tile.paste(im, (0, 44)); tile.paste(ad, (im.width + 12, 44))
            ImageDraw.Draw(tile).text((8, 8), f"{n}: real gameplay | playable", fill="black", font=font)
        else:
            tile = Image.new("RGB", (ad.width, H + 44), "white")
            tile.paste(ad, (0, 44))
            ImageDraw.Draw(tile).text((8, 8), n, fill="black", font=font)
        tiles.append(tile)
    W = sum(t.width for t in tiles) + 16 * (len(tiles) + 1)
    sheet = Image.new("RGB", (W, H + 44 + 32), "#e9eef5")
    x = 16
    for t in tiles:
        sheet.paste(t, (x, 16)); x += t.width + 16
    sheet.save(qa_dir / output, quality=88)


def verify_motion_evidence():
    pairs = getattr(bot, "COMPARE", {})
    result = {}

    def has_change(paths):
        fingerprints = []
        for path in paths:
            with Image.open(path) as image:
                pixels = image.convert("RGB")
                fingerprints.append((pixels.size, hashlib.sha256(pixels.tobytes()).digest()))
        return len(set(fingerprints)) > 1

    for beat, row in motion_beats.items():
        names = row["frames"]
        captured = report["runs"][row["route"]]["storyboard_times"]
        times = [captured.get(name) for name in names]
        detail = {"kind": row["kind"], "route": row["route"], "frames": names,
                  "capture_times_s": times, "source_frames": [pairs.get(name) for name in names]}
        result[beat] = detail
        if None in times or not times[0] < times[1] < times[2]:
            detail["error"] = "missing or out-of-order playable captures"
            continue
        if not all(isinstance(p, str) and p for p in detail["source_frames"]):
            detail["error"] = "missing COMPARE source frame"
            continue
        try:
            originals = [root / p for p in detail["source_frames"]]
            screenshots = [qa_dir / f"story_{name}.png" for name in names]
            if not has_change(originals) or not has_change(screenshots):
                detail["error"] = "all three source or all three playable captures are identical"
                continue
            detail["comparison"] = f"motion_{beat}.jpg"
            compare_sheet(names, detail["comparison"])
        except (OSError, ValueError) as exc:
            detail.pop("comparison", None)
            detail["error"] = f"motion evidence unreadable: {exc}"
    report["motion_evidence"] = {"beats": result, "source_not_shown": motion_absent,
                                 "visual_review_required": True}


@contextmanager
def playwright_temp_dir():
    # AGS can inject a TMPDIR whose parent is absent. Only the QA child uses this private dir.
    with tempfile.TemporaryDirectory(prefix=".playwright-", dir=qa_dir) as path:
        previous = os.environ.get("TMPDIR")
        os.environ["TMPDIR"] = path
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("TMPDIR", None)
            else:
                os.environ["TMPDIR"] = previous


with playwright_temp_dir(), sync_playwright() as pw:
    browser = chromium(pw)
    story_shots = bool({"shots", "story"} & only)
    if "hook" in only:
        report["runs"]["hook"] = hook_check(browser)
        viewport_audio = viewport_audio_check(browser)
        if viewport_audio is not None:
            report["viewport_audio"] = viewport_audio
    if "idle" in only:
        report["runs"]["idle"] = run(browser, "idle", shots=story_shots)
    if "touch_idle" in only:
        report["runs"]["touch_idle"] = run(browser, "touch_idle")
    if "active" in only:
        report["runs"]["active"] = run(browser, "active", shots=story_shots)
    if "fail" in only and callable(getattr(bot, "fail", None)):
        report["runs"]["fail"] = run(browser, "fail", shots=story_shots)
    if "timeout" in only and callable(getattr(bot, "timeout", None)):
        report["runs"]["timeout"] = run(browser, "timeout")
    for net in sorted(auto_targets - {"web"}):
        report["runs"][f"active_{net}"] = run(browser, "active", net=net)
        if "fail" in only and callable(getattr(bot, "fail", None)):
            report["runs"][f"fail_{net}"] = run(browser, "fail", net=net)
        if "timeout" in only and callable(getattr(bot, "timeout", None)):
            report["runs"][f"timeout_{net}"] = run(browser, "timeout", net=net)
    if "controls" in only:
        report["runs"]["controls"] = controls_check(browser)
    if "cta" in only:
        for net in CTA_API:
            if net in targets:
                report["runs"][f"cta_{net}"] = cta_check(browser, net)
                if net in LINK_TARGETS:
                    for device in STORE_DEVICES:
                        report["runs"][f"cta_{net}_{device}"] = cta_check(browser, net, device)
    if "gate" in only:
        for net in GATED:
            if net in targets:
                report["runs"][f"gate_{net}"] = gate_check(browser, net)
    if "i18n" in only:
        report["runs"]["i18n"] = i18n_check(browser)
    if "shots" in only:
        report["viewports"] = orientation_shots(browser)
    if story_shots:
        if args.require_motion_evidence:
            verify_motion_evidence()
        elif "story" in only:
            compare_sheet([name for mode in STORY_MODES if mode in report["runs"]
                           for name, _ in storyboard(mode)
                           if name in report["runs"][mode]["storyboard_times"]])
        else:
            compare_sheet()
    browser.close()

R, C = report["runs"], report["checks"]
if "story" in only:
    for mode in STORY_MODES.keys() & R.keys():
        names = {name for name, _ in storyboard(mode)}
        if names:
            C[f"{mode}_story_captured"] = names <= R[mode]["storyboard_times"].keys()
for beat, detail in report.get("motion_evidence", {}).get("beats", {}).items():
    C[f"motion_evidence_{beat}"] = "error" not in detail
if "i18n" in R:
    for label, actual in R["i18n"]["results"].items():
        C[f"i18n_{label}"] = (actual["lang"] == actual["expected"] == actual["html_lang"]
                              and actual["fallback"] == "English fallback" and bool(actual["cta"]))
    for locale, coverage in R["i18n"]["completeness"].items():
        C[f"i18n_copy_{locale}_complete"] = coverage["has_base_keys"] and not coverage["missing_or_invalid"]
if "hook" in R:
    R["hook"]["motion_detected"] = R["hook"]["changed_pixels"] >= 0.015
    C["audio_off_before_first_touch"] = R["hook"]["audio_off_before_touch"]
    ctas = R["hook"].get("i18n_ctas") or {}
    C["i18n_4_langs_ready"] = (
        all(bool(ctas.get(l)) for l in ("en", "es", "pt", "zh"))
        and len(set(ctas.values())) >= 3
    )
    for label, ok in report.get("viewport_audio", {}).items():
        C[f"viewport_audio_{label}"] = ok
if "idle" in R:
    C["idle_reaches_endcard"] = R["idle"]["endcard_at"] is not None
    C["idle_never_opens_store"] = "window.open" not in R["idle"]["calls"]
    # never-autoplay rule: an untouched viewer sees nothing play, then the end card by the 10 s idle timeout
    C["idle_never_autoplays"] = not R["idle"]["progress_missing"] and R["idle"]["max_progress"] == 0
    C["idle_timeout_endcard_by_15s"] = R["idle"]["endcard_at"] is not None and R["idle"]["endcard_at"] <= 15
if "touch_idle" in R:
    C["touch_once_then_idle_reaches_endcard"] = R["touch_idle"]["endcard_at"] is not None
if "controls" in R:
    views = [R["controls"]["opening"], R["controls"]["ending"]]
    if R.get("active", {}).get("play_controls") is not None:
        views.append(R["active"]["play_controls"])
    C["no_mute_or_replay_controls"] = all(not any(view.values()) for view in views)
if "active" in R:
    route = R["active"]
    expectation = getattr(bot, "ACTIVE_EXPECT", {})
    C["active_core_progress"] = (has_event(route["events"], "firstTouch") and not route["progress_missing"]
                                 and route["max_progress"] > 0 and
                                 route["max_progress"] >= expectation.get("min_progress", 0))
    C["active_reports_result"] = isinstance(route["result_data"], dict) and bool(route["result"])
    if "result" in expectation:
        key = "active_wins" if expectation["result"] == "win" else "active_matches_expected_result"
        C[key] = route["result"] == expectation["result"]
    if "event" in expectation:
        C["active_core_event"] = any(e["name"] == expectation["event"] and
                                     data_match(e.get("data"), expectation.get("data", {}))
                                     for e in route["events"])
    if route["reconstruction"] and audio_tracks is None:
        C["reconstruction_music_starts"] = has_event(route["events"], "music_start")
        C["reconstruction_audio_decodes"] = not has_event(route["events"], "audio_decode_failed")
    C["active_reaches_endcard"] = R["active"]["endcard_at"] is not None
    if getattr(bot, "ACTIVE_LENGTH", None) is not None:
        lo, hi = bot.ACTIVE_LENGTH
        C[f"active_length_{lo:g}_{hi:g}s"] = (R["active"]["endcard_at"] is not None
                                             and lo <= R["active"]["endcard_at"] <= hi)
if "fail" in R:
    C["fail_path_loses"] = R["fail"]["result"] not in (None, "win") and R["fail"]["endcard_at"] is not None
    if args.require_fail:
        fail_events = R["fail"]["events"]
        end = next((i for i, e in enumerate(fail_events) if e["name"] == "sessionEnd"), len(fail_events))
        attempts = [e for e in fail_events[:end] if e["name"] == "fail_attempt"]
        C["fail_path_counts_real_failures"] = (
            has_event(fail_events[:end], "firstTouch") and end < len(fail_events) and
            len(attempts) == fail_expect["fails"] and
            data_match(fail_events[end].get("data"), {"reason": "fails", "fails": fail_expect["fails"]})
        )
        if fail_expect.get("event"):
            C["fail_path_gameplay_event"] = any(
                e["name"] == fail_expect["event"] and data_match(e.get("data"), fail_expect.get("data", {}))
                for e in fail_events[:end])
if audio_tracks is not None:
    audio = R["active"]["audio"]
    expected_hashes = {name: row["sha256"] for name, row in audio_tracks.items()}
    music_names = {name for name, row in audio_tracks.items() if row["kind"] == "music"}
    C["selected_audio_embedded"] = audio["hashes"] == expected_hashes
    C["selected_audio_decodes"] = set(audio["decoded"]) == set(expected_hashes)
    C["selected_initial_music"] = audio["initialMusic"] is None or audio["initialMusic"] in music_names
    if args.require_bgm:
        events = R["active"]["events"]
        end = next((i for i, e in enumerate(events) if e["name"] in ("result", "endcard")), len(events))
        activation = next((i for i, e in enumerate(events[:end]) if e["name"] == "audioActivation"), None)
        touch = activation if activation is not None else next(
            (i for i, e in enumerate(events[:end]) if e["name"] == "firstTouch"), end)
        C["selected_bgm_starts_during_play"] = any(
            e["name"] == "music_start" and (e.get("data") or {}).get("name") in music_names
            for e in events[touch + 1:end]
        )
    for mode in ("active", "fail"):
        if mode not in R:
            continue
        route_events = R[mode]["events"]
        first_touch = next((i for i, e in enumerate(route_events) if e["name"] == "firstTouch"), None)
        played = {(e["name"], (e.get("data") or {}).get("name"))
                  for e in route_events[first_touch + 1:]} if first_touch is not None else set()
        if mode == "active" and audio["initialMusic"]:
            activation = next((i for i, e in enumerate(route_events) if e["name"] == "audioActivation"), first_touch)
            C["selected_initial_music_starts_after_touch"] = activation is not None and any(
                e["name"] == "music_start" and (e.get("data") or {}).get("name") == audio["initialMusic"]
                for e in route_events[activation + 1:])
        for name, row in audio_tracks.items():
            if row.get("probe") == mode:
                event = "music_start" if row["kind"] == "music" else "audio_play"
                C[f"selected_audio_{name}_plays_{mode}"] = (event, name) in played
for net in sorted(auto_targets | {"web"}):
    api = CTA_API[net]
    for mode in ("active", "fail", "timeout"):
        key = mode if net == "web" else f"{mode}_{net}"
        if key not in R:
            continue
        route = R[key]
        ending = next((e for e in route["events"] if e["name"] == "sessionEnd"), None)
        reason = (ending.get("data") or {}).get("reason") if ending else None
        if mode == "timeout":
            C[f"{key}_reaches_active_play_cap"] = (reason == "time" and route["endcard_at"] is not None and
                                                   29.8 <= ending["data"].get("playTime", -1) <= 30.3)
        terminal = reason in ("successes", "fails", "time", "win")
        if terminal and route["has_cta"] and (net == "web" or net in auto_targets):
            C[f"{key}_terminal_cta_enabled"] = route["expects_auto"]
        expected = route["has_cta"] and route["expects_auto"] and terminal
        if expected:
            automatic = [e for e in route["events"]
                         if e["name"] == "cta" and (e.get("data") or {}).get("auto")]
            C[f"{key}_calls_terminal_cta"] = (route["endcard_at"] is not None
                                               and route["calls"].count(api) == 1
                                               and len(automatic) == 1)
            if len(automatic) == 1:
                delay = automatic[0]["t"] - ending["t"]
                C[f"{key}_terminal_cta_timing"] = 1 <= delay <= 2 if reason == "time" else 0 <= delay <= 0.1
        else:
            C[f"{key}_no_automatic_store"] = api not in route["calls"]
        if net == "web" and expected:
            C[f"{key}_terminal_store_same_page"] = (
                len(route["browser_opens"]) == 1
                and route["browser_opens"][0][:2] == [route["store_url"], "_self"]
                and route["browser_opens"][0][3] is None
            )
        elif net != "web":
            C[f"{key}_terminal_host_exit_no_browser_open"] = not route["browser_opens"]
for name, checks in report.get("viewports", {}).items():
    if checks is not None:
        for check, ok in checks.items():
            C[f"reconstruction_{name}_{check}"] = ok
if args.require_reconstruction:
    C["recording_reconstruction_enabled"] = bool(R["active"]["reconstruction"])
    C["recording_reconstruction_contract_v2"] = R["active"]["reconstruction_contract"] == 2
    C["recording_responsive_layout_present"] = all(
        report["viewports"].get(name) for name in
        ("iphone_se", "iphone_15", "android_tall", "landscape", "tablet", "transition", "desktop", "sweep"))
for net, api in CTA_API.items():
    for suffix in ("", *(f"_{device}" for device in STORE_DEVICES)):
        key = f"cta_{net}{suffix}"
        if key not in R:
            continue
        run_cta = R[key]
        if net != "web" and not run_cta.get("skipped"):
            C[f"{key}_host_exit_no_browser_open"] = run_cta["host_exit_no_browser_open"]
        if net in LINK_TARGETS:
            C[f"{key}_store_route"] = run_cta["store_route"]
            if run_cta.get("skipped"):
                C[f"{key}_correct_availability"] = run_cta["correct_availability"]
                continue
            same_store_check = "same_store_same_page" if net == "web" else "same_store"
            C[f"{key}_{same_store_check}"] = run_cta["same_store"]
        C[f"{key}_endcard_calls_{api}"] = api in run_cta["calls"]
        C[f"{key}_single_download_entry"] = run_cta["unique"]
        C[f"{key}_opening_does_not_start_play"] = run_cta["opening_state_preserved"]
        C[f"{key}_opening_audio_activation"] = run_cta["opening_audio_activation"]
        C[f"{key}_preserves_end_state"] = run_cta["state_preserved"]
        C[f"{key}_pill_calls_{api}"] = api in run_cta["pill_calls"]
        if net == "google":
            C[f"{key}_host_exit_only"] = run_cta["host_exit_only"]
        if net in FIRST_TAP_NO_STORE:
            C[f"{key}_first_tap_never_opens_store"] = api not in run_cta["first_calls"]
if "cta_mintegral" in R:
    C["cta_mintegral_load_calls_gameReady"] = "gameReady" in R["cta_mintegral"]["boot_calls"]
    C["cta_mintegral_endcard_signals_gameEnd"] = "gameEnd" in R["cta_mintegral"]["end_calls"]
if "cta_liftoff" in R:
    C["cta_liftoff_endcard_posts_complete"] = "postMessage:complete" in R["cta_liftoff"]["end_calls"]
for net in GATED:
    g = R.get(f"gate_{net}")
    if g:
        C[f"gate_{net}_nothing_runs_before_viewable"] = (g["before"]["real_time"] == 0 and not g["before"]["viewable_event"]
                                                         and g["before"]["audio_ctx_null"] and not g["before"]["touched"])
        C[f"gate_{net}_runs_after_viewable"] = g["t_run"] > 0.3
        C[f"gate_{net}_pauses_when_hidden"] = (abs(g["t_hold_b"] - g["t_hold_a"]) < 0.02
                                               and g["audio_held"] == "suspended")
        C[f"gate_{net}_resumes"] = g["t_resume"] > g["t_hold_b"] + 0.3 and g["audio_resumed"] == "running"
C["zero_network_requests"] = all(not r.get("requests") for r in R.values())
C["no_console_errors"] = all(not r.get("errors") for r in R.values())
# size: meta's HTML <= 2 MB, google's ZIP <= 5 MB, every other built network's deliverable <= 5 MB
import zipfile
for net in API:
    if net not in targets:
        continue
    d = root / "dist" / net
    z = d / f"{root.name}-{net}.zip"
    if net == "meta":
        f, limit = d / "index.html", 2 * MB
    elif net == "google":
        f, limit = z, 5 * MB
    else:
        f, limit = (z if z.exists() else d / "index.html"), 5 * MB
    if f.exists():
        report["sizes"][net] = f.stat().st_size
        C[f"{net}_size_ok"] = f.stat().st_size <= limit
    if net in ("google", "liftoff", "pangle", "meta"):
        if not z.is_file():
            C[f"package_ok_{net}"] = False
            continue
        try:
            with zipfile.ZipFile(z) as archive:
                ok = (archive.namelist().count("index.html") == 1
                      and archive.read("index.html") == (d / "index.html").read_bytes())
                if net == "pangle":
                    config = json.loads(archive.read("config.json"))
                    orientation = config.get("playable_orientation") if isinstance(config, dict) else None
                    ok = ok and type(orientation) is int and orientation in (0, 1, 2)
                    if args.orientation:
                        C["pangle_orientation_matches"] = orientation == {"both": 0, "portrait": 1, "landscape": 2}[args.orientation]
                if net == "google" and args.orientation:
                    orientation = "portrait,landscape" if args.orientation == "both" else args.orientation
                    matches = re.findall(rb'<meta\s+name="ad\.orientation"\s+content="([^"]+)"', archive.read("index.html"))
                    C["google_orientation_matches"] = matches == [orientation.encode()]
        except (KeyError, ValueError, zipfile.BadZipFile):
            ok = False
        C[f"package_ok_{net}"] = ok
if report["artifacts_sha256"] != artifact_hashes():
    C["artifacts_unchanged_during_qa"] = False
name = "report.json" if args.profile or full else "report_" + "+".join(sorted(only)) + ".json"
passed = all(C.values())
report["passed"] = passed
path = qa_dir / name
if args.profile:
    pending = path.with_suffix(".tmp")  # Each explicit run has its own directory.
    pending.write_text(json.dumps(report, indent=2), encoding="utf-8")
    pending.replace(path)
else:
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
print(f"QA report ({report['profile']}): {path.relative_to(root).as_posix()}")
for k, v in C.items():
    print(("PASS " if v else "FAIL ") + k)
for name, r in R.items():
    print(f"{name}: result={r.get('result')} endcard_at={r.get('endcard_at')} calls={r.get('calls')} "
          f"errors={len(r.get('errors', []))} requests={len(r.get('requests', []))}")
sys.exit(0 if passed else 1)

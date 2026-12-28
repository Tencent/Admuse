"""Disposable Chromium session. The caller must enter a fresh Linux network namespace."""

import asyncio
import base64
import json
import mimetypes
import os
import re
import shlex
import shutil
import tempfile
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from PIL import Image, ImageChops

from evidence import QAError
from observe import CTA_KINDS, is_store, target
from play_plan import (DEFAULT_OBSERVE_MS, DEFAULT_VIEW, DPR, MAX_AUTO_ACTIONS, MAX_LIVE_MS,
                       duration, observe_for, page_hint, page_hint_problem, planned_ms, qa_hint,
                       soccer_hint, timed_moves)


ORIGIN = "http://playable-qa.invalid"
CAPTURE_PERIOD_MS = 33
MOBILE_UA = ("Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 "
             "(KHTML, like Gecko) Chrome/151.0.0.0 Mobile Safari/537.36")
MOBILE_IOS_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 "
                 "(KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")
CTA_TEXT = re.compile(r"\b(?:install(?: now)?|download(?: now)?|get (?:it|the app|now)|app store|google play)\b|下载|安装|立即获取", re.I)
PLAY_TEXT = re.compile(r"\b(?:start|play|continue|next|try)\b|开始|试玩|继续|下一步", re.I)
STORE_PLAY = {"play now", "play the full game"}

DOM = r"""selector => {
  const vis = el => {
    const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    if (r.width < 5 || r.height < 5 || s.visibility !== 'visible' ||
        s.display === 'none' || +s.opacity < 0.1) return null;
    const x = (Math.max(0, r.left) + Math.min(innerWidth, r.right)) / 2;
    const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom)) / 2;
    const hit = document.elementFromPoint(x, y);
    return x >= 0 && x < innerWidth && y >= 0 && y < innerHeight &&
           (hit === el || el.contains(hit)) ? {x, y} : null;
  };
  const els = [...document.querySelectorAll(selector ||
    'button,a[href],input[type="button"],input[type="submit"],[role="button"],[onclick]')].slice(0,80);
  return {
    width: innerWidth, height: innerHeight,
    text: (document.body?.innerText || '').trim().slice(0, 350),
    controls: els.filter(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true').flatMap(el => {
      const xy = vis(el);
      if (!xy) return [];
      return [{...xy,label:(el.getAttribute('aria-label') || el.innerText || el.value || el.title || '').trim().slice(0,120),
        href: el.tagName === 'A' ? el.href.slice(0,2048) : '',
        endcard: !!el.closest('[data-endcard]')}];
    }),
    canvas: !!document.querySelector('canvas')
  };
}"""


def browser_executable(chromium, temp):
    """Root worker stays the recorder; Chromium runs as nobody with its sandbox on."""
    override = os.environ.get("PLAYABLE_QA_CHROMIUM")
    default = Path(chromium.executable_path)
    if override:
        chosen = Path(override).resolve()
    elif default.is_file():
        chosen = default
    else:
        number = default.parents[1].name.rsplit("-", 1)[-1]
        chosen = (default.parents[2] / f"chromium_headless_shell-{number}"
                  / "chrome-headless-shell-linux64/chrome-headless-shell")
    if not chosen.is_file():
        raise QAError("browser_missing", "Install Playwright Chromium or set PLAYABLE_QA_CHROMIUM.")
    if os.geteuid() != 0:
        return str(chosen)
    setpriv = shutil.which("setpriv")
    if not setpriv:
        raise QAError("browser_isolation_unavailable", "setpriv required to launch Chromium as unprivileged user.")
    # Playwright owns the pipe and a temporary profile; only the child browser
    # needs access to its profile, not to the captured inputs or outputs.
    launcher = temp / "launch-chromium"
    launcher.write_text(
        "#!/bin/sh\n"
        "for arg do\n"
        "  case \"$arg\" in\n"
        "    --user-data-dir=*) chown 65534:65534 -- \"${arg#--user-data-dir=}\" || exit 1;;\n"
        "  esac\n"
        "done\n"
        f"exec {shlex.quote(setpriv)} --reuid=65534 --regid=65534 --clear-groups --no-new-privs "
        f"{shlex.quote(str(chosen))} \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o700)
    return str(launcher)


def chromium_launch_error(exc):
    log = str(exc)
    markers = (
        "No usable sandbox!", "Chromium sandboxing failed",
        "Running as root without --no-sandbox", "Failed to move to new namespace",
        "SUID sandbox helper binary was found, but is not configured correctly",
        "sandbox is not supported",
    )
    if any(marker in log for marker in markers):
        return QAError("browser_sandbox_unavailable", "Chromium process sandbox cannot start in this runtime.")
    return QAError("browser_launch_failed", "Chromium sandboxed launch failed: " + log.split("\n")[0][:220])


async def launch_browser(pw, exe, child_env):
    """Try Chromium's process sandbox, then continue inside the caller's network namespace."""
    # Keep the native compositor surface at DPR 2, not just the emulated page.
    # With emulation alone, screencast normally downsamples to CSS pixels.
    args = ["--disable-quic", "--autoplay-policy=user-gesture-required", f"--force-device-scale-factor={DPR}"]
    try:
        browser = await pw.chromium.launch(
            executable_path=exe, env=child_env, chromium_sandbox=True, timeout=8000, args=args)
        return browser, True
    except Exception as exc:
        classified = chromium_launch_error(exc)
        if classified.code != "browser_sandbox_unavailable":
            raise classified from exc
        try:
            browser = await pw.chromium.launch(
                executable_path=exe, env=child_env, chromium_sandbox=False, timeout=8000, args=args)
        except Exception as second:
            raise QAError(
                "browser_launch_failed",
                "Chromium failed inside the isolated network namespace: " + str(second).split("\n")[0][:220],
            ) from second
        return browser, False


def small_image(path):
    with Image.open(path) as im:
        return im.convert("RGB").resize((96, 168), Image.Resampling.BILINEAR)


def frame_tiles(a, b):
    if a is None or b is None:
        return None
    im = ImageChops.difference(a, b)
    # Spatially localized feedback can be small relative to the entire viewport.
    bands = []
    for y in range(0, 168, 24):
        for x in range(0, 96, 24):
            tile = im.crop((x, y, x + 24, y + 24))
            histogram = tile.histogram()
            bands.append(sum(sum(histogram[i + 26:i + 256]) for i in (0, 256, 512)) / 1728)
    return bands


def feedback_pattern(action, viewport, idle, before, samples, window_end):
    """Return visual evidence, not proof of game progress or completion."""
    if not idle or before is None:
        return None
    active = []
    seen = set()
    for when, image in samples:
        if when not in seen and action["source_ms"] <= when <= window_end:
            active.append((when, frame_tiles(before, image)))
            seen.add(when)
    if len(active) < 2:
        return None
    width, height = viewport
    points = [(action["x"], action["y"]), *((p["x"], p["y"]) for p in action.get("trace", []))]
    results = []
    quiet = max(idle) < .06
    for i, noise in enumerate(idle):
        x, y = (i % 4 + .5) * width / 4, (i // 4 + .5) * height / 7
        if noise >= .10 or not (quiet or any(abs(x - tx) < .30 * width and abs(y - ty) < .19 * height
                                             for tx, ty in points)):
            continue
        limit = max(.13, noise + .12)
        run = []
        for when, diff in active:
            if diff[i] > limit:
                run.append(when)
            else:
                # The independently captured return to baseline can corroborate
                # a single visible flash, but the onset must be near the input.
                if (len(run) >= 2 or run and run[0] <= action["release_ms"] + 450) and diff[i] < limit * .5:
                    results.append(("transient", run[0]))
                run.clear()
        if len(run) >= 2 and run[-1] - run[0] >= 100:
            # An onset after release plus 450 ms is delayed even when it stays visible.
            results.append(("delayed" if run[0] > action["release_ms"] + 450 else "persistent", run[0]))
    return min(results, key=lambda row: (row[0] == "transient", row[1])) if results else None


class Session:
    def __init__(self, resources, raw, entry, viewport):
        self.resources, self.raw, self.entry = resources, raw, entry
        self.viewport = viewport
        self.begin = time.monotonic()
        self.events, self.actions, self.captured = [], [], []
        self.boot_ms = None
        self.active = None
        self.probes = set()
        self.crashed = False
        self.event_counts = {}
        self.truncated = set()
        self.capture_failures = 0
        self.capture_ready = asyncio.Event()
        self.ack_tasks = set()
        self.capture_bucket = -1
        self.play_path = None
        self.page_hint = None
        self.anchor_defaults = {}
        self.route_anchors = {}
        self.requested_anchors = []

    def now(self):
        return int((time.monotonic() - self.begin) * 1000)

    def log(self, kind, source_ms=None, **data):
        count = self.event_counts.get(kind, 0)
        self.event_counts[kind] = count + 1
        when = self.now() if source_ms is None else source_ms
        if count < 40:
            self.events.append({"kind": kind, "source_ms": when, **data})
        else:
            self.truncated.add(kind)

    def receive(self, source, data):
        if not isinstance(data, dict) or source.get("page") != self.page:
            return
        api = data.get("api")
        kind = data.get("kind")
        if not isinstance(api, str) or not re.fullmatch(r"[a-zA-Z.()]{1,60}", api):
            return
        if kind == "audio_attempt":
            self.log(kind, api=api)
            return
        if kind == "end_rule":
            reason = data.get("value")
            if isinstance(reason, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,32}", reason):
                self.log("end_rule", api="session.trigger", reason=reason)
            return
        if kind not in {"cta", "host_message", "anchor_intent", "anchor_default"}:
            return
        identity = target(data.get("value"))
        token = data.get("anchor_token")
        # Keep raw URLs for attribution in memory only, never in the evidence.
        if kind == "anchor_default":
            destination = data.get("anchor_target")
            if source.get("frame") == self.page.main_frame and type(token) is int and destination in ("_self", "_blank"):
                self.anchor_defaults[token] = (data.get("value"), destination)
            return
        if api in {"window.open", "anchor.click"} and not is_store(identity):
            self.log("window_open_attempt", api=api, target=identity)
            return
        if api == "openAppStore" and not data.get("simulated"):
            self.log("app_cta_candidate", api=api, target=identity)
            return
        active = self.active if source.get("frame") == self.page.main_frame else None
        linked = bool(active and data.get("trusted_input") is True)
        self.log(kind, api=api, target=identity, action_id=active["id"] if linked else None, trusted_input=linked,
                 **({"anchor_token": token} if isinstance(token, int) else {}),
                 scope="mock_container" if data.get("simulated") else "browser",
                 endcard_marker=bool(linked and active.get("endcard_marker")))

    async def route(self, route):
        req = route.request
        url = urlsplit(req.url)
        try:
            page = req.frame.page
            main = req.frame == page.main_frame
        except Exception:
            page, main = None, False
        popup = page is not None and page != self.page
        if url.scheme != "http" or url.netloc != "playable-qa.invalid" or popup:
            ident = target(req.url)
            if req.is_navigation_request():
                k = ("store_navigation" if is_store(ident) else "external_navigation") if main or popup or page is None else "external_resource"
                if k == "store_navigation":
                    index = len(self.events)
                    self.log(k, api="browser.navigation", target=ident, scope="browser", trusted_input=False)
                    if len(self.events) > index:
                        self.route_anchors[index] = (req.url, "_blank" if popup or page is None else "_self")
                else:
                    self.log(k, target=ident, resource_type=req.resource_type)
            else:
                self.log("external_resource", target=ident, resource_type=req.resource_type)
            if req.is_navigation_request():
                # A failed top-frame request can replace the creative with
                # Chromium's error document. 204 cancels without committing.
                await route.fulfill(status=204, body="")
            else:
                await route.abort("blockedbyclient")
            return
        plain = unquote(url.path).lstrip("/")
        if not plain:
            plain = self.entry
        p = self.resources / plain
        if not p.resolve().is_relative_to(self.resources) or not p.is_file():
            self.log("local_resource_missing", resource_type=req.resource_type,
                     path=plain[:240] if "\n" not in plain else None)
            await route.fulfill(status=404, body="Not present in input")
            return
        if req.method not in {"GET", "HEAD"}:
            self.log("local_request_unsupported", resource_type=req.resource_type)
            await route.fulfill(status=405, body="")
            return
        mime = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if req.method == "HEAD":
            await route.fulfill(status=200, headers={"content-type": mime, "content-length": str(p.stat().st_size)}, body="")
        else:
            await route.fulfill(path=str(p), content_type=mime)

    def frame(self, data, cdp):
        async def ack():
            try:
                await cdp.send("Page.screencastFrameAck", {"sessionId": data["sessionId"]})
            except Exception:
                pass
        task = asyncio.create_task(ack())
        self.ack_tasks.add(task)
        task.add_done_callback(self.ack_tasks.discard)
        received = self.now()
        stamp = data.get("metadata", {}).get("timestamp")
        observed = round(stamp * 1000 - self.epoch_ms) if isinstance(stamp, (int, float)) else received
        now = observed if 0 <= observed <= received else received
        self.store_frame(data["data"], now)

    def store_frame(self, encoded, now):
        bucket = now // CAPTURE_PERIOD_MS
        if now >= MAX_LIVE_MS or bucket <= self.capture_bucket:
            return
        path = self.raw / f"{now:05d}.jpg"
        try:
            path.write_bytes(base64.b64decode(encoded, validate=True))
        except (OSError, ValueError):
            self.capture_failures += 1
            return
        self.capture_bucket = bucket
        self.captured.append((now, path))
        self.capture_ready.set()

    async def confirm_static(self, cdp, action_start, timeout):
        if not self.captured or self.captured[-1][0] < action_start or self.crashed:
            return
        # A static compositor may emit only one changed frame. Acquire an
        # independent image after the gesture; never screenshot during input.
        if self.now() - self.captured[-1][0] < 180:
            return
        try:
            data = await asyncio.wait_for(cdp.send("Page.captureScreenshot", {
                "format": "jpeg", "quality": 96, "fromSurface": True, "captureBeyondViewport": False,
            }), min(.22, timeout))
            self.store_frame(data["data"], self.now())
        except Exception:
            self.capture_failures += 1

    async def sample(self):
        if not self.captured:
            try:
                await asyncio.wait_for(self.capture_ready.wait(), .25)
            except asyncio.TimeoutError:
                pass
        return small_image(self.captured[-1][1]) if self.captured else None

    async def dom(self, selector=None):
        try:
            return await asyncio.wait_for(self.page.evaluate(DOM, selector), 1.2)
        except Exception:
            return {"width": self.viewport[0], "height": self.viewport[1], "text": "", "controls": [], "canvas": False}

    async def scan(self):
        try:
            result = await asyncio.wait_for(self.page.evaluate("window.__playableQaScan?.() || []"), 1)
            self.probes.update(p for p in result if isinstance(p, str) and len(p) < 70)
        except Exception:
            pass

    async def act(self, cdp, step, dom, deadline):
        hold_ms = duration(step)
        if self.now() + hold_ms + 140 > deadline or self.crashed:
            return
        chosen = dom["controls"][0] if step.get("selector") and dom["controls"] else None
        if step.get("selector") and not chosen:
            self.log("declared_target_missing")
            return
        width, height = dom["width"], dom["height"]
        if step["kind"] == "drag":
            points = [(p["x"], p["y"]) for p in step["points"]]
        else:
            points = [(chosen["x"] / width, chosen["y"] / height) if chosen else (step["x"], step["y"])]
            if step["kind"] == "swipe":
                points.append((step["to_x"], step["to_y"]))

        def coords(point):
            return min(width - 1, max(1, point[0] * width)), min(height - 1, max(1, point[1] * height))

        def recorded(x, y):
            return round(x * self.viewport[0] / width, 2), round(y * self.viewport[1] / height, 2)

        x, y = recorded(*coords(points[0]))
        action = {"id": f"a{len(self.actions) + 1}", "source_ms": self.now(), "kind": step["kind"],
                  "x": round(x, 2), "y": round(y, 2), "origin": step["origin"],
                  "endcard_marker": bool(step.get("endcard") or chosen and chosen.get("endcard")),
                  "feedback": "uncertain", "trace": []}
        self.actions.append(action)
        self.active = action
        async def touch(kind, point=None):
            if kind == "touchStart":
                action["source_ms"] = self.now()
            xy = coords(point) if point is not None else None
            await asyncio.wait_for(cdp.send("Input.dispatchTouchEvent", {
                "type": kind, "touchPoints": [{"x": xy[0], "y": xy[1]}] if xy else [],
            }), 1.2)
            if kind == "touchMove":
                x, y = recorded(*xy)
                action["trace"].append({"x": x, "y": y, "source_ms": self.now()})
            if kind in ("touchEnd", "touchCancel"):
                action["release_ms"] = self.now()
        started = False
        try:
            started = True
            await touch("touchStart", points[0])
            gesture_start = self.now()
            if len(points) > 1:
                action["to_x"], action["to_y"] = recorded(*coords(points[-1]))
                for offset, point in timed_moves(points, width, height, hold_ms):
                    await asyncio.sleep(max(0, gesture_start + offset - self.now()) / 1000)
                    if self.now() >= deadline or self.crashed:
                        raise TimeoutError
                    await touch("touchMove", point)
            elif hold_ms:
                await asyncio.sleep(hold_ms / 1000)
            if self.now() >= deadline or self.crashed:
                raise TimeoutError
            await touch("touchEnd")
            started = False
            # Exposed bindings cross the protocol; keep the trusted event's
            # action live briefly without attributing plain timeout callbacks.
            await asyncio.sleep(.12)
        except Exception:
            action["interrupted"] = True
            self.log("input_interrupted", action_id=action["id"])
        finally:
            if started and not self.crashed:
                try:
                    await touch("touchCancel")
                except Exception:
                    pass
            self.active = None
        return action

    def crash(self):
        self.crashed = True
        self.log("page_crash")

    async def take_page_audio(self):
        """Collect the page's own Web Audio / media output. Never opens a microphone."""
        if self.crashed:
            return []
        try:
            payload = await asyncio.wait_for(self.page.evaluate(
                "() => window.__playableQaAudioFlush ? window.__playableQaAudioFlush() : null"), 4)
        except Exception:
            return []
        from math import isfinite
        from video import audio_level
        sources = []
        peaks = []
        remaining = 8_000_000
        for i, row in enumerate(payload[:6] if isinstance(payload, list) else []):
            if not isinstance(row, dict):
                continue
            encoded, stamp = row.get("b64"), row.get("epoch_ms")
            if (not isinstance(encoded, str) or not 0 < len(encoded) <= remaining
                    or not isinstance(stamp, (int, float)) or not isfinite(stamp)):
                continue
            offset = round(stamp - self.epoch_ms)
            if not -100 <= offset <= self.now():
                continue
            remaining -= len(encoded)
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError:
                continue
            if len(data) < 32:
                continue
            path = self.raw / f"page-audio-{i}.webm"
            path.write_bytes(data)
            try:
                level = audio_level(path)
            except QAError:
                continue
            if level["audible"]:
                peaks.append(level["max_volume_db"])
                sources.append({"path": str(path), "offset_ms": max(0, offset)})
        if sources:
            self.log("audio_output", source_ms=min(s["offset_ms"] for s in sources),
                     api="MediaRecorder", audible=True, max_volume_db=max(peaks), sources=len(sources))
        return sources


def scene_visible(image, dom):
    text = dom["text"]
    if text and not re.fullmatch(r"[\s\d.%]*(?:loading|加载中|正在加载)[\s\d.%…]*", text, re.I):
        return True
    if text:  # an explicit loading screen isn't gameplay
        return False
    return bool(image and any(hi - lo > 30 for lo, hi in image.getextrema()))


async def run_browser(resources, raw, entry, settings, temp):
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise QAError("browser_missing", "Install the Python Playwright package and Chromium.") from exc
    with tempfile.TemporaryDirectory(prefix="playable-qa-browser-") as home, \
            tempfile.TemporaryDirectory(prefix="playable-qa-profile-") as profile_dir:
        if os.geteuid() == 0:
            os.chown(home, 65534, 65534)
            os.chown(profile_dir, 65534, 65534)
        async with async_playwright() as pw:
            return await capture_session(pw, resources, raw, entry, settings, temp, home, profile_dir)


async def capture_session(pw, resources, raw, entry, settings, temp, home, profile_dir):
        exe = browser_executable(pw.chromium, temp)
        child_env = {"PATH": "/usr/bin:/bin", "HOME": home, "XDG_CONFIG_HOME": home, "TMPDIR": profile_dir,
                     "LANG": "C.UTF-8"}
        browser, process_sandbox = await launch_browser(pw, exe, child_env)
        try:
            viewport = tuple(settings.get("viewport", DEFAULT_VIEW))
            view = dict(zip(("width", "height"), viewport))
            context = await browser.new_context(
                viewport=view, screen=view, is_mobile=True, has_touch=True, device_scale_factor=DPR,
                service_workers="block", accept_downloads=False,
                user_agent=MOBILE_IOS_UA if settings["device"] == "ios" else MOBILE_UA,
            )
            session = Session(resources, raw, entry, viewport)
            await context.expose_binding("__playableQaEmit", session.receive)
            script = Path(__file__).with_name("probe.js").read_text(encoding="utf-8")
            await context.add_init_script(script=f"{script}({json.dumps(settings['mock'])});")
            session.page = page = await context.new_page()
            page.on("crash", lambda _: session.crash())
            page.on("pageerror", lambda _: session.log("page_error"))
            page.on("console", lambda m: session.log("console_error") if m.type == "error" else None)
            await context.route("**/*", session.route)
            def ws_block(ws):
                session.log("external_resource", target=target(ws.url), resource_type="websocket")
                asyncio.create_task(ws.close(code=1008, reason="Offline QA"))
            await context.route_web_socket("**/*", ws_block)
            cdp = await context.new_cdp_session(page)
            await cdp.send("Emulation.setDeviceMetricsOverride", {
                **view, "screenWidth": viewport[0], "screenHeight": viewport[1],
                "deviceScaleFactor": DPR, "mobile": True,
                "screenOrientation": {"type": "landscapePrimary" if viewport[0] > viewport[1] else "portraitPrimary",
                                      "angle": 90 if viewport[0] > viewport[1] else 0},
            })
            cdp.on("Page.frameRequestedNavigation", lambda event: (
                session.requested_anchors.append((event["url"], "_self", session.now()))
                if event.get("reason") == "anchorClick" else None))
            cdp.on("Page.windowOpen", lambda event: (
                session.requested_anchors.append((event["url"], "_blank", session.now()))
                if event.get("userGesture") is True else None))
            await cdp.send("Page.enable")
            session.begin = time.monotonic()
            session.epoch_ms = time.time() * 1000
            cdp.on("Page.screencastFrame", lambda data: session.frame(data, cdp))
            await cdp.send("Page.startScreencast", {
                "format": "jpeg", "quality": 96, "everyNthFrame": 1,
                "maxWidth": viewport[0] * DPR, "maxHeight": viewport[1] * DPR,
            })
            try:
                try:
                    await page.goto(ORIGIN + "/" + quote(entry), wait_until="commit", timeout=5500)
                except Exception:
                    session.log("entry_navigation_unconfirmed")
                try:
                    await play(session, cdp, settings)
                except Exception:
                    if not session.crashed:
                        raise
            finally:
                if not session.crashed:
                    await cdp.send("Page.stopScreencast")
                if session.ack_tasks:
                    await asyncio.gather(*session.ack_tasks, return_exceptions=True)
            elapsed = max(200, min(MAX_LIVE_MS, session.now()))
            if not session.captured:
                raise QAError("no_frames_captured", "Chromium did not return a rendered frame.")
            page_audio = await session.take_page_audio()
            intents = [e for e in session.events if e["kind"] == "anchor_intent" and e["trusted_input"]]
            for idx, e in enumerate(session.events):
                route_anchor = session.route_anchors.get(idx)
                if route_anchor is None:
                    continue
                raw_url, mode = route_anchor
                if not any(url == raw_url and hint == mode and abs(ms - e["source_ms"]) <= 250
                           for url, hint, ms in session.requested_anchors):
                    continue
                candidates = [i for i in intents if i["target"] == e["target"]
                              and session.anchor_defaults.get(i.get("anchor_token")) == route_anchor
                              and abs(e["source_ms"] - i["source_ms"]) <= 250
                              and not any(min(i["source_ms"], e["source_ms"]) < action["source_ms"]
                                          <= max(i["source_ms"], e["source_ms"]) for action in session.actions)]
                if len(candidates) == 1:
                    e.update({k: candidates[0][k] for k in ("action_id", "trusted_input", "endcard_marker")})
            return {
                "boot_ms": session.boot_ms, "actions": session.actions, "events": session.events,
                "probe_coverage": {"hooked_at_scan": sorted(session.probes),
                                   "external_network_namespace": True, "service_workers": "blocked",
                                   "truncated_event_kinds": sorted(session.truncated)},
                "elapsed_ms": elapsed, "chromium_version": browser.version,
                "chromium_process_sandbox": process_sandbox, "page_audio": page_audio,
                "capture_failures": session.capture_failures, "play_path": session.play_path,
                "page_hint": session.page_hint,
            }
        finally:
            await browser.close()


async def act_and_observe(s, cdp, step, dom, idle=None, *, default_window, deadline=MAX_LIVE_MS):
    window = observe_for(step, default_window)
    if s.now() + planned_ms(step, default_window) > deadline:
        return None
    no_input = await s.sample()
    await asyncio.sleep(.22)
    before = await s.sample()
    local_idle = frame_tiles(no_input, before)
    if local_idle and idle:
        local_idle = [max(a, b) for a, b in zip(idle, local_idle)]
    if step.get("selector"):
        dom = await s.dom(step["selector"])
    # Reserve time for observation even after a slow selector query.
    action = await s.act(cdp, step, dom, deadline - window + 120)
    if action is None:
        return None
    until = min(deadline, action.get("release_ms", action["source_ms"]) + window)
    if not action.get("interrupted"):
        await asyncio.sleep(max(0, until - s.now() - 150) / 1000)
        if s.now() + 55 < until:
            await s.confirm_static(cdp, action["source_ms"], timeout=(until - s.now()) / 1000)
        await asyncio.sleep(max(0, until - s.now()) / 1000)
        frames = [(t, small_image(p)) for t, p in s.captured if action["source_ms"] <= t <= until]
        result = feedback_pattern(action, s.viewport, local_idle, before, frames, until)
        if result:
            action["feedback"] = "visible_change"
            action["feedback_pattern"], action["feedback_source_ms"] = result
        elif local_idle and frames and frames[-1][0] >= until - 150:
            tail = frame_tiles(before, frames[-1][1])
            if tail and any(noise < .10 and strength > max(.13, noise + .12)
                            for noise, strength in zip(local_idle, tail)):
                action["feedback_window_insufficient"] = True
        action["observation_ms"] = max(0, until - action.get("release_ms", action["source_ms"]))
    return action


QA_COLLECT = r"""() => {
  const call = (fn) => { try { return fn(); } catch (e) { return null; } };
  const center = (el) => {
    if (!el || !el.getBoundingClientRect) return null;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return null;
    return {x: r.left + r.width / 2, y: r.top + r.height / 2};
  };
  const point = (v) => {
    if (!v) return null;
    if (Array.isArray(v) && typeof v[0] === 'number' && typeof v[1] === 'number') return {x: v[0], y: v[1]};
    if (typeof v.x === 'number' && typeof v.y === 'number') return {x: v.x, y: v.y};
    return null;
  };
  const gesture = (row) => !!(row && (row.wait || row.ended || row.endcard || row.offerCta || row.terminal || row.phase === 'end'
    || row.move || row.good || row.shotFrom || row.submit
    || (row.route && row.route.length) || (row.targets && row.targets.length) || (row.legal && row.legal.length)));
  const stamp = (row) => {
    if (!row || typeof row !== 'object') return row;
    const bits = [];
    for (const key of ['shots', 'score', 'matches', 'words', 'fails', 'progress', 'taps', 'remaining', 'round', 'goals', 'wins', 'clear']) {
      if (Number.isInteger(row[key])) bits.push(row[key]);
    }
    if (Array.isArray(row.score) && row.score.every(n => Number.isInteger(n))) bits.push(row.score.join('-'));
    if (Number.isInteger(row.sel)) bits.push('s' + row.sel);
    if (Array.isArray(row.selected)) bits.push('sel' + row.selected.length);
    row._stamp = bits.join(':');
    return row;
  };
  const readApi = (q) => {
    if (typeof q === 'function') return call(q);
    if (!q || typeof q !== 'object') return null;
    const row = {};
    if (typeof q.state === 'function') {
      const state = call(q.state);
      if (state && typeof state === 'object' && !Array.isArray(state)) Object.assign(row, state);
    }
    for (const key of Object.keys(q)) {
      const value = q[key];
      if (key === 'state') continue;
      if (typeof value === 'function' && !['reset', 't', 'layout'].includes(key)) {
        const got = call(value);
        if (got != null) row[key] = got;
      } else if (key === 'steps' && Array.isArray(value)) row.steps = value;
    }
    return Object.keys(row).length ? row : null;
  };
  const groupFields = ['kind', 'type', 'color', 'value', 'symbol', 'letter', 'n'];
  const groupKey = (item) => {
    if (!item || typeof item !== 'object') return null;
    for (const key of groupFields) {
      const v = item[key];
      if (typeof v === 'number' || (typeof v === 'string' && v)) return key + ':' + v;
    }
    return null;
  };
  const groupKeys = (item) => {
    if (typeof item === 'number' || (typeof item === 'string' && item))
      return groupFields.map(key => key + ':' + item);
    const key = groupKey(item);
    return key ? [key] : [];
  };
  const chooseCatalog = (items, row) => {
    const pts = [];
    for (const item of items || []) {
      const p = point(item);
      if (p) pts.push({x: p.x, y: p.y, g: groupKey(item), id: item.id});
    }
    if (!pts.length) return null;
    const held = new Set();
    if (Array.isArray(row.selected)) {
      for (const id of row.selected) if (typeof id === 'number' || typeof id === 'string') held.add(id);
    }
    const avoid = typeof window !== 'undefined' && Array.isArray(window.__playableQaAvoid) ? window.__playableQaAvoid : [];
    const away = (p) => !avoid.some(a => a && Math.abs(a.x - p.x) < 18 && Math.abs(a.y - p.y) < 18);
    const openPool = pts.filter(p => away(p) && !held.has(p.id));
    const pool = openPool.length ? openPool : pts.filter(away);
    const usable = pool.length ? pool : pts;
    const idKey = {};
    for (const item of items || []) {
      if (item && (typeof item.id === 'number' || typeof item.id === 'string') && groupKey(item))
        idKey[item.id] = groupKey(item);
    }
    const open = {};
    for (const name of ['tray', 'selected', 'held', 'picks', 'slots']) {
      const bag = row[name];
      if (!Array.isArray(bag)) continue;
      for (const item of bag) {
        if ((typeof item === 'number' || typeof item === 'string') && idKey[item]) {
          open[idKey[item]] = (open[idKey[item]] || 0) + 1;
          continue;
        }
        for (const key of groupKeys(item)) open[key] = (open[key] || 0) + 1;
      }
    }
    const anchors = pts.filter(p => held.has(p.id));
    const near = (p) => anchors.length ? Math.min(...anchors.map(a => (a.x - p.x) ** 2 + (a.y - p.y) ** 2)) : 0;
    const ranked = Object.keys(open).sort((a, b) => open[b] - open[a] || (a < b ? -1 : 1));
    for (const key of ranked) {
      const hits = usable.filter(p => p.g === key);
      hits.sort((a, b) => near(a) - near(b));
      if (hits.length) return {x: hits[0].x, y: hits[0].y};
    }
    const counts = {};
    for (const p of usable) if (p.g) counts[p.g] = (counts[p.g] || 0) + 1;
    const cx = usable.reduce((sum, p) => sum + p.x, 0) / usable.length;
    const cy = usable.reduce((sum, p) => sum + p.y, 0) / usable.length;
    let best = null, bestN = 1, bestD = Infinity;
    for (const p of usable) {
      const n = p.g ? counts[p.g] : 0;
      const dist = (p.x - cx) * (p.x - cx) + (p.y - cy) * (p.y - cy);
      if (n > bestN || (n === bestN && n > 1 && dist < bestD)) {
        best = p; bestN = n; bestD = dist;
      }
    }
    const chosen = best || pts[0];
    return {x: chosen.x, y: chosen.y};
  };
  const spotOf = (v) => {
    const p = point(v);
    return p ? {x: p.x, y: p.y} : null;
  };
  const finishShape = (row) => {
    if (!row) return null;
    if (row.menu === true) {
      const button = spotOf(row.playTarget)
        || (Array.isArray(row.difficulties) ? spotOf(row.difficulties[0]) : null);
      if (button) {
        row.targets = [button];
        row.pieces = [];
      }
    } else if (!row.move) {
      const shot = row.shot && typeof row.shot === 'object' ? row.shot : null;
      const shotFrom = shot && spotOf(shot.from), shotTo = shot && spotOf(shot.to);
      const play = spotOf(row.playTarget), drag = spotOf(row.dragTarget);
      let from = null, to = null;
      if (shotFrom && shotTo && (shotFrom.x !== shotTo.x || shotFrom.y !== shotTo.y)) {
        from = shotFrom; to = shotTo;
      } else if (play && drag && (play.x !== drag.x || play.y !== drag.y)) {
        from = play; to = drag;
      } else if (Array.isArray(row.pieces)) {
        const draggable = row.pieces.filter(p => p && spotOf(p) && spotOf(p.to));
        draggable.sort((a, b) => (b.count || 0) - (a.count || 0));
        if (draggable.length) {
          from = spotOf(draggable[0]);
          to = spotOf(draggable[0].to);
        }
      }
      if (from && to) {
        row.move = {from, to};
        row.targets = [];
      }
    }
    if (!row.move && Array.isArray(row.pair) && row.pair.length >= 2 && spotOf(row.pair[0]) && spotOf(row.pair[1])) {
      const selected = row.selected;
      row.targets = [spotOf(typeof selected === 'number' && selected >= 0 ? row.pair[1] : row.pair[0])];
      row.pieces = [];
    }
    if (!(row.targets && row.targets.length) && !row.move) {
      const named = spotOf(row.tap);
      const pieces = named ? [] : (Array.isArray(row.pieces) ? row.pieces : []);
      const aimed = named || point(row.target);
      const chosen = named || chooseCatalog(pieces, row);
      if (chosen) row.targets = [chosen];
      else if (aimed) row.targets = [aimed];
    }
    if (Array.isArray(row.tiles) && !(row.targets && row.targets.length)) {
      const tiles = row.tiles.filter(t => t && typeof t.x === 'number' && t.available !== false);
      const hinted = tiles.find(t => row.hint != null && t.id === row.hint);
      const chosen = hinted ? {x: hinted.x, y: hinted.y} : chooseCatalog(tiles, row);
      if (chosen) row.targets = [{x: chosen.x, y: chosen.y}];
    }
    if (row.phase === 2 && Array.isArray(row.pairs) && Array.isArray(row.targets) && row.targets.length > 1) {
      const first = point(row.targets[0]);
      if (first) row.targets = [first];
    } else if (Array.isArray(row.pairs) && row.pairs.length && !row.move) {
      const pair = row.pairs[0], a = point(pair.a), b = point(pair.b);
      const next = row.sel !== null && row.sel !== undefined ? b : a;
      if (next) row.targets = [next];
    }
    if (Array.isArray(row.triple) && row.triple.length && !(row.targets && row.targets.length)) {
      const selected = new Set(row.selected || []);
      const id = row.triple.find(i => !selected.has(i));
      const el = id == null ? null : document.querySelector('[data-id="' + id + '"]');
      const spot = center(el);
      if (spot) row.targets = [spot];
    }
    return stamp(row);
  };

  let row = finishShape(readApi(window.__qa) || readApi(window.qa));
  if (!gesture(row) && window.PLAYABLE_QA && Array.isArray(window.PLAYABLE_QA.steps)) {
    const api = window.PLAYABLE_QA;
    const state = call(() => api.state()) || {};
    const done = new Set(state.done || []);
    const step = api.steps.find(s => s && !done.has(s.n));
    if (!step) row = {ended: !!state.ending, phase: state.ending ? 'end' : 'play', progress: state.done ? state.done.length : 0};
    else {
      const from = center(document.querySelector('#tray [data-number="' + step.n + '"]'));
      const to = center(document.querySelector('[data-r="' + step.r + '"][data-c="' + step.c + '"]'));
      row = {phase: state.ending ? 'end' : 'play', progress: done.size, move: from && to ? {from, to} : null};
    }
    row = finishShape(row);
  }
  if (!gesture(row) && window.Playable && typeof window.Playable.goodMove === 'function') {
    const api = window.Playable;
    if (typeof api.skipIntro === 'function') call(api.skipIntro);
    const state = call(() => api.state()) || {};
    if (state.phase === 'end') row = {phase: 'end', progress: state.matches || 0};
    else {
      const pair = call(() => api.goodMove()) || [];
      const index = state.selected >= 0 && pair.length > 1 ? pair[1] : pair[0];
      const spot = typeof index === 'number' && typeof api.cellPoint === 'function' ? call(() => api.cellPoint(index)) : null;
      row = {phase: state.phase || 'play', progress: state.matches || 0, targets: spot ? [spot] : []};
    }
    row = finishShape(row);
  }
  if (!gesture(row) && window.__tc && typeof window.__tc.hint === 'function' && typeof window.__tc.cellAt === 'function') {
    const board = window.__tc;
    if (board.ended) row = {phase: 'end', progress: board.progress};
    else {
      const hint = call(() => board.hint());
      const route = hint && hint.path ? hint.path.map(cell => board.cellAt(cell[0], cell[1])).filter(p => p && typeof p.x === 'number') : [];
      row = route.length >= 2 ? {phase: 'play', progress: board.taps || 0, route} : {wait: true};
    }
    row = finishShape(row);
  }
  if (!gesture(row)) {
    const cells = [...document.querySelectorAll('#board button.cell')];
    if (cells.length >= 4) {
      const items = cells.map(el => {
        const alt = el.querySelector('img') ? el.querySelector('img').alt : '';
        const value = /^\d+$/.test(alt) ? +alt : NaN;
        return {i: +el.dataset.index, n: value, p: center(el), on: el.classList.contains('selected')};
      }).filter(item => item.p && Number.isInteger(item.n));
      const beside = (a, b) => {
        const rows = Math.abs(Math.floor(a.i / 6) - Math.floor(b.i / 6)), cols = Math.abs(a.i % 6 - b.i % 6);
        return a.i !== b.i && rows <= 1 && cols <= 1 && (a.n === b.n || a.n + b.n === 10);
      };
      const selected = items.find(item => item.on);
      let pick = null;
      if (selected) pick = items.find(item => beside(selected, item));
      else for (const item of items) { if (items.some(other => beside(item, other))) { pick = item; break; } }
      if (pick) row = finishShape({phase: 'play', progress: items.length, targets: [pick.p]});
    }
  }
  if (!gesture(row)) {
    const tiles = [...document.querySelectorAll('[data-letter]')].filter(el => !el.classList.contains('used'));
    const cells = [...document.querySelectorAll('button.cell[data-index]')];
    if (tiles.length && cells.length) {
      const source = [...document.scripts].map(script => script.textContent || '').join('\n');
      const found = source.match(/const letters=\s*\[([^\]]+)\]/);
      if (found) {
        const letters = found[1].split(',').map(part => part.trim().replace(/^['"]|['"]$/g, ''));
        const empty = cells.find(cell => !(cell.textContent || '').trim());
        if (!empty) row = finishShape({ended: true, phase: 'end', progress: letters.length});
        else {
          const tile = tiles.find(el => el.dataset.letter === letters[+empty.dataset.index]);
          const spot = tile && (tile.classList.contains('selected') ? center(empty) : center(tile));
          if (spot) row = finishShape({phase: 'play', progress: +empty.dataset.index, targets: [spot]});
        }
      }
    }
  }
  if (!gesture(row) && row && ['select', 'menu', 'choose'].includes(row.phase)) {
    const choice = [...document.querySelectorAll('button, [role="button"]')].find(el => {
      const text = (el.innerText || el.getAttribute('aria-label') || '').trim().toLowerCase();
      if (!text || /download|install|play now|get the|google play|app store|store/.test(text)) return false;
      return !!center(el);
    });
    const spot = center(choice);
    if (spot) row.targets = [spot];
    row = finishShape(row);
  }
  const centerOf = (t) => {
    if (!t || typeof t !== 'object') return null;
    if (typeof t.cx === 'number' && typeof t.cy === 'number') return {x: t.cx, y: t.cy};
    if (typeof t.w === 'number' && typeof t.h === 'number' && typeof t.x === 'number' && typeof t.y === 'number')
      return {x: t.x + t.w / 2, y: t.y + t.h / 2};
    return point(t);
  };
  const endedPhase = row && (row.phase === 'end' || row.phase === 'ended' || row.phase === 'win' || row.phase === 'full'
    || row.phase === 'endcard' || row.ended === true || (row.phase === 3 && row.ending));
  if (endedPhase) {
    row = {ended: true, phase: 'end', taps: row.taps, matches: row.matches, goals: row.goals};
  } else if (row && (row.busy === true || (typeof row.intro === 'number' && row.intro < 2
      && (row.phase === 'wait' || row.started === false)))) {
    row = {wait: true};
  } else if (row && !row.move && !(row.good && row.good.from) && !row.shotFrom && !(row.route && row.route.length >= 2)) {
    const ball = Array.isArray(row.targets) ? row.targets.find(t => t && t.action === 'ball') : null;
    if (row.phase === 'duel' && row.hero && row.ball && typeof row.hero.x === 'number' && typeof row.ball.x === 'number') {
      row.move = {from: {x: row.hero.x, y: row.hero.y}, to: {x: row.ball.x, y: Math.max(8, Math.min(row.hero.y, row.ball.y) - 36)}};
      row.targets = [];
    } else if (ball && row.pitch && row.player && typeof row.player.x === 'number' && typeof row.scale === 'number') {
      const px = row.pitch.x + row.player.x * row.scale;
      const py = row.pitch.y + row.pitch.h * 0.78;
      const mode = (Number.isInteger(row.progress) ? row.progress : 0) % 3;
      if (mode === 1) row.targets = [{x: ball.x, y: ball.y}];
      else {
        row.move = mode === 2
          ? {from: {x: px, y: py + 24}, to: {x: px, y: Math.max(8, py - 72)}}
          : {from: {x: px, y: py}, to: {x: ball.x, y: py}};
        row.targets = [];
      }
    } else if (Array.isArray(row.targets) && row.targets.length > 1 && row.targets.every(t => t && typeof t.w === 'number')) {
      const id = Number.isInteger(row.guide) ? row.guide : (Array.isArray(row.exposed) && row.exposed.length ? row.exposed[0] : null);
      const spot = centerOf(id == null ? null : row.targets[id]);
      if (spot) row.targets = [spot];
    } else {
      const origin = point(row.origin), good = point(row.good);
      if (origin && good && (row.phase === 'map' || row.phase === 'wait') && !(row.good && row.good.from)) {
        row.move = {from: origin, to: good};
        row.targets = [];
      }
    }
  }
  if (row) row = stamp(row);
  return gesture(row) ? row : null;
}"""


def _hint_sample(row):
    try:
        text = json.dumps(row, ensure_ascii=False, default=str)
    except TypeError:
        text = str(type(row).__name__)
    return text[:180]


def _remember_hint(s, row):
    """Track current usability separately from past usable responses."""
    earlier = s.page_hint or {}
    ever = earlier.get("ever_accepted") is True or earlier.get("accepted") is True
    if not isinstance(row, dict) or row.get("__status") == "missing":
        s.page_hint = {"present": False, "accepted": False, "reason": "not_defined", "ever_accepted": ever}
        return
    if row.get("__status") == "threw":
        s.page_hint = {"present": True, "accepted": False, "reason": "hook_threw",
                       "message": str(row.get("message") or "")[:120], "ever_accepted": ever}
        return
    value = row.get("value") if row.get("__status") == "value" else row
    problem = page_hint_problem(value)
    s.page_hint = {"present": True, "accepted": problem is None, "reason": problem,
                   "sample": None if problem is None else _hint_sample(value),
                   "ever_accepted": ever or problem is None}


async def read_hint(s, origin=None):
    """Page hints first, then whatever coordinates the page already publishes."""
    if origin in (None, "page_hint"):
        try:
            row = await asyncio.wait_for(s.page.evaluate(
                """() => {
                  const fn = window.__playableQaNextAction;
                  if (typeof fn !== 'function') return {__status:'missing'};
                  try { return {__status:'value', value: fn()}; }
                  catch (e) { return {__status:'threw', message: String(e && e.message || e).slice(0, 120)}; }
                }"""), .9)
        except Exception:
            row = {"__status": "threw", "message": "hook_unreadable"}
        status = row.get("__status") if isinstance(row, dict) else "threw"
        value = row.get("value") if status == "value" else None
        hint = page_hint(value) if status == "value" else None
        if hint is not None:
            s.page_hint = {"present": True, "accepted": True, "reason": None, "ever_accepted": True}
            return "page_hint", hint
        _remember_hint(s, row if isinstance(row, dict) else {"__status": "threw", "message": "hook_unreadable"})
        if origin == "page_hint":
            return origin, None
    try:
        row = await asyncio.wait_for(s.page.evaluate(QA_COLLECT), .9)
    except Exception:
        row = None
    if isinstance(row, dict):
        dom = await s.dom()
        hint = qa_hint(row, dom["width"], dom["height"])
        if hint is None:
            hint = soccer_hint(row, dom["width"], dom["height"])
        if hint is not None:
            return "page_qa", hint
    return origin, None


def _terminal_done(hint, seen):
    return isinstance(hint, tuple) and str(hint[0]).startswith("terminal:") and hint[0] in seen


def _page_store(events):
    return any(e["kind"] in CTA_KINDS and not e.get("endcard_marker") for e in events)


async def drive_page(s, cdp, mode, hint, default_window):
    """Follow new moves until the page ends or the live budget runs out."""
    seen = set()
    missed = {}
    requested_wait = False
    malformed_polls = 0
    page_feedback = False
    last_new_hint = s.now()
    checked_stall = False
    while s.now() < MAX_LIVE_MS - 800 and not s.crashed:
        if hint == "done" or _terminal_done(hint, seen):
            if mode == "page_qa" and not _page_store(s.events):
                # A trailing timer often opens the store just after the page reports the end.
                s.log("end_rule_watched")
                await asyncio.sleep(min(2.5, max(0, MAX_LIVE_MS - s.now()) / 1000))
            s.play_path = "page_reported_end" if seen else "page_reported_end_without_input"
            s.log("page_end_reported")
            await asyncio.sleep(min(2, max(0, MAX_LIVE_MS - s.now()) / 1000))
            return True
        terminal = isinstance(hint, tuple) and str(hint[0]).startswith("terminal:")
        if isinstance(hint, tuple) and hint[0] not in seen and (terminal or len(seen) < MAX_AUTO_ACTIONS):
            token, step = hint
            await s.scan()
            dom = await s.dom()
            action = await act_and_observe(s, cdp, {**step, "origin": mode}, dom, default_window=default_window)
            if action is not None:
                last_new_hint = s.now()
                checked_stall = False
            page_feedback |= bool(action and action.get("feedback") == "visible_change")
            if action is None:
                await asyncio.sleep(.2)
            else:
                if action.get("feedback") != "visible_change" and mode == "page_qa":
                    nxt_mode, nxt = await read_hint(s, mode)
                    old_mark = token.split("#")[-1]
                    new_mark = nxt[0].split("#")[-1] if isinstance(nxt, tuple) else old_mark
                    if new_mark != old_mark:
                        # The board reported a selection or score change the frame diff missed.
                        action["feedback"] = "visible_change"
                    elif action.get("kind") == "tap":
                        try:
                            await s.page.evaluate(
                                """(p) => { const bag = window.__playableQaAvoid || (window.__playableQaAvoid = []);
                                   if (bag.length < 24) bag.push(p); }""",
                                {"x": action["x"], "y": action["y"]})
                        except Exception:
                            pass
            if action is None:
                pass
            elif mode == "page_hint" or action.get("feedback") == "visible_change" or missed.get(token, 0) >= 1:
                # A page-supplied id is already a de-duplication key. Retry only a probe miss.
                seen.add(token)
            else:
                missed[token] = missed.get(token, 0) + 1
            requested_wait = False
        elif hint == "wait":
            requested_wait = True
            await asyncio.sleep(.14)
        else:
            # The match clock can still reach the page's own redirect after this move stops changing.
            await asyncio.sleep(.2)
        mode, hint = await read_hint(s, mode)
        if mode == "page_hint" and not page_feedback:
            malformed_polls = malformed_polls + 1 if hint is None else 0
            stalled = (not checked_stall and s.now() - last_new_hint >= 12_000
                       and (hint == "wait" or isinstance(hint, tuple) and hint[0] in seen))
            if malformed_polls >= 3 or stalled:
                checked_stall = True
                fallback_mode, fallback = await read_hint(s, "page_qa")
                if stalled and fallback is None:
                    # Preserve a valid wait if the page has no better published action.
                    continue
                s.log("page_hint_fallback", reason="no_new_action_or_feedback" if stalled
                      else (s.page_hint or {}).get("reason"))
                mode, hint = fallback_mode, fallback
                if mode != "page_qa" or hint is None:
                    return False
                requested_wait = False
    if seen or missed or requested_wait:
        s.play_path = "page_path_incomplete"
    return bool(seen or missed or requested_wait)


async def play(s, cdp, settings):
    declared = settings["steps"]
    default_window = settings.get("observe_ms", DEFAULT_OBSERVE_MS)
    prior = None
    idle_samples = []
    # Explicit plans may allocate a wait for a slow or initially invisible scene.
    while s.now() < (1800 if declared else 8000) and not s.crashed:
        im = await s.sample()
        dom = await s.dom()
        d = frame_tiles(prior, im)
        if d is not None and s.boot_ms is not None:
            idle_samples.append(d)
        if s.boot_ms is None and scene_visible(im, dom):
            s.boot_ms = s.now()
        prior = im
        if s.boot_ms is not None and s.now() >= s.boot_ms + 530:
            break
        await asyncio.sleep(.18)
    if s.crashed or s.boot_ms is None and not declared:
        return
    idle = [sorted(tile)[len(tile) // 2] for tile in zip(*idle_samples)] if idle_samples else None
    if declared:
        s.page_hint = {"present": False, "accepted": False, "reason": "script_supplied"}
        await play_script(s, cdp, declared, idle, default_window)
    else:
        mode, hint = await read_hint(s)
        if mode and hint is not None and await drive_page(s, cdp, mode, hint, default_window):
            return
        await play_controls(s, cdp, idle, default_window)
    if not s.crashed:
        # Leave time for a delayed request or an unobstructed terminal screen.
        until = min(MAX_LIVE_MS, max(5500, s.now() + 1500))
        await asyncio.sleep(max(0, until - s.now()) / 1000)


async def play_script(s, cdp, steps, idle, default_window):
    s.play_path = "script_finished"
    for i, step in enumerate(steps, 1):
        if s.crashed or s.now() + planned_ms(step, default_window) > MAX_LIVE_MS:
            s.play_path = "script_incomplete"
            s.log("script_steps_unexecuted", first_step=i, remaining=len(steps) - i + 1,
                  reason="page_crash" if s.crashed else "capture_budget")
            return
        if step["kind"] == "wait":
            await asyncio.sleep(step["ms"] / 1000)
        else:
            await s.scan()
            dom = await s.dom()
            action = await act_and_observe(s, cdp, {**step, "origin": "script"}, dom, idle,
                                           default_window=default_window)
            if action is None or action.get("interrupted"):
                s.play_path = "script_incomplete"
                s.log("script_step_unconfirmed", step=i)
        if s.boot_ms is None and scene_visible(await s.sample(), await s.dom()):
            s.boot_ms = s.now()


async def play_controls(s, cdp, idle, default_window):
    tried = set()
    s.play_path = "visible_controls"
    for _ in range(6):
        if s.crashed or s.now() >= MAX_LIVE_MS - 1400:
            return
        await s.scan()
        dom = await s.dom()
        candidates = []
        for c in dom["controls"]:
            key = (round(c["x"]), round(c["y"]), c["label"])
            if key in tried:
                continue
            words = " ".join(re.sub(r"[^0-9A-Za-z\u4e00-\u9fff]+", " ", c["label"]).casefold().split())
            cta = (CTA_TEXT.search(c["label"]) or is_store(target(c["href"]))
                   or words in STORE_PLAY or words.startswith("play now"))
            if c["endcard"] and (cta or words == "play now"):
                rank = 3
            elif not cta and PLAY_TEXT.search(c["label"]):
                rank = 2
            else:
                continue
            candidates.append((rank, key, c))
        if not candidates:
            if not s.actions:
                s.play_path = "needs_script" if dom["canvas"] else "no_recognized_control"
            return
        _, key, c = max(candidates, key=lambda row: row[0])
        tried.add(key)
        action = await act_and_observe(s, cdp, {
            "kind": "tap", "x": c["x"] / dom["width"], "y": c["y"] / dom["height"],
            "origin": "visible_control", "endcard": c["endcard"],
        }, dom, idle, default_window=default_window)
        if action and any(e["kind"] in CTA_KINDS and e.get("action_id") == action["id"] for e in s.events):
            return

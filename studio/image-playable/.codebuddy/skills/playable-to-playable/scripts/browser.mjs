#!/usr/bin/env node
// Behavioural observation: screenshots, replay, animation, CTA and audio.
// Node/Playwright is an OPTIONAL layer. Missing deps produce a structured
// dependency_missing result instead of a crash or a false success.
// Every command has a hard timeout and prints one single-line JSON last.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import { pathToFileURL, fileURLToPath } from "node:url";

const WALL_START = Date.now();
const argv = process.argv.slice(2);
const MANUAL_FALLBACK = "manual_required: inspect the failing browser stage; verify the HTML locally, " +
  "reduce the replay to one bounded scenario, then retry at most once with corrected inputs; " +
  "if still failing, record failed/not_performed and do not claim visual or gameplay acceptance";
let activeTimeoutMs = null;
let emitted = false;
let activeTimer = null;
let closingBrowser = null;
let deliveryBinding = null;
const ctx = { browser: null };
const emit = (obj, code = 0) => {
  if (emitted) return;
  emitted = true;
  const payload = { ...obj, timeout_s: activeTimeoutMs === null ? null : activeTimeoutMs / 1000,
                    elapsed_ms: Date.now() - WALL_START };
  if (payload.ok === false) {
    payload.manual_fallback_required = true;
    payload.fallback = MANUAL_FALLBACK;
  }
  // Synchronous write: the final JSON is available before any forced exit.
  fs.writeSync(1, JSON.stringify(payload) + "\n");
  process.exitCode = code;
};
const closeBrowserBounded = () => {
  if (!ctx.browser || closingBrowser) return closingBrowser || Promise.resolve();
  let closeTimer = null;
  closingBrowser = Promise.race([
    ctx.browser.close().catch(() => {}),
    new Promise((resolve) => { closeTimer = setTimeout(resolve, 3000); }),
  ]).finally(() => {
    if (closeTimer) clearTimeout(closeTimer);
    closingBrowser = null;
  });
  return closingBrowser;
};
for (const sig of ["SIGTERM", "SIGINT"]) {
  process.once(sig, () => {
    if (!emitted) {
      emit({ ok: false, error: "signal_exit", signal: sig, command: "browser." + String(argv[0] || "") }, 2);
    }
    if (activeTimer) clearTimeout(activeTimer);
    closeBrowserBounded().finally(() => process.exit(2));
  });
}
const stage = (label) => console.log("@@EVENT " + JSON.stringify(
  { type: "skill_stage", label, stage: 1, total: 1, status: "start" }));
const parse = (argv) => {
  const opts = {}, pos = [];
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a.startsWith("--")) {
      const k = a.slice(2).replace(/-/g, "_");
      if (i + 1 < argv.length && !argv[i + 1].startsWith("--")) { opts[k] = argv[i + 1]; i++; }
      else opts[k] = true;
    } else pos.push(a);
  }
  return { opts, pos };
};
const USAGE = {
  screenshot: "screenshot --file HTML --out PNG [--width 405] [--height 720]",
  replay: "replay --file HTML --events EVENTS.json [--out PNG] [--report-out JSON] [--trajectory-out FILE] " +
          "[--at 0,2] [--selector CSS] [--width 405] [--height 720] [--profile iterate|delivery] " +
          "# one pass; {\"capture\":true,\"state\":\"good\"} keeps that frame (8 checkpoints max)",
  anim: "anim --file HTML --out-dir DIR [--frames 4] [--interval-ms 300]",
  // Viewport defaults are 405x720 for all coordinate-driven commands (cta/audio/
  // screenshot/replay), matching story + QA portrait. Playables are authored at
  // 405x720; the old 900x1100 default silently misplaced tap coordinates and
  // forced models to discover --width/--height by trial and error.
  cta: "cta --file HTML --expect URL [--events EVENTS.json] [--width 405] [--height 720] " +
       "[--container mraid|fb|exitapi|pangle|mintegral|liftoff]",
  audio: "audio --file HTML [--events EVENTS.json] [--width 405] [--height 720]",
  probe: "probe --file HTML [--width 405] [--height 720] [--container NAME] " +
         "[--selector CSS]  # DOM centers plus canvas rects and Cocos graphics/tween/camera availability",
  qa: "qa --file HTML [--baseline BASELINE_QA.json --source ORIGINAL.html (both required together)] " +
      "[--events EVENTS.json] [--idle-ms 15000] [--container NAME] [--out-dir DIR] [--report-out FILE] " +
      "[--profile baseline|delivery (delivery via toolkit with --plan PLAN --guard GUARD)]",
  story: "story --file DERIVED.html --baseline-file ORIGINAL.html --events EVENTS.json --out PNG " +
         "[--at 0,2,4] [--width 405] [--height 720] [--container NAME] [--settle-ms 800]",
};
// Accepted by every subcommand. Kept out of USAGE keys so --help cannot treat a
// flag as a subcommand; see references/SETUP.md §2 for the three timeout layers.
const COMMON_FLAGS = "--report-out JSON (persist command result) | --timeout MS (10000-150000, default 90000) | --settle-ms MS " +
                     "(run path 0-30000, story 0-10000) | --idle-ms MS (qa only, 3000-30000, default 15000) | " +
                     "--profile iterate (screenshot/replay/story, not delivery evidence)";
const CONTAINERS = ["mraid", "fb", "exitapi", "pangle", "mintegral", "liftoff"];
// Unknown --flags used to be silently swallowed (e.g. --ua looked accepted but
// never reached newPage), so models "switched" to mobile UA while the page ran
// desktop — a silent failure that burned whole retry cycles. Warn loudly.
const KNOWN_FLAGS = new Set([
  "file", "url", "out", "out_dir", "trajectory_out", "report_out", "baseline", "source",
  "baseline_file", "events", "expect", "container", "selector", "width", "height",
  "frames", "interval_ms", "at", "timeout", "settle_ms", "idle_ms", "help", "plan", "guard", "profile",
]);
// Models repeatedly pass the names used by other screenshot tools. Map them
// before the unknown-flag warning so the first call is not a wasted launch.
const FLAG_ALIASES = { html: "file", save: "out" };
const DEVICE_SCALE = 2;
const MOBILE_UA = "Mozilla/5.0 (Linux; Android 14; Mobile) AppleWebKit/537.36 " +
  "(KHTML, like Gecko) Chrome/151.0.0.0 Mobile Safari/537.36";
const LAUNCH_ARGS = ["--no-sandbox", "--force-device-scale-factor=2"];
const sha = (b) => crypto.createHash("sha256").update(b).digest("hex");
const numberOption = (value, fallback, min, max) => {
  const n = value === undefined ? fallback : Number(value);
  if (!Number.isFinite(n) || n < min || n > max) throw new Error("invalid_numeric_option");
  return n;
};
const guardOutput = (out, inputs) => {
  const identity = (p) => {
    const absolute = path.resolve(String(p));
    if (fs.existsSync(absolute)) return fs.realpathSync(absolute);
    const parent = path.dirname(absolute);
    return fs.existsSync(parent) ? path.join(fs.realpathSync(parent), path.basename(absolute)) : absolute;
  };
  const target = identity(out);
  if (inputs.some((p) => {
    if (!p) return false;
    if (identity(p) === target) return true;
    if (!fs.existsSync(out) || !fs.existsSync(p)) return false;
    const a = fs.statSync(out), b = fs.statSync(p);
    return a.ino === b.ino && a.dev === b.dev;
  })) throw new Error("output_overwrites_input");
};
const browserInputs = (opts) => ["file", "events", "source", "baseline_file", "baseline", "plan", "guard"]
  .map((key) => opts[key]).filter((value) => typeof value === "string");
function writeReport(target, row) {
  const file = path.resolve(target);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.p2p-${crypto.randomUUID()}`;
  try {
    fs.writeFileSync(tmp, JSON.stringify(row, null, 2));
    fs.renameSync(tmp, file);
  } finally { fs.rmSync(tmp, { force: true }); }
}
const exactURL = (actual, expected) => {
  try { return new URL(actual).href === new URL(expected).href; }
  catch { return actual === expected; }
};

async function loadPlaywright() {
  let last = "";
  for (const name of ["playwright", "playwright-core"]) {
    try {
      const mod = await import(name);
      if (mod && mod.chromium) return mod.chromium;
    } catch (e) { last = String(e && e.message || e); }
  }
  // ESM bare imports ignore NODE_PATH; CommonJS require honours it (global / side installs).
  try {
    const { createRequire } = await import("node:module");
    const req = createRequire(import.meta.url);
    for (const name of ["playwright", "playwright-core"]) {
      try {
        const mod = req(name);
        if (mod && mod.chromium) return mod.chromium;
      } catch (e) { last = String(e && e.message || e); }
    }
  } catch (e) { last = String(e && e.message || e); }
  throw Object.assign(new Error("dependency_missing"), {
    detail: last, needed: "node + playwright-core (separate from the Python venv)" });
}

function ensureBrowserTemp() {
  const bases = new Set(["/tmp", "/tmp/.runtime"]);
  if (process.env.TMPDIR) bases.add(process.env.TMPDIR);
  for (const dir of bases) {
    try { fs.mkdirSync(dir, { recursive: true }); }
    catch { /* launch reports the real filesystem error */ }
  }
}

function pageOptions(width, height) {
  return { viewport: { width, height }, deviceScaleFactor: DEVICE_SCALE, isMobile: true,
           hasTouch: true, userAgent: MOBILE_UA };
}

async function launchBrowser(chromium) {
  ensureBrowserTemp();
  return chromium.launch({ headless: true, args: LAUNCH_ARGS });
}

async function touchSession(page) {
  if (!page.__p2pTouch) page.__p2pTouch = await page.context().newCDPSession(page);
  return page.__p2pTouch;
}

async function touchPoint(page, type, x, y) {
  const cdp = await touchSession(page);
  await cdp.send("Input.dispatchTouchEvent", {
    type, touchPoints: type === "touchEnd" ? [] : [{ x, y, id: 1 }],
  });
}

async function tapCss(page, x, y) {
  await touchPoint(page, "touchStart", x, y);
  await touchPoint(page, "touchEnd", x, y);
}

async function dragCss(page, x1, y1, x2, y2, duration = 0) {
  await touchPoint(page, "touchStart", x1, y1);
  const steps = Math.max(6, Math.ceil(duration / 33)), started = Date.now();
  try {
    for (let i = 1; i <= steps; i++) {
      const delay = started + duration * i / steps - Date.now();
      if (delay > 0) await page.waitForTimeout(delay);
      await touchPoint(page, "touchMove", x1 + (x2 - x1) * i / steps, y1 + (y2 - y1) * i / steps);
    }
  } finally { await touchPoint(page, "touchEnd", x2, y2); }
}

async function playEvents(page, events, { audio = false, observe = true, inputViewport = false, onObservation } = {}) {
  const observations = [];
  let audioCursor = null;
  for (const e of events) {
    if (!e || !["wait", "tap", "click", "hold", "move", "drag", "key", "mute"].includes(e.type))
      throw new Error("unsupported_event_type");
    const surface = inputViewport && e.type !== "wait" ? await page.evaluate(() => ({
      width: innerWidth, height: innerHeight, scale: visualViewport?.scale,
    })) : null;
    const audioBefore = audio ? await page.evaluate(() => window.__p2pAudioSnapshot()) : null;
    if (e.type === "mute") {
      const readFlags = () => page.evaluate(() => {
        const names = ["AUDIO_MUTED", "SOUND_ON", "soundOn", "muted"];
        const flags = {};
        for (const name of names) if (typeof window[name] === "boolean") flags[name] = window[name];
        return flags;
      });
      const before = await readFlags();
      await tapCss(page, numberOption(e.x, 0, 0, 100000), numberOption(e.y, 0, 0, 100000));
      await page.waitForTimeout(200);
      const after = await readFlags();
      const mutedValue = { AUDIO_MUTED: true, SOUND_ON: false, soundOn: false, muted: true };
      const changed = Object.keys(before).some((name) => name in after && before[name] !== after[name]
        && after[name] === mutedValue[name]);
      await page.evaluate((probe) => { window.__p2pMuteProbe = probe; },
        { before, after, flag_changed_to_muted: changed });
    } else if (e.type === "wait") await page.waitForTimeout(numberOption(e.ms, 200, 0, 30000));
    else if (e.type === "tap" || e.type === "click")
      await tapCss(page, numberOption(e.x, 0, 0, 100000), numberOption(e.y, 0, 0, 100000));
    else if (e.type === "hold") {
      const x = numberOption(e.x, 0, 0, 100000), y = numberOption(e.y, 0, 0, 100000);
      const duration = numberOption(e.ms ?? e.duration_ms, 400, 16, 10000);
      await touchPoint(page, "touchStart", x, y);
      try { await page.waitForTimeout(duration); }
      finally { await touchPoint(page, "touchEnd", x, y); }
    }
    else if (e.type === "move")
      await page.mouse.move(numberOption(e.x, 0, 0, 100000), numberOption(e.y, 0, 0, 100000));
    else if (e.type === "drag")
      await dragCss(page, numberOption(e.x1, 0, 0, 100000), numberOption(e.y1, 0, 0, 100000),
                    numberOption(e.x2, 0, 0, 100000), numberOption(e.y2, 0, 0, 100000),
                    numberOption(e.ms ?? e.duration_ms, 0, 0, 10000));
    else await page.keyboard.press(String(e.key || "Enter"));
    const row = { index: observations.length, input_type: e.type, input_label: e.state ?? null };
    if (surface) row.input_viewport = surface;
    if (observe) {
      const snapshot = await page.evaluate(() => ({
        markup: document.body?.innerHTML || "", url: location.href,
        playable_state: window.__playable?.state ?? null,
      }));
      Object.assign(row, { observed_dom_sha256: sha(snapshot.markup), observed_url: snapshot.url,
        observed_playable_state: snapshot.playable_state });
    }
    if (audio) {
      const after = await page.evaluate(() => window.__p2pAudioSnapshot());
      const active = (m) => !m.muted && m.volume > 0 && !m.paused && m.time > 0;
      const signals = after.events.slice(audioCursor ?? audioBefore.events.length);
      audioCursor = after.events.length;
      row.feedback_trigger_observed = signals.some((s) =>
        (s.kind === "source_start" && s.output_connected) ||
        (s.kind === "native_media_play" && !s.muted && s.outcome === "resolved"));
      row.audio_activity_observed = row.feedback_trigger_observed
        || after.paths.length > 0
        || after.media.some((m) => active(m) && m.time !== audioBefore.media.find((p) => p.id === m.id)?.time);
      const activeMedia = audioBefore.media.filter(active);
      row.mute_effect_observed = e.type === "mute" && (activeMedia.length + audioBefore.paths.length > 0)
        && activeMedia.every((p) =>
          after.media.some((m) => m.id === p.id && (m.muted || m.volume === 0 || m.paused)))
        && audioBefore.paths.every((route) =>
          after.contexts.some((c) => c.id === route.context && c.state === "suspended") ||
          route.gains.some((id) => after.gains.some((g) => g.id === id && g.value === 0)));
      row.audio_signals = signals;
    }
    if (onObservation) await onObservation(row);
    observations.push(row);
  }
  return observations;
}

// ---------------------------------------------------------------- V4 4.2.0
// Container stand-ins for ad-network SDK interfaces; self-contained, no external skill.
// Installed ONLY with an explicit --container: stubs change which branch a
// playable takes, so they are never on by default and always reported.
function containerStub(name) {
  const push = (method, target) => (window.__p2pCTA = window.__p2pCTA || []).push(
    { method, target: target == null ? null : String(target), t: performance.now() });
  window.__p2pInputs = window.__p2pInputs || [];
  if (!window.__p2pInputsTracked) {
    window.__p2pInputsTracked = true;
    for (const type of ["pointerdown", "keydown"])
      window.addEventListener(type, () => window.__p2pInputs.push(performance.now()), { capture: true, passive: true });
  }
  if (name === "fb") window.FbPlayableAd = { onCTAClick: () => push("FbPlayableAd.onCTAClick") };
  else if (name === "exitapi") window.ExitApi = { exit: () => push("ExitApi.exit") };
  else if (name === "pangle") window.openAppStore = () => push("openAppStore");
  else if (name === "mintegral") {
    window.gameReady = () => {
      push("gameReady");
      setTimeout(() => { if (typeof window.gameStart === "function") window.gameStart(); }, 2500);
    };
    window.install = () => push("install");
    window.gameEnd = () => push("gameEnd");
    window.gameRetry = () => push("gameRetry");
  } else if (name === "liftoff") {
    window.addEventListener("message", (e) => {
      if (e.data === "download" || e.data === "complete") push("postMessage:" + e.data);
    });
  } else if (name === "mraid") {
    let state = "loading", viewable = false;
    const L = {};
    const fire = (e, v) => (L[e] || []).slice().forEach((h) => h(v));
    window.mraid = {
      getState: () => state, getVersion: () => "3.0", getPlacementType: () => "interstitial",
      isViewable: () => viewable,
      addEventListener: (e, h) => { (L[e] = L[e] || []).push(h); },
      removeEventListener: (e, h) => { L[e] = (L[e] || []).filter((x) => x !== h); },
      open: (u) => push("mraid.open", u), close: () => push("mraid.close"),
      expand: () => {}, useCustomClose: () => {}, setOrientationProperties: () => {},
      getMaxSize: () => ({ width: innerWidth, height: innerHeight }),
      getScreenSize: () => ({ width: screen.width, height: screen.height }),
      getAudioVolume: () => 100,
    };
    setTimeout(() => { state = "default"; fire("ready"); fire("stateChange", "default"); }, 600);
    setTimeout(() => { viewable = true; fire("viewableChange", true); fire("exposureChange", 100); }, 2500);
  }
}

const checkContainer = (name) => {
  if (name === undefined || name === true) return null;
  if (!CONTAINERS.includes(String(name))) throw new Error("unknown_container");
  return String(name);
};

const firstInputCTA = (calls, inputs) => {
  if (!inputs.length) return null;
  const end = inputs.length > 1 ? inputs[1] : Infinity;
  return calls.some((c) => typeof c.t === "number" && c.t >= inputs[0] && c.t < end);
};

function ctaNavigationInit() {
  window.__p2pCTA = window.__p2pCTA || [];
  window.open = function (url, target) {
    const browsingTarget = target === undefined ? null : String(target);
    window.__p2pCTA.push({
      method: "window.open", target: url == null ? null : String(url), browsing_target: browsingTarget,
      navigation: browsingTarget?.toLowerCase() === "_self" ? "same_page" : "not_same_page",
      t: performance.now(),
    });
    return null;
  };
  // In a top-level test page Chromium treats these like _self, which would
  // hide an escape from the playable's frame in a real embedded placement.
  window.addEventListener("click", (e) => {
    const link = e.composedPath().find((el) => el?.matches?.("a[href],area[href]"));
    if (!link || link.hasAttribute("download")) return;
    const target = () => link.getAttribute("target") ||
      document.querySelector("base[target]")?.getAttribute("target") || "";
    setTimeout(() => {
      const browsingTarget = target();
      if (!e.defaultPrevented && ["_top", "_parent"].includes(browsingTarget.toLowerCase()))
        window.__p2pCTA.push({ method: "anchor", target: link.href, browsing_target: browsingTarget,
          navigation: "not_same_page", t: performance.now() });
    });
  }, true);
}

// Native anchor/area opens (including <base target>) do not call the JS hook.
async function observeNativeOpens(page, calls) {
  const cdp = await page.context().newCDPSession(page);
  cdp.on("Page.windowOpen", ({ url, windowName }) => {
    calls.push({ method: "native_window_open", target: url || null, browsing_target: windowName || null,
      navigation: "not_same_page" });
  });
  await cdp.send("Page.enable");
}

const isStoreTarget = (value) => {
  if (!value) return false;
  try {
    const u = new URL(value);
    return ["market:", "itms-apps:", "itms-appss:", "intent:"].includes(u.protocol)
      || (["http:", "https:"].includes(u.protocol)
        && ["apps.apple.com", "itunes.apple.com", "play.google.com", "market.android.com"].includes(u.hostname));
  } catch { return false; }
};

const SDK_EXITS = new Set(["mraid.open", "FbPlayableAd.onCTAClick", "ExitApi.exit", "openAppStore",
  "install", "postMessage:download"]);

// Generic probes for ANY third-party playable: no runtime contract required.
function qaInit() {
  const now = () => performance.now();
  window.__p2pAudio = [];
  window.__p2pCTA = window.__p2pCTA || [];
  window.__p2pInputs = window.__p2pInputs || [];
  if (!window.__p2pInputsTracked) {
    window.__p2pInputsTracked = true;
    for (const type of ["pointerdown", "keydown"])
      window.addEventListener(type, () => window.__p2pInputs.push(now()), { capture: true, passive: true });
  }
  const wrap = (Native, api) => class extends Native {
    constructor(...a) {
      super(...a);
      window.__p2pAudio.push({ kind: "context_created", api, state: this.state, t: now() });
      this.addEventListener("statechange", () =>
        window.__p2pAudio.push({ kind: "statechange", state: this.state, t: now() }));
    }
    resume(...a) {
      window.__p2pAudio.push({ kind: "resume", t: now() });
      return super.resume(...a);
    }
  };
  if (window.AudioContext) window.AudioContext = wrap(window.AudioContext, "AudioContext");
  if (window.webkitAudioContext) window.webkitAudioContext = wrap(window.webkitAudioContext, "webkitAudioContext");
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    const rec = { kind: "media_play", muted: Boolean(this.muted || this.volume === 0), t: now(), outcome: "attempted" };
    window.__p2pAudio.push(rec);
    try {
      const r = play.apply(this, args);
      Promise.resolve(r).then(() => { rec.outcome = "resolved"; }, () => { rec.outcome = "rejected"; });
      return r;
    } catch (e) { rec.outcome = "rejected"; throw e; }
  };
}

// Audio-only inspection: keep application routing intact. It observes native
// playback and output gain controls, not audible samples or timbre.
function audioInit() {
  const media = new Set(), ids = new WeakMap(), gains = new Set(), contexts = new Set();
  const edges = new WeakMap(), sources = new Map(), reroutedMedia = new WeakSet();
  let nextId = 0;
  const id = (x) => { if (!ids.has(x)) ids.set(x, ++nextId); return ids.get(x); };
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    media.add(this);
    const r = play.apply(this, args);
    const rec = { kind: "native_media_play", muted: this.muted || this.volume === 0 ||
      reroutedMedia.has(this), outcome: "attempted" };
    window.__p2pAudio.push(rec);
    Promise.resolve(r).then(() => { rec.outcome = "resolved"; }, () => { rec.outcome = "rejected"; });
    return r;
  };
  const mediaSource = AudioContext.prototype.createMediaElementSource;
  AudioContext.prototype.createMediaElementSource = function (element) {
    const node = mediaSource.call(this, element);
    reroutedMedia.add(element);
    contexts.add(this);
    sources.set(node, { element });
    return node;
  };
  function paths(node) {
    const context = node.context;
    if (context.state !== "running") return [];
    const positive = [], stack = [{ node, used: [], gains: [] }];
    // Audio DAGs are usually tiny. Cycles or unusually large graphs stay diagnostic.
    for (let count = 0; stack.length && count < 256; count++) {
      const f = stack.pop();
      if (f.node === context.destination) { positive.push({ context: id(context), gains: f.gains }); continue; }
      if (f.used.includes(f.node) || (f.node instanceof GainNode && f.node.gain.value === 0)) continue;
      const used = [...f.used, f.node];
      const via = f.node instanceof GainNode ? [...f.gains, id(f.node)] : f.gains;
      for (const edge of edges.get(f.node) || []) stack.push({ node: edge.target, used, gains: via });
    }
    return stack.length ? [] : positive;
  }
  const connect = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (target, ...args) {
    const result = connect.call(this, target, ...args);
    if (target instanceof AudioNode) {
      if (!edges.has(this)) edges.set(this, []);
      const output = args[0] ?? 0, input = args[1] ?? 0;
      if (!edges.get(this).some((e) => e.target === target && e.output === output && e.input === input))
        edges.get(this).push({ target, output, input });
    }
    if (this instanceof GainNode) gains.add(this);
    return result;
  };
  const disconnect = AudioNode.prototype.disconnect;
  AudioNode.prototype.disconnect = function (...args) {
    const result = disconnect.apply(this, args);
    const [target, output, input] = args;
    edges.set(this, (edges.get(this) || []).filter((e) => {
      if (!args.length) return false;
      if (typeof target === "number") return e.output !== target;
      return e.target !== target || (output !== undefined && e.output !== output) ||
        (input !== undefined && e.input !== input);
    }));
    return result;
  };
  const start = AudioScheduledSourceNode.prototype.start;
  AudioScheduledSourceNode.prototype.start = function (...args) {
    const result = start.apply(this, args);
    const context = this.context, when = args[0] ?? 0;
    contexts.add(context);
    sources.set(this, { when });
    this.addEventListener("ended", () => { sources.delete(this); }, { once: true });
    window.__p2pAudio.push({ kind: "source_start", state: context.state, t: performance.now(),
      output_connected: when <= context.currentTime && (!(this instanceof AudioBufferSourceNode) || !!this.buffer)
        && paths(this).length > 0 });
    return result;
  };
  window.__p2pAudioSnapshot = () => ({
    events: window.__p2pAudio.slice(),
    media: [...new Set([...media, ...document.querySelectorAll("audio,video")])].filter((e) => !reroutedMedia.has(e)).map((e) => ({
      id: id(e), muted: e.muted, volume: e.volume, paused: e.paused, time: e.currentTime,
    })),
    gains: [...gains].map((g) => ({ id: id(g), value: g.gain.value, running: g.context.state === "running" })),
    contexts: [...contexts].map((c) => ({ id: id(c), state: c.state })),
    paths: [...sources].flatMap(([node, s]) => (s.element
      ? !s.element.paused && !s.element.muted && s.element.volume > 0 && s.element.currentTime > 0
      : s.when <= node.context.currentTime && (!(node instanceof AudioBufferSourceNode) || !!node.buffer))
      ? paths(node) : []),
  });
}

async function openQAPage(browser, url, viewport, container, log, phase) {
  const page = await browser.newPage(pageOptions(viewport.width, viewport.height));
  let loaded = false;
  const where = () => ({ phase: phase.name, viewport: viewport.label });
  page.on("request", (r) => {
    const u = r.url();
    if (u === url || u.startsWith("data:") || u.startsWith("blob:")) return;
    if (r.isNavigationRequest() && r.frame() === page.mainFrame() && loaded)
      log.navigations.push({ url: u, ...where() });
    else log.requests.push({ url: u, type: r.resourceType(), ...where() });
  });
  page.on("websocket", (ws) => log.requests.push({ url: ws.url(), type: "websocket", ...where() }));
  page.on("console", (m) => { if (m.type() === "error") log.errors.push({ text: m.text().slice(0, 300), ...where() }); });
  page.on("pageerror", (e) => log.errors.push({ text: String(e).slice(0, 300), ...where() }));
  await page.addInitScript(qaInit);
  await page.addInitScript(ctaNavigationInit);
  if (container) await page.addInitScript(containerStub, container);
  if (log.nativeOpens) await observeNativeOpens(page, log.nativeOpens);
  await page.context().route("**/*", (route) => {
    const u = route.request().url();
    if (/^(https?|wss?):/i.test(u) && u !== url) return route.abort("aborted");
    return route.continue();
  });
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  loaded = true;
  return page;
}

// Pixel statistics run inside a blank helper page: no Node image dependency.
async function frameStats(helper, buffers) {
  const uris = buffers.map((b) => "data:image/png;base64," + b.toString("base64"));
  return helper.evaluate(async (uris) => {
    const W = 90, H = 160;
    const cv = document.createElement("canvas");
    cv.width = W; cv.height = H;
    const g = cv.getContext("2d", { willReadFrequently: true });
    const grays = [];
    for (const u of uris) {
      const img = new Image();
      img.src = u;
      await img.decode();
      g.clearRect(0, 0, W, H);
      g.drawImage(img, 0, 0, W, H);
      const d = g.getImageData(0, 0, W, H).data;
      const a = new Float32Array(W * H);
      for (let i = 0; i < W * H; i++) a[i] = 0.299 * d[i * 4] + 0.587 * d[i * 4 + 1] + 0.114 * d[i * 4 + 2];
      grays.push(a);
    }
    const ratio = (x, y) => { let c = 0; for (let i = 0; i < x.length; i++) if (Math.abs(x[i] - y[i]) > 24) c++; return c / x.length; };
    const std = (x) => { let m = 0; for (const v of x) m += v; m /= x.length; let s = 0; for (const v of x) s += (v - m) ** 2; return Math.sqrt(s / x.length); };
    const consecutive = [];
    for (let i = 1; i < grays.length; i++) consecutive.push(ratio(grays[i - 1], grays[i]));
    return { consecutive, first_last: grays.length > 1 ? ratio(grays[0], grays[grays.length - 1]) : 0,
             luma_std: grays.map(std) };
  }, uris);
}

async function composeGrid(helper, rows, cellW, cellH, headers) {
  const data = rows.map((r) => ({ a: "data:image/png;base64," + r.a.toString("base64"),
                                  b: "data:image/png;base64," + r.b.toString("base64"), label: r.label }));
  const b64 = await helper.evaluate(async ({ data, cellW, cellH, headers }) => {
    const pad = 8, head = 28, lab = 22;
    const cv = document.createElement("canvas");
    cv.width = pad * 3 + cellW * 2;
    cv.height = head + data.length * (cellH + lab + pad) + pad;
    const g = cv.getContext("2d");
    g.fillStyle = "#1e1e1e"; g.fillRect(0, 0, cv.width, cv.height);
    g.fillStyle = "#ffffff"; g.font = "bold 16px sans-serif";
    g.fillText(headers[0], pad, 20); g.fillText(headers[1], pad * 2 + cellW, 20);
    let y = head;
    for (const row of data) {
      g.fillStyle = "#cccccc"; g.font = "13px sans-serif"; g.fillText(row.label, pad, y + 15);
      y += lab;
      for (const [k, x] of [["a", pad], ["b", pad * 2 + cellW]]) {
        const img = new Image();
        img.src = row[k];
        await img.decode();
        const s = Math.min(cellW / img.width, cellH / img.height);
        const w = img.width * s, h = img.height * s;
        g.drawImage(img, x + (cellW - w) / 2, y + (cellH - h) / 2, w, h);
      }
      y += cellH + pad;
    }
    return cv.toDataURL("image/png").split(",")[1];
  }, { data, cellW, cellH, headers });
  return Buffer.from(b64, "base64");
}

const defaultWorkDir = (sub) => path.resolve(path.join(
  process.env.ADCREATIVEBUDDY_SKILL_WORK_DIR || path.resolve("work"), "playable-to-playable", sub));

const normalizeRequest = (u, file) => {
  if (u.startsWith("file:")) {
    try { return "file:" + path.relative(path.dirname(path.resolve(file)), fileURLToPath(u)).split(path.sep).join("/"); }
    catch { return u; }
  }
  return u;
};
const normalizeError = (text, file) => {
  const href = pathToFileURL(path.resolve(file)).href;
  return String(text).split(href).join("<page>").split(path.resolve(file)).join("<page>")
    .replace(/:\d+:\d+/g, "").replace(/\s+/g, " ").trim().slice(0, 200);
};

const HOOK_THRESHOLD = 0.03;
const BLANK_STD = 2;
const QA_VIEWPORTS = [{ label: "portrait", width: 405, height: 720 },
                      { label: "tablet", width: 768, height: 1024 },
                      { label: "landscape", width: 844, height: 390 }];

function qaContext(chromium, browser, file, events, container, idleMs) {
  const executable = chromium.executablePath();
  const st = fs.existsSync(executable) ? fs.statSync(executable) : null;
  return {
    runner_sha256: sha(fs.readFileSync(fileURLToPath(import.meta.url))),
    browser_version: browser.version(), chromium_executable: executable,
    executable_stamp: st ? [st.size, st.mtimeMs] : null,
    platform: process.platform, architecture: process.arch, node: process.version,
    source_path: fs.realpathSync(file), event_sha256: sha(JSON.stringify(events)), container,
    idle_ms: idleMs, viewports: QA_VIEWPORTS, device_scale_factor: DEVICE_SCALE,
    input: "native_touch", mobile: true,
  };
}

function usableCachedBaseline(row, key, artifact) {
  if (row?.command !== "browser.qa" || row.profile !== "baseline" || row.ok !== true
      || row.baseline_context_sha256 !== key || row.artifact_sha256 !== artifact
      || row.baseline_artifact_sha256 !== null || !Array.isArray(row.observations?.local_requests)
      || row.observations.local_requests.length || !Array.isArray(row.screenshots) || row.screenshots.length < 8)
    return false;
  return row.screenshots.every((shot) => fs.existsSync(shot.path) && sha(fs.readFileSync(shot.path)) === shot.sha256);
}

function readCache(file, key, artifact) {
  try {
    const row = JSON.parse(fs.readFileSync(file, "utf8"));
    return usableCachedBaseline(row, key, artifact) ? row : null;
  } catch { return null; }
}

function reserveDelivery() {
  const { directory, limit, signature, proposal } =
    JSON.parse(process.env.P2P_BROWSER_DELIVERY_ATTEMPTS || "{}");
  if (!directory || !Number.isInteger(limit)) throw new Error("delivery_requires_toolkit_preflight");
  fs.mkdirSync(directory, { recursive: true });
  for (let n = 1; n <= limit; n++) {
    try {
      fs.writeFileSync(path.join(directory, `${n}.json`),
        JSON.stringify({ signature, started_at: Date.now() / 1000 }), { flag: "wx" });
      return;
    } catch (e) { if (e.code !== "EEXIST") throw e; }
  }
  throw Object.assign(new Error("delivery_attempt_budget_exceeded"), {
    detail: `proposal ${proposal} already used all ${limit} delivery QA attempts`,
  });
}

async function runQA(chromium, opts, ctx) {
  if (!opts.file || opts.file === true) throw new Error("missing_file_or_url");
  const file = path.resolve(String(opts.file));
  if (!fs.existsSync(file)) throw new Error("html_not_found");
  const artifactSha = sha(fs.readFileSync(file));
  const url = pathToFileURL(file).href;
  const container = checkContainer(opts.container);
  const idleMs = numberOption(opts.idle_ms, 15000, 3000, 30000);
  const profile = opts.profile || null;
  if (profile === "baseline" && (opts.baseline || opts.source || opts.report_out || opts.out_dir))
    throw Object.assign(new Error("baseline_profile_manages_its_own_outputs"), {
      detail: "drop --out-dir, --report-out, --baseline and --source; the baseline profile writes its own cache",
    });
  if (profile === "delivery" && (!opts.baseline || !opts.source || !opts.report_out || idleMs !== 15000))
    throw new Error("delivery_requires_baseline_report_and_default_idle");
  let baseline = null;
  let source = file, sourceSha = artifactSha;
  if (opts.baseline) {
    baseline = JSON.parse(fs.readFileSync(String(opts.baseline), "utf8"));
    if (!baseline || baseline.command !== "browser.qa" || !baseline.observations)
      throw new Error("baseline_not_a_qa_result");
    // A baseline without the declared original could be self-made and would let
    // newly added requests be mislabelled "inherited". --source is mandatory.
    if (!opts.source || opts.source === true) throw new Error("baseline_source_required");
    source = path.resolve(String(opts.source));
    sourceSha = sha(fs.readFileSync(source));
    if (deliveryBinding && sourceSha !== deliveryBinding.source_sha256) throw new Error("delivery_source_changed");
    if (baseline.artifact_sha256 !== sourceSha) throw new Error("baseline_not_from_source");
    if ((baseline.container || null) !== container) throw new Error("baseline_container_mismatch");
  }
  const events = opts.events ? JSON.parse(fs.readFileSync(String(opts.events), "utf8")) : [];
  const list = Array.isArray(events) ? events : events?.events;
  if (!Array.isArray(list)) throw new Error("bad_events_format");
  ctx.browser = await launchBrowser(chromium);
  const context = profile === "baseline" || profile === "delivery"
    ? qaContext(chromium, ctx.browser, source, list, container, idleMs) : null;
  const key = context ? sha(JSON.stringify({ source_sha256: sourceSha, ...context })) : null;
  if (profile === "delivery" && (baseline.profile !== "baseline" || baseline.baseline_context_sha256 !== key
      || baseline.baseline_artifact_sha256 !== null || baseline.ok !== true
      || !Array.isArray(baseline.screenshots) || baseline.screenshots.length < 8
      || !baseline.screenshots.every((s) => fs.existsSync(s.path) && sha(fs.readFileSync(s.path)) === s.sha256)))
    throw new Error("baseline_context_mismatch");
  let outDir = path.resolve(String(opts.out_dir || defaultWorkDir("qa")));
  let reportOut = opts.report_out ? path.resolve(String(opts.report_out)) : null;
  let cacheFile = null;
  if (profile === "baseline") {
    const cacheDir = defaultWorkDir("qa-baselines");
    fs.mkdirSync(cacheDir, { recursive: true });
    cacheFile = path.join(cacheDir, key + ".json");
    const cached = readCache(cacheFile, key, artifactSha);
    if (cached) return { ...cached, report_out: cacheFile, baseline_cache: "hit" };
    if (process.env.P2P_BASELINE_REBUILD_BLOCKED === "1") throw new Error("duplicate_call_blocked");
    outDir = fs.mkdtempSync(path.join(cacheDir, key.slice(0, 12) + "-"));
    reportOut = path.join(outDir, "baseline_qa.json");
  }
  const protectedInputs = [file, opts.baseline, opts.events, opts.source, opts.plan, opts.guard,
                           ...(baseline?.screenshots || []).map((s) => s.path)];
  if (reportOut) guardOutput(reportOut, protectedInputs);
  const shotNames = [...Array.from({ length: 4 }, (_, i) => `qa_hook_${i}.png`),
    "qa_idle_end.png", ...(list.length ? ["qa_after_events.png"] : []),
    ...QA_VIEWPORTS.map((vp) => `qa_${vp.label}.png`)];
  for (const name of shotNames) guardOutput(path.join(outDir, name), [...protectedInputs, reportOut]);
  if (profile === "delivery") reserveDelivery();
  if (reportOut) writeReport(reportOut, { ok: false, command: "browser.qa", status: "not_performed" });
  fs.mkdirSync(outDir, { recursive: true });
  const helper = await ctx.browser.newPage();
  const log = { requests: [], navigations: [], errors: [], nativeOpens: [] };
  const phase = { name: "load" };
  const shots = [];
  const save = async (page, name) => {
    const p = path.join(outDir, name);
    guardOutput(p, [...protectedInputs, reportOut]);
    const buf = await page.screenshot();
    fs.writeFileSync(p, buf);
    shots.push({ name, path: p, sha256: sha(buf) });
    return buf;
  };

  const main = QA_VIEWPORTS[0];
  const page = await openQAPage(ctx.browser, url, main, container, log, phase);
  await page.waitForTimeout(500);
  phase.name = "idle";
  const t0 = Date.now();
  const hookFrames = [];
  for (let i = 0; i < 4; i++) {
    hookFrames.push(await save(page, `qa_hook_${i}.png`));
    if (i < 3) await page.waitForTimeout(500);
  }
  const hook = await frameStats(helper, hookFrames);
  const stateStart = await page.evaluate(() => window.__playable?.state ?? null);
  await page.waitForTimeout(Math.max(0, idleMs - (Date.now() - t0)));
  const idleEnd = await save(page, "qa_idle_end.png");
  const idleDiff = await frameStats(helper, [hookFrames[0], idleEnd]);
  const stateEnd = await page.evaluate(() => window.__playable?.state ?? null);
  const idleNavigations = log.navigations.length;
  phase.name = "events";
  if (list.length) {
    await playEvents(page, list, { observe: false });
    await save(page, "qa_after_events.png");
  }
  const probe = await page.evaluate(() => ({
    audio: window.__p2pAudio || [], cta: window.__p2pCTA || [], inputs: window.__p2pInputs || [] }));
  await page.close();

  const viewports = [];
  for (const vp of QA_VIEWPORTS) {
    phase.name = "viewport";
    const p = await openQAPage(ctx.browser, url, vp, container, log, phase);
    await p.waitForTimeout(1000);
    const buf = await save(p, `qa_${vp.label}.png`);
    const st = await frameStats(helper, [buf]);
    viewports.push({ label: vp.label, width: vp.width, height: vp.height,
                     luma_std: Number(st.luma_std[0].toFixed(3)), blank: st.luma_std[0] < BLANK_STD });
    await p.close();
  }

  const firstInput = probe.inputs.length ? probe.inputs[0] : Infinity;
  const before = probe.audio.filter((a) => a.t < firstInput);
  const ctaBefore = probe.cta.filter((c) => typeof c.t === "number" && c.t < firstInput);
  const uniq = (xs) => [...new Set(xs)].sort();
  const observations = {
    external_requests: uniq(log.requests.filter((r) => /^(https?|wss?):/i.test(r.url)).map((r) => r.url)),
    local_requests: uniq(log.requests.filter((r) => r.url.startsWith("file:")).map((r) => normalizeRequest(r.url, file))),
    errors: uniq(log.errors.map((e) => normalizeError(e.text, file))),
    context_before_input: before.filter((a) => a.kind === "context_created").length,
    sound_before_input: before.filter((a) => a.kind === "resume" ||
      (a.kind === "statechange" && a.state === "running") ||
      (a.kind === "media_play" && !a.muted)).length,
    idle_cta: ctaBefore.length + idleNavigations,
    idle_cta_calls: ctaBefore.map((c) => c.method),
    non_current_page_store_opens: [...probe.cta, ...log.nativeOpens]
      .filter((c) => c.navigation === "not_same_page" && isStoreTarget(c.target)),
    hook_change_ratio: Number(Math.max(hook.first_last, ...hook.consecutive).toFixed(4)),
    idle_change_ratio: Number(idleDiff.first_last.toFixed(4)),
    idle_state: { start: stateStart, end: stateEnd, changed: stateStart !== stateEnd },
    inputs_dispatched: probe.inputs.length,
    interaction_coverage: probe.inputs.length ? "input_dispatched_outcome_not_checked" : "not_performed",
    cta_on_first_input: container ? firstInputCTA(probe.cta, probe.inputs) : null,
    viewports,
  };

  const checks = [];
  const add = (id, verdict, observed, base, note) => checks.push({ id, verdict, observed, baseline: base, note });
  const b = baseline ? baseline.observations : null;
  const listCheck = (id, cur, prev, failVerdict) => {
    if (!b) return add(id, cur.length ? "needs_human" : "passed", cur, null, "no baseline: cannot tell inherited from new");
    const added = cur.filter((x) => !prev.includes(x));
    add(id, added.length ? failVerdict : (cur.length ? "inherited" : "passed"), added.length ? added : cur, prev);
  };
  listCheck("no_new_external_requests", observations.external_requests, b?.external_requests || [], "failed");
  listCheck("no_new_local_file_requests", observations.local_requests, b?.local_requests || [], "failed");
  listCheck("no_new_console_errors", observations.errors, b?.errors || [], "failed");
  const countCheck = (id, cur, prev, failVerdict) => {
    if (!b) return add(id, cur ? "needs_human" : "passed", cur, null, "no baseline: cannot tell inherited from new");
    add(id, cur && !prev ? failVerdict : (cur ? "inherited" : "passed"), cur, prev);
  };
  countCheck("no_sound_before_first_input", observations.sound_before_input, b?.sound_before_input || 0, "failed");
  countCheck("no_audio_context_before_first_input", observations.context_before_input, b?.context_before_input || 0, "needs_human");
  countCheck("no_cta_without_input", observations.idle_cta, b?.idle_cta || 0, "failed");
  if (profile !== "baseline" && (b || observations.non_current_page_store_opens.length)) {
    const violations = observations.non_current_page_store_opens;
    add("observed_store_cta_same_page", violations.length ? "failed" : "passed", violations, null,
        "known store destinations only; unexercised CTA branches require a separate CTA replay");
  }
  const hookOk = observations.hook_change_ratio >= HOOK_THRESHOLD;
  if (!b) add("screen_moves_without_input", hookOk ? "passed" : "needs_human", observations.hook_change_ratio, null,
              "pixel sampling can miss motion; inspect qa_hook_*.png");
  else add("screen_moves_without_input",
           hookOk ? "passed" : (b.hook_change_ratio >= HOOK_THRESHOLD ? "needs_human" : "inherited"),
           observations.hook_change_ratio, b.hook_change_ratio);
  for (const vp of viewports) {
    const prev = b ? (b.viewports || []).find((x) => x.label === vp.label) : null;
    const verdict = !vp.blank ? "passed" : (!b ? "needs_human" : (prev && prev.blank ? "inherited" : "needs_human"));
    add("renders_" + vp.label, verdict, vp.luma_std, prev ? prev.luma_std : null);
  }
  add("no_auto_progress_without_input", "needs_human", observations.idle_state,
      b ? b.idle_state : null, "not generically decidable; compare qa_hook_0.png with qa_idle_end.png");

  const decisive = checks.filter((c) => c.id !== "no_auto_progress_without_input");
  const status = decisive.some((c) => c.verdict === "failed") ? "failed"
    : (decisive.some((c) => c.verdict === "needs_human") ? "needs_human" : "passed");
  const result = {
    ok: status !== "failed", command: "browser.qa", artifact_sha256: artifactSha, status,
    requires_human_review: status === "needs_human",
    baseline_artifact_sha256: baseline ? baseline.artifact_sha256 : null,
    baseline_mode: baseline ? "regression_vs_original" : "absolute_needs_human",
    ...(context ? { profile, baseline_context_sha256: key, baseline_context: context } : {}),
    ...(deliveryBinding ? { bound_to: deliveryBinding } : {}),
    container, idle_ms: idleMs, device_scale_factor: DEVICE_SCALE, input: "native_touch",
    checks, observations, screenshots: shots,
    raw: { requests: log.requests.slice(0, 50), navigations: log.navigations.slice(0, 20),
           errors: log.errors.slice(0, 50), audio: probe.audio.slice(0, 50), cta: probe.cta.slice(0, 20) },
    note: "generic probes, no runtime contract assumed; 'all passed' is a floor: every screenshot " +
          "must still be inspected. no_auto_progress_without_input is always manual.",
  };
  if (sha(fs.readFileSync(file)) !== artifactSha || sha(fs.readFileSync(source)) !== sourceSha)
    throw new Error("qa_input_changed");
  if (reportOut) {
    fs.mkdirSync(path.dirname(reportOut), { recursive: true });
    writeReport(reportOut, result);
    result.report_out = reportOut;
  }
  if (cacheFile) {
    const reusable = usableCachedBaseline(result, key, artifactSha);
    result.baseline_cache = reusable ? "miss" : "not_reusable";
    if (reusable) {
      const tmp = reportOut + ".cache";
      fs.writeFileSync(tmp, JSON.stringify(result, null, 2));
      fs.renameSync(tmp, cacheFile);
      result.report_out = cacheFile;
    }
  }
  return result;
}

async function runStory(chromium, opts, ctx) {
  for (const k of ["file", "baseline_file", "events", "out"])
    if (!opts[k] || opts[k] === true) throw new Error("missing_" + k);
  const file = path.resolve(String(opts.file)), base = path.resolve(String(opts.baseline_file));
  if (!fs.existsSync(file) || !fs.existsSync(base)) throw new Error("html_not_found");
  const events = JSON.parse(fs.readFileSync(String(opts.events), "utf8"));
  const list = Array.isArray(events) ? events : events?.events;
  if (!Array.isArray(list)) throw new Error("bad_events_format");
  const out = path.resolve(String(opts.out));
  const sourceSha = sha(fs.readFileSync(base));
  if (deliveryBinding && sourceSha !== deliveryBinding.source_sha256) throw new Error("delivery_source_changed");
  guardOutput(out, [...browserInputs(opts), opts.report_out]);
  const width = numberOption(opts.width, 405, 100, 2000), height = numberOption(opts.height, 720, 100, 2000);
  const at = opts.at && opts.at !== true
    ? String(opts.at).split(",").map((x) => Number(x.trim())).filter((x) => Number.isInteger(x) && x >= 0) : null;
  const container = checkContainer(opts.container);
  ctx.browser = await launchBrowser(chromium);
  const helper = await ctx.browser.newPage();
  const MAX_FRAMES = 9;
  const capture = async (htmlPath) => {
    const log = { requests: [], navigations: [], errors: [] };
    const page = await openQAPage(ctx.browser, pathToFileURL(htmlPath).href,
                                  { label: "story", width, height }, container, log, { name: "story" });
    await page.waitForTimeout(numberOption(opts.settle_ms, 800, 0, 10000));
    const frames = [{ label: "start", buf: await page.screenshot() }];
    for (let i = 0; i < list.length && frames.length < MAX_FRAMES; i++) {
      await playEvents(page, [list[i]], { observe: false });
      const take = at ? at.includes(i) : list[i].type !== "wait";
      if (take) frames.push({ label: `#${i} ${list[i].type}`, buf: await page.screenshot() });
    }
    await page.close();
    return { frames, errors: log.errors.length };
  };
  const a = await capture(base), b = await capture(file);
  const n = Math.min(a.frames.length, b.frames.length);
  const cellW = 270, cellH = Math.round(270 * height / width);
  const rows = [];
  for (let i = 0; i < n; i++) rows.push({ a: a.frames[i].buf, b: b.frames[i].buf, label: a.frames[i].label });
  const png = await composeGrid(helper, rows, cellW, cellH, ["original", "derived"]);
  fs.mkdirSync(path.dirname(out), { recursive: true });
  fs.writeFileSync(out, png);
  const diffs = [];
  const rawDir = opts.report_out ? fs.mkdtempSync(path.join(path.dirname(out), ".story-frames-")) : null;
  for (let i = 0; i < n; i++) {
    const st = await frameStats(helper, [a.frames[i].buf, b.frames[i].buf]);
    const pair = { label: a.frames[i].label, original_vs_derived_change_ratio: Number(st.first_last.toFixed(4)) };
    if (rawDir) {
      for (const [key, frame] of [["original", a.frames[i]], ["derived", b.frames[i]]]) {
        const file = path.join(rawDir, `${i}-${key}.png`);
        fs.writeFileSync(file, frame.buf);
        pair[key] = { path: file, sha256: sha(frame.buf) };
      }
    }
    diffs.push(pair);
  }
  if (sha(fs.readFileSync(base)) !== sourceSha) throw new Error("story_source_changed");
  return { story: out, image_valid: png.length > 0, sha256: sha(png), frames: n,
           frame_count_mismatch: a.frames.length !== b.frames.length,
           baseline_artifact_sha256: sourceSha, container, pairs: diffs,
           console_errors: { original: a.errors, derived: b.errors },
           aesthetic_judgement: "main_agent_only",
           note: "same inputs at the same moments on both builds; randomness or timing can still " +
                 "diverge frames. This is review material, not an acceptance verdict." };
}

async function run(cmd, opts, ctx) {
  const chromium = await loadPlaywright();
  if (cmd === "qa") return runQA(chromium, opts, ctx);
  if (cmd === "story") return runStory(chromium, opts, ctx);
  const container = checkContainer(opts.container);
  // Default to the playable authoring viewport (405x720), consistent with
  // story/QA portrait. Coordinates in events.json are viewport-relative; a
  // 900x1100 default silently shifted every tap and caused trial-and-error.
  const width = numberOption(opts.width, 405, 1, 8192);
  const height = numberOption(opts.height, 720, 1, 8192);
  if (!opts.url && !opts.file) throw new Error("missing_file_or_url");
  const url = opts.url || pathToFileURL(path.resolve(String(opts.file))).href;
  if (opts.file && !fs.existsSync(String(opts.file))) throw new Error("html_not_found");
  ctx.browser = await launchBrowser(chromium);
  const page = await ctx.browser.newPage(pageOptions(width, height));
  const navigations = [], nativeOpens = [], resourceRequests = [], consoleErrors = [];
  let loaded = false;
  if (cmd === "cta") {
    await observeNativeOpens(page, nativeOpens);
    // A native link can create a popup whose initial request bypasses page.route.
    await page.context().route("**/*", (route) => route.abort());
  }
  await page.route("**/*", (route) => {
    const request = route.request(), u = request.url();
    if (/^https?:/.test(u)) {
      const navigation = request.isNavigationRequest() && request.frame() === page.mainFrame();
      if (navigation && (loaded || (cmd === "cta" && u !== url))) {
        navigations.push(u);
        // net::ERR_FAILED can replace the playable with Chromium's error
        // document; cancel the navigation without committing a new document.
        return route.abort("aborted");
      }
      if (navigation && !loaded && u !== url) return route.abort();
      if (u === url || (opts.url && new URL(u).origin === new URL(url).origin))
        return route.continue();
      resourceRequests.push({ url: u, type: request.resourceType(), blocked: true });
      return route.abort();
    }
    return route.continue();
  });
  page.on("console", (m) => { if (m.type() === "error") consoleErrors.push(m.text().slice(0, 300)); });
  page.on("pageerror", (e) => consoleErrors.push(String(e).slice(0, 300)));
  await page.addInitScript(ctaNavigationInit);
  await page.addInitScript(() => {
    window.__p2pAudio = [];
    const Native = window.AudioContext || window.webkitAudioContext;
    if (Native) {
      window.AudioContext = class extends Native {
        constructor(...a) {
          super(...a);
          window.__p2pAudio.push({ kind: "AudioContext", state: this.state });
          this.addEventListener("statechange", () => window.__p2pAudio.push({ kind: "statechange", state: this.state }));
        }
      };
    }
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
      const record = { kind: "media_play", muted: this.muted, outcome: "attempted" };
      window.__p2pAudio.push(record);
      try {
        const result = play.apply(this, args);
        Promise.resolve(result).then(() => { record.outcome = "resolved"; }, () => { record.outcome = "rejected"; });
        return result;
      } catch (e) { record.outcome = "rejected"; throw e; }
    };
  });
  if (cmd === "audio") {
    // Both initializers call through to the existing native methods; the
    // snapshot is read only after navigation, regardless of init order.
    await page.addInitScript(audioInit);
  }
  if (container) await page.addInitScript(containerStub, container);
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForTimeout(numberOption(opts.settle_ms, 500, 0, 30000));
  loaded = true;
  const events = opts.events ? JSON.parse(fs.readFileSync(String(opts.events), "utf8")) : [];
  const list = Array.isArray(events) ? events : events?.events;
  if (!Array.isArray(list)) throw new Error("bad_events_format");
  const beforeBody = cmd === "replay" ? await page.evaluate(() => document.body?.innerHTML || "") : null;
  const visibleControl = async () => opts.selector ? page.evaluate((selector) => {
    const el = document.querySelector(selector);
    if (!el || !el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    if (!el.matches("button,a[href],input[type=button],[role=button],[role=link]") && !el.onclick)
      return false;
    const b = el.getBoundingClientRect();
    const hit = document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2);
    return b.width > 0 && b.height > 0 && !!hit && el.contains(hit);
  }, String(opts.selector)) : null;

  if (cmd === "probe") {
    // One-shot DOM discovery so callers can author events.json from real ids and
    // viewport-relative centers instead of guessing selectors in scratch scripts.
    const elements = await page.evaluate((selector) => {
      const nodes = Array.from(document.querySelectorAll(
        selector || "button,a,[role=button],[id],[class*=btn],[class*=tap],[class*=start]"));
      const out = [];
      for (const el of nodes) {
        const r = el.getBoundingClientRect();
        if (r.width <= 0 || r.height <= 0) continue;
        const cx = Math.round(r.left + r.width / 2), cy = Math.round(r.top + r.height / 2);
        if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) continue;
        const label = (el.textContent || "").trim().slice(0, 60);
        out.push({
          tag: el.tagName.toLowerCase(),
          id: el.id || null,
          class: typeof el.className === "string" ? el.className.slice(0, 80) : null,
          text: label || null,
          x: cx, y: cy, width: Math.round(r.width), height: Math.round(r.height),
          visible: getComputedStyle(el).visibility !== "hidden" && getComputedStyle(el).display !== "none",
        });
      }
      return { viewport: { width: innerWidth, height: innerHeight }, elements: out.slice(0, 200) };
    }, opts.selector ? String(opts.selector) : "");
    const surface = await page.evaluate(() => {
      const canvases = Array.from(document.querySelectorAll("canvas")).slice(0, 8).map((el) => {
        const r = el.getBoundingClientRect();
        return { id: el.id || null, x: Math.round(r.x), y: Math.round(r.y),
                 width: Math.round(r.width), height: Math.round(r.height),
                 pixel_width: el.width, pixel_height: el.height };
      });
      const cc = window.cc;
      return {
        css_viewport: { width: innerWidth, height: innerHeight },
        visual_viewport: { scale: visualViewport.scale, width: visualViewport.width,
                           height: visualViewport.height, x: visualViewport.offsetLeft, y: visualViewport.offsetTop },
        device_pixel_ratio: window.devicePixelRatio,
        canvases,
        engine: cc ? {
          present: true,
          graphics: typeof cc.Graphics === "function",
          tween: typeof cc.tween === "function",
          camera_main: !!(cc.Camera && cc.Camera.main),
        } : { present: false },
      };
    });
    return { ...elements, ...surface, count: elements.elements.length,
             device_scale_factor: DEVICE_SCALE, input: "native_touch",
             note: "Probe x/y are layout CSS coordinates, directly usable for events. When viewport meta " +
                   "is missing, raw screenshot pixels also need visual_viewport scale and DPR conversion. " +
                   "Canvas games have no DOM cells, so use canvases[] and redraw only APIs engine reports." };
  }
  if (cmd === "screenshot") {
    const out = path.resolve(String(opts.out || "shot.png"));
    guardOutput(out, [...browserInputs(opts), opts.report_out]);
    await playEvents(page, list, { observe: false });
    fs.mkdirSync(path.dirname(out), { recursive: true });
    await page.screenshot({ path: out });
    const bytes = fs.readFileSync(out);
    return { image_valid: bytes.length > 0, screenshot: out, bytes: bytes.length,
             sha256: sha(bytes), device_scale_factor: DEVICE_SCALE, input: "native_touch",
             css_viewport: { width, height }, navigations, resource_requests: resourceRequests,
             console_errors: consoleErrors };
  }
  if (cmd === "replay") {
    const shot = path.resolve(String(opts.out || (opts.report_out ? `${opts.report_out}.png` : "replay_last.png")));
    const tout = opts.trajectory_out ? path.resolve(String(opts.trajectory_out)) : null;
    guardOutput(shot, [...browserInputs(opts), tout, opts.report_out]);
    if (tout) guardOutput(tout, [...browserInputs(opts), shot, opts.report_out]);
    fs.mkdirSync(path.dirname(shot), { recursive: true });
    const at = opts.at ? String(opts.at).split(",").map(Number) : [];
    const marked = [];
    list.forEach((event, index) => { if (event && event.capture === true) marked.push(index); });
    const checkpointsAt = [...new Set([...at, ...marked])].sort((a, b) => a - b);
    if (checkpointsAt.length > 8 || at.some((i) => !Number.isInteger(i) || i < 0 || i >= list.length))
      throw new Error("invalid_replay_checkpoints");
    const dir = opts.report_out || checkpointsAt.length
      ? fs.mkdtempSync(path.join(path.dirname(shot), ".replay-frames-")) : null;
    const capture = async (target) => ({ path: target, sha256: sha(await page.screenshot({ path: target })) });
    const startState = await page.evaluate(() => window.__playable?.state ?? null);
    const opening = dir ? await capture(path.join(dir, "opening.png")) : null;
    const observations = await playEvents(page, list, { inputViewport: Boolean(opts.report_out), onObservation: async (o) => {
      if (checkpointsAt.includes(o.index)) o.screenshot = await capture(path.join(dir, `${o.index}.png`));
    } });
    const checkpoints = observations.filter((row) => row.screenshot).map((row) => ({
      index: row.index, state: row.input_label, screenshot: row.screenshot,
    }));
    const screenshot = await capture(shot);
    const state = await page.evaluate(() => ({
      title: document.title,
      body_markup: document.body?.innerHTML || "",
      has_playable_contract: typeof window.__playable !== "undefined",
      playable_state: window.__playable?.state ?? null,
      audio: window.__p2pAudio || [],
    }));
    const final = { title: state.title, body_sha256: sha(state.body_markup),
                    has_playable_contract: state.has_playable_contract,
                    playable_state: state.playable_state, audio: state.audio };
    const trajectory = { artifact_sha256: opts.file ? sha(fs.readFileSync(String(opts.file))) : null,
                         ...(opts.profile ? { profile: opts.profile } : {}),
                         ...(deliveryBinding ? { bound_to: deliveryBinding } : {}),
                         artifact_url: opts.url || null, inputs: list, observations, final,
                         navigations, resource_requests: resourceRequests, console_errors: consoleErrors };
    if (tout) { fs.mkdirSync(path.dirname(tout), { recursive: true });
      fs.writeFileSync(tout, JSON.stringify(trajectory, null, 2)); }
    return { render_ok: true, inputs_dispatched: list.filter((e) => e.type !== "wait").length,
             css_viewport: { width, height }, device_scale_factor: DEVICE_SCALE, container,
             ...(opts.report_out ? { replay_inputs: list, local_input: Boolean(opts.file && !opts.url),
                                     console_errors: consoleErrors } : {}),
             observations, checkpoints, screenshot, opening, opening_state: startState,
             selector: opts.selector || null, control_visible: await visibleControl(),
             interaction_ok: null, dom_changed: state.body_markup !== beforeBody,
             input_effectiveness: "not_proven", progress_observed: null,
             goal_reached: null, trajectory: tout, contract_present: state.has_playable_contract,
             final, note: "One replay keeps opening plus at most eight capture:true or --at frames. " +
                          "Input dispatch and DOM change do not prove progress or goal." };
  }
  if (cmd === "anim") {
    const workBase = process.env.ADCREATIVEBUDDY_SKILL_WORK_DIR || path.resolve("work");
    const dir = path.resolve(String(opts.out_dir || path.join(workBase, "playable-to-playable", "frames")));
    fs.mkdirSync(dir, { recursive: true });
    const frames = numberOption(opts.frames, 4, 2, 12);
    if (!Number.isInteger(frames)) throw new Error("invalid_numeric_option");
    const interval = numberOption(opts.interval_ms, 300, 0, 30000), hashes = [];
    await playEvents(page, list, { observe: false });
    for (let i = 0; i < frames; i++) {
      const p = path.join(dir, "frame_%02d.png".replace("%02d", String(i).padStart(2, "0")));
      guardOutput(p, [...browserInputs(opts), opts.report_out]);
      await page.screenshot({ path: p });
      hashes.push(sha(fs.readFileSync(p)));
      await page.waitForTimeout(interval);
    }
    return { frames, dynamic_observed: new Set(hashes).size > 1, frame_hashes: hashes,
             note: "identical frames are not proof of broken animation; sampling may miss it" };
  }
  if (cmd === "cta") {
    const expect = opts.expect ? String(opts.expect) : null;
    const classify = (calls, navs) => {
      const matches = (target) => target && (!expect || exactURL(target, expect));
      if (calls.some((c) => c.navigation === "not_same_page")) return "failed";
      if (navs.some(matches) || calls.some((c) => c.navigation === "same_page" && matches(c.target)))
        return "same_page";
      if (calls.some((c) => SDK_EXITS.has(c.method) && (c.target == null || matches(c.target))))
        return "host_controlled";
      return "not_observed";
    };
    let ctaCount = await page.evaluate(() => window.__p2pCTA.length),
      navCount = navigations.length, nativeCount = nativeOpens.length;
    const observations = await playEvents(page, list, { onObservation: async (o) => {
      const jsCalls = await page.evaluate((n) => window.__p2pCTA.slice(n), ctaCount);
      ctaCount += jsCalls.length;
      const observed = [...jsCalls, ...nativeOpens.slice(nativeCount)];
      const navs = navigations.slice(navCount);
      o.cta_targets = [...navs, ...observed.map((c) => c.target)].filter(Boolean);
      o.cta_target_matched = expect ? o.cta_targets.some((u) => exactURL(u, expect)) : null;
      o.cta_navigation = classify(observed, navs);
      navCount = navigations.length;
      nativeCount = nativeOpens.length;
    } });
    const calls = [...await page.evaluate(() => window.__p2pCTA || []), ...nativeOpens];
    const inputs = container ? await page.evaluate(() => window.__p2pInputs || []) : [];
    const candidates = [...navigations, ...calls.map((c) => c.target)];
    const matched = expect ? candidates.some((u) => exactURL(u, expect)) : null;
    let screenshot = null;
    if (opts.out || opts.report_out) {
      const shot = path.resolve(String(opts.out || `${opts.report_out}.png`));
      guardOutput(shot, [...browserInputs(opts), opts.report_out]);
      fs.mkdirSync(path.dirname(shot), { recursive: true });
      screenshot = { path: shot, sha256: sha(await page.screenshot({ path: shot })) };
    }
    const extra = container ? { container, cta_on_first_input: firstInputCTA(calls, inputs),
                                cta_on_first_input_note: "recorded only; first-tap store rules are out of scope for this derivation (delivery-channel / ad-platform policy, not another skill)" } : {};
    const mode = calls.some((c) => c.navigation === "not_same_page") ? "failed"
      : observations.some((o) => o.cta_navigation === "same_page") ? "same_page"
      : observations.some((o) => o.cta_navigation === "host_controlled") ? "host_controlled" : "not_observed";
    const ok = mode !== "failed" && !(opts.profile === "delivery" && mode === "not_observed");
    return { ok, cta_navigation: mode, method_called: calls.length > 0, method_calls: calls,
             observations, inputs_dispatched: list.filter((e) => e.type !== "wait").length,
             browser_navigation_request: navigations.length > 0,
             browser_navigation_completed: false, target_matched: matched, expected_target: expect, screenshot,
             real_host: "not_tested", navigations, resource_requests: resourceRequests,
             console_errors: consoleErrors, ...extra,
             note: "browser exit attempts only; SDK navigation is host-controlled, and URL-less SDK stubs cannot verify a store URL" };
  }
  if (cmd === "audio") {
    const opening = await page.evaluate(() => window.__p2pAudioSnapshot());
    const observations = await playEvents(page, list, { audio: true, observe: false });
    const observed = await page.evaluate(() => ({
      audio_events: window.__p2pAudio || [],
      media_elements: Array.from(document.querySelectorAll("audio,video")).map((e) => ({
        muted: e.muted, paused: e.paused, current_time: e.currentTime, ready_state: e.readyState,
      })),
    }));
    const activity = observations.some((row) => row.audio_activity_observed);
    const muteProbe = await page.evaluate(() => window.__p2pMuteProbe || null);
    const muteObserved = observations.some((row) => row.input_type === "mute")
      ? observations.some((row) => row.mute_effect_observed) : null;
    const first = observations.findIndex((o) => ["tap","click","hold","drag","key","mute"].includes(o.input_type));
    const heardBefore = opening.paths.length > 0
      || opening.media.some((m) => !m.muted && m.volume > 0 && !m.paused && m.time > 0)
      || opening.events.some((e) => (e.kind === "source_start" && e.output_connected)
        || (e.kind === "native_media_play" && e.outcome === "resolved" && !e.muted))
      || observations.slice(0, first < 0 ? undefined : first).some((o) => o.audio_activity_observed);
    // On layout changes, same named step and timing can use a different local
    // target. Never equate unrelated inputs solely by their types.
    const labels = list.filter((e) => e.type !== "wait").map((e) => e.state);
    const comparison = labels.length && labels.every((e) => typeof e === "string" && e.trim()) &&
      new Set(labels).size === labels.length
      ? sha(JSON.stringify(list.map((e) => [
          e.type, e.state ?? null,
          e.type === "wait" ? numberOption(e.ms, 200, 0, 30000) :
          e.type === "hold" ? numberOption(e.ms ?? e.duration_ms, 400, 16, 10000) :
          e.type === "drag" ? numberOption(e.ms ?? e.duration_ms, 0, 0, 10000) : null,
          e.type === "key" ? String(e.key || "Enter") : null,
        ])))
      : null;
    return { ...observed, audio_activity_observed: activity,
             sound_before_input_observed: heardBefore,
             first_input_index: first, event_sha256: sha(JSON.stringify(list)),
             comparison_sha256: comparison,
             audio_surface: { width, height, dpr: DEVICE_SCALE, container },
             mute_gate_observed: muteObserved, observations,
             mute_probe: muteProbe, js_mute_gate: muteProbe?.flag_changed_to_muted ? "window_flag" : "not_observed",
             note: "Activity is an output-connected path or native media, not audibility. Mute must affect " +
                   "that active output; a flag or an unrelated gain is not evidence." };
  }
  throw new Error("unknown_subcommand");
}

const cmd = argv[0];
const { opts } = parse(argv.slice(1));
for (const [alias, canonical] of Object.entries(FLAG_ALIASES)) {
  if (opts[alias] === undefined) continue;
  if (opts[canonical] !== undefined && opts[canonical] !== opts[alias]) {
    emit({ ok: false, error: "conflicting_flag_alias",
           detail: `--${alias} and --${canonical.replaceAll("_", "-")} disagree` }, 2);
    process.exit(2);
  }
  if (opts[canonical] === undefined) opts[canonical] = opts[alias];
  delete opts[alias];
}
const unknownFlags = Object.keys(opts).filter((k) => !KNOWN_FLAGS.has(k));
if (unknownFlags.length) {
  fs.writeSync(2, "@@WARN ignored_unknown_flags=" + JSON.stringify(unknownFlags) +
    " (supported: " + Array.from(KNOWN_FLAGS).sort().join(",") + ")\n");
}
if (!cmd || cmd === "--help" || cmd === "-h") {
  emit({ ok: true, usage: USAGE, common_flags: COMMON_FLAGS });
} else if (!Object.prototype.hasOwnProperty.call(USAGE, cmd)) {
  emit({ ok: false, error: "unknown_subcommand", available: Object.keys(USAGE) }, 2);
} else if (argv.includes("--help") || argv.includes("-h")) {
  emit({ ok: true, usage: { [cmd]: USAGE[cmd] }, common_flags: COMMON_FLAGS });
} else {
  // Internal cap is 150s so the toolkit.py 180s guard can still terminate the
  // process group if Playwright ignores a graceful close.
  let failureCode = 0;
  try {
    if (opts.profile && !(opts.profile === "baseline" && cmd === "qa")
        && !(opts.profile === "iterate" && ["screenshot", "replay", "story"].includes(cmd))
        && !(opts.profile === "delivery" && ["qa", "story", "replay", "cta", "audio", "screenshot", "anim"].includes(cmd)))
      throw new Error("invalid_browser_profile");
    if (opts.profile === "delivery") {
      deliveryBinding = JSON.parse(process.env.P2P_BROWSER_DELIVERY_BINDING || "null");
      if (!deliveryBinding || !opts.file || sha(fs.readFileSync(String(opts.file))) !== deliveryBinding.artifact_sha256)
        throw new Error("delivery_requires_toolkit_preflight");
    }
    const timeoutMs = numberOption(opts.timeout, 90000, 10000, 150000);
    activeTimeoutMs = timeoutMs;
    if (opts.report_out) {
      if (typeof opts.report_out !== "string") throw new Error("invalid_report_out");
      guardOutput(opts.report_out, [...browserInputs(opts), opts.out, opts.trajectory_out]);
      if (cmd !== "qa") writeReport(opts.report_out, { ok: false, command: `browser.${cmd}`, status: "not_performed" });
    }
    const op = run(cmd, opts, ctx);
    op.catch(() => {}); // a late rejection after Promise.race must not be unhandled
    const result = await Promise.race([
      op,
      new Promise((_, reject) => { activeTimer = setTimeout(() => reject(new Error("hard_timeout")), timeoutMs); }),
    ]);
    const artifactSha256 = opts.file && fs.existsSync(String(opts.file))
      ? sha(fs.readFileSync(String(opts.file))) : null;
    if (deliveryBinding && artifactSha256 !== deliveryBinding.artifact_sha256)
      throw new Error("delivery_artifact_changed");
    if (result && result.ok === false) failureCode = 2;
    const resultRow = { ok: true, command: "browser." + cmd, artifact_sha256: artifactSha256,
           ...(opts.profile ? { profile: opts.profile } : {}),
           ...(deliveryBinding ? { bound_to: deliveryBinding } : {}), ...result };
    if (opts.report_out && cmd !== "qa") {
      resultRow.report_out = path.resolve(opts.report_out);
      writeReport(opts.report_out, resultRow);
    }
    emit(resultRow, failureCode);
  } catch (e) {
    const name = String(e && e.message || e);
    const isDep = name.includes("dependency_missing");
    const isTimeout = name.includes("hard_timeout");
    // Known, machine-readable failures are thrown as bare snake_case names;
    // keep them as the `error` code instead of collapsing everything into
    // browser_failed (the specific string then only survives in `detail`).
    const structured = /^[a-z][a-z0-9_]*$/.test(name);
    const errorCode = isDep ? "dependency_missing"
        : isTimeout ? "hard_timeout"
        : (structured ? name : "browser_failed");
    failureCode = 2;
    emit({ ok: false,
           error: errorCode,
           detail: String(e && e.detail || (e && e.stack ? String(e.stack).slice(0, 600) : name)),
           note: isDep ? "Node/Playwright are an optional layer; Python commands remain usable" : undefined }, 2);
  } finally {
    if (activeTimer) clearTimeout(activeTimer);
    // Playwright close() can hang; never let cleanup make the timeout honest
    // on paper only. Do not exit until this bounded cleanup completes.
    await closeBrowserBounded();
    if (failureCode) process.exit(failureCode);
  }
}

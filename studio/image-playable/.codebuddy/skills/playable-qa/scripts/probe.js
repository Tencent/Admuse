(cfg => {
  const slots = [];
  const inputTypes = new Set(["click", "touchend", "touchstart", "pointerup", "pointerdown"]);
  const report = (kind, api, value, simulated = false, details = {}) => {
    try {
      const event = window.event;
      window.__playableQaEmit({
        kind, api, value: typeof value === "string" ? value.slice(0, 2048) : null,
        simulated, trusted_input: !!(event?.isTrusted && inputTypes.has(event.type)), ...details
      }).catch(() => {});
    } catch {}
  };
  const hook = (obj, key, api, {stub = false, observeOnly = false} = {}) => {
    if (!obj || (!stub && typeof obj[key] !== "function")) return;
    if (slots.some(s => s.obj === obj && s.key === key && obj[key] === s.wrapper)) return;
    const original = obj[key];
    const simulated = stub && typeof original !== "function";
    const wrapper = function (...args) {
      report("cta", api, args[0], simulated);
      if (observeOnly) return Reflect.apply(original, this, args);
      if (api !== "window.open") return undefined;
      // Some end cards open about:blank and then assign the store URL. Keep that
      // assignment observable without letting a real popup leave the page.
      const location = {};
      Object.defineProperty(location, "href", {
        set(value) { report("cta", "window.open", String(value ?? "")); },
        get() { return "about:blank"; }
      });
      return {closed: false, close() {}, focus() {}, opener: null, location};
    };
    try {
      obj[key] = wrapper;
      if (obj[key] === wrapper) {
        const previous = slots.findIndex(s => s.api === api);
        const entry = {obj, key, api, wrapper};
        if (previous < 0) slots.push(entry);
        else slots[previous] = entry;
      }
    } catch {}
  };
  const scan = () => {
    hook(window, "open", "window.open");
    for (const [obj, method] of Object.entries({
      mraid: "open", FbPlayableAd: "onCTAClick", ExitApi: "exit",
      ScPlayableAd: "onCTAClick", playableSDK: "openAppStore"
    })) {
      let host = window[obj];
      if (!host && cfg === obj) {
        host = {};
        window[obj] = host;
        if (obj === "mraid") Object.assign(host, {
          getState: () => "default", isViewable: () => true,
          addEventListener: () => {}, removeEventListener: () => {},
          getVersion: () => "2.0"
        });
      }
      hook(host, method, `${obj}.${method}`, {stub: cfg === obj});
    }
    // Not necessarily a host API: if supplied by the app, let its implementation
    // run and observe the actual nested browser/SDK effect separately.
    hook(window, "openAppStore", "openAppStore", {
      stub: cfg === "openAppStore",
      observeOnly: typeof window.openAppStore === "function"
    });
    const session = window.PA && window.PA.session;
    if (session && typeof session.trigger === "function" && !session.trigger.__playableQa) {
      const original = session.trigger.bind(session);
      const wrapped = function (reason) {
        report("end_rule", "session.trigger", String(reason ?? ""));
        return original(reason);
      };
      wrapped.__playableQa = true;
      session.trigger = wrapped;
    }
    return [...new Set(slots.filter(s => s.obj[s.key] === s.wrapper).map(s => s.api))];
  };
  Object.defineProperty(window, "__playableQaScan", {value: scan});
  scan();
  const sources = [];
  const limit = 6;
  const taps = new WeakMap();
  const connect = window.AudioNode?.prototype.connect;
  const disconnect = window.AudioNode?.prototype.disconnect;
  const NativeContext = window.AudioContext || window.webkitAudioContext;
  const recordStream = (stream) => {
    if (sources.length >= limit || !stream.getAudioTracks().length || typeof MediaRecorder !== "function") return;
    try {
      const recorder = new MediaRecorder(stream, {audioBitsPerSecond: 128000});
      const row = {recorder, chunks: [], epoch_ms: performance.timeOrigin + performance.now()};
      recorder.ondataavailable = ev => { if (ev.data?.size) row.chunks.push(ev.data); };
      recorder.start(200);
      sources.push(row);
    } catch {}
  };
  const tapContext = (ctx) => {
    if (!taps.has(ctx)) {
      const output = ctx.createMediaStreamDestination();
      taps.set(ctx, output);
      const arm = () => {
        if (ctx.state !== "running") return;
        ctx.removeEventListener("statechange", arm);
        recordStream(output.stream);
      };
      if (ctx.state === "running") arm();
      else ctx.addEventListener("statechange", arm);
    }
    return taps.get(ctx);
  };
  if (connect) AudioNode.prototype.connect = function (dest, ...rest) {
    const result = Reflect.apply(connect, this, [dest, ...rest]);
    try {
      if (dest && this.context && dest === this.context.destination) {
        Reflect.apply(connect, this, [tapContext(this.context), ...rest]);
      }
    } catch {}
    return result;
  };
  if (disconnect) AudioNode.prototype.disconnect = function (...args) {
    const result = Reflect.apply(disconnect, this, args);
    const tap = taps.get(this.context);
    if (tap && args[0] === this.context.destination) {
      try { Reflect.apply(disconnect, this, [tap, ...args.slice(1)]); } catch {}
    }
    return result;
  };
  const routedMedia = new WeakSet();
  for (const key of ["AudioContext", "webkitAudioContext"]) {
    if (typeof window[key] === "function") {
      window[key] = new Proxy(window[key], {
        construct(target, args, newTarget) {
          report("audio_attempt", key);
          return Reflect.construct(target, args, newTarget);
        }
      });
    }
  }
  const createElementSource = window.AudioContext?.prototype.createMediaElementSource;
  if (createElementSource) window.AudioContext.prototype.createMediaElementSource = function (element) {
    const result = Reflect.apply(createElementSource, this, [element]);
    routedMedia.add(element);
    mediaInputs.get(element)?.sync();
    return result;
  };
  const mediaInputs = new WeakMap();
  let mediaContext, mediaDest;
  const playing = (el) => {
    if (!(el instanceof HTMLMediaElement) || typeof el.captureStream !== "function" || routedMedia.has(el)) return;
    try {
      if (!mediaContext) {
        mediaContext = new NativeContext();
        mediaDest = mediaContext.createMediaStreamDestination();
        const clock = mediaContext.createConstantSource();
        clock.offset.value = 0;
        clock.connect(mediaDest);
        clock.start();
        const arm = () => {
          if (mediaContext.state !== "running") return;
          mediaContext.removeEventListener("statechange", arm);
          recordStream(mediaDest.stream);
        };
        if (mediaContext.state === "running") arm();
        else mediaContext.addEventListener("statechange", arm);
      }
      if (mediaContext.state === "suspended") mediaContext.resume().catch(() => {});
      const current = mediaInputs.get(el);
      if (current && !current.stale()) {
        current.sync();
        return;
      }
      current?.detach();
      const stream = el.captureStream();
      const gain = mediaContext.createGain();
      gain.connect(mediaDest);
      const nodes = new Map();
      let hadTrack = false;
      let disposed = false;
      let ended = false;
      const sync = () => { gain.gain.value = el.muted || el.paused || el.ended || routedMedia.has(el) ? 0 : el.volume; };
      const invalidate = () => { ended = true; sync(); };
      const add = track => {
        if (disposed || track.kind !== "audio" || track.readyState !== "live" || nodes.has(track)) return;
        const node = mediaContext.createMediaStreamSource(new MediaStream([track]));
        node.connect(gain);
        nodes.set(track, node);
        hadTrack = true;
      };
      stream.addEventListener("addtrack", e => { try { add(e.track); } catch {} });
      stream.addEventListener("removetrack", e => {
        nodes.get(e.track)?.disconnect();
        nodes.delete(e.track);
      });
      stream.getAudioTracks().forEach(add);
      const events = ["volumechange", "pause", "ended", "playing", "emptied"];
      for (const event of events) el.addEventListener(event, sync);
      for (const event of ["ended", "emptied"]) el.addEventListener(event, invalidate);
      mediaInputs.set(el, {
        sync,
        stale: () => ended || hadTrack && ![...nodes.keys()].some(t => t.readyState === "live"),
        detach: () => {
          disposed = true;
          gain.disconnect();
          for (const node of nodes.values()) node.disconnect();
          nodes.clear();
          for (const event of events) el.removeEventListener(event, sync);
          for (const event of ["ended", "emptied"]) el.removeEventListener(event, invalidate);
        }
      });
      sync();
    } catch {}
  };
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    report("audio_attempt", "HTMLMediaElement.play");
    const promise = Reflect.apply(play, this, args);
    playing(this);
    return promise;
  };
  document.addEventListener("playing", e => playing(e.target), true);
  const bytesToB64 = (bytes) => {
    let binary = "";
    for (let i = 0; i < bytes.length; i += 0x4000) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 0x4000));
    }
    return btoa(binary);
  };
  Object.defineProperty(window, "__playableQaAudioFlush", {
    value: () => Promise.all(sources.map(({recorder, chunks, epoch_ms}) => new Promise((resolve) => {
      const finish = async () => {
        if (!chunks.length) {
          resolve(null);
          return;
        }
        const blob = new Blob(chunks, {type: recorder.mimeType || "audio/webm"});
        resolve({epoch_ms, b64: bytesToB64(new Uint8Array(await blob.arrayBuffer()))});
      };
      if (recorder && recorder.state === "recording") {
        recorder.addEventListener("stop", () => { finish().catch(() => resolve(null)); }, {once: true});
        try { recorder.stop(); } catch { resolve(null); }
      } else {
        finish().catch(() => resolve(null));
      }
    })))
  });
  let anchorToken = 0;
  window.addEventListener("click", ev => {
    const anchor = ev.composedPath().find(node => node instanceof HTMLAnchorElement && node.href);
    if (anchor && ev.isTrusted) {
      const href = anchor.href;
      const target = (anchor.getAttribute("target") || document.querySelector("base[target]")?.target || "_self").toLowerCase();
      const token = ++anchorToken;
      report("anchor_intent", "anchor.click", href, false, {anchor_token: token});
      setTimeout(() => {
        if (!ev.defaultPrevented && !anchor.hasAttribute("download") && anchor.href === href) {
          report("anchor_default", "anchor.click", href, false, {anchor_token: token, anchor_target: target});
        }
      }, 0);
    }
  }, true);
  if (cfg === "postMessage") {
    const post = window.postMessage;
    window.postMessage = function (data, ...rest) {
      if (this === window && data === "download") {
        report("host_message", "postMessage(download)", null, true);
        return;
      }
      return Reflect.apply(post, this, [data, ...rest]);
    };
  }
})

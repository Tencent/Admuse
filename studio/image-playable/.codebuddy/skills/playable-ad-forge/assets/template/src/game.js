/* Playable skeleton: one verb (tap the rising pieces), a payoff, a win or an honest near-fail, end card.
 * Replace the game section with your genre; keep the structure:
 *   config -> reset -> input -> update (wait / play / result) -> draw -> qa() -> boot.
 * The sample marks a bubble to tap and never makes a move for the player.
 * Valid taps, misses and the active time cap use PA.session. Untouched idle only shows the end.
 * Runs on runtime/runtime.js (window.PA).
 */
(function () {
  "use strict";
  const D = PA.draw;
  const INK = "#13244d";
  const GOAL = GAME_CFG.maxSuccesses ?? 3;
  const ROUND_S = GAME_CFG.playLimit ?? 30;
  const SPAWN_S = 0.7;
  const CONFETTI = [
    "#ff4f6d",
    "#ffd23a",
    "#3fd1ff",
    "#7cff6b",
    "#ffffff",
    "#b06bff",
  ];

  let G;
  const fx = PA.makeFx(),
    ufx = PA.makeFx();

  function reset() {
    G = {
      started: false,
      t: 0,
      phase: "wait",
      score: 0,
      pieces: [],
      spawnT: 0,
      target: null,
      idleT: 0,
      hookA: 0,
      hookS: 0,
      hudA: 0,
      banner: null,
      result: null,
      reason: null,
    };
    fx.parts.length = fx.texts.length = 0;
    ufx.parts.length = ufx.texts.length = 0;
    for (let i = 0; i < 5; i++) spawn(470 + i * 160);
    // the hook pops in (visible motion in the first second) and stays until the first touch
    PA.tween(G, { hookA: 1, hookS: 1 }, 0.45, {
      ease: "outBack",
      delay: 0.1,
      real: true,
    });
    PA.session.reset(function (why) {
      finish(why);
    });
  }
  function start() {
    // the first touch starts the gameplay clock; before it nothing advances
    G.started = true;
    G.phase = "play";
    PA.session.start();
    PA.tween(G, { hookA: 0 }, 0.3, { real: true });
    PA.tween(G, { hudA: 1 }, 0.3, { real: true });
    PA.emit("play");
  }

  // ---------- game ----------
  function spawn(y) {
    const v = PA.view;
    G.pieces.push({
      x: 110 + Math.random() * (v.w - 220),
      y: y || v.h + 80,
      vy: 170 + Math.random() * 70,
      ph: Math.random() * 6,
      r: 66,
      kind: Math.random() < 0.2 ? "star" : "piece",
    });
  }
  function pop(p) {
    G.pieces.splice(G.pieces.indexOf(p), 1);
    G.score++;
    fx.burst(p.x, p.y, {
      n: 16,
      colors: CONFETTI,
      speed: 420,
      life: 0.6,
      size: 14,
    });
    ufx.text(p.x, p.y - 40, "+1", { size: 44, color: "#ffd23a" });
    PA.audio.play("pop", 0.7, 0.9 + Math.random() * 0.25); // the runtime caps repeats at ~3 a second
    PA.emit("pop", { score: G.score });
    PA.session.success();
  }
  function resultText(why) {
    // honest result text, read from the real state
    const left = GOAL - G.score;
    if (left <= 0)
      return { text: PA.t("winTitle"), sub: PA.t("winSub", { score: G.score }) };
    const head =
      why === "idle" || why === "time"
        ? PA.t("timeoutTitle")
        : why === "fails"
          ? PA.t("failsTitle")
          : left <= 10
            ? PA.t("closeTitle")
            : PA.t("tryTitle");
    return {
      text: head,
      sub: PA.t("leftSub", { left: left }),
      color: "#ff8ac8",
    };
  }
  function finish(why) {
    if (G.phase === "result" || G.phase === "end") return;
    G.phase = "result";
    G.result = G.score >= GOAL ? "win" : "close";
    G.reason = why;
    G.banner = Object.assign(resultText(why), { t: 0 });
    PA.audio.duck(0.15, 2.5);
    PA.audio.play(G.result === "win" ? "win" : "fail", 1);
    PA.emit("result", {
      result: G.result,
      score: G.score,
      goal: GOAL,
      why: why,
    });
    PA.after(0.6, endCard, true);
  }
  function endCard() {
    G.phase = "end";
    PA.emit("endcard", { result: G.result });
  }
  function hitPiece(x, y) {
    let best = null,
      bd = 1e9;
    for (const p of G.pieces) {
      const d = Math.hypot(p.x - x, p.y - y);
      if (d < p.r + 24 && d < bd) {
        bd = d;
        best = p;
      }
    }
    return best;
  }
  // The target marker follows a real tap region.
  function nextTarget() {
    let best = null;
    for (const p of G.pieces)
      if (p.y > 300 && p.y < PA.view.h - 160 && (!best || p.y < best.y))
        best = p;
    return best;
  }

  // ---------- update ----------
  function update(dt) {
    fx.update(dt);
    ufx.update(dt);
    if (G.banner) G.banner.t += dt;
    for (const p of G.pieces) p.ph += dt * 3; // idle life runs even while waiting
    if (G.phase === "end" || G.phase === "result") return;
    G.target = nextTarget();
    if (!G.started && PA.idle().timeout) {
      endCard();
      return;
    }
    if (!G.started) return; // the gameplay clock is held until the first touch
    G.t += dt;
    G.spawnT -= dt;
    if (G.spawnT <= 0) {
      spawn();
      G.spawnT = SPAWN_S;
    }
    for (let i = G.pieces.length - 1; i >= 0; i--) {
      const p = G.pieces[i];
      p.y -= p.vy * dt;
      if (p.y < 140) G.pieces.splice(i, 1);
    }
  }

  // ---------- input (one verb, acted on at pointerdown so quick taps are never lost) ----------
  function onDown(x, y) {
    if (G.phase === "end" || G.phase === "result") return;
    const p = hitPiece(x, y);
    if (p) {
      if (!G.started) start();
      pop(p);
    } else if (G.started) {
      // a miss counts as one fail attempt; 3 fails auto-redirect and show the end card
      PA.shake(6, 0.15);
      PA.audio.play("fail", 0.5, 1.3);
      PA.session.fail();
    }
  }

  // ---------- draw ----------
  function drawBg(c) {
    const v = PA.view,
      bg = PA.img.bg,
      sh = PA.shakeOffset();
    const s = Math.max(v.w / bg.width, v.h / bg.height);
    c.drawImage(
      bg,
      (v.w - bg.width * s) / 2 + sh.x,
      (v.h - bg.height * s) / 2 + sh.y,
      bg.width * s,
      bg.height * s,
    );
  }
  function drawPieces(c) {
    const waitGlow = !G.started;
    for (const p of G.pieces) {
      const im = PA.img[p.kind],
        isT = p === G.target;
      // waiting: every piece bobs, and the target glows and bounces
      const bob = waitGlow ? Math.sin(p.ph * 1.4) * 10 : 0,
        k = isT && waitGlow ? 1.08 + Math.sin(PA.realTime * 7) * 0.06 : 1;
      const d = p.r * 2 * k * (1 + Math.sin(p.ph) * 0.04);
      if (isT && waitGlow) {
        c.save();
        c.globalAlpha = 0.45 + Math.sin(PA.realTime * 7) * 0.2;
        c.fillStyle = "#fff6a8";
        c.beginPath();
        c.arc(p.x, p.y + bob, d * 0.66, 0, 7);
        c.fill();
        c.restore();
      }
      c.drawImage(
        im,
        p.x - d / 2,
        p.y + bob - d / 2,
        d,
        (d * im.height) / im.width,
      );
    }
  }
  function drawHud(c) {
    const v = PA.view,
      top = Math.max(36, v.safe.top + 20);
    c.globalAlpha = G.hudA;
    D.rrect(c, 24, top, 300, 70, 35);
    c.fillStyle = "rgba(19,36,77,0.85)";
    c.fill();
    c.drawImage(PA.img.coin, 30, top + 4, 62, 62);
    D.text(c, G.score + " / " + GOAL, 190, top + 36, { size: 40 });
    const left = Math.max(0, Math.ceil(ROUND_S - G.t));
    D.text(c, "0:" + String(left).padStart(2, "0"), v.w / 2 + 40, top + 36, {
      size: 40,
      color: left <= 5 ? "#ff8ac8" : "#fff",
    });
    c.globalAlpha = 1;
    // Sample placement only: this bubble scene leaves room beside the HUD.
    if (PA.net.hasCTA())
      D.button(c, v.w - 196, top + 8, 172, 56, PA.t("cta"),
               () => PA.net.cta(), {isCTA: true});
  }
  function drawHook(c) {
    if (G.hookA <= 0.01) return;
    const v = PA.view;
    c.save();
    c.globalAlpha = G.hookA;
    c.translate(v.w / 2, Math.max(300, v.safe.top + 260));
    c.scale(G.hookS, G.hookS);
    const logo = PA.img.logo,
      lh = 170,
      lw = (lh * logo.width) / logo.height;
    c.drawImage(logo, -lw / 2, -200, lw, lh);
    D.rrect(c, -300, 0, 600, 96, 30);
    c.fillStyle = "#2a8cff";
    c.fill();
    c.lineWidth = 6;
    c.strokeStyle = INK;
    c.stroke();
    D.text(c, PA.t("hook", { goal: GOAL, sec: ROUND_S }), 0, 50, { size: 42 });
    c.restore();
  }
  function drawHint(c) {
    if ((G.phase !== "play" && G.phase !== "wait") || !G.target) return;
    if (G.started && !PA.idle().hint) return;
    // Sample bubble game: mark the actual tap target. Other inputs need their own cue.
    c.save();
    c.beginPath();
    c.arc(G.target.x, G.target.y, 52, 0, Math.PI * 2);
    c.strokeStyle = "#fff";
    c.lineWidth = 5;
    c.setLineDash([9, 6]);
    c.stroke();
    c.restore();
  }
  function drawBanner(c) {
    const b = G.banner;
    if (!b) return;
    const k = Math.min(1, b.t / 0.25),
      s = PA.ease.outBack(k);
    c.save();
    c.translate(PA.view.w / 2, 240);
    c.scale(s, s);
    c.translate(-PA.view.w / 2, -240);
    D.banner(c, b.text, b.sub, { y: 240, color: b.color || "#ffd23a" }); // top band, clear of the pieces
    c.restore();
  }
  function draw(c) {
    drawBg(c);
    if (G.phase === "end") {
      const { w, h } = PA.view;
      const r = G.result
        ? resultText(G.reason)
        : null;
      // Sample ending uses the bubble scene and its actual score; neither is a generic fallback.
      drawPieces(c);
      D.banner(c, r ? r.text : PA.t("idleTitle", { goal: GOAL }),
               r ? r.sub : PA.t("idleTag"), { y: h * 0.37, color: "#2a8cff" });
      if (G.result) D.text(c, `${G.score} / ${GOAL}`, w / 2, h * 0.55, { size: 52 });
      if (!PA.layout && PA.net.hasCTA())
        D.button(c, w / 2 - 210, h * 0.76, 420, 116, PA.t("cta"),
                 () => PA.net.cta(), { isCTA: true });
      return;
    }
    drawPieces(c);
    fx.draw(c);
    drawHud(c);
    drawHook(c);
    drawHint(c);
    ufx.draw(c);
    drawBanner(c);
  }

  const game = {
    init: reset,
    update: update,
    draw: draw,
    onDown: onDown,
    // Keep the sample portrait playfield intact and put download inside its unused HUD area.
    // A real game's own contents and target placement should determine its rectangles.
    layoutViewport({width, height, safe, aspect}) {
      const usableW = width - safe.left - safe.right, h = height - safe.top - safe.bottom;
      const w = Math.min(usableW, h * aspect);
      return {game: {x: safe.left + (usableW - w) / 2, y: safe.top, w, h}};
    },
    acceptsPointer(x, y) {
      return (G.phase === "wait" && !!hitPiece(x, y)) || G.phase === "play";
    },
    // QA snapshot: phase, scale, progress (only grows with gameplay), and every tap target in client px
    qa: function () {
      const v = PA.view;
      return {
        phase: G.phase,
        t: G.t,
        score: G.score,
        goal: GOAL,
        fails: PA.session.fails,
        result: G.result,
        lang: PA.i18n.lang,
        scale: v.s,
        progress: Math.round(G.t * 100) / 100 + G.score,
        pieces: G.pieces
          .filter(function (p) {
            return p.y > 260 && p.y < v.h - 120;
          })
          .map(function (p) {
            return PA.toClient(p.x, p.y - (G.started ? p.vy * 0.03 : 0));
          }),
        empty: PA.toClient(6, v.h * 0.45), // never near a piece or the mute button
        cta: PA.toClient(v.w / 2, v.h * 0.76 + 58),
      };
    },
  };
  PA.boot(window.GAME_CFG, game);
})();

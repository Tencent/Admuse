// Shared drawing helpers. Coordinates are in the 720 x 1280 design space.
const TAU = Math.PI * 2;
let ctx;

function gradient(y, height, ...colors) {
  const g = ctx.createLinearGradient(0, y, 0, y + height);
  colors.forEach((color, i) => g.addColorStop(i / (colors.length - 1), color));
  return g;
}

function box(x, y, w, h, radius, fill, stroke, width = 3) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, radius);
  paint(fill, stroke, width);
}

function circle(x, y, radius, fill, stroke, width = 3) {
  ctx.beginPath();
  ctx.arc(x, y, radius, 0, TAU);
  paint(fill, stroke, width);
}

function paint(fill, stroke, width) {
  if (fill) {
    ctx.fillStyle = fill;
    ctx.fill();
  }
  if (stroke) {
    ctx.lineWidth = width;
    ctx.strokeStyle = stroke;
    ctx.stroke();
  }
}

function polygon(points, fill, stroke, width = 3) {
  ctx.beginPath();
  for (const [x, y] of points) ctx.lineTo(x, y);
  ctx.closePath();
  paint(fill, stroke, width);
}

function label(value, x, y, size, color, italic = false) {
  ctx.fillStyle = color;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.font = `${italic ? "italic " : ""}900 ${size}px Arial, sans-serif`;
  ctx.fillText(value, x, y, 656);
}

function mount(scene) {
  let time = 0;
  const bursts = [];
  function burst(x, y, color) {
    bursts.push({ x, y, color, start: time });
  }
  function playing(k) {
    return !k.state.won && !k.state.lost;
  }
  window.PlayableKit.installGame({
    fullTakeover: true,
    noTextOverlay: true,
    noAutoSpectacle: true,
    hideCtaProgress: true,
    audio: { play: scene.play, bed: false },
    tick(k, dt) {
      time += dt;
      // Finish refilling the board or the can after the last scoring action.
      if (!k.state.lost) scene.tick?.(k, dt, burst);
    },
    draw(k, canvas) {
      ctx = canvas;
      ctx.save();
      scene.draw(k, time);
      while (bursts.length && time - bursts[0].start > 0.65) bursts.shift();
      for (const b of bursts) {
        const t = (time - b.start) / 0.65;
        for (let i = 0; i < 28; i++) {
          const r = (90 + i % 4 * 37) * (1 - (1 - t) ** 3);
          const a = i * 2.4;
          circle(b.x + Math.cos(a) * r, b.y + Math.sin(a) * r + 65 * t * t,
            8 * (1 - t), i % 3 ? b.color : "#fff");
        }
      }
      if (playing(k)) {
        box(54, 1114, 612, 98, 49, "#09132def", "#ffffff46");
        const hint = scene.hint?.() || k.text("action_hint");
        if (ctx.canvas.getAttribute("aria-label") !== hint) ctx.canvas.setAttribute("aria-label", hint);
        label(hint, 360, 1165, 33, "#fff");
        for (let i = 0; i < k.state.target; i++) {
          box(360 + (i - k.state.target / 2) * 74, 1062, 64, 12, 6,
            i < k.state.score ? "#dbff4d" : "#11152c85", "#ffffffb0", 2);
        }
      }
      ctx.restore();
    },
    onDown(k, p) {
      if (playing(k)) scene.down(k, p, burst);
      else {
        const b = k._ctaRect;
        if (b && p.x >= b.x && p.x <= b.x + b.w && p.y >= b.y && p.y <= b.y + b.h) {
          window.location.reload();
        }
      }
    },
    onMove(k, p) { if (playing(k)) scene.move?.(k, p); },
    onUp(k, p) { if (playing(k)) scene.up?.(k, p); },
    moves(k) { return playing(k) ? scene.moves(k) : []; },
    apply(k, move) {
      if (!playing(k)) return false;
      scene.down(k, move, burst);
      if (move.end) scene.up(k, move.end);
      return true;
    },
  });
}

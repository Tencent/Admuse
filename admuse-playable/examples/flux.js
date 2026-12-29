// Change the lighting without changing any hit targets or shot physics.
const night = ["#100b3e", "#5829bb", "#ff66ae", "#48ffed", "#07527e", "#081334"];
const sunset = ["#512166", "#ec5150", "#ffbe42", "#fff289", "#a33754", "#301335"];
let aim, flight, result, feedback = 0;
const goalY = 390;
const shotRange = 870 - goalY;

function offset(p) {
  return (360 - p.x) * shotRange / Math.max(45, p.y - 870);
}

function keeper(x, lean, t) {
  ctx.save();
  ctx.translate(x, 405 + Math.sin(t * 6) * 3);
  ctx.rotate(lean);
  const navy = "#10143c", gold = "#ffbb19";
  for (const s of [-1, 1]) {
    box(s * 14 - 9, 0, 18, 34, 7, navy);
    box(s * 18 - 13, 22, 26, 13, 6, "#dfffff");
    box(s * 34 - 18, -26, 36, 16, 7, gold, navy);
    circle(s * 53, -20, 14, "#fff", navy);
  }
  box(-27, -41, 54, 54, 14, gold, navy, 5);
  polygon([[-14, -22], [14, -22], [0, -5]], navy);
  box(-35, -86, 70, 52, 21, "#fff", navy, 5);
  box(-30, -76, 60, 33, 15, navy);
  for (const s of [-1, 1]) box(s * 12 - 4, -68, 8, 16, 4, "#49fff8");
  ctx.restore();
}

function drawBall(x, y, r, spin) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(spin);
  circle(0, 0, r, gradient(-r, 2 * r, "#fff", "#dfffff", "#729dc9"), "#14113a", 4);
  for (let i = 0; i < 5; i++) {
    ctx.rotate(TAU / 5);
    polygon([[0, 0], [-0.35 * r, -0.22 * r], [0.1 * r, -0.4 * r]], "#13173c");
    polygon([[-0.36 * r, -0.9 * r], [0, -0.6 * r], [0.36 * r, -0.9 * r], [0, -r]], "#13173c");
  }
  ctx.restore();
}

mount({
  play: "flick",
  moves: k => flight ? [] : [{ type: "drag", x: 360, y: 870,
    end: { x: k.state.score ? 396 : 324, y: 1014 } }],
  hint: () => aim ? "Release to shoot" : feedback > 0 ? result : "",
  down(k, p) {
    if (!flight && Math.hypot(p.x - 360, p.y - 870) < 105) aim = p;
  },
  move(k, p) { if (aim) aim = p; },
  up(k, p) {
    if (aim && p.y > 915) {
      flight = { t: 0, dx: offset(p) };
      feedback = 0;
    }
    aim = null;
  },
  tick(k, dt, burst) {
    feedback -= dt;
    if (!flight) return;
    flight.t += dt * 1.55;
    if (flight.t >= 1) {
      feedback = 1.1;
      const distance = Math.abs(flight.dx);
      if (distance >= 165) result = "Wide! Aim inside the posts";
      else if (distance <= 72) result = "Saved! Try a corner";
      else {
        result = "GOAL!";
        burst(360 + flight.dx, goalY, "#faff45");
        k._score();
      }
      flight = null;
    }
  },
  draw(k, t) {
    const [sky, glow, sun, ink, turf, dark] = k.level.style.sunset ? sunset : night;
    ctx.fillStyle = gradient(0, 500, sky, glow, sun);
    ctx.fillRect(0, 0, 720, 500);
    circle(360, 311, 159, gradient(152, 300, "#fff7bf", sun));
    for (let i = 0; i < 18; i++) {
      const h = 64 + (i * 67) % 144;
      box(i * 44, 435 - h, 42, h, 3, sky);
      for (let j = 0; j < 5; j++) box(i * 44 + 7, 445 - h + j * 15, 18, 4, 1, glow);
    }
    ctx.fillStyle = gradient(435, 845, turf, dark);
    ctx.fillRect(0, 435, 720, 845);
    for (let i = 0; i < 10; i++) {
      const y = 435 + 8 * i * i;
      ctx.fillStyle = "#ffffff0c";
      ctx.fillRect(0, y, 720, 6 + i * 6);
    }
    polygon([[172, 435], [548, 435], [810, 1170], [-90, 1170]], null, "#ffffff80", 6);
    circle(360, 862, 154, null, "#ffffff65", 6);
    box(0, 859, 720, 6, 0, "#ffffff65");
    ctx.shadowColor = ink;
    ctx.shadowBlur = 23;
    box(158, 295, 404, 146, 10, "#080725cf", ink, 10);
    ctx.shadowBlur = 0;
    for (let i = 1; i < 15; i++) box(158 + 27 * i, 302, 2, 131, 0, "#ffffff33");
    for (let i = 1; i < 5; i++) box(163, 295 + 29 * i, 390, 2, 0, "#ffffff33");
    for (const x of [240, 480]) {
      circle(x, goalY, 28 + 4 * Math.sin(t * 5), "#deff4c24", "#deff4c", 4);
      circle(x, goalY, 8, "#deff4c");
    }
    const dive = flight ? Math.max(-1, Math.min(1, flight.dx / 72)) * flight.t ** 2 : 0;
    keeper(360 + 20 * dive, dive * 0.48, t);
    label("FLUX CUP", 360, 105, 87, "#fff", true);
    box(255, 166, 210, 65, 30, sky);
    label(`${k.state.score}   :   0`, 360, 201, 44, ink);
    if (feedback > 0) {
      label(result.split("!")[0].toUpperCase() + "!", 360, 554, 72, "#e6ff4e", true);
    }
    if (flight) {
      const p = flight.t;
      for (let i = 9; i >= 1; i--) {
        const u = Math.max(0, p - i * 0.02);
        circle(360 + flight.dx * u, 870 - shotRange * u, 42 - i * 4, ink + "55");
      }
      drawBall(360 + flight.dx * p, 870 - shotRange * p, 70 - p * 38, p * 8);
    } else {
      const dx = aim ? offset(aim) : k.state.score ? -120 : 120;
      for (let i = 0; i < 10; i++) {
        const p = (i + t * 4 % 1) / 10;
        if (feedback <= 0 || aim) circle(360 + dx * p, 870 - shotRange * p, 10 - 5 * p, ink);
      }
      circle(360, 870, 84 + 7 * Math.sin(t * 5), null, ink, 5);
      drawBall(360, 870, 69, t * 0.3);
      const y = 986 + 12 * Math.sin(5 * t);
      polygon([[318, y], [360, y + 19], [402, y], [360, y + 37]], ink);
    }
  },
});

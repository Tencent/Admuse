const fruit = [
  { x: 143, y: 464, color: "#ff6a13", name: "Orange" },
  { x: 561, y: 573, color: "#fa4561", name: "Grapefruit" },
  { x: 140, y: 852, color: "#98c71e", name: "Lime" },
];
const added = [];
let level = 0;

function slice(x, y, r, color, angle) {
  ctx.save();
  ctx.translate(x, y);
  ctx.rotate(angle);
  circle(0, 0, r, "#fffcce", color, 12);
  for (let i = 0; i < 9; i++) {
    ctx.rotate(TAU / 9);
    ctx.beginPath();
    ctx.moveTo(8, 3);
    ctx.arc(0, 0, r * 0.88, 0.04, TAU / 9 - 0.04);
    ctx.closePath();
    paint(color);
    circle(r * 0.67, r * 0.18, r * 0.08, "#ffffff67");
  }
  ctx.restore();
}

mount({
  play: "tap",
  moves: () => fruit.filter(f => !added.includes(f)).map(f => ({ type: "tap", x: f.x, y: f.y })),
  down(k, p, burst) {
    const f = fruit.find(a => Math.hypot(p.x - a.x, p.y - a.y) <= 86);
    if (!f || added.includes(f)) return;
    added.push(f);
    burst(f.x, f.y, f.color);
    k._score();
  },
  tick(k, dt) { level = Math.min(added.length, level + dt * 3); },
  draw(k, t) {
    ctx.fillStyle = gradient(0, 1280, "#ffdb6c", "#ffaa18", "#fa5630");
    ctx.fillRect(0, 0, 720, 1280);
    ctx.save();
    ctx.translate(360, 650);
    ctx.rotate(t * 0.045);
    for (let i = 0; i < 24; i++) {
      ctx.rotate(TAU / 24);
      polygon([[0, 0], [950, 0], [950, 114]], "#fff6ba42");
    }
    ctx.restore();
    label("SUNBURST", 360, 139, 98, "#972a18", true);
    label("SUNBURST", 360, 131, 98, "#fffce4", true);
    const f = added[added.length - 1];
    label(f ? `+ ${f.name}` : "M I X   A   C I T R U S   S O D A", 360, 229, 26, "#67220c");
    circle(360, 640, 304, "#fff1b4");
    ctx.save();
    ctx.translate(360, 646);
    ctx.rotate(-0.14);
    box(-139, -280, 278, 559, 61, "#7b33193f");
    box(-136, -293, 272, 562, 53, gradient(-292, 556, "#fffde2", "#ffdf85"), "#fff", 6);
    ctx.save();
    ctx.clip();
    for (let i = 0; i < added.length; i++) {
      const y = 268 - 186 * Math.min(i + 1, level);
      ctx.fillStyle = added[i].color;
      ctx.fillRect(-136, y, 272, 268 - i * 186 - y);
    }
    for (let i = 0; i < 39; i++) {
      circle(-124 + i * 83 % 248, 270 - (i * 51 + t * 45) % 570, 3 + i % 8, null, "#ffffffa0", 2);
    }
    box(-120, -269, 25, 530, 12, "#ffffff63");
    ctx.restore();
    for (const y of [-305, 255]) {
      box(-113, y, 226, 23, 10, gradient(y, 23, "#fff", "#9da8ac", "#fff"));
    }
    circle(0, -34, 115, "#ff5c19", "#fff9d1", 6);
    label("SUN", 0, -68, 73, "#fff", true);
    label("BURST", 0, -5, 54, "#fff", true);
    label("C I T R U S", 0, 153, 26, "#631d09");
    ctx.restore();
    for (const [i, item] of fruit.entries()) {
      if (!added.includes(item)) slice(item.x, item.y + 8 * Math.sin(t * 2 + i), 75, item.color, t * 0.26);
    }
  },
});

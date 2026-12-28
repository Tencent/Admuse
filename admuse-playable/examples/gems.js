const gems = [
  ["#ffacae", "#ff386d", "#b11565", 4],
  ["#97fbff", "#22c5ff", "#2760d1", 6],
  ["#fff8a0", "#ffbc16", "#f46426", 5],
  ["#caffb8", "#39e292", "#008687", 8],
];
const board = [
  0, 0, 2, 3, 1, 1,
  0, 2, 2, 3, 3, 1,
  2, 0, 1, 1, 3, 0,
  2, 3, 0, 1, 0, 0,
  2, 2, 3, 3, 0, 2,
  1, 1, 1, 3, 2, 2,
];
let fall = new Map();
let wrong = -1;
let shake = 0;

function cluster(start) {
  const cells = new Set([start]);
  for (const i of cells) {
    for (const j of [i - 1, i + 1, i - 6, i + 6]) {
      if (Math.abs(i % 6 - j % 6) <= 1 && board[j] === board[i]) cells.add(j);
    }
  }
  return cells;
}

function center(i) {
  return { x: 110 + 100 * (i % 6), y: 381 + 100 * Math.floor(i / 6) };
}

function gem(x, y, id) {
  const [light, main, shade, sides] = gems[id];
  const rim = Array.from({ length: sides }, (_, i) => {
    const a = i * TAU / sides - Math.PI / 2;
    return [x + 43 * Math.cos(a), y + 43 * Math.sin(a)];
  });
  polygon(rim, main, shade, 8);
  rim.forEach((point, i) => {
    polygon([point, rim[(i + 1) % sides], [x, y]], [light, main, shade, main][i % 4]);
  });
  polygon(rim.map(([u, v]) => [x + (u - x) * 0.65, y + (v - y) * 0.65]),
    gradient(y - 25, 50, light, main, shade));
  circle(x - 9, y - 14, 6, "#ffffffda");
}

mount({
  play: "match",
  moves: () => board.flatMap((_, i) => cluster(i).size >= 3 ? [{ type: "tap", ...center(i) }] : []),
  hint: () => shake > 0 ? "Find three touching gems" : "",
  down(k, p, burst) {
    const col = Math.floor((p.x - 60) / 100);
    const row = Math.floor((p.y - 331) / 100);
    if (col < 0 || col > 5 || row < 0 || row > 5) return;
    const index = row * 6 + col;
    const group = cluster(index);
    if (group.size < 3) {
      wrong = index;
      shake = 0.4;
      return;
    }
    shake = 0;
    fall.clear();
    for (const i of group) {
      const { x, y } = center(i);
      burst(x, y, gems[board[i]][1]);
    }
    for (let c = 0; c < 6; c++) {
      let dest = 30 + c;
      for (let i = dest; i >= c; i -= 6) {
        if (group.has(i)) continue;
        board[dest] = board[i];
        if (dest !== i) fall.set(dest, (dest - i) / 6 * 100);
        dest -= 6;
      }
      // A deterministic refill makes the same sequence of inputs replayable.
      for (; dest >= c; dest -= 6) {
        board[dest] = (c + Math.floor(dest / 6) + k.state.score) % gems.length;
        fall.set(dest, 150);
      }
    }
    if (!this.moves().length) board.fill(1, 0, 3);
    k._score();
  },
  tick(k, dt) {
    shake -= dt;
    for (const [i, dy] of fall) fall.set(i, Math.max(0, dy - dt * 880));
  },
  draw(k, t) {
    ctx.fillStyle = gradient(0, 1280, "#200e5f", "#7033bf", "#170836");
    ctx.fillRect(0, 0, 720, 1280);
    for (let i = 0; i < 65; i++) {
      const x = i * 233 % 720, y = (i * 47 + t * 12) % 1280;
      circle(x, y, i % 4 + 1, "#ffedff75");
    }
    label("GEM TIDE", 360, 130, 99, "#ff60b6", true);
    label("GEM TIDE", 360, 121, 99, "#fff", true);
    label("C L E A R   3   G R O U P S", 360, 228, 28, "#9dfdfe");
    box(32, 304, 656, 660, 55, "#27114e", "#b987fb", 7);
    ctx.save();
    ctx.clip();
    board.forEach((id, i) => {
      const { x, y } = center(i);
      const pulse = k.state.score === 0 && [0, 1, 6].includes(i);
      box(x - 47, y - 47, 94, 94, 19, "#110a35", pulse ? "#fff" : "#422572", 3);
      gem(x + (i === wrong && shake > 0 ? 8 * Math.sin(t * 62) : 0), y - (fall.get(i) || 0), id);
    });
    ctx.restore();
  },
});

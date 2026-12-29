// 图片版只定义工位内容和小演示。机器、动线和说明牌由 main.js 的同一个场景绘制。
// 规划只展示一张商品图，质检和排序展示同一案例的九图。
const grid = '<span class="fi-photo"></span>';
const tile = i => `<span class="fi-photo fi-tile" style="background-position:${i % 3 * 50}% ${Math.floor(i / 3) * 50}%"></span>`;
const arrow = '<svg viewBox="0 0 32 16" width="32" height="16" fill="none" stroke="currentColor" stroke-width="1.25"><path stroke-dasharray="3 3" d="M1 8h27"/><path d="m23 3 5 5-5 5"/></svg>';

export const steps = [
  {
    id: 'write', name: ['Plan 九格规划', 'Plan the grid'], icon: 'grid',
    s: ['安排每格的内容', 'Assign each tile a role'],
    p: ['Plan 根据**一张参考图**和**商品卖点**安排主图、细节特写和使用场景，为每一格写下构图和绘制要求。',
      'Plan uses **one reference image** and the **product’s selling points** to plan hero shots, details and scenes. It specifies the composition of each tile.'],
    demo: () => `<span class="fi-photo fi-reference"></span>${arrow}
      <span class="fi-plan">${Array.from({ length: 9 }, (_, i) => `<i style="--tile:${i}"></i>`).join('')}</span>`,
  },
  {
    id: 'check', name: ['Critic 逐格质检', 'Critic review'], icon: 'shield',
    s: ['对照原图检查细节', 'Check each tile'],
    p: ['Critic 对照**商品参考图**，逐格核对外形、配色和文字。如果某一格漏画了商品细节，或挡住了重要文案，就标出问题并退回这一格重做。',
      'Critic checks shape, colors and lettering against the **reference image**. It flags missing details or obscured copy and sends the affected tile back for another pass.'],
    demo: tx => `${grid}<span class="fi-compare">${tx(['整套九图', 'Full grid'])}${arrow}${tx(['第 5 格', 'Tile 5'])}</span>
      <span class="fi-scan">${tile(4)}</span>`,
  },
  {
    id: 'render', name: ['Reward 偏好排序', 'Reward ranking'], icon: 'rank',
    s: ['选出整套九图', 'Select the final set'],
    p: ['把通过质检的图片拼成几套九图。Reward 结合**商品、文案和广告位**，按预测的点击偏好给**整套广告**排序，选出推荐版本。',
      'After review, Reward ranks **complete grids** by predicted click preference for the **product, copy and placement**, then selects the top set.'],
    demo: () => `<span class="fi-rank"><i></i><i></i><i></i></span>${arrow}${grid}`,
  },
];

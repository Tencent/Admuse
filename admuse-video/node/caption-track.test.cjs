// Run with node --test caption-track.test.cjs after npm ci in this directory.
const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const {buildSync} = require('esbuild');
const React = require('react');
const {renderToStaticMarkup} = require('react-dom/server');

const {outputFiles} = buildSync({
  entryPoints: [path.resolve(__dirname, '../fx_src/src/subtitle/CaptionTrack.tsx')],
  alias: {'vk-fx': path.resolve(__dirname, '../fx_src/fxlayer/shim.tsx')},
  bundle: true, platform: 'node', external: ['react'], write: false,
});
const mod = {exports: {}};
new Function('module', 'require', 'window', outputFiles[0].text)(mod, require, {});

function render(vkStyle, line) {
  return renderToStaticMarkup(React.createElement(mod.exports.CaptionTrack, {
    vkStyle, highlight: [], lines: [{start: 0, end: 24, ...line}],
  }));
}

test('highlight spans count Unicode code points, including inside the span', () => {
  const html = render('stroke_shadow', {text: '🍋只需三秒', hl: [[3, 5]]});
  assert.match(html, />三秒<\//);
  assert.match(render('stroke_shadow', {text: '尝尝🍋茶', hl: [[2, 4]]}), />🍋茶<\//);
});

test('the burst and inline emphasis show the same word after an emoji', () => {
  const html = render('feed_burst', {text: '🍋只需三秒', hl: [[3, 5]]});
  const burst = html.indexOf('rotate(');
  assert.ok(burst > 0);
  assert.match(html.slice(0, burst), />三秒<\//);
  assert.match(html.slice(burst), />三秒<\//);
});

test('karaoke keeps both halves of an emoji in the same word', () => {
  const html = render('karaoke_glow', {text: '🍋好喝', chars: [0, 4, 8], words: [[0, 1], [1, 3]]});
  assert.match(html, />🍋<\//);
  assert.match(html, />好喝<\//);
});

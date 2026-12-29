/* ============================================================
 * admin-trace.js · 管理端会话运行追踪
 * ============================================================ */
'use strict';

const $ = (id) => document.getElementById(id);

const state = {
  sessions: [],
  selectedSid: '',
  query: '',
  sort: 'last',
  reqSeq: 0,
  tab: 'overview',
  page: 0,
  pageSize: 50,
  total: 0,
  stats: null,
  filters: { user: '', skill: '', model: '', status: '', from: '', to: '' },
  pendingTurn: 0,
};

const EVENT_ICON = {
  init: '🚀', thinking: '💭', llm_call: '🧠', tool_use: '🔧', tool_result: '↩',
  assistant_text: '💬', result: '🏁', note: '•', skill_stage: '▣',
  tool_warning: '⚠', interrupted: '⏹', user_question: '❔',
  tool_confirm_request: '✋', tool_confirm_result: '✓',
  artifact_delivered: '◈', canvas_artifact: '▦',
  subagent_start: '⑂', subagent_end: '⑂', subagent_text: '⑂',
  subagent_tool_use: '⑂', subagent_tool_result: '⑂',
};
const EVENT_TYPE = {
  init: '启动', thinking: '思考', llm_call: '模型', tool_use: '调用', tool_result: '返回',
  assistant_text: '输出', result: '结束', note: '提示', skill_stage: '阶段',
  tool_warning: '告警', interrupted: '中断', user_question: '提问',
  tool_confirm_request: '确认', tool_confirm_result: '确认',
  artifact_delivered: '产物', canvas_artifact: '画布',
  subagent_start: '子任务', subagent_end: '子任务', subagent_text: '子任务',
  subagent_tool_use: '子任务', subagent_tool_result: '子任务',
};

function esc(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function clip(v, n) {
  const s = String(v == null ? '' : v);
  return s.length > n ? s.slice(0, n) + '…' : s;
}
function fmtMs(ms) {
  const n = Number(ms || 0);
  if (!Number.isFinite(n) || n <= 0) return '0';
  if (n < 1000) return Math.round(n) + 'ms';
  if (n < 60000) return (n / 1000).toFixed(n < 10000 ? 2 : 1) + 's';
  const m = Math.floor(n / 60000);
  const s = Math.round((n % 60000) / 1000);
  return `${m}m ${String(s).padStart(2, '0')}s`;
}
function fmtClock(ts) {
  if (!ts) return '-';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return '-';
  return d.toLocaleString('zh-CN', { hour12: false });
}
function fmtShortTime(ts) {
  if (!ts) return '-';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return '-';
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  return sameDay
    ? d.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' })
    : d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' }) + ' ' +
      d.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' });
}
function fmtNum(n) {
  const v = Number(n || 0);
  if (!Number.isFinite(v)) return '0';
  if (v >= 1e9) return (v / 1e9).toFixed(2) + 'B';
  if (v >= 1e6) return (v / 1e6).toFixed(2) + 'M';
  if (v >= 1e3) return (v / 1e3).toFixed(1) + 'K';
  return String(Math.round(v));
}
function fmtCostCNY(v) {
  const n = Number(v || 0);
  if (!Number.isFinite(n) || n <= 0) return '0';
  if (n < 1) return n.toFixed(4);
  if (n < 100) return n.toFixed(2);
  return n.toFixed(0);
}
function fmtSid(sid) {
  return String(sid || '').length > 22 ? String(sid).slice(0, 22) + '…' : String(sid || '');
}
function statusText(s) {
  return ({ ok: '完成', error: '失败', cancelled: '已中断', incomplete: '未完成' })[s] || s || '-';
}
function eventLabel(evt) {
  const d = evt.detail || {};
  switch (evt.type) {
    case 'init': return 'Agent 启动';
    case 'thinking': return '模型思考';
    case 'llm_call': return `模型调用 · ${d.model || '?'}`;
    case 'tool_use': {
      const a = d.args || {};
      let extra = '';
      if (a.description) extra = ' · ' + clip(a.description, 60);
      else if (a.command) extra = ' · ' + clip(a.command, 70);
      else if (a.file_path) extra = ' · ' + clip(a.file_path.split('/').pop(), 45);
      return `调用 ${d.tool || '?'}${extra}`;
    }
    case 'tool_result':
      return `${d.tool || '工具'} ${d.ok === false ? '失败' : '完成'}`;
    case 'assistant_text': return '阶段输出';
    case 'result': return d.error ? '结束 · 出错' : '本轮结束';
    case 'skill_stage': return `${d.title || d.skill || '阶段'}${d.status ? ' · ' + d.status : ''}`;
    case 'tool_warning': return `工具告警${d.tool ? ' · ' + d.tool : ''}`;
    case 'interrupted': return '用户中断';
    case 'user_question': return '等待用户回答';
    case 'note': return evt.label || '提示';
    case 'artifact_delivered': return '产物交付';
    default: return evt.label || evt.type || '';
  }
}
const SLOW_TOOL_MS = 5000;
const VERY_SLOW_TOOL_MS = 30000;

function annotateToolDurations(events) {
  const out = (events || []).map(e => ({ ...e, detail: { ...(e.detail || {}) } }));
  const pending = {};
  out.forEach((e) => {
    const d = e.detail || {};
    if (e.type === 'tool_use') {
      const tool = String(d.tool || '?');
      (pending[tool] = pending[tool] || []).push(e);
      return;
    }
    if (e.type !== 'tool_result') return;
    const tool = String(d.tool || '?');
    const use = (pending[tool] || []).shift();
    if (!use) return;
    use.detail.duration_ms = d.duration_ms;
    use.detail.ok = d.ok;
    use.detail.timed_out = d.timed_out;
    use.detail.exec_ms = d.exec_ms;
    use.detail.queue_ms = d.queue_ms;
  });
  return out;
}

function eventDuration(evt) {
  const d = evt.detail || {};
  if (evt.type === 'tool_result') return d.duration_ms;
  if (evt.type === 'tool_use') return d.duration_ms;
  if (evt.type === 'llm_call') return d.duration_ms;
  if (evt.type === 'result') return d.elapsed_ms;
  if (d.elapsed_ms) return d.elapsed_ms;
  return 0;
}
function waitMsForTurn(turn) {
  let wait = 0;
  for (const evt of turn.events || []) {
    const d = evt.detail || {};
    if (evt.type === 'tool_result' && (d.wait_user || String(d.tool || '').includes('ask_user_question'))) {
      wait += Number(d.duration_ms || 0);
    }
  }
  return wait;
}
function eventBody(evt) {
  const d = evt.detail || {};
  const lines = [];
  switch (evt.type) {
    case 'init':
      if (d.model) lines.push(`<b>model</b>: <code>${esc(d.model)}</code>`);
      if (d.route) lines.push(`<b>route</b>: ${esc(d.route)}`);
      if (d.sandbox_id) lines.push(`<b>sandbox</b>: <code>${esc(d.sandbox_id)}</code>`);
      break;
    case 'thinking':
      if (d.preview) lines.push(`<pre>${esc(clip(d.preview, 4000))}</pre>`);
      if (d.reasoning_tokens !== undefined) lines.push(`<b>推理 token</b>: ${fmtNum(d.reasoning_tokens)}`);
      break;
    case 'llm_call':
      if (d.model) lines.push(`<b>model</b>: <code>${esc(d.model)}</code>`);
      if (d.status) lines.push(`<b>status</b>: ${esc(d.status)}`);
      if (d.ttft_ms !== undefined) lines.push(`<b>TTFT</b>: ${fmtMs(d.ttft_ms)}`);
      if (d.duration_ms !== undefined) lines.push(`<b>总耗时</b>: ${fmtMs(d.duration_ms)}`);
      if (d.generation_ms !== undefined) lines.push(`<b>生成阶段</b>: ${fmtMs(d.generation_ms)}`);
      if (d.input_tokens !== undefined) lines.push(`<b>输入 token</b>: ${fmtNum(d.input_tokens)}`);
      if (d.output_tokens !== undefined) lines.push(`<b>输出 token</b>: ${fmtNum(d.output_tokens)}`);
      if (d.reasoning_tokens !== undefined) lines.push(`<b>推理 token</b>: ${fmtNum(d.reasoning_tokens)}`);
      if (d.cache_read_tokens !== undefined) lines.push(`<b>缓存读取</b>: ${fmtNum(d.cache_read_tokens)}`);
      if (d.tok_per_s !== undefined) lines.push(`<b>速率</b>: ${esc(d.tok_per_s)} ${esc(d.rate_unit || 'tok/s')}`);
      if (d.finish_reason) lines.push(`<b>finish</b>: ${esc(d.finish_reason)}`);
      if (d.http_status) lines.push(`<b>HTTP</b>: ${esc(d.http_status)}`);
      if (d.error) lines.push(`<span class="fail">${esc(d.error)}</span>`);
      break;
    case 'tool_use': {
      const a = d.args || {};
      if (a.command) lines.push(`<b>command</b>:<pre>${esc(a.command)}</pre>`);
      if (a.description) lines.push(`<b>description</b>: ${esc(a.description)}`);
      if (Object.keys(a).length) {
        lines.push(`<details open><summary>args</summary><pre>${esc(JSON.stringify(a, null, 2))}</pre></details>`);
      }
      if (String(d.tool || '') === 'Agent') {
        lines.push('<span class="dim">Agent = 子 Agent 工具整体耗时；其内部模型与工具调用目前未单独回传。</span>');
      }
      break;
    }
    case 'tool_result': {
      if (d.ok === false) lines.push('<span class="fail">❌ 执行失败</span>');
      else lines.push('<span class="ok">✅ 执行成功</span>');
      if (d.duration_ms !== undefined) lines.push(`<b>总耗时</b>: ${fmtMs(d.duration_ms)}`);
      if (d.exec_ms !== null && d.exec_ms !== undefined) lines.push(`<b>执行</b>: ${fmtMs(d.exec_ms)}`);
      if (d.queue_ms !== null && d.queue_ms !== undefined) lines.push(`<b>排队</b>: ${fmtMs(d.queue_ms)}`);
      if (d.exit_code !== null && d.exit_code !== undefined) lines.push(`<b>退出码</b>: ${esc(d.exit_code)}`);
      if (d.signal) lines.push(`<b>信号</b>: <span class="fail">${esc(d.signal)}</span>`);
      if (d.timed_out) lines.push('<span class="warn">⏱ 超时 / 被终止</span>');
      if (d.batch_size && d.batch_size > 1) lines.push(`<b>同批工具</b>: ${esc(d.batch_size)}`);
      if (d.media_kind) lines.push(`<b>模型类型</b>: ${esc(d.media_kind)}`);
      if (d.model) lines.push(`<b>model</b>: <code>${esc(d.model)}</code>`);
      if (d.usage && typeof d.usage === 'object') {
        const u = d.usage;
        const bits = [];
        for (const k of ['input_tokens', 'prompt_tokens', 'output_tokens', 'completion_tokens', 'total_tokens']) {
          if (u[k] !== undefined) bits.push(`${k}=${fmtNum(u[k])}`);
        }
        if (bits.length) lines.push(`<b>usage</b>: ${esc(bits.join(' · '))}`);
      }
      if (d.cost_usd !== undefined && d.cost_usd !== null) lines.push(`<b>cost USD</b>: ${esc(d.cost_usd)}`);
      if (d.content_head) lines.push(`<pre>${esc(d.content_head)}</pre>`);
      break;
    }
    case 'assistant_text':
      if (d.text) lines.push(`<pre>${esc(clip(d.text, 8000))}</pre>`);
      else if (d.length) lines.push(`<span class="dim">${fmtNum(d.length)} 字符</span>`);
      break;
    case 'result': {
      if (d.error) lines.push(`<span class="fail">${esc(d.error)}</span>`);
      if (d.elapsed_ms !== undefined) lines.push(`<b>总耗时</b>: ${fmtMs(d.elapsed_ms)}`);
      if (d.llm_calls !== undefined) lines.push(`<b>模型调用</b>: ${fmtNum(d.llm_calls)}`);
      if (d.tool_count !== undefined) lines.push(`<b>工具调用</b>: ${fmtNum(d.tool_count)}`);
      if (d.tool_wall_ms !== undefined) lines.push(`<b>工具墙钟</b>: ${fmtMs(d.tool_wall_ms)}`);
      if (d.input_tokens !== undefined) lines.push(`<b>输入 token</b>: ${fmtNum(d.input_tokens)}`);
      if (d.output_tokens !== undefined) lines.push(`<b>输出 token</b>: ${fmtNum(d.output_tokens)}`);
      if (d.cache_read_tokens !== undefined) lines.push(`<b>缓存读取</b>: ${fmtNum(d.cache_read_tokens)}`);
      if (d.timeouts) lines.push(`<span class="warn">超时 ${fmtNum(d.timeouts)}</span>`);
      break;
    }
    case 'skill_stage': {
      if (d.skill) lines.push(`<b>skill</b>: <code>${esc(d.skill)}</code>`);
      if (d.script) lines.push(`<b>script</b>: <code>${esc(d.script)}</code>`);
      if (d.status) lines.push(`<b>status</b>: ${esc(d.status)}`);
      if (d.title) lines.push(`<b>title</b>: ${esc(d.title)}`);
      if (d.exit_code !== undefined) lines.push(`<b>exit</b>: ${esc(d.exit_code)}`);
      if (d.elapsed_ms !== undefined) lines.push(`<b>耗时</b>: ${fmtMs(d.elapsed_ms)}`);
      break;
    }
    case 'tool_warning':
      if (d.hint) lines.push(`<span class="warn">${esc(d.hint)}</span>`);
      break;
    case 'interrupted':
      if (d.artifacts !== undefined) lines.push(`已生成产物: ${esc(d.artifacts)}`);
      break;
    case 'user_question':
      if (d.question) lines.push(`<pre>${esc(clip(d.question, 4000))}</pre>`);
      break;
    default:
      if (Object.keys(d).length) {
        lines.push(`<pre>${esc(JSON.stringify(d, null, 2))}</pre>`);
      }
  }
  return lines.join('<br>');
}

async function fetchJSON(url) {
  const resp = await fetch(url, { credentials: 'same-origin' });
  if (resp.status === 401) {
    location.href = '/login.html?next=' + encodeURIComponent(location.pathname);
    throw new Error('未登录');
  }
  if (!resp.ok) {
    let msg = `HTTP ${resp.status}`;
    try { const d = await resp.json(); msg = d.detail || msg; } catch (e) {}
    throw new Error(msg);
  }
  return resp.json();
}

async function loadMe() {
  try {
    const d = await fetchJSON('/api/auth/me');
    const name = d.user && (d.user.username || d.user.name);
    if (name) $('me-name').textContent = name;
  } catch (e) { /* 页面主体仍可用 */ }
}

function dateStartTs(value) {
  if (!value) return '';
  const d = new Date(value + 'T00:00:00+08:00');
  return Number.isNaN(d.getTime()) ? '' : String(d.getTime() / 1000);
}
function dateEndTs(value) {
  if (!value) return '';
  const d = new Date(value + 'T23:59:59+08:00');
  return Number.isNaN(d.getTime()) ? '' : String(d.getTime() / 1000);
}
function queryParams(extra) {
  const p = new URLSearchParams();
  if (state.query) p.set('q', state.query);
  const f = state.filters;
  if (f.user) p.set('user', f.user);
  if (f.skill) p.set('skill', f.skill);
  if (f.model) p.set('model', f.model);
  if (f.status) p.set('status', f.status);
  const fromTs = dateStartTs(f.from);
  const toTs = dateEndTs(f.to);
  if (fromTs) p.set('from_ts', fromTs);
  if (toTs) p.set('to_ts', toTs);
  for (const [k, v] of Object.entries(extra || {})) {
    if (v !== undefined && v !== null && v !== '') p.set(k, v);
  }
  return p;
}
function exportUrl(fmt) {
  const p = queryParams({ fmt });
  return '/api/admin/traces/export?' + p.toString();
}

function applyFilterOptions(filters) {
  const opts = filters || {};
  const fill = (id, values, allLabel) => {
    const el = $(id);
    if (!el) return;
    const cur = el.value;
    el.innerHTML = `<option value="">${esc(allLabel)}</option>` +
      (values || []).map(v => `<option value="${esc(v)}">${esc(v)}</option>`).join('');
    if (cur && (values || []).includes(cur)) el.value = cur;
  };
  fill('filter-user', opts.users, '全部用户');
  fill('filter-skill', opts.skills, '全部技能');
  fill('filter-model', opts.models, '全部模型');
}

function setTab(tab) {
  state.tab = tab === 'sessions' ? 'sessions' : 'overview';
  document.querySelectorAll('.trace-tab').forEach(el => {
    el.classList.toggle('active', el.dataset.tab === state.tab);
  });
  const overview = $('trace-overview');
  const layout = $('trace-layout');
  if (overview) overview.hidden = state.tab !== 'overview';
  if (layout) layout.hidden = state.tab !== 'sessions';
}

function chartLegend(items) {
  return `<div class="chart-legend">${items.map(([label, color, value]) =>
    `<span><i style="background:${color}"></i>${esc(label)}${value !== undefined ? ` ${esc(value)}` : ''}</span>`
  ).join('')}</div>`;
}

function renderComposition(series) {
  const host = $('composition-chart');
  if (!host) return;
  if (!series || !series.length) {
    host.innerHTML = '<div class="overview-empty">暂无耗时构成</div>';
    return;
  }
  const W = 900, H = 210, padL = 38, padR = 14, padT = 12, padB = 26;
  const cw = W - padL - padR, ch = H - padT - padB;
  const n = series.length;
  const xAt = (i) => padL + (n <= 1 ? cw / 2 : cw * i / (n - 1));
  const barW = Math.max(6, Math.min(36, cw / Math.max(1, n) * .55));
  const rows = series.map((x, i) => {
    const segs = [
      ['llm', Number(x.llm_ms || 0)],
      ['tool', Number(x.tool_busy_ms || 0)],
      ['wait', Number(x.wait_ms || 0)],
      ['other', Number(x.other_ms || 0)],
    ];
    const total = Math.max(1, segs.reduce((a, s) => a + s[1], 0));
    let y = padT + ch;
    const rects = segs.map(([kind, value]) => {
      const h = value / total * ch;
      y -= h;
      return `<rect class="comp-${kind}" x="${(xAt(i) - barW / 2).toFixed(1)}" y="${y.toFixed(1)}" width="${barW}" height="${Math.max(0, h).toFixed(1)}"><title>${esc(x.date)} · ${kind} ${fmtMs(value)}</title></rect>`;
    }).join('');
    const label = (n > 10 && i % Math.ceil(n / 8) !== 0 && i !== n - 1) ? '' :
      `<text class="axis" x="${xAt(i).toFixed(1)}" y="${H - 8}" text-anchor="middle">${esc(String(x.date || '').slice(5))}</text>`;
    return rects + label;
  }).join('');
  host.innerHTML = chartLegend([
    ['LLM', '#9b8cf0'], ['工具', '#4d8dff'], ['等待用户', '#f0a35e'], ['其他', '#59677a'],
  ]) + `<svg class="trend-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${rows}</svg>`;
}

function renderLatencyHistogram(hist) {
  const host = $('latency-histogram');
  if (!host) return;
  if (!hist || !hist.length) {
    host.innerHTML = '<div class="overview-empty">暂无分布数据</div>';
    return;
  }
  const W = 520, H = 190, padL = 34, padR = 10, padT = 14, padB = 28;
  const cw = W - padL - padR, ch = H - padT - padB;
  const maxV = Math.max(1, ...hist.map(x => Number(x.count || 0)));
  const n = hist.length;
  const barW = cw / n * .62;
  const bars = hist.map((x, i) => {
    const h = ch * Number(x.count || 0) / maxV;
    const cx = padL + cw * (i + .5) / n;
    return `<rect class="hist-bar" x="${(cx - barW / 2).toFixed(1)}" y="${(padT + ch - h).toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}"><title>${esc(x.label)} · ${x.count} 轮</title></rect>` +
      `<text class="axis" x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle">${esc(x.label)}</text>` +
      `<text class="axis count" x="${cx.toFixed(1)}" y="${(padT + ch - h - 3).toFixed(1)}" text-anchor="middle">${x.count}</text>`;
  }).join('');
  const grid = [0, .5, 1].map(f => {
    const y = padT + ch * (1 - f);
    return `<line class="grid" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/><text class="axis" x="${padL - 5}" y="${y + 3}" text-anchor="end">${Math.round(maxV * f)}</text>`;
  }).join('');
  host.innerHTML = `<svg class="trend-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${grid}${bars}</svg>`;
}

function renderToolPareto(tools) {
  const host = $('tool-pareto');
  if (!host) return;
  const items = (tools || []).filter(t => Number(t.total_ms || 0) > 0).slice(0, 8);
  if (!items.length) {
    host.innerHTML = '<div class="overview-empty">暂无工具耗时</div>';
    return;
  }
  const total = items.reduce((a, t) => a + Number(t.total_ms || 0), 0);
  const W = 560, H = 230, padL = 34, padR = 14, padT = 14, padB = 48;
  const cw = W - padL - padR, ch = H - padT - padB;
  const maxV = Math.max(1, ...items.map(t => Number(t.total_ms || 0)));
  const n = items.length, step = cw / n;
  const barW = step * .56;
  let cum = 0;
  const bars = items.map((t, i) => {
    const v = Number(t.total_ms || 0);
    cum += v;
    const h = ch * v / maxV;
    const cx = padL + step * (i + .5);
    return `<rect class="pareto-bar" x="${(cx - barW / 2).toFixed(1)}" y="${(padT + ch - h).toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}"><title>${esc(t.tool)} · ${fmtMs(v)}</title></rect>` +
      `<text class="axis pareto-label" x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle">${esc(clip(t.tool.replace(/^mcp__.*?__/, ''), 10))}</text>`;
  }).join('');
  const points = [];
  cum = 0;
  items.forEach((t, i) => {
    cum += Number(t.total_ms || 0);
    const cx = padL + step * (i + .5);
    const cy = padT + ch * (1 - cum / total);
    points.push(`${cx.toFixed(1)},${cy.toFixed(1)}`);
  });
  const line = points.length ? `M${points.join(' L')}` : '';
  host.innerHTML = chartLegend([['工具耗时', '#4d8dff'], ['累计占比', '#ffa657']]) +
    `<svg class="trend-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
      ${[0,.5,1].map(f => { const y=padT+ch*(1-f); return `<line class="grid" x1="${padL}" y1="${y}" x2="${W-padR}" y2="${y}"/><text class="axis" x="${padL-5}" y="${y+3}" text-anchor="end">${f===0?'0':Math.round(100*f)+'%'}</text>`; }).join('')}
      ${bars}<path class="pareto-line" d="${line}"/>
    </svg>`;
}

function treemapLayout(items, x, y, w, h, out) {
  if (!items.length) return;
  if (items.length === 1) {
    out.push({ ...items[0], x, y, w, h });
    return;
  }
  const total = items.reduce((a, it) => a + it.value, 0) || 1;
  let acc = 0, split = 1;
  for (let i = 0; i < items.length - 1; i++) {
    acc += items[i].value;
    if (acc >= total / 2) { split = i + 1; break; }
  }
  const a = items.slice(0, split), b = items.slice(split);
  const av = a.reduce((s, it) => s + it.value, 0);
  const frac = av / total;
  if (w >= h) {
    treemapLayout(a, x, y, w * frac, h, out);
    treemapLayout(b, x + w * frac, y, w * (1 - frac), h, out);
  } else {
    treemapLayout(a, x, y, w, h * frac, out);
    treemapLayout(b, x, y + h * frac, w, h * (1 - frac), out);
  }
}

function renderToolTreemap(tools) {
  const host = $('tool-treemap');
  if (!host) return;
  const src = (tools || []).filter(t => Number(t.total_ms || 0) > 0);
  if (!src.length) {
    host.innerHTML = '<div class="overview-empty">暂无工具耗时</div>';
    return;
  }
  const items = src.slice(0, 12).map(t => ({
    name: t.tool, value: Number(t.total_ms || 0), count: t.count,
  }));
  const rest = src.slice(12);
  if (rest.length) {
    items.push({
      name: `其他 ${rest.length} 个`, value: rest.reduce((a, t) => a + Number(t.total_ms || 0), 0),
      count: rest.reduce((a, t) => a + Number(t.count || 0), 0),
    });
  }
  const total = items.reduce((a, t) => a + t.value, 0);
  const out = [];
  treemapLayout(items, 0, 0, 1, 1, out);
  host.innerHTML = `<div class="treemap">${out.map((it, i) => {
    const color = TOOL_PIE_COLORS[i % TOOL_PIE_COLORS.length];
    return `<div class="treemap-cell" style="left:${(it.x*100).toFixed(2)}%;top:${(it.y*100).toFixed(2)}%;width:${(it.w*100).toFixed(2)}%;height:${(it.h*100).toFixed(2)}%;background:${color}22;border-color:${color}88;"
      title="${esc(it.name)} · ${fmtMs(it.value)} · ${(it.value/total*100).toFixed(1)}%">
      <span class="treemap-name">${esc(clip(it.name.replace(/^mcp__.*?__/, ''), 18))}</span>
      <span class="treemap-pct">${(it.value/total*100).toFixed(1)}%</span>
    </div>`;
  }).join('')}</div>`;
}

function renderToolBoxplot(tools) {
  const host = $('tool-boxplot');
  if (!host) return;
  const items = (tools || []).filter(t => Number(t.count || 0) > 0).slice(0, 10);
  if (!items.length) {
    host.innerHTML = '<div class="overview-empty">暂无工具延迟数据</div>';
    return;
  }
  const W = 560, H = 230, padL = 118, padR = 16, padT = 12, padB = 20;
  const cw = W - padL - padR, ch = H - padT - padB;
  const maxV = Math.max(1, ...items.map(t => Number(t.max_ms || t.p90_ms || 0)));
  const rowH = ch / items.length;
  const xAt = (v) => padL + Math.min(1, Number(v || 0) / maxV) * cw;
  const rows = items.map((t, i) => {
    const cy = padT + rowH * (i + .5);
    const color = TOOL_PIE_COLORS[i % TOOL_PIE_COLORS.length];
    const xmin = xAt(t.min_ms), x25 = xAt(t.p25_ms), x50 = xAt(t.p50_ms),
      x75 = xAt(t.p75_ms), x90 = xAt(t.p90_ms), xmax = xAt(t.max_ms);
    return `<line class="box-whisker" x1="${xmin.toFixed(1)}" y1="${cy}" x2="${xmax.toFixed(1)}" y2="${cy}"/>
      <rect class="box-rect" x="${Math.min(x25, x75).toFixed(1)}" y="${(cy - 6).toFixed(1)}" width="${Math.max(1, Math.abs(x75 - x25)).toFixed(1)}" height="12" fill="${color}33" stroke="${color}"/>
      <line class="box-median" x1="${x50.toFixed(1)}" y1="${(cy - 7).toFixed(1)}" x2="${x50.toFixed(1)}" y2="${(cy + 7).toFixed(1)}" stroke="${color}"/>
      <circle class="box-p90" cx="${x90.toFixed(1)}" cy="${cy}" r="2" fill="${color}"/>
      <text class="axis" x="${padL - 7}" y="${cy + 3}" text-anchor="end">${esc(clip(t.tool.replace(/^mcp__.*?__/, ''), 17))}</text>
      <title>${esc(t.tool)} · min ${fmtMs(t.min_ms)} · p25 ${fmtMs(t.p25_ms)} · p50 ${fmtMs(t.p50_ms)} · p75 ${fmtMs(t.p75_ms)} · p90 ${fmtMs(t.p90_ms)} · max ${fmtMs(t.max_ms)}</title>`;
  }).join('');
  const grid = [0, .25, .5, .75, 1].map(f => {
    const x = padL + cw * f;
    return `<line class="grid" x1="${x}" y1="${padT}" x2="${x}" y2="${padT + ch}"/><text class="axis" x="${x}" y="${H - 6}" text-anchor="middle">${fmtMs(maxV * f)}</text>`;
  }).join('');
  host.innerHTML = `<svg class="trend-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">${grid}${rows}</svg>`;
}

function renderOverview(stats) {
  const s = (stats && stats.summary) || {};
  const tokens = Number(s.input_tokens || 0) + Number(s.output_tokens || 0)
    + Number(s.media_input_tokens || 0) + Number(s.media_output_tokens || 0);
  const kpis = [
    ['会话', fmtNum(s.sessions), 'blue'],
    ['轮次', fmtNum(s.turns), ''],
    ['P50', fmtMs(s.p50_ms), 'green'],
    ['P90', fmtMs(s.p90_ms), 'warn'],
    ['P99', fmtMs(s.p99_ms), 'danger'],
    ['平均', fmtMs(s.avg_ms), 'purple'],
    ['错误轮次', fmtNum(s.errors), s.errors ? 'danger' : ''],
    ['Token', fmtNum(tokens), ''],
  ];
  const host = $('overview-kpis');
  if (host) host.innerHTML = kpis.map(([k, v, cls]) =>
    `<div class="trace-kpi ${cls}"><div class="k">${esc(k)}</div><div class="v ${String(v).length > 8 ? 'small' : ''}">${esc(v)}</div></div>`
  ).join('');
  renderTrend((stats && stats.trend) || []);
  renderComposition((stats && stats.trend) || []);
  renderLatencyHistogram((stats && stats.duration_histogram) || []);
  renderToolPareto((stats && stats.tools) || []);
  renderToolTreemap((stats && stats.tools) || []);
  renderToolBoxplot((stats && stats.tools) || []);
  renderTopSessions((stats && stats.top_sessions) || []);
  renderTopTurns((stats && stats.top_turns) || []);
  renderModelSummary((stats && stats.models) || []);
  renderToolTop((stats && stats.tools) || []);
  renderSkillSummary((stats && stats.skills) || []);
}

function overviewTable(headers, rows, empty) {
  if (!rows) return `<div class="overview-empty">${esc(empty || '暂无数据')}</div>`;
  return `<table class="overview-table"><thead><tr>${headers.map(h =>
    `<th class="${h.num ? 'num' : ''}">${esc(h.label)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table>`;
}

function renderTopSessions(rows) {
  const host = $('top-sessions');
  if (!host) return;
  host.innerHTML = overviewTable(
    [{ label: '会话' }, { label: '轮次', num: true }, { label: '总耗时', num: true },
     { label: 'Token', num: true }, { label: '错误', num: true }],
    rows.map(x => `<tr>
      <td class="click" data-sid="${esc(x.session_id)}" title="${esc(x.title || x.session_id)}">
        ${esc(fmtSid(x.session_id))}<br><span class="dim">${esc(clip(x.title || '', 36))}</span>
      </td>
      <td class="num">${fmtNum(x.turns)}</td>
      <td class="num">${fmtMs(x.elapsed_ms)}</td>
      <td class="num">${fmtNum(x.tokens)}</td>
      <td class="num ${x.errors ? 'err' : ''}">${fmtNum(x.errors)}</td>
    </tr>`).join(''), '暂无慢会话');
}

function renderTopTurns(rows) {
  const host = $('top-turns');
  if (!host) return;
  host.innerHTML = overviewTable(
    [{ label: '轮次' }, { label: '模型', num: false }, { label: '耗时', num: true },
     { label: 'Token', num: true }, { label: '状态' }],
    rows.map(x => `<tr>
      <td class="click" data-sid="${esc(x.session_id)}" data-turn="${esc(x.turn_index)}"
          title="${esc(x.title || x.session_id)}">
        ${esc(fmtSid(x.session_id))} #${esc(x.turn_index)}
      </td>
      <td class="model">${esc(x.model || '-')}</td>
      <td class="num">${fmtMs(x.elapsed_ms)}</td>
      <td class="num">${fmtNum(x.tokens)}</td>
      <td class="${x.status === 'error' ? 'err' : ''}">${esc(statusText(x.status))}</td>
    </tr>`).join(''), '暂无慢轮次');
}

function renderModelSummary(rows) {
  const host = $('model-summary');
  if (!host) return;
  host.innerHTML = overviewTable(
    [{ label: '模型' }, { label: '次数', num: true }, { label: '平均', num: true },
     { label: 'TTFT', num: true }, { label: 'tok/s', num: true }],
    rows.slice(0, 12).map(x => `<tr>
      <td class="model">${esc(x.model)}</td>
      <td class="num">${fmtNum(x.count)}</td>
      <td class="num">${fmtMs(x.avg_ms)}</td>
      <td class="num">${fmtMs(x.avg_ttft_ms)}</td>
      <td class="num">${x.avg_tok_per_s ? esc(x.avg_tok_per_s) : '-'}</td>
    </tr>`).join(''), '暂无模型调用明细');
}

function renderToolTop(rows) {
  const host = $('overview-tools');
  if (!host) return;
  host.innerHTML = overviewTable(
    [{ label: '工具' }, { label: '次数', num: true }, { label: '总耗时', num: true },
     { label: '平均', num: true }, { label: 'P90', num: true }],
    rows.slice(0, 12).map(x => `<tr>
      <td class="model" title="${esc(x.tool)}">${esc(clip(x.tool, 30))}</td>
      <td class="num">${fmtNum(x.count)}</td>
      <td class="num">${fmtMs(x.total_ms)}</td>
      <td class="num">${fmtMs(x.avg_ms)}</td>
      <td class="num">${fmtMs(x.p90_ms)}</td>
    </tr>`).join(''), '暂无工具调用');
}

function renderSkillSummary(rows) {
  const host = $('overview-skills');
  if (!host) return;
  host.innerHTML = overviewTable(
    [{ label: '技能' }, { label: '轮次', num: true }],
    rows.slice(0, 14).map(x => `<tr>
      <td class="model" title="${esc(x.skill)}">${esc(x.skill || '(未标记)')}</td>
      <td class="num">${fmtNum(x.turns)}</td>
    </tr>`).join(''), '暂无技能数据');
}

function renderTrend(series) {
  const host = $('trend-chart');
  if (!host) return;
  if (!series || !series.length) {
    host.innerHTML = '<div class="overview-empty">暂无趋势数据</div>';
    return;
  }
  const W = 900, H = 220, padL = 44, padR = 14, padT = 10, padB = 26;
  const cw = W - padL - padR, ch = H - padT - padB;
  const maxMs = Math.max(1, ...series.map(x => Math.max(Number(x.avg_ms || 0), Number(x.p90_ms || 0))));
  const maxTurns = Math.max(1, ...series.map(x => Number(x.turns || 0)));
  const n = series.length;
  const xAt = (i) => padL + (n <= 1 ? cw / 2 : cw * i / (n - 1));
  const yMs = (v) => padT + ch - Math.min(1, Number(v || 0) / maxMs) * ch;
  const barW = Math.max(4, Math.min(30, cw / Math.max(1, n) * .45));
  const avgPath = series.map((x, i) => `${i ? 'L' : 'M'}${xAt(i).toFixed(1)},${yMs(x.avg_ms).toFixed(1)}`).join(' ');
  const p90Path = series.map((x, i) => `${i ? 'L' : 'M'}${xAt(i).toFixed(1)},${yMs(x.p90_ms).toFixed(1)}`).join(' ');
  const grid = [0, .25, .5, .75, 1].map(f => {
    const y = padT + ch * (1 - f);
    return `<line class="grid" x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}"/>` +
      `<text class="axis" x="${padL - 6}" y="${y + 3}" text-anchor="end">${fmtMs(maxMs * f)}</text>`;
  }).join('');
  const bars = series.map((x, i) => {
    const h = ch * Number(x.turns || 0) / maxTurns;
    return `<rect class="bar" x="${(xAt(i) - barW / 2).toFixed(1)}" y="${(padT + ch - h).toFixed(1)}" width="${barW}" height="${h.toFixed(1)}"><title>${esc(x.date)} · ${x.turns} 轮</title></rect>`;
  }).join('');
  const dots = series.map((x, i) => `<circle class="dot" cx="${xAt(i).toFixed(1)}" cy="${yMs(x.avg_ms).toFixed(1)}" r="2.2"><title>${esc(x.date)} · avg ${fmtMs(x.avg_ms)} · p90 ${fmtMs(x.p90_ms)}</title></circle>`).join('');
  const labels = series.map((x, i) => {
    if (n > 10 && i % Math.ceil(n / 8) !== 0 && i !== n - 1) return '';
    return `<text class="axis" x="${xAt(i).toFixed(1)}" y="${H - 8}" text-anchor="middle">${esc(String(x.date || '').slice(5))}</text>`;
  }).join('');
  host.innerHTML = `<svg class="trend-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
    ${grid}${bars}<path class="p90" d="${p90Path}"/><path class="avg" d="${avgPath}"/>${dots}${labels}
  </svg>`;
}

async function loadStats() {
  try {
    const data = await fetchJSON('/api/admin/traces/stats?' + queryParams().toString());
    state.stats = data;
    applyFilterOptions(data.filters);
    renderOverview(data);
    return data;
  } catch (e) {
    const host = $('overview-kpis');
    if (host) host.innerHTML = `<div class="trace-error" style="grid-column:1/-1">统计加载失败：${esc(e.message || e)}</div>`;
    return null;
  }
}

async function refreshAll() {
  await Promise.all([loadStats(), loadSessions()]);
}

function sessionMetric(s, key) {
  if (key === 'duration') return Number((s.trace || {}).elapsed_ms || 0);
  if (key === 'turns') return Number((s.trace || {}).turn_count || 0);
  if (key === 'tokens') return Number((s.usage || {}).total_tokens || 0);
  if (key === 'cost') return Number((s.usage || {}).total_cost_cny || 0);
  return Number(s.last_activity || 0);
}

function renderSessionList() {
  const host = $('trace-list');
  const rows = state.sessions.slice();
  const page = Math.floor(state.page / state.pageSize) + 1;
  const pages = Math.max(1, Math.ceil(state.total / state.pageSize));
  $('trace-count').textContent = `${state.total} 个会话 · 第 ${page}/${pages} 页`;
  const info = $('trace-page-info');
  if (info) info.textContent = `${state.page + 1}–${state.page + rows.length} / ${state.total}`;
  const prev = $('trace-prev'), next = $('trace-next');
  if (prev) prev.disabled = state.page <= 0;
  if (next) next.disabled = state.page + state.pageSize >= state.total;
  if (!rows.length) {
    host.innerHTML = '<div class="empty-hint">没有匹配的会话</div>';
    return;
  }
  host.innerHTML = rows.map(s => {
    const tr = s.trace || {};
    const usage = s.usage || {};
    const status = tr.error_turns ? 'err' : (tr.cancelled_turns ? 'warn' : '');
    const title = s.title || s.prompt || '(未命名会话)';
    return `<button class="trace-session-item${s.session_id === state.selectedSid ? ' active' : ''}"
              data-sid="${esc(s.session_id)}" type="button" title="${esc(s.session_id)}">
      <div class="tsi-top">
        <span class="tsi-sid">${esc(fmtSid(s.session_id))}</span>
        <span class="tsi-time">${esc(fmtShortTime(s.last_activity))}</span>
      </div>
      <div class="tsi-title">${esc(clip(title, 58))}</div>
      <div class="tsi-meta">
        <span>${esc(s.user_id || 'default')}</span>
        <span>${tr.turn_count || 0} 轮</span>
        <span>${fmtMs(tr.elapsed_ms || 0)}</span>
        <span>${fmtNum(usage.total_tokens)} tok</span>
        ${tr.error_turns || tr.cancelled_turns ? `<span class="${status}">异常 ${tr.error_turns + tr.cancelled_turns}</span>` : ''}
      </div>
    </button>`;
  }).join('');
}

function renderEmptyDetail() {
  $('trace-detail').innerHTML = `
    <div class="trace-empty">
      <div class="trace-empty-icon">◷</div>
      <h3>选择一个会话</h3>
      <p>点击左侧 session id，查看整个会话的轮次时间线、工具耗时和 Token 汇总。</p>
    </div>`;
}

async function openSession(sid, turnIndex = 0) {
  const seq = ++state.reqSeq;
  state.selectedSid = sid;
  if (state.tab !== 'sessions') setTab('sessions');
  renderSessionList();
  const host = $('trace-detail');
  host.innerHTML = '<div class="trace-empty"><div class="trace-empty-icon">◷</div><h3>加载中…</h3><p>正在读取会话事件与耗时。</p></div>';
  try {
    const data = await fetchJSON(`/api/admin/sessions/${encodeURIComponent(sid)}/trace`);
    if (seq !== state.reqSeq) return;
    renderDetail(data);
    if (location.hash !== '#' + sid) history.replaceState(null, '', '#' + sid);
    if (turnIndex) {
      setTimeout(() => {
        const card = document.getElementById('turn-card-' + (Number(turnIndex) - 1));
        if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
      }, 60);
    }
  } catch (e) {
    if (seq !== state.reqSeq) return;
    host.innerHTML = `<div class="trace-error">加载失败：${esc(e.message || e)}</div>`;
  }
}

const TOOL_PIE_COLORS = [
  '#4d8dff', '#21d4a4', '#ffa657', '#b78bff', '#ff6b78',
  '#5ed1ff', '#e6c45a', '#7dd87d', '#ff8fc7', '#8b9bb4',
];

function renderToolPie(tools) {
  const source = (tools || []).filter(t => Number(t.total_ms || 0) > 0);
  if (!source.length) {
    return `<div class="tool-pie-panel"><div class="tool-pie-empty">暂无工具耗时数据</div></div>`;
  }
  const total = source.reduce((a, t) => a + Number(t.total_ms || 0), 0);
  const top = source.slice(0, 9).map((t, i) => ({
    name: t.tool, total_ms: Number(t.total_ms || 0), count: t.count,
    color: TOOL_PIE_COLORS[i % TOOL_PIE_COLORS.length],
  }));
  const rest = source.slice(9);
  if (rest.length) {
    top.push({
      name: `其他 ${rest.length} 个工具`,
      total_ms: rest.reduce((a, t) => a + Number(t.total_ms || 0), 0),
      count: rest.reduce((a, t) => a + Number(t.count || 0), 0),
      color: '#59677a',
    });
  }
  const r = 62, cx = 90, cy = 90, circumference = 2 * Math.PI * r;
  let offset = 0;
  const segments = top.map((t) => {
    const len = t.total_ms / total * circumference;
    const pct = t.total_ms / total * 100;
    const seg = `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${t.color}" stroke-width="26"
      stroke-dasharray="${Math.max(0, len - 2).toFixed(2)} ${circumference.toFixed(2)}"
      stroke-dashoffset="${(-offset).toFixed(2)}" transform="rotate(-90 ${cx} ${cy})">
      <title>${esc(t.name)} · ${esc(fmtMs(t.total_ms))} · ${pct.toFixed(1)}%</title></circle>`;
    offset += len;
    return seg;
  }).join('');
  const legend = top.map(t => {
    const pct = t.total_ms / total * 100;
    return `<div class="tool-pie-legend-row" title="${esc(t.name)} · ${fmtMs(t.total_ms)}">
      <i style="background:${t.color}"></i>
      <span class="tool-pie-name">${esc(clip(t.name, 36))}</span>
      <span class="tool-pie-pct">${pct.toFixed(1)}%</span>
      <span class="tool-pie-ms">${fmtMs(t.total_ms)}</span>
    </div>`;
  }).join('');
  return `<div class="tool-pie-panel">
    <div class="tool-pie-head">
      <span>耗时分布</span>
      <b>${fmtMs(total)}</b>
    </div>
    <div class="tool-pie-svg-wrap">
      <svg class="tool-pie-svg" viewBox="0 0 180 180" xmlns="http://www.w3.org/2000/svg">
        ${segments}
        <text x="${cx}" y="${cy - 2}" text-anchor="middle" class="tool-pie-center-k">工具总耗时</text>
        <text x="${cx}" y="${cy + 16}" text-anchor="middle" class="tool-pie-center-v">${fmtMs(total)}</text>
      </svg>
    </div>
    <div class="tool-pie-legend">${legend}</div>
  </div>`;
}

function renderDiagnosis(diag) {
  if (!diag) return '';
  const level = ['healthy', 'attention', 'risk'].includes(diag.level) ? diag.level : 'attention';
  const reasons = (diag.reasons || []).map(r => `
    <div class="diag-reason diag-reason-${esc(r.level || 'info')}">
      <span class="diag-dot"></span>
      <div><b>${esc(r.title || '')}</b><div>${esc(r.detail || '')}</div></div>
    </div>`).join('');
  const chips = (diag.bottlenecks || []).map(b => `
    <span class="diag-chip diag-chip-${esc(b.kind || 'other')}" title="${esc(b.name)} · ${fmtMs(b.ms)}">
      ${esc(b.name)} ${fmtMs(b.ms)}<em>${esc(b.share)}%</em>
    </span>`).join('');
  return `<section class="diag-card diag-${level}">
    <div class="diag-top">
      <div class="diag-score"><span>健康度</span><b>${esc(diag.score)}</b></div>
      <div class="diag-main">
        <div class="diag-level">${esc(diag.level_text || ({healthy:'健康',attention:'需关注',risk:'风险'}[level]))}</div>
        <h3>${esc(diag.headline || '会话耗时诊断')}</h3>
        <div class="diag-metrics">总耗时 ${fmtMs((diag.metrics||{}).elapsed_ms)} · 工具 ${fmtMs((diag.metrics||{}).tool_ms)} · LLM ${fmtMs((diag.metrics||{}).llm_ms)} · 等待用户 ${fmtMs((diag.metrics||{}).wait_ms)}</div>
      </div>
    </div>
    ${chips ? `<div class="diag-bottlenecks"><span class="diag-bn-label">主要瓶颈</span>${chips}</div>` : ''}
    ${reasons ? `<div class="diag-reasons">${reasons}</div>` : ''}
  </section>`;
}

function renderDetail(data) {
  const s = data.session || {};
  const sum = data.summary || {};
  const usage = sum.usage || {};
  const turns = data.turns || [];
  const tools = data.tool_summary || [];
  const bash = data.bash_summary || [];
  const llmCalls = data.llm_calls || [];
  const llmSummary = data.llm_summary || [];
  const diag = data.diagnosis || null;
  const measuredTokens = Number(sum.input_tokens || 0) + Number(sum.output_tokens || 0)
    + Number(sum.media_input_tokens || 0) + Number(sum.media_output_tokens || 0);
  const totalTokens = sum.llm_measured_calls
    ? measuredTokens
    : Number(usage.total_tokens || (sum.input_tokens + sum.output_tokens) || 0);
  const totalCost = Number(usage.total_cost_cny || 0);
  const skillList = Array.isArray(s.allowed_skills)
    ? s.allowed_skills
    : (s.allowed_skills ? [s.allowed_skills] : []);
  const skills = skillList.map(x => `<span class="skill">${esc(x)}</span>`).join('');
  const maxTurnMs = Math.max(1, ...turns.map(t => Number(t.elapsed_ms || 0)));
  const compTool = Number(sum.tool_busy_ms || 0);
  const compWait = Number(sum.wait_user_ms || 0);
  const compLlm = Number(sum.llm_call_ms || 0);
  const compOther = Number(sum.other_ms || 0);
  const compTotal = Math.max(1, compTool + compWait + compLlm + compOther);
  const compPct = (v) => Math.max(0, Math.min(100, Math.round(v / compTotal * 100)));
  const timeline = turns.map((t, i) => {
    const pct = Math.max(2, Math.round(Number(t.elapsed_ms || 0) / maxTurnMs * 100));
    return `<span class="st-turn ${esc(t.status || 'ok')}" data-turn="${i}"
              data-label="Turn ${i + 1} · ${fmtMs(t.elapsed_ms)}"
              style="flex:${pct} 1 0" title="Turn ${i + 1} · ${esc(fmtClock(t.started_at))} · ${fmtMs(t.elapsed_ms)}"></span>`;
  }).join('');

  const toolPie = renderToolPie(tools);
  const toolRows = tools.slice(0, 18).map(t => `
    <tr>
      <td class="tool" title="${esc(t.tool)}">${esc(t.tool)}</td>
      <td class="num">${fmtNum(t.count)}</td>
      <td class="num">${fmtMs(t.total_ms)}</td>
      <td class="num">${fmtMs(t.avg_ms)}</td>
      <td class="num">${fmtMs(t.p50_ms)}</td>
      <td class="num">${fmtMs(t.max_ms)}</td>
      <td class="num ${t.fail_count || t.timeout_count ? 'err' : ''}">${t.fail_count || 0} / ${t.timeout_count || 0}</td>
    </tr>`).join('');
  const bashRows = bash.slice(0, 20).map(t => `
    <tr>
      <td class="tool">${esc(t.family)}</td>
      <td class="num">${fmtNum(t.count)}</td>
      <td class="num">${fmtMs(t.total_ms)}</td>
      <td class="num">${fmtMs(t.avg_ms)}</td>
      <td class="num">${fmtMs(t.p50_ms)}</td>
      <td class="num">${fmtMs(t.max_ms)}</td>
      <td class="num ${t.fail_count || t.timeout_count ? 'err' : ''}">${t.fail_count || 0} / ${t.timeout_count || 0}</td>
      <td class="sample" title="${esc(t.sample)}">${esc(t.sample || '')}</td>
    </tr>`).join('');
  const llmModelRows = llmSummary.map(t => `
    <tr>
      <td class="tool">${esc(t.model)}</td>
      <td class="num">${fmtNum(t.count)}</td>
      <td class="num">${fmtMs(t.total_ms)}</td>
      <td class="num">${fmtMs(t.avg_ms)}</td>
      <td class="num">${fmtMs(t.avg_ttft_ms)}</td>
      <td class="num">${fmtNum(t.input_tokens)}</td>
      <td class="num">${fmtNum(t.output_tokens)}</td>
      <td class="num">${fmtNum(t.reasoning_tokens)}</td>
      <td class="num">${t.avg_tok_per_s ? esc(t.avg_tok_per_s) : '-'}</td>
      <td class="num ${t.error_count ? 'err' : ''}">${t.error_count || 0}</td>
    </tr>`).join('');
  const llmCallRows = llmCalls.slice(0, 500).map(t => `
    <tr>
      <td class="num">#${esc(t.turn_index)}</td>
      <td class="num">${esc(t.seq || '')}</td>
      <td class="tool">${esc(t.model)}</td>
      <td>${esc(fmtShortTime(t.started_at))}</td>
      <td class="num">${fmtMs(t.ttft_ms)}</td>
      <td class="num">${fmtMs(t.duration_ms)}</td>
      <td class="num">${fmtNum(t.input_tokens)}</td>
      <td class="num">${fmtNum(t.output_tokens)}</td>
      <td class="num">${fmtNum(t.reasoning_tokens)}</td>
      <td class="num">${t.tok_per_s ? esc(t.tok_per_s) : '-'}</td>
      <td class="${t.status === 'error' ? 'err' : ''}">${esc(t.status || '-')}</td>
    </tr>`).join('');

  $('trace-detail').innerHTML = `
    <div class="trace-detail-head">
      <h2>${esc(s.title || '(未命名会话)')}</h2>
      <div class="trace-detail-session">
        <code title="${esc(s.session_id)}">${esc(s.session_id)}</code>
        <span>用户 <b>${esc(s.user_id || 'default')}</b></span>
        <span>创建 ${esc(fmtClock(s.created_at))}</span>
        <span>最后活跃 ${esc(fmtClock(s.last_activity))}</span>
        <span>${s.is_public ? '公共会话' : '私有会话'}</span>
        ${skills}
      </div>
    </div>

    <div class="trace-kpis">
      <div class="trace-kpi blue"><div class="k">轮次</div><div class="v">${fmtNum(sum.turn_count)}</div></div>
      <div class="trace-kpi"><div class="k">总耗时</div><div class="v">${fmtMs(sum.elapsed_ms)}</div></div>
      <div class="trace-kpi green"><div class="k">工具墙钟</div><div class="v">${fmtMs(sum.tool_wall_ms)}</div></div>
      <div class="trace-kpi purple"><div class="k">模型/其他</div><div class="v">${fmtMs(sum.model_other_ms)}</div></div>
      <div class="trace-kpi"><div class="k">LLM 调用</div><div class="v">${fmtNum(sum.llm_calls)}</div></div>
      <div class="trace-kpi green"><div class="k">LLM 实测耗时</div><div class="v small">${fmtMs(sum.llm_call_ms)}</div></div>
      <div class="trace-kpi"><div class="k">工具调用</div><div class="v">${fmtNum(sum.tool_calls)}</div></div>
      <div class="trace-kpi"><div class="k">Token</div><div class="v small">${fmtNum(totalTokens)}</div></div>
      <div class="trace-kpi warn"><div class="k">费用 CNY</div><div class="v small">${fmtCostCNY(totalCost)}</div></div>
    </div>

    ${renderDiagnosis(diag)}

    <div class="trace-section">
      <h3>会话耗时构成</h3>
      <div class="turn-bar">
        <span class="seg tool" style="width:${compPct(compTool)}%"></span>
        <span class="seg wait" style="width:${compPct(compWait)}%"></span>
        <span class="seg llm" style="width:${compPct(compLlm)}%"></span>
        <span class="seg other" style="width:${compPct(compOther)}%"></span>
      </div>
      <div class="turn-legend">
        <span><i class="tool"></i>工具 ${fmtMs(compTool)}</span>
        ${compWait ? `<span><i class="wait"></i>等待用户 ${fmtMs(compWait)}</span>` : ''}
        ${compLlm ? `<span><i class="llm"></i>LLM ${fmtMs(compLlm)}</span>` : ''}
        <span><i class="other"></i>其他 ${fmtMs(compOther)}</span>
      </div>
    </div>

    <div class="trace-section">
      <h3>会话时间线 · ${turns.length} 轮</h3>
      <div class="session-timeline" id="session-timeline">${timeline || '<span class="empty-hint" style="padding:0">暂无事件</span>'}</div>
    </div>

    <div class="trace-section">
      <h3>LLM 调用明细</h3>
      <div class="trace-hint">TTFT = 首 token 延迟；tok/s = 输出 token / 生成阶段耗时。旧会话没有逐次事件时为空。</div>
      ${llmModelRows ? `<table class="trace-tool-table">
        <thead><tr><th>模型</th><th class="num">次数</th><th class="num">总耗时</th><th class="num">单次平均</th><th class="num">TTFT 平均</th><th class="num">输入</th><th class="num">输出</th><th class="num">推理</th><th class="num">tok/s</th><th class="num">错误</th></tr></thead>
        <tbody>${llmModelRows}</tbody>
      </table>` : '<div class="empty-hint" style="padding:12px">当前会话没有逐次 LLM 调用事件</div>'}
      ${llmCallRows ? `<div class="trace-table-scroll"><table class="trace-tool-table">
        <thead><tr><th class="num">轮次</th><th class="num">#</th><th>模型</th><th>开始</th><th class="num">TTFT</th><th class="num">耗时</th><th class="num">输入</th><th class="num">输出</th><th class="num">推理</th><th class="num">tok/s</th><th>状态</th></tr></thead>
        <tbody>${llmCallRows}</tbody>
      </table></div>` : ''}
    </div>

    <div class="trace-section">
      <h3>工具耗时分析（全会话）</h3>
      <div class="trace-hint">按工具调用耗时累加；并行工具会分别计入，因此饼图总和可能大于工具墙钟。Agent = 子 Agent 整体耗时，内部模型/工具暂未单独拆分。</div>
      <div class="tool-analysis-grid">
        ${toolPie}
        <div class="tool-analysis-table">
          ${toolRows ? `<table class="trace-tool-table">
            <thead><tr><th>工具</th><th class="num">次数</th><th class="num">总耗时</th><th class="num">单次平均</th><th class="num">P50</th><th class="num">最大</th><th class="num">失败/超时</th></tr></thead>
            <tbody>${toolRows}</tbody>
          </table>` : '<div class="empty-hint" style="padding:16px">暂无工具调用</div>'}
        </div>
      </div>
    </div>

    <div class="trace-section">
      <h3>Bash 命令拆分（按主可执行命令）</h3>
      <div class="trace-hint">按 command 的主命令归类；单条 Bash 内部的多个子进程仍合并计时。</div>
      ${bashRows ? `<table class="trace-tool-table">
        <thead><tr><th>主命令</th><th class="num">次数</th><th class="num">总耗时</th><th class="num">单次平均</th><th class="num">P50</th><th class="num">最大</th><th class="num">失败/超时</th><th>示例</th></tr></thead>
        <tbody>${bashRows}</tbody>
      </table>` : '<div class="empty-hint" style="padding:16px">暂无 Bash 调用</div>'}
    </div>

    <div class="trace-turns" id="trace-turns">${turns.map((t, i) => renderTurn(t, i, llmCalls)).join('')}</div>
  `;

  const tl = $('session-timeline');
  if (tl) {
    tl.addEventListener('click', (ev) => {
      const el = ev.target.closest('[data-turn]');
      if (!el) return;
      const card = document.getElementById('turn-card-' + el.dataset.turn);
      if (card) card.scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
  }
}

function renderTurnWaterfall(t, llmCalls) {
  const spans = [];
  for (const s of (t.spans || [])) {
    const start = Number(s.started_at || 0), end = Number(s.ended_at || 0);
    if (!start || !end || end < start) continue;
    const wait = String(s.tool || '').includes('ask_user_question');
    spans.push({
      kind: wait ? 'wait' : 'tool', name: s.tool || '?',
      label: s.label || s.tool || '?',
      start, end, ms: Number(s.duration_ms || (end - start) * 1000),
      ok: s.ok,
    });
  }
  for (const c of (llmCalls || [])) {
    if (Number(c.turn_index) !== Number(t.turn_index)) continue;
    const start = Number(c.started_at || 0);
    const ms = Number(c.duration_ms || 0);
    if (!start || !ms) continue;
    spans.push({ kind: 'llm', name: c.model || 'LLM', start, end: start + ms / 1000, ms, ok: c.status === 'ok' });
  }
  if (!spans.length) return '';
  spans.sort((a, b) => a.start - b.start || b.ms - a.ms);
  const t0 = Number(t.started_at || 0) || Math.min(...spans.map(s => s.start));
  const t1 = Number(t.ended_at || 0) || Math.max(...spans.map(s => s.end));
  const total = Math.max(1, (t1 - t0) * 1000);
  const rows = spans.map((s) => {
    const left = Math.max(0, Math.min(100, (s.start - t0) * 1000 / total * 100));
    const width = Math.max(.3, Math.min(100 - left, s.ms / total * 100));
    const label = s.kind === 'llm' ? `LLM · ${clip(s.name, 34)}` : `${clip(s.label || s.name, 46)}`;
    const slow = s.ms >= VERY_SLOW_TOOL_MS ? ' wf-very-slow' : (s.ms >= SLOW_TOOL_MS ? ' wf-slow' : '');
    return `<div class="wf-row wf-${s.kind}${slow}" title="${esc(label)} · ${fmtMs(s.ms)} · +${fmtMs((s.start - t0) * 1000)}">
      <span class="wf-name ${s.ok === false ? 'err' : ''}">${esc(label)}</span>
      <span class="wf-track"><i style="left:${left.toFixed(2)}%;width:${width.toFixed(2)}%"></i></span>
      <span class="wf-ms">${fmtMs(s.ms)}</span>
    </div>`;
  }).join('');
  return `<div class="turn-waterfall">
    <div class="turn-waterfall-head">
      <span>Span 瀑布图</span>
      <span class="dim">LLM ${spans.filter(s => s.kind === 'llm').length} · 工具 ${spans.filter(s => s.kind === 'tool').length} · 等待 ${spans.filter(s => s.kind === 'wait').length}</span>
    </div>
    <div class="turn-waterfall-body">${rows}</div>
  </div>`;
}

function renderTurn(t, i, llmCalls) {
  const events = t.events || [];
  const displayEvents = annotateToolDurations(events);
  const waitMs = waitMsForTurn(t);
  const toolWall = Number(t.tool_wall_ms || 0);
  const elapsed = Math.max(1, Number(t.elapsed_ms || 0));
  const llmMs = Math.max(0, Number(t.llm_call_ms || 0));
  const toolMs = Math.max(0, toolWall - waitMs);
  const otherMs = Math.max(0, elapsed - toolWall - llmMs);
  const total = Math.max(1, toolMs + waitMs + llmMs + otherMs);
  const toolPct = Math.round(toolMs / total * 100);
  const waitPct = Math.round(waitMs / total * 100);
  const llmPct = Math.round(llmMs / total * 100);
  const otherPct = Math.max(0, 100 - toolPct - waitPct - llmPct);
  const evtRows = displayEvents.map((evt, idx) => renderEvent(evt, idx === 0 ? t.started_at : displayEvents[idx - 1].ts, t.started_at)).join('');
  const prompt = (t.user_text || '').trim();
  return `<section class="trace-turn" id="turn-card-${i}">
    <div class="trace-turn-head">
      <div class="trace-turn-title">
        <span class="turn-index">#${i + 1}</span>
        <span class="turn-model">${esc(t.model || '未知模型')}</span>
        <span class="turn-status ${esc(t.status || 'ok')}">${esc(statusText(t.status))}</span>
      </div>
      <div class="turn-metrics">
        <span>总 <b>${fmtMs(t.elapsed_ms)}</b></span>
        <span>工具 <b>${fmtMs(toolWall)}</b></span>
        <span>LLM <b>${fmtNum(t.llm_calls)}</b></span>
        ${t.llm_call_ms ? `<span>LLM耗时 <b>${fmtMs(t.llm_call_ms)}</b></span>` : ''}
        <span>Tools <b>${fmtNum(t.tool_count)}</b></span>
        <span>Token <b>${fmtNum(t.input_tokens + t.output_tokens)}</b></span>
      </div>
    </div>
    <div class="turn-bar">
      <span class="seg tool" style="width:${toolPct}%"></span>
      <span class="seg wait" style="width:${waitPct}%"></span>
      <span class="seg llm" style="width:${llmPct}%"></span>
      <span class="seg other" style="width:${otherPct}%"></span>
    </div>
    <div class="turn-legend">
      <span><i class="tool"></i>工具 ${fmtMs(toolMs)}</span>
      ${waitMs ? `<span><i class="wait"></i>等待用户 ${fmtMs(waitMs)}</span>` : ''}
      ${llmMs ? `<span><i class="llm"></i>LLM ${fmtMs(llmMs)}</span>` : ''}
      <span><i class="other"></i>其他 ${fmtMs(otherMs)}</span>
      ${t.route ? `<span>route: ${esc(t.route)}</span>` : ''}
      ${t.slowest_tool ? `<span>最慢: ${esc(t.slowest_tool)} ${fmtMs(t.slowest_ms)}</span>` : ''}
    </div>
    ${renderTurnWaterfall(t, llmCalls)}
    ${prompt ? `<div class="turn-prompt" title="用户输入">${esc(clip(prompt, 800))}</div>` : ''}
    <div class="trace-events">${evtRows || '<div class="empty-hint" style="padding:12px">本轮没有事件</div>'}</div>
  </section>`;
}

function renderEvent(evt, prevTs, turnStart) {
  const d = evt.detail || {};
  const ts = Number(evt.ts || 0);
  const delta = ts && prevTs ? Math.max(0, Math.round((ts - Number(prevTs)) * 1000)) : 0;
  const offset = ts && turnStart ? Math.max(0, Math.round((ts - Number(turnStart)) * 1000)) : 0;
  const dur = eventDuration(evt);
  const cls = [];
  if (evt.type === 'tool_result' && d.ok === false) cls.push('evt-fail');
  if (evt.type === 'tool_warning') cls.push('evt-warn');
  if (['tool_use', 'tool_result', 'llm_call', 'skill_stage'].includes(evt.type) && dur) {
    if (dur >= VERY_SLOW_TOOL_MS) cls.push('evt-very-slow');
    else if (dur >= SLOW_TOOL_MS) cls.push('evt-slow');
  }
  const body = eventBody(evt);
  const type = EVENT_TYPE[evt.type] || evt.type || '';
  return `<details class="trace-event ${cls.join(' ')}">
    <summary>
      <span class="evt-offset" title="累计 +${offset}ms · 距上一条 +${delta}ms">+${fmtMs(offset)}</span>
      <span class="evt-icon">${EVENT_ICON[evt.type] || '•'}</span>
      <span class="evt-type">${esc(type)}</span>
      <span class="evt-label">${esc(eventLabel(evt))}</span>
      <span class="evt-dur">${dur ? fmtMs(dur) : ''}</span>
    </summary>
    ${body ? `<div class="evt-body">${body}</div>` : ''}
  </details>`;
}

function bind() {
  let timer = null;
  const onFilter = () => {
    state.page = 0;
    refreshAll();
  };
  $('trace-search').addEventListener('input', (ev) => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      state.query = ev.target.value || '';
      state.page = 0;
      refreshAll();
    }, 220);
  });
  for (const id of ['filter-user', 'filter-skill', 'filter-model', 'filter-status',
                    'filter-from', 'filter-to']) {
    const el = $(id);
    if (!el) continue;
    el.addEventListener('change', () => {
      const key = id.replace('filter-', '');
      state.filters[key] = el.value || '';
      onFilter();
    });
  }
  $('trace-sort').addEventListener('change', (ev) => {
    state.sort = ev.target.value || 'last';
    state.page = 0;
    loadSessions();
  });
  $('trace-refresh').addEventListener('click', async () => {
    await refreshAll();
    if (state.selectedSid) openSession(state.selectedSid);
  });
  $('trace-list').addEventListener('click', (ev) => {
    const row = ev.target.closest('[data-sid]');
    if (row) openSession(row.dataset.sid);
  });
  $('trace-prev').addEventListener('click', () => {
    state.page = Math.max(0, state.page - state.pageSize);
    loadSessions();
  });
  $('trace-next').addEventListener('click', () => {
    state.page += state.pageSize;
    loadSessions();
  });
  document.querySelectorAll('.trace-tab').forEach((el) => {
    el.addEventListener('click', () => setTab(el.dataset.tab));
  });
  $('export-json').addEventListener('click', () => { location.href = exportUrl('json'); });
  $('export-csv').addEventListener('click', () => { location.href = exportUrl('csv'); });
  for (const id of ['top-sessions', 'top-turns']) {
    const host = $(id);
    if (!host) continue;
    host.addEventListener('click', (ev) => {
      const cell = ev.target.closest('[data-sid]');
      if (!cell) return;
      const turn = cell.dataset.turn ? Number(cell.dataset.turn) : 0;
      openSession(cell.dataset.sid, turn);
    });
  }
}

async function loadSessions() {
  try {
    const params = queryParams({
      limit: state.pageSize,
      offset: state.page,
      sort: state.sort,
    });
    const data = await fetchJSON('/api/admin/traces/sessions?' + params.toString());
    state.sessions = data.sessions || [];
    state.total = Number(data.total || 0);
    if (data.filters) applyFilterOptions(data.filters);
    renderSessionList();
    return state.sessions;
  } catch (e) {
    $('trace-count').textContent = '加载失败';
    $('trace-list').innerHTML = `<div class="trace-error">加载失败：${esc(e.message || e)}</div>`;
    return [];
  }
}

async function boot() {
  bind();
  loadMe();
  await Promise.all([loadStats(), loadSessions()]);
  const rawHash = decodeURIComponent((location.hash || '').replace(/^#/, ''));
  const sid = rawHash.split('?')[0];
  if (sid && state.sessions.some(s => s.session_id === sid)) {
    setTab('sessions');
    openSession(sid);
  } else {
    setTab('overview');
  }
}

boot();

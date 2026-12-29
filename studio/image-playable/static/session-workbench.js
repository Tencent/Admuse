/* CreativeBuddy session workbench: header chips, message de-noising, canvas tools. */
(function () {
  'use strict';
  const $ = (sel, root) => (root || document).querySelector(sel);
  const $$ = (sel, root) => Array.from((root || document).querySelectorAll(sel));
  const SKILL_LABELS = {
    'ad-image-replica': '单图复刻',
    'nine-grid-ad-replica': '九图复刻',
    'playable-ad-forge': '游戏试玩广告',
    'interactive-creative-ad': '创意转互动',
    'ad-ecommerce-set': '电商套图',
    'persona-nine': '人群九图',
    'hotspot-fetch': '热点洞察',
    'ad-creative-derive': '创意衍生',
    'playable-delivery': '试玩多端适配',
    'playable-qa': '试玩质检',
  };
  const state = {
    lastSession: null,
    scale: 1, tx: 0, ty: 0, tool: 'select',
    minimap: false,
    selectedNode: null,
    grouping: false,
  };

  function skillLabel(name) {
    return SKILL_LABELS[name] || String(name || '').replace(/^mcp__[^_]+__/, '');
  }
  function sidOf(s) {
    return (s && s.session_id) || (window.__wbLastSession && window.__wbLastSession.session_id) || '';
  }
  function toast(msg) {
    if (window.showToast) window.showToast(msg);
  }
  function flash(el, cls) {
    if (!el) return;
    const name = cls || 'canvas-node-flash';
    el.classList.remove(name);
    void el.offsetWidth;
    el.classList.add(name);
    setTimeout(() => el.classList.remove(name), 1200);
  }
  function copyText(text) {
    if (!text) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => toast('已复制')).catch(() => toast('复制失败'));
      return;
    }
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('已复制'); } catch (_) { toast('复制失败'); }
    ta.remove();
  }

  /* ── header ─────────────────────────────────────────────── */
  function renderHeader(s) {
    if (s) state.lastSession = s;
    const chips = $('#sessionStatusChips');
    const title = $('#sessionTitle');
    if (!chips) return;
    if (!s) { chips.innerHTML = ''; return; }
    const skills = Array.isArray(s.allowed_skills) ? s.allowed_skills : [];
    const skillText = skills.length ? skills.map(skillLabel).join(' / ') : '全部 Skill';
    const model = s.preferred_llm_model || '默认模型';
    const mode = s.auto_mode ? '自动' : '主动询问';
    chips.innerHTML = [
      `<span class="wb-status-chip" title="${escapeAttr(skills.join(', ') || '全部 Skill')}"><b>Skill</b> ${escapeHtml(skillText)}</span>`,
      `<span class="wb-status-chip" title="主 Agent 模型"><b>模型</b> ${escapeHtml(model)}</span>`,
      `<span class="wb-status-chip${s.auto_mode ? ' is-brand' : ''}" title="执行模式">${escapeHtml(mode)}</span>`,
    ].join('');
    if (title) {
      title.textContent = s.title || '(未命名)';
      title.title = s.title || '(未命名)';
    }
  }
  function escapeHtml(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  function escapeAttr(v) { return escapeHtml(v); }

  function bindHeader() {
    const title = $('#sessionTitle');
    if (title && title.dataset.wbBound !== '1') {
      title.dataset.wbBound = '1';
      title.addEventListener('dblclick', () => startRename(title));
    }
    const moreBtn = $('#btnChatMore');
    const menu = $('#chatMoreMenu');
    if (moreBtn && menu && !moreBtn.dataset.wbBound) {
      moreBtn.dataset.wbBound = '1';
      moreBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        menu.hidden = !menu.hidden;
        moreBtn.setAttribute('aria-expanded', String(!menu.hidden));
      });
      document.addEventListener('click', (e) => {
        if (!menu.hidden && !e.target.closest('#chatMoreMenu, #btnChatMore')) {
          menu.hidden = true; moreBtn.setAttribute('aria-expanded', 'false');
        }
      });
      menu.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-more]');
        if (!btn) return;
        menu.hidden = true; moreBtn.setAttribute('aria-expanded', 'false');
        handleMore(btn.dataset.more);
      });
    }
  }

  function startRename(titleEl) {
    const s = state.lastSession || window.__wbLastSession;
    const sid = sidOf(s);
    if (!sid) return;
    const input = document.createElement('input');
    input.className = 'wb-title-input';
    input.value = titleEl.textContent === '—' ? '' : titleEl.textContent;
    titleEl.replaceWith(input);
    input.focus(); input.select();
    let done = false;
    const finish = async (save) => {
      if (done) return; done = true;
      const title = input.value.trim();
      if (save && title) {
        try {
          await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}`, {
            method: 'PATCH', headers: { 'content-type': 'application/json' },
            body: JSON.stringify({ title }),
          });
          if (state.lastSession) state.lastSession.title = title;
          if (window.refreshSessionList) window.refreshSessionList();
        } catch (_) { toast('重命名失败'); }
      } else {
        titleEl.textContent = (state.lastSession && state.lastSession.title) || '—';
      }
      input.replaceWith(titleEl);
      if (save && title) titleEl.textContent = title;
    };
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') { e.preventDefault(); finish(true); }
      if (e.key === 'Escape') { e.preventDefault(); finish(false); }
    });
    input.addEventListener('blur', () => finish(true));
  }

  function handleMore(action) {
    const s = state.lastSession || window.__wbLastSession;
    const sid = sidOf(s);
    if (action === 'copy-id') return copyText(sid || '（无会话 ID）');
    if (action === 'info') return showInfo(s);
    if (action === 'history') { const h = $('#btnChatHistory'); if (h) h.click(); return; }
    if (action === 'export') return exportSession(sid);
    if (action === 'delete') return deleteSession(sid);
  }

  function showInfo(s) {
    const old = $('#wbSessionInfo');
    if (old) { old.remove(); return; }
    if (!s) return;
    const box = document.createElement('div');
    box.id = 'wbSessionInfo';
    box.className = 'wb-info-pop';
    const rows = [
      ['用户', s.user_id || 'default'],
      ['会话', s.session_id || '—'],
      ['路由', (s.allowed_skills || []).join(', ') || '全部 Skill'],
      ['模型', s.preferred_llm_model || '默认'],
      ['图片模型', s.preferred_image_model || '默认'],
      ['视频模型', s.preferred_video_model || '默认'],
      ['工作区', s.workspace_path || '—'],
    ];
    box.innerHTML = `<div class="wb-info-head">会话信息 <button type="button" aria-label="关闭">×</button></div>`
      + rows.map(([k, v]) => `<div class="wb-info-row"><span>${escapeHtml(k)}</span><code>${escapeHtml(v)}</code></div>`).join('');
    $('.chat-floater-header').appendChild(box);
    box.querySelector('button').addEventListener('click', () => box.remove());
  }

  async function exportSession(sid) {
    if (!sid) return toast('没有可导出的会话');
    try {
      const r = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}/messages?after=-1`);
      const data = await r.json();
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = `${sid}.json`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      toast('已导出会话记录');
    } catch (_) { toast('导出失败'); }
  }

  async function deleteSession(sid) {
    if (!sid || !confirm('删除这个会话？此操作不可恢复。')) return;
    try {
      const r = await fetch(`/api/chat/sessions/${encodeURIComponent(sid)}`, { method: 'DELETE' });
      if (!r.ok) throw new Error('delete failed');
      const home = $('.nav-item[data-view="home"]');
      if (home) home.click();
      if (window.refreshSessionList) window.refreshSessionList();
      toast('会话已删除');
    } catch (_) { toast('删除失败'); }
  }

  /* ── messages ───────────────────────────────────────────── */
  function addAssistantActions(msg) {
    if (!msg || msg.classList.contains('stage-output') || msg.querySelector('.msg-actions')) return;
    const actions = document.createElement('div');
    actions.className = 'msg-actions';
    const copy = document.createElement('button');
    copy.type = 'button'; copy.textContent = '复制'; copy.title = '复制回复';
    copy.addEventListener('click', () => copyText(msg.innerText || ''));
    const regen = document.createElement('button');
    regen.type = 'button'; regen.textContent = '重新生成'; regen.title = '把上一条输入放回输入框';
    regen.addEventListener('click', () => {
      const prev = msg.previousElementSibling;
      let text = '';
      if (prev && prev.classList.contains('user')) text = prev.innerText || '';
      const input = $('#input');
      if (input && text) {
        input.textContent = text;
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      }
    });
    const up = document.createElement('button');
    up.type = 'button'; up.textContent = '👍'; up.title = '有帮助';
    up.addEventListener('click', () => toast('感谢反馈'));
    const down = document.createElement('button');
    down.type = 'button'; down.textContent = '👎'; down.title = '需改进';
    down.addEventListener('click', () => toast('已记录反馈'));
    actions.append(copy, regen, up, down);
    msg.appendChild(actions);
  }

  function groupStageMessages() {
    if (state.grouping) return;
    const host = $('#messages');
    if (!host) return;
    state.grouping = true;
    try {
      let changed = true;
      while (changed) {
        changed = false;
        const children = Array.from(host.children);
        for (let i = 0; i < children.length; i += 1) {
          const node = children[i];
          if (node.classList.contains('stage-group')) {
            const items = node.querySelector('.stage-items');
            let j = i + 1;
            while (j < children.length && children[j].classList.contains('msg')
                   && children[j].classList.contains('stage-output')) {
              items.appendChild(children[j]);
              j += 1; changed = true;
            }
            if (changed) updateStageGroup(node);
            continue;
          }
          if (!node.classList.contains('msg') || !node.classList.contains('stage-output')) continue;
          let j = i;
          while (j < children.length && children[j].classList.contains('msg')
                 && children[j].classList.contains('stage-output')) j += 1;
          const run = children.slice(i, j);
          if (run.length >= 2) {
            const details = document.createElement('details');
            details.className = 'stage-group';
            const summary = document.createElement('summary');
            const items = document.createElement('div');
            items.className = 'stage-items';
            details.append(summary, items);
            host.insertBefore(details, run[0]);
            run.forEach(item => items.appendChild(item));
            updateStageGroup(details);
            changed = true;
            break;
          }
        }
      }
    } finally { state.grouping = false; }
  }
  function updateStageGroup(group) {
    const n = group.querySelectorAll('.stage-output').length;
    const summary = group.querySelector('summary');
    if (summary) summary.textContent = `执行过程（${n} 步）`;
  }

  function enhanceMessages() {
    const host = $('#messages');
    if (!host) return;
    $$('.msg.assistant:not(.stage-output)', host).forEach(addAssistantActions);
  }
  function scheduleEnhance() {
    requestAnimationFrame(() => { enhanceMessages(); groupStageMessages(); });
  }

  /* ── canvas view ───────────────────────────────────────── */
  const canvas = {
    stage: null, empty: null, title: null, label: null, mini: null, miniBody: null,
  };
  function initCanvas() {
    canvas.stage = $('#canvasStage');
    canvas.empty = $('#canvasEmpty');
    canvas.title = $('#canvasTitle');
    canvas.label = $('#canvasZoomLabel');
    canvas.mini = $('#canvasMinimap');
    canvas.miniBody = $('#canvasMinimapBody');
    if (!canvas.stage) return;
    applyCanvas();
    updateCanvasChrome();
    new MutationObserver(() => { updateCanvasChrome(); scheduleMini(); })
      .observe(canvas.stage, { childList: true });
    canvas.stage.addEventListener('wheel', onWheel, { passive: false });
    canvas.stage.addEventListener('pointerdown', onStagePointerDown);
    canvas.stage.addEventListener('click', onStageClick);
    canvas.stage.addEventListener('dblclick', onStageDblClick);
    const bar = $('#canvasToolbar');
    if (bar) bar.addEventListener('click', onToolbarClick);
    const close = $('#canvasMinimapClose');
    if (close) close.addEventListener('click', () => setMinimap(false));
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('keyup', onKeyUp);
    window.addEventListener('resize', () => { scheduleMini(); });
    window.addEventListener('insert-to-canvas', () => setTimeout(() => {
      // App layout ran while possibly zoomed; re-run in world coordinates.
      if (state.scale !== 1 || state.tx || state.ty) {
        state.scale = 1; state.tx = 0; state.ty = 0; applyCanvas();
        if (window.layoutCanvas) window.layoutCanvas();
      }
      updateCanvasChrome(); scheduleMini();
    }, 0));
  }

  function applyCanvas() {
    if (!canvas.stage) return;
    canvas.stage.style.transform = `translate(${state.tx}px, ${state.ty}px) scale(${state.scale})`;
    canvas.stage.style.transformOrigin = '0 0';
    if (canvas.label) canvas.label.textContent = `${Math.round(state.scale * 100)}%`;
    scheduleMini();
  }
  function setZoom(next, cx, cy) {
    const old = state.scale;
    const scale = Math.max(.3, Math.min(2.5, next));
    const rect = canvas.stage.getBoundingClientRect();
    const x = (cx == null ? rect.width / 2 : cx);
    const y = (cy == null ? rect.height / 2 : cy);
    const worldX = (x - state.tx) / old;
    const worldY = (y - state.ty) / old;
    state.scale = scale;
    state.tx = x - worldX * scale;
    state.ty = y - worldY * scale;
    applyCanvas();
  }
  function onWheel(e) {
    if (!(e.ctrlKey || e.metaKey)) {
      // Trackpad two-finger scroll pans the canvas plane.
      e.preventDefault();
      state.tx -= e.deltaX || 0;
      state.ty -= e.deltaY || 0;
      applyCanvas();
      return;
    }
    e.preventDefault();
    const rect = canvas.stage.getBoundingClientRect();
    setZoom(state.scale * (e.deltaY > 0 ? .9 : 1.1), e.clientX - rect.left, e.clientY - rect.top);
  }
  function isBlankTarget(target) {
    return target === canvas.stage || !target.closest('.canvas-node');
  }
  let panning = null;
  let spaceDown = false;
  function onStagePointerDown(e) {
    const node = e.target.closest('.canvas-node');
    if (node) return;
    if (!(e.button === 1 || state.tool === 'hand' || spaceDown)) return;
    e.preventDefault();
    panning = { x: e.clientX, y: e.clientY, tx: state.tx, ty: state.ty };
    canvas.stage.setPointerCapture?.(e.pointerId);
    canvas.stage.style.cursor = 'grabbing';
  }
  function onStageClick(e) {
    const node = e.target.closest('.canvas-node');
    if (!node || !node.isConnected) { clearSelection(); return; }
    selectNode(node);
    e.stopPropagation();
  }
  function onStageDblClick(e) {
    const cell = e.target.closest('.cg-cell');
    if (!cell) return;
    const url = cell.dataset.url;
    if (!url) return;
    e.preventDefault();
    if (window.openMediaLightbox) window.openMediaLightbox({ name: cell.dataset.cell || '九图', url });
    else window.open(url, '_blank');
  }
  document.addEventListener('pointermove', (e) => {
    if (!panning) return;
    state.tx = panning.tx + e.clientX - panning.x;
    state.ty = panning.ty + e.clientY - panning.y;
    applyCanvas();
  });
  document.addEventListener('pointerup', () => {
    if (!panning) return;
    panning = null;
    if (canvas.stage) canvas.stage.style.cursor = '';
  });
  function onKeyDown(e) {
    if (e.code === 'Space' && !e.target.closest('input, textarea, [contenteditable="true"]')) {
      spaceDown = true;
      if (canvas.stage) canvas.stage.style.cursor = 'grab';
    }
  }
  function onKeyUp(e) {
    if (e.code === 'Space') {
      spaceDown = false;
      if (canvas.stage) canvas.stage.style.cursor = '';
    }
  }
  function onToolbarClick(e) {
    const btn = e.target.closest('[data-cv-tool]');
    if (!btn) return;
    const act = btn.dataset.cvTool;
    if (act === 'select' || act === 'hand') {
      state.tool = act;
      $$('.cv-tool[data-cv-tool="select"], .cv-tool[data-cv-tool="hand"]').forEach(b => b.classList.toggle('on', b === btn));
      if (canvas.stage) canvas.stage.style.cursor = act === 'hand' ? 'grab' : '';
      return;
    }
    if (act === 'zoomin') return setZoom(state.scale * 1.2);
    if (act === 'zoomout') return setZoom(state.scale / 1.2);
    if (act === 'fit') return fitCanvas();
    if (act === 'layout') {
      state.scale = 1; state.tx = 0; state.ty = 0; applyCanvas();
      if (window.layoutCanvas) window.layoutCanvas();
      updateCanvasChrome(); return;
    }
    if (act === 'minimap') return setMinimap(!state.minimap);
  }
  function fitCanvas() {
    const stage = canvas.stage;
    if (!stage) return;
    const nodes = $$('.canvas-node', stage);
    if (!nodes.length) { state.scale = 1; state.tx = 0; state.ty = 0; applyCanvas(); return; }
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    nodes.forEach(n => {
      const x = parseFloat(n.style.left) || 0, y = parseFloat(n.style.top) || 0;
      minX = Math.min(minX, x); minY = Math.min(minY, y - 28);
      maxX = Math.max(maxX, x + n.offsetWidth); maxY = Math.max(maxY, y + n.offsetHeight);
    });
    const chatW = parseFloat(getComputedStyle(document.querySelector('.view-chat')).getPropertyValue('--chat-w')) || 420;
    const freeLeft = chatW + 28;
    const freeW = Math.max(200, stage.clientWidth - freeLeft - 32);
    const freeH = Math.max(200, stage.clientHeight - 140);
    const w = Math.max(1, maxX - minX), h = Math.max(1, maxY - minY);
    const scale = Math.max(.3, Math.min(1.4, Math.min(freeW / w, freeH / h)));
    state.scale = scale;
    state.tx = freeLeft + (freeW - w * scale) / 2 - minX * scale;
    state.ty = 70 + (freeH - h * scale) / 2 - minY * scale;
    applyCanvas();
  }
  function selectNode(node) {
    if (!node) return;
    if (state.selectedNode && state.selectedNode !== node) state.selectedNode.classList.remove('is-selected');
    state.selectedNode = node;
    node.classList.add('is-selected');
    const title = node.querySelector('.canvas-node-title')?.textContent || '产物';
    showCanvasRef(title);
  }
  function clearSelection() {
    if (state.selectedNode) state.selectedNode.classList.remove('is-selected');
    state.selectedNode = null;
    hideCanvasRef();
  }
  function showCanvasRef(label) {
    let chip = $('#canvasRefChip');
    const row = $('.chat-input-skill-row');
    if (!row) return;
    if (!chip) {
      chip = document.createElement('span');
      chip.id = 'canvasRefChip';
      chip.className = 'canvas-ref-chip';
      row.appendChild(chip);
    }
    chip.innerHTML = `<span>已引用：${escapeHtml(label)}</span><button type="button" aria-label="取消引用">×</button>`;
    chip.hidden = false;
    chip.querySelector('button').addEventListener('click', () => clearSelection());
  }
  function hideCanvasRef() {
    const chip = $('#canvasRefChip');
    if (chip) chip.hidden = true;
  }
  function updateCanvasChrome() {
    if (!canvas.stage) return;
    const nodes = $$('.canvas-node', canvas.stage);
    if (canvas.title) canvas.title.textContent = `产物画布 · ${nodes.length} 个节点`;
    if (canvas.empty) canvas.empty.hidden = nodes.length > 0;
    nodes.forEach(n => {
      if (!n.hasAttribute('tabindex')) { n.tabIndex = 0; n.setAttribute('role', 'group'); }
    });
  }
  function setMinimap(on) {
    state.minimap = !!on;
    if (canvas.mini) canvas.mini.hidden = !state.minimap;
    const btn = $('[data-cv-tool="minimap"]');
    if (btn) { btn.classList.toggle('on', state.minimap); btn.setAttribute('aria-pressed', String(state.minimap)); }
    scheduleMini();
  }
  function scheduleMini() {
    if (!state.minimap || !canvas.miniBody) return;
    requestAnimationFrame(drawMini);
  }
  function drawMini() {
    const body = canvas.miniBody;
    if (!body || !canvas.stage) return;
    const nodes = $$('.canvas-node', canvas.stage);
    body.innerHTML = '';
    if (!nodes.length) return;
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    nodes.forEach(n => {
      const x = parseFloat(n.style.left) || 0, y = parseFloat(n.style.top) || 0;
      minX = Math.min(minX, x); minY = Math.min(minY, y);
      maxX = Math.max(maxX, x + n.offsetWidth); maxY = Math.max(maxY, y + n.offsetHeight);
    });
    const bw = Math.max(1, maxX - minX), bh = Math.max(1, maxY - minY);
    const W = body.clientWidth || 152, H = body.clientHeight || 76;
    const s = Math.min(W / bw, H / bh) * .9;
    const ox = (W - bw * s) / 2, oy = (H - bh * s) / 2;
    nodes.forEach(n => {
      const x = (parseFloat(n.style.left) || 0), y = (parseFloat(n.style.top) || 0);
      const d = document.createElement('div');
      d.className = 'cv-mini-node';
      d.style.left = `${ox + (x - minX) * s}px`;
      d.style.top = `${oy + (y - minY) * s}px`;
      d.style.width = `${Math.max(3, n.offsetWidth * s)}px`;
      d.style.height = `${Math.max(3, n.offsetHeight * s)}px`;
      d.style.background = n.classList.contains('kind-nine_grid') ? 'var(--wb-brand)' : 'var(--wb-muted)';
      body.appendChild(d);
    });
    const view = document.createElement('div');
    view.className = 'cv-mini-view';
    const vx = (-state.tx / state.scale - minX) * s + ox;
    const vy = (-state.ty / state.scale - minY) * s + oy;
    view.style.left = `${vx}px`;
    view.style.top = `${vy}px`;
    view.style.width = `${Math.max(6, canvas.stage.clientWidth / state.scale * s)}px`;
    view.style.height = `${Math.max(6, canvas.stage.clientHeight / state.scale * s)}px`;
    body.appendChild(view);
  }

  function focusArtifact(a) {
    const stage = canvas.stage;
    if (!stage) return;
    const url = a && (a.url || a.html_url || a.video_url || a.image_url || a.archive_url || a.markdown_url);
    const did = a && a.display_id;
    const hash = a && (a.content_sha256 || a.sha256);
    let node = null;
    if (hash) node = $$('.canvas-node', stage).find(n => n.dataset.hash === hash);
    if (!node && did) node = $$('.canvas-node', stage).find(n => n.dataset.displayId === did);
    if (!node && url) node = $$('.canvas-node', stage).find(n => n.dataset.url === url);
    if (!node && window.insertArtifactToCanvas && a) {
      window.insertArtifactToCanvas(a);
      setTimeout(() => focusArtifact(a), 60);
      return;
    }
    if (!node) return;
    selectNode(node);
    const x = parseFloat(node.style.left) || 0, y = parseFloat(node.style.top) || 0;
    const chatW = parseFloat(getComputedStyle(document.querySelector('.view-chat')).getPropertyValue('--chat-w')) || 420;
    const freeLeft = chatW + 28;
    const freeW = Math.max(200, stage.clientWidth - freeLeft - 32);
    state.scale = 1;
    state.tx = freeLeft + freeW / 2 - (x + node.offsetWidth / 2);
    state.ty = stage.clientHeight / 2 - (y + node.offsetHeight / 2);
    applyCanvas();
    flash(node);
  }
  function focusChatMessage(idx) {
    if (idx == null) return;
    const msg = $(`#messages .msg[data-idx="${String(idx)}"]`);
    if (!msg) return;
    msg.scrollIntoView({ behavior: 'smooth', block: 'center' });
    flash(msg, 'msg-flash');
  }

  /* ── input / empty examples ─────────────────────────────── */
  function bindInput() {
    const mention = $('#btnMention');
    const input = $('#input');
    // @ 按钮统一由 app.js 绑定；只有 app.js 未提供该能力时才兜底绑定，
    // 避免两个 handler 各插一次 @。
    if (mention && input && !mention.dataset.wbBound
        && typeof window.insertMentionTrigger !== 'function') {
      mention.dataset.wbBound = '1';
      mention.addEventListener('click', () => {
        input.focus();
        const sel = window.getSelection();
        const range = document.createRange();
        range.selectNodeContents(input); range.collapse(false);
        sel.removeAllRanges(); sel.addRange(range);
        document.execCommand('insertText', false, '@');
        input.dispatchEvent(new Event('input', { bubbles: true }));
        if (window.openMentionPicker) window.openMentionPicker('chat', '');
      });
    }
    $$('.canvas-empty-examples button').forEach(btn => {
      btn.addEventListener('click', () => {
        const prompt = btn.dataset.cvPrompt || '';
        const skill = btn.dataset.cvSkill || '';
        const inp = $('#input');
        if (inp) {
          inp.textContent = prompt;
          inp.dispatchEvent(new Event('input', { bubbles: true }));
          inp.focus();
        }
        if (skill && state.lastSession) {
          const sid = sidOf(state.lastSession);
          state.lastSession.allowed_skills = [skill];
          renderHeader(state.lastSession);
          if (window.renderSkillChip) window.renderSkillChip('chat', skillLabel(skill));
          if (sid) {
            fetch(`/api/chat/sessions/${encodeURIComponent(sid)}`, {
              method: 'PATCH', headers: { 'content-type': 'application/json' },
              body: JSON.stringify({ allowed_skills: [skill] }),
            }).catch(() => {});
          }
        }
      });
    });
  }

  function initTaskCard() {
    const list = $('#taskListItems');
    const head = $('#taskListHead');
    if (!list || !head) return;
    const paint = () => {
      const items = $$('li', list);
      const done = items.filter(li => li.dataset.status === 'done').length;
      let ring = head.querySelector('.task-progress-ring');
      if (!ring) {
        ring = document.createElement('span');
        ring.className = 'task-progress-ring';
        head.insertBefore(ring, head.querySelector('.task-chevron'));
      }
      const pct = items.length ? Math.round(done / items.length * 100) : 0;
      ring.style.background = `conic-gradient(var(--wb-brand) ${pct}%, var(--wb-weak) 0)`;
      ring.textContent = `${done}/${items.length}`;
      ring.title = `${done}/${items.length} 已完成`;
    };
    new MutationObserver(paint).observe(list, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-status'] });
    paint();
  }

  /* ── sidebar rail ──────────────────────────────────────── */
  function initSidebar() {
    const view = $('.view-chat');
    if (!view) return;
    const sync = () => document.body.classList.toggle('chat-workbench', !view.hidden);
    new MutationObserver(sync).observe(view, { attributes: true, attributeFilter: ['hidden'] });
    sync();
    const collapse = $('#btnSidebarCollapse');
    if (collapse && !collapse.dataset.wbBound) {
      collapse.dataset.wbBound = '1';
      collapse.addEventListener('click', () => {
        document.body.classList.toggle('sidebar-pinned');
      });
    }
  }

  function init() {
    bindHeader();
    renderHeader(window.__wbLastSession || null);
    initCanvas();
    bindInput();
    initTaskCard();
    initSidebar();
    const host = $('#messages');
    if (host) {
      new MutationObserver(scheduleEnhance).observe(host, { childList: true, subtree: false });
      scheduleEnhance();
    }
    const form = $('#chatForm');
    if (form) form.addEventListener('submit', () => hideCanvasRef());
    document.addEventListener('click', (e) => {
      const cv = e.target.closest('.canvas-empty-examples button');
      if (cv) return;
    });
    window.CbWorkbench = {
      renderHeader, focusArtifact, focusChatMessage,
      get state() { return state; },
    };
    window.CbCanvasZoom = {
      get scale() { return state.scale; },
      fit: fitCanvas,
      focusArtifact,
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else setTimeout(init, 0);
})();

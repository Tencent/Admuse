// ============================================================
//  AdCreativeBuddy · 前端主入口
// ============================================================

// ── 全局 401 处理：跳转本地登录页 ──
function handleAuth401(resp) {
  const next = encodeURIComponent(location.pathname + location.search);
  location.href = '/login.html?next=' + next;
  return true;
}

const api = {
  async me()           { return (await fetch('/api/auth/me')).json(); },
  async healthz()      { return (await fetch('/healthz')).json(); },
  async models()       { return (await fetch('/api/models')).json(); },
  async skills()       { return (await fetch('/api/skills')).json(); },
  async subagents()    { return (await fetch('/api/subagents')).json(); },
  async listSessions() { return (await fetch('/api/chat/sessions')).json(); },
  async createSession(body) {
    const r = await fetch('/api/chat/sessions', {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    if (!r.ok) throw new Error('createSession ' + r.status);
    return r.json();
  },
  async deleteSession(sid) {
    const r = await fetch(`/api/chat/sessions/${sid}`, { method: 'DELETE' });
    if (!r.ok) {
      let msg = `删除失败 (${r.status})`;
      try { const j = await r.json(); if (j && j.detail) msg = j.detail; } catch (_) {}
      throw new Error(msg);
    }
    return r.json();
  },
  async patchSession(sid, body) {
    const r = await fetch(`/api/chat/sessions/${sid}`, {
      method: 'PATCH', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    if (!r.ok) throw new Error('patchSession ' + r.status);
    return r.json();
  },
  async createShare(sid) {
    const r = await fetch(`/api/chat/sessions/${sid}/share`, { method: 'POST' });
    if (!r.ok) throw new Error('createShare ' + r.status);
    return r.json();
  },
  async pollMessages(sid, after) {
    const r = await fetch(`/api/chat/sessions/${sid}/messages?after=${after}`);
    return r.json();
  },
  // agent 提问（ask_user_question）的回答：answer=自由文本，selected=选中项
  async answerQuestion(sid, requestId, answer, selected) {
    const r = await fetch(`/api/chat/sessions/${sid}/question-answer`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ request_id: requestId, answer: answer || '',
                             selected: selected || [] }),
    });
    if (!r.ok) throw new Error('answerQuestion ' + r.status + ' ' + (await r.text()));
    return r.json();
  },
  // 该会话是否有待回答的提问（刷新/晚打开时补渲染问题卡）
  async pending(sid) {
    try {
      const r = await fetch(`/api/chat/sessions/${sid}/pending`);
      if (!r.ok) return { question: null };
      return r.json();
    } catch (e) { return { question: null }; }
  },
  async listAssets(params) {
    const qs = new URLSearchParams();
    Object.entries(params || {}).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== '') qs.set(k, v);
    });
    const r = await fetch('/api/assets?' + qs.toString());
    if (!r.ok) throw new Error('listAssets ' + r.status);
    return r.json();
  },
  async patchAsset(id, body) {
    const r = await fetch(`/api/assets/${encodeURIComponent(id)}`, {
      method: 'PATCH', headers: { 'content-type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    if (!r.ok) throw new Error('patchAsset ' + r.status);
    return r.json();
  },
  async deleteAsset(id) {
    const r = await fetch(`/api/assets/${encodeURIComponent(id)}`, { method: 'DELETE' });
    if (!r.ok) throw new Error('deleteAsset ' + r.status);
    return r.json();
  },
  // 挂到正在执行的 turn 上（服务端先补历史事件，再实时转发）
  async attachStream(sid, onPacket, signal) {
    const resp = await fetch(`/api/chat/sessions/${sid}/stream`,
                             { headers: { accept: 'application/x-ndjson' }, signal });
    if (!resp.ok || !resp.body) throw new Error('attach ' + resp.status);
    const reader = resp.body.getReader();
    const dec = new TextDecoder();
    let buf = '';
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let idx;
      while ((idx = buf.indexOf('\n')) !== -1) {
        const line = buf.slice(0, idx); buf = buf.slice(idx + 1);
        if (!line.trim()) continue;
        try { onPacket(JSON.parse(line)); } catch (err) { console.warn('bad ndjson', err); }
      }
    }
  },
  async respondToolConfirm(sid, requestId, approved, feedback) {
    const r = await fetch(`/api/chat/sessions/${sid}/tool-confirm`, {
      method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ request_id: requestId, approved: !!approved,
                             feedback: feedback || '' }),
    });
    if (!r.ok) throw new Error('toolConfirm ' + r.status + ' ' + (await r.text()));
    return r.json();
  },
  async cancelTurn(sid) {
    const r = await fetch(`/api/chat/sessions/${sid}/cancel`, { method: 'POST' });
    if (!r.ok) throw new Error('cancelTurn ' + r.status + ' ' + (await r.text()));
    return r.json();
  },
};

async function sendMessageStream(sid, text, llmModel, onPacket) {
  const resp = await fetch(`/api/chat/sessions/${sid}/messages`, {
    method: 'POST', headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ text, llm_model: llmModel || null }),
  });
  if (!resp.ok || !resp.body) {
    throw new Error('sendMessage ' + resp.status + ' ' + (await resp.text()));
  }
  const reader = resp.body.getReader();
  const dec = new TextDecoder();
  let buf = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf('\n')) !== -1) {
      const line = buf.slice(0, idx);
      buf = buf.slice(idx + 1);
      if (!line.trim()) continue;
      try { onPacket(JSON.parse(line)); }
      catch (err) { console.warn('bad ndjson line:', line, err); }
    }
  }
}

const el = {
  status: document.getElementById('status'),
  userName: document.getElementById('userName'),
  sessionList: document.getElementById('sessionList'),
  btnNewSession: document.getElementById('btnNewSession'),
  sidebarSearch: document.getElementById('sidebarSearch'),
  // chat view
  sessionTitle: document.getElementById('sessionTitle'),
  sessionMeta: document.getElementById('sessionMeta'),
  messages: document.getElementById('messages'),
  form: document.getElementById('chatForm'),
  input: document.getElementById('input'),           // contenteditable div
  sendBtn: document.getElementById('sendBtn'),
  llmPicker: document.getElementById('llmPicker'),
  llmPickerFooter: document.getElementById('llmPickerFooter'),
  imagePicker: document.getElementById('imagePicker'),
  videoPicker: document.getElementById('videoPicker'),
  autoModeSelect: document.getElementById('autoModeSelect'),
  // chat floater controls
  chatFloater: document.getElementById('chatFloater'),
  chatFloaterResize: document.getElementById('chatFloaterResize'),
  chatCollapsedPill: document.getElementById('chatCollapsedPill'),
  pillTitle: document.getElementById('pillTitle'),
  btnChatCollapse: document.getElementById('btnChatCollapse'),
  btnChatExpand: document.getElementById('btnChatExpand'),
  btnChatNew: document.getElementById('btnChatNew'),
  btnChatHistory: document.getElementById('btnChatHistory'),
  btnChatShare: document.getElementById('btnChatShare'),
  // canvas
  canvasStage: document.getElementById('canvasStage'),
  canvasEmpty: document.getElementById('canvasEmpty'),
  // task list + status bar
  taskListCard: document.getElementById('taskListCard'),
  taskListHead: document.getElementById('taskListHead'),
  taskListItems: document.getElementById('taskListItems'),
  generationStatusBar: document.getElementById('generationStatusBar'),
  statusShimmer: document.getElementById('statusShimmer'),
  statusElapsed: document.getElementById('statusElapsed'),
  // artifact placeholder（已迁走但保留 ID 兼容老代码）
  artifactEmpty: document.getElementById('artifactEmpty'),
  artifactCard: document.getElementById('artifactCard'),
  artifactImg: document.getElementById('artifactImg'),
  artifactUrl: document.getElementById('artifactUrl'),
  mpsUrl: document.getElementById('mpsUrl'),
  artifactPrompt: document.getElementById('artifactPrompt'),
  // landing (home view)
  landingForm: document.getElementById('landingForm'),
  landingInput: document.getElementById('landingInput'),
  landingLlm: document.getElementById('landingLlm'),
  landingImage: document.getElementById('landingImage'),
  landingVideo: document.getElementById('landingVideo'),
  categoryChips: document.getElementById('categoryChips'),
  // skill market
  skillGrid: document.getElementById('skillGrid'),
  // tool views
  trendInput: document.getElementById('trendInput'),
  btnTrendGo: document.getElementById('btnTrendGo'),
  productInput: document.getElementById('productInput'),
  btnProductGo: document.getElementById('btnProductGo'),
  // modal
  modal: document.getElementById('newSessionModal'),
  newTitle: document.getElementById('newTitle'),
  newLlm: document.getElementById('newLlm'),
  newImage: document.getElementById('newImage'),
  newVideo: document.getElementById('newVideo'),
  newSkillList: document.getElementById('newSkillList'),
  btnModalCancel: document.getElementById('btnModalCancel'),
  btnModalConfirm: document.getElementById('btnModalConfirm'),
  // 媒体生成确认卡
  toolConfirmCard: document.getElementById('toolConfirmCard'),
  toolConfirmTitle: document.getElementById('toolConfirmTitle'),
  tcModel: document.getElementById('tcModel'),
  tcVisionChip: document.getElementById('tcVisionChip'),
  tcVision: document.getElementById('tcVision'),
  tcTask: document.getElementById('tcTask'),
  tcRefs: document.getElementById('tcRefs'),
  tcPrompt: document.getElementById('tcPrompt'),
  tcFeedback: document.getElementById('tcFeedback'),
  btnToolConfirmCancel: document.getElementById('btnToolConfirmCancel'),
  btnToolConfirmOk: document.getElementById('btnToolConfirmOk'),
};

// ────────── contenteditable 输入辅助 ──────────
function getInputText() { return (el.input?.textContent || '').trim(); }
function setInputText(s) { if (el.input) el.input.textContent = s || ''; updateSendButtonState(); }
function updateSendButtonState() {
  if (!el.sendBtn) return;
  const has = getInputText().length > 0;
  const requesting = el.sendBtn.dataset.requesting === '1';
  el.sendBtn.dataset.state = requesting ? 'requesting' : (has ? 'has-content' : 'idle');
  // requesting 时按钮显示方块，点击 = 中断当前任务
  el.sendBtn.title = requesting ? '中断当前任务' : '发送';
  const hint = document.getElementById('chatQueueHint');
  if (hint) {
    const busy = !!currentTurn() || state.serverRunning.has(state.currentSid);
    hint.hidden = !(busy && has);
  }
}

// ====== state ======
const CURRENT_USER_ID = 'default';
const LS_SID_KEY = `adcreativebuddy:currentSessionId:${CURRENT_USER_ID}`;
function rememberSession(sid) { try { if (sid) localStorage.setItem(LS_SID_KEY, sid); } catch (e) {} }
function forgetSession() { try { localStorage.removeItem(LS_SID_KEY); } catch (e) {} }
function rememberedSession() { try { return localStorage.getItem(LS_SID_KEY); } catch (e) { return null; } }

const state = {
  modelsData: null, skillsData: null, subagentsData: null,
  sessions: [], currentSid: null, lastIdx: -1,
  currentView: 'home',
  // 新建会话时预选的 skill 白名单（点卡片进 chat 时用）
  pendingAllowedSkills: null,
  // 等待用户确认的媒体生成工具调用（tool_confirm_request 的 detail）
  pendingToolConfirm: null,
  // 输入框待发送附件（上传后进入预览条，发送时拼进消息）
  attachments: { landing: [], chat: [] },
  // 发送时使用、但不在输入框里展示的完整文本（附件 URL 等由后端消费）
  pendingSendText: null,
  // 时间展示：本轮提问时刻 / 上一条用户消息时刻（阶段与助手的「+Xs」基准）
  lastUserTs: 0,
  turnStartTs: 0,
  // 运行中消息队列：A 排队发送 / B 立即中断发送（sid → items）
  chatQueues: new Map(),
  queueFlushing: new Set(),
  queueHold: new Set(),
  queueInterruptId: '',
  // ── 并行会话：每个会话各自一份运行态（sid → { bubble, startedAt }）──
  // 切到别的会话时，这里的 bubble 仍持有 DOM 引用，切回来直接挂回消息列表。
  runningTurns: new Map(),
  // 服务端返回的「正在后台执行」会话集合（刷新页面后仍能显示执行中状态）
  serverRunning: new Set(),
  // 切走期间产生的确认卡/提问卡，回到该会话时补渲染
  pendingCards: new Map(),
  // ── 批次进度兜底轮询（见 startProgressPoll）──
  progressPoll: null,        // setInterval 句柄
  progressPollBatch: '',     // 当前轮询的批次号（幂等用）
  _quickChain: Promise.resolve(),
  // 消息区是否「粘在底部」：用户手动往上翻时置 false，回到底部附近恢复 true；
  // 只有粘底时才自动滚动，避免看历史时被新事件强行拉回最下方。
  stickToBottom: true,
  // ── 创作资产 ──
  assets: {
    items: [], total: 0, offset: 0, limit: 24, kind: 'all', q: '',
    source: '', user: '', loading: false, loaded: false, seq: 0, canManage: false,
    showHidden: false,
  },
  // 图片制作通用表单当前 skill
  studioSkill: null,
};

// ── 消息区滚动控制 ────────────────────────────────────────────
const SCROLL_STICK_PX = 80;
function messagesNearBottom() {
  const box = el.messages;
  if (!box) return true;
  return box.scrollHeight - box.scrollTop - box.clientHeight <= SCROLL_STICK_PX;
}
function scrollMessagesToBottom(force) {
  const box = el.messages;
  if (!box) return;
  if (!force && !state.stickToBottom) return;
  box.scrollTop = box.scrollHeight;
}
if (el.messages) {
  el.messages.addEventListener('scroll', () => {
    state.stickToBottom = messagesNearBottom();
  }, { passive: true });
}

// ── 并行会话辅助 ──────────────────────────────────────────────
function turnOf(sid) { return sid ? (state.runningTurns.get(sid) || null) : null; }
function currentTurn() { return turnOf(state.currentSid); }
function isRunningElsewhere(sid) {
  for (const k of state.runningTurns.keys()) if (k !== sid) return true;
  return false;
}

// 把「当前会话是否在跑」同步到 UI：发送按钮方块/输入禁用/状态条/侧栏运行标记
function syncTurnUi() {
  const t = currentTurn();
  const remote = !t && state.serverRunning.has(state.currentSid);   // 刷新前就在跑
  const busy = !!t || remote;
  if (el.sendBtn) el.sendBtn.dataset.requesting = busy ? '1' : '0';
  // 会话运行中仍允许编辑/删除草稿；发送由 submit 事件里的 currentTurn() 守卫拦截。
  if (el.input) el.input.setAttribute('contenteditable', 'true');
  updateSendButtonState();
  if (busy) {
    showGenerationStatusBar();
    if (el.statusShimmer) {
      el.statusShimmer.textContent = remote
        ? '正在后台执行…（本页刚打开，新输出会实时到达）'
        : '正在执行…（可去别的会话并行）';
    }
    if (el.statusElapsed) {
      el.statusElapsed.textContent = t
        ? `${Math.round((Date.now() - t.startedAt) / 1000)}s` : '';
    }
  } else {
    hideGenerationStatusBar();
  }
  renderChatQueue();
  const qHint = document.getElementById('chatQueueHint');
  if (qHint) qHint.hidden = !(busy && getInputText().length > 0);
  if (!busy && state.currentSid) {
    const q = state.chatQueues.get(state.currentSid) || [];
    if (q.length && !state.queueFlushing.has(state.currentSid)
        && !state.queueHold.has(state.currentSid)) {
      setTimeout(() => flushChatQueue(state.currentSid), 50);
    }
  }
  renderSessionList();
}

// ── 运行中消息队列（A 排队发送 + B 立即中断发送）────────────────
const CHAT_QUEUE_LS = 'wbt:chatQueues';
let _chatQueueStoreLoaded = false;

function _loadChatQueueStore() {
  if (_chatQueueStoreLoaded) return;
  _chatQueueStoreLoaded = true;
  try {
    const raw = JSON.parse(localStorage.getItem(CHAT_QUEUE_LS) || '{}');
    if (raw && typeof raw === 'object') {
      Object.entries(raw).forEach(([sid, items]) => {
        if (!Array.isArray(items) || !items.length) return;
        const clean = items.filter(it => it && typeof it.text === 'string' && it.text.trim())
          .slice(-20).map(it => ({ ...it, status: 'queued' }));
        if (clean.length) state.chatQueues.set(sid, clean);
      });
    }
  } catch (_) { /* 隐私模式 / 配置损坏时忽略 */ }
}
function _saveChatQueueStore() {
  try {
    const out = {};
    state.chatQueues.forEach((items, sid) => {
      if (items && items.length) out[sid] = items.slice(-20).map(it => ({
        id: it.id, text: it.text, display: it.display || it.text,
        model: it.model || '', created_at: it.created_at || 0, status: 'queued',
      }));
    });
    localStorage.setItem(CHAT_QUEUE_LS, JSON.stringify(out));
  } catch (_) { /* 隐私模式忽略 */ }
}
function chatQueueFor(sid) {
  _loadChatQueueStore();
  if (!sid) return [];
  return state.chatQueues.get(sid) || [];
}
function enqueueChatMessage(text, sid, model) {
  if (!sid || !text || !String(text).trim()) return null;
  _loadChatQueueStore();
  const q = state.chatQueues.get(sid) || [];
  const item = {
    id: 'cq-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7),
    text: String(text),
    display: visibleMessageText(String(text)) || String(text),
    model: model || '',
    created_at: Date.now() / 1000,
    status: 'queued',
  };
  q.push(item);
  while (q.length > 20) q.shift();
  state.chatQueues.set(sid, q);
  _saveChatQueueStore();
  renderChatQueue();
  showToast('已加入发送队列，当前任务结束后自动发送');
  return item;
}
function renderChatQueue() {
  _loadChatQueueStore();
  const bar = document.getElementById('chatQueueBar');
  const list = document.getElementById('chatQueueList');
  const title = document.getElementById('chatQueueTitle');
  const sub = document.getElementById('chatQueueSub');
  if (!bar || !list) return;
  const sid = state.currentSid;
  const q = chatQueueFor(sid);
  bar.hidden = q.length === 0;
  if (!q.length) { list.innerHTML = ''; return; }
  const busy = !!currentTurn() || state.serverRunning.has(sid);
  if (title) title.textContent = `待发送 ${q.length} 条`;
  if (sub) sub.textContent = state.queueInterruptId
    ? '正在中断当前任务…'
    : (busy ? '当前任务结束后自动发送' : '现在可以发送');
  list.innerHTML = q.map(it => {
    const interrupting = it.id === state.queueInterruptId || it.status === 'interrupting';
    return `<div class="chat-queue-item${interrupting ? ' is-interrupting' : ''}" data-cq-id="${escapeAttr(it.id)}">
      <span class="cq-text" title="${escapeAttr(it.display || it.text)}">${escapeHtml(it.display || it.text)}</span>
      <span class="cq-actions">
        <button type="button" data-cq-now="${escapeAttr(it.id)}" title="${busy ? '中断当前任务并立即发送' : '立即发送'}" ${interrupting ? 'disabled' : ''}>${interrupting ? '中断中…' : '立即发送'}</button>
        <button type="button" data-cq-del="${escapeAttr(it.id)}" title="从队列移除" ${interrupting ? 'disabled' : ''}>×</button>
      </span>
    </div>`;
  }).join('');
}
function removeQueuedMessage(id) {
  const sid = state.currentSid;
  const q = state.chatQueues.get(sid) || [];
  const next = q.filter(it => it.id !== id);
  if (next.length) state.chatQueues.set(sid, next); else state.chatQueues.delete(sid);
  _saveChatQueueStore();
  renderChatQueue();
}
function waitForTurnIdle(sid, timeoutMs) {
  return new Promise(resolve => {
    const started = Date.now();
    const tick = () => {
      if (!turnOf(sid) && !state.serverRunning.has(sid)) return resolve(true);
      if (Date.now() - started > (timeoutMs || 60000)) return resolve(false);
      setTimeout(tick, 300);
    };
    tick();
  });
}
async function interruptAndSendQueued(id) {
  const sid = state.currentSid;
  const q = state.chatQueues.get(sid) || [];
  const item = q.find(it => it.id === id);
  if (!item || state.queueInterruptId) return;
  const busy = !!currentTurn() || state.serverRunning.has(sid);
  if (!busy) {
    state.chatQueues.set(sid, [item, ...q.filter(it => it.id !== id)]);
    _saveChatQueueStore();
    renderChatQueue();
    flushChatQueue(sid);
    return;
  }
  state.queueHold.add(sid);
  state.queueInterruptId = id;
  item.status = 'interrupting';
  renderChatQueue();
  let ready = false;
  try {
    await api.cancelTurn(sid);
    const idle = await waitForTurnIdle(sid, 60000);
    if (!idle) throw new Error('等待当前任务中断超时');
    const now = state.chatQueues.get(sid) || [];
    const hit = now.find(it => it.id === id);
    if (hit) {
      hit.status = 'queued';
      state.chatQueues.set(sid, [hit, ...now.filter(it => it.id !== id)]);
      _saveChatQueueStore();
    }
    ready = true;
  } catch (err) {
    item.status = 'queued';
    showToast('立即发送失败：' + (err.message || err));
  } finally {
    state.queueHold.delete(sid);
    state.queueInterruptId = '';
    renderChatQueue();
    if (ready) flushChatQueue(sid);
  }
}
async function flushChatQueue(sid) {
  sid = sid || state.currentSid;
  if (!sid || sid !== state.currentSid) return;
  if (state.queueFlushing.has(sid) || state.queueHold.has(sid)
      || currentTurn() || state.serverRunning.has(sid)) return;
  const q = state.chatQueues.get(sid) || [];
  if (!q.length) { renderChatQueue(); return; }
  const item = q.shift();
  if (q.length) state.chatQueues.set(sid, q); else state.chatQueues.delete(sid);
  _saveChatQueueStore();
  renderChatQueue();
  state.queueFlushing.add(sid);
  try {
    await startChatTurn(item.text, { pickedModel: item.model, turnSid: sid });
  } finally {
    state.queueFlushing.delete(sid);
    renderChatQueue();
    if ((state.chatQueues.get(sid) || []).length) {
      setTimeout(() => flushChatQueue(sid), 120);
    }
  }
}
function bindChatQueueUi() {
  const list = document.getElementById('chatQueueList');
  if (!list || list.dataset.bound === '1') return;
  list.dataset.bound = '1';
  list.addEventListener('click', (e) => {
    const del = e.target.closest('[data-cq-del]');
    if (del) { e.preventDefault(); removeQueuedMessage(del.dataset.cqDel); return; }
    const now = e.target.closest('[data-cq-now]');
    if (now) { e.preventDefault(); interruptAndSendQueued(now.dataset.cqNow); }
  });
}

function queueCard(sid, card) {
  if (!sid) return;
  const arr = state.pendingCards.get(sid) || [];
  arr.push(card);
  state.pendingCards.set(sid, arr);
}

function flushCards(sid) {
  const arr = state.pendingCards.get(sid) || [];
  state.pendingCards.delete(sid);
  for (const c of arr) {
    if (c.type === 'confirm') showToolConfirm(c.detail);
    else if (c.type === 'question') showUserQuestion(c.detail, null);
  }
}

// ====== VIEW 路由 ======
function switchView(viewName) {
  state.currentView = viewName;
  // 切 view
  document.querySelectorAll('.view').forEach(v => {
    v.hidden = (v.dataset.view !== viewName);
  });
  // 侧栏高亮（详情/表单页归到所属菜单）
  const navAlias = {
    'skill-detail': 'skill-market',
    'playable-form': 'studio-playable',
    'interactive-form': 'studio-playable',
    'image-single-form': 'studio-image',
    'image-grid-form': 'studio-image',
    'image-skill-form': 'studio-image',
    'persona-nine-form': 'studio-image',
    'playable-derive-form': 'studio-playable',
  };
  const activeNav = navAlias[viewName] || viewName;
  document.querySelectorAll('.nav-item').forEach(n => {
    if (n.dataset.navSecondary) return;   // Studio 区快捷入口不参与高亮，避免两个菜单同时 active
    n.classList.toggle('active', n.dataset.view === activeNav);
  });
  // 刷新动态内容
  if (viewName === 'skill-market') {
    renderSkillGrid();   // 缓存即时渲染
    refreshSkillsData().then(() => renderSkillGrid());  // 后台拉最新后重画（介绍/增删即时反映）
  }
  if (viewName === 'studio-image') {
    renderStudioImageSkills();
    if (!state.skillsData) refreshSkillsData().then(renderStudioImageSkills);
  }
  if (viewName === 'assets') {
    loadAssets(true);
  }
  if (viewName === 'trend') {
    // 延后一帧：切视图时 DOM 刚解除 hidden，同步读取尺寸/子元素可能还没就绪。
    // 用 typeof 探测：initHotspotRadar 及其依赖的 hsBound/hsInited 都在文件后半段
    // 用 let 声明，如果切视图发生在脚本解析完成之前，直接调用会踩 TDZ
    // （Cannot access 'hsBound' before initialization）。
    setTimeout(() => {
      if (typeof initHotspotRadar !== 'function') return;
      try {
        const p = initHotspotRadar();
        if (p && typeof p.catch === 'function') {
          p.catch(err => {
            console.warn('hotspot radar init failed:', err);
            const list = document.getElementById('hsList');
            if (list) list.innerHTML = `<div class="db-empty db-err">热点面板加载失败：${err.message}</div>`;
          });
        }
      } catch (err) {
        console.warn('hotspot radar init failed:', err);
        const list = document.getElementById('hsList');
        if (list) list.innerHTML = `<div class="db-empty db-err">热点面板加载失败：${err.message}</div>`;
      }
      // 数据链路默认收起，展开时才拉数据（见 #dbExpand 委托），这里不再预取
    }, 0);
  }
  // chat：滚底；若当前会话还在跑，把实时输出挂回来（离开过页面也能继续看进度）
  if (viewName === 'chat') {
    state.stickToBottom = true;
    restoreLiveTurn();
    scrollMessagesToBottom(true);
  }
}

// 爆点解析结果弹窗：关闭 / 点遮罩关闭。
document.addEventListener('click', (e) => {
  if (e.target.closest('#hsDocModalClose')) {
    hsState.activeInsight = '';
    hsCloseDocModal();
    return;
  }
  // 点遮罩（面板之外）也关闭
  if (e.target.id === 'hsDocModal') {
    hsState.activeInsight = '';
    hsCloseDocModal();
  }
});

// 侧栏点击
document.addEventListener('click', (e) => {
  const nav = e.target.closest('.nav-item[data-view]');
  if (nav) {
    e.preventDefault();
    const v = nav.dataset.view;
    // 只读分享页点菜单 → 退出只读模式（清 token / 恢复 UI）后正常跳转
    if (document.body.classList.contains('share-readonly')) {
      exitShareMode().then(() => switchView(v));
      return;
    }
    switchView(v);
    return;
  }
  const chip = e.target.closest('.cat-chip[data-view]');
  if (chip) {
    e.preventDefault();
    if (document.body.classList.contains('share-readonly')) {
      exitShareMode().then(() => switchView(chip.dataset.view));
      return;
    }
    switchView(chip.dataset.view);
    return;
  }
});




// ====== 热点雷达（对齐 DR RadarPage：筛选轨 + 热榜流 + 事件洞察）======
const hsState = {
  date: '',
  events: [],
  metrics: {},
  status: '',
  selectedId: '',
  // 筛选（与 DR 同语义）
  minHeat: 0,
  levels: [],
  onlyBorrowable: true,
  query: '',
  sourceFilter: '',      // 按来源筛选（DR SourceFilterBar 同语义）
  sources: [],           // [{source, count}] 当日来源分布
  mode: 'hotspot',       // hotspot | ecom | trend（对应 DR RadarModeSwitch）
  mapByEvent: {},        // event_id → {matches, route, status}
  mapMeta: null,         // category_map_manifest
  ecom: {
    platform: 'all', date: '', dates: [], items: [], platforms: {}, metrics: {},
    manifest: {}, degraded: [], degradedCategories: [], groups: {},
    query: '', minHeat: 0, group: '', selectedId: '', visible: 60, polling: false,
  },
  trend: {
    form: 2277, dir: 'rising', metric: 'ctr', days: 14, category: '', evidence: '',
    minImp: 0, featureKey: '', featureValue: '', items: [], summary: {},
    buckets: {}, categoryOptions: [], featureCoverage: 0, vlm: {}, features: {},
    seasonality: {}, libraryBaseline: {}, freshness: {}, policy: {}, status: null,
    visible: 30, selectedHash: '', auxGroup: '', auxItems: [], polling: false,
  },
  insights: [],          // 已生成的解析摘要
  insightById: {},       // insight_id → 全文（按需加载）
  activeInsight: '',     // 当前展开的 insight_id
};

// ── 来源语义层（移植自 DR web/src/lib/sources.ts）──
// 上游 source 是内部采集代号（weibo_search / om_predict …），直接展示像调试字段。
// 这里映射成「平台 + 榜单」的中文名 + 品牌色 + 字标，供胶囊按钮和徽标渲染。
const HS_SOURCES = {
  weibo_search:        { label: '微博热搜', color: '#E6162D', glyph: '微' },
  weibo_entertainment: { label: '微博文娱', color: '#E6162D', glyph: '微' },
  weibo_predict:       { label: '微博预测', color: '#E6162D', glyph: '微' },
  om_predict:          { label: '腾讯新闻', color: '#1478F0', glyph: '腾' },
  alg_article_predict: { label: '腾讯推荐', color: '#1478F0', glyph: '腾' },
  push:                { label: '新闻推送', color: '#1478F0', glyph: '推' },
  sports_predict:      { label: '体育热榜', color: '#1478F0', glyph: '体' },
  domainhot:           { label: '领域热榜', color: '#1478F0', glyph: '域' },
  weixin_predict:      { label: '微信热点', color: '#07C160', glyph: '微' },
  kuaishou:            { label: '快手热榜', color: '#FF5000', glyph: '快' },
  toutiao:             { label: '今日头条', color: '#F04142', glyph: '头' },
  toutiao_predict:     { label: '头条预测', color: '#F04142', glyph: '头' },
  baijia_predict:      { label: '百家号',   color: '#F04142', glyph: '百' },
  baidu_search:        { label: '百度热搜', color: '#2932E1', glyph: '百' },
  douyin:              { label: '抖音热榜', color: '#161823', glyph: '抖' },
  douyin_entertainment:{ label: '抖音娱乐', color: '#161823', glyph: '抖' },
  xiaohongshu:         { label: '小红书',   color: '#FF2442', glyph: '红' },
  bilibili:            { label: '哔哩哔哩', color: '#00A1D6', glyph: 'B' },
  white_list_media:    { label: '主流媒体', color: '#0E9488', glyph: '媒' },
  all_local_articles:  { label: '地方媒体', color: '#0E9488', glyph: '地' },
  cluster:             { label: '事件聚合', color: '#7C5CFF', glyph: '聚' },
  timeline_manual:     { label: '人工精选', color: '#64748B', glyph: '选' },
};
const HS_SOURCE_FALLBACK = { label: '其他来源', color: '#64748B', glyph: '?' };
function hsSourceMeta(code) {
  return HS_SOURCES[String(code || '').trim()] || HS_SOURCE_FALLBACK;
}
function hsSourceTag(code, size) {
  const m = hsSourceMeta(code);
  const px = size || 11;
  return `<span class="hs-srctag" style="background:${m.color};width:${px}px;height:${px}px;font-size:${Math.round(px*0.62)}px"
    title="来源：${hsEsc(m.label)}（${hsEsc(code)}）">${hsEsc(m.glyph)}</span>`;
}

// ── 阻断原因归一（与后端 hotspot_judge.canonical_block_reason 同表）──
// LLM 会自由命名，历史快照里同一个意思有多达 3 种写法；展示前统一。
const HS_REASON_LABEL = {
  no_commercial_scene: '无商业切口',
  compliance_redline: '合规红线',
  political_sensitive: '涉政敏感',
  political_military: '涉军涉政',
  negative_controversy: '负面争议',
  negative_news: '负面新闻',
  illegal_crime: '违法违规',
  financial_compliance: '金融合规',
  medical_compliance: '医疗合规',
  food_safety: '食品安全',
  minor_victim: '涉未成年人',
  low_confidence: '低置信',
  model_marked_not_borrowable: '模型判定不可借',
  other: '其他原因',
};
const HS_REASON_ALIASES = {
  politicalsensitivity: 'political_sensitive', political: 'political_sensitive',
  politicalmilitarysensitive: 'political_military', militarysensitive: 'political_military',
  militaryconflict: 'political_military', military: 'political_military',
  complianceredline: 'compliance_redline', complianceredline: 'compliance_redline',
  compliancerisk: 'compliance_redline',
  illegalactivity: 'illegal_crime', illegalviolation: 'illegal_crime',
  violationoflaw: 'illegal_crime', legalviolation: 'illegal_crime',
  negativelegal: 'illegal_crime', negativlegal: 'illegal_crime',
  crimeviolence: 'illegal_crime', civillitigation: 'illegal_crime',
  death: 'negative_news', deathnegative: 'negative_news', casualty: 'negative_news',
  casualtyaccident: 'negative_news', disastercasualty: 'negative_news',
  negativesentiment: 'negative_news', negativenews: 'negative_news',
  negativecontroversy: 'negative_controversy', controversy: 'negative_controversy',
  financialcompliancerisk: 'financial_compliance', financialredline: 'financial_compliance',
  medicalefficacy: 'medical_compliance', medicalrisk: 'medical_compliance',
  foodsafetyregulation: 'food_safety', lowconfidence: 'low_confidence',
  modelmarkednotborrowable: 'model_marked_not_borrowable',
  minorvictim: 'minor_victim',
};
function hsCanonicalReason(raw) {
  const text = String(raw || '').trim();
  if (!text) return 'other';
  if (HS_REASON_LABEL[text]) return text;
  const lower = text.toLowerCase();
  if (HS_REASON_LABEL[lower]) return lower;
  const compact = lower.replace(/[\s_\-/.，。；：、]+/g, '');
  if (HS_REASON_ALIASES[compact]) return HS_REASON_ALIASES[compact];
  for (const [alias, canon] of Object.entries(HS_REASON_ALIASES)) {
    if (compact.startsWith(alias) || alias.startsWith(compact)) return canon;
  }
  for (const [kw, canon] of [['涉政', 'political_sensitive'], ['涉军', 'political_military'],
    ['违法', 'illegal_crime'], ['犯罪', 'illegal_crime'], ['诈骗', 'illegal_crime'],
    ['医疗', 'medical_compliance'], ['食品', 'food_safety'], ['金融', 'financial_compliance'],
    ['事故', 'negative_news'], ['伤亡', 'negative_news'], ['灾难', 'negative_news'],
    ['负面', 'negative_controversy']]) {
    if (text.includes(kw)) return canon;
  }
  return 'other';
}
function hsCanonicalReasons(list) {
  const out = [];
  (Array.isArray(list) ? list : []).forEach(r => {
    const key = hsCanonicalReason(r);
    if (!out.includes(key)) out.push(key);
  });
  return out;
}
function hsReasonLabel(key) { return HS_REASON_LABEL[key] || key; }

function hsEsc(t) {
  return String(t == null ? '' : t).replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}
const hsPct = v => Math.round((Number(v) || 0) * 100);

// ── KPI 条：只在这一处展示统计数字 ──
function tiDateLabel(value) {
  const raw = String(value || '').trim();
  if (/^\d{8}$/.test(raw)) return `${Number(raw.slice(4, 6))}月${Number(raw.slice(6, 8))}日`;
  if (/^\d{4}-\d{2}-\d{2}/.test(raw)) {
    const d = raw.slice(5, 10).split('-');
    return `${Number(d[1])}月${Number(d[0])}日`;
  }
  return raw || '—';
}
function tiDateTimeLabel(value) {
  const raw = String(value || '').trim();
  if (/^\d{4}-\d{2}-\d{2}T/.test(raw)) {
    const d = new Date(raw);
    if (!Number.isNaN(d.getTime())) {
      return `${d.getMonth() + 1}月${d.getDate()}日 ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}`;
    }
  }
  return raw ? tiDateLabel(raw) : '—';
}
function tiTimeAgo(value) {
  const raw = String(value || '').trim();
  if (!raw) return '';
  let d;
  if (/^\d{8}$/.test(raw)) d = new Date(`${raw.slice(0,4)}-${raw.slice(4,6)}-${raw.slice(6,8)}T00:00:00+08:00`);
  else d = new Date(raw);
  if (Number.isNaN(d.getTime())) return '';
  const mins = Math.max(0, Math.round((Date.now() - d.getTime()) / 60000));
  if (mins < 60) return `${Math.max(1, mins)}分钟前`;
  const hours = Math.round(mins / 60);
  if (hours < 24) return `${hours}小时前`;
  const days = Math.round(hours / 24);
  return `${days}天前`;
}

const HS_NEEDS_JUDGE = new Set(['n_blocked', 'n_borrowable', 'n_mappings', 'n_categories']);

function hsRenderStatBand() {
  const m = hsState.metrics || {};
  const unjudged = Number(m.n_mapped_events ?? 0) === 0 && hsState.events.every(e => e.borrowable == null);
  const valueOrDash = (key) => unjudged && HS_NEEDS_JUDGE.has(key) ? '—' : (m[key] ?? '—');
  const cells = [
    { label: '今日热点', value: m.n_fetched ?? '—', aux: `去重后 ${m.n_deduped ?? '—'}`, cls: '' },
    { label: '可借势', value: valueOrDash('n_borrowable'), aux: '', cls: 'ok' },
    { label: '已阻断', value: valueOrDash('n_blocked'), aux: '', cls: 'bad' },
    { label: '映射类目', value: valueOrDash('n_mappings'), aux: '', cls: '' },
    { label: '覆盖类目', value: valueOrDash('n_categories'), aux: '', cls: '' },
  ];
  const host = document.getElementById('hsStatBand');
  if (!host) return;
  const stamp = tiDateTimeLabel((m.created_at || '').replace(' ', 'T'));
  host.innerHTML = `<div class="ti-kpi-head">
      <span>${hsEsc(tiDateLabel(hsState.date))} · 热点快照</span>
      <span class="ti-info" title="涉政 / 灾难 / 医疗功效 / 金融承诺等由确定性规则先行阻断，模型无权推翻。">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6"/><path d="M8 7.2v3.4M8 5.2h.01"/></svg>
      </span>
    </div>
    <div class="ti-kpi-grid">${cells.map(c => `<div class="ti-kpi-cell">
      <div class="ti-kpi-label">${hsEsc(c.label)}</div>
      <div class="ti-kpi-value ${c.cls}">${hsEsc(c.value)}</div>
      ${c.aux ? `<div class="ti-kpi-aux">${hsEsc(c.aux)}</div>` : ''}
    </div>`).join('')}</div>
    <div class="ti-kpi-foot">更新于 ${hsEsc(stamp)} · 热度仅用于排序，不代表投放效果</div>`;
}

// ── 筛选（与 DR RadarPage 的 filtered 同语义）──
function hsFiltered() {
  const q = hsState.query.trim();
  return hsState.events.filter(e => {
    if (hsPct(e.heat_percentile) < hsState.minHeat) return false;
    if (hsState.levels.length && !hsState.levels.includes(e.event_level)) return false;
    if (hsState.sourceFilter && (e.source || '') !== hsState.sourceFilter) return false;
    if (hsState.onlyBorrowable && e.borrowable !== true) return false;
    if (q) {
      const hay = `${e.title || ''} ${e.summary || ''} ${(e.keywords || []).join(' ')}`;
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function hsActiveEvent(rows) {
  return rows.find(e => e.event_id === hsState.selectedId) || rows[0] || null;
}

// ── 热榜流 ──
function hsRenderStream() {
  const rows = hsFiltered();
  const total = hsState.events.length;
  const active = hsActiveEvent(rows);
  const onlyB = hsState.onlyBorrowable;

  hsRenderSourceBar();
  const countEl = document.getElementById('hsResultCount');
  if (countEl) countEl.textContent = `${rows.length} 条`;
  const hint = document.getElementById('hsStreamHint');
  if (hint) hint.textContent = `${rows.length} 条 · 共 ${total} 条`;
  const badges = document.getElementById('hsBadges');
  if (badges) badges.innerHTML = '';

  const list = document.getElementById('hsList');
  if (!list) return;
  if (!rows.length) {
    const unjudged = hsState.events.length > 0 && hsState.events.every(e => e.borrowable == null);
    list.innerHTML = `<div class="ti-empty">没有符合筛选的事件<br><span>${
      unjudged ? '本日快照尚未完成判定。关闭「仅看可借势」可查看全部候选事件。'
        : onlyB ? '当前仅显示可借势事件；关闭「仅看可借势」查看待判定或阻断事件。'
          : '调整搜索词或热度档位后再试。'
    }</span></div>`;
    hsRenderInsight(null);
    return;
  }

  list.innerHTML = rows.map(e => {
    const heat = hsPct(e.heat_percentile);
    const blocked = e.borrowable === false;
    const pending = e.borrowable == null;
    const tag = blocked ? '<span class="ti-status bad">阻断</span>'
      : pending ? '<span class="ti-status warn">待判定</span>'
        : '<span class="ti-status ok">可借势</span>';
    const mapped = (hsState.mapByEvent[String(e.event_id)] || {}).matches || (e.categories || []);
    const meta = hsSourceMeta(e.source);
    const when = tiTimeAgo(e.event_time || e.updated_at || '');
    const sourceText = `${meta.label}${when ? ' · ' + when : ''}`;
    const keywords = (e.keywords || []).slice(0, 3)
      .map(k => `<span class="ti-chip">${hsEsc(k)}</span>`).join('');
    const mapText = e.borrowable === true
      ? (mapped.length ? `<span class="ti-map-count">映射 ${mapped.length} 个类目</span>`
        : (hsState.mapByEvent[String(e.event_id)] || {}).status === 'no_match'
          ? '<span class="ti-map-count muted">无匹配类目</span>' : '')
      : '';
    const ban = blocked
      ? '<svg class="ti-ban" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><circle cx="8" cy="8" r="6"/><path d="M4 12 12 4"/></svg>'
      : '';
    return `<article class="ti-hot-card${active && active.event_id === e.event_id ? ' active' : ''}${blocked ? ' blocked' : ''}"
        data-eid="${hsEsc(e.event_id)}" role="button" tabindex="0">
      <div class="ti-heat-col">
        <div class="ti-heat-num">${heat}</div>
        <div class="ti-heat-label">热度</div>
        <div class="ti-heat-bar"><i style="width:${Math.max(4, heat)}%"></i></div>
      </div>
      <div class="ti-hot-main">
        <div class="ti-hot-head">
          ${ban}<span class="ti-hot-title" title="${hsEsc(e.title)}">${hsEsc(e.title)}</span>
          ${tag}
          <span class="ti-hot-source">${hsEsc(sourceText)}</span>
        </div>
        <div class="ti-hot-sum">${hsEsc(e.summary || '')}</div>
        <div class="ti-hot-foot">
          <div class="ti-hot-chips">${keywords}</div>
          ${mapText}
        </div>
      </div>
    </article>`;
  }).join('');

  list.querySelectorAll('.ti-hot-card').forEach(card => {
    const pick = () => {
      hsState.selectedId = card.dataset.eid;
      hsRenderStream();
    };
    card.addEventListener('click', pick);
    card.addEventListener('keydown', ev => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); }
    });
  });
  hsRenderInsight(active);
}

// ── 雷达模式（对应 DR RadarModeSwitch）──
const HS_MODE_HINTS = {
  hotspot: '热点事件 · 可借势判定 · 类目映射',
  ecom: 'Amazon / 淘宝天猫 / 京东 · 仅作版式参考',
  trend: '内部 meta 投放序列 × 爆款库结构 · 观察性趋势',
};
// 主区标题随标签变化，让「爆款图片 / 爆款趋势」不再顶着「热点雷达」的标题
const HS_MODE_TITLES = {
  hotspot: ['热点雷达', '涉政 / 灾难 / 医疗功效 / 金融承诺由确定性规则先行阻断，模型无权推翻。'],
  ecom: ['爆款图片', '三平台当日 top 爆款图，按品类与热度对照；图片仅作参考，不参与生成。'],
  trend: ['爆款趋势', '内部投放序列的上升 / 衰退榜，带 VLM 归因与爆款库对照；归因是观察性的，不是因果。'],
};
function tiUpdateHeaderStuck() {
  const view = document.querySelector('.view-trend');
  const header = document.querySelector('.view-trend .ti-header');
  if (!view || !header) return;
  header.classList.toggle('is-stuck', view.scrollTop > 8);
}
const _tiViewEl = document.querySelector('.view-trend');
if (_tiViewEl) _tiViewEl.addEventListener('scroll', tiUpdateHeaderStuck, { passive: true });

function hsRenderMode() {
  const hint = document.getElementById('hsModeHint');
  if (hint) hint.textContent = HS_MODE_HINTS[hsState.mode] || '';
  const [title, desc] = HS_MODE_TITLES[hsState.mode] || HS_MODE_TITLES.hotspot;
  const titleEl = document.getElementById('hsMainTitle');
  const descEl = document.getElementById('hsMainDesc');
  if (titleEl) titleEl.textContent = title;
  if (descEl) descEl.textContent = desc;
  // 标签栏只做状态指示（切换入口在顶部三张卡）
  const nameEl = document.getElementById('hsModeName');
  if (nameEl) nameEl.textContent = title;
  // 入口卡高亮当前标签
  document.querySelectorAll('.trend-entry[data-radar-mode]').forEach(card => {
    card.classList.toggle('on', card.dataset.radarMode === hsState.mode);
  });
  // 只有热点模式有数据面板；另两个模式显示"未迁移"占位
  const stats = document.getElementById('hsStatBand');
  const layout = document.querySelector('.hs-layout');
  const filterBar = document.getElementById('hsFilterBar');
  const actions = document.querySelector('.hs-actions');
  const ecomPanel = document.getElementById('hsEcomPanel');
  const trendPanel = document.getElementById('hsTrendPanel');
  const body = document.getElementById('hsModeBody');
  if (body) body.hidden = true;   // 不再用占位
  const isHotspot = hsState.mode === 'hotspot';
  // 页头日期只筛选热点快照。爆款图片有自己的日期，爆款趋势按期数筛选。
  const hsDate = document.getElementById('hsDate');
  const hsDateShell = hsDate ? (hsDate.closest('.cb-select') || hsDate) : null;
  if (hsDateShell) hsDateShell.hidden = !isHotspot;
  if (stats) stats.hidden = !isHotspot;
  if (layout) layout.hidden = !isHotspot;
  if (filterBar) filterBar.hidden = !isHotspot;
  if (actions) actions.hidden = !isHotspot;
  if (ecomPanel) ecomPanel.hidden = hsState.mode !== 'ecom';
  if (trendPanel) trendPanel.hidden = hsState.mode !== 'trend';
  // 只在面板还没有数据时加载。切回页面时复用缓存，避免每次进入都重新请求、
  // 列表先清空再渲染造成的闪烁；用户仍可通过刷新按钮主动更新。
  if (hsState.mode === 'ecom') {
    const grid = document.getElementById('ecGrid');
    const pending = grid && !grid.querySelector('.ec-card, .ti-skeleton-card');
    if ((hsState.ecom.items || []).length && pending) ecRenderAll();
    else if (!(hsState.ecom.items || []).length) {
      setTimeout(() => ecInit().catch(e => console.error('[ecom]', e)), 0);
    }
  }
  if (hsState.mode === 'trend' && !(hsState.trend.items || []).length && !hsState.trend.polling) {
    setTimeout(() => trInit({ autoBuild: true }).catch(e => console.error('[trend]', e)), 0);
  }
  const view = document.querySelector('.view-trend');
  if (view) view.scrollTop = 0;
  window.scrollTo(0, 0);
  setTimeout(() => {
    const v = document.querySelector('.view-trend');
    if (v) v.scrollTop = 0;
  }, 0);
  // 三块都有数据后刷新页头统计（爆款图与趋势是懒加载，切换后才知道数字）
  if (hsState.mode !== 'hotspot') setTimeout(() => hsRenderHeroStats(), 1200);
}

// ── 爆款图片（ecom，对齐 DR EcomRadar）──
const EC_PLATFORM_LABEL = { amazon: 'Amazon', taobao: '淘宝/天猫', jd: '京东' };
const EC_PLATFORM_COLOR = { amazon: '#FF9900', taobao: '#FF5000', jd: '#E1251B' };

function ecEsc(t) { return hsEsc(t); }

function ecMediaSrc(row, kind) {
  const image = (row.images || [])[0] || {};
  const rel = image.file || image.url || row.image_url || '';
  if (!rel) return '';
  const route = kind === 'full' ? 'image' : 'thumb';
  return `/api/hotspot/ecom/${route}?platform=${encodeURIComponent(row.platform || 'amazon')}`
    + `&date=${encodeURIComponent(hsState.ecom.date)}&path=${encodeURIComponent(rel)}`;
}

function ecSkeletonHtml() {
  return Array.from({ length: 6 }).map(() =>
    '<div class="ti-skeleton-card" style="padding:0;overflow:hidden"><div class="ti-skeleton" style="height:220px;border-radius:0"></div><div style="padding:12px"><div class="ti-skeleton" style="width:86%"></div><div class="ti-skeleton" style="width:55%;margin-top:8px"></div></div></div>'
  ).join('');
}

async function ecLoadDates() {
  const st = hsState.ecom;
  const dr = await fetch('/api/hotspot/ecom/dates', { cache: 'no-store' });
  const dd = await dr.json();
  const dates = dd.dates || [];
  st.dates = dates;
  const sel = document.getElementById('ecDate');
  if (sel && dates.length) {
    if (!st.date) st.date = dates[0];
    sel.innerHTML = dates.map(d =>
      `<option value="${d}"${d === st.date ? ' selected' : ''}>${tiDateLabel(d)}</option>`).join('');
  } else if (sel && !dates.length) {
    sel.innerHTML = '<option value="">无数据</option>';
  }
}

async function ecInit() {
  if (!document.getElementById('ecGrid')) return;
  // 日期接口不再挡住商品列表。骨架屏立刻出现，两个请求同时发出。
  if (!(hsState.ecom.items || []).length) {
    const grid = document.getElementById('ecGrid');
    if (grid) grid.innerHTML = ecSkeletonHtml();
  }
  await Promise.all([
    ecLoadDates().catch(() => {}),
    ecLoad(),
  ]);
}

async function ecLoad() {
  const grid = document.getElementById('ecGrid');
  if (!grid) return;
  const st = hsState.ecom;
  // 已有数据时保留旧卡片，等新数据返回后整体替换；只有首屏/换日期才显示骨架屏。
  if (!(st.items || []).length) grid.innerHTML = ecSkeletonHtml();
  try {
    const qs = new URLSearchParams({ limit: '1000', view: 'cards' });
    // 始终取全平台：平台切换在客户端过滤（见 ecFiltered）。
    // 之前把 platform 传给后端，返回的 items 就只剩该平台，
    // 于是「切换平台」看起来毫无变化，且其他平台的按钮会消失。
    if (st.date) qs.set('date', st.date);
    const r = await fetch(`/api/hotspot/ecom?${qs}`, { cache: 'no-store' });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(d.detail || `读取失败 HTTP ${r.status}`);
    }
    const d = await r.json();
    st.items = d.items || [];
    st.platforms = d.platforms || {};
    st.metrics = d.metrics || {};
    st.manifest = d.manifest || {};
    st.degraded = d.degraded || [];
    st.degradedCategories = d.degraded_categories || [];
    st.dates = d.dates_available || st.dates;
    st.date = d.date || st.date;
    ecRenderAll();
    // 页头统计里的「爆款图」数字，首次进入 ecom 面板后才拿得到
    if (typeof hsRenderHeroStats === 'function') hsRenderHeroStats();
  } catch (err) {
    grid.innerHTML = `<div class="db-empty db-err">${ecEsc(err.message)}</div>`;
  }
}

function ecFiltered() {
  const st = hsState.ecom;
  const q = (st.query || '').trim().toLowerCase();
  const platform = st.platform || 'all';
  return st.items.filter(row => {
    // 平台筛选：必须在这里生效。后端不再按平台裁剪返回集，
    // 否则切换平台时既看不到变化，其他平台按钮也会消失。
    if (platform !== 'all' && (row.platform || row.source_platform) !== platform) return false;
    if (st.group && row.group !== st.group) return false;
    if ((Number(row.heat_percentile) || 0) * 100 < st.minHeat) return false;
    if (q) {
      const shop = (row.item_meta || {}).shop || '';
      const hay = `${row.title || ''} ${row.group || ''} ${shop}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function ecRenderAll() {
  ecRenderMetricBand();
  ecRenderPlatforms();
  ecRenderGroups();
  ecRenderGrid();
  const label = document.getElementById('ecDateLabel');
  if (label) label.textContent = hsState.ecom.date || '—';
  const err = document.getElementById('ecError');
  if (err) err.textContent = '';
  // 降级提示
  const host = document.getElementById('ecDegraded');
  if (host) {
    const st = hsState.ecom;
    const bits = [];
    if (st.degraded.length) {
      bits.push(`平台降级：${st.degraded.map(p => EC_PLATFORM_LABEL[p] || p).join(' / ')}`);
    }
    if (st.degradedCategories.length) {
      bits.push(`类目解析降级 ${st.degradedCategories.length} 个，已跳过`);
    }
    const admin = Boolean(state.me && state.me.is_admin);
    host.hidden = !bits.length || !admin;
    host.innerHTML = bits.length && admin
      ? `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2 14 13H2L8 2Z"/><path d="M8 6v3M8 11.5h.01"/></svg>${ecEsc(bits.join('；'))}；其余数据仍可浏览。`
      : '';
  }
}

function ecRenderMetricBand() {
  const host = document.getElementById('ecMetricBand');
  if (!host) return;
  const st = hsState.ecom;
  const m = st.metrics || {};
  const cells = [
    { label: '商品', value: m.n_items ?? 0 },
    { label: '图片', value: m.n_images ?? 0 },
    { label: '类目', value: m.n_groups ?? 0 },
    { label: '平台', value: Object.keys(st.platforms || {}).length },
  ];
  host.innerHTML = `<div class="ti-kpi-grid">${cells.map(c => `<div class="ti-kpi-cell">
      <div class="ti-kpi-label">${ecEsc(c.label)}</div>
      <div class="ti-kpi-value">${ecEsc(c.value)}</div>
    </div>`).join('')}</div>`;
}

function ecRenderPlatforms() {
  const host = document.getElementById('ecPlatforms');
  if (!host) return;
  const st = hsState.ecom;
  const counts = st.platforms || {};
  const keys = ['all', 'amazon', 'taobao', 'jd'];
  host.innerHTML = keys.map(key => {
    const on = (st.platform || 'all') === key;
    const count = key === 'all' ? st.items.length : (counts[key] || 0);
    const label = key === 'all' ? '全部' : (EC_PLATFORM_LABEL[key] || key);
    return `<button type="button" class="ec-pf ti-seg-btn${on ? ' on' : ''}" data-pf="${ecEsc(key)}">
      ${ecEsc(label)}<span>${count}</span></button>`;
  }).join('');
}

function ecRenderGroups() {
  const sel = document.getElementById('ecGroup');
  if (!sel) return;
  const st = hsState.ecom;
  const groups = Array.from(new Set(st.items.map(r => r.group).filter(Boolean))).sort();
  if (st.group && !groups.includes(st.group)) st.group = '';
  sel.innerHTML = ['<option value="">全部分组</option>']
    .concat(groups.map(g => `<option value="${ecEsc(g)}"${g === st.group ? ' selected' : ''}>${ecEsc(g)}</option>`))
    .join('');
}

function ecRenderGrid() {
  const grid = document.getElementById('ecGrid');
  if (!grid) return;
  const st = hsState.ecom;
  const rows = ecFiltered();
  const visible = rows.slice(0, st.visible);
  const hint = document.getElementById('ecStreamHint');
  if (hint) hint.textContent = `${rows.length} 条`;
  const more = document.getElementById('ecMore');
  if (more) more.hidden = rows.length <= visible.length;
  if (!st.items.length) {
    grid.innerHTML = `<div class="ti-empty">还没有爆款图缓存<br><span>首次采集会访问三个平台，约 5–6 分钟。</span></div>`;
    ecRenderInsight(null);
    return;
  }
  if (!rows.length) {
    grid.innerHTML = '<div class="ti-empty">没有符合筛选的商品</div>';
    ecRenderInsight(null);
    return;
  }
  const selected = visible.find(row => row.event_id === st.selectedId) || visible[0];
  if (selected) st.selectedId = selected.event_id;
  grid.innerHTML = visible.map((row) => {
    const src = ecMediaSrc(row, 'thumb');
    const heat = Math.round((Number(row.heat_percentile) || 0) * 100);
    const meta = row.item_meta || {};
    const rank = meta.rank;
    const on = row.event_id === st.selectedId;
    return `<article class="ec-card ti-product${on ? ' active' : ''}" data-eid="${ecEsc(row.event_id)}"
        role="button" tabindex="0">
      <div class="ti-product-thumb">
        ${src ? `<img src="${ecEsc(src)}" alt="${ecEsc(row.title)}" loading="lazy"
            onerror="this.classList.add('ec-imgbad');this.removeAttribute('src')">`
          : '<div class="ti-noimg">无图</div>'}
        <span class="ti-rank${Number(rank) > 0 && Number(rank) <= 3 ? ' top' : ''}">#${ecEsc(rank ?? '—')}</span>
      </div>
      <div class="ti-product-body">
        <div class="ti-product-title">${ecEsc(row.title || '（无标题）')}</div>
        <div class="ti-product-price">${meta.price ? ecEsc(meta.price) : '—'}
          ${meta.sales_text ? `<span>${ecEsc(meta.sales_text)}</span>` : ''}</div>
        <div class="ti-product-foot">
          <span>${ecEsc(EC_PLATFORM_LABEL[row.platform] || row.platform || '—')}</span>
          <span>热度 ${heat}</span>
        </div>
      </div>
    </article>`;
  }).join('');
  grid.querySelectorAll('.ec-card').forEach(card => {
    const pick = () => { st.selectedId = card.dataset.eid; ecRenderGrid(); };
    card.addEventListener('click', pick);
    card.addEventListener('keydown', ev => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); }
    });
  });
  ecRenderInsight(selected);
}

function ecRenderInsight(row) {
  const host = document.getElementById('ecInsightBody');
  if (!host) return;
  if (!row) {
    host.innerHTML = '<div class="ti-empty">点击左侧商品卡查看详情</div>';
    return;
  }
  const meta = row.item_meta || {};
  const src = ecMediaSrc(row, 'full');
  host.innerHTML = `
    ${src ? `<img class="ti-detail-img" src="${ecEsc(src)}" alt="${ecEsc(row.title)}" loading="lazy">` : ''}
    <div class="ti-detail-head">
      <h3 class="ti-detail-title-row">${ecEsc(row.title || '（无标题）')}</h3>
      <div class="ti-detail-meta">
        <span>${ecEsc(EC_PLATFORM_LABEL[row.platform] || row.platform || '—')}</span>
        <span>${ecEsc(row.group || '—')}</span>
        <span>榜单 #${ecEsc(meta.rank ?? '—')}</span>
      </div>
    </div>
    <div class="ti-detail-section">
      <div class="ti-kv"><span>价格</span><b>${ecEsc(meta.price || '—')}</b></div>
      <div class="ti-kv"><span>销量</span><b>${ecEsc(meta.sales_text || (meta.month_sales ? String(meta.month_sales) : '—'))}</b></div>
      <div class="ti-kv"><span>店铺</span><b>${ecEsc(meta.shop || '—')}</b></div>
      <div class="ti-kv"><span>热度</span><b>${Math.round((Number(row.heat_percentile) || 0) * 100)}</b></div>
    </div>
    ${row.url ? `<a class="ti-link" href="${ecEsc(row.url)}" target="_blank" rel="noopener noreferrer">查看商品页 ↗</a>` : ''}
    <div class="ti-detail-sticky">
      <button class="ti-primary-btn" id="ecUseProduct" type="button">
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m8 1.8 1.4 3.8L13.2 7l-3.8 1.4L8 12.2 6.6 8.4 2.8 7l3.8-1.4L8 1.8Z"/></svg>
        用这款商品做广告图
      </button>
    </div>`;
  const btn = document.getElementById('ecUseProduct');
  if (btn) btn.addEventListener('click', () => {
    const title = row.title || '';
    switchView('home');
    const input = document.getElementById('landingInput');
    if (input) {
      input.value = `用这款商品做广告图：${title}。请基于商品信息生成可直接投放的广告图。`;
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    }
  });
}

async function ecPull(platform) {
  const btn = document.getElementById('ecPull');
  const st = hsState.ecom;
  if (st.polling) return;
  st.polling = true;
  if (btn) { btn.disabled = true; btn.textContent = '采集中…'; }
  const pf = platform || 'all';
  try {
    const r = await fetch(`/api/hotspot/ecom/pull?platform=${encodeURIComponent(pf)}`
      + '&top=100&cap=6&force=true', { method: 'POST' });
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.detail || '提交失败');
    await ecPoll();
  } catch (err) {
    const box = document.getElementById('ecError');
    if (box) box.textContent = '采集失败：' + err.message;
  } finally {
    st.polling = false;
    if (btn) { btn.disabled = false; btn.textContent = '采集爆款图片'; }
  }
}

async function ecPoll() {
  const st = hsState.ecom;
  const wrap = document.getElementById('ecProgress');
  const bar = document.getElementById('ecProgressBar');
  const pct = document.getElementById('ecProgressPct');
  const stage = document.getElementById('ecProgressStage');
  if (wrap) wrap.hidden = false;
  for (let i = 0; i < 200; i += 1) {
    await new Promise(res => setTimeout(res, 3000));
    let job = {};
    try {
      const jr = await fetch('/api/hotspot/ecom/progress');
      if (jr.ok) {
        const jd = await jr.json();
        job = (jd.status === 'idle') ? {} : jd;
      }
    } catch (_) { /* 静默 */ }
    if (wrap) wrap.hidden = false;
    if (stage) stage.textContent = job.stage || `采集中…（${i * 3}s）`;
    if (pct) pct.textContent = job.percent != null ? `${Math.round(job.percent)}%` : '';
    if (bar) bar.style.width = `${Math.min(100, Number(job.percent) || 0)}%`;
    if (job.status === 'done') {
      if (wrap) wrap.hidden = true;
      st.date = job.date || st.date;
      await ecInit();
      return;
    }
    if (job.status === 'failed') {
      if (wrap) wrap.hidden = true;
      const box = document.getElementById('ecError');
      if (box) box.textContent = job.error || '采集失败';
      return;
    }
  }
  if (wrap) wrap.hidden = true;
}

// ── 趋势飙升（trend，对齐 DR TrendRadar）──
const TR_EVIDENCE_TONE = { A: 'ok', B: 'cyan', C: 'warn', X: 'neutral' };
const TR_REGIME_META = {
  accumulating: { label: '累加机制', tone: 'cyan', hint: '窗口内累加，可作差算日增' },
  sliding: { label: '滚动窗口', tone: 'warn', hint: '14 天滑动和，作差无意义' },
  unknown: { label: '机制未知', tone: 'neutral', hint: '' },
};
const TR_SERVING_META = {
  live: { label: '在投', tone: 'ok' },
  stopped: { label: '已停投', tone: 'bad' },
};
const TR_MATURITY_META = {
  observed: { label: '窗口已满', tone: 'neutral' },
  immature: { label: '窗口未满', tone: 'warn' },
};
const TR_EXPOSURE_META = {
  stable: { label: '曝光稳定', tone: 'ok' },
  small: { label: '规模偏小', tone: 'warn' },
  shrinking: { label: '曝光收缩', tone: 'bad' },
};
const TR_BUCKET_LABEL = {
  rising: '上升', falling: '下降', flat: '持平',
  collapsed: '疑似停投偏差', window: '窗口对比', excluded: '不可用',
};
const TR_METRIC_LABEL = { ctr: 'CTR', cvr: 'CVR', roi: 'GMV/消耗' };

function trPct(v, digits) { return v == null ? '—' : (Number(v) * 100).toFixed(digits ?? 2) + '%'; }
function trPp(v) {
  if (v == null) return '—';
  const n = Number(v);
  return `${n > 0 ? '+' : ''}${n.toFixed(2)}pp`;
}
function trSignedPct(v) {
  if (v == null) return '—';
  const n = Number(v) * 100;
  return `${n > 0 ? '+' : ''}${n.toFixed(1)}%`;
}
function trCompact(v) {
  const n = Number(v) || 0;
  if (n >= 1e8) return (n / 1e8).toFixed(1) + '亿';
  if (n >= 1e4) return (n / 1e4).toFixed(1) + 'w';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'k';
  return String(Math.round(n));
}

function trSwitchForm(value) {
  const st = hsState.trend;
  const next = Number(value) || 2277;
  if (st.form === next && st.items && st.items.length) return;
  st.form = next;
  st.auxGroup = '';
  st.auxItems = [];
  st.selectedHash = '';
  st.visible = 30;
  st.items = [];
  st.buckets = null;
  st.summary = {};
  trInit({ autoBuild: true }).catch(err => console.error('[trend form]', err));
}

async function trInit(opts = {}) {
  if (!document.getElementById('trList')) return;
  const st = hsState.trend;
  try { await trLoadStatus(); } catch (_) { /* 静默 */ }
  // 切换画幅/窗口时，如果该形态还没有索引，或索引期数短于当前选择，
  // 直接触发构建并轮询进度；2277/311/711/712 各自一套索引。
  const haveDays = Array.isArray(st.status?.dates) ? st.status.dates.length : 0;
  if (opts.autoBuild && st.status
      && (!st.status.ready || haveDays < Number(st.days))) {
    await trRebuild();
    return;
  }
  await trLoad();
}

async function trLoadStatus() {
  const st = hsState.trend;
  try {
    const r = await fetch(`/api/hotspot/trend/status?form=${st.form}`);
    if (!r.ok) return;
    const d = await r.json();
    st.status = d;
    st.policy = d.policy || {};
    trRenderHeader();
    trRenderPolicy();
  } catch (_) { /* 静默 */ }
}

function trRenderHeader() {
  const st = hsState.trend;
  const d = st.status || {};
  const latest = document.getElementById('trLatestDate');
  if (latest) latest.textContent = d.snapshot_date || '—';
  const vlm = document.getElementById('trVlmCoverage');
  if (vlm) {
    const cov = d.feature_coverage;
    vlm.textContent = cov ? `VLM ${Math.round(cov * 100)}%` : '';
  }
  // 新鲜度告警：旧版索引停在旧日期却显示「就绪」是最坏的情况
  const staleBox = document.getElementById('trStale');
  if (staleBox) {
    const f = d.freshness || {};
    if (f.stale) {
      staleBox.hidden = false;
      staleBox.innerHTML = `索引落后数据源 ${f.lag_days} 天`
        + `（索引 ${hsEsc(f.index_date || '—')}，数据源 ${hsEsc(f.source_latest || '—')}）。`
        + '榜单反映的是旧窗口，请重建索引后再解读。';
    } else {
      staleBox.hidden = true;
      staleBox.innerHTML = '';
    }
  }
}

function trRenderPolicy() {
  const host = document.getElementById('trPolicy');
  if (!host) return;
  const st = hsState.trend;
  const p = st.policy || {};
  const d = st.status || {};
  if (!d.ready) {
    host.innerHTML = `<b>趋势索引尚未构建</b> · 需要至少 2 份 meta 快照`
      + `（当前 ${(d.available_snapshots || []).length} 份）。点「重建索引」开始，约 5–10 分钟。`;
    return;
  }
  const dates = d.dates || [];
  host.innerHTML = `<b>窗口</b> ${hsEsc(dates[0] || '—')}–${hsEsc(d.snapshot_date || '—')}
    · <b>可比较素材</b> ${hsEsc(trCompact((d.summary || {}).eligible))}
    · <b>累加机制门槛</b> &lt;${hsEsc(p.lifecycle_days || 14)} 天
    · <b>最小曝光</b> ${hsEsc(p.min_impressions || 5000)}
    · <b>最小点击</b> ${hsEsc(p.min_clicks || 50)}
    · <b>最小可分辨变化</b> ${hsEsc(p.min_eff ?? p.min_effect_pp ?? 0.11)}pp
    <br>两套机制必须分流：滚动窗口（≥${hsEsc(p.lifecycle_days || 14)} 天）的曝光是滑动和，
    作差无意义，这类素材只做窗口间比较、不进上升榜。`;
}

async function trLoad() {
  const list = document.getElementById('trList');
  if (!list) return;
  const st = hsState.trend;
  const sidebar = document.getElementById('trSidebar');
  if (sidebar) sidebar.hidden = false;
  // 切换筛选时保留当前列表，避免每点一次筛选就闪一次骨架屏。
  if (!(st.items || []).length) {
    list.innerHTML = Array.from({ length: 4 }).map(() =>
      '<div class="ti-skeleton-card"><div class="ti-skeleton" style="width:42%"></div><div class="ti-skeleton" style="width:88%"></div><div class="ti-skeleton" style="width:64%"></div></div>'
    ).join('');
  }
  try {
    const qs = new URLSearchParams({
      form: st.form, direction: st.dir, metric: st.metric, days: st.days,
      limit: '300',
    });
    if (st.category) qs.set('category', st.category);
    if (st.evidence) qs.set('evidence', st.evidence);
    if (st.minImp) qs.set('min_impressions', st.minImp);
    if (st.featureKey && st.featureValue) {
      qs.set('feature_key', st.featureKey);
      qs.set('feature_value', st.featureValue);
    }
    if (st.auxGroup) qs.set('group', st.auxGroup);
    const r = await fetch(`/api/hotspot/trend?${qs}`);
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      throw new Error(d.detail || '读取失败');
    }
    const d = await r.json();
    st.items = d.items || [];
    st.summary = d.summary || {};
    st.buckets = d.bucket_counts || {};
    st.windowDays = Number(d.window_days) || Number(st.days) || 6;
    st.windowDates = d.window_dates || [];
    // 页头统计要用「上升数」，这里同步刷新，避免首屏显示占位符
    hsRenderHeroStats();
    st.categoryOptions = d.category_options || [];
    st.featureCoverage = d.feature_coverage || 0;
    st.vlm = d.vlm || {};
    st.features = d.features || {};
    st.seasonality = d.seasonality || {};
    st.libraryBaseline = d.library_baseline || {};
    st.freshness = d.freshness || {};
    st.policy = d.policy || st.policy;
    const err = document.getElementById('trError');
    if (err) err.textContent = '';
    trRenderAll(d);
  } catch (err) {
    const raw = String(err && err.message || err || '读取失败');
    const admin = Boolean(state.me && state.me.is_admin);
    if (sidebar) sidebar.hidden = true;
    const box = document.getElementById('trError');
    if (box) { box.hidden = true; box.textContent = ''; }
    list.innerHTML = `<div class="ti-error-state">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v7c0 1.7 3.6 3 8 3s8-1.3 8-3V5"/><path d="M4 12v7c0 1.7 3.6 3 8 3s8-1.3 8-3v-7"/><path d="m4 4 16 16"/></svg>
      <h3>暂时无法加载趋势数据</h3>
      <p>数据源未连接，请联系管理员配置</p>
      <button class="ti-btn" id="trRetry" type="button">重试</button>
      ${admin ? `<details><summary>查看详情</summary><pre>${hsEsc(raw)}</pre></details>` : ''}
    </div>`;
  }
}

function trRenderAll(payload) {
  trRenderMetricBand(payload);
  trRenderFilters();
  trRenderListHead();
  trRenderList();
  trRenderFeatureBoard();
  trRenderSeasonality();
  trRenderAuxGroups();
  trRenderLibRef();
  if (hsState.trend.selectedHash) trRenderDetail(hsState.trend.selectedHash);
}

function trRenderMetricBand(payload) {
  const host = document.getElementById('trMetricBand');
  if (!host) return;
  const st = hsState.trend;
  const s = st.summary || {};
  const b = st.buckets || {};
  const cells = [
    { label: '可比较素材', value: trCompact(s.rankable ?? 0), hint: '可算可信变化', tone: '' },
    { label: '上升 / 下降', value: `${b.rising ?? 0} / ${b.falling ?? 0}`,
      hint: `持平 ${b.flat ?? 0} · 滑动窗口 ${b.window ?? 0}`, tone: 'ok' },
    { label: '当前筛选', value: String(payload?.filtered ?? st.items.length ?? 0),
      hint: `中位 ${trPp(s.median_delta_pp)}`, tone: 'cyan' },
    { label: 'VLM 覆盖', value: `${Math.round((st.featureCoverage || 0) * 100)}%`,
      hint: `${st.vlm?.matched ?? 0}/${st.vlm?.requested ?? 0} 条有标注`, tone: 'violet' },
  ];
  host.innerHTML = cells.map(c => `<div class="ec-metric">
      <div class="k">${hsEsc(c.label)}</div>
      <div class="v${c.tone ? ' ' + c.tone : ''}">${hsEsc(c.value)}</div>
      <div class="h">${hsEsc(c.hint)}</div>
    </div>`).join('');
}

function trRenderFilters() {
  const st = hsState.trend;
  document.querySelectorAll('#trMetricSeg button').forEach(btn => {
    btn.classList.toggle('on', btn.dataset.metric === st.metric);
  });
  document.querySelectorAll('#trDaysSeg button').forEach(btn => {
    btn.classList.toggle('on', Number(btn.dataset.days) === Number(st.days));
  });
  document.querySelectorAll('#trDirSeg button').forEach(btn => {
    btn.classList.toggle('on', btn.dataset.dir === st.dir);
  });
  const cat = document.getElementById('trCategory');
  if (cat) {
    const opts = (st.categoryOptions || []).slice(0, 160);
    cat.innerHTML = ['<option value="">全部品类</option>']
      .concat(opts.map(o => `<option value="${hsEsc(o.key)}"${o.key === st.category ? ' selected' : ''}>`
        + `${hsEsc(o.key)} (${o.count})</option>`)).join('');
  }
  const ev = document.getElementById('trEvidence');
  if (ev) ev.value = st.evidence || '';
  const mi = document.getElementById('trMinImp');
  if (mi) mi.value = String(st.minImp || 0);
  const form = document.getElementById('trForm');
  if (form) form.value = String(st.form);
  const chip = document.getElementById('trFeatureChip');
  if (chip) {
    const on = Boolean(st.featureKey && st.featureValue);
    chip.hidden = !on;
    if (on) chip.innerHTML = `${hsEsc(st.featureKey)}：${hsEsc(st.featureValue)} <span>×</span>`;
  }
}

function trRenderListHead() {
  const st = hsState.trend;
  const title = document.getElementById('trListTitle');
  const hint = document.getElementById('trListHint');
  const badges = document.getElementById('trListBadges');
  const s = st.summary || {};
  if (title) {
    title.textContent = st.auxGroup
      ? `辅助分组 · ${TR_BUCKET_LABEL[st.auxGroup] || st.auxGroup}`
      : (st.dir === 'falling' ? '下降素材' : st.dir === 'flat' ? '持平素材' : '上升素材');
  }
  if (hint) hint.textContent = `${st.items.length} 条 · 观察性排序`;
  if (badges) {
    const immature = (s.maturity || {}).immature ?? 0;
    const requested = Number(st.days) || 0;
    const effective = Number(st.windowDays) || requested;
    badges.innerHTML = `<span class="hs-badge">T-${hsEsc(effective)} 窗口</span>`
      + (requested > effective
        ? `<span class="hs-badge warn" title="当前索引只有 ${effective} 期；如需更长窗口请重建索引">索引仅 ${effective} 期</span>`
        : '')
      + (immature ? `<span class="hs-badge warn">${immature} 窗口未满</span>` : '');
  }
}

function trConfidenceChips(item) {
  const chips = [];
  const push = (meta, key) => {
    if (!meta) return;
    chips.push(`<span class="tr-chip ${meta.tone || ''}" title="${hsEsc(meta.hint || '')}">`
      + `${hsEsc(meta.label)}</span>`);
  };
  push(TR_REGIME_META[item.regime] || TR_REGIME_META.unknown, 'regime');
  push(TR_SERVING_META[item.serving] || TR_SERVING_META.live, 'serving');
  push(TR_MATURITY_META[item.maturity] || TR_MATURITY_META.observed, 'maturity');
  push(TR_EXPOSURE_META[item.exposure] || TR_EXPOSURE_META.stable, 'exposure');
  if (item.identity === 'drifted') {
    chips.push('<span class="tr-chip warn">素材已替换</span>');
  }
  return chips.join('');
}

function trSparkline(series, positive) {
  const values = (series || []).map(p => (p.missing || p.carried ? null : p.ctr_eb));
  const nums = values.filter(v => v != null);
  if (nums.length < 2) return '';
  const w = 80, h = 26, pad = 2;
  const min = Math.min(...nums), max = Math.max(...nums);
  const span = max - min || 1e-9;
  const step = w / Math.max(values.length - 1, 1);
  let d = '';
  let started = false;
  values.forEach((v, i) => {
    if (v == null) { started = false; return; }
    const x = i * step;
    const y = h - pad - ((v - min) / span) * (h - pad * 2);
    d += `${started ? 'L' : 'M'}${x.toFixed(1)},${y.toFixed(1)} `;
    started = true;
  });
  const color = positive ? '#2f9e6a' : '#c22a1e';
  return `<svg class="tr-spark" viewBox="0 0 ${w} ${h}" width="${w}" height="${h}">
    <path d="${d.trim()}" fill="none" stroke="${color}" stroke-width="1.4"
      stroke-linecap="round" stroke-linejoin="round"/></svg>`;
}

function trLifecycleBar(item) {
  const life = item.lifecycle || {};
  const total = Math.max(life.window_total || 14, 1);
  const pos = Math.min(Math.max(life.window_position || 0, 0), total);
  const ratio = pos / total;
  const warn = life.near_window_end;
  return `<span class="tr-life" title="窗口第 ${pos}/${total} 天">
      <span class="tr-life-bar"><i class="${warn ? 'warn' : ''}" style="width:${Math.max(3, ratio * 100)}%"></i></span>
      <span class="tr-life-num${warn ? ' warn' : ''}">${pos}/${total} 天</span>
      ${warn ? `<span class="tr-life-alert">${hsEsc(life.window_alert || '')}</span>` : ''}
    </span>`;
}

function trRenderList() {
  const list = document.getElementById('trList');
  if (!list) return;
  const st = hsState.trend;
  const items = st.auxGroup ? (st.auxItems || []) : (st.items || []);
  const visible = items.slice(0, st.visible);
  const more = document.getElementById('trMore');
  if (more) {
    more.hidden = st.auxGroup || items.length <= visible.length;
    more.textContent = `加载更多（剩余 ${items.length - visible.length}）`;
  }
  if (!items.length) {
    list.innerHTML = `<div class="db-empty">${st.auxGroup
      ? '该分组没有素材'
      : st.dir === 'falling' ? '该方向没有符合条件的素材'
        : '没有符合筛选的素材；可放宽证据等级或曝光门槛。'}</div>`;
    return;
  }
  const selected = visible.find(x => x.material_hash === st.selectedHash) || visible[0];
  if (selected) st.selectedHash = selected.material_hash;
  list.innerHTML = visible.map(item => {
    const metric = (item.metrics || {})[st.metric] || {};
    const rankable = st.metric === 'ctr'
      ? item.rankable_delta_pp != null
      : (metric.delta != null);
    const delta = st.metric === 'ctr' ? item.rankable_delta_pp
      : (metric.delta == null ? null : Number(metric.delta) * 100);
    const up = (delta ?? 0) >= 0;
    const unavailable = item.serving === 'stopped' || item.regime === 'sliding'
      || item.identity === 'drifted';
    const features = (item.features || []).filter(f => f.origin !== 'structure').slice(0, 3);
    const on = item.material_hash === st.selectedHash;
    const tone = TR_EVIDENCE_TONE[item.evidence] || 'neutral';
    return `<article class="tr-card${on ? ' active' : ''}${unavailable && !on ? ' dim' : ''}"
        data-hash="${hsEsc(item.material_hash)}" role="button" tabindex="0">
      <div class="tr-thumb">
        ${(item.nine_url || item.image_url)
          ? `<img src="${hsEsc(item.nine_url || item.image_url)}" alt="${hsEsc(item.title)}"
              loading="lazy" onerror="this.style.display='none'">`
          : '<span class="tr-noimg">无图</span>'}
      </div>
      <div class="tr-cardbody">
        <div class="tr-cardtop">
          <span class="tr-ev ${tone}">证据 ${hsEsc(item.evidence || 'C')}</span>
          <span class="tr-cat">${hsEsc(item.category_key || '未分类')}</span>
          ${item.maturity === 'immature' ? '<span class="tr-imm">窗口未满</span>' : ''}
        </div>
        <div class="tr-title2">${hsEsc(item.title || '未命名素材')}</div>
        <div class="tr-nums">
          <span class="tr-ctr">${trPct(metric.current ?? item.current_ctr, 2)}</span>
          ${rankable
            ? `<span class="tr-delta ${up ? 'up' : 'down'}">${trPp(delta)}</span>
               <span class="tr-lift ${up ? 'up' : 'down'}"
                 title="${hsEsc(item.lift_note || '基线相对变化')}">${trSignedPct(metric.lift ?? item.lift)}</span>`
            : '<span class="tr-nocalc" title="当前素材不可算可信的变化量">变化不可算</span>'}
          ${trSparkline(item.series, up)}
        </div>
        <div class="tr-subnums">
          <span>基线 ${trPct(metric.baseline ?? item.baseline_ctr, 2)}</span>
          <span>·</span>
          <span>曝光 ${trCompact(item.current_impressions)}</span>
          ${item.daily_delta_pp != null
            ? `<span class="tr-daily" title="日增量 CTR 的变化（原始计数口径）：正=加速，负=减速">日增 ${trPp(item.daily_delta_pp)}</span>`
            : ''}
          <span class="tr-streak">${item.positive_streak ?? 0} 连升</span>
        </div>
        <div class="tr-cardfoot">
          <span class="tr-chips">${trConfidenceChips(item)}</span>
          ${trLifecycleBar(item)}
        </div>
        ${features.length ? `<div class="tr-featrow">${features.map(f =>
          `<button type="button" class="tr-featchip ${f.origin === 'vlm' ? 'vlm' : ''}"
             data-fkey="${hsEsc(f.key)}" data-fval="${hsEsc(f.value)}"
             title="${f.origin === 'vlm' ? 'VLM 标注' : 'meta 元数据'} · ${hsEsc(f.key)}">${hsEsc(f.value)}</button>`
        ).join('')}</div>` : ''}
      </div>
    </article>`;
  }).join('');

  list.querySelectorAll('.tr-card').forEach(card => {
    const pick = () => {
      st.selectedHash = card.dataset.hash;
      trRenderList();
      trRenderDetail(st.selectedHash);
      const host = document.getElementById('trDetail');
      if (host) setTimeout(() => host.scrollIntoView({ block: 'start', behavior: 'smooth' }), 80);
    };
    card.addEventListener('click', pick);
    card.addEventListener('keydown', ev => {
      if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); pick(); }
    });
  });
  list.querySelectorAll('.tr-featchip').forEach(btn => {
    btn.addEventListener('click', ev => {
      ev.stopPropagation();
      trPickFeature(btn.dataset.fkey, btn.dataset.fval);
    });
  });
}

function trPickFeature(key, value) {
  const st = hsState.trend;
  if (st.featureKey === key && st.featureValue === value) {
    st.featureKey = ''; st.featureValue = '';
  } else {
    st.featureKey = key; st.featureValue = value;
    // 特征下钻优先于其它筛选，否则成员很容易被品类/曝光条件全部滤掉
    st.category = ''; st.evidence = ''; st.minImp = 0;
  }
  trLoad();
}

function trRenderFeatureBoard() {
  const host = document.getElementById('trFeatureBoard');
  const title = document.getElementById('trFeatureTitle');
  const cov = document.getElementById('trFeatureCoverage');
  if (!host) return;
  const st = hsState.trend;
  const board = st.features || {};
  if (title) title.textContent = st.dir === 'falling' ? '下降特征' : '上升特征';
  if (cov) cov.textContent = st.featureCoverage
    ? `${Math.round(st.featureCoverage * 100)}% VLM` : '待映射';
  const items = (board.items || []).slice(0, 12);
  if (!items.length) {
    host.innerHTML = '<div class="db-empty">当前集合没有可聚合特征。</div>';
    return;
  }
  const sample = board.sample_ctr;
  host.innerHTML = items.map(row => {
    const on = st.featureKey === row.key && st.featureValue === row.value;
    const rel = row.relative_ctr;
    const ratio = rel != null ? `${Number(rel).toFixed(2)}×` : '—';
    const support = row.support ?? 0;
    const bar = Math.min(100, Math.round((support / Math.max(board.rising_total || 1, 1)) * 100));
    return `<button type="button" class="tr-frow${on ? ' on' : ''}${row.status !== 'ok' ? ' weak' : ''}"
        data-fkey="${hsEsc(row.key)}" data-fval="${hsEsc(row.value)}"
        title="支撑 ${support} 条 · 类目 ${row.category_count ?? 0} 个 · origin ${hsEsc(row.origin)}">
      <span class="tr-frow-key">${hsEsc(row.key)}</span>
      <span class="tr-frow-val">${hsEsc(String(row.value).slice(0, 34))}</span>
      <span class="tr-frow-num">${hsEsc(ratio)}</span>
      <span class="tr-frow-bar"><i style="width:${bar}%"></i></span>
      <span class="tr-frow-sup">${hsEsc(support)}</span>
    </button>`;
  }).join('');
  host.querySelectorAll('.tr-frow').forEach(btn => {
    btn.addEventListener('click', () => trPickFeature(btn.dataset.fkey, btn.dataset.fval));
  });
}

function trRenderSeasonality() {
  const host = document.getElementById('trSeason');
  if (!host) return;
  const data = hsState.trend.seasonality || {};
  if (!data.available) {
    host.innerHTML = `<div class="db-empty">${hsEsc(data.reason || '暂无节点标签')}</div>`;
    return;
  }
  const nodes = (data.nodes || []).slice(0, 8);
  if (!nodes.length) {
    host.innerHTML = '<div class="db-empty">暂无可用节点。</div>';
    return;
  }
  host.innerHTML = nodes.map(row => `<div class="tr-node">
      <span class="tr-node-name">${hsEsc(row.node)}</span>
      <span class="tr-node-ratio">${row.relative_ctr != null ? Number(row.relative_ctr).toFixed(2) + '×' : '—'}</span>
      <span class="tr-node-meta">${hsEsc(row.count)} 条 · 上升 ${hsEsc(row.rising_count ?? 0)}
        ${row.median_age != null ? ` · 中位 ${hsEsc(row.median_age)} 天` : ''}</span>
      ${row.status !== 'ok' ? '<span class="tr-node-explor">探索性</span>' : ''}
    </div>`).join('');
}

function trRenderAuxGroups() {
  const host = document.getElementById('trAux');
  if (!host) return;
  const st = hsState.trend;
  const b = st.buckets || {};
  const defs = [
    ['flat', b.flat], ['window', b.window], ['excluded', b.excluded], ['collapsed', b.collapsed],
  ];
  host.innerHTML = defs.map(([key, count]) => `<button type="button"
      class="tr-auxbtn${st.auxGroup === key ? ' on' : ''}" data-group="${key}">
      ${hsEsc(TR_BUCKET_LABEL[key] || key)} <span class="num">${hsEsc(count ?? 0)}</span>
    </button>`).join('') + (st.auxGroup
    ? '<button type="button" class="tr-auxbtn clear" data-group="">返回主榜</button>' : '');
  host.querySelectorAll('.tr-auxbtn').forEach(btn => {
    btn.addEventListener('click', () => trSetAuxGroup(btn.dataset.group));
  });
}

function trRenderLibRef() {
  const host = document.getElementById('trLibRef');
  if (!host) return;
  const base = hsState.trend.libraryBaseline || {};
  if (!base.available) {
    host.innerHTML = `<div class="db-empty">${hsEsc(base.reason || '暂无库对照基准')}</div>`;
    return;
  }
  host.innerHTML = `<div class="tr-libref-row"><b>${hsEsc(base.categories ?? 0)}</b> 个类目有基准</div>
    <div class="tr-libref-row"><b>${hsEsc(trCompact(base.clusters ?? 0))}</b> 个簇参与聚合</div>
    <div class="tr-libref-row">变更集 ${hsEsc((base.days || []).join(' / ') || '—')}</div>
    <div class="tr-libref-note">变更集只发「当天有变化的类目」，覆盖窄，因此只作同类目对照，不参与主排序。</div>`;
}

function trRenderDetail(hash) {
  const host = document.getElementById('trDetail');
  if (!host) return;
  const st = hsState.trend;
  const pool = st.auxGroup ? (st.auxItems || []) : (st.items || []);
  const item = pool.find(x => x.material_hash === hash);
  if (!item) { host.hidden = true; return; }
  host.hidden = false;
  const metric = (item.metrics || {})[st.metric] || {};
  const series = item.series || [];
  const rows = series.map(p => {
    if (p.missing) {
      return `<tr class="miss"><td>${hsEsc(p.date)}</td><td>—</td><td>—</td><td>—</td><td>—</td><td>缺失</td></tr>`;
    }
    const dailyCtr = p.daily_ctr != null ? trPct(p.daily_ctr, 2) : '—';
    const dailyPp = p.daily_ctr_change_pp != null ? trPp(p.daily_ctr_change_pp) : '—';
    const impDelta = p.impressions_delta != null ? trCompact(p.impressions_delta) : '—';
    return `<tr${p.carried ? ' class="carried"' : ''}>
      <td>${hsEsc(p.date)}</td>
      <td class="num">${trCompact(p.impressions)}</td>
      <td class="num">${hsEsc(impDelta)}</td>
      <td class="num">${trPct(p.ctr_eb, 2)}</td>
      <td class="num">${hsEsc(dailyCtr)}</td>
      <td class="num">${hsEsc(dailyPp)}</td>
    </tr>`;
  }).join('');
  const life = item.lifecycle || {};
  host.innerHTML = `
    <div class="tr-detail-head">
      <div class="tr-detail-title">${hsEsc(item.title || '未命名素材')}
        <span class="tr-ev ${TR_EVIDENCE_TONE[item.evidence] || 'neutral'}">证据 ${hsEsc(item.evidence)}</span>
      </div>
      <button class="db-btn" id="trDetailClose" type="button">关闭</button>
    </div>
    <div class="tr-detail-meta">
      <span>类目 ${hsEsc(item.category_key)}</span>
      <span>当前 CTR <b>${trPct(metric.current ?? item.current_ctr, 2)}</b></span>
      <span>基线 ${trPct(metric.baseline ?? item.baseline_ctr, 2)}</span>
      <span>曝光 ${trCompact(item.current_impressions)}</span>
      <span>曝光增长 ${trSignedPct(item.impression_growth)}</span>
      <span>窗口第 ${hsEsc(life.window_position ?? '—')}/${hsEsc(life.window_total ?? 14)} 天</span>
      <span>${hsEsc(item.positive_streak ?? 0)} 连升</span>
    </div>
    <div class="tr-detail-chips">${trConfidenceChips(item)}</div>
    ${(item.confidence_notes || []).length
      ? `<div class="tr-detail-notes">${item.confidence_notes.map(n => hsEsc(n)).join('；')}</div>` : ''}
    <table class="tr-series">
      <thead><tr>
        <th>日期</th><th>曝光</th><th>曝光日增</th><th>CTR(平滑)</th>
        <th>日增 CTR</th><th>日增变化</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="tr-detail-note">
      「曝光日增」与「日增 CTR」用原始计数（点击/曝光差值）计算，不用平滑值作差
      （ctr_eb 是经验贝叶斯平滑值，作差会得到虚假变化）。
      滚动窗口素材的曝光是 14 天滑动和，作差无意义，因此不参与排名。
    </div>`;
  document.getElementById('trDetailClose')?.addEventListener('click', () => {
    host.hidden = true;
    hsState.trend.selectedHash = '';
  });
}

async function trSetAuxGroup(group) {
  const st = hsState.trend;
  st.auxGroup = group || '';
  if (!st.auxGroup) {
    st.auxItems = [];
    await trLoad();
    return;
  }
  // 辅助分组本身就是 bucket，不再按方向过滤
  try {
    const qs = new URLSearchParams({
      form: st.form, metric: st.metric, days: st.days, group: st.auxGroup, limit: '300',
    });
    if (st.category) qs.set('category', st.category);
    const r = await fetch(`/api/hotspot/trend?${qs}`);
    if (!r.ok) throw new Error('读取失败');
    const d = await r.json();
    st.auxItems = d.items || [];
  } catch (err) {
    st.auxItems = [];
  }
  trRenderAll();
}

async function trRebuild() {
  const btn = document.getElementById('trRebuild');
  const st = hsState.trend;
  if (st.polling) return;
  st.polling = true;
  if (btn) { btn.disabled = true; btn.textContent = '构建中…'; }
  const wrap = document.getElementById('trProgress');
  if (wrap) wrap.hidden = false;
  try {
    // A build may already be running (e.g. the page was reloaded while
    // another tab triggered it); attach to that job instead of stacking one.
    let alreadyRunning = false;
    try {
      const jr0 = await fetch(`/api/hotspot/trend/job?form=${st.form}`);
      const jd0 = await jr0.json();
      alreadyRunning = (jd0.job || {}).status === 'running';
    } catch (_) { /* fall through and submit */ }
    if (!alreadyRunning) {
      const r = await fetch(`/api/hotspot/trend/rebuild?form=${st.form}`
        + `&days=${st.days}&with_vlm=true`, { method: 'POST' });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || '提交失败');
    }
    const bar = document.getElementById('trProgressBar');
    const pct = document.getElementById('trProgressPct');
    const stage = document.getElementById('trProgressStage');
    for (let i = 0; i < 400; i += 1) {
      await new Promise(res => setTimeout(res, 4000));
      const jr = await fetch(`/api/hotspot/trend/job?form=${st.form}`);
      const jd = await jr.json();
      const job = jd.job || {};
      if (wrap) wrap.hidden = false;
      if (stage) stage.textContent = job.stage || `构建中…（${i * 4}s）`;
      if (pct) pct.textContent = job.percent != null ? `${Math.round(job.percent)}%` : '';
      if (bar) bar.style.width = `${Math.min(100, Number(job.percent) || 0)}%`;
      if (job.status === 'done' || job.status === 'failed') {
        if (job.status === 'failed') throw new Error(job.error || '构建失败');
        await trInit();
        break;
      }
    }
  } catch (err) {
    const box = document.getElementById('trError');
    if (box) box.textContent = '构建失败：' + err.message;
  } finally {
    st.polling = false;
    if (wrap) wrap.hidden = true;
    if (btn) { btn.disabled = false; btn.textContent = '重建趋势索引'; }
  }
}

// ── 来源过滤条（对应 DR SourceFilterBar：胶囊 + 品牌色徽标 + 计数）──
function hsRenderSourceBar() {
  const host = document.getElementById('hsSourceBar');
  if (!host) return;
  const total = hsState.events.length;
  const active = hsState.sourceFilter;
  const rows = (hsState.sources || []).slice();
  const top = rows.slice(0, 8);
  const rest = rows.slice(8);
  const chip = (source, label, count) => {
    const on = active === source;
    return `<button type="button" class="ti-source-chip${on ? ' on' : ''}"
      data-source="${hsEsc(source)}" aria-pressed="${on}">
      ${hsEsc(label)}<span>${count}</span></button>`;
  };
  let html = chip('', '全部来源', total);
  html += top.map(row => chip(row.source, hsSourceMeta(row.source).label, row.count)).join('');
  if (rest.length) {
    html += `<select class="ti-source-more" id="hsMoreSources" data-scene="chip-more"
      data-placeholder="更多来源" aria-label="更多来源">
      <option value="">更多来源</option>
      ${rest.map(row => `<option value="${hsEsc(row.source)}"${active === row.source ? ' selected' : ''}>${hsEsc(hsSourceMeta(row.source).label)} (${row.count})</option>`).join('')}
    </select>`;
  }
  host.innerHTML = html;
  if (window.CbSelect) window.CbSelect.enhanceAll(host);
}

// ── 六维雷达图（对齐 DR EventIntentPanel）──
// 图形只表达「标签覆盖」，空轴表示未标注，不伪装成匹配低分。
const HS_DIMS = ['目标人群', '情绪心理触发', '场景', '卖点', '节点类型', '商品机会'];
const HS_DIM_SHORT = {
  目标人群: '人群', 情绪心理触发: '情绪', 场景: '场景',
  卖点: '卖点', 节点类型: '节点', 商品机会: '商品',
};

function hsRadarPoint(index, value, radius) {
  const r = radius === undefined ? 62 : radius;
  const angle = -Math.PI / 2 + (Math.PI * 2 * index) / HS_DIMS.length;
  return [100 + Math.cos(angle) * r * value, 100 + Math.sin(angle) * r * value];
}

function hsRadarPolygon(value) {
  return HS_DIMS.map((_, i) => hsRadarPoint(i, value).map(n => n.toFixed(1)).join(',')).join(' ');
}

function hsRenderIntentRadar(intent, source) {
  const rows = HS_DIMS.map(dim => ({
    dim,
    values: ((intent || {})[dim] || []).filter(Boolean),
  }));
  const available = rows.some(r => r.values.length > 0);
  const effectiveSource = source || (available ? 'legacy' : 'unavailable');
  const sourceLabel = effectiveSource === 'map' ? 'map 生成'
    : effectiveSource === 'legacy' ? '历史解析' : '未生成';
  const shape = rows.map((r, i) => hsRadarPoint(i, Math.min(r.values.length / 3, 1)).join(',')).join(' ');

  if (!available) {
    return `<div class="ti-radar">
      <div class="ti-radar-empty">本日尚未生成六维画像；空轴表示未标注，不表示不匹配。</div>
    </div>`;
  }

  const rings = [1, 0.66, 0.33].map(v =>
    `<polygon points="${hsRadarPolygon(v)}" fill="none" stroke="rgba(0,0,0,.07)" stroke-width="0.8"/>`).join('');
  const spokes = HS_DIMS.map((dim, i) => {
    const [x, y] = hsRadarPoint(i, 1);
    const empty = !((intent || {})[dim] || []).length;
    return `<line x1="100" y1="100" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}"
      stroke="${empty ? 'rgba(24,24,27,.09)' : 'rgba(240,90,40,.24)'}"
      ${empty ? 'stroke-dasharray="2 3"' : ''} stroke-width="0.8"/>`;
  }).join('');
  const dots = rows.map((r, i) => {
    if (!r.values.length) return '';
    const [x, y] = hsRadarPoint(i, Math.max(0.08, Math.min(r.values.length / 3, 1)));
    return `<circle cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="2.6" fill="#F05A28" stroke="#fff" stroke-width="1.2"/>`;
  }).join('');
  const labels = HS_DIMS.map((dim, i) => {
    const [x, y] = hsRadarPoint(i, 1.27);
    const empty = !((intent || {})[dim] || []).length;
    return `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle"
      dominant-baseline="middle" font-size="12"
      fill="${empty ? '#A1A1AA' : '#52525B'}">${hsEsc(HS_DIM_SHORT[dim])}</text>`;
  }).join('');

  const gridRows = rows.map(r => `<div class="hs-radar-dim">
      <div class="k"><i class="${r.values.length ? 'on' : ''}"></i>${hsEsc(r.dim)}</div>
      <div class="v" title="${hsEsc(r.values.join('、'))}">
        ${r.values.length ? hsEsc(r.values.join('、')) : '未标注'}</div>
    </div>`).join('');

  return `<div class="ti-radar">
    <div class="hs-radar-canvas">
      <svg viewBox="0 0 200 200" role="img" aria-label="热点六维标签覆盖图">
        <defs><linearGradient id="hsRadarFill" x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stop-color="#F05A28" stop-opacity="0.12"/>
          <stop offset="1" stop-color="#F05A28" stop-opacity="0.06"/>
        </linearGradient></defs>
        ${rings}${spokes}
        <polygon points="${shape}" fill="url(#hsRadarFill)" stroke="#F05A28" stroke-width="1.5"/>
        ${dots}${labels}
      </svg>
    </div>
    <div class="hs-radar-dims">${gridRows}</div>
  </div>`;
}

// ── 类目匹配卡（对齐 DR CategoryMatchCard）──
function hsRenderCatCard(c) {
  const pct = Math.round((Number(c.relevance) || 0) * 100);
  const supports = new Set(c.support_dims || []);
  const refs = new Set(c.profile_refs || []);
  const profile = c.profile_summary || {};
  const dims = profile.dimensions || {};
  // 画像证据：只取「被引用」的维度值，最多 3 条
  const evidence = [];
  HS_DIMS.forEach(dim => {
    const payload = dims[dim] || {};
    (payload.values || []).forEach(row => {
      if (refs.has(row.ref) && evidence.length < 3) evidence.push({ dim, ...row });
    });
  });
  const supportChips = (c.support_dims || []).length
    ? `<div class="hs-cat-dims">${HS_DIMS.map(dim => {
        const on = supports.has(dim);
        return `<span class="hs-cat-dim${on ? ' on' : ''}">`
          + `${hsEsc(dim.replace('心理触发', '').replace('类型', '').replace('机会', ''))}</span>`;
      }).join('')}</div>` : '';
  const evidenceRows = evidence.length ? `<div class="hs-cat-ev">
      ${evidence.map(row => `<div class="hs-cat-evrow">
        <span class="d">${hsEsc(row.dim)}</span>
        <span class="t" title="${hsEsc(row.value)}">${hsEsc(row.value)}</span>
        <span class="n">${Math.round((Number(row.ratio) || 0) * 100)}%</span>
      </div>`).join('')}
    </div>` : '';
  const mismatch = c.prior_mismatch
    ? '<div class="hs-cat-warn">⚠ 语义判断与画像重合分分歧，已入复核队列</div>' : '';
  const profileFoot = profile.sample_n
    ? `<div class="hs-cat-foot">画像 ${hsEsc(profile.sample_n)} 条素材 · ${hsEsc(profile.n_clusters ?? '—')} 簇</div>` : '';

  return `<div class="hs-catcard${c.prior_mismatch ? ' warn' : ''}">
    <div class="hs-catcard-head">
      <span class="name" title="${hsEsc(c.category_raw || c.category_key)}">
        ${hsEsc(c.category_raw || c.category_key)}</span>
      <span class="hs-cat-src ${c.profile_source === 'vlm' ? 'vlm' : 'name'}"
        title="${c.profile_source === 'vlm'
          ? '该匹配有 VLM 画像支撑：匹配度与证据可核实'
          : '该匹配只有类目名可比：库内这个类目暂无 VLM 画像，匹配度只来自词面语义，结论强度较弱'}">
        ${c.profile_source === 'vlm' ? 'VLM 画像' : '仅类目名'}</span>
    </div>
    <div class="hs-cat-meter">
      <div class="bar"><i style="width:${pct}%"></i></div>
      <span class="lbl">${hsEsc(c.template_count ?? 0)} 个簇</span>
      <span class="num">${pct}%</span>
    </div>
    ${supportChips}
    ${evidenceRows}
    ${c.action ? `<div class="hs-cat-action">✎ ${hsEsc(c.action)}</div>` : ''}
    ${mismatch}
    ${c.reason ? `<div class="hs-cat-reason">${hsEsc(c.reason)}</div>` : ''}
    ${profileFoot}
  </div>`;
}

// ── 事件洞察 ──
function hsRenderInsight(e) {
  const body = document.getElementById('hsInsightBody');
  if (!body) return;
  if (!e) {
    body.innerHTML = '<div class="ti-empty">点击左侧热点查看判断与类目映射</div>';
    return;
  }
  const mapped = hsState.mapByEvent[String(e.event_id)] || {};
  const cats = (mapped.matches || []).length ? mapped.matches : (e.categories || []);
  const stateCls = e.borrowable === true ? 'ok' : e.borrowable === false ? 'bad' : 'warn';
  const stateTxt = e.borrowable === true ? '可借势'
    : e.borrowable === false ? '已阻断' : '待判定';
  const heat = Math.round((Number(e.heat_percentile) || 0) * 100);
  const conclusion = e.borrowable === true
    ? `可借势，置信度${e.confidence || '—'}`
    : e.borrowable === false ? '不建议借势' : '等待判定';
  const basis = e.borrowable === true
    ? `规则过滤通过；${cats.length ? `命中 ${cats.length} 个可复用类目` : '暂无匹配类目'}。热度仅用于排序，不代表投放效果。`
    : e.borrowable === false
      ? `规则命中：${hsCanonicalReasons(e.block_reasons).map(hsReasonLabel).join(' / ') || '规则命中'}。阻断事件不进入选题池。`
      : '本日快照尚未完成判定，完成后显示结论与类目。';

  const catRows = cats.slice(0, 6).map(c => {
    const pct = Math.round((Number(c.relevance) || 0) * 100);
    const name = c.category_raw || c.category_key || '未命名类目';
    const reason = c.reason || (c.profile_source === 'vlm' ? '有 VLM 画像支撑' : '仅类目名匹配');
    return `<details class="ti-cat-row">
      <summary><span class="ti-cat-name">${hsEsc(name)}</span><span class="ti-cat-pct">${pct}%</span></summary>
      <div class="ti-cat-bar"><i style="width:${Math.max(2, pct)}%"></i></div>
      <div class="ti-cat-reason">${hsEsc(reason)}</div>
    </details>`;
  }).join('');

  const l1 = (mapped.route && mapped.route.l1) || [];
  const l1Html = l1.length ? `<section class="ti-detail-section">
      <h4>适合的一级类目</h4>
      <div class="ti-chips">${l1.map(x => `<span class="ti-chip">${hsEsc(x)}</span>`).join('')}</div>
    </section>` : '';

  const canAnalyze = e.borrowable === true && cats.length > 0;
  body.innerHTML = `
    <div class="ti-detail-head">
      <div class="ti-detail-title-row">
        <h3>${hsEsc(e.title)}</h3>
        ${e.url ? `<a href="${hsEsc(e.url)}" target="_blank" rel="noopener noreferrer" class="ti-link">原文 ↗</a>` : ''}
      </div>
      <div class="ti-detail-meta">
        <span class="ti-status ${stateCls}">${stateTxt}</span>
        <span>热度 ${heat}</span>
        ${e.cate_name ? `<span>${hsEsc(e.cate_name)}</span>` : ''}
      </div>
    </div>

    <section class="ti-detail-section">
      <h4>借势判断</h4>
      <p class="ti-judge">${hsEsc(conclusion)}</p>
      <p class="ti-basis">${hsEsc(basis)}</p>
    </section>

    <section class="ti-detail-section">
      <h4>热点画像</h4>
      ${hsRenderIntentRadar(e.intent, mapped.intent_source || (Object.keys(e.intent || {}).length ? 'legacy' : 'unavailable'))}
    </section>

    <section class="ti-detail-section">
      <h4>推荐类目</h4>
      ${catRows || '<div class="ti-empty small">暂无匹配类目</div>'}
    </section>

    ${l1Html}

    <div class="ti-detail-sticky">
      <button class="ti-primary-btn" id="hsGoInsight" ${canAnalyze ? '' : 'disabled'}>
        <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m8 1.8 1.4 3.8L13.2 7l-3.8 1.4L8 12.2 6.6 8.4 2.8 7l3.8-1.4L8 1.8Z"/><path d="M12.6 11.4l.5 1.4 1.4.5-1.4.5-.5 1.4-.5-1.4-1.4-.5 1.4-.5.5-1.4Z"/></svg>
        用这个热点做创意
      </button>
      ${canAnalyze ? '' : `<div class="ti-detail-note">${hsEsc(e.borrowable === false ? '已阻断，不可进入解析。' : '至少需要一个匹配类目才能进入解析。')}</div>`}
    </div>`;
  const btn = document.getElementById('hsGoInsight');
  if (btn && canAnalyze) {
    btn.addEventListener('click', () => {
      const target = cats[0];
      const cat = target && (target.category_key || target.category);
      if (!cat) { alert('没有可用的类目，无法解析。'); return; }
      hsStartInsight(e.event_id, cat);
    });
  }
}

// ── 爆点解析（dr-hotspot-insight）──
async function hsStartInsight(eventId, categoryKey) {
  // 「借势生图」= 新建会话 + 自动跑全流程（解析 → 方案 → 等选择 → 生图）。
  // 之所以用会话而不是前端弹窗：解析要 60–90 秒、生图更久，会话能持续显示进度，
  // 用户也能中途改主意（换方案、改文案），比前端一次性弹窗灵活。
  const ev = (hsState.events || []).find(x => x.event_id === eventId) || {};
  const title = String(ev.title || eventId).slice(0, 20);
  const categoryRaw = String(categoryKey || '').split('|').pop();
  hsCloseDocModal();
  await quickCreateAndSend(
    [
      `用 ad-creative-derive 技能，为这个热点出借势创意。`,
      ``,
      `事件：${ev.title || eventId}`,
      `摘要：${(ev.summary || '').slice(0, 200)}`,
      `事件 id：${eventId}`,
      `类目：${categoryKey}${categoryRaw ? `（${categoryRaw}）` : ''}`,
      `日期：${hsState.date || ''}`,
      ``,
      `按这个顺序执行，不要跳步：`,
      `1) creative.py init 建任务，parse-hotspot 读入这个热点（event_id + category_key）；`,
      `2) retrieve 取参考骨架（命中就借、没命中就从零），save-brief 落盘统一需求；`,
      `3) 出 1–3 套创意方案，save-plan 生成方案卡，用 open_result_view 上画布；`,
      `4) **全流程只问我一次**：把方案和「选哪套」放在同一条提问里（用 ask_user_question 带选项），`,
      `   别自己替我选；方案差异也写在同一条消息里，不要另开一问；`,
      `5) 我回答后**直接往下跑到底**：compile-template → image_generate 出图 →`,
      `   record-image → vision_analyze 五维质检 → record-review → export(preview)；`,
      `   中间**绝对不要再问第二次**——同一轮里第二次 ask_user_question 会串用上次的答案，`,
      `   等于白问。也不要问「是否继续」「要先补商品资料吗」这类问题；`,
      `6) 纯文生图时不要传 input_images（传空列表会被平台拒绝）；`,
      `7) 出图后用 open_result_view 把交付图给到画布，并汇报质检结论与产物目录。`,
      ``,
      `要求：解析结论和方案都要上画布给我看；方案要列出关键差异（切口/主体/主标题）；`,
      `不要写成效果承诺。**全程只允许一次用户确认（第 4 步的方案选择），这一轮必须跑到出图。**`,
    ].join('\n'),
    { allowed_skills: ['ad-creative-derive'], title: `🎨 借势生图·${title}` },
  );
}

async function hsReloadInsights() {
  try {
    const ir = await fetch('/api/hotspot/insight/list');
    if (ir.ok) hsState.insights = (await ir.json()).items || [];
  } catch (_) { /* 静默 */ }
}

async function hsLoadInsight(insightId) {
  if (!insightId) return;
  try {
    const r = await fetch(`/api/hotspot/insight/${encodeURIComponent(insightId)}`);
    if (!r.ok) return;
    hsState.insightById[insightId] = await r.json();
    hsRenderInsightDoc(insightId);
  } catch (_) { /* 静默 */ }
}

function hsRenderInsightDoc(insightId, opts) {
  const doc = hsState.insightById[insightId];
  const host = document.getElementById('hsDocModalBody');
  if (!host) return;
  if (!doc) { hsCloseDocModal(); return; }
  const open = !(opts && opts.inline);

  const facts = (doc.facts || []).map(f =>
    `<div class="hs-doc-row"><span class="badge ${f.support === 'supported' ? 'ok' : 'warn'}">${hsEsc(f.support)}</span>
     <span>${hsEsc(f.text)}</span></div>`).join('');
  const mechs = (doc.mechanisms || []).map(m =>
    `<div class="hs-doc-row"><span class="badge">${hsEsc(m.kind)}/${hsEsc(m.uncertainty)}</span>
     <span>${hsEsc(m.text)}</span></div>`).join('');
  const syms = (doc.symbols || []).map(s =>
    `<div class="hs-doc-row"><span class="badge">符号</span>
     <span>${hsEsc(s.text)} → ${hsEsc(s.meaning)}</span></div>`).join('');
  const briefs = (doc.briefs || []).map((b, i) =>
    `<div class="hs-doc-brief">
      <div class="t">${i + 1}. ${hsEsc(b.title)}</div>
      <div class="a">${hsEsc(b.angle)}</div>
      <div class="m">锚点 ${hsEsc((b.anchor_refs || []).join(', ') || '—')} ·
        场景 ${hsEsc((b.scene || []).join('/') || '—')}</div>
    </div>`).join('');

  const ts = doc.time_stage || {};
  const stageLabel = { emerging: '新兴', spreading: '扩散中', settling: '回落',
                       unknown: '未知' }[ts.stage] || '未知';
  const stageBlock = `<section class="hs-doc-sec">
    <h4>传播阶段</h4>
    <div class="hs-doc-row"><span class="badge ${ts.stage === 'emerging' ? 'ok' : ts.stage === 'settling' ? 'warn' : ''}">${hsEsc(stageLabel)}</span>
      <span>${hsEsc(ts.note || '—')}</span></div>
  </section>`;

  const links = doc.attribution_links || [];
  const att = doc.attribution || {};
  const verdc = { observed_positive: ['ok', '正相关'], observed_negative: ['warn', '负相关'],
                  observed_weak: ['warn', '证据弱'], observed_flat: ['', '无明显差异'],
                  unmeasured: ['', '未测'] };
  const linkRows = links.length ? links.map(l => {
    const [cls, label] = verdc[l.verdict] || ['', l.verdict || '—'];
    return `<div class="hs-doc-row"><span class="badge ${cls}">${hsEsc(label)}</span>
      <span>${hsEsc(l.mechanism_id)} → ${hsEsc(l.dimension || '—')}：
        <b>${hsEsc((l.dr_features || []).join('、') || '未匹配')}</b>
        ${l.relative_ctr != null ? `（相对 ${Number(l.relative_ctr).toFixed(2)}×，支撑 ${l.support} 条）` : ''}
      </span></div>`;
  }).join('') : '<div class="hs-doc-row"><span class="badge">—</span><span>没有归因证据（趋势特征榜无匹配）</span></div>';
  const attBlock = `<section class="hs-doc-sec">
    <h4>归因证据 · ${links.length}
      ${att.features_available ? `<span class="badge ok">${hsEsc(att.n_dimensions || 0)} 维可用</span>` : '<span class="badge warn">趋势索引未就绪</span>'}
    </h4>${linkRows}
    <div class="hs-doc-note">仅观测性相关，未做因果校正；不能据此断言投放提升。</div>
  </section>`;

  const dr = doc.deep_read || {};
  const deepBlock = `<section class="hs-doc-sec">
    <h4>详情补读</h4>
    <div class="hs-doc-row"><span class="badge ${dr.ok ? 'ok' : 'warn'}">${dr.ok ? '已补读' : '未补读'}</span>
      <span>文章 ${hsEsc(dr.n_articles ?? 0)} 篇 · 评论 ${hsEsc(dr.n_comments ?? 0)} 条
      ${dr.event_detail_available === false ? '（上游无事件详情接口，用关键词检索替代）' : ''}</span></div>
  </section>`;

  const bm = doc.brief_matches || {};
  const matchRows = (bm.matches || []).map(m =>
    `<div class="hs-doc-row"><span class="badge ${m.matched ? 'ok' : 'warn'}">
      ${m.matched ? `匹配 ${Number(m.score || 0).toFixed(2)}` : '无匹配'}</span>
      <span>${hsEsc(m.brief_id || '—')}
      ${(m.missing || []).length ? ` · 缺 ${hsEsc(m.missing.join('/'))}` : ''}</span></div>`).join('');
  const matchBlock = bm.available ? `<section class="hs-doc-sec">
    <h4>方案 × 源簇匹配 · ${(bm.matches || []).length} 套</h4>
    ${matchRows}
    <div class="hs-doc-note">匹配分只表示结构能否装下，不代表创意好坏。</div>
  </section>` : '';

  host.innerHTML = `
    <div class="hs-doc">
      <div class="hs-doc-meta">
        <span class="hs-chip cat">${hsEsc((doc.mapping || {}).category_raw || doc.category_key)}</span>
        <span class="hs-chip">${hsEsc(doc.status || '—')}</span>
        <span class="hs-chip">${hsEsc(doc.brief_count ?? 0)} 套方案</span>
        <span class="hs-chip">${hsEsc(doc.n_facts ?? (doc.facts || []).length)} 条事实</span>
      </div>
      <div class="hs-doc-grid">
        <div class="hs-doc-col">
          ${stageBlock}
          <section class="hs-doc-sec"><h4>事实 · ${(doc.facts || []).length}</h4>${facts}</section>
          <section class="hs-doc-sec"><h4>机制 · ${(doc.mechanisms || []).length}</h4>${mechs}</section>
          <section class="hs-doc-sec"><h4>符号 · ${(doc.symbols || []).length}</h4>${syms}</section>
        </div>
        <div class="hs-doc-col">
          ${attBlock}
          ${deepBlock}
          <section class="hs-doc-sec"><h4>创意方案 · ${(doc.briefs || []).length}</h4>${briefs}</section>
          ${matchBlock}
        </div>
      </div>
      <div class="hs-doc-foot">
        <button class="db-btn primary" id="hsForgeGo" type="button"
          data-insight="${hsEsc(insightId)}">继续生图 →</button>
        <span class="hs-doc-note" id="hsForgeNote"></span>
      </div>
    </div>`;
  const titleEl = document.getElementById('hsDocModalTitle');
  if (titleEl) titleEl.textContent = (doc.event || {}).title || insightId;
  const hint = document.getElementById('hsDocModalHint');
  if (hint) hint.textContent = `生成于 ${String(doc.generated_at || '').replace('T', ' ')}`;
  document.getElementById('hsForgeGo')?.addEventListener('click', (ev) => {
    ev.stopPropagation();
    hsStartForge(insightId);
  });
  if (open) hsOpenDocModal();
}

function hsOpenDocModal() {
  const modal = document.getElementById('hsDocModal');
  if (!modal) return;
  modal.hidden = false;
  // 弹窗自己滚动：body 锁住，避免背后页面跟着动
  document.body.classList.add('hs-modal-open');
  document.addEventListener('keydown', hsDocModalEsc);
}

function hsCloseDocModal() {
  const modal = document.getElementById('hsDocModal');
  if (modal) modal.hidden = true;
  document.body.classList.remove('hs-modal-open');
  document.removeEventListener('keydown', hsDocModalEsc);
}

function hsDocModalEsc(e) {
  if (e.key === 'Escape') hsCloseDocModal();
}


// ── 铸造（ad-creative-derive 技能）──
async function hsStartForge(insightId) {
  // 解析结果已在手：直接新开会话续跑（检索 → 方案 → 等选择 → 生图 → 质检 → 导出）。
  const doc = hsState.insightById[insightId] || {};
  const title = String((doc.event || {}).title || insightId).slice(0, 20);
  hsCloseDocModal();
  await quickCreateAndSend(
    [
      `用 ad-creative-derive 技能，基于已有热点解析继续出创意图。`,
      ``,
      `解析 id：${insightId}`,
      `事件：${(doc.event || {}).title || ''}`,
      `类目：${doc.category_key || ''}`,
      ``,
      `按这个顺序执行：`,
      `1) creative.py init 建任务，parse-hotspot 用上面的 insight_id 读入解析；`,
      `2) retrieve 取参考骨架，save-brief 落盘需求，save-plan 出方案并生成方案卡；`,
      `3) 把方案卡上画布，列出关键差异（切口/主体/主标题）；`,
      `4) **只用一条提问**问我选哪套（ask_user_question 带选项），别自己替我选；`,
      `5) 我回答后**直接跑到底**：compile-template → image_generate → record-image →`,
      `   vision_analyze 五维质检 → record-review → export(preview)；`,
      `   中途绝对不要再问第二次（同一轮第二次提问会串用上次答案）；`,
      `6) 纯文生图不要传 input_images；`,
      `7) 出图后用 open_result_view 把交付图给到画布并汇报质检结论。`,
      ``,
      `要求：不要写成效果承诺；方案差异要讲清楚。**全程只允许一次用户确认，这一轮必须跑到出图。**`,
    ].join('\n'),
    { allowed_skills: ['ad-creative-derive'], title: `🎨 借势生图·${title}` },
  );
}

// ── 数据加载 ──
async function hsLoadDays() {
  const sel = document.getElementById('hsDate');
  try {
    const r = await fetch('/api/hotspot/days');
    if (!r.ok) throw new Error((await r.json()).detail || '加载失败');
    const data = await r.json();
    const days = data.days || [];
    if (!days.length) {
      sel.innerHTML = '<option>无数据</option>';
      return false;
    }
    if (!hsState.date) hsState.date = days[0].date;
    sel.innerHTML = days.map(d =>
      `<option value="${d.date}"${d.date === hsState.date ? ' selected' : ''}>${tiDateLabel(d.date)}</option>`
    ).join('');
    return true;
  } catch (err) {
    document.getElementById('hsList').innerHTML =
      `<div class="db-empty db-err">${hsEsc(err.message)}</div>`;
    return false;
  }
}

async function hsLoad() {
  const list = document.getElementById('hsList');
  list.innerHTML = Array.from({ length: 4 }).map(() =>
    '<div class="ti-skeleton-card"><div class="ti-skeleton" style="width:38%"></div><div class="ti-skeleton" style="width:90%"></div><div class="ti-skeleton" style="width:68%"></div></div>'
  ).join('');
  try {
    const qs = new URLSearchParams({ limit: '300' });
    if (hsState.date) qs.set('date', hsState.date);
    const [r, srcRes] = await Promise.all([
      fetch(`/api/hotspot/events?${qs}`),
      fetch(`/api/hotspot/sources?${qs.toString().replace(/&?limit=\d+/, '')}`),
    ]);
    if (!r.ok) throw new Error((await r.json()).detail || `HTTP ${r.status}`);
    const data = await r.json();
    if (srcRes.ok) {
      const srcData = await srcRes.json();
      hsState.sources = srcData.sources || [];
    }
    // 类目映射结果（可能尚未生成，失败不影响主表）
        try {
      const mapQs = hsState.date ? `?date=${hsState.date}` : '';
      const mr = await fetch(`/api/hotspot/map${mapQs}`);
      if (mr.ok) {
        const md = await mr.json();
        const byId = {};
        (md.items || []).forEach(row => { byId[String(row.event_id)] = row; });
        hsState.mapByEvent = byId;
        hsState.mapMeta = md.manifest || null;
      }
    } catch (_) { hsState.mapByEvent = {}; }
    try {
      const ir = await fetch('/api/hotspot/insight/list');
      if (ir.ok) hsState.insights = (await ir.json()).items || [];
    } catch (_) { hsState.insights = []; }
    // 把映射里的六维意图合并到事件对象上：六维只在映射阶段产出，
    // 判定阶段写的是 {}。不合并的话洞察面板的雷达图永远是「未生成」。
    // 注意必须放在赋值 hsState.events 之后，否则会被覆盖。
    hsState.events = (data.events || []).map(e => {
      const mapped = hsState.mapByEvent[String(e.event_id)] || {};
      const hasOwn = e.intent && Object.keys(e.intent).some(k => (e.intent[k] || []).length);
      return hasOwn ? e : { ...e, intent: mapped.intent || {}, intent_source: 'map' };
    });
    hsState.metrics = data.metrics || {};
    hsState.status = data.status || 'unknown';
    hsState.date = data.date || hsState.date;
    if (!hsState.events.some(e => e.event_id === hsState.selectedId)) {
      hsState.selectedId = '';
    }
    hsRenderStatBand();
    hsRenderHeroStats();
    hsRenderStream();
  } catch (err) {
    list.innerHTML = `<div class="db-empty db-err">${hsEsc(err.message)}</div>`;
  }
}

// Studio hero 上的轻量统计（与雷达指标带同源，但不重复占版面）
// 爆款图与趋势面板是懒加载的：只有切到对应标签才请求。首屏若不主动取一次，
// 这两格会一直显示占位符「—」，看起来像数据没接通。
function hsRenderHeroStats() {
  const host = document.getElementById('trendHeroStats');
  if (!host) return;
  const m = hsState.metrics || {};
  const unjudged = hsState.events.length > 0 && hsState.events.every(e => e.borrowable == null);
  // 三块的数据新鲜度一起呈现：热点按日、爆款图与趋势按各自快照
  const ec = hsState.ecom || {};
  const tr = hsState.trend || {};
  const ecItems = (ec.metrics || {}).n_items;
  const rising = (tr.buckets || {}).rising;
  const cells = [
    `<span class="thstat"><b>${hsEsc(m.n_fetched ?? '—')}</b>拉取</span>`,
    `<span class="thstat bad"><b>${hsEsc(m.n_blocked ?? '—')}</b>阻断</span>`,
    unjudged
      ? `<span class="thstat muted">未判定</span>`
      : `<span class="thstat ok"><b>${hsEsc(m.n_borrowable ?? '—')}</b>可借势</span>`,
    `<span class="thstat"><b>${hsEsc(m.n_mappings ?? '—')}</b>类目映射</span>`,
    `<span class="thstat"><b>${hsEsc(hsState.date || '—')}</b>热点快照</span>`,
    `<span class="thstat"><b>${hsEsc(ecItems == null ? '—' : ecItems)}</b>爆款图</span>`,
    `<span class="thstat ok"><b>${hsEsc(rising == null ? '—' : rising)}</b>趋势上升</span>`,
  ];
  host.innerHTML = cells.join('');
}

/** 首屏补齐爆款图/趋势的统计数字（只取聚合值，不渲染整块面板）。 */
async function hsPrimeHeroStats() {
  const ec = hsState.ecom;
  const tr = hsState.trend;
  const jobs = [];
  // 页头统计节点不在当前页面时，不要为了一个数字把整份商品列表提前拉下来。
  if (!(ec.metrics || {}).n_items && document.getElementById('trendHeroStats')) {
    jobs.push((async () => {
      let date = ec.date;
      if (!date) {
        try {
          const dr = await fetch('/api/hotspot/ecom/dates');
          const dd = await dr.json();
          date = (dd.dates || [])[0] || '';
          ec.dates = dd.dates || [];
          ec.date = date;
        } catch (_) { /* 静默 */ }
      }
      const qs = new URLSearchParams({ limit: '1000' });
      if (date) qs.set('date', date);
      const r = await fetch(`/api/hotspot/ecom?${qs}`);
      if (!r.ok) return;
      const d = await r.json();
      ec.metrics = d.metrics || {};
      ec.platforms = d.platforms || {};
      ec.date = d.date || date;
      ec.items = d.items || [];
    })().catch(() => {}));
  }
  if (tr.buckets == null || tr.buckets.rising == null) {
    jobs.push((async () => {
      let form = tr.form || 2277;
      try {
        const sr = await fetch(`/api/hotspot/trend/status?form=${form}`);
        if (sr.ok) {
          const sd = await sr.json();
          tr.status = sd;
          tr.policy = sd.policy || {};
          if (sd.buckets && sd.buckets.rising != null) tr.buckets = sd.buckets;
          if (sd.form) form = sd.form;
        }
      } catch (_) { /* 静默 */ }
      if (tr.buckets && tr.buckets.rising != null) return;
      const r = await fetch(`/api/hotspot/trend?form=${form}&direction=rising&metric=ctr&days=6`);
      if (!r.ok) return;
      const d = await r.json();
      tr.buckets = d.bucket_counts || tr.buckets || {};
      tr.summary = d.summary || {};
    })().catch(() => {}));
  }
  if (!jobs.length) return;
  await Promise.all(jobs);
  hsRenderHeroStats();
}

// ── 初始化（用事件委托：绑定在 document 上，不受面板重建/时序影响）──
let hsBound = false;
let hsInited = false;
function hsBindOnce() {
  if (hsBound) return;
  hsBound = true;
  // 所有交互都走委托，避免「元素在绑定时还不存在」这类竞态
  document.addEventListener('click', (e) => {
    if (e.target.closest('#hsRefresh')) {
      const btn = document.getElementById('hsRefresh');
      const old = btn.textContent;
      btn.disabled = true; btn.textContent = '更新中…';
      hsLoadDays().then(() => hsLoad()).finally(() => {
        btn.disabled = false; btn.textContent = old;
      });
      return;
    }
    const lvBtn = e.target.closest('#hsLevels button[data-level]');
    if (lvBtn) {
      const lv = lvBtn.dataset.level;
      if (!lv) hsState.levels = [];
      else {
        const i = hsState.levels.indexOf(lv);
        if (i >= 0) hsState.levels.splice(i, 1); else hsState.levels.push(lv);
      }
      document.querySelectorAll('#hsLevels button').forEach(btn => {
        const val = btn.dataset.level;
        btn.classList.toggle('on', val ? hsState.levels.includes(val) : !hsState.levels.length);
      });
      hsRenderStream();
      return;
    }
    if (e.target.closest('#tiRefresh')) {
      const menu = document.getElementById('tiMoreMenu');
      if (menu) menu.hidden = true;
      if (hsState.mode === 'ecom') ecLoad();
      else if (hsState.mode === 'trend') trInit();
      else hsLoadDays().then(() => hsLoad());
      return;
    }
    if (e.target.closest('#tiMoreBtn')) {
      const menu = document.getElementById('tiMoreMenu');
      const btn = document.getElementById('tiMoreBtn');
      if (menu) menu.hidden = !menu.hidden;
      if (btn) btn.setAttribute('aria-expanded', String(menu && !menu.hidden));
      return;
    }
    if (!e.target.closest('.ti-more')) {
      const menu = document.getElementById('tiMoreMenu');
      if (menu) menu.hidden = true;
    }
    if (e.target.closest('#hsJudge')) {
      hsStartJudge();
      return;
    }
    const srcPill = e.target.closest('#hsSourceBar .ti-source-chip[data-source]');
    if (srcPill) {
      const key = srcPill.dataset.source || '';
      // 再点同一个即回到「全部」（与 DR 一致）
      hsState.sourceFilter = (key === '' || hsState.sourceFilter === key) ? '' : key;
      hsRenderStream();
      return;
    }
    if (e.target.closest('#hsOnlyBorrowable')) {
      hsState.onlyBorrowable = !hsState.onlyBorrowable;
      const btn = document.getElementById('hsOnlyBorrowable');
      btn.setAttribute('aria-pressed', String(hsState.onlyBorrowable));
      btn.classList.toggle('on', hsState.onlyBorrowable);
      hsRenderStream();
      return;
    }
    const jump = e.target.closest('[data-scroll-to]');
    if (jump) {
      const target = document.getElementById(jump.dataset.scrollTo);
      target?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    // 入口卡 = 标签快捷方式：点哪张卡就切到哪个雷达模式，并滚到数据区
    const entryCard = e.target.closest('.trend-entry[data-radar-mode]');
    if (entryCard) {
      hsState.mode = entryCard.dataset.radarMode || 'hotspot';
      hsRenderMode();
      document.getElementById('hotspotBlock')
        ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }
    const row = e.target.closest('#hsList .hs-row[data-eid]');
    if (row) {
      hsState.selectedId = row.dataset.eid;
      hsRenderStream();
      return;
    }
  });
  document.addEventListener('change', (e) => {
    if (e.target.id === 'ecDate') {
      hsState.ecom.date = e.target.value;
      ecLoad();
      return;
    }
    if (e.target.id === 'hsDate') {
      hsState.date = e.target.value;
      hsState.selectedId = '';
      hsLoad();
    }
    if (e.target.id === 'hsMoreSources') {
      hsState.sourceFilter = e.target.value || '';
      hsRenderStream();
    }
  });
  document.addEventListener('keydown', (e) => {
    if (!e.target.closest('#hsList')) return;
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    const rows = hsFiltered();
    if (!rows.length) return;
    e.preventDefault();
    const idx = Math.max(0, rows.findIndex(x => x.event_id === hsState.selectedId));
    const next = e.key === 'ArrowDown' ? Math.min(rows.length - 1, idx + 1)
      : Math.max(0, idx - 1);
    hsState.selectedId = rows[next].event_id;
    hsRenderStream();
    const active = document.querySelector('#hsList .ti-hot-card.active');
    if (active) active.focus();
  });
  document.addEventListener('input', (e) => {
    if (e.target.id === 'hsQuery') {
      hsState.query = e.target.value;
      hsRenderStream();
    } else if (e.target.id === 'hsMinHeat') {
      hsState.minHeat = Number(e.target.value);
      const label = document.getElementById('hsMinHeatVal');
      if (label) label.textContent = String(hsState.minHeat);
      hsRenderStream();
    }
  });
}

// ── 判定（LLM）：触发后台进程 + 轮询进度 ──
let hsPollTimer = null;
function hsProgressShow(show) {
  const box = document.getElementById('hsProgress');
  if (box) box.hidden = !show;
}
function hsProgressPaint(p) {
  const stage = document.getElementById('hsProgressStage');
  const num = document.getElementById('hsProgressNum');
  const bar = document.getElementById('hsProgressBar');
  if (!p) return;
  if (stage) stage.textContent = p.stage || '处理中…';
  if (num) {
    const done = p.done ?? 0, total = p.total ?? 0;
    num.textContent = total ? `${done}/${total} · ${p.percent ?? 0}% · ${p.elapsed_s ?? 0}s` : '';
  }
  if (bar) bar.style.width = `${Math.min(100, Number(p.percent) || 0)}%`;
}
async function hsPollJudge() {
  try {
    const qs = hsState.date ? `?date=${hsState.date}` : '';
    const r = await fetch(`/api/hotspot/judge/status${qs}`);
    const d = await r.json();
    const p = d.progress || {};
    hsProgressPaint(p);
    if (p.status === 'done') {
      clearInterval(hsPollTimer); hsPollTimer = null;
      hsProgressShow(false);
      await hsLoad();
      const btn = document.getElementById('hsJudge');
      if (btn) { btn.disabled = false; btn.textContent = '让 Agent 判定'; }
      return;
    }
    if (p.status === 'running' && (!p.total || (p.done ?? 0) < (p.total ?? 0))) return;
    // 进度文件缺失或已停止：拉一次数据收尾
    clearInterval(hsPollTimer); hsPollTimer = null;
    hsProgressShow(false);
    await hsLoad();
    const btn = document.getElementById('hsJudge');
    if (btn) { btn.disabled = false; btn.textContent = '让 Agent 判定'; }
  } catch (err) {
    // 轮询失败不终止，下一拍继续
  }
}
async function hsStartJudge() {
  const btn = document.getElementById('hsJudge');
  if (btn) { btn.disabled = true; btn.textContent = '判定中…'; }
  hsProgressShow(true);
  hsProgressPaint({ stage: '提交判定任务…', done: 0, total: 0, percent: 0 });
  try {
    const qs = new URLSearchParams();
    if (hsState.date) qs.set('date', hsState.date);
    qs.set('batch', '5');
    qs.set('parallel', '3');
    const r = await fetch(`/api/hotspot/judge?${qs}`, { method: 'POST' });
    const d = await r.json();
    if (!r.ok || !d.ok) throw new Error(d.detail || '提交失败');
    hsProgressPaint({ stage: '已提交，等待首批结果…', done: 0, total: hsState.events.length, percent: 0 });
    if (hsPollTimer) clearInterval(hsPollTimer);
    hsPollTimer = setInterval(hsPollJudge, 2000);
  } catch (err) {
    hsProgressShow(false);
    if (btn) { btn.disabled = false; btn.textContent = '让 Agent 判定'; }
    alert('判定提交失败：' + err.message);
  }
}

let radarControlsBound = false;
function radarControlsBind() {
  if (radarControlsBound) return;
  radarControlsBound = true;
  document.addEventListener('click', (e) => {
    // ecom 交互（对齐 DR EcomRadar）
    const pfBtn = e.target.closest('#ecPlatforms .ec-pf[data-pf]');
    if (pfBtn) {
      hsState.ecom.platform = pfBtn.dataset.pf || 'all';
      hsState.ecom.group = '';
      hsState.ecom.visible = 60;
      hsState.ecom.selectedId = '';
      ecRenderPlatforms();
      ecRenderGroups();
      ecRenderGrid();
      return;
    }
    if (e.target.closest('#ecPull') || e.target.closest('#ecEmptyPull')) {
      ecPull().catch(err => console.error('[ecom pull]', err));
      return;
    }
    if (e.target.closest('#ecRefresh')) {
      ecInit().catch(err => console.error('[ecom refresh]', err));
      return;
    }
    if (e.target.closest('#ecMore')) {
      hsState.ecom.visible += 60;
      ecRenderGrid();
      return;
    }

    // trend 交互（对齐 DR TrendRadar）
    const metricBtn = e.target.closest('#trMetricSeg button[data-metric]');
    if (metricBtn) {
      hsState.trend.metric = metricBtn.dataset.metric;
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    const daysBtn = e.target.closest('#trDaysSeg button[data-days]');
    if (daysBtn) {
      hsState.trend.days = Number(daysBtn.dataset.days) || 6;
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    const dirBtn = e.target.closest('#trDirSeg button[data-dir]');
    if (dirBtn) {
      hsState.trend.dir = dirBtn.dataset.dir;
      hsState.trend.auxGroup = '';
      hsState.trend.auxItems = [];
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    if (e.target.closest('#trRefresh') || e.target.closest('#trRetry')) { trInit().catch(err => console.error('[trend refresh]', err)); return; }
    if (e.target.closest('#trRebuild')) { trRebuild(); return; }
    if (e.target.closest('#trMore')) {
      hsState.trend.visible += 30;
      trRenderList();
      return;
    }
    if (e.target.closest('#trFeatureChip')) {
      hsState.trend.featureKey = '';
      hsState.trend.featureValue = '';
      trLoad();
      return;
    }
  });
  document.addEventListener('input', (e) => {
    if (e.target.id === 'ecQuery') {
      hsState.ecom.query = e.target.value || '';
      hsState.ecom.visible = 60;
      ecRenderGrid();
      return;
    }
    if (e.target.id === 'ecMinHeat') {
      hsState.ecom.minHeat = Number(e.target.value) || 0;
      const v = document.getElementById('ecMinHeatVal');
      if (v) v.textContent = String(hsState.ecom.minHeat);
      hsState.ecom.visible = 60;
      ecRenderGrid();
    }
  });
  document.addEventListener('change', (e) => {
    if (e.target.id === 'ecDate') {
      hsState.ecom.date = e.target.value;
      hsState.ecom.selectedId = '';
      ecLoad();
      return;
    }
    if (e.target.id === 'ecGroup') {
      hsState.ecom.group = e.target.value || '';
      hsState.ecom.visible = 60;
      ecRenderGrid();
      return;
    }
    if (e.target.id === 'trCategory') {
      hsState.trend.category = e.target.value || '';
      hsState.trend.auxGroup = '';
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    if (e.target.id === 'trEvidence') {
      hsState.trend.evidence = e.target.value || '';
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    if (e.target.id === 'trMinImp') {
      hsState.trend.minImp = Number(e.target.value) || 0;
      hsState.trend.visible = 30;
      trLoad();
      return;
    }
    if (e.target.id === 'trForm') {
      trSwitchForm(e.target.value);
      return;
    }
  });
}

async function initHotspotRadar() {
  if (!document.getElementById('hsList')) return;
  hsBindOnce();
  radarControlsBind();
  // 从其它页面切回时只恢复当前面板，不重复拉取热点/趋势数据。
  if (hsInited) {
    hsRenderMode();
    return;
  }
  hsInited = true;
  hsRenderMode();
  const ok = await hsLoadDays();
  if (ok) await hsLoad();
  // 首屏把爆款图/趋势的聚合数字一起补齐
  hsPrimeHeroStats().catch(() => {});
}

// ====== 消息渲染 ======
const EVENT_ICON = {
  init: '🚀', thinking: '💭', llm_call: '🧠', tool_use: '🔧', tool_result: '✅',
  assistant_text: '💬', result: '🏁', note: 'ℹ️', skill_stage: '📍',
  interrupted: '⏹', tool_warning: '⚠️',
  tool_confirm_request: '⏳', tool_confirm_result: '✅', user_question: '🙋',
  subagent_start: '🤖', subagent_text: '🗣️',
  subagent_tool_use: '🔧', subagent_tool_result: '✅', subagent_end: '🏁',
};

// 消息复制按钮（右下角常显，点按复制原文）+ 轻量 toast
function attachCopyBtn(div, text) {
  if (!text) return;
  const btn = document.createElement('button');
  btn.className = 'msg-copy-btn'; btn.type = 'button';
  btn.title = '复制内容'; btn.textContent = '⧉ 复制';
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; }
    catch (err) {
      // 剪贴板 API 不可用（非 https / 老浏览器）→ 降级 execCommand
      try {
        const ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        ok = document.execCommand('copy'); ta.remove();
      } catch (e2) { ok = false; }
    }
    btn.textContent = ok ? '✓ 已复制' : '✗ 失败';
    showToast(ok ? '已复制到剪贴板' : '复制失败（浏览器限制）');
    setTimeout(() => { btn.textContent = '⧉ 复制'; }, 1200);
  });
  div.appendChild(btn);
}

let _toastTimer = null;
function showToast(message) {
  let t = document.getElementById('wbtToast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'wbtToast'; t.className = 'wbt-toast';
    document.body.appendChild(t);
  }
  t.textContent = message;
  t.classList.add('show');
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => t.classList.remove('show'), 2200);
}

// ── 时间展示 ────────────────────────────────────────────────
// 消息/阶段的「发出时间」= 后端 created_at（秒）；阶段额外显示距本轮提问的耗时。
function fmtClock(tsSec) {
  if (!tsSec) return '';
  const d = new Date(tsSec * 1000);
  const pad = n => String(n).padStart(2, '0');
  const hm = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
  const now = new Date();
  const sameDay = d.getFullYear() === now.getFullYear()
    && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  return sameDay ? hm : `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hm}`;
}

function fmtElapsed(sec) {
  if (!isFinite(sec) || sec < 0) return '';
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  return `${m}m${String(Math.round(sec % 60)).padStart(2, '0')}s`;
}

function fmtFull(tsSec) {
  const d = new Date(tsSec * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} `
       + `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}

// 渲染时间行：用户/助手消息显示发出时间；阶段输出额外显示「距提问 +Xs」
function buildMsgTime(msg, opts) {
  const ts = Number(msg.created_at) || 0;
  if (!ts) return null;
  const el2 = document.createElement('div');
  el2.className = 'msg-time';
  const parts = [`<span class="mt-clock" title="${fmtFull(ts)}">${fmtClock(ts)}</span>`];
  if (msg.role === 'assistant') {
    const base = opts.stage
      ? (state.turnStartTs || state.lastUserTs)
      : state.lastUserTs;
    if (base && ts >= base) {
      parts.push(`<span class="mt-elapsed">${opts.stage ? '距提问 ' : '用时 '}+${fmtElapsed(ts - base)}</span>`);
    }
  }
  el2.innerHTML = parts.join('<span class="mt-sep">·</span>');
  return el2;
}

function renderMessage(msg, opts = {}) {
  if (msg.role === 'tool') return;
  if (!(msg.text || '').trim() && !(msg.artifacts || []).length
      && !(msg.events || []).length) return;   // 空消息不占位
  const div = document.createElement('div');
  div.className = 'msg ' + (msg.role === 'user' ? 'user'
    : (opts.stage ? 'assistant stage-output' : 'assistant'));
  div.dataset.idx = msg.idx;
  if (msg.role === 'user') {
    const fullText = msg.text || '';
    const visible = visibleMessageText(fullText);
    const attach = parseAttachmentsFromText(fullText);
    div.textContent = visible;
    if (attach.length) {
      const strip = document.createElement('div');
      strip.className = 'attachment-strip msg-attachments';
      attach.forEach(d => strip.appendChild(buildMessageAttachment(d)));
      div.appendChild(strip);
    }
    if (Number(msg.created_at)) state.lastUserTs = Number(msg.created_at);
    const ut = buildMsgTime(msg, opts);
    if (ut) div.appendChild(ut);
    attachCopyBtn(div, visible);
    el.messages.appendChild(div);
    scrollMessagesToBottom();
    return;
  }
  if (msg.events && msg.events.length) div.appendChild(renderTimeline(msg));
  const textNode = document.createElement('div');
  textNode.className = 'final-text md-body';
  textNode.innerHTML = renderMarkdown(msg.text || '');
  div.appendChild(textNode);
  if (msg.tool_calls && msg.tool_calls.length) {
    const tc = document.createElement('div');
    tc.className = 'tool-call';
    tc.innerHTML = toolChipsHTML(msg.tool_calls);
    if (tc.innerHTML) div.appendChild(tc);
  }
  if (msg.artifacts && msg.artifacts.length) {
    const uniqArtifacts = dedupeArtifacts(msg.artifacts);
    for (const a of uniqArtifacts.slice(0, 6)) {
      a._msgIdx = msg.idx;
      div.appendChild(buildInlineArtifact(a));
    }
    const image = uniqArtifacts.find(a => artifactKind(a) === 'image');
    if (image) renderArtifact(image);
  }
  const mt = buildMsgTime(msg, opts);
  if (mt) div.appendChild(mt);
  attachCopyBtn(div, msg.text || '');
  el.messages.appendChild(div);
  scrollMessagesToBottom();
}

// 对话内产物卡：缩略图 + 语义标题 + 定位画布 / 下载
function buildInlineArtifact(a) {
  const kind = artifactKind(a);
  const url = artifactDisplayUrl(a);
  const title = artifactTitle(a);
  const actions = [];
  const addAction = (label, fn) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'action-btn'; b.textContent = label;
    b.addEventListener('click', (e) => { e.stopPropagation(); fn(); });
    actions.push(b);
  };
  const locate = () => {
    if (window.CbWorkbench && window.CbWorkbench.focusArtifact) {
      window.CbWorkbench.focusArtifact(a);
    } else {
      insertArtifactToCanvas(a);
    }
  };

  if (kind === 'archive') {
    const card = document.createElement('div');
    card.className = 'inline-archive';
    card.innerHTML = `<span class="ia-icon">🗜️</span>
      <span class="ia-meta"><b>${escapeHtml((a.path || a.title || '文件包').split('/').pop())}</b>
      <span>${escapeHtml(formatBytes(a.size_bytes) || '文件包')}</span></span>`;
    const dl = document.createElement('button');
    dl.type = 'button'; dl.className = 'action-btn'; dl.textContent = '下载';
    dl.addEventListener('click', (e) => { e.stopPropagation(); downloadArtifact(url, a); });
    card.appendChild(dl);
    return card;
  }

  const wrap = document.createElement('figure');
  wrap.className = 'inline-artifact';
  wrap.dataset.artifactUrl = url || '';
  if (a.display_id) wrap.dataset.displayId = a.display_id;
  wrap.style.margin = '0';

  if (kind === 'nine_grid') {
    const grid = document.createElement('div');
    grid.className = 'inline-nine-grid';
    const rows = Array.isArray(a.rows) ? a.rows : [];
    for (let r = 0; r < 3; r += 1) {
      for (let c = 0; c < 3; c += 1) {
        const cell = (rows[r] || [])[c] || {};
        const img = document.createElement('img');
        if (cell.url) img.src = cell.url;
        img.alt = `G${r * 3 + c + 1}`;
        img.loading = 'lazy';
        grid.appendChild(img);
      }
    }
    wrap.appendChild(grid);
  } else if (kind === 'video') {
    const v = document.createElement('video');
    v.controls = true; v.preload = 'metadata'; v.src = url;
    wrap.appendChild(v);
  } else if (kind === 'html') {
    const f = document.createElement('iframe');
    f.sandbox = 'allow-scripts allow-forms allow-popups allow-same-origin';
    f.src = url; f.loading = 'lazy'; f.title = title;
    wrap.appendChild(f);
  } else if (kind === 'markdown') {
    const md = document.createElement('div');
    md.className = 'inline-markdown md-body';
    md.innerHTML = renderMarkdown(a.content || '');
    if (!a.content || a.content_truncated) {
      fetch(url).then(r => r.text()).then(t => { md.innerHTML = renderMarkdown(t || ''); })
        .catch(() => { md.textContent = 'Markdown 加载失败'; });
    }
    wrap.appendChild(md);
  } else {
    const img = document.createElement('img');
    img.src = url; img.alt = title; img.loading = 'lazy';
    wrap.appendChild(img);
  }

  const copy = document.createElement('div');
  copy.className = 'ia-copy';
  const titleEl = document.createElement('div');
  titleEl.className = 'ia-title'; titleEl.textContent = title; titleEl.title = title;
  const meta = document.createElement('div');
  meta.className = 'ia-meta';
  if (kind === 'nine_grid') {
    const ready = (a.rows || []).flat().filter(c => c && c.url).length;
    meta.textContent = `九图 · ${ready} 张 · ${a.display_id || ''}`;
  } else if (kind === 'image') {
    meta.textContent = a.width && a.height ? `${a.width}×${a.height}` : '图片产物';
  } else if (kind === 'video') meta.textContent = '视频产物';
  else if (kind === 'html') meta.textContent = 'HTML 产物';
  else if (kind === 'markdown') meta.textContent = 'Markdown 文档';
  copy.appendChild(titleEl); copy.appendChild(meta);

  const actionRow = document.createElement('div');
  actionRow.className = 'actions';
  if (kind !== 'markdown') addAction('定位到画布', locate);
  if (kind === 'archive' || kind === 'markdown') addAction('下载', () => downloadArtifact(url, a));
  else if (kind === 'image') addAction('下载', () => downloadArtifact(url, a));
  else addAction(kind === 'html' ? '打开' : '查看', () => window.open(url, '_blank'));
  actions.forEach(btn => actionRow.appendChild(btn));
  copy.appendChild(actionRow);
  wrap.appendChild(copy);
  return wrap;
}

// ── 画布（焦点布局：最新产物放大居中，历史产物 50% 缩小在周边）──
const CANVAS_TILE = 300;    // 默认网格单元宽
const CANVAS_STRIDE = 460;  // 网格列距（取最宽节点 html 420 + 余量，保证不重叠）
const CANVAS_GAP = 18;      // 网格间距
const CANVAS_LEFT = 440;    // 画布起始横坐标（避开左侧对话浮卡）
const CANVAS_MANUAL_W = 240;
const HTML_BASE_W = 420;    // html 节点逻辑画布尺寸（scale=1 时）
const HTML_BASE_H = 560;
const SCALE_MIN = 0.3, SCALE_MAX = 2.5, SCALE_STEP = 1.25;
// 焦点布局参数
const CANVAS_HIST_SCALE = 0.5;                    // 历史产物 = 默认大小 50%
const CANVAS_HIST_W = Math.round(CANVAS_TILE * CANVAS_HIST_SCALE);   // 150
const CANVAS_HIST_BODY_H = 150;                   // 历史 img/video 固定内容高（确定性堆叠）
const CANVAS_FEAT_SCALE = 1.2;                    // html 焦点放大倍数
const CANVAS_FEAT_MIN_W = 380, CANVAS_FEAT_MAX_W = 520;
// 注意：这个计数器的声明必须早于任何可能调用 clearCanvasNodes 的路径。
// bootstrap() 在模块末尾同步启动并会 await switchSession()，而 switchSession
// 内会调 clearCanvasNodes()。一旦本声明挪到画布相关代码块之后，模块执行到
// 那里之前若 bootstrap 已经切过会话，就会抛
// `Cannot access 'canvasAutoSeq' before initialization`（TDZ），
// 整个 switchSession 失败——表现为「点会话没反应 / 页面像卡住」。
let canvasAutoSeq = 0;

const KIND_ICON = {
  image: '🖼️', video: '🎬', html: '📄', nine_grid: '▦',
  archive: '🗜️', markdown: '📝',
};

function artifactKind(a) {
  const t = String((a && a.type) || '').toLowerCase();
  if (t === 'zip' || t === 'archive') return 'archive';
  if (t === 'md' || t === 'markdown') return 'markdown';
  if (t) return t;
  const u = String(a && (a.url || a.html_url || a.video_url
    || a.archive_url || a.markdown_url) || '');
  if (/\.(zip)($|\?)/i.test(u)) return 'archive';
  if (/\.(md|markdown)($|\?)/i.test(u)) return 'markdown';
  if (/\.(mp4|webm|mov)($|\?)/i.test(u)) return 'video';
  if (/\.html?($|\?)/i.test(u)) return 'html';
  return 'image';
}
function artifactHash(a) {
  const h = String((a && (a.content_sha256 || a.sha256 || a.content_hash)) || '')
    .trim().toLowerCase();
  return /^[0-9a-f]{64}$/.test(h) ? h : '';
}

function artifactDedupeKey(a) {
  return artifactHash(a) || String((a && (a.display_id || artifactDisplayUrl(a))) || '');
}

function dedupeArtifacts(list) {
  const out = [];
  const seen = new Set();
  for (const a of list || []) {
    const key = artifactDedupeKey(a);
    if (key && seen.has(key)) continue;
    if (key) seen.add(key);
    out.push(a);
  }
  return out;
}

function artifactDisplayUrl(a) {
  return String(a && (a.url || a.html_url || a.video_url
    || a.archive_url || a.markdown_url || a.image_url) || '');
}
function artifactTitle(a) {
  const k = artifactKind(a);
  if (a.title) return String(a.title);
  if (k === 'nine_grid') return '九图展示' + (a.display_id ? ` · ${a.display_id}` : '');
  if (a.source_tool === 'message_link' && a.title) return String(a.title);
  const base = String(a.path || a.prompt || '').split('/').filter(Boolean).pop() || '';
  if (base) return base.slice(0, 48);
  if (k === 'video') return '视频产物';
  if (k === 'html') return 'HTML 产物';
  if (k === 'archive') return '文件包';
  if (k === 'markdown') return 'Markdown 文档';
  if (a.width && a.height) return `生成图片 · ${a.width}×${a.height}`;
  return '生成图片';
}

function formatBytes(n) {
  const v = Number(n) || 0;
  if (v <= 0) return '';
  if (v < 1024) return v + ' B';
  if (v < 1024 * 1024) return (v / 1024).toFixed(1) + ' KB';
  return (v / 1024 / 1024).toFixed(2) + ' MB';
}

// 与会话文件服务同源的下载/预览 URL：
//   相对路径（outputs/x.zip、/workspace/outputs/x.zip）→ /api/chat/(share/…)/files?path=…
//   已是 http(s)/api/static/# 的原样返回。
function isWorkspaceFileHref(href) {
  const h = String(href || '').trim();
  if (!h || /^(?:https?:|mailto:|tel:|#|\/api\/|\/static\/|\/share\/)/i.test(h)) return false;
  return /\.(zip|md|markdown|html?|json|txt|mp4|webm|mov|png|jpe?g|webp|gif)($|[?#])/i.test(h);
}
function workspaceFileUrl(href, download) {
  const h = String(href || '').trim();
  if (!isWorkspaceFileHref(h)) return h;
  let rel = h.replace(/^\.\//, '').replace(/[?#].*$/, '');
  const path = rel.startsWith('/workspace/')
    ? rel : '/workspace/' + rel.replace(/^\/+/, '');
  const enc = encodeURIComponent(path).replace(/%2F/g, '/');
  const base = state.shareToken
    ? `/api/chat/share/${encodeURIComponent(state.shareToken)}/files`
    : (state.currentSid
      ? `/api/chat/sessions/${encodeURIComponent(state.currentSid)}/files` : '');
  if (!base) return h;
  return `${base}?path=${enc}${download ? '&download=1' : ''}`;
}
function artifactDownloadUrl(url) {
  const u = String(url || '');
  if (!u) return u;
  return u + (u.includes('?') ? '&' : '?') + 'download=1';
}

function downloadArtifact(url, a) {
  const aEl = document.createElement('a');
  aEl.href = artifactDownloadUrl(url);
  const name = String((a && (a.path || a.title)) || '').split('/').pop();
  aEl.download = name || artifactTitle(a || {}) || 'artifact';
  document.body.appendChild(aEl); aEl.click(); aEl.remove();
}

// 回复正文里的相对文件链接（outputs/pkg.zip、report.md）也当产物：
// 老会话没走 open_result_view，画布仍能显示文件包 / Markdown。
function fileArtifactsFromText(text) {
  const out = [];
  const re = /\[([^\]]+)\]\(([^)\s]+)\)/g;
  let m;
  while ((m = re.exec(String(text || '')))) {
    const href = m[2];
    if (!isWorkspaceFileHref(href)) continue;
    const rel = href.replace(/^\.\//, '').replace(/[?#].*$/, '');
    let type = '';
    if (/\.zip$/i.test(rel)) type = 'archive';
    else if (/\.(md|markdown)$/i.test(rel)) type = 'markdown';
    else if (/\.html?$/i.test(rel)) type = 'html';
    if (!type) continue;
    const url = workspaceFileUrl(href, false);
    if (out.some(a => a.url === url)) continue;
    out.push({ type, url, path: rel, title: m[1], source_tool: 'message_link' });
  }
  return out;
}

function findCanvasNodeByUrl(url) {
  if (!el.canvasStage || !url) return null;
  return Array.from(el.canvasStage.querySelectorAll('.canvas-node'))
    .find(n => n.dataset.url === url) || null;
}

function findCanvasNodeByHash(hash) {
  if (!el.canvasStage || !hash) return null;
  return Array.from(el.canvasStage.querySelectorAll('.canvas-node'))
    .find(n => n.dataset.hash === hash) || null;
}

function clearCanvasNodes() {
  if (!el.canvasStage) return;
  el.canvasStage.querySelectorAll('.canvas-node').forEach(n => n.remove());
  canvasAutoSeq = 0;
  if (el.canvasEmpty) el.canvasEmpty.hidden = false;
}

function _canvasEmptyCheck() {
  if (el.canvasEmpty) el.canvasEmpty.hidden =
    !!el.canvasStage && el.canvasStage.querySelector('.canvas-node');
}

// ── 焦点布局：最新自动产物放大居中；历史产物缩到 50% 排在两侧周边 ──
function _canvasChatRight() {
  // 对话浮卡右缘（画布坐标系）：焦点居中要避开浮卡
  if (el.chatFloater && el.canvasStage) {
    const fr = el.chatFloater.getBoundingClientRect();
    const sr = el.canvasStage.getBoundingClientRect();
    const right = fr.right - sr.left;
    if (right > 100 && fr.width > 50) return right;   // 折叠态 rect 异常时回退
  }
  return 560;
}

function _nodeKindOf(node) {
  if (node.classList.contains('kind-html')) return 'html';
  if (node.classList.contains('kind-video')) return 'video';
  if (node.classList.contains('kind-nine_grid')) return 'nine_grid';
  if (node.classList.contains('kind-archive')) return 'archive';
  if (node.classList.contains('kind-markdown')) return 'markdown';
  return 'image';
}

function _demoteCanvasNode(node) {
  node.classList.add('canvas-node-history');
  node.classList.remove('canvas-node-featured');
  if (_nodeKindOf(node) === 'html') {
    node.dataset.scale = String(CANVAS_HIST_SCALE);
    applyHtmlScale(node);            // 宽高按 scale 定（210×280）
  } else if (_nodeKindOf(node) === 'nine_grid') {
    node.style.width = 220 + 'px';   // 3×3 缩到 150 会裁掉整行
  } else {
    node.style.width = CANVAS_HIST_W + 'px';   // 高度由 CSS 定高（150）保证堆叠确定性
  }
}

// 多套九图：按可用宽度分列，全部保持可读尺寸（不做 150px 历史缩略）
function layoutNineGridGroup(nodes, chatR, freeW, stageH) {
  const gap = 16;
  const n = nodes.length;
  const cols = Math.max(1, Math.min(n, Math.floor((freeW + gap) / (360 + gap))));
  const rows = Math.ceil(n / cols);
  // 宽度只受可用宽度限制；纵向放不下时靠拖动画布查看，不把九图压到看不清
  const cellW = Math.max(300, Math.min(560, Math.floor((freeW - (cols - 1) * gap) / cols)));
  const groupW = cols * cellW + (cols - 1) * gap;
  const groupH = rows * (cellW + 74) + (rows - 1) * gap;
  const left0 = Math.round(Math.max(chatR + 16, chatR + (freeW - groupW) / 2));
  const top0 = Math.round(Math.max(20, (stageH - groupH) / 2));
  nodes.forEach((node, i) => {
    const col = i % cols, row = Math.floor(i / cols);
    node.classList.add('canvas-node-featured');
    node.classList.remove('canvas-node-history');
    node.style.width = cellW + 'px';
    node.style.left = (left0 + col * (cellW + gap)) + 'px';
    node.style.top = (top0 + row * (cellW + 74 + gap)) + 'px';
    node.style.zIndex = '30';
  });
  // 返回底边（按计算尺寸，不读 offsetHeight：会话加载时画布可能尚未显示，读到 0）
  return top0 + groupH;
}

// 非九图产物：缩成 50% 历史卡，排在焦点下方两列流式
function layoutHistoryBelow(nodes, belowTop, chatR, freeW) {
  const gap = 16, pad = 18;
  nodes.forEach(_demoteCanvasNode);
  const colW = Math.round(HTML_BASE_W * CANVAS_HIST_SCALE) + gap;
  const cols = Math.max(1, Math.floor(freeW / colW));
  nodes.forEach((n, i) => {
    const col = i % cols, row = Math.floor(i / cols);
    n.style.left = Math.round(chatR + pad + col * colW
      + Math.max(0, (freeW - cols * colW + gap) / 2)) + 'px';
    n.style.top = Math.round(belowTop + row * (CANVAS_HIST_BODY_H + 34 + gap)) + 'px';
    n.style.zIndex = '5';
  });
}

function layoutCanvas() {
  const stage = el.canvasStage;
  if (!stage) return;
  const stageW = stage.clientWidth || 1200;
  const stageH = stage.clientHeight || 800;
  const chatR = _canvasChatRight();
  const freeW = Math.max(360, stageW - chatR - 24);
  const autoNodes = Array.from(stage.querySelectorAll('.canvas-node[data-auto="1"]'));
  if (!autoNodes.length) return;
  // 九图是「最终展示物」：优先让它做焦点节点（即使之后还有别的产物）
  const nineNodes = autoNodes.filter(n => _nodeKindOf(n) === 'nine_grid');
  const featured = nineNodes.length ? nineNodes[nineNodes.length - 1]
                                    : autoNodes[autoNodes.length - 1];
  const history = autoNodes.filter(n => n !== featured);

  // ── 多套九图（多个人群各一套）：并排/分行全部保持可读尺寸 ──
  // 旧逻辑只把最后一套当焦点放大，其余九图被压成 150px 小卡塞在视口下方，看起来像只有一套。
  if (nineNodes.length > 1) {
    const bottom = layoutNineGridGroup(nineNodes, chatR, freeW, stageH);
    const rest = autoNodes.filter(n => !nineNodes.includes(n));
    if (rest.length) layoutHistoryBelow(rest, bottom + 24, chatR, freeW);
    return;
  }

  // ── 最新产物：放大 + 自由区居中 ──
  const fkind = _nodeKindOf(featured);
  const isHtml = fkind === 'html';
  const isNine = fkind === 'nine_grid';
  const isMarkdown = fkind === 'markdown';
  let fw, fh;
  if (isHtml) {
    const bw = Number(featured.dataset.baseW) || HTML_BASE_W;
    const bh = Number(featured.dataset.baseH) || HTML_BASE_H;
    // 按可用区域等比适配（9:16 竖版在 1000px 高的工作区里 1.2 倍会超出屏幕）
    const fit = Math.min(CANVAS_FEAT_SCALE,
      (stageH - 120) / bh, (freeW - 80) / bw);
    const s2 = Math.max(0.35, Math.min(CANVAS_FEAT_SCALE, fit));
    fw = Math.round(bw * s2);
    fh = Math.round(bh * s2);
    featured.dataset.scale = String(s2);
  } else if (isNine) {
    // 九宫格：按可用区域最大化（正方形），并给拖拽条/元信息留高度
    const availW = Math.max(360, freeW - 40);
    const availH = Math.max(360, stageH - 150);
    fw = Math.min(820, availW, availH - 74);
    fw = Math.max(CANVAS_FEAT_MIN_W, Math.round(fw));
    fh = fw + 74;
  } else if (isMarkdown) {
    // Markdown 文档：横向加宽、纵向固定内容高度（CSS 内滚动）
    fw = Math.round(Math.min(560, Math.max(CANVAS_FEAT_MIN_W, freeW * 0.55)));
    fh = 620;
  } else {
    fw = CANVAS_FEAT_MIN_W;
    fh = fw;
  }
  // 历史轨预留（html 历史节点最宽 210）；空间不够放两侧轨时，历史改排焦点下方
  const RAIL_W = Math.round(HTML_BASE_W * CANVAS_HIST_SCALE) + 18;   // 228
  // 九宫格不使用两侧卫星轨（历史改排到下方），把横向空间全留给九图
  const sideRails = !isNine && (history.length === 0
    || (freeW - 2 * RAIL_W >= Math.max(fw, CANVAS_FEAT_MIN_W)));
  if (!isHtml && !isNine && !isMarkdown) {
    fw = sideRails && history.length
      ? Math.min(CANVAS_FEAT_MAX_W, Math.max(CANVAS_FEAT_MIN_W, Math.floor(freeW - 2 * RAIL_W)))
      : Math.min(CANVAS_FEAT_MAX_W, Math.max(CANVAS_FEAT_MIN_W, Math.floor(freeW * 0.5)));
    fh = fw;
  }
  if (isHtml) {
    applyHtmlScale(featured);   // scale 已在上面按可用区域算好
  } else {
    featured.style.width = fw + 'px';
  }
  const cx = chatR + freeW / 2;
  const fLeft = Math.round(Math.max(chatR + 16, cx - fw / 2));
  const fTop = Math.round(Math.max(36, (stageH - fh) / 2));
  featured.classList.add('canvas-node-featured');
  featured.classList.remove('canvas-node-history');
  featured.style.left = fLeft + 'px';
  featured.style.top = fTop + 'px';
  featured.style.zIndex = '30';

  if (!history.length) return;
  const gap = 16, pad = 30;

  // ── 历史产物：50% 大小 ──
  history.forEach(_demoteCanvasNode);

  if (sideRails) {
    // 两侧卫星轨：贴着焦点节点左右均衡堆叠（先填矮的一侧；超出视口继续往下）
    let yL = pad, yR = pad;
    history.forEach((n) => {
      const w = n.offsetWidth || CANVAS_HIST_W;
      const h = n.offsetHeight || (CANVAS_HIST_BODY_H + 34);
      let left, top;
      if (yL <= yR) { left = fLeft - gap - w; top = yL; yL += h + gap; }
      else { left = fLeft + fw + gap; top = yR; yR += h + gap; }
      n.style.left = Math.round(left) + 'px';
      n.style.top = Math.round(top) + 'px';
      n.style.zIndex = '5';
    });
  } else {
    // 窄屏：历史排焦点正下方，两列流式（画布可滚动，超出视口继续）
    const belowTop = fTop + fh + 24;
    const colW = Math.round(HTML_BASE_W * CANVAS_HIST_SCALE) + gap;   // 226
    const cols = Math.max(1, Math.floor(freeW / colW));
    history.forEach((n, i) => {
      const col = i % cols;
      const row = Math.floor(i / cols);
      n.style.left = Math.round(chatR + pad + col * colW
        + Math.max(0, (freeW - cols * colW + gap) / 2)) + 'px';
      n.style.top = Math.round(belowTop + row * (CANVAS_HIST_BODY_H + 34 + gap)) + 'px';
      n.style.zIndex = '5';
    });
  }
}

// 最终产物自动上画布；同一产物已在画布上则跳过
function autoShowArtifact(a) {
  if (!a) return;
  // 九图展示没有单一 url：按 display_id 去重后直接插画布
  if (a.type === 'nine_grid' || a.display_id) {
    insertArtifactToCanvas(a, { auto: true });
    return;
  }
  const url = artifactDisplayUrl(a);
  const hash = artifactHash(a);
  if (hash && findCanvasNodeByHash(hash)) return;
  if (!url || findCanvasNodeByUrl(url)) return;
  insertArtifactToCanvas(a, { auto: true });
}

function insertArtifactToCanvas(a, opts) {
  const auto = !!(opts && opts.auto);
  const kind = artifactKind(a);
  const url = artifactDisplayUrl(a);
  const displayId = a && a.display_id ? String(a.display_id) : '';
  if (!el.canvasStage) { if (!auto && url) window.open(url, '_blank'); return; }
  // 九图：同一 display_id 只保留一个画布节点（重复 show_media 刷新用）
  const contentHash = artifactHash(a);
  if (contentHash) {
    const byHash = findCanvasNodeByHash(contentHash);
    if (byHash) {
      if (!auto) {
        byHash.classList.remove('canvas-node-flash');
        void byHash.offsetWidth;
        byHash.classList.add('canvas-node-flash');
        setTimeout(() => byHash.classList.remove('canvas-node-flash'), 1000);
      }
      return;
    }
  }
  if (displayId) {
    const exists = Array.from(el.canvasStage.querySelectorAll('.canvas-node'))
      .find(n => n.dataset.displayId === displayId);
    if (exists) return;
  }
  if (url) {
    const existing = findCanvasNodeByUrl(url);
    if (existing) {
      // 手动「插入画布」但已在画布上 → 闪一下提示位置
      if (!auto) {
        existing.classList.remove('canvas-node-flash');
        void existing.offsetWidth;
        existing.classList.add('canvas-node-flash');
        setTimeout(() => existing.classList.remove('canvas-node-flash'), 1000);
      }
      return;
    }
  }
  if (el.canvasEmpty) el.canvasEmpty.hidden = true;
  const node = document.createElement('div');
  node.className = `canvas-node kind-${kind}`;
  const w = auto
    ? (kind === 'html' || kind === 'markdown' ? HTML_BASE_W
      : kind === 'nine_grid' ? 520
      : kind === 'archive' ? 340
      : CANVAS_TILE)
    : CANVAS_MANUAL_W;
  const stageW = el.canvasStage.clientWidth || 1200;
  const stageH = el.canvasStage.clientHeight || 800;
  let left, top;
  if (auto) {
    // 焦点布局：位置由 layoutCanvas() 统一分配（最新居中放大，旧的缩小到周边）；
    // 这里只给临时占位，防止闪烁
    left = CANVAS_LEFT; top = 28;
  } else {
    left = CANVAS_LEFT + 20 + Math.random() * Math.max(50, stageW - CANVAS_LEFT - w - 40);
    top = 40 + Math.random() * Math.max(50, stageH - 320);
  }
  node.style.left = Math.round(left) + 'px';
  node.style.top = Math.round(top) + 'px';
  node.style.width = w + 'px';
  if (url) node.dataset.url = url;
  if (displayId) node.dataset.displayId = displayId;
  if (contentHash) node.dataset.hash = contentHash;
  if (a && a._msgIdx != null) node.dataset.msgIdx = String(a._msgIdx);
  if (auto) node.dataset.auto = '1';

  // ── 节点结构：拖拽条（含工具栏）+ 媒体体 + 元信息 ──
  const bar = document.createElement('div');
  bar.className = 'canvas-node-bar';
  bar.innerHTML = `
    <span class="canvas-node-kind">${KIND_ICON[kind] || '📦'}</span>
    <span class="canvas-node-title" title="${escapeAttr(artifactTitle(a))}">${escapeHtml(artifactTitle(a))}</span>
    <span class="canvas-node-tools">
      ${kind === 'html' ? `<button data-act="zoomout" title="缩小" aria-label="缩小">−</button>
      <span class="canvas-scale-label" data-role="scale-label">100%</span>
      <button data-act="zoomin" title="放大" aria-label="放大">＋</button>` : ''}
      ${a && a._msgIdx != null ? `<button data-act="locate-chat" title="定位到对话" aria-label="定位到对话">↩</button>` : ''}
      ${url ? `<button data-act="open" title="新标签打开" aria-label="新标签打开">↗</button>` : ''}
      ${url ? `<button data-act="download" title="下载" aria-label="下载">⬇</button>` : ''}
      <button data-act="remove" title="从画布移除" aria-label="从画布移除">✕</button>
    </span>`;
  node.appendChild(bar);

  // html 节点基准尺寸：优先用产物携带的设计尺寸（720×1080 等），避免固定 3:4
  // 造成左右留白/底部贴边；无元数据时退回默认 420×560
  if (kind === 'html') {
    const aw = Number(a.width) || 0, ah = Number(a.height) || 0;
    const bw = aw > 0 ? Math.min(720, aw) : HTML_BASE_W;
    const bh = (aw > 0 && ah > 0) ? Math.round(bw * ah / aw) : HTML_BASE_H;
    node.dataset.baseW = String(bw);
    node.dataset.baseH = String(bh);
  }

  const body = document.createElement('div');
  body.className = 'canvas-node-body';
  if (kind === 'video') {
    const v = document.createElement('video');
    v.controls = true; v.preload = 'metadata'; v.src = url;
    body.appendChild(v);
  } else if (kind === 'html') {
    const f = document.createElement('iframe');
    f.sandbox = 'allow-scripts allow-forms allow-popups allow-same-origin';
    f.src = url; f.loading = 'lazy';
    body.appendChild(f);
  } else if (kind === 'nine_grid') {
    const grid = document.createElement('div');
    grid.className = 'canvas-nine-grid';
    const rows = Array.isArray(a.rows) ? a.rows : [];
    rows.forEach((row, ri) => (row || []).forEach((cell, ci) => {
      const c = cell || {};
      const cellEl = document.createElement('div');
      cellEl.className = 'cg-cell';
      cellEl.dataset.cell = String(ri * 3 + ci + 1);
      if (c.url) cellEl.dataset.url = c.url;
      if (c.status && c.status !== 'ready') cellEl.classList.add('cg-bad');
      if (c.status && c.status !== 'ready') cellEl.title = c.status;
      if (c.url) {
        const img = document.createElement('img');
        img.src = c.url; img.alt = `G${ri * 3 + ci + 1}`; img.loading = 'lazy';
        cellEl.appendChild(img);
      } else {
        const ph = document.createElement('span');
        ph.className = 'cg-ph'; ph.textContent = c.status || '未就绪';
        cellEl.appendChild(ph);
      }
      const tag = document.createElement('span');
      tag.className = 'cg-label'; tag.textContent = `G${ri * 3 + ci + 1}`;
      cellEl.appendChild(tag);
      grid.appendChild(cellEl);
    }));
    body.appendChild(grid);
  } else if (kind === 'archive') {
    // 文件包卡：图标 + 文件名 + 大小 + 下载按钮（点击直达会话文件服务）
    const card = document.createElement('div');
    card.className = 'canvas-archive';
    const icon = document.createElement('div');
    icon.className = 'ca-icon';
    icon.textContent = '🗜️';
    const meta = document.createElement('div');
    meta.className = 'ca-meta';
    const name = document.createElement('div');
    name.className = 'ca-name';
    name.textContent = (a.path || a.title || '').split('/').pop() || '文件包';
    name.title = a.path || '';
    const size = document.createElement('div');
    size.className = 'ca-size';
    size.textContent = formatBytes(a.size_bytes) || '点击下载';
    meta.appendChild(name); meta.appendChild(size);
    const dl = document.createElement('a');
    dl.className = 'ca-dl';
    dl.href = artifactDownloadUrl(url);
    dl.textContent = '下载';
    dl.setAttribute('download', '');
    dl.addEventListener('click', (e) => e.stopPropagation());
    card.appendChild(icon); card.appendChild(meta); card.appendChild(dl);
    // 整张卡都可点下载（历史小卡隐藏按钮时仍能点）
    card.style.cursor = 'pointer';
    card.title = '点击下载 ' + name.textContent;
    card.addEventListener('click', () => downloadArtifact(url, a));
    body.appendChild(card);
  } else if (kind === 'markdown') {
    // Markdown 节点：正文按 md 渲染（类似 html 预览），可滚动
    const md = document.createElement('div');
    md.className = 'canvas-md md-body';
    md.innerHTML = renderMarkdown(a.content || '');
    if (!a.content || a.content_truncated) {
      md.innerHTML = '<p class="dim">正在加载 Markdown…</p>';
      fetch(url).then(r => r.text()).then(txt => {
        md.innerHTML = renderMarkdown(txt || '');
      }).catch(() => {
        md.innerHTML = '<p class="dim">Markdown 加载失败</p>';
      });
    }
    body.appendChild(md);
  } else {
    const img = document.createElement('img');
    img.src = url; img.alt = 'artifact';
    body.appendChild(img);
    if (auto) {
      // 图片高度加载后才知道：若本节点是焦点节点，按真实高度重新垂直居中
      img.addEventListener('load', () => {
        node.dataset.h = node.offsetHeight;
        if (node.classList.contains('canvas-node-featured') && el.canvasStage) {
          const stageH = el.canvasStage.clientHeight || 800;
          node.style.top = Math.round(Math.max(36, (stageH - node.offsetHeight) / 2)) + 'px';
        }
      }, { once: true });
    }
  }
  node.appendChild(body);

  if (kind === 'nine_grid') {
    const meta = document.createElement('div');
    meta.className = 'meta';
    meta.textContent = `${a.display_id || ''} · 3×3 九宫格`;
    node.appendChild(meta);
  } else if (kind !== 'html' && (a.prompt || a.path)) {
    const meta = document.createElement('div');
    meta.className = 'meta';
    const raw = a.path || a.prompt || '';
    meta.textContent = raw.slice(0, 60);
    meta.title = raw;
    node.appendChild(meta);
  } else if (kind === 'html') {
    // 路径不再占一行（深色条会像"黑框"压住内容）；完整路径放拖拽条 tooltip
    bar.title = (a.path || a.url || '') + '（点 🔗 新标签打开 / ⬇ 下载）';
  }
  el.canvasStage.appendChild(node);

  // html 节点：按 scale 渲染（iframe 逻辑尺寸固定，transform 等比缩放）
  if (kind === 'html') {
    node.dataset.scale = '1';
    applyHtmlScale(node);
  }
  // 角点缩放/调宽手柄（所有类型）
  makeNodeResizable(node, a);

  // 工具栏动作
  bar.addEventListener('click', (e) => {
    const act = e.target.dataset && e.target.dataset.act;
    if (!act) return;
    e.stopPropagation();
    if (act === 'open' && url) {
      if (artifactKind(a) === 'archive') downloadArtifact(url, a);
      else window.open(url, '_blank');
    } else if (act === 'download' && url) downloadArtifact(url, a);
    else if (act === 'locate-chat') {
      if (window.CbWorkbench && window.CbWorkbench.focusChatMessage) {
        window.CbWorkbench.focusChatMessage(a && a._msgIdx);
      }
    }
    else if (act === 'zoomin' || act === 'zoomout') {
      const s = parseFloat(node.dataset.scale || '1') || 1;
      node.dataset.scale = String(act === 'zoomin' ? s * SCALE_STEP : s / SCALE_STEP);
      applyHtmlScale(node);
    } else if (act === 'remove') {
      node.remove(); _canvasEmptyCheck();
    }
  });

  makeNodeDraggable(node, bar);
  // 自动产物：触发焦点布局（本节点放大居中，历史节点缩小到周边）
  if (auto) layoutCanvas();
  // 通知外部（预留）
  window.dispatchEvent(new CustomEvent('insert-to-canvas', { detail: a }));
}

// html 节点缩放：iframe 保持逻辑尺寸（HTML_BASE_W×H），transform: scale 等比缩放，
// 节点宽度跟随缩放后的内容宽度（浏览网页一样的「缩放」语义，布局不重排）
function applyHtmlScale(node) {
  const scale = Math.max(SCALE_MIN, Math.min(SCALE_MAX,
    parseFloat(node.dataset.scale || '1') || 1));
  node.dataset.scale = String(scale);
  const body = node.querySelector('.canvas-node-body');
  const f = body && body.querySelector('iframe');
  if (!f) return;
  const baseW = Number(node.dataset.baseW) || HTML_BASE_W;
  const baseH = Number(node.dataset.baseH) || HTML_BASE_H;
  f.style.width = baseW + 'px';
  f.style.height = baseH + 'px';
  f.style.transform = `scale(${scale})`;
  f.style.transformOrigin = '0 0';
  f.style.border = '0';
  f.style.position = 'absolute';   // 布局盒不参与流，避免未缩放高度撑破容器
  f.style.left = '0';
  f.style.top = '0';
  body.style.position = 'relative';
  body.style.overflow = 'hidden';  // 缩小时也不会溢出压住下方路径行
  const w = Math.round(baseW * scale);
  const h = Math.round(baseH * scale);
  body.style.width = w + 'px';
  body.style.height = h + 'px';
  node.style.width = w + 'px';
  const label = node.querySelector('[data-role="scale-label"]');
  if (label) label.textContent = Math.round(scale * 100) + '%';
}

// 角点手柄：html = 等比缩放（拖拽改 scale）；图片/视频 = 调宽（高度按比例自动）
function makeNodeResizable(node, a) {
  const kind = artifactKind(a);
  const handle = document.createElement('div');
  handle.className = 'canvas-node-resize';
  handle.title = kind === 'html' ? '拖拽缩放' : '拖拽调整宽度';
  node.appendChild(handle);
  handle.addEventListener('pointerdown', (e) => {
    e.stopPropagation(); e.preventDefault();
    // 关键：pointer capture —— 指针移入画布上其它节点的 iframe 区域时，
    // pointerup 会被 iframe 吞掉、父文档收不到（监听器泄漏 = 松手后持续缩放）。
    // capture 之后所有 move/up 都定向送到本元素，无论指针经过哪里。
    try { handle.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器忽略 */ }
    const startX = e.clientX;
    const startW = node.offsetWidth;
    const startScale = parseFloat(node.dataset.scale || '1') || 1;
    const zoom = () => (window.CbCanvasZoom && window.CbCanvasZoom.scale) || 1;
    const onMove = (ev) => {
      const dx = (ev.clientX - startX) / zoom();
      if (kind === 'html') {
        const s = startScale * (startW + dx) / startW;
        node.dataset.scale = String(s);
        applyHtmlScale(node);
      } else {
        node.style.width = Math.max(160, Math.round(startW + dx)) + 'px';
      }
    };
    const onUp = (ev) => {
      handle.removeEventListener('pointermove', onMove);
      handle.removeEventListener('pointerup', onUp);
      handle.removeEventListener('pointercancel', onUp);
      if (ev && ev.pointerId !== undefined) {
        try { handle.releasePointerCapture(ev.pointerId); } catch (err) {}
      }
    };
    handle.addEventListener('pointermove', onMove);
    handle.addEventListener('pointerup', onUp);
    handle.addEventListener('pointercancel', onUp);
  });
}

function makeNodeDraggable(node, handle) {
  const bar = handle || node;   // 默认整个节点可拖（图片）；视频/html 用拖拽条
  bar.style.cursor = 'grab';
  let sx = 0, sy = 0, startL = 0, startT = 0;
  bar.addEventListener('pointerdown', (e) => {
    if (e.target.closest('button') || e.target.closest('a')) return;
    if (bar !== node && e.target !== bar && !bar.contains(e.target)) return;
    // pointer capture：防止指针经过其它节点的 iframe 时 pointerup 被吞（拖拽卡死）
    try { bar.setPointerCapture(e.pointerId); } catch (err) { /* 老浏览器忽略 */ }
    sx = e.clientX; sy = e.clientY;
    startL = parseInt(node.style.left || 0, 10);
    startT = parseInt(node.style.top || 0, 10);
    node.style.zIndex = String(10 + (parseInt(node.style.zIndex || 0, 10) || 0));
    bar.style.cursor = 'grabbing';
    const zoom = () => (window.CbCanvasZoom && window.CbCanvasZoom.scale) || 1;
    const onMove = (ev) => {
      node.style.left = (startL + (ev.clientX - sx) / zoom()) + 'px';
      node.style.top = (startT + (ev.clientY - sy) / zoom()) + 'px';
    };
    const onUp = (ev) => {
      bar.style.cursor = 'grab';
      bar.removeEventListener('pointermove', onMove);
      bar.removeEventListener('pointerup', onUp);
      bar.removeEventListener('pointercancel', onUp);
      if (ev && ev.pointerId !== undefined) {
        try { bar.releasePointerCapture(ev.pointerId); } catch (err) {}
      }
    };
    bar.addEventListener('pointermove', onMove);
    bar.addEventListener('pointerup', onUp);
    bar.addEventListener('pointercancel', onUp);
    e.preventDefault();
  });
}

// 基础文件/shell 工具在最终消息里折叠显示（不淹没业务工具序列）
const BASIC_TOOLS = new Set(['Read', 'Write', 'Edit', 'MultiEdit', 'Glob', 'Grep',
  'Bash', 'NotebookEdit', 'bash_readonly', 'read_file', 'write_file', 'list_dir',
  'glob_files', 'grep_text']);
function summarizeToolCalls(tools) {
  return toolCallGroups(tools).map(g => `${g.label}${g.count > 1 ? ' ×' + g.count : ''}`).join(' · ');
}

function toolCallGroups(tools) {
  const L = window.CbToolLabels;
  const counts = new Map();
  for (const c of tools || []) {
    const raw = (c && c.tool) || c || '';
    if (!raw) continue;
    const label = L ? L.label(raw) : String(raw);
    const hit = counts.get(label) || { label, count: 0, raw: new Set() };
    hit.count += 1; hit.raw.add(L ? L.normalize(raw) : String(raw));
    counts.set(label, hit);
  }
  return Array.from(counts.values());
}

function toolChipsHTML(tools) {
  const groups = toolCallGroups(tools);
  if (!groups.length) return '';
  const shown = groups.slice(0, 4);
  const rest = groups.slice(4);
  const pill = (g) => `<span class="tool-pill" title="${escapeAttr(Array.from(g.raw).join(' / '))}">${escapeHtml(g.label)}${g.count > 1 ? ` ×${g.count}` : ''}</span>`;
  const more = rest.length
    ? `<details class="tool-call-more"><summary class="tool-pill more">+${rest.reduce((n, g) => n + g.count, 0)}</summary><pre>${escapeHtml(groups.map(g => `${g.label} ×${g.count}  (${Array.from(g.raw).join(', ')})`).join('\n'))}</pre></details>`
    : '';
  return shown.map(pill).join('') + more;
}

function fmtTimelineMs(ms) {
  const n = Number(ms || 0);
  if (!Number.isFinite(n) || n <= 0) return '0';
  if (n < 1000) return Math.round(n) + 'ms';
  if (n < 60000) return (n / 1000).toFixed(n < 10000 ? 1 : 0) + 's';
  const m = Math.floor(n / 60000);
  const s = Math.round((n % 60000) / 1000);
  return `${m}m ${String(s).padStart(2, '0')}s`;
}

function renderRunSummary(msg) {
  if (document.body.classList.contains('share-readonly')) return null;
  const events = msg.events || [];
  if (!events.length) return null;
  const result = [...events].reverse().find(e => e.type === 'result');
  const rd = (result && result.detail) || {};
  const llmEvents = events.filter(e => e.type === 'llm_call');
  const toolResults = events.filter(e => e.type === 'tool_result');
  const t0 = events[0]?.ts || 0;
  const tLast = events[events.length - 1]?.ts || t0;
  const totalMs = Number(rd.elapsed_ms || 0) || (t0 && tLast > t0 ? (tLast - t0) * 1000 : 0);
  if (!totalMs && !llmEvents.length && !result) return null;
  const toolWall = Number(rd.tool_wall_ms || 0)
    || toolResults.reduce((a, e) => a + Number((e.detail || {}).duration_ms || 0), 0);
  const waitMs = toolResults.reduce((a, e) => {
    const d = e.detail || {};
    return a + ((d.wait_user || String(d.tool || '').includes('ask_user_question'))
      ? Number(d.duration_ms || 0) : 0);
  }, 0);
  const llmMs = llmEvents.reduce((a, e) => a + Number((e.detail || {}).duration_ms || 0), 0);
  const outTokens = llmEvents.reduce((a, e) => a + Number((e.detail || {}).output_tokens || 0), 0);
  const genMs = llmEvents.reduce((a, e) => a + Number((e.detail || {}).generation_ms || 0), 0);
  const tokS = genMs > 0 && outTokens ? (outTokens / (genMs / 1000)).toFixed(1) : '';
  const modelOther = Math.max(0, totalMs - toolWall);
  const toolBusy = Math.max(0, toolWall - waitMs);
  const totalForBar = Math.max(1, toolBusy + waitMs + modelOther);
  const pct = (v) => Math.max(0, Math.min(100, Math.round(v / totalForBar * 100)));
  const slowest = rd.slowest_tool
    ? `${rd.slowest_tool} ${fmtTimelineMs(rd.slowest_ms)}` : '';
  const html = `<div class="run-summary">
    <div class="run-summary-head">
      <span class="run-kicker">运行详情</span>
      <span class="run-total">总耗时 ${fmtTimelineMs(totalMs)}</span>
    </div>
    <div class="run-phase-bar" title="工具 ${fmtTimelineMs(toolBusy)} · 等待用户 ${fmtTimelineMs(waitMs)} · 模型/其他 ${fmtTimelineMs(modelOther)}">
      <span class="run-seg run-tool" style="width:${pct(toolBusy)}%"></span>
      <span class="run-seg run-wait" style="width:${pct(waitMs)}%"></span>
      <span class="run-seg run-model" style="width:${pct(modelOther)}%"></span>
    </div>
    <div class="run-summary-metrics">
      <span>LLM <b>${llmEvents.length || rd.llm_calls || 0}</b> 次${llmMs ? ` · ${fmtTimelineMs(llmMs)}` : ''}</span>
      <span>工具 <b>${fmtTimelineMs(toolBusy)}</b></span>
      ${waitMs ? `<span>等待用户 <b>${fmtTimelineMs(waitMs)}</b></span>` : ''}
      ${slowest ? `<span>最慢 <b>${escapeHtml(slowest)}</b></span>` : ''}
      ${outTokens ? `<span>输出 <b>${outTokens}</b> tok${tokS ? ` · ${tokS} tok/s` : ''}</span>` : ''}
    </div>
  </div>`;
  const div = document.createElement('div');
  div.innerHTML = html;
  return div.firstElementChild;
}

function renderTimeline(msg) {
  const wrap = document.createElement('details');
  wrap.className = 'timeline';
  const summary = document.createElement('summary');
  const modelTag = msg.model
    ? `<span class="model-chip">model: ${escapeHtml(msg.model)}</span>` : '';
  const warns = (msg.events || []).filter(e => e.type === 'tool_warning');
  const warnTag = warns.length
    ? `<span class="model-chip warn-chip">⚠ 白名单外工具 ${warns.length}</span>` : '';
  const t0 = msg.events[0]?.ts || 0;
  const tLast = msg.events[msg.events.length - 1]?.ts || t0;
  const totalMs = t0 && tLast >= t0 ? (tLast - t0) * 1000 : 0;
  const result = [...(msg.events || [])].reverse().find(e => e.type === 'result');
  const failed = (result && result.detail && (result.detail.cancelled || result.detail.error))
    || (msg.events || []).some(e => e.type === 'tool_warning');
  const statusIcon = result ? (failed ? '!' : '✓') : '◌';
  summary.innerHTML = `<span class="wb-run-icon ${failed ? 'bad' : result ? 'ok' : 'run'}">${statusIcon}</span>
    <span class="wb-run-title">执行了 ${msg.events.length} 个步骤${totalMs ? ` · ${fmtTimelineMs(totalMs)}` : ''}</span>
    ${warnTag}${modelTag}`;
  wrap.appendChild(summary);
  const runSummary = renderRunSummary(msg);
  if (runSummary) wrap.appendChild(runSummary);
  const list = document.createElement('div');
  list.className = 'timeline-list';
  let prevTs = t0;
  for (const evt of msg.events) {
    list.appendChild(renderEventRow(evt, prevTs, t0));
    if (evt.ts) prevTs = evt.ts;
  }
  wrap.appendChild(list);
  // 有「白名单外工具」告警时自动展开，避免藏在折叠时间线里看不到
  if (warns.length) wrap.open = true;
  return wrap;
}

const EVENT_TYPE_LABEL = {
  init: '启动', thinking: '模型思考', llm_call: '模型调用', tool_use: '执行', tool_result: '返回',
  assistant_text: '阶段输出', skill_stage: '阶段', note: '提示', result: '结束',
  interrupted: '中断', tool_confirm_request: '确认', tool_confirm_result: '确认结果',
  user_question: '提问', tool_warning: '告警', canvas_artifact: '画布',
  subagent_start: '子任务', subagent_end: '子任务', subagent_text: '子任务',
  subagent_tool_use: '子任务', subagent_tool_result: '子任务',
};

function fileBase(p) {
  return String(p || '').split('/').filter(Boolean).pop() || '';
}

// 把底层工具调用翻译成「在做什么」，时间线/状态条不再直接显示 Bash/Read 这类原名
function toolAction(tool, args) {
  const a = args || {};
  const t = String(tool || '');
  if (t === 'Bash') {
    const desc = String(a.description || '').trim();
    if (desc) return desc;
    const cmd = String(a.command || '').trim();
    if (/^(ls|cat|head|tail|wc|file|stat|du|df|pwd)\b/.test(cmd)) return '查看文件';
    if (/^node\b/.test(cmd)) return '运行构建/校验脚本';
    if (/^python3?\b/.test(cmd)) return '运行脚本';
    if (/^(grep|rg)\b/.test(cmd)) return '检索文件内容';
    if (/^(find|ls)\b/.test(cmd)) return '查找文件';
    return '执行命令';
  }
  if (t === 'Read') return '查看 ' + (fileBase(a.file_path) || '文件');
  if (t === 'Write') return '写入 ' + (fileBase(a.file_path) || '文件');
  if (t === 'Edit') return '修改 ' + (fileBase(a.file_path) || '文件');
  if (t === 'Glob') return '查找文件 ' + (a.pattern || '');
  if (t === 'Grep') return '搜索 ' + (a.pattern || '');
  if (t === 'TaskCreate') return '创建任务清单';
  if (t === 'TaskUpdate') return '更新任务进度';
  if (t === 'TaskList' || t === 'TaskGet') return '查看任务清单';
  if (t === 'Skill') return '加载技能 ' + (a.skill || '');
  if (t === 'Agent') return '委派子任务';
  if (t.includes('run_skill_script')) return '运行 ' + (a.skill || 'skill') + '/' + (a.script || '脚本');
  if (t.includes('image_generate')) return '生成图片';
  if (t.includes('vision_analyze')) {
    const n = (a.images || []).length;
    return '分析图片' + (n ? `（${n} 张）` : '');
  }
  if (t.includes('download_url')) return '下载 ' + (fileBase(a.filename || a.file_key || a.url) || '文件');
  if (t.includes('show_media')) return '展示九图';
  if (t.includes('open_result_view')) return '交付产物';
  if (t.includes('ask_user_question')) return '等待用户回答';
  if (t.includes('media_model_params')) return '查询生图参数';
  return t ? t.replace(/^mcp__[^_]+__/, '').replace(/_/g, ' ') : '执行操作';
}

function toolResultAction(tool, ok, timedOut) {
  const t = String(tool || '');
  let base = '工具执行';
  if (t === 'Bash' || t === 'PowerShell') base = '命令执行';
  else if (t === 'Read') base = '读取';
  else if (t === 'Write') base = '写入';
  else if (t === 'Edit') base = '修改';
  else if (t === 'Grep' || t === 'Glob') base = '检索';
  else if (t.includes('run_skill_script')) base = '脚本运行';
  else if (t.includes('image_generate')) base = '图片生成';
  else if (t.includes('vision_analyze')) base = '图片分析';
  else if (t.includes('download_url')) base = '下载';
  else if (t.includes('show_media')) base = '九图展示';
  else if (t.includes('open_result_view')) base = '产物交付';
  else if (t.includes('ask_user_question')) base = '回答接收';
  // 失败/超时要直接写进标签，不能一律叫“完成”（否则出现“读取完成 ❌”的困惑）
  if (timedOut) return base + '超时';
  if (ok === false) return base + '失败';
  if (t.includes('open_result_view')) return '产物已交付';
  if (t.includes('ask_user_question')) return '已收到回答';
  return base + '完成';
}

function humanizeEventLabel(evt) {
  const d = evt.detail || {};
  switch (evt.type) {
    case 'init': return `Agent 启动（${d.model || '默认模型'}）`;
    case 'thinking': return '模型思考';
    case 'llm_call': return `模型调用（${d.model || '默认模型'}）`;
    case 'tool_use': return toolAction(d.tool, d.args);
    case 'tool_result': return toolResultAction(d.tool, d.ok, d.timed_out);
    case 'assistant_text': return '阶段输出';
    case 'skill_stage': {
      const st = d.status ? ({ start: '进行中', done: '完成', fail: '失败', skip: '跳过' }[d.status] || d.status) : '';
      return `${d.title || d.skill || '阶段'}${st ? ' · ' + st : ''}`;
    }
    case 'note': return evt.label || '提示';
    case 'result': return (evt.detail || {}).cancelled ? '已中断' : '本次执行结束';
    case 'tool_warning': return `工具告警${d.tool ? '：' + d.tool : ''}`;
    case 'canvas_artifact': return '画布展示';
    default: return evt.label || evt.type || '';
  }
}

function renderEventRow(evt, prevTs, t0) {
  const row = document.createElement('details');
  row.className = `event event-${evt.type}`;
  const basePrev = prevTs || evt.ts || 0;
  const deltaMs = evt.ts ? Math.max(0, Math.round((evt.ts - basePrev) * 1000)) : 0;
  const cumMs = (evt.ts && t0) ? Math.max(0, Math.round((evt.ts - t0) * 1000)) : deltaMs;
  const tsTitle = evt.ts ? `${fmtFull(evt.ts)} · 累计 +${cumMs}ms` : '';
  const icon = EVENT_ICON[evt.type] || '•';
  if (evt.type === 'tool_result' && evt.detail && evt.detail.ok === false) row.classList.add('event-fail');
  if (evt.type === 'tool_warning') row.classList.add('event-warn');
  const detail = (evt.detail && Object.keys(evt.detail).length) ? renderEventDetail(evt) : null;
  const summary = document.createElement('summary');
  summary.className = 'event-head';
  const micro = microPreview(evt);
  summary.innerHTML = `
    <span class="event-icon">${icon}</span>
    <span class="event-type">${escapeHtml(EVENT_TYPE_LABEL[evt.type] || evt.type)}</span>
    <span class="event-label">${escapeHtml(humanizeEventLabel(evt))}${micro ? ` <span class="event-micro">${micro}</span>` : ''}</span>
    <span class="event-ts" title="${tsTitle}">+${deltaMs}ms${evt.ts ? ` · ${fmtClock(evt.ts)}` : ''}</span>`;
  row.appendChild(summary);
  if (detail) {
    row.appendChild(detail);
    // skill_stage 事件默认展开，让用户直接看到每阶段的"亮点"字段
    if (evt.type === 'skill_stage' || evt.type === 'tool_warning') row.open = true;
  }
  else row.classList.add('no-detail');
  return row;
}

function microPreview(evt) {
  const d = evt.detail || {};
  if (evt.type === 'tool_use' || evt.type === 'subagent_tool_use') return '';
  if (evt.type === 'tool_warning') return d.tool ? `<code>${escapeHtml(d.tool)}</code>` : '';
  if (evt.type === 'tool_result' || evt.type === 'subagent_tool_result') {
    const b = [];
    if (d.ok === false) b.push('❌');
    if (d.signal) b.push(escapeHtml(String(d.signal)));
    if (d.duration_ms) b.push(`${d.duration_ms}ms`);
    if (d.queue_ms) b.push(`排队${d.queue_ms}ms`);
    return b.join(' ');
  }
  if (evt.type === 'subagent_start' || evt.type === 'subagent_end') return d.subagent_type ? `<code>${escapeHtml(d.subagent_type)}</code>` : '';
  if (evt.type === 'thinking' && d.message_count !== undefined) return `<span class="dim">history=${d.message_count}·tools=${d.tool_count ?? '?'}</span>`;
  if (evt.type === 'llm_call') {
    const bits = [];
    if (d.ttft_ms) bits.push(`TTFT ${d.ttft_ms}ms`);
    if (d.output_tokens) bits.push(`${d.output_tokens} tok`);
    if (d.tok_per_s) bits.push(`${d.tok_per_s} tok/s`);
    return `<span class="dim">${escapeHtml(bits.join(' · '))}</span>`;
  }
  if ((evt.type === 'assistant_text' || evt.type === 'subagent_text') && d.length) return `<span class="dim">${d.length}字符</span>`;
  if (evt.type === 'init' && d.model) return '';
  if (evt.type === 'result' && d.model) {
    const b = [`<code>${escapeHtml(d.model)}</code>`];
    if (d.tool_count !== undefined) b.push(`tools=${d.tool_count}`);
    if (d.artifact_count !== undefined) b.push(`artifacts=${d.artifact_count}`);
    return `<span class="dim">${b.join('·')}</span>`;
  }
  if (evt.type === 'skill_stage') {
    const b = [];
    if (d.skill) b.push(`<code>${escapeHtml(d.skill)}</code>`);
    if (d.stage !== undefined && d.total !== undefined) b.push(`${d.stage}/${d.total}`);
    const si = { start: '▶', done: '✓', fail: '✗', skip: '⤼' }[d.status] || '';
    if (si) b.push(si);
    return `<span class="dim">${b.join(' ')}</span>`;
  }
  return '';
}

function renderEventDetail(evt) {
  const d = evt.detail || {}; const box = document.createElement('div'); box.className = 'event-detail';
  switch (evt.type) {
    case 'tool_warning': {
      const b = [];
      if (d.tool) b.push(`<b>工具</b>: <code>${escapeHtml(d.tool)}</code>`);
      if (d.message) b.push(`<b>返回</b>: ${escapeHtml(trim(d.message, 240))}`);
      if (d.hint) b.push(`<span class="dim">${escapeHtml(d.hint)}</span>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'init': {
      const b = [];
      if (d.model) b.push(`<b>model</b>=${escapeHtml(d.model)}`);
      if (d.requested_model) b.push(`<b>requested</b>=${escapeHtml(d.requested_model)}`);
      if (d.route) b.push(`<b>route</b>=${escapeHtml(d.route)}`);
      if (d.session_id) b.push(`<b>session</b>=<code>${escapeHtml(d.session_id)}</code>`);
      if (d.sandbox_session_id) b.push(`<b>sandbox</b>=<code>${escapeHtml(d.sandbox_session_id)}</code>`);
      if (d.skills) b.push(`<b>skills</b>=${escapeHtml(JSON.stringify(d.skills))}`);
      if (d.subagents) b.push(`<b>subagents</b>=${escapeHtml(JSON.stringify(d.subagents))}`);
      if (d.skill_routing) b.push(`<b>路由</b>=<code>${escapeHtml(JSON.stringify(d.skill_routing))}</code>`);
      if (d.tool_names && d.tool_names.length) b.push(`<b>工具</b>=${d.tool_names.length} 个`);
      box.innerHTML = b.join(' · '); break;
    }
    case 'thinking': {
      const b = [];
      if (d.preview) b.push(`<pre>${escapeHtml(d.preview)}</pre>`);
      if (d.message_count !== undefined) b.push(`<b>历史</b>: ${d.message_count} · <b>工具</b>: ${d.tool_count ?? '?'}`);
      if (d.length) b.push(`<span class="dim">(${d.length}字符)</span>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'llm_call': {
      const b = [];
      if (d.model) b.push(`<b>model</b>: <code>${escapeHtml(d.model)}</code>`);
      if (d.status) b.push(`<b>状态</b>: ${escapeHtml(d.status)}`);
      if (d.ttft_ms !== undefined) b.push(`<b>TTFT</b>: ${d.ttft_ms}ms`);
      if (d.duration_ms !== undefined) b.push(`<b>耗时</b>: ${d.duration_ms}ms`);
      if (d.generation_ms !== undefined) b.push(`<b>生成</b>: ${d.generation_ms}ms`);
      if (d.input_tokens !== undefined) b.push(`<b>输入</b>: ${d.input_tokens} tok`);
      if (d.output_tokens !== undefined) b.push(`<b>输出</b>: ${d.output_tokens} tok`);
      if (d.reasoning_tokens) b.push(`<b>推理</b>: ${d.reasoning_tokens} tok`);
      if (d.tok_per_s) b.push(`<b>速率</b>: ${d.tok_per_s} ${escapeHtml(d.rate_unit || 'tok/s')}`);
      if (d.finish_reason) b.push(`<b>finish</b>: ${escapeHtml(d.finish_reason)}`);
      if (d.error) b.push(`<span class="dim-err">${escapeHtml(d.error)}</span>`);
      box.innerHTML = b.join(' · '); break;
    }
    case 'tool_use': {
      box.innerHTML = `<div><b>tool</b>: <code>${escapeHtml(d.tool || '')}</code></div>${d.args ? `<details><summary>args</summary><pre>${escapeHtml(JSON.stringify(d.args, null, 2))}</pre></details>` : ''}`;
      break;
    }
    case 'tool_result': {
      const b = [];
      if (d.ok === false) b.push(`<span class="dim-err">❌ ${escapeHtml(d.error || '')}</span>`);
      else if (d.ok) b.push(`<span class="dim-ok">✅ ok</span>`);
      if (d.duration_ms) b.push(`<b>总耗时</b>: ${d.duration_ms}ms`);
      if (d.exec_ms !== null && d.exec_ms !== undefined) b.push(`<b>执行</b>: ${d.exec_ms}ms`);
      if (d.exit_code !== null && d.exit_code !== undefined) b.push(`<b>退出码</b>: ${d.exit_code}`);
      if (d.signal) b.push(`<span class="dim-err"><b>信号</b>: ${escapeHtml(d.signal)}</span>`);
      if (d.timed_out) b.push(`<span class="dim-err"><b>超时/终止</b></span>`);
      if (d.queue_ms) b.push(`<b>同批排队</b>: ${d.queue_ms}ms`);
      if (d.batch_size && d.batch_size > 1) b.push(`<b>批内工具</b>: ${d.batch_size}`);
      if (d.image_url) b.push(`<b>image</b>: <a href="${escapeAttr(d.image_url)}" target="_blank">${escapeHtml(trim(d.image_url, 60))}</a>`);
      if (d.cos_key) b.push(`<b>cos_key</b>: <code>${escapeHtml(d.cos_key)}</code>`);
      if (d.prompt_preview) b.push(`<details><summary>prompt</summary><pre>${escapeHtml(d.prompt_preview)}</pre></details>`);
      if (d.preview && !d.image_url) b.push(`<pre>${escapeHtml(d.preview)}</pre>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'assistant_text': {
      const b = [];
      // 全文已在聊天气泡渲染（insertStageMessage），时间线只留长度标记
      if (d.length) b.push(`<span class="dim">(${d.length}字符，已显示在对话中)</span>`);
      else if (d.preview) b.push(`<pre>${escapeHtml(d.preview)}</pre>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'result': {
      const b = [];
      if (d.model) b.push(`<b>model</b>=${escapeHtml(d.model)}`);
      if (d.duration_ms) b.push(`<b>耗时</b>: ${d.duration_ms}ms`);
      if (d.tool_count !== undefined) b.push(`<b>tool_count</b>: ${d.tool_count}`);
      if (d.llm_calls !== undefined) b.push(`<b>llm_calls</b>: ${d.llm_calls}`);
      if (d.tool_wall_ms !== undefined) b.push(`<b>tool_wall</b>: ${Math.round(d.tool_wall_ms/1000)}s`);
      if (d.timeouts) b.push(`<span class="dim-err"><b>timeouts</b>: ${d.timeouts}</span>`);
      if (d.artifact_count !== undefined) b.push(`<b>artifacts</b>: ${d.artifact_count}`);
      if (d.error) b.push(`<span class="dim-err">${escapeHtml(d.error)}</span>`);
      box.innerHTML = b.join(' · '); break;
    }
    case 'subagent_start': case 'subagent_end': {
      const b = [];
      if (d.subagent_type) b.push(`<b>subagent</b>=<code>${escapeHtml(d.subagent_type)}</code>`);
      if (d.model) b.push(`<b>model</b>=${escapeHtml(d.model)}`);
      if (d.task_preview) b.push(`<pre>${escapeHtml(d.task_preview)}</pre>`);
      if (d.duration_ms) b.push(`<b>耗时</b>: ${d.duration_ms}ms`);
      if (d.artifacts !== undefined) b.push(`<b>artifacts</b>: ${d.artifacts}`);
      if (d.preview) b.push(`<pre>${escapeHtml(d.preview)}</pre>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'subagent_text': case 'subagent_tool_use': case 'subagent_tool_result': {
      const b = [];
      if (d.subagent_type) b.push(`<span class="dim">[${escapeHtml(d.subagent_type)}]</span>`);
      if (d.tool) b.push(`<b>tool</b>: <code>${escapeHtml(d.tool)}</code>`);
      if (d.args) b.push(`<details><summary>args</summary><pre>${escapeHtml(JSON.stringify(d.args, null, 2))}</pre></details>`);
      if (d.ok === false) b.push(`<span class="dim-err">❌ ${escapeHtml(d.error || '')}</span>`);
      else if (d.ok === true) b.push(`<span class="dim-ok">✅ ok</span>`);
      if (d.image_url) b.push(`<b>image</b>: <a href="${escapeAttr(d.image_url)}" target="_blank">${escapeHtml(trim(d.image_url, 60))}</a>`);
      if (d.preview) b.push(`<pre>${escapeHtml(d.preview)}</pre>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'skill_stage': {
      const b = [];
      if (d.skill) b.push(`<b>skill</b>: <code>${escapeHtml(d.skill)}</code>`);
      if (d.stage !== undefined) b.push(`<b>stage</b>: ${d.stage}/${d.total ?? '?'}`);
      if (d.status) {
        const colorMap = { start: 'dim', done: 'dim-ok', fail: 'dim-err', skip: 'dim' };
        b.push(`<b>status</b>: <span class="${colorMap[d.status] || 'dim'}">${escapeHtml(d.status)}</span>`);
      }
      if (d.model) b.push(`<b>model</b>: <code>${escapeHtml(d.model)}</code>`);
      if (d.title) b.push(`<b>title</b>: ${escapeHtml(d.title)}`);
      if (d.url) b.push(`<b>url</b>: <a href="${escapeAttr(d.url)}" target="_blank">${escapeHtml(trim(d.url, 60))}</a>`);
      if (d.image_url) b.push(`<b>image</b>: <a href="${escapeAttr(d.image_url)}" target="_blank">${escapeHtml(trim(d.image_url, 60))}</a>`);
      if (d.path) b.push(`<b>path</b>: <code>${escapeHtml(d.path)}</code>`);
      if (d.size_bytes) b.push(`<b>size</b>: ${d.size_bytes} B`);
      if (d.elapsed_ms) b.push(`<b>耗时</b>: ${d.elapsed_ms}ms`);
      if (d.subject) b.push(`<b>subject</b>: ${escapeHtml(d.subject)}`);
      if (d.mood) b.push(`<b>mood</b>: ${escapeHtml(Array.isArray(d.mood) ? d.mood.join(', ') : d.mood)}`);
      if (d.style_tags) b.push(`<b>style</b>: ${escapeHtml(Array.isArray(d.style_tags) ? d.style_tags.join(', ') : d.style_tags)}`);
      if (d.product_name) b.push(`<b>product</b>: ${escapeHtml(d.product_name)}`);
      if (d.market) b.push(`<b>market</b>: ${escapeHtml(d.market)}`);
      if (d.selling_points) b.push(`<b>卖点</b>: ${escapeHtml(d.selling_points.join(', '))}`);
      if (d.prompt_preview) b.push(`<details open><summary>prompt (${d.prompt_length ?? '?'} 字)</summary><pre>${escapeHtml(d.prompt_preview)}</pre></details>`);
      if (d.error) b.push(`<span class="dim-err">❌ ${escapeHtml(d.error)}</span>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'tool_confirm_request': {
      const b = [];
      if (d.category) b.push(`<b>类型</b>: ${escapeHtml(d.category)}`);
      if (d.model) b.push(`<b>model</b>: <code>${escapeHtml(d.model)}</code>`);
      if (d.title) b.push(`<b>任务</b>: ${escapeHtml(d.title)}`);
      if (d.prompt) b.push(`<pre>${escapeHtml(String(d.prompt).slice(0, 500))}</pre>`);
      box.innerHTML = b.join('<br>'); break;
    }
    case 'tool_confirm_result': {
      const b = [];
      if (d.approved === true) b.push('<span class="dim-ok">✅ 用户确认</span>');
      else b.push('<span class="dim-err">❌ 用户取消</span>');
      if (d.feedback) b.push(`<b>要求</b>: ${escapeHtml(d.feedback)}`);
      box.innerHTML = b.join('<br>'); break;
    }
    default: box.innerHTML = `<pre>${escapeHtml(JSON.stringify(d, null, 2))}</pre>`;
  }
  return box.innerHTML ? box : null;
}

function escapeHtml(s) { if (s == null) return ''; return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }
function escapeAttr(s) { return escapeHtml(s); }
function trim(s, n) { return s && s.length > n ? s.slice(0, n) + '…' : (s || ''); }

// ====== 轻量 markdown ======
function renderMarkdown(src) {
  if (!src) return '';
  const codeBlocks = [];
  src = src.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const idx = codeBlocks.length;
    codeBlocks.push({ lang, code });
    return `@@CBLK${idx}@@`;
  });
  src = escapeHtml(src);
  const lines = src.split('\n');
  const out = [];
  let inUl = false, inOl = false;
  const closeLists = () => {
    if (inUl) { out.push('</ul>'); inUl = false; }
    if (inOl) { out.push('</ol>'); inOl = false; }
  };
  const splitTableRow = (ln) => {
    let s = String(ln || '').trim();
    if (s.startsWith('|')) s = s.slice(1);
    if (s.endsWith('|')) s = s.slice(0, -1);
    return s.split('|').map(c => c.trim());
  };
  const isTableSep = (ln) => {
    if (!ln || ln.indexOf('|') < 0) return false;
    const cells = splitTableRow(ln);
    return cells.length >= 2 && cells.every(c => /^:?-{2,}:?$/.test(c));
  };
  const alignOf = (c) => (c.startsWith(':') && c.endsWith(':') ? 'center'
    : c.endsWith(':') ? 'right' : c.startsWith(':') ? 'left' : '');
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    // GFM 表格：表头行 + |---|:---:| 分隔行
    if (line.indexOf('|') >= 0 && i + 1 < lines.length && isTableSep(lines[i + 1])) {
      closeLists();
      const header = splitTableRow(line);
      const aligns = splitTableRow(lines[i + 1]).map(alignOf);
      const rows = [];
      let j = i + 2;
      for (; j < lines.length; j++) {
        const l = lines[j];
        if (!l.trim() || l.indexOf('|') < 0 || isTableSep(l)) break;
        rows.push(splitTableRow(l));
      }
      const cell = (tag, text, idx) => {
        const al = aligns[idx] ? ` class="md-align-${aligns[idx]}"` : '';
        return `<${tag}${al}>${inlineMd(text || '')}</${tag}>`;
      };
      const headHtml = header.map((c, k) => cell('th', c, k)).join('');
      const bodyHtml = rows.map(r =>
        `<tr>${header.map((_, k) => cell('td', r[k] || '', k)).join('')}</tr>`).join('');
      out.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${headHtml}</tr></thead><tbody>${bodyHtml}</tbody></table></div>`);
      i = j - 1;
      continue;
    }
    const h = line.match(/^(#{1,6})\s+(.*)$/);
    if (h) { closeLists(); out.push(`<h${h[1].length}>${inlineMd(h[2])}</h${h[1].length}>`); continue; }
    const ul = line.match(/^\s*[-*+]\s+(.*)$/);
    if (ul) { if (inOl) { out.push('</ol>'); inOl = false; } if (!inUl) { out.push('<ul>'); inUl = true; } out.push(`<li>${inlineMd(ul[1])}</li>`); continue; }
    const ol = line.match(/^\s*\d+\.\s+(.*)$/);
    if (ol) { if (inUl) { out.push('</ul>'); inUl = false; } if (!inOl) { out.push('<ol>'); inOl = true; } out.push(`<li>${inlineMd(ol[1])}</li>`); continue; }
    if (!line.trim()) { closeLists(); out.push(''); continue; }
    if (/^\s*@@CBLK\d+@@\s*$/.test(line)) { closeLists(); out.push(line); continue; }
    closeLists(); out.push(`<p>${inlineMd(line)}</p>`);
  }
  closeLists();
  let html = out.join('\n');
  html = html.replace(/@@CBLK(\d+)@@/g, (_, i) => {
    const { lang, code } = codeBlocks[Number(i)];
    return `<pre class="md-code"${lang ? ` data-lang="${escapeAttr(lang)}"` : ''}><code>${escapeHtml(code)}</code></pre>`;
  });
  return html;
}

function inlineMd(s) {
  s = s.replace(/`([^`]+)`/g, (_, c) => `<code>${c}</code>`);
  s = s.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, t, u) => {
    // 相对路径（outputs/pkg.zip / report.md）→ 会话文件服务；zip 直接带 download
    const isWs = isWorkspaceFileHref(u);
    const href = isWs ? workspaceFileUrl(u, /\.zip($|[?#])/i.test(u)) : u;
    return `<a href="${href}" target="_blank" rel="noreferrer">${t}</a>`;
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
  return s;
}

// ====== 流式气泡 ======
function createLiveAssistantBubble(turnSid) {
  const div = document.createElement('div');
  div.className = 'msg assistant live';
  div.dataset.sid = turnSid || state.currentSid || '';   // 该气泡属于哪个会话
  const status = document.createElement('div');
  status.className = 'live-status';
  status.innerHTML = '<span class="spinner"></span><span class="live-status-text">正在思考…</span>';
  div.appendChild(status);
  const tl = document.createElement('details');
  tl.className = 'timeline';
  // 默认折叠：编排型任务一轮几十上百条工具事件，展开会淹没对话；
  // 阶段进度走顶部状态条/任务清单，细节用户可手动展开
  tl.open = false;
  const summary = document.createElement('summary');
  summary.innerHTML = '活动 (<span class="live-count">0</span> 条<span class="live-total"></span>) <span class="model-chip live-model">model: …</span>';
  tl.appendChild(summary);
  const list = document.createElement('div');
  list.className = 'timeline-list';
  tl.appendChild(list);
  div.appendChild(tl);
  const extras = document.createElement('div');
  div.appendChild(extras);
  el.messages.appendChild(div);
  scrollMessagesToBottom();
  let eventCount = 0, t0 = 0, prevTs = 0, currentPendingToolRow = null;
  function appendEvent(evt) {
    const curTs = evt.ts || Date.now() / 1000;
    if (!t0) { t0 = curTs; prevTs = curTs; }
    eventCount += 1;
    tl.querySelector('.live-count').textContent = String(eventCount);
    const totalEl = tl.querySelector('.live-total');
    if (totalEl && t0 && curTs >= t0) totalEl.textContent = ` · 共 ${(curTs - t0).toFixed(1)}s`;
    if (evt.detail && evt.detail.model && !tl.querySelector('.live-model').dataset.set) {
      const chip = tl.querySelector('.live-model');
      chip.textContent = 'model: ' + evt.detail.model;
      chip.dataset.set = '1';
    }
    const row = renderEventRow(evt, prevTs, t0);
    prevTs = curTs;
    list.appendChild(row);
    const stText = status.querySelector('.live-status-text');
    if (evt.type === 'init') stText.textContent = 'Agent 启动…';
    else if (evt.type === 'thinking') stText.textContent = '调模型…';
    else if (evt.type === 'tool_use') {
      stText.textContent = `${toolAction(evt.detail?.tool, evt.detail?.args)}…`;
      currentPendingToolRow = row; row.classList.add('tool-pending');
    } else if (evt.type === 'tool_result') {
      stText.textContent = '完成，继续处理…';
      if (currentPendingToolRow) { currentPendingToolRow.classList.remove('tool-pending'); currentPendingToolRow = null; }
    } else if (evt.type === 'subagent_start') stText.textContent = `委派 subagent ${evt.detail?.subagent_type || ''}…`;
    else if (evt.type === 'subagent_end') stText.textContent = 'subagent 返回，继续处理…';
    else if (evt.type === 'skill_stage') {
      const d = evt.detail || {};
      const stage = d.stage !== undefined ? `[${d.stage}/${d.total ?? '?'}] ` : '';
      const statusLabel = { start: '进行中', done: '完成', fail: '失败', skip: '跳过' }[d.status] || d.status || '';
      stText.textContent = `${stage}${d.title || ''} · ${statusLabel}`;
    } else if (evt.type === 'assistant_text') stText.textContent = '输出阶段结果…';
    else if (evt.type === 'interrupted') stText.textContent = '已中断';
    else if (evt.type === 'result') {
      stText.textContent = evt.detail?.cancelled ? '已中断' : '完成';
    }
    // 活动时间线/工具事件不再强制滚动：上翻查阅历史时不被拉回底部
  }
  function updateHeartbeat(elapsedMs) {
    const stText = status.querySelector('.live-status-text');
    const base = stText.textContent.replace(/\s·\s[\d.]+s$/, '');
    stText.textContent = `${base} · ${(elapsedMs / 1000).toFixed(1)}s`;
  }
  function finalize(assistantMsg) {
    status.classList.add('finished'); status.innerHTML = '';
    const textNode = document.createElement('div');
    textNode.className = 'final-text md-body';
    textNode.innerHTML = renderMarkdown(assistantMsg.text || '');
    div.insertBefore(textNode, extras);
    if (assistantMsg.tool_calls && assistantMsg.tool_calls.length) {
      const tc = document.createElement('div');
      tc.className = 'tool-call';
      tc.innerHTML = toolChipsHTML(assistantMsg.tool_calls);
      if (tc.innerHTML) extras.appendChild(tc);
    }
    // 正文里的相对文件链接（zip/md/html）也作为产物，agent 没调 open_result_view 时兜底。
    const liveArtifacts = dedupeArtifacts([
      ...(assistantMsg.artifacts || []),
      ...fileArtifactsFromText(assistantMsg.text || ''),
    ]);
    for (const a of liveArtifacts) a._msgIdx = assistantMsg.idx;
    if (liveArtifacts.length) {
      // 内联产物属于该气泡（切回会话时随气泡挂回）；画布是「当前会话」的，
      // 只有这个 turn 属于正在查看的会话时才推上画布 —— 否则会话2的产物会跑到
      // 正在查看的会话1画布上（切回会话2时 switchSession 会按消息回放补上）。
      for (const a of liveArtifacts.slice(0, 6)) {
        extras.appendChild(buildInlineArtifact(a));
      }
      const sameSession = !div.dataset.sid || state.currentSid === div.dataset.sid;
      if (sameSession) {
        const image = liveArtifacts.find(a => artifactKind(a) === 'image');
        if (image) renderArtifact(image);
        for (const a of liveArtifacts) autoShowArtifact(a);
      }
    }
    if (assistantMsg.model) {
      const chip = tl.querySelector('.live-model');
      chip.textContent = 'model: ' + assistantMsg.model;
    }
    tl.open = false;
    div.classList.remove('live');
    div.dataset.idx = assistantMsg.idx;
    scrollMessagesToBottom();
  }
  function markError(message) { status.classList.add('finished'); status.innerHTML = `<span class="err-text">❌ ${message}</span>`; }
  // 中间阶段输出（skill 协议的【N/6】等）：渲染成独立聊天气泡，插在活动时间线之前
  function addStageText(text) {
    const m = document.createElement('div');
    m.className = 'msg assistant stage-output';
    const body = document.createElement('div');
    body.className = 'md-body';
    body.innerHTML = renderMarkdown(text || '');
    m.appendChild(body);
    // 阶段输出时间：绝对时刻 + 距本轮提问耗时
    const ts = Date.now() / 1000;
    const base = state.turnStartTs || state.lastUserTs;
    const t = document.createElement('div');
    t.className = 'msg-time';
    t.innerHTML = `<span class="mt-clock" title="${fmtFull(ts)}">${fmtClock(ts)}</span>`
      + (base ? `<span class="mt-sep">·</span><span class="mt-elapsed">距提问 +${fmtElapsed(ts - base)}</span>` : '');
    m.appendChild(t);
    // 用户离开该会话时 div 可能已脱离文档：先收进 __stages，回来时按顺序挂回
    if (div.parentNode) div.parentNode.insertBefore(m, div);
    else (div.__stages = div.__stages || []).push(m);
    scrollMessagesToBottom();
  }
  // 阶段气泡在离开期间也可能产生：一律记录，便于「切回来」重放
  const _origAddStage = addStageText;
  const addStage = (text) => {
    const before = (div.__stages || []).length;
    _origAddStage(text);
    if ((div.__stages || []).length === before) {
      // 已被插到文档里，也留一份引用以便重挂
      const nodes = div.parentNode ? div.parentNode.querySelectorAll('.msg.assistant.stage-output') : [];
      const last = nodes[nodes.length - 1];
      if (last) (div.__stages = div.__stages || []).push(last);
    }
  };
  return { div, appendEvent, updateHeartbeat, finalize, markError, addStageText: addStage };
}

function renderArtifact(image) {
  el.artifactEmpty.hidden = true;
  el.artifactCard.hidden = false;
  el.artifactImg.src = image.url;
  el.artifactUrl.href = image.url;
  el.artifactUrl.textContent = image.url;
  el.mpsUrl.href = image.mps_source_url || '#';
  el.mpsUrl.textContent = image.mps_source_url || '(none)';
  el.artifactPrompt.textContent = image.prompt || '';
}
function clearArtifact() { el.artifactEmpty.hidden = false; el.artifactCard.hidden = true; }

// ====== session 边栏 ======
async function refreshSessionList() {
  try {
    const data = await api.listSessions();
    state.sessions = data.sessions || [];
    state.serverRunning = new Set(
      state.sessions.filter(x => x.running).map(x => x.session_id));
    // 列表刷新后重新同步「执行中」UI：刷新页面时 bootstrap 可能先切会话、后拉列表，
    // 只有在这里再同步一次，状态条/发送按钮才会正确显示"后台执行中"
    if (state.currentSid) syncTurnUi();
    else renderSessionList();
  } catch (err) { console.warn('list sessions failed', err); }
}

// ── 侧栏会话列表：中文能力 + 相对时间 + 时间分组 ───────────────
const SESSION_SKILL_LABELS = {
  'playable-ad-forge': '游戏试玩广告',
  'playable-to-playable': '试玩衍生',
  'code2image-art-assets': '试玩美术素材',
  'ad-image-replica': '单图爆款复刻',
  'nine-grid-ad-replica': '九图复刻',
  'ad-ecommerce-set': '电商详情组图',
  'interactive-creative-ad': '创意转互动',
};
const SESSION_FIRST_USER_LS = 'wbt:sessionFirstUser:v1';
const SESSION_PIN_LS_PREFIX = 'wbt:sessionPins:v1:';
const _sessionFirstUser = (() => {
  try {
    const raw = JSON.parse(localStorage.getItem(SESSION_FIRST_USER_LS) || '{}');
    const out = new Map();
    Object.entries(raw || {}).forEach(([sid, text]) => {
      if (sid && typeof text === 'string') out.set(sid, text);
    });
    return out;
  } catch (_) { return new Map(); }
})();
const _sessionFirstUserFetching = new Set();
const _sessionFirstUserFailed = new Set();
const _sessionFirstUserQueue = [];
let _sessionFirstUserActive = 0;
let _sessionListRenderTimer = 0;
let _sessionMenuEl = null;
let _sessionMenuCleanup = null;
let _pinnedCache = null;
let _pinnedCacheKey = '';

function _persistSessionFirstUser() {
  try {
    localStorage.setItem(SESSION_FIRST_USER_LS,
      JSON.stringify(Object.fromEntries(_sessionFirstUser)));
  } catch (_) { /* 隐私模式 / 配额满 */ }
}

function normalizeSessionTitleText(text) {
  return String(text || '')
    .replace(/^\s*\[附件\][^\n]*$/gm, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 300);
}

function sessionTitleIsTemplate(raw) {
  const t = String(raw || '').trim();
  if (!t || t === '(未开始)' || t === '(未命名)' || t === '未命名会话') return true;
  // 「playable-ad-forge 任务」「单图爆款复刻 任务」这类系统模板串
  return /^[A-Za-z0-9_\-一-龥]{1,30}\s+任务$/.test(t);
}

const SESSION_BUSINESS_KEYWORDS = [
  '广告', '创意', '图片', '图像', '视频', '试玩', '游戏', '商品', '耳机', '海报',
  '素材', '复刻', '九图', '电商', '投放', '互动', '品牌', '设计', '营销', '产品',
  '活动', '文案', '门店', '直播', '落地页', '短剧', '包装', '模特', '跑鞋', '口红',
  '咖啡', '饮料', '食品', '美妆', '家居', '数码', '手机', '汽车', '母婴',
];
const SESSION_GENERIC_TITLE_RE = /^(你好|您好|hi|hello|hey|test|probe|ping|ok|okay|测试|验证|你是谁|在吗|debug|smoke|demo|check|bench)[\s!！。.~～]*$/i;

function sessionCjkCount(text) {
  return (String(text || '').match(/[\u4e00-\u9fff]/g) || []).length;
}

function shouldUseCapabilityTitle(text) {
  const t = String(text || '').trim();
  if (!t) return true;
  if (sessionCjkCount(t) >= 4) return false;
  if (SESSION_BUSINESS_KEYWORDS.some(k => t.includes(k))) return false;
  return sessionCjkCount(t) === 0 || SESSION_GENERIC_TITLE_RE.test(t);
}

function sessionClock(ts, withSeconds) {
  const sec = sessionTimeSeconds(ts);
  if (!sec) return '';
  const d = new Date(sec * 1000);
  const pad = n => String(n).padStart(2, '0');
  return `${pad(d.getHours())}:${pad(d.getMinutes())}${withSeconds ? ':' + pad(d.getSeconds()) : ''}`;
}

function sessionDomainFromUrl(text) {
  const raw = String(text || '').trim();
  try {
    const u = new URL(raw);
    if (u.hostname) return u.hostname.replace(/^www\./i, '');
  } catch (_) { /* fall through */ }
  const m = raw.match(/^https?:\/\/([^\/?#\s]+)/i);
  return m ? m[1].replace(/^www\./i, '') : '';
}

function stripSessionOrdinal(text) {
  const s = String(text || '').trim();
  let m = s.match(/^(.*?)\s*[\(（]\d{1,3}[\)）]\s*$/);
  if (m && m[1].trim()) return { text: m[1].trim(), ordinal: true };
  m = s.match(/^(.*?)\s+(\d)$/);
  if (m && m[1].trim()) return { text: m[1].trim(), ordinal: true };
  // 紧贴中文末尾的单数字（如「广告1」）只清洗，不当作同名前缀
  m = s.match(/^(.*?)(\d)$/);
  if (m) {
    const before = m[1];
    const prev = Array.from(before).slice(-1)[0] || '';
    if (/[\u4e00-\u9fff，。！？、；：]/.test(prev)) {
      return { text: before.trim(), ordinal: false };
    }
  }
  return { text: s, ordinal: false };
}

function truncateSessionTitle(text, limit) {
  const max = limit || 16;
  const chars = Array.from(String(text || '').trim());
  if (chars.length <= max) return chars.join('');
  let prefix = chars.slice(0, max).join('');
  const tokenChar = c => !!c && /[A-Za-z0-9_.\/:?=&%#@+-]/.test(c);
  // 截断点落在英文单词/URL 中间时，回退到该 token 之前，避免出现「使用 p」「play.goo」
  if (tokenChar(chars[max - 1]) && tokenChar(chars[max])) {
    const m = prefix.match(/^(.*?)([A-Za-z0-9_.\/:?=&%#@+-]+)$/s);
    if (m && m[1].trim()) prefix = m[1];
  }
  prefix = prefix.replace(/[\s，。；：、,.;:!?！？·\-]+$/u, '').trim();
  if (!prefix) prefix = chars.slice(0, max).join('');
  return prefix + '…';
}

function sessionCapabilityLabel(s) {
  const slug = String((s.allowed_skills || [])[0] || '').trim();
  if (!slug) return '通用创作';
  return SESSION_SKILL_LABELS[slug] || '其他能力';
}

function sessionPinKey() {
  return SESSION_PIN_LS_PREFIX + (state.me?.username || 'default');
}

function pinnedSessionIds() {
  const key = sessionPinKey();
  if (!_pinnedCache || _pinnedCacheKey !== key) {
    let arr = [];
    try { arr = JSON.parse(localStorage.getItem(key) || '[]'); } catch (_) {}
    _pinnedCache = new Set(Array.isArray(arr) ? arr.filter(Boolean) : []);
    _pinnedCacheKey = key;
  }
  return _pinnedCache;
}

function savePinnedSessionIds() {
  try {
    localStorage.setItem(sessionPinKey(), JSON.stringify([...pinnedSessionIds()]));
  } catch (_) { /* 忽略 */ }
}

function sessionTimeSeconds(ts) {
  let n = Number(ts) || 0;
  if (n > 1e12) n /= 1000;
  return n;
}

function sessionDayDiff(ts) {
  const sec = sessionTimeSeconds(ts);
  if (!sec) return -1;
  const d = new Date(sec * 1000);
  const now = new Date();
  const start = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const that = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  return Math.round((start - that) / 86400000);
}

function sessionRelativeTime(ts) {
  const sec = sessionTimeSeconds(ts);
  if (!sec) return '';
  const d = new Date(sec * 1000);
  const diff = Math.max(0, Date.now() - sec * 1000);
  const dayDiff = sessionDayDiff(ts);
  if (dayDiff <= 0) {
    if (diff < 60000) return '刚刚';
    if (diff < 3600000) return `${Math.floor(diff / 60000)} 分钟前`;
    return `${Math.floor(diff / 3600000)} 小时前`;
  }
  if (dayDiff === 1) return '昨天';
  if (dayDiff < 7) return `${dayDiff} 天前`;
  return `${d.getMonth() + 1}月${d.getDate()}日`;
}

function sessionGroupKey(ts) {
  if (!sessionTimeSeconds(ts)) return 'older';
  const dayDiff = sessionDayDiff(ts);
  if (dayDiff <= 0) return 'today';
  if (dayDiff === 1) return 'yesterday';
  if (dayDiff < 7) return 'week';
  return 'older';
}

function cacheSessionFirstUser(sid, text) {
  if (!sid) return;
  _sessionFirstUser.set(sid, normalizeSessionTitleText(text));
  _sessionFirstUserFailed.delete(sid);
  _persistSessionFirstUser();
}

function scheduleSessionListRender() {
  if (_sessionListRenderTimer) return;
  _sessionListRenderTimer = setTimeout(() => {
    _sessionListRenderTimer = 0;
    if (_sessionMenuEl) return;
    if (document.querySelector('#sessionList .session-item.is-renaming')) return;
    renderSessionList();
  }, 80);
}

function pumpSessionFirstUserQueue() {
  while (_sessionFirstUserActive < 3 && _sessionFirstUserQueue.length) {
    const sid = _sessionFirstUserQueue.shift();
    _sessionFirstUserActive += 1;
    api.pollMessages(sid, -1).then(data => {
      const first = (data.messages || []).find(m =>
        m.role === 'user' && normalizeSessionTitleText(m.text));
      cacheSessionFirstUser(sid, first ? first.text : '');
      scheduleSessionListRender();
    }).catch(() => {
      _sessionFirstUserFailed.add(sid);
    }).finally(() => {
      _sessionFirstUserActive -= 1;
      _sessionFirstUserFetching.delete(sid);
      pumpSessionFirstUserQueue();
    });
  }
}

function queueSessionFirstUserFetch(sid) {
  if (!sid || _sessionFirstUser.has(sid) || _sessionFirstUserFetching.has(sid)
      || _sessionFirstUserFailed.has(sid)) return;
  _sessionFirstUserFetching.add(sid);
  _sessionFirstUserQueue.push(sid);
  pumpSessionFirstUserQueue();
}

function resolveSessionTitle(s) {
  const sid = s.session_id;
  const cap = sessionCapabilityLabel(s);
  const raw = String(s.title || '').trim();
  let text = raw;
  let full = raw;
  if (sessionTitleIsTemplate(raw)) {
    if (!_sessionFirstUser.has(sid)) {
      queueSessionFirstUserFetch(sid);
      return { title: '未命名会话', full: '', base: '未命名会话', hideCap: false, pending: true };
    }
    text = _sessionFirstUser.get(sid) || '';
    full = text;
  }
  text = normalizeSessionTitleText(text);
  if (!text) {
    return { title: '未命名会话', full: full || '', base: '未命名会话', hideCap: false };
  }

  // a. URL 标题 → 能力名 · 域名
  if (/^https?:\/\//i.test(text)) {
    const domain = sessionDomainFromUrl(text);
    const title = domain ? `${cap} · ${domain}` : cap;
    return { title, full: text, base: title, hideCap: true };
  }

  // b. 去掉末尾孤立的 (2) / 2；同名前缀用 HH:mm 区分
  const ord = stripSessionOrdinal(text);
  const baseText = ord.text;
  if (ord.ordinal) {
    const clock = sessionClock(s.last_activity);
    const suffix = clock ? ` · ${clock}` : '';
    const max = Math.max(6, 16 - Array.from(suffix).length);
    return {
      title: truncateSessionTitle(baseText, max) + suffix,
      full: text, base: baseText, hideCap: false,
    };
  }

  // c. 少于 4 个汉字且没有业务语义 → 标题用能力名，时间留给副标题
  if (shouldUseCapabilityTitle(baseText)) {
    return { title: cap, full: text, base: cap, hideCap: true };
  }

  // d. 超过 16 字符截断，按词/URL 边界回退
  return {
    title: truncateSessionTitle(baseText, 16),
    full: text, base: baseText, hideCap: false,
  };
}

function buildSessionGroups() {
  const all = [...state.sessions].sort((a, b) =>
    (sessionTimeSeconds(b.last_activity) - sessionTimeSeconds(a.last_activity)));
  const pins = pinnedSessionIds();
  const pinned = all.filter(s => pins.has(s.session_id));
  const rest = all.filter(s => !pins.has(s.session_id));
  const buckets = { today: [], yesterday: [], week: [], older: [] };
  rest.forEach(s => buckets[sessionGroupKey(s.last_activity)].push(s));
  const groups = [];
  if (pinned.length) groups.push({ label: '置顶', sessions: pinned });
  if (buckets.today.length) groups.push({ label: '今天', sessions: buckets.today });
  if (buckets.yesterday.length) groups.push({ label: '昨天', sessions: buckets.yesterday });
  if (buckets.week.length) groups.push({ label: '近 7 天', sessions: buckets.week });
  if (buckets.older.length) groups.push({ label: '更早', sessions: buckets.older });
  return groups;
}

function buildSessionItem(row) {
  const s = row.s;
  const sid = s.session_id;
  const isForeignPublic = !!s.is_public && !!s.user_id
    && s.user_id !== (state.me?.username || s.user_id);
  const running = !!(s.running || state.runningTurns.has(sid));
  const item = document.createElement('div');
  item.className = 'session-item' + (isForeignPublic ? ' public-session' : '');
  item.dataset.sid = sid;
  if (sid === state.currentSid) item.classList.add('active');
  if (running) item.classList.add('is-running');
  if (pinnedSessionIds().has(sid)) item.classList.add('is-pinned');

  if (running) {
    const dot = document.createElement('span');
    dot.className = 'session-item-skill-dot';
    dot.title = '生成中';
    item.appendChild(dot);
  }

  const content = document.createElement('div');
  content.className = 'session-item-content';
  const head = document.createElement('div');
  head.className = 'session-item-head';
  const name = document.createElement('span');
  name.className = 'session-item-name';
  name.textContent = row.title;
  name.title = row.full || row.title;
  head.appendChild(name);
  if (s.is_public) {
    const pub = document.createElement('span');
    pub.className = 'session-public-badge';
    pub.textContent = '公共';
    pub.title = isForeignPublic
      ? `公共会话 · 来自 ${s.user_id}` : '公共会话 · 所有用户可见';
    head.appendChild(pub);
  }
  content.appendChild(head);

  const meta = document.createElement('div');
  meta.className = 'session-item-meta';
  if (!row.hideCap) {
    const cap = document.createElement('span');
    cap.className = 'session-item-cap';
    cap.textContent = sessionCapabilityLabel(s);
    meta.appendChild(cap);
  }
  const rel = sessionRelativeTime(s.last_activity);
  if (rel) {
    if (!row.hideCap) {
      const sep = document.createElement('span');
      sep.className = 'session-item-meta-sep';
      sep.textContent = '·';
      meta.appendChild(sep);
    }
    const time = document.createElement('span');
    time.className = 'session-item-time';
    time.textContent = rel;
    meta.appendChild(time);
  }
  content.appendChild(meta);
  item.appendChild(content);

  if (!isForeignPublic) {
    const more = document.createElement('button');
    more.type = 'button';
    more.className = 'btn-delete';
    more.textContent = '⋯';
    more.title = '会话操作';
    more.setAttribute('aria-label', '会话操作');
    more.addEventListener('mousedown', e => e.stopPropagation());
    more.addEventListener('click', e => {
      e.preventDefault();
      e.stopPropagation();
      openSessionMenu(more, s, item, row);
    });
    item.appendChild(more);
  }

  item.addEventListener('click', e => {
    if (e.target.closest('.btn-delete, .session-rename-input')) return;
    if (document.body.classList.contains('share-readonly')) {
      exitShareMode();
      return;
    }
    switchSession(sid).then(() => switchView('chat'));
  });
  return item;
}

function closeSessionMenu() {
  if (_sessionMenuCleanup) {
    try { _sessionMenuCleanup(); } catch (_) {}
    _sessionMenuCleanup = null;
  }
  if (_sessionMenuEl) {
    _sessionMenuEl.remove();
    _sessionMenuEl = null;
  }
}

function openSessionMenu(anchor, s, item, row) {
  closeSessionMenu();
  const menu = document.createElement('div');
  menu.className = 'session-menu';
  menu.setAttribute('role', 'menu');
  const makeItem = (action, label, danger) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'session-menu-item' + (danger ? ' danger' : '');
    b.dataset.action = action;
    b.textContent = label;
    b.setAttribute('role', 'menuitem');
    return b;
  };
  const renameBtn = makeItem('rename', '重命名');
  const pinned = pinnedSessionIds().has(s.session_id);
  const pinBtn = makeItem('pin', pinned ? '取消置顶' : '置顶');
  const delBtn = makeItem('delete', '删除', true);
  menu.append(renameBtn, pinBtn, delBtn);
  document.body.appendChild(menu);

  const rect = anchor.getBoundingClientRect();
  const width = menu.offsetWidth || 132;
  const height = menu.offsetHeight || 112;
  const left = Math.max(8, Math.min(rect.right - width, window.innerWidth - width - 8));
  let top = rect.bottom + 4;
  if (top + height > window.innerHeight - 8) top = rect.top - height - 4;
  menu.style.left = left + 'px';
  menu.style.top = Math.max(8, top) + 'px';

  renameBtn.addEventListener('click', e => {
    e.stopPropagation();
    closeSessionMenu();
    startSessionRename(item, s, row);
  });
  pinBtn.addEventListener('click', e => {
    e.stopPropagation();
    const pins = pinnedSessionIds();
    if (pins.has(s.session_id)) pins.delete(s.session_id); else pins.add(s.session_id);
    savePinnedSessionIds();
    closeSessionMenu();
    renderSessionList();
  });
  let armed = false;
  let timer = null;
  delBtn.addEventListener('click', async e => {
    e.stopPropagation();
    if (!armed) {
      armed = true;
      delBtn.textContent = '确认删除';
      delBtn.classList.add('confirming');
      timer = setTimeout(() => {
        if (!delBtn.isConnected) return;
        armed = false;
        delBtn.textContent = '删除';
        delBtn.classList.remove('confirming');
      }, 3000);
      return;
    }
    if (timer) { clearTimeout(timer); timer = null; }
    closeSessionMenu();
    await deleteSessionFromList(s);
  });

  const onDocDown = e => {
    if (menu.contains(e.target) || anchor.contains(e.target)) return;
    closeSessionMenu();
  };
  const onKey = e => {
    if (e.key === 'Escape') {
      e.preventDefault();
      closeSessionMenu();
    }
  };
  const onScroll = () => closeSessionMenu();
  setTimeout(() => {
    document.addEventListener('mousedown', onDocDown, true);
    document.addEventListener('keydown', onKey, true);
    window.addEventListener('resize', onScroll);
    window.addEventListener('scroll', onScroll, true);
  }, 0);
  _sessionMenuCleanup = () => {
    document.removeEventListener('mousedown', onDocDown, true);
    document.removeEventListener('keydown', onKey, true);
    window.removeEventListener('resize', onScroll);
    window.removeEventListener('scroll', onScroll, true);
  };
  _sessionMenuEl = menu;
}

function startSessionRename(item, s, row) {
  const name = item.querySelector('.session-item-name');
  if (!name) return;
  const raw = String(s.title || '').trim();
  const initial = (!sessionTitleIsTemplate(raw) ? raw : (row.base || row.title || ''));
  const input = document.createElement('input');
  input.type = 'text';
  input.className = 'session-rename-input';
  input.value = initial;
  input.maxLength = 80;
  input.setAttribute('aria-label', '重命名会话');
  item.classList.add('is-renaming');
  name.replaceWith(input);
  input.focus();
  input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    input.disabled = true;
    const value = input.value.trim();
    item.classList.remove('is-renaming');
    if (!save || !value || value === initial) {
      renderSessionList();
      return;
    }
    try {
      await api.patchSession(s.session_id, { title: value });
      s.title = value;
      renderSessionList();
      await refreshSessionList();
    } catch (err) {
      showToast('重命名失败：' + (err.message || err));
      renderSessionList();
    }
  };
  input.addEventListener('click', e => e.stopPropagation());
  input.addEventListener('mousedown', e => e.stopPropagation());
  input.addEventListener('keydown', e => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); finish(true); }
    else if (e.key === 'Escape') { e.preventDefault(); finish(false); }
  });
  input.addEventListener('blur', () => finish(true));
}

async function deleteSessionFromList(s) {
  try {
    await api.deleteSession(s.session_id);
    const pins = pinnedSessionIds();
    if (pins.delete(s.session_id)) savePinnedSessionIds();
    if (state.currentSid === s.session_id) {
      state.currentSid = null;
      forgetSession();
      el.messages.innerHTML = '';
      updateSessionHeader(null);
      clearArtifact();
      clearCanvasNodes();
      hideToolConfirm();
      switchView('home');
    }
    await refreshSessionList();
  } catch (err) {
    showToast('删除失败：' + (err.message || err));
  }
}

const SESSION_PAGE_SIZE = 50;
let _sessionEntries = [];
let _sessionCursor = 0;
let _sessionRenderedItems = 0;

function appendSessionEntries(limit) {
  if (!el.sessionList) return;
  let added = 0;
  while (_sessionCursor < _sessionEntries.length && added < limit) {
    const entry = _sessionEntries[_sessionCursor++];
    if (entry.kind === 'group') {
      const head = document.createElement('div');
      head.className = 'section-title session-group-title';
      head.textContent = entry.label;
      el.sessionList.appendChild(head);
      continue;
    }
    el.sessionList.appendChild(buildSessionItem(entry.row));
    _sessionRenderedItems += 1;
    added += 1;
  }
}

function ensureSessionScrollBinding() {
  const host = el.sessionList && el.sessionList.closest('.side-section');
  if (!host || host.dataset.sessionPageBound) return;
  host.dataset.sessionPageBound = '1';
  host.addEventListener('scroll', () => {
    if (host.scrollTop + host.clientHeight >= host.scrollHeight - 180) {
      appendSessionEntries(SESSION_PAGE_SIZE);
    }
  });
}

function renderSessionList() {
  if (!el.sessionList) return;
  if (_sessionMenuEl) return;
  if (document.querySelector('#sessionList .session-item.is-renaming')) return;
  closeSessionMenu();
  const scrollHost = el.sessionList.closest('.side-section');
  const keepScroll = scrollHost ? scrollHost.scrollTop : 0;
  const keepItems = Math.max(SESSION_PAGE_SIZE, _sessionRenderedItems || 0);
  el.sessionList.innerHTML = '';
  _sessionEntries = [];
  _sessionCursor = 0;
  _sessionRenderedItems = 0;
  if (!state.sessions.length) {
    const empty = document.createElement('div');
    empty.className = 'dim';
    empty.style.padding = '10px 8px';
    empty.textContent = '还没有会话';
    el.sessionList.appendChild(empty);
    return;
  }
  let prevBase = '';
  let prevTitle = '';
  for (const group of buildSessionGroups()) {
    const rows = group.sessions.map(s => {
      const info = resolveSessionTitle(s);
      let title = info.title;
      if (title === prevBase) {
        // 相邻同名：用 HH:mm 区分，仍相同则补秒，避免再出现 (2)
        if (/ · \d{2}:\d{2}$/.test(info.title)) {
          const secClock = sessionClock(s.last_activity, true);
          if (secClock) title = info.title.replace(/ · \d{2}:\d{2}$/, ` · ${secClock}`);
        } else {
          const clock = sessionClock(s.last_activity);
          if (clock) {
            const suffix = ` · ${clock}`;
            title = truncateSessionTitle(info.title, Math.max(6, 16 - Array.from(suffix).length)) + suffix;
          }
        }
        if (title === prevTitle) {
          const secClock = sessionClock(s.last_activity, true);
          if (secClock) {
            const suffix = ` · ${secClock}`;
            title = truncateSessionTitle(info.base || info.title, Math.max(6, 16 - Array.from(suffix).length)) + suffix;
          }
        }
        if (title === prevTitle) {
          const code = String(s.session_id || '').slice(-4);
          title = truncateSessionTitle(info.base || info.title, 10) + ` · ${code}`;
        }
      } else {
        prevBase = info.title;
      }
      prevTitle = title;
      return {
        s, title, full: info.full || title,
        base: info.base || title, hideCap: !!info.hideCap,
      };
    });
    if (!rows.length) continue;
    _sessionEntries.push({ kind: 'group', label: group.label });
    rows.forEach(row => _sessionEntries.push({ kind: 'item', row }));
  }
  appendSessionEntries(keepItems);
  ensureSessionScrollBinding();
  if (scrollHost) scrollHost.scrollTop = keepScroll;
}

function openNewSessionFromSidebar() {
  if (document.body.classList.contains('share-readonly')) {
    exitShareMode().then(() => openNewSessionModal({}));
    return;
  }
  openNewSessionModal({});
}

const btnSessionNew = document.getElementById('btnSessionNew');
if (btnSessionNew) btnSessionNew.addEventListener('click', openNewSessionFromSidebar);
async function switchSession(sid, opts = {}) {
  if (sid === state.currentSid && !opts.force) { restoreLiveTurn(); return; }
  detachOtherStreams(sid);
  // 换会话：上一个会话的批次进度轮询必须停掉，否则会把旧批次的进度
  // 写进新会话的任务行。
  stopProgressPoll();
  state.currentSid = sid; rememberSession(sid);
  state.lastIdx = -1;
  state.stickToBottom = true;          // 切会话总是从底部开始看
  el.messages.innerHTML = ''; clearArtifact();
  clearCanvasNodes();   // 画布跟随会话：换会话先清空，再摆该会话最后一个产物
  hideToolConfirm();
  const s = state.sessions.find(x => x.session_id === sid);
  updateSessionHeader(s);
  if (s) {
    if (el.llmPicker)   el.llmPicker.value   = s.preferred_llm_model   || '';
    if (el.imagePicker) el.imagePicker.value = s.preferred_image_model || '';
    if (el.videoPicker) el.videoPicker.value = s.preferred_video_model || '';
    if (window.CbSelect) window.CbSelect.refreshAll(document.querySelector('.floater-model-row'));
  }
  try {
    const data = await api.pollMessages(sid, -1);
    const msgs = data.messages || [];
    const firstUserMsg = msgs.find(m => m.role === 'user' && normalizeSessionTitleText(m.text));
    if (firstUserMsg) cacheSessionFirstUser(sid, firstUserMsg.text);
    state.lastUserTs = 0; state.turnStartTs = 0;   // 回放按消息自身的 created_at 计时
    const lastAsst = [...msgs].reverse().find(x => x.role === 'assistant');
    for (const m of msgs) {
      const isStage = m.role === 'assistant' && m !== lastAsst
        && !!state.lastUserTs   // 首条欢迎语（还没出现过用户消息）不算阶段输出
        && !(m.tool_calls || []).length && !(m.artifacts || []).length;
      renderMessage(m, { stage: isStage });
      state.lastIdx = Math.max(state.lastIdx, m.idx);
    }
    // 回放时把该会话的全部产物（最近 12 个）自动摆到画布，多图/视频/html 并排。
    // 注意两个来源都要收：
    //   1) m.artifacts           —— 内核直接产出的 artifact（九图 show_media 等）
    //   2) m.events 里的 canvas_artifact —— 图片交付（open_result_view）走事件通道，
    //      只落在 events 里；漏了它会让「刷新/切回会话后画布空白」。
    const all = [];
    for (const m of (data.messages || [])) {
      if (m.role !== 'assistant') continue;
      if (m.artifacts) {
        for (const a of m.artifacts) { a._msgIdx = m.idx; all.push(a); }
      }
      for (const e of (m.events || [])) {
        if (e && e.type === 'canvas_artifact' && e.detail && e.detail.artifact) {
          e.detail.artifact._msgIdx = m.idx;
          all.push(e.detail.artifact);
        }
      }
      if (m.text) {
        for (const a of fileArtifactsFromText(m.text)) { a._msgIdx = m.idx; all.push(a); }
      }
    }
    for (const a of all.slice(-12)) autoShowArtifact(a);
  } catch (err) { console.warn('load session failed', err); }

  // 服务端报告该会话仍在执行（例如刷新过页面 / 从别的会话点回来）：
  // ① 标记执行中 ② 挂到这条 turn 的实时流（补历史事件，继续看阶段输出）
  // ③ 若 agent 正在等用户回答问题，把问题卡补出来
  const srvRunning = !!(state.sessions.find(x => x.session_id === sid) || {}).running;
  if (srvRunning) state.serverRunning.add(sid);
  if (srvRunning && !turnOf(sid)) {
    // 挂到别的页面发起的 turn：计时基准必须用「该轮用户消息的 created_at」，
    // 不能用本页 attach 的时间（否则阶段输出永远显示 +0.x s）。
    state.turnStartTs = state.lastUserTs || 0;
    attachRunningTurn(sid);
    restorePendingQuestion(sid);
  }
  // 该会话还在跑：把实时气泡挂回消息列表 + 补渲染切走期间产生的卡片
  const live = turnOf(sid);
  if (live && live.bubble && live.bubble.div) {
    el.messages.appendChild(live.bubble.div);
    if (!live.attached) state.lastUserTs = live.startedAt / 1000;   // 本页发起的 turn
  }
  flushCards(sid);
  const hasUserMsg = !!el.messages.querySelector('.msg.user');
  if (window.CBNewSessionMode) window.CBNewSessionMode(!hasUserMsg);
  syncTurnUi();
  renderSessionList();
  scrollMessagesToBottom(true);
}

// 回到「还在跑」的会话：把离开期间的阶段气泡与实时气泡按顺序挂回来，
// 并恢复“执行中”状态（这是“提交后可以离开，再点进来继续看进度”的核心）。
function restoreLiveTurn() {
  const t = currentTurn();
  if (!t || !t.bubble || !t.bubble.div) { syncTurnUi(); return; }
  const div = t.bubble.div;
  if (div.parentNode !== el.messages) {
    for (const n of (div.__stages || [])) {
      if (n.parentNode !== el.messages) el.messages.appendChild(n);
    }
    el.messages.appendChild(div);
  }
  scrollMessagesToBottom();
  syncTurnUi();
}

function updateSessionHeader(s) {
  window.__wbLastSession = s || null;
  if (!s) {
    el.sessionTitle.textContent = '—'; el.sessionTitle.title = '—';
    el.sessionMeta.textContent = '';
    renderSkillChip('chat', '');
    if (window.CbWorkbench && window.CbWorkbench.renderHeader) window.CbWorkbench.renderHeader(null);
    return;
  }
  const title = s.title || '(未命名)';
  el.sessionTitle.textContent = title;
  el.sessionTitle.title = title;
  const parts = [`user: ${s.user_id || 'default'}`, s.session_id];
  if (s.allowed_skills && s.allowed_skills.length) parts.push('路由: ' + s.allowed_skills.join(','));
  else parts.push('路由: 全部 skill');
  if (s.auto_mode) parts.push('⚡自动（免确认 · 循环放宽）');
  const mods = [];
  if (s.preferred_llm_model) mods.push(`LLM=${modelLabel(s.preferred_llm_model)}`);
  if (s.preferred_image_model) mods.push(`Img=${s.preferred_image_model}`);
  if (s.preferred_video_model) mods.push(`Vid=${s.preferred_video_model}`);
  if (s.preferred_vision_model) mods.push(`Vision=${s.preferred_vision_model}`);
  if (mods.length) parts.push(mods.join(' · '));
  if (s.workspace_path) parts.push(`workspace: ${s.workspace_path}`);
  el.sessionMeta.textContent = parts.join(' · ');   // 调试信息默认隐藏（.sr-only）
  const routed = s.allowed_skills || [];
  renderSkillChip('chat', routed.length === 0 ? '' : (routed.length === 1 ? skillDisplayName(routed[0]) : `${routed.length} 个技能`));
  if (window.CbWorkbench && window.CbWorkbench.renderHeader) window.CbWorkbench.renderHeader(s);
  const mode = document.getElementById('chatExecMode');
  if (mode) {
    mode.value = s.auto_mode ? 'auto' : 'ask';
    if (window.CbSelect) window.CbSelect.sync(mode);
  }
}

// ====== 新建对话弹窗 ======
function openNewSessionModal(preset) {
  preset = preset || {};
  el.newTitle.value = preset.title || '';
  const data = state.modelsData || { models: [], defaults: {} };
  const groups = { llm: [], image: [], video: [], embedding: [], other: [] };
  const categoryOf = {};
  for (const m of data.models || []) {
    (groups[m.category] || groups.other).push(m.id);
    categoryOf[m.id] = m.category;
  }
  const MODEL_DESC = {
    llm: '通用对话与 Agent 推理', image: '图像生成模型', video: '视频生成模型',
    embedding: '向量检索模型', other: '扩展能力模型', auto: '平台自动选择',
  };
  const populate = (sel, cats, defaultId, placeholder, explicitItems) => {
    if (!sel) return;
    sel.innerHTML = '';
    const empty = document.createElement('option');
    empty.value = ''; empty.textContent = placeholder;
    sel.appendChild(empty);
    const items = explicitItems || cats.flatMap(c => groups[c] || []);
    let total = 0;
    const seen = new Set();
    for (const id of items.slice().sort()) {
      if (seen.has(id)) continue;
      seen.add(id);
      const o = document.createElement('option');
      o.value = id; o.textContent = modelLabel(id);
      o.dataset.desc = MODEL_DESC[categoryOf[id] || 'other'] || '';
      if (id === defaultId) o.selected = true;
      sel.appendChild(o); total++;
    }
    if (!total) {
      const o = document.createElement('option'); o.disabled = true;
      o.textContent = '(服务端未配置该类模型)';
      sel.appendChild(o);
    }
  };
  const def = data.defaults || {};
  const roles = data.roles || {};
  const populateRole = (sel, role, fallbackCats, placeholder) => {
    const info = roles[role];
    if (info && (info.models || []).length) {
      populate(sel, [], info.default || '', placeholder, info.models);
    } else {
      populate(sel, fallbackCats, def[role === 'agent' ? 'llm' : role], placeholder);
    }
  };
  populateRole(el.newLlm,   'agent', ['llm'], '默认');
  populateRole(el.newImage, 'image', ['image'], '默认');
  populateRole(el.newVideo, 'video', ['video'], '默认');
  const presetSkills = new Set(preset.allowed_skills || state.pendingAllowedSkills || []);
  const skills = (state.skillsData?.skills) || [];
  el.newSkillList.innerHTML = '';
  if (!skills.length) el.newSkillList.innerHTML = '<div class="dim">没发现 skill</div>';
  else {
    for (const sk of skills) {
      const label = document.createElement('label');
      const cb = document.createElement('input');
      cb.type = 'checkbox'; cb.value = sk.name;
      if (presetSkills.has(sk.name)) cb.checked = true;
      label.appendChild(cb);
      const text = document.createElement('span');
      const meta = sk.media ? `media: ${sk.media}`
        : (sk.scripts && sk.scripts.length ? `scripts: ${sk.scripts.length}` : 'prompt');
      text.innerHTML = `<code>${escapeHtml(sk.name)}</code> <span class="dim">· ${escapeHtml(meta)}</span>`;
      label.appendChild(text);
      el.newSkillList.appendChild(label);
    }
  }
  el.modal.hidden = false;
}
function closeNewSessionModal() { el.modal.hidden = true; state.pendingAllowedSkills = null; }

async function confirmNewSession() {
  const picked = Array.from(el.newSkillList.querySelectorAll('input[type=checkbox]:checked')).map(cb => cb.value);
  const body = {
    title: el.newTitle.value.trim() || null,
    llm_model: el.newLlm.value || null,
    image_model: el.newImage.value || null,
    video_model: el.newVideo.value || null,
    allowed_skills: picked,
    auto_mode: autoModePref(),
  };
  closeNewSessionModal();
  try {
    const resp = await api.createSession(body);
    await refreshSessionList();
    await switchSession(resp.session_id);
    switchView('chat');
    el.input.focus();
  } catch (err) { alert('新建会话失败：' + err.message); }
}

// 直接以某条 user text 建一个新 session 并发消息（landing / tool view 用）
async function quickCreateAndSend(text, preset) {
  preset = preset || {};
  // 并行点击「开始创作」：建会话/切换/首发按顺序排队，但每个会话的 turn 是并行跑的
  state._quickChain = state._quickChain.then(
    () => quickCreateAndSendOnce(text, preset),
    () => quickCreateAndSendOnce(text, preset),
  );
  return state._quickChain;
}

async function quickCreateAndSendOnce(text, preset) {
  try {
    const resp = await api.createSession({
      title: preset.title || null,
      llm_model: preset.llm_model || null,
      image_model: preset.image_model || null,
      video_model: preset.video_model || null,
      vision_model: preset.vision_model || null,
      allowed_skills: preset.allowed_skills || [],
      auto_mode: autoModePref(),
    });
    // 首页「本次待发送上传的文件」并入新会话的上传索引：建完会话就能 @ 到
    try {
      for (const it of (preset.uploads || [])) recordUpload(resp.session_id, it);
      adoptUploads('home', resp.session_id);
    } catch (e) { /* 忽略 */ }
    await refreshSessionList();
    await switchSession(resp.session_id);
    switchView('chat');
    state.pendingSendText = text;
    setInputText(visibleMessageText(text));
    // 延迟一帧让 switchView 完成布局
    setTimeout(() => el.form.dispatchEvent(new Event('submit')), 60);
  } catch (err) { alert('发送失败：' + err.message); }
}

// ====== Skill 市场渲染（封面卡 + AI 语义搜索）======
const SKILL_COVERS = {
  'ad-creative-derive': '/static/assets/home/v10/skill-ad-creative-derive.webp?v=20261202-4',
  'ad-ecommerce-set': '/static/assets/home/v10/skill-ad-ecommerce-set.webp?v=20261201-18',
  'ad-image-replica': '/static/assets/home/v10/card-ad-image-replica.webp?v=20261201-18',
  'ad-multi-ratio': '/static/assets/home/v10/skill-ad-multi-ratio.webp?v=20261201-18',
  'code2image-art-assets': '/static/assets/home/v10/playable-real-assets.webp?v=20261201-18',
  'hotspot-fetch': '/static/assets/home/v10/skill-hotspot-fetch.webp?v=20261202-4',
  'interactive-creative-ad': '/static/assets/home/v10/playable-real-interactive.webp?v=20261201-18',
  'nine-grid-ad-replica': '/static/assets/home/v10/card-nine-grid-ad-replica.webp?v=20261201-18',
  'persona-nine': '/static/assets/home/v10/skill-persona-nine.webp?v=20261201-19',
  'playable-ad-forge': '/static/assets/home/v10/playable-real-ad.webp?v=20261201-18',
  'playable-delivery': '/static/assets/home/v10/skill-playable-delivery.webp?v=20261201-18',
  'playable-qa': '/static/assets/home/v10/playable-real-analysis.webp?v=20261201-18',
  'playable-to-playable': '/static/assets/home/v10/playable-real-derive.webp?v=20261201-18',
};
// 详情页宽幅封面（3.3:1）；技能卡仍用 SKILL_COVERS
const SKILL_DETAIL_COVERS = {
  'playable-ad-forge': '/static/assets/home/v10/detail-playable-ad-forge.webp?v=20261201-20',
  'persona-nine': '/static/assets/home/v10/detail-persona-nine.webp?v=20261201-20',
};
// 轻量同义词扩展：让自然语言查询能命中英文 skill 名/描述
const SKILL_SYNONYMS = {
  '广告': ['ad', 'advertising', 'creative'],
  '图': ['image', 'creative', 'ad'],
  '生图': ['image', 'generate', 'creative'],
  '复刻': ['replica', 'ad-image-replica'],
  '裂变': ['fission', 'replica', 'ad-image-replica'],
  '爆款': ['replica', 'ad', 'creative', 'insight'],
  '参考': ['reference', 'replica'],
  '试玩': ['playable', 'game', 'html', '互动'],
  '质检': ['qa', 'playable-qa', 'audit', 'verification'],
  '游戏': ['playable', 'game', '互动'],
  '互动': ['playable', 'interactive', 'game'],
  '亚马逊': ['amazon', 'ecommerce', 'ad-ecommerce-set'],
  '电商': ['ecommerce', 'product', 'ad-ecommerce-set'],
  '商品': ['product', 'ecommerce', 'ad-ecommerce-set'],
  '理解': ['product', 'analysis', 'vision'],
  '看图': ['image', 'vision'],
  '识别': ['image', 'vision', 'ocr'],
  '文字': ['image', 'ocr', 'text'],
  '视频': ['video', 'playable', 'creative'],
  '创意': ['creative', 'ad', 'image'],
  '文案': ['copy', 'creative'],
  '页面': ['page', 'html'],
  '套图': ['image', 'creative', 'set', 'ad-ecommerce-set'],
  '九图': ['image', 'grid', 'creative', 'persona-nine'],
};

function normalizeSkillQuery(q) {
  return (q || '').toLowerCase().replace(/[，。！？、,.!?;；:：()（）]/g, ' ').trim();
}

function skillQueryTerms(q) {
  const terms = new Set();
  for (const tok of normalizeSkillQuery(q).split(/\s+/).filter(Boolean)) {
    terms.add(tok);
    for (const [key, vals] of Object.entries(SKILL_SYNONYMS)) {
      if (tok.includes(key) || key.includes(tok)) vals.forEach(v => terms.add(v));
    }
  }
  return Array.from(terms);
}

function scoreSkill(sk, terms, rawQuery) {
  if (!terms.length) return { score: 0, hits: [] };
  const name = (sk.name || '').toLowerCase();
  const hay = `${name} ${sk.description || ''} ${(sk.scripts || []).join(' ')}`.toLowerCase();
  let score = 0;
  const hits = new Set();
  for (const t of terms) {
    if (!t) continue;
    if (hay.includes(t)) {
      score += t.length >= 2 ? 3 : 1;
      hits.add(t);
      if (name.includes(t)) score += 4;
    }
  }
  // 中文单字覆盖率兜底（查询与描述用词不一致时仍能命中）
  for (const ch of normalizeSkillQuery(rawQuery).replace(/\s+/g, '')) {
    if (hay.includes(ch)) score += 0.5;
  }
  return { score, hits: Array.from(hits) };
}

function renderSkillGrid() {
  if (!el.skillGrid) return;
  const skills = state.skillsData?.skills || [];
  const query = (state.skillQuery || '').trim();
  const terms = skillQueryTerms(query);
  el.skillGrid.innerHTML = '';

  const statusEl = document.getElementById('skillSearchStatus');
  if (!skills.length) {
    el.skillGrid.innerHTML = '<div class="skill-grid-empty">没发现 skill（skills/*/SKILL.md）</div>';
    if (statusEl) statusEl.hidden = true;
    return;
  }

  const ranked = skills
    .map(sk => ({ sk, ...scoreSkill(sk, terms, query) }))
    .filter(x => !query || x.score > 0)
    // 无搜索词：服务端已按使用频率排好（保持原序）；搜索时按相关度，同分看使用次数
    .sort((a, b) => (query
      ? (b.score - a.score) || ((b.sk.usage || 0) - (a.sk.usage || 0))
      : 0));

  if (statusEl) {
    if (!query) {
      statusEl.hidden = true;
    } else if (ranked.length) {
      const top = ranked[0].sk.name;
      statusEl.hidden = false;
      statusEl.innerHTML = `✦ AI 为「<b>${escapeHtml(query)}</b>」找到 ${ranked.length} 个 skill · 最匹配：<b>${escapeHtml(top)}</b>`;
    } else {
      statusEl.hidden = false;
      statusEl.innerHTML = `没有找到与「<b>${escapeHtml(query)}</b>」直接匹配的 skill，试试换个说法，或直接浏览全部能力。`;
    }
  }

  if (!ranked.length) {
    el.skillGrid.innerHTML = `<div class="skill-grid-empty">没有匹配的 skill。<br>试试「<b>爆款复刻</b>」「<b>游戏试玩</b>」「<b>亚马逊 A+</b>」，或清空搜索浏览全部。</div>`;
    return;
  }

  for (const { sk, score } of ranked) {
    const card = document.createElement('div');
    card.className = 'skill-card';
    const cover = SKILL_COVERS[sk.name];
    const coverHtml = cover
      ? `<div class="skill-cover"><img src="${cover}" alt=""></div>`
      : `<div class="skill-cover"><span class="skill-initial">${escapeHtml((sk.name || '?').slice(0, 1).toUpperCase())}</span></div>`;
    const reason = query && score > 0
      ? `<div class="skill-reason">AI 匹配度 ${Math.min(99, Math.round(score * 8))}%</div>`
      : '';
    card.innerHTML = `
      ${coverHtml}
      <div class="skill-body">
        <h4><span class="skill-dot"></span>${escapeHtml(sk.name)}</h4>
        <div class="desc">${escapeHtml(sk.description || '(无描述)')}</div>
        ${reason}
        ${sk.usage ? `<div class="skill-usage">🔥 已使用 ${sk.usage} 次</div>` : ''}
        <div class="skill-actions">
          <button class="btn-primary" data-skill="${escapeAttr(sk.name)}">新建会话</button>
          <button type="button" class="skill-more-btn">更多<span class="more-arrow">→</span></button>
        </div>
      </div>`;
    card.querySelector('.btn-primary').addEventListener('click', () => {
      openNewSessionModal({ allowed_skills: [sk.name], title: `${sk.name} 任务` });
    });
    card.querySelector('.skill-more-btn').addEventListener('click', () => {
      openSkillDetail(sk.name);
    });
    el.skillGrid.appendChild(card);
  }
}

// ====== Skill 详情页（卡片只显示定长简介，「更多」才看具体内容）======
state.skillDetailCache = new Map();

async function openSkillDetail(name) {
  if (!name) return;
  let d = state.skillDetailCache.get(name);
  if (!d) {
    try {
      const r = await fetch('/api/skills/' + encodeURIComponent(name));
      if (!r.ok) throw new Error('HTTP ' + r.status);
      d = await r.json();
      state.skillDetailCache.set(name, d);
    } catch (e) {
      showToast('读取技能详情失败：' + (e.message || e));
      return;
    }
  }
  renderSkillDetail(d);
  switchView('skill-detail');
}

function renderSkillDetail(d) {
  const cover = SKILL_DETAIL_COVERS[d.name] || SKILL_COVERS[d.name];
  const coverEl = document.getElementById('sdCover');
  if (coverEl) {
    coverEl.innerHTML = cover
      ? `<img src="${cover}" alt="">`
      : `<span class="skill-initial">${escapeHtml((d.name || '?').slice(0, 1).toUpperCase())}</span>`;
  }
  const nameEl = document.getElementById('sdName');
  if (nameEl) nameEl.textContent = d.name || '—';
  const descEl = document.getElementById('sdDesc');
  if (descEl) descEl.textContent = d.description || '(无描述)';
  const chipsEl = document.getElementById('sdChips');
  if (chipsEl) {
    const chips = [];
    if (d.scope) chips.push(`<span class="sd-chip">范围 <b>${escapeHtml(d.scope)}</b></span>`);
    if (d.media) chips.push(`<span class="sd-chip">媒体 <b>${escapeHtml(d.media)}</b></span>`);
    chips.push(`<span class="sd-chip">已使用 <b>${Number(d.usage) || 0}</b> 次</span>`);
    chipsEl.innerHTML = chips.join('');
  }
  const scriptsEl = document.getElementById('sdScripts');
  if (scriptsEl) {
    scriptsEl.innerHTML = (d.scripts || []).length
      ? d.scripts.map(s => `<code>${escapeHtml(s)}</code>`).join('')
      : '<span class="dim">纯指令 skill（无可执行脚本）</span>';
  }
  const bodyEl = document.getElementById('sdBody');
  if (bodyEl) bodyEl.textContent = d.body || '(SKILL.md 为空)';
  const goBtn = document.getElementById('btnSkillDetailGo');
  if (goBtn) {
    goBtn.onclick = () => openNewSessionModal({ allowed_skills: [d.name], title: `${d.name} 任务` });
  }
}

const btnSkillDetailBack = document.getElementById('btnSkillDetailBack');
if (btnSkillDetailBack) btnSkillDetailBack.addEventListener('click', () => switchView('skill-market'));

// ====== bootstrap ======
// 退出只读分享模式：点击菜单跳转正常应用时调用
// —— 去 body class（恢复输入框/按钮等一切交互 UI）、URL 去 token、状态复位
async function exitShareMode() {
  if (!document.body.classList.contains('share-readonly')) return;
  document.body.classList.remove('share-readonly');
  state.shareToken = null;
  state.currentSid = null;
  state.lastIdx = -1;
  state.sessions = [];
  el.messages.innerHTML = '';
  clearCanvasNodes();
  hideToolConfirm();
  // URL 去掉 /share/<token>（replace 不留历史记录，后退不会回到只读页）
  history.replaceState(null, '', '/');
  // 单会话列表/徽标清理：renderSessionList 会重画列表；徽标手动移除
  document.querySelectorAll('.share-badge').forEach(b => b.remove());
  // 恢复正常数据与 UI
  await bootstrap();
}

// ── 只读分享模式：/share/<token> 复用主应用完整呈现（不新建页面）──
async function enterShareView(token) {
  document.body.classList.add('share-readonly');
  try {
    const r = await fetch('/api/chat/share/' + encodeURIComponent(token) + '/messages');
    if (!r.ok) throw new Error('分享链接不存在或已失效');
    const data = await r.json();
    state.currentSid = data.session_id;
    state.shareToken = token;
    document.title = (data.title || '分享的对话') + ' · AdCreativeBuddy';
    switchView('chat');
    // 会话头显示只读标记
    const s = {
      session_id: data.session_id, user_id: '—',
      title: (data.title || '分享的对话') + '（只读）',
      allowed_skills: [], auto_mode: false,
      preferred_llm_model: '', preferred_image_model: '',
      preferred_video_model: '', preferred_vision_model: '',
      workspace_path: '',
    };
    updateSessionHeader(s);
    // 左侧列表只显示被分享的这一个会话（active 态），访问者明确自己在哪个会话
    state.sessions = [{
      session_id: data.session_id, user_id: '—',
      title: data.title || '分享的对话',
      preferred_llm_model: '', preferred_image_model: '',
      preferred_video_model: '', preferred_vision_model: '',
      allowed_skills: [], auto_mode: false, message_count: data.messages.length,
      created_at: data.created_at, last_activity: Date.now() / 1000, workspace_path: '',
    }];
    renderSessionList();
    // 列表区上方放只读徽标（替代「我的空间」标题）
    const badge = document.createElement('div');
    badge.className = 'share-badge';
    badge.textContent = '◆ 只读分享';
    if (el.sessionList && el.sessionList.parentNode) {
      el.sessionList.parentNode.insertBefore(badge, el.sessionList);
    }
    // 消息流：与 renderMessage 完全同源（含时间线/md/产物内联）
    state.lastUserTs = 0; state.turnStartTs = 0;
    const shareLastAsst = [...(data.messages || [])]
      .reverse().find(x => x.role === 'assistant');
    for (const m of (data.messages || [])) {
      // 产物 URL 重写：会话文件服务 → token 鉴权的分享文件服务
      if (m.artifacts) {
        m.artifacts = m.artifacts.map(a => {
          const u = String(a.url || '');
          const mm = u.match(/^\/api\/chat\/sessions\/([^/]+)\/files\?path=(.*)$/);
          if (mm) a.url = '/api/chat/share/' + encodeURIComponent(token) + '/files?path=' + mm[2];
          return a;
        });
      }
      const isStage = m.role === 'assistant' && m !== shareLastAsst
        && !!state.lastUserTs
        && !(m.tool_calls || []).length && !(m.artifacts || []).length;
      renderMessage(m, { stage: isStage });
      state.lastIdx = Math.max(state.lastIdx, m.idx);
    }
    // 产物全部上画布（与正常回放一致）
    const all = [];
    for (const m of (data.messages || [])) {
      if (m.role === 'assistant' && m.artifacts) all.push(...m.artifacts);
      if (m.role === 'assistant' && m.text) all.push(...fileArtifactsFromText(m.text));
    }
    for (const a of all.slice(-12)) autoShowArtifact(a);
    if (!data.messages || !data.messages.length) {
      const d = document.createElement('div');
      d.className = 'msg assistant';
      d.textContent = '该会话还没有内容';
      el.messages.appendChild(d);
    }
    // 分享页是只读回放，不能套用「新会话空状态」；否则消息会被隐藏
    if (window.CBNewSessionMode) window.CBNewSessionMode(false);
  } catch (err) {
    switchView('chat');
    const d = document.createElement('div');
    d.className = 'msg assistant';
    d.textContent = '❌ ' + err.message;
    el.messages.appendChild(d);
  }
}

async function loadAuthUser() {
  // 当前登录用户：侧栏显示名；管理员显示后台入口
  try {
    const resp = await fetch('/api/auth/me');
    if (resp.status === 401) { handleAuth401(resp); return null; }
    if (!resp.ok) return null;
    const me = (await resp.json()).user;
    state.me = me || null;
    if (me && me.username) {
      if (el.userName) el.userName.textContent = me.username;
      const avatar = document.querySelector('.sidebar-footer .user-avatar');
      if (avatar) avatar.textContent = me.username.slice(0, 1).toUpperCase();
      // 运行状态只对管理员显示；非管理员不暴露 kernel/凭证探测信息
      const statusEl = document.getElementById('status');
      if (statusEl) statusEl.hidden = !me.is_admin;
      if (me.is_admin) {
        const foot = document.querySelector('.sidebar-footer');
        if (foot && !document.getElementById('adminEntryLink')) {
          const a = document.createElement('a');
          a.id = 'adminEntryLink';
          a.className = 'user-admin-link';
          a.href = '/admin.html';
          a.title = '用户管理';
          a.innerHTML = '<span>🛡 用户管理</span>';
          // 和用户名放在同一行右侧，避免在固定高度的 footer 里再压一行
          const row = foot.querySelector('.user-row');
          if (row) row.appendChild(a);
          else foot.insertBefore(a, foot.firstChild);
        }
      }
    }
    return me;
  } catch (e) { return null; }
}

async function bootstrap() {
  loadAuthUser();   // 并行，不阻塞主界面
  try {
    const h = await api.healthz();
    const cap = h.capability || {};
    const parts = [];
    parts.push(cap.mps_credentials ? 'MPS ✓' : 'MPS ✗');
    parts.push(cap.cos_credentials ? 'COS ✓' : 'COS ✗');
    parts.push('kernel=' + h.agent_kernel);
    const ready = cap.mps_credentials && cap.cos_credentials;
    el.status.className = 'status status-row ' + (ready ? 'ok' : 'err');
    el.status.textContent = parts.join(' · ');
  } catch (e) {
    el.status.className = 'status status-row err';
    el.status.textContent = '健康检查失败: ' + e.message;
  }
  state.modelsData = await api.models().catch(e => { console.warn(e); return null; });
  state.skillsData = await api.skills().catch(e => { console.warn(e); return null; });
  state.subagentsData = await api.subagents().catch(e => { console.warn(e); return null; });
  populateModelPicker();
  await refreshSessionList();

  // 恢复上次 session，但默认停在 home
  const remembered = rememberedSession();
  if (remembered && state.sessions.some(s => s.session_id === remembered)) {
    await switchSession(remembered);
  }
  switchView('home');
}

const MODEL_LABELS = {
  auto: 'auto模式',
};
function modelLabel(id) { return MODEL_LABELS[id] || id || ''; }

function populateModelPicker() {
  if (!state.modelsData) return;
  const groups = { llm: [], image: [], video: [], embedding: [], other: [] };
  const categoryOf = {};
  for (const m of state.modelsData.models || []) {
    (groups[m.category] || groups.other).push(m.id);
    categoryOf[m.id] = m.category;
  }
  const MODEL_DESC = {
    llm: '通用对话与 Agent 推理', image: '图像生成模型', video: '视频生成模型',
    embedding: '向量检索模型', other: '扩展能力模型', auto: '平台自动选择',
  };
  const roles = state.modelsData.roles || {};
  const defs = state.modelsData.defaults || {};
  const fillList = (picker, items, defaultId, placeholder) => {
    if (!picker) return;
    picker.innerHTML = '';
    const empty = document.createElement('option');
    empty.value = ''; empty.textContent = placeholder;
    picker.appendChild(empty);
    let total = 0;
    const seen = new Set();
    for (const id of (items || []).slice().sort((a, b) => a === 'auto' ? -1 : b === 'auto' ? 1 : 0)) {
      if (seen.has(id)) continue;
      seen.add(id);
      const o = document.createElement('option');
      o.value = id; o.textContent = modelLabel(id);
      o.dataset.desc = MODEL_DESC[categoryOf[id] || 'other'] || '';
      if (id === defaultId) o.selected = true;
      picker.appendChild(o); total++;
    }
    if (!total) {
      const o = document.createElement('option'); o.disabled = true;
      o.textContent = '(无该类模型)';
      picker.appendChild(o);
    }
  };
  const fillCats = (picker, cats, defaultId, placeholder) => {
    const items = [];
    for (const cat of cats) items.push(...(groups[cat] || []));
    fillList(picker, items, defaultId, placeholder);
  };
  // 有服务端角色配置时，下拉只展示配置里允许的模型集合
  const fillRole = (picker, role, fallbackCats, placeholder) => {
    const info = roles[role];
    if (info && (info.models || []).length) {
      fillList(picker, info.models, info.default || '', placeholder);
    } else {
      const defKey = role === 'agent' ? 'llm' : role;
      fillCats(picker, fallbackCats, defs[defKey], placeholder);
    }
  };
  fillRole(el.llmPicker,       'agent', ['llm', 'image', 'video', 'other'], '默认');
  fillRole(el.llmPickerFooter, 'agent', ['llm'], '默认');
  fillRole(el.landingLlm,      'agent', ['llm'], '默认');
  fillRole(el.landingImage,    'image', ['image'], '默认');
  fillRole(el.landingVideo,    'video', ['video'], '默认');
  fillRole(el.imagePicker,     'image', ['image'], '默认');
  fillRole(el.videoPicker,     'video', ['video'], '默认');
}

// ====== 模型偏好 / 使用确认 ======
function roleModelInfo(role) {
  return (state.modelsData?.roles || {})[role] || null;
}

// 把选择值收敛到服务端角色配置；空值 → 服务端默认
function effectiveModelPrefs(overrides) {
  const out = {};
  for (const role of ['agent', 'image', 'video', 'vision']) {
    const info = roleModelInfo(role);
    const chosen = (overrides && overrides[role]) || '';
    if (info && (info.models || []).length) {
      out[role] = chosen && info.models.includes(chosen)
        ? chosen : (info.default || info.models[0]);
    } else {
      out[role] = chosen;
    }
  }
  return out;
}

// ====== 媒体生成确认卡（对标 tcs media-params confirm）======
// agent 提问卡：question + 可选按钮 + 自由输入。答完 POST /question-answer，
// MCP 子进程轮询到答复后本轮对话自动继续（对标 Claude 的 AskUserQuestion）。
// 同一时刻只应有一个待答问题：新问题出现时，把旧的未答卡片置为已过期，
// 避免用户点到旧卡片、把答复绑到旧 request_id 上（生产 sess-52ea6ed3a6d04a39 的现象）
function expireOpenAskCards() {
  document.querySelectorAll('.msg.ask-card:not(.answered)').forEach(card => {
    card.classList.add('answered', 'expired');
    card.querySelectorAll('button, input').forEach(el => { el.disabled = true; });
    if (!card.querySelector('.ask-done')) {
      const d = document.createElement('div');
      d.className = 'ask-done';
      d.style.color = '#9aa3af';
      d.textContent = '⌛ 已过期（agent 已重新提问）';
      card.appendChild(d);
    }
  });
}

function showUserQuestion(detail, bubble) {
  if (!detail || !detail.question) return;
  const sid = state.currentSid;
  const rid = detail.request_id || '';
  // 去重：刷新后会「/pending 补渲染」+「挂流历史回放」各来一次，同一 request_id 只留一张
  if (rid && document.querySelector(`.ask-card[data-rid="${rid}"]`)) return;
  expireOpenAskCards();
  const card = document.createElement('div');
  card.className = 'msg assistant ask-card';
  card.dataset.rid = rid;
  const opts = (detail.options || []).map(o => String(o));
  const multi = !!detail.allow_multiple;
  const freeOk = detail.allow_free_text !== false;
  card.innerHTML = `
    <div class="ask-head">🙋 Agent 想跟你确认 <span class="ask-timer" data-role="timer"></span></div>
    <div class="ask-q">${renderMarkdown(detail.question || '')}</div>
    ${opts.length ? `<div class="ask-opts">${opts.map((o, i) =>
        `<button type="button" class="ask-opt" data-opt="${escapeAttr(o)}">${escapeHtml(o)}</button>`).join('')}</div>` : ''}
    ${freeOk ? `<div class="ask-free">
      <input type="text" class="ask-input" placeholder="${opts.length ? '或直接输入你的回答…' : '输入你的回答…'}">
      <button type="button" class="btn-primary ask-send">回答</button>
    </div>` : ''}`;
  const streamTail = bubble && bubble.div ? bubble.div : null;
  (streamTail ? streamTail.parentNode : el.messages).insertBefore(card, streamTail);
  // 展开的活动时间线会把问题框顶出视口。提问出现时先折叠当前执行中的活动条，再把问题框带到输入框附近。
  const liveRoot = streamTail || el.messages?.querySelector('.msg.assistant.live');
  liveRoot?.querySelectorAll('details.timeline').forEach(tl => { tl.open = false; });
  scrollMessagesToBottom(true);
  card.scrollIntoView({ block: 'nearest' });

  const timerEl = card.querySelector('[data-role="timer"]');
  const t0 = Date.now();
  const total = Number(detail.timeout_s) || 0;
  // 短超时才倒计时。正常提问会等到用户回答，不显示「即将按默认继续」。
  const timer = (total > 0 && total <= 300) ? setInterval(() => {
    const left = Math.max(0, total - Math.round((Date.now() - t0) / 1000));
    if (timerEl) timerEl.textContent = left ? `（${left}s）` : '';
    if (!left) clearInterval(timer);
  }, 1000) : null;
  if (timerEl && !timer) timerEl.textContent = '';

  const chosen = new Set();
  let answered = false;
  async function submit(answer, selected) {
    if (answered) return;
    clearInterval(timer);
    try {
      await api.answerQuestion(sid, rid, answer, selected);
    } catch (err) {
      // 发送失败（网络/401/轮次已结束）→ 明确提示，允许重试，不要假装已答复
      const done = card.querySelector('.ask-done') || document.createElement('div');
      done.className = 'ask-done ask-fail';
      done.textContent = '⚠️ 答复没送达，请重试（agent 仍在等你回答）';
      if (!done.parentNode) card.appendChild(done);
      setTimeout(() => { if (done.parentNode) done.remove(); }, 4000);
      return;
    }
    answered = true;
    card.classList.add('answered');
    card.querySelectorAll('button, input').forEach(b => { b.disabled = true; });
    const done = document.createElement('div');
    done.className = 'ask-done';
    done.textContent = '✅ 已回复' + (answer ? `：${answer}` : (selected.length ? `：${selected.join(' / ')}` : ''));
    card.appendChild(done);
  }
  card.querySelectorAll('.ask-opt').forEach(btn => {
    btn.addEventListener('click', () => {
      const val = btn.dataset.opt || '';
      if (multi) {
        if (chosen.has(val)) { chosen.delete(val); btn.classList.remove('on'); }
        else { chosen.add(val); btn.classList.add('on'); }
        const send = card.querySelector('.ask-send');
        if (send) send.textContent = chosen.size ? `回答（${chosen.size}）` : '回答';
        if (!freeOk && chosen.size) return;   // 多选：点「回答」再提交
        return;
      }
      submit(val, [val]);
    });
  });
  const input = card.querySelector('.ask-input');
  const sendBtn = card.querySelector('.ask-send');
  if (sendBtn) sendBtn.addEventListener('click', () => {
    const txt = (input?.value || '').trim();
    if (!txt && !chosen.size) { input?.focus(); return; }
    submit(txt, Array.from(chosen));
  });
  if (input) input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); sendBtn && sendBtn.click(); }
  });
}

function renderToolConfirmBatch(p) {
  const box = document.getElementById('tcBatch');
  const items = (p && p.items) || [];
  const n = items.length;
  const category = (p && p.category) || 'image';
  if (el.toolConfirmTitle) {
    el.toolConfirmTitle.textContent =
      category === 'video' ? (n > 1 ? `是否确认生成 ${n} 个视频？` : '是否确认生成视频？')
        : category === 'image' ? (n > 1 ? `是否确认生成 ${n} 张图片？` : '是否确认生成图片？')
          : (n > 1 ? `是否确认 ${n} 项生成？` : '是否确认生成？');
  }
  if (!box) return;
  if (n <= 1) { box.hidden = true; box.innerHTML = ''; return; }
  box.hidden = false;
  box.innerHTML = items.map((it, i) => {
    const title = it.title || (it.prompt || '').slice(0, 60) || '生成任务';
    const refs = (it.reference_images || []).length;
    const sub = [it.model || '', refs ? `参考图 ${refs} 张` : ''].filter(Boolean).join(' · ');
    return `<div class="tc-batch-item">
      <span class="tc-batch-idx">${i + 1}</span>
      <span class="tc-batch-main">
        <span class="tc-batch-title">${escapeHtml(title)}</span>
        <span class="tc-batch-sub">${escapeHtml(sub || '—')}</span>
      </span>
    </div>`;
  }).join('');
}

function showToolConfirm(detail) {
  if (!el.toolConfirmCard || !detail) return;
  const rid = detail.request_id || '';
  const category = detail.category || 'image';
  const pending = state.pendingToolConfirm;
  // 同会话 + 同类工具 + 卡片尚未处理 → 合并成一张卡（多张图一次确认）
  if (pending && pending.sid === state.currentSid
      && (pending.category || 'image') === category && rid) {
    if ((pending.request_ids || []).includes(rid)) return;   // 回放重复
    pending.request_ids.push(rid);
    pending.items.push(detail);
    renderToolConfirmBatch(pending);
    return;
  }
  state.pendingToolConfirm = {
    ...(detail || {}), sid: state.currentSid, category,
    request_ids: rid ? [rid] : [], items: [detail],
  };
  el.tcModel.textContent = detail.model || '(服务端默认)';
  const visionModel = detail.vision_model || '';
  if (el.tcVision) el.tcVision.textContent = visionModel || '—';
  if (el.tcVisionChip) el.tcVisionChip.hidden = !visionModel;
  el.tcTask.textContent = detail.title || '—';
  el.tcRefs.innerHTML = '';
  for (const url of (detail.reference_images || []).slice(0, 3)) {
    const img = document.createElement('img');
    img.src = url; img.alt = 'reference';
    el.tcRefs.appendChild(img);
  }
  const parts = [];
  if (detail.prompt) parts.push(escapeHtml(detail.prompt.slice(0, 500)));
  const args = detail.args || {};
  if (Array.isArray(args.selling_points) && args.selling_points.length) {
    parts.push('卖点：' + args.selling_points.map(p => escapeHtml(String(p))).join(' · '));
  }
  if (args.market) parts.push('市场：' + escapeHtml(String(args.market)));
  const localN = Number(args.input_image_local_count) || 0;
  const urlN = Number(args.input_image_url_count) || 0;
  if (localN || urlN) parts.push(`参考图：本地 ${localN} 张 · URL ${urlN} 张`);
  el.tcPrompt.innerHTML = parts.join('<br>');
  el.tcFeedback.value = '';
  renderToolConfirmBatch(state.pendingToolConfirm);
  el.toolConfirmCard.hidden = false;
}

function hideToolConfirm() {
  if (!el.toolConfirmCard) return;
  el.toolConfirmCard.hidden = true;
  const box = document.getElementById('tcBatch');
  if (box) { box.hidden = true; box.innerHTML = ''; }
  state.pendingToolConfirm = null;
}

async function respondToolConfirm(approved) {
  const pending = state.pendingToolConfirm;
  if (!pending || !state.currentSid) return;
  const ids = (pending.request_ids && pending.request_ids.length)
    ? pending.request_ids.slice()
    : [pending.request_id].filter(Boolean);
  const feedback = approved ? '' : (el.tcFeedback?.value || '').trim();
  const btn = approved ? el.btnToolConfirmOk : el.btnToolConfirmCancel;
  if (btn) btn.disabled = true;
  try {
    await Promise.all(ids.map(rid =>
      api.respondToolConfirm(state.currentSid, rid, approved, feedback)));
    hideToolConfirm();
  } catch (err) {
    alert('确认失败：' + err.message);
  } finally {
    if (btn) btn.disabled = false;
  }
}

if (el.btnToolConfirmOk) el.btnToolConfirmOk.addEventListener('click', () => respondToolConfirm(true));
if (el.btnToolConfirmCancel) el.btnToolConfirmCancel.addEventListener('click', () => respondToolConfirm(false));

// ====== 事件绑定 ======
if (el.btnNewSession) el.btnNewSession.addEventListener('click', () => {
  if (document.body.classList.contains('share-readonly')) { exitShareMode().then(() => openNewSessionModal({})); return; }
  openNewSessionModal({});
});
el.btnModalCancel.addEventListener('click', closeNewSessionModal);
el.btnModalConfirm.addEventListener('click', confirmNewSession);
el.modal.addEventListener('click', (e) => { if (e.target === el.modal) closeNewSessionModal(); });

// 顶部 image/video picker 改 → PATCH 当前 session
async function _patchCurrentSession(patch) {
  if (!state.currentSid) return;
  try {
    await api.patchSession(state.currentSid, patch);
    const s = state.sessions.find(x => x.session_id === state.currentSid);
    if (s) {
      if ('image_model' in patch) s.preferred_image_model = patch.image_model || '';
      if ('video_model' in patch) s.preferred_video_model = patch.video_model || '';
      if ('llm_model' in patch)   s.preferred_llm_model   = patch.llm_model   || '';
      if ('auto_mode' in patch)   s.auto_mode = !!patch.auto_mode;
      updateSessionHeader(s); renderSessionList();
    }
  } catch (err) { console.warn('patch session failed', err); }
}

// 模式下拉（主页创作页输入框下方左侧）：自动=免确认卡+循环放宽 / 主动询问=弹确认卡。
// 全局偏好（localStorage，新建会话沿用）；改动时若当前有会话，同步 PATCH 让进行中的对话也生效。
if (el.autoModeSelect) el.autoModeSelect.addEventListener('change', () => {
  const on = el.autoModeSelect.value === 'auto';
  try { localStorage.setItem('wbt:autoMode', on ? '1' : '0'); } catch (e) {}
  if (state.currentSid) _patchCurrentSession({ auto_mode: on });
});
function autoModePref() {
  // 默认「自动模式」（免确认卡）；用户显式切到主动询问后存 '0'，保持其选择
  try {
    const v = localStorage.getItem('wbt:autoMode');
    return v === null ? true : v === '1';
  } catch (e) { return true; }
}
if (el.imagePicker) el.imagePicker.addEventListener('change', () => _patchCurrentSession({ image_model: el.imagePicker.value }));
if (el.videoPicker) el.videoPicker.addEventListener('change', () => _patchCurrentSession({ video_model: el.videoPicker.value }));
if (el.llmPicker)   el.llmPicker.addEventListener('change', () => _patchCurrentSession({ llm_model: el.llmPicker.value }));
const chatExecModeEl = document.getElementById('chatExecMode');
if (chatExecModeEl) chatExecModeEl.addEventListener('change', () => {
  _patchCurrentSession({ auto_mode: chatExecModeEl.value === 'auto' });
});

// chat form 提交（contenteditable 版本）
async function stopCurrentTurn() {
  const busy = !!currentTurn() || state.serverRunning.has(state.currentSid);
  if (!state.currentSid || !busy) return;
  if (el.statusShimmer) el.statusShimmer.textContent = '正在中断当前任务 ……';
  try {
    const r = await api.cancelTurn(state.currentSid);
    if (!r.cancelled) console.info('turn already finished');
  } catch (err) {
    console.warn('cancel turn failed', err);
  }
}

// requesting 状态下，发送按钮（方块）点击 = 中断
if (el.sendBtn) el.sendBtn.addEventListener('click', (e) => {
  if (el.sendBtn.dataset.requesting === '1') {
    e.preventDefault();
    stopCurrentTurn();
  }
});

// ── turn 数据包 → 界面（发起方与「重新挂载」共用同一套处理）──
// ────────── 批次进度兜底轮询 ──────────
// 进度事件只在模型调用 derive.py job 时才产生；一次 job 最长阻塞几十秒到
// 240 秒，而 3 套九图要 6–8 分钟，中间必然有空档。空档期间（以及服务重启后）
// 前端收不到任何 skill_stage，进度条就停在最后一个百分比不动。
// 这里按秒轮询批次的真实状态，与事件流完全解耦：无论模型在不在轮询、
// 服务有没有重启，进度都是真的。
const PROGRESS_POLL_MS = 3000;

function stopProgressPoll() {
  if (state.progressPoll) {
    clearInterval(state.progressPoll);
    state.progressPoll = null;
  }
  state.progressPollBatch = '';
}

/** 从工具参数里认出创意衍生运行号（crYYYYMMDD-xxxxxxxx）。 */
function batchIdFromToolArgs(args) {
  try {
    const s = JSON.stringify(args || {});
    const m = s.match(/cr\d{8}-[0-9a-f]{8}/);
    return m ? m[0] : '';
  } catch (_) { return ''; }
}

/** 用运行快照覆盖任务行（复用 pushTaskStage 的渲染，不重复实现）。 */
function syncTaskStageFromSnapshot(p, turnSid) {
  if (!p || !el.taskListItems) return;
  if (state.currentSid !== turnSid) return;
  const stageNumMap = { init: 1, parse: 2, retrieve: 3, plan: 4, template: 5, render: 6 };
  const stageNum = stageNumMap[String(p.stage || '')] || 6;
  const total = Number(p.total || 0);
  const done = Number(p.done || 0);
  const finished = !!p.finished;
  const title = p.stage_label || (finished ? `生成完成 ${done}/${total}` : `生成中 ${done}/${total}`);
  pushTaskStage({
    detail: {
      skill: 'ad-creative-derive',
      stage: stageNum,
      total: 6,
      title,
      status: finished ? 'done' : 'start',
      percent: Number(p.percent || 0),
      detail: [
        total > 0 ? `完成 ${done}/${total}` : '',
        p.failed ? `失败 ${p.failed}` : '',
        p.output_mode === 'ad_deliverable' ? '广告投放模式' : (p.output_mode === 'template_library' ? '爆款模板模式' : ''),
      ].filter(Boolean).join(' · '),
    },
  });
}

/**
 * 启动创意衍生进度轮询。幂等：同一 run_id 重复调用只保留一个定时器。
 * 只在「正在看这个会话」时写入 UI，避免污染别的会话。
 */
function startProgressPoll(batchId, turnSid) {
  if (!batchId) return;
  if (state.progressPoll && state.progressPollBatch === batchId) return;
  stopProgressPoll();
  state.progressPollBatch = batchId;
  const tick = async () => {
    try {
      const r = await fetch(`/api/creative/runs/${encodeURIComponent(batchId)}/progress`,
                            { cache: 'no-store' });
      if (!r.ok) return;                       // 运行目录还没落盘：下一轮再试
      const p = await r.json();
      syncTaskStageFromSnapshot(p, turnSid);
      // 已结束：停掉轮询，交给收尾逻辑
      if (p.finished) stopProgressPoll();
    } catch (_) { /* 网络抖动忽略，下一轮重试 */ }
  };
  state.progressPoll = setInterval(tick, PROGRESS_POLL_MS);
  tick();                                    // 先立刻拉一次，不等 3 秒
}

function makeTurnPacketHandler(turnSid, bubble) {
  return (pkt) => {
    switch (pkt.type) {
      case 'start': break;
      case 'event': {
        const ev = pkt.event || {};
        bubble.appendEvent(ev);
        // 认出批次号就开始兜底轮询：生成期间即使没有 skill_stage 也能刷新进度
        if (ev.type === 'tool_use' && ev.detail?.args) {
          const bid = batchIdFromToolArgs(ev.detail.args);
          if (bid) startProgressPoll(bid, turnSid);
        }
        // 中间阶段输出（带全文的 assistant_text）→ 独立聊天气泡即时上屏
        if (ev.type === 'assistant_text' && ev.detail?.text) bubble.addStageText(ev.detail.text);
        if (ev.type === 'canvas_artifact' && ev.detail?.artifact
            && state.currentSid === turnSid) {
          autoShowArtifact(ev.detail.artifact);
        }
        if (ev.type === 'skill_stage') pushTaskStage(ev);
        // 确认卡/提问卡只在「正在看的会话」弹；否则排队，切回去再补渲染
        if (ev.type === 'tool_confirm_request') {
          if (state.currentSid === turnSid) showToolConfirm(ev.detail);
          else queueCard(turnSid, { type: 'confirm', detail: ev.detail });
        }
        if (ev.type === 'tool_confirm_result' && state.currentSid === turnSid) hideToolConfirm();
        if (ev.type === 'user_question') {
          if (state.currentSid === turnSid) showUserQuestion(ev.detail, bubble);
          else queueCard(turnSid, { type: 'question', detail: ev.detail });
        }
        if (state.currentSid === turnSid) updateGenerationStatus(ev);
        break;
      }
      case 'heartbeat':
        bubble.updateHeartbeat(pkt.elapsed_ms);
        if (state.currentSid === turnSid) updateStatusElapsed(pkt.elapsed_ms);
        break;
      case 'done':
        if (pkt.assistant) bubble.finalize(pkt.assistant);
        else bubble.finalize({ idx: state.lastIdx, text: '', artifacts: [] });
        if (state.currentSid === turnSid && pkt.assistant) {
          state.lastIdx = pkt.assistant.idx;
          hideToolConfirm();
        }
        refreshSessionList();
        // 本轮回合结束：停掉批次进度兜底轮询
        stopProgressPoll();
        break;
      case 'error':
        bubble.markError(pkt.message);
        if (state.currentSid === turnSid) hideToolConfirm();
        stopProgressPoll();
        break;
    }
  };
}

// 重新挂载到「正在执行的 turn」：刷新页面 / 从别的会话点回来时，
// 仍能看到阶段输出与进度，而不是只显示一句「正在后台执行」。
async function attachRunningTurn(sid) {
  if (turnOf(sid)) return;                 // 本页已有这条流
  const bubble = createLiveAssistantBubble(sid);
  const ac = new AbortController();
  state.runningTurns.set(sid, { bubble, startedAt: Date.now(), attached: true, ac });
  syncTurnUi();
  try {
    await api.attachStream(sid, makeTurnPacketHandler(sid, bubble), ac.signal);
  } catch (err) {
    if (!ac.signal.aborted) console.warn('attach stream failed', err);
  } finally {
    const t = state.runningTurns.get(sid);
    state.runningTurns.delete(sid);
    if (t && t.aborted) return;            // 主动切走：不重放
    if (state.currentSid === sid) {
      syncTurnUi();
      try { await switchSession(sid, { force: true }); } catch (_) {}
      flushChatQueue(sid);   // 后台 turn 结束后继续发送排队消息
    }
  }
}

// 切走会话时关掉它的挂载流（回来再重新挂）
function detachOtherStreams(keepSid) {
  for (const [sid, t] of Array.from(state.runningTurns.entries())) {
    if (sid === keepSid || !t.attached || !t.ac) continue;
    t.aborted = true;
    try { t.ac.abort(); } catch (e) {}
    state.runningTurns.delete(sid);
  }
}

// 该会话有待答问题（刷新/晚打开）→ 把问题卡补出来
async function restorePendingQuestion(sid) {
  try {
    const data = await api.pending(sid);
    if (data && data.question && state.currentSid === sid) {
      showUserQuestion(data.question, null);
    }
  } catch (e) { /* 静默 */ }
}

async function startChatTurn(text, opts) {
  opts = opts || {};
  const turnSid = opts.turnSid || state.currentSid;
  if (!text || !turnSid || state.currentSid !== turnSid) return;
  const pickedModel = opts.pickedModel != null
    ? opts.pickedModel
    : ((el.llmPicker ? el.llmPicker.value : '') ||
       (el.llmPickerFooter ? el.llmPickerFooter.value : ''));
  state.turnStartTs = Date.now() / 1000;
  state.lastUserTs = state.turnStartTs;
  state.stickToBottom = true;
  if (window.CBNewSessionMode) window.CBNewSessionMode(false);
  renderMessage({ idx: state.lastIdx + 1, role: 'user', text, created_at: state.turnStartTs });
  scrollMessagesToBottom(true);
  state.lastIdx += 1;
  showGenerationStatusBar(); resetTaskList();
  const bubble = createLiveAssistantBubble(turnSid);
  state.runningTurns.set(turnSid, { bubble, startedAt: Date.now() });
  syncTurnUi();
  try {
    await sendMessageStream(turnSid, text, pickedModel, makeTurnPacketHandler(turnSid, bubble));
  } catch (err) {
    bubble.markError(err.message);
    if (state.currentSid === turnSid) hideToolConfirm();
  } finally {
    state.runningTurns.delete(turnSid);
    syncTurnUi();
    if (state.currentSid === turnSid) el.input?.focus();
    setTimeout(() => flushChatQueue(turnSid), 0);
  }
}

el.form.addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!state.currentSid) return;
  // 本会话有未确认的媒体生成卡时先处理它（别的会话的卡不影响这里）
  if (state.pendingToolConfirm && state.pendingToolConfirm.sid === state.currentSid) return;

  const text = resolveMentions(
    state.pendingSendText || withAttachments(getInputText(), 'chat'),
    mentionCandidates('chat'));
  state.pendingSendText = null;
  if (!text) return;
  const pickedModel = (el.llmPicker ? el.llmPicker.value : '') ||
                      (el.llmPickerFooter ? el.llmPickerFooter.value : '');
  const turnSid = state.currentSid;
  const busy = !!currentTurn() || state.serverRunning.has(turnSid);

  // A：运行中发送进入队列，等当前轮结束后自动发送
  if (busy) {
    enqueueChatMessage(text, turnSid, pickedModel);
    setInputText('');
    state.attachments.chat = [];
    renderAttachments('chat');
    updateSendButtonState();
    return;
  }

  // 正常发送：先清空输入框，再由 startChatTurn 负责渲染与执行
  setInputText('');
  state.attachments.chat = [];
  renderAttachments('chat');
  await startChatTurn(text, { pickedModel, turnSid });
});

bindChatQueueUi();

// contenteditable 的 Enter 处理 + 实时 state 更新
if (el.input) {
  el.input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault(); el.form.dispatchEvent(new Event('submit'));
    }
  });
  el.input.addEventListener('input', updateSendButtonState);
  el.input.addEventListener('paste', (e) => {
    // 粘贴只保留纯文本
    e.preventDefault();
    const t = (e.clipboardData || window.clipboardData).getData('text/plain');
    document.execCommand('insertText', false, t);
  });
}
const chatQueueHintBtn = document.getElementById('chatQueueHint');
if (chatQueueHintBtn) chatQueueHintBtn.addEventListener('click', () => {
  el.form.dispatchEvent(new Event('submit'));
});

// ────────── 任务清单（skill_stage 事件 → list）──────────
function resetTaskList() {
  if (!el.taskListItems) return;
  stopProgressPoll();       // 新一轮开始：停掉上一批次的进度轮询
  el.taskListItems.innerHTML = '';
  el.taskListCard.hidden = true;
  el.taskListCard.classList.remove('expanded');
}
function pushTaskStage(evt) {
  if (!el.taskListItems) return;
  const d = evt.detail || {};
  // 行的身份由「stage + 标题形态」决定，不能只看 stage：
  // 运行脚本 / 开始执行 / 生成中 N/M 都是 stage=1，共用一个 key 会互相覆盖，
  // 用户刚看到的进度条会被下一轮的「运行 derive.py」冲掉。
  const titleKey = String(d.title || evt.label || '')
    .replace(/\d+\s*\/\s*\d+/g, 'N/M')
    .replace(/\d+s\b/g, 'N s');
  const key = `${d.skill || 'task'}:${d.stage ?? '?'}:${titleKey}`;
  let li = [...el.taskListItems.querySelectorAll('li')]
    .find(x => x.dataset.key === key);
  if (!li) {
    li = document.createElement('li');
    li.dataset.key = key;
    li.innerHTML = `<span class="task-row-ico">●</span>`
                 + `<span class="task-row-text"></span>`
                 + `<span class="task-row-pct"></span>`
                 + `<span class="task-row-detail"></span>`
                 + `<span class="task-row-bar" hidden><i></i></span>`;
    el.taskListItems.appendChild(li);
  }
  const status = d.status || 'running';
  li.dataset.status = ({ start: 'running', done: 'done', fail: 'fail', skip: 'skip' })[status] || 'running';
  li.querySelector('.task-row-ico').textContent =
    ({ running: '◉', done: '✓', fail: '✗', skip: '○' })[li.dataset.status] || '●';
  li.querySelector('.task-row-text').textContent =
    `[${d.stage || '?'}/${d.total || '?'}] ${d.title || evt.label || ''}`;
  // 明细行：把 detail 原文（完成 N · 已用 xx s · 当前条目生图中）显示出来。
  // 只改标题的话，同一条目生成几分钟期间界面完全静默，看起来像卡死。
  const detailEl = li.querySelector('.task-row-detail');
  if (detailEl) {
    const detail = String(d.detail || '').trim();
    detailEl.textContent = detail;
    detailEl.hidden = !detail;
  }
  // 进度条：只有拿到 percent 才显示（生图/长任务），短任务不显示空条。
  // percent=0 时给一条「脉冲」占位——生成刚开始还没产出，宽度是 0%，
  // 若直接显示会是空条（看起来像坏了）；用 indeterminate 动画表示「在跑」。
  const bar = li.querySelector('.task-row-bar');
  const pctEl = li.querySelector('.task-row-pct');
  if (bar) {
    const pct = Number(d.percent);
    if (Number.isFinite(pct) && pct >= 0) {
      bar.hidden = false;
      const fill = bar.querySelector('i');
      if (pct > 0) {
        bar.classList.remove('indeterminate');
        if (fill) fill.style.width = `${Math.max(0, Math.min(100, pct))}%`;
      } else {
        // 0%：脉冲条，宽度自动来回跑；有真实进度后切回定宽
        bar.classList.add('indeterminate');
        if (fill) fill.style.width = '100%';
      }
      li.dataset.percent = String(Math.round(pct));
      if (pctEl) {
        pctEl.textContent = pct > 0 ? `${Math.round(pct)}%` : '';
        pctEl.hidden = !(pct > 0);
      }
    } else {
      bar.hidden = true;
      if (pctEl) { pctEl.textContent = ''; pctEl.hidden = true; }
    }
  }
  el.taskListCard.hidden = false;
  if (!el.taskListCard.classList.contains('expanded')) {
    el.taskListCard.classList.add('expanded');
  }
  // 收尾：同一阶段出现「完成」行时，把还挂着的「生成中」行移除，
  // 并把「开始执行」这类前置步骤标成完成。
  // 否则它们会一直转着，看起来还有活没干完。
  if (li.dataset.status !== 'running') {
    const stagePrefix = `${d.skill || 'task'}:${d.stage ?? '?'}:`;
    [...el.taskListItems.querySelectorAll('li')].forEach(x => {
      if (x === li) return;
      if (!x.dataset.key.startsWith(stagePrefix)) return;
      if (x.dataset.status !== 'running') return;
      const t = x.querySelector('.task-row-text')?.textContent || '';
      if (t.includes('生成中')) {
        x.remove();
      } else if (t.includes('开始执行')) {
        x.dataset.status = 'done';
        const ico = x.querySelector('.task-row-ico');
        if (ico) ico.textContent = '✓';
        const bar = x.querySelector('.task-row-bar');
        if (bar) bar.hidden = true;
      }
    });
  }
}
if (el.taskListHead) {
  el.taskListHead.addEventListener('click', () => el.taskListCard.classList.toggle('expanded'));
}

// ────────── 顶部生成状态条 ──────────
function showGenerationStatusBar() {
  if (!el.generationStatusBar) return;
  el.generationStatusBar.hidden = false;
  if (el.statusShimmer) el.statusShimmer.textContent = '正在思考 ……';
  if (el.statusElapsed) el.statusElapsed.textContent = '';
}
function hideGenerationStatusBar() {
  if (el.generationStatusBar) el.generationStatusBar.hidden = true;
}
function updateGenerationStatus(evt) {
  if (!el.statusShimmer) return;
  const map = {
    init: 'Agent 启动中 ……',
    thinking: '调模型推理中 ……',
    tool_use: `调工具 ${evt.detail?.tool || ''} ……`,
    tool_result: '工具返回，继续推理 ……',
    subagent_start: `委派 subagent ${evt.detail?.subagent_type || ''} ……`,
    subagent_end: 'subagent 返回 ……',
    skill_stage: evt.detail?.stage !== undefined
      ? `[${evt.detail.stage}/${evt.detail.total ?? '?'}] ${evt.detail.title || ''}`
      : null,
    assistant_text: '生成最终回复 ……',
    tool_confirm_request: '等待确认生成 ……',
    user_question: '等待你回答问题 ……',
    tool_confirm_result: '已确认，继续生成 ……',
    interrupted: '已中断',
    result: '完成',
  };
  const t = (evt.type === 'result' && evt.detail?.cancelled)
    ? '已中断' : map[evt.type];
  if (t) el.statusShimmer.textContent = t;
}
function updateStatusElapsed(elapsedMs) {
  if (el.statusElapsed) el.statusElapsed.textContent = `${(elapsedMs / 1000).toFixed(1)}s`;
}

// ────────── 浮卡宽度拖拽 ──────────
try {
  const savedW = parseInt(localStorage.getItem('wbt:chatWidth') || '', 10);
  if (savedW >= 360 && savedW <= 560) document.documentElement.style.setProperty('--chat-w', savedW + 'px');
} catch (_) {}
if (el.chatFloaterResize) {
  const root = document.documentElement;
  el.chatFloaterResize.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    const startX = e.clientX;
    const startW = parseInt(getComputedStyle(root).getPropertyValue('--chat-w') || '538', 10);
    const onMove = (ev) => {
      const w = Math.min(560, Math.max(360, startW + ev.clientX - startX));
      root.style.setProperty('--chat-w', w + 'px');
    };
    const onUp = () => {
      document.removeEventListener('pointermove', onMove);
      document.removeEventListener('pointerup', onUp);
      try { localStorage.setItem('wbt:chatWidth', getComputedStyle(root).getPropertyValue('--chat-w').trim()); } catch (_) {}
    };
    document.addEventListener('pointermove', onMove);
    document.addEventListener('pointerup', onUp);
  });
}

// ────────── 浮卡 header 按钮 ──────────
if (el.btnChatCollapse) el.btnChatCollapse.addEventListener('click', () => {
  el.chatFloater.classList.add('collapsed');
  if (el.chatCollapsedPill) el.chatCollapsedPill.hidden = false;
  if (el.pillTitle && el.sessionTitle) el.pillTitle.textContent = el.sessionTitle.textContent;
});
if (el.btnChatExpand) el.btnChatExpand.addEventListener('click', () => {
  el.chatFloater.classList.remove('collapsed');
  if (el.chatCollapsedPill) el.chatCollapsedPill.hidden = true;
});
if (el.btnChatNew) el.btnChatNew.addEventListener('click', () => {
  if (document.body.classList.contains('share-readonly')) { exitShareMode().then(() => openNewSessionModal({})); return; }
  openNewSessionModal({});
});
if (el.btnChatHistory) el.btnChatHistory.addEventListener('click', () => switchView('home'));

// 分享本会话：生成只读链接并复制
if (el.btnChatShare) el.btnChatShare.addEventListener('click', async () => {
  if (!state.currentSid) { showToast('当前没有会话'); return; }
  const btn = el.btnChatShare;
  btn.disabled = true;
  try {
    const resp = await api.createShare(state.currentSid);
    const url = location.origin + resp.share_url;
    let copied = false;
    try { await navigator.clipboard.writeText(url); copied = true; }
    catch (err) {
      try {
        const ta = document.createElement('textarea');
        ta.value = url; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        copied = document.execCommand('copy'); ta.remove();
      } catch (e2) { copied = false; }
    }
    showToast(copied ? '分享链接已复制：' + url : '分享链接：' + url);
  } catch (err) {
    showToast('生成分享链接失败：' + err.message);
  } finally { btn.disabled = false; }
});

// landing form
el.landingForm.addEventListener('submit', (e) => {
  e.preventDefault();
  const raw = el.landingInput.value.trim();
  const text = resolveMentions(withAttachments(raw, 'landing'), mentionCandidates('landing'));
  if (!text) return;
  const carriedUploads = (state.attachments.landing || []).slice();
  // 发送即清空主输入框（要求：开始创作页发送后输入框不留内容；可立刻输入下一个任务并行执行）
  el.landingInput.value = '';
  el.landingInput.dispatchEvent(new Event('input', { bubbles: true }));
  el.landingInput.blur();
  const prefs = effectiveModelPrefs({
    agent: el.landingLlm?.value || '',
    image: el.landingImage?.value || '',
    video: el.landingVideo?.value || '',
  });
  quickCreateAndSend(text, {
    llm_model: prefs.agent || null,
    image_model: prefs.image || null,
    video_model: prefs.video || null,
    vision_model: prefs.vision || null,
    allowed_skills: state.pendingAllowedSkills || [],
    title: (raw || '附件任务').slice(0, 20),
    uploads: carriedUploads,
  });
  state.pendingAllowedSkills = null;
  renderSkillChip('landing', '');
  state.attachments.landing = [];
  renderAttachments('landing');
});
el.landingInput.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    e.preventDefault(); el.landingForm.dispatchEvent(new Event('submit'));
  }
});

// 类别 chip 点击 → 自动选中对应 skill；不再向输入框填充示例文案。
if (el.categoryChips) {
  el.categoryChips.addEventListener('click', (e) => {
    const a = e.target.closest('.cat-chip');
    if (!a) return;
    const skill = a.dataset.skill || '';
    if (skill) {
      state.pendingAllowedSkills = [skill];
      renderSkillChip('landing', a.dataset.skillLabel || skill);
      el.landingInput.focus();
      return;
    }
    const sample = a.dataset.sample || '';
    if (sample) {
      el.landingInput.value = sample;
      el.landingInput.focus();
    }
  });
}

// chat view 的 hint 快捷链接
document.addEventListener('click', (e) => {
  const a = e.target.closest('.chat-hint a[data-sample]');
  if (!a) return;
  e.preventDefault();
  setInputText(a.dataset.sample); el.input.focus();
});

// 工具 view 的「开工」按钮：建一个带特定 skill 预设的 session 并发消息
if (el.btnTrendGo) el.btnTrendGo.addEventListener('click', () => {
  const t = (el.trendInput.value || '').trim();
  if (!t) { alert('先给个链接或描述'); return; }
  quickCreateAndSend(t, { allowed_skills: ['ad-image-replica'], title: '📈 ' + t.slice(0, 18) });
});
if (el.btnProductGo) el.btnProductGo.addEventListener('click', () => {
  const t = (el.productInput.value || '').trim();
  if (!t) { alert('先描述商品'); return; }
  quickCreateAndSend(t, { allowed_skills: ['ad-image-replica'], title: '📦 ' + t.slice(0, 18) });
});

// Image Studio：单图 / 九图生成
const singleImageInput = document.getElementById('singleImageInput');
const btnSingleImageGo = document.getElementById('btnSingleImageGo');
if (btnSingleImageGo) btnSingleImageGo.addEventListener('click', () => {
  const t = (singleImageInput?.value || '').trim();
  if (!t) { alert('先描述要生成的图片'); return; }
  quickCreateAndSend(t, { allowed_skills: ['ad-image-replica'], title: '🖼 ' + t.slice(0, 18) });
});
const nineImageInput = document.getElementById('nineImageInput');
const btnNineImageGo = document.getElementById('btnNineImageGo');
if (btnNineImageGo) btnNineImageGo.addEventListener('click', () => {
  const t = (nineImageInput?.value || '').trim();
  if (!t) { alert('先描述商品与套图风格'); return; }
  quickCreateAndSend(`为以下商品生成九宫格电商套图：${t}`, { allowed_skills: ['ad-ecommerce-set'], title: '▦ ' + t.slice(0, 18) });
});

// ====== 游戏试玩 / 创意转互动 表单页（左右布局表单卡）======
const FORM_SLOT_HOSTS = {
  playableVideo: 'playableVideoSlots',
  playableUi: 'playableUiSlots',
  interactiveAsset: 'interactiveAssetSlots',
  imgSingleRef: 'imgSingleRefSlots',
  imgSingleProduct: 'imgSingleProductSlots',
  imgGridRef: 'imgGridRefSlots',
  imgGridProduct: 'imgGridProductSlots',
  deriveHtml: 'deriveHtmlSlots',
  c2iRefs: 'c2iRefsSlots',
  studioSkillRefs: 'studioSkillImageSlots',
  personaProduct: 'personaProductSlots',
};
const FORM_UPLOAD_META = {
  playableVideo: { label: '拖拽或点击上传玩法视频', help: '支持 MP4 / MOV / WebM，单个 ≤ 100MB', kind: 'video' },
  playableUi: { label: '拖拽或点击上传 UI 参考图', help: '支持 JPG / PNG / WebP，单张 ≤ 10MB', kind: 'image' },
  interactiveAsset: { label: '拖拽或点击上传创意视频 / 图片', help: '支持 MP4 / MOV / JPG / PNG，单个 ≤ 100MB', kind: 'video' },
  imgSingleRef: { label: '拖拽或点击上传参考广告图', help: '支持 JPG / PNG / WebP，单张 ≤ 10MB', kind: 'image' },
  imgSingleProduct: { label: '拖拽或点击上传商品图', help: '支持 JPG / PNG / WebP，1–5 张，单张 ≤ 10MB', kind: 'image' },
  imgGridRef: { label: '拖拽或点击上传参考九宫格', help: '1 张 3×3 合图，JPG / PNG，≤ 10MB', kind: 'image' },
  imgGridProduct: { label: '拖拽或点击上传商品图', help: '支持 JPG / PNG / WebP，1–5 张，单张 ≤ 10MB', kind: 'image' },
  personaProduct: { label: '拖拽或点击上传商品照', help: '支持 JPG / PNG / WebP，建议 1–5 张，单张 ≤ 10MB', kind: 'image' },
  deriveHtml: { label: '拖拽或点击上传试玩 HTML', help: '支持 .html 单文件，≤ 5MB；也可在下方填写链接', kind: 'file' },
  c2iRefs: { label: '拖拽或点击上传参考图', help: '支持 JPG / PNG / WebP，单张 ≤ 10MB', kind: 'image' },
  studioSkillRefs: { label: '拖拽或点击上传参考图', help: '支持 JPG / PNG / WebP，单张 ≤ 10MB', kind: 'image' },
};
const formUploadState = {
  playableVideo: [], playableUi: [], interactiveAsset: [],
  imgSingleRef: [], imgSingleProduct: [], imgGridRef: [], imgGridProduct: [],
  deriveHtml: [], c2iRefs: [], studioSkillRefs: [], personaProduct: [],
};

function formSlotThumb(it) {
  const ct = (it.content_type || '').toLowerCase();
  if (it.status === 'ok' && ct.startsWith('image/') && it.url) {
    return `<img src="${escapeAttr(it.url)}" alt="">`;
  }
  if (it.status === 'ok' && ct.startsWith('video/') && it.url) {
    return `<video src="${escapeAttr(it.url)}#t=0.1" muted playsinline preload="metadata"></video>`;
  }
  if (ct.startsWith('video/')) return '<span class="upload-zone-glyph">▶</span>';
  if (ct.startsWith('image/')) return '<span class="upload-zone-glyph">▧</span>';
  return '<span class="upload-zone-glyph">▤</span>';
}

function renderFormSlotGroup(key) {
  const host = document.getElementById(FORM_SLOT_HOSTS[key]);
  if (!host) return;
  const meta = FORM_UPLOAD_META[key] || { label: '拖拽或点击上传文件', help: '支持常见图片 / 视频格式', kind: 'image' };
  const items = formUploadState[key] || [];
  host.dataset.uploadKey = key;
  host.dataset.uploadKind = meta.kind;
  host.classList.toggle('has-files', items.length > 0);
  host.classList.toggle('is-err', items.some(it => it.status === 'err'));

  const icon = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>`;
  const uploadIcon = `<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M9 12V3M5.5 6.5 9 3l3.5 3.5"/><path d="M3 12.5v2A1.5 1.5 0 0 0 4.5 16h9a1.5 1.5 0 0 0 1.5-1.5v-2"/></svg>`;

  if (!items.length) {
    host.innerHTML = `<div class="upload-empty">
      <span class="upload-empty-icon">${icon}</span>
      <span class="upload-empty-copy">
        <b>${escapeHtml(meta.label)}</b>
        <span>${escapeHtml(meta.help)}</span>
      </span>
      <button type="button" class="upload-pick" data-upload-pick="${key}">${uploadIcon}<span>选择文件</span></button>
    </div>`;
    return;
  }

  const tiles = items.map((it, i) => {
    const err = it.status === 'err';
    const uploading = it.status === 'uploading';
    return `<div class="upload-tile${err ? ' is-err' : ''}${uploading ? ' is-uploading' : ''}" title="${escapeAttr(it.name)}">
      <span class="upload-tile-thumb">${formSlotThumb(it)}</span>
      ${uploading ? '<span class="upload-tile-overlay">上传中…</span>' : ''}
      ${err ? '<span class="upload-tile-overlay is-err">上传失败，请重试</span>' : ''}
      <button type="button" class="upload-remove" data-slot-key="${key}" data-slot-idx="${i}" title="移除">×</button>
    </div>`;
  }).join('');
  host.innerHTML = `<div class="upload-files">${tiles}<button type="button" class="upload-tile upload-tile-add" data-upload-pick="${key}" aria-label="继续添加">＋</button></div>`;
}

function updateFormSubmitState() {
  const pending = (key) => (formUploadState[key] || []).some(it => it.status === 'uploading');
  const p = document.getElementById('btnPlayableSubmit');
  if (p) p.disabled = pending('playableVideo') || pending('playableUi');
  const i = document.getElementById('btnInteractiveSubmit');
  if (i) i.disabled = pending('interactiveAsset');
  const c2i = document.getElementById('btnC2iSubmit');
  if (c2i) c2i.disabled = pending('c2iRefs');
}

function renderAllFormSlots() {
  Object.keys(FORM_SLOT_HOSTS).forEach(renderFormSlotGroup);
  updateFormSubmitState();
  try { if (window.CBTemplateSync) window.CBTemplateSync(); } catch (_) { /* enhancer not ready */ }
}

function pickFormFiles(key) {
  const accept = key === 'playableVideo' ? 'video/*'
    : key === 'playableUi' ? 'image/*'
      : key === 'interactiveAsset' ? 'video/*,image/*'
        : key === 'deriveHtml' ? '.html,text/html'
          : key === 'c2iRefs' ? 'image/*'
            : 'image/*';   // 单图 / 九图表单只收图片
  const inp = document.createElement('input');
  inp.type = 'file';
  inp.accept = accept;
  inp.multiple = true;
  inp.addEventListener('change', () => {
    handleFormFiles(key, Array.from(inp.files || []));
    inp.remove();
  });
  inp.click();
}

async function handleFormFiles(key, files) {
  for (const f of files) {
    const entry = { name: f.name, url: '', size: f.size, status: 'uploading',
                    content_type: f.type || '' };
    formUploadState[key].push(entry);
    renderAllFormSlots();
    try {
      const d = await uploadFileToCos(f, 'form');
      entry.url = d.url;
      entry.size = d.size || entry.size;
      entry.status = 'ok';
      entry.content_type = d.content_type || entry.content_type;
    } catch (e) {
      entry.status = 'err';
      entry.err = e.message || String(e);
    }
    renderAllFormSlots();
  }
}

const btnPlayableAddVideo = document.getElementById('btnPlayableAddVideo');
const btnPlayableAddUi = document.getElementById('btnPlayableAddUi');
const btnInteractiveAddAsset = document.getElementById('btnInteractiveAddAsset');
if (btnPlayableAddVideo) btnPlayableAddVideo.addEventListener('click', () => pickFormFiles('playableVideo'));
if (btnPlayableAddUi) btnPlayableAddUi.addEventListener('click', () => pickFormFiles('playableUi'));
if (btnInteractiveAddAsset) btnInteractiveAddAsset.addEventListener('click', () => pickFormFiles('interactiveAsset'));
const btnImgSingleAddRef = document.getElementById('btnImgSingleAddRef');
const btnImgSingleAddProduct = document.getElementById('btnImgSingleAddProduct');
const btnImgGridAddRef = document.getElementById('btnImgGridAddRef');
const btnImgGridAddProduct = document.getElementById('btnImgGridAddProduct');
if (btnImgSingleAddRef) btnImgSingleAddRef.addEventListener('click', () => pickFormFiles('imgSingleRef'));
if (btnImgSingleAddProduct) btnImgSingleAddProduct.addEventListener('click', () => pickFormFiles('imgSingleProduct'));
if (btnImgGridAddRef) btnImgGridAddRef.addEventListener('click', () => pickFormFiles('imgGridRef'));
if (btnImgGridAddProduct) btnImgGridAddProduct.addEventListener('click', () => pickFormFiles('imgGridProduct'));
const btnStudioSkillAddImage = document.getElementById('btnStudioSkillAddImage');
if (btnStudioSkillAddImage) btnStudioSkillAddImage.addEventListener('click', () => pickFormFiles('studioSkillRefs'));
const btnPersonaAddProduct = document.getElementById('btnPersonaAddProduct');
if (btnPersonaAddProduct) btnPersonaAddProduct.addEventListener('click', () => pickFormFiles('personaProduct'));
const btnDeriveAddHtml = document.getElementById('btnDeriveAddHtml');
if (btnDeriveAddHtml) btnDeriveAddHtml.addEventListener('click', () => pickFormFiles('deriveHtml'));
const btnC2iAddRef = document.getElementById('btnC2iAddRef');
if (btnC2iAddRef) btnC2iAddRef.addEventListener('click', () => pickFormFiles('c2iRefs'));

// 上传区：点击整块 / “选择文件” / 末尾“＋”都打开文件选择
document.addEventListener('click', (e) => {
  const zone = e.target.closest('.upload-slots[data-upload-key]');
  if (!zone || e.target.closest('.upload-remove')) return;
  pickFormFiles(zone.dataset.uploadKey);
});
// 上传区拖拽
document.addEventListener('dragover', (e) => {
  const zone = e.target.closest && e.target.closest('.upload-slots[data-upload-key]');
  if (!zone) return;
  e.preventDefault();
  e.stopPropagation();
  zone.classList.add('dragover');
}, true);
document.addEventListener('dragleave', (e) => {
  const zone = e.target.closest && e.target.closest('.upload-slots[data-upload-key]');
  if (!zone) return;
  if (!e.relatedTarget || !zone.contains(e.relatedTarget)) zone.classList.remove('dragover');
}, true);
document.addEventListener('drop', (e) => {
  const zone = e.target.closest && e.target.closest('.upload-slots[data-upload-key]');
  if (!zone) return;
  e.preventDefault();
  e.stopPropagation();
  zone.classList.remove('dragover');
  const files = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
  if (files.length) handleFormFiles(zone.dataset.uploadKey, files);
}, true);

document.addEventListener('click', (e) => {
  const rm = e.target.closest('.upload-remove[data-slot-key]');
  if (!rm) return;
  const key = rm.dataset.slotKey;
  const idx = Number(rm.dataset.slotIdx);
  if (formUploadState[key] && Number.isInteger(idx)) {
    formUploadState[key].splice(idx, 1);
    renderAllFormSlots();
  }
});

function bindFormCounter(inputId, countId) {
  const t = document.getElementById(inputId);
  const o = document.getElementById(countId);
  if (!t || !o) return;
  const upd = () => { o.textContent = `${t.value.length} / 5000`; };
  t.addEventListener('input', upd);
  upd();
}
bindFormCounter('playableNotes', 'playableNotesCount');
bindFormCounter('interactiveNotes', 'interactiveNotesCount');
bindFormCounter('imgSingleNotes', 'imgSingleNotesCount');
bindFormCounter('imgGridNotes', 'imgGridNotesCount');
bindFormCounter('deriveNotes', 'deriveNotesCount');
bindFormCounter('c2iNotes', 'c2iNotesCount');
bindFormCounter('personaFormNotes', 'personaFormNotesCount');

function formFileList(items) {
  return items.map(it => `${it.name}（${it.url}）`).join('、');
}

function resetPlayableForm() {
  formUploadState.playableVideo = [];
  formUploadState.playableUi = [];
  const n = document.getElementById('playableNotes');
  const c = document.getElementById('playableCta');
  const o = document.getElementById('playableNotesCount');
  if (n) n.value = '';
  if (c) c.value = '';
  if (o) o.textContent = '0 / 5000';
  renderAllFormSlots();
}

function resetInteractiveForm() {
  formUploadState.interactiveAsset = [];
  const n = document.getElementById('interactiveNotes');
  const c = document.getElementById('interactiveCta');
  const o = document.getElementById('interactiveNotesCount');
  if (n) n.value = '';
  if (c) c.value = '';
  if (o) o.textContent = '0 / 5000';
  renderAllFormSlots();
}

const playableFormEl = document.getElementById('playableForm');
if (playableFormEl) playableFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const vids = formUploadState.playableVideo.filter(it => it.status === 'ok');
  const uis = formUploadState.playableUi.filter(it => it.status === 'ok');
  if (formUploadState.playableVideo.concat(formUploadState.playableUi).some(it => it.status === 'uploading')) {
    alert('文件还在上传，请稍候再提交');
    return;
  }
  const notes = (document.getElementById('playableNotes')?.value || '').trim();
  const cta = (document.getElementById('playableCta')?.value || '').trim();
  if (!vids.length && !uis.length && !notes) {
    alert('请至少上传 1 个视频 / UI 参考图，或填写玩法补充');
    return;
  }
  const lines = [];
  if (vids.length) lines.push(`参考游戏玩法视频： 【视频：${formFileList(vids)}】`);
  if (uis.length) lines.push(`参考游戏UI： 【图片：${formFileList(uis)}】`);
  if (notes) lines.push(`玩法补充： 【文本： ${notes}】`);
  if (cta) lines.push(`游戏转化CTA链接： 【文本： ${cta}】`);
  const placements = window.taskMultiValues ? window.taskMultiValues('playableForm', 'playablePlacements') : [];
  if (placements.length) lines.push(`投放适配：${placements.join('、')}`);
  lines.push('生成一个类似该游戏玩法试玩广告单文件HTML');
  const prompt = lines.join('\n');
  quickCreateAndSend(prompt, {
    allowed_skills: ['playable-ad-forge'],
    title: '🎮 ' + (notes || vids[0]?.name || uis[0]?.name || '游戏试玩').slice(0, 16),
  });
  resetPlayableForm();
});

const interactiveFormEl = document.getElementById('interactiveForm');
if (interactiveFormEl) interactiveFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const assets = formUploadState.interactiveAsset.filter(it => it.status === 'ok');
  if (formUploadState.interactiveAsset.some(it => it.status === 'uploading')) {
    alert('文件还在上传，请稍候再提交');
    return;
  }
  if (!assets.length) { alert('请先上传至少 1 个创意视频或图片'); return; }
  const notes = (document.getElementById('interactiveNotes')?.value || '').trim();
  const cta = (document.getElementById('interactiveCta')?.value || '').trim();
  const lines = [`参考创意转互动视频： 【视频/图片：${formFileList(assets)}】`];
  if (notes) lines.push(`参考创意补充信息： 【文本： ${notes}】`);
  if (cta) lines.push(`创意转互动CTA链接： 【文本： ${cta}】`);
  const platform = window.taskSegmentValue ? window.taskSegmentValue('interactiveForm', 'interactivePlatform') : '';
  if (platform && platform !== '自动') lines.push(`投放平台：${platform}`);
  lines.push('生成一个类似该游戏创意转互动广告单文件HTML');
  const prompt = lines.join('\n');
  quickCreateAndSend(prompt, {
    allowed_skills: ['interactive-creative-ad'],
    title: '✨ ' + (notes || assets[0].name || '创意转互动').slice(0, 16),
  });
  resetInteractiveForm();
});


// ====== Image Studio：单图 / 九图 表单页 ======
function resetImageForm(kind) {
  const refKey = kind === 'single' ? 'imgSingleRef' : 'imgGridRef';
  const prodKey = kind === 'single' ? 'imgSingleProduct' : 'imgGridProduct';
  formUploadState[refKey] = [];
  formUploadState[prodKey] = [];
  const n = document.getElementById(kind === 'single' ? 'imgSingleNotes' : 'imgGridNotes');
  const o = document.getElementById(kind === 'single' ? 'imgSingleNotesCount' : 'imgGridNotesCount');
  if (n) n.value = '';
  if (o) o.textContent = '0 / 5000';
  renderAllFormSlots();
}

const imageSingleFormEl = document.getElementById('imageSingleForm');
if (imageSingleFormEl) imageSingleFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const refs = formUploadState.imgSingleRef.filter(it => it.status === 'ok');
  const prods = formUploadState.imgSingleProduct.filter(it => it.status === 'ok');
  if (formUploadState.imgSingleRef.concat(formUploadState.imgSingleProduct)
        .some(it => it.status === 'uploading')) {
    alert('文件还在上传，请稍候再提交'); return;
  }
  if (!refs.length) { alert('请先上传至少 1 张参考广告图'); return; }
  if (!prods.length) { alert('请先上传至少 1 张商品图'); return; }
  const notes = (document.getElementById('imgSingleNotes')?.value || '').trim();
  const lines = [
    `参考广告图： 【图片：${formFileList(refs)}】`,
    `商品图： 【图片：${formFileList(prods)}】`,
  ];
  if (notes) lines.push(`主体描述： 【文本： ${notes}】`);
  const direction = window.taskSegmentValue ? window.taskSegmentValue('imageSingleForm', 'imgSingleDirection') : '';
  if (direction && direction !== '自动') lines.push(`画面方向：${direction}`);
  lines.push('按参考广告图的版式与结构，用商品图替换商品，生成一张同风格的广告图。');
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: ['ad-image-replica'],
    title: '🖼 ' + (notes || prods[0].name || '单图复刻').slice(0, 16),
  });
  resetImageForm('single');
});

const imageGridFormEl = document.getElementById('imageGridForm');
if (imageGridFormEl) imageGridFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const refs = formUploadState.imgGridRef.filter(it => it.status === 'ok');
  const prods = formUploadState.imgGridProduct.filter(it => it.status === 'ok');
  if (formUploadState.imgGridRef.concat(formUploadState.imgGridProduct)
        .some(it => it.status === 'uploading')) {
    alert('文件还在上传，请稍候再提交'); return;
  }
  if (!refs.length) { alert('请先上传参考九宫格（1 张 3×3 合图）'); return; }
  if (!prods.length) { alert('请先上传至少 1 张商品图'); return; }
  const notes = (document.getElementById('imgGridNotes')?.value || '').trim();
  const lines = [
    `参考九宫格： 【图片：${formFileList(refs)}】`,
    `商品图： 【图片：${formFileList(prods)}】`,
  ];
  if (notes) lines.push(`主体描述： 【文本： ${notes}】`);
  const ratio = window.taskSegmentValue ? window.taskSegmentValue('imageGridForm', 'imgGridRatio') : '';
  if (ratio && ratio !== '自动') lines.push(`目标比例：${ratio}`);
  lines.push('按参考九宫格的版式与结构，用商品图生成九张投放单图（G1–G9），并用九图展示工具放到画布。');
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: ['nine-grid-ad-replica'],
    title: '▦ ' + (notes || prods[0].name || '九图复刻').slice(0, 16),
  });
  resetImageForm('grid');
});

// ====== 图片制作：动态技能卡片 + 通用表单 ======
const STUDIO_SKILL_META = {
  'ad-ecommerce-set': {
    badge: '电商套图 / A+', requiresImage: false,
    desc: '白底主图 / 场景图 / 卖点图、亚马逊 A+ 风格或商品单/多/九图（九图支持 3×3 画布）',
    placeholder: '描述商品、真实卖点与想要的图型（详情组图 / 亚马逊 A+ / 单图 / 多图 / 九图）',
  },
  'ad-multi-ratio': {
    badge: '多比例', requiresImage: true, mode: 'ratios',
    desc: '一张参考图，按 14 种目标比例独立生成适配版本',
    placeholder: '描述参考图与目标比例（可多选）',
  },
  'persona-nine': {
    badge: '人群个性化', requiresImage: false,
    desc: '同一商品按 1–5 个人群各出一套九图，画面和文案都针对该人群',
    placeholder: '补充商品卖点或本次重点；人群留空则由 Agent 自动推荐',
  },
};
const STUDIO_RATIOS = ['1:1', '1:2', '2:1', '1:3', '3:1', '2:3', '3:2',
  '3:4', '4:3', '4:5', '5:4', '9:16', '16:9', '21:9'];

function studioSkillList() {
  const all = (state.skillsData?.skills || []).filter(s => s.studio === 'image');
  const preferred = Object.keys(STUDIO_SKILL_META);
  const picked = all.filter(s => STUDIO_SKILL_META[s.name]);
  picked.sort((a, b) => preferred.indexOf(a.name) - preferred.indexOf(b.name));
  return picked;
}

function renderStudioImageSkills() {
  const host = document.getElementById('studioImageSkillGrid');
  if (!host) return;
  const skills = studioSkillList();
  host.innerHTML = skills.map(s => {
    const meta = STUDIO_SKILL_META[s.name] || {};
    const cover = SKILL_COVERS[s.name];
    const coverHtml = cover
      ? `<img src="${escapeAttr(cover)}" alt="${escapeAttr(s.name)}">`
      : `<div class="studio-skill-initial">${escapeHtml((s.name || '?')[0].toUpperCase())}</div>`;
    return `<article class="studio-skill-card" data-studio-skill="${escapeAttr(s.name)}">
      <div class="studio-skill-cover">${coverHtml}<span class="studio-skill-badge">${escapeHtml(meta.badge || '图片')}</span></div>
      <div class="studio-skill-body">
        <div class="studio-skill-name">${escapeHtml(s.name)}</div>
        <div class="studio-skill-desc">${escapeHtml(meta.desc || s.description || '')}</div>
        <div class="studio-skill-foot"><span>使用 ${Number(s.usage || 0)} 次</span><span class="feat-arrow">→</span></div>
      </div>
    </article>`;
  }).join('');
}

function renderStudioRatioChips() {
  const host = document.getElementById('studioSkillRatios');
  if (!host || host.dataset.ready) return;
  host.dataset.ready = '1';
  host.innerHTML = STUDIO_RATIOS.map(r =>
    `<button type="button" class="ratio-chip" data-ratio="${escapeAttr(r)}">${escapeHtml(r)}</button>`
  ).join('');
}

function resetPersonaNineForm() {
  ['personaFormProduct', 'personaFormList', 'personaFormNotes'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.value = '';
  });
  const c = document.getElementById('personaFormNotesCount');
  if (c) c.textContent = '0 / 5000';
  formUploadState.personaProduct = [];
  renderAllFormSlots();
}

function openStudioSkillForm(name) {
  if (name === 'persona-nine') {
    state.studioSkill = name;
    resetPersonaNineForm();
    switchView('persona-nine-form');
    return;
  }
  const skill = (state.skillsData?.skills || []).find(s => s.name === name);
  const meta = STUDIO_SKILL_META[name] || {};
  state.studioSkill = name;
  const title = document.getElementById('studioSkillTitle');
  const desc = document.getElementById('studioSkillDesc');
  const eyebrow = document.getElementById('studioSkillEyebrow');
  const notes = document.getElementById('studioSkillNotes');
  const count = document.getElementById('studioSkillNotesCount');
  const mediaImg = document.getElementById('studioSkillMediaImage');
  const mediaBadge = document.getElementById('studioSkillMediaBadge');
  if (title) title.textContent = meta.badge || meta.title || name;
  const crumb = document.getElementById('studioSkillCrumb');
  if (crumb) crumb.textContent = meta.badge || meta.title || name;
  if (desc) desc.textContent = meta.desc || skill?.description || '按技能协议完成图片制作。';
  if (eyebrow) eyebrow.textContent = (meta.badge || 'IMAGE STUDIO').toUpperCase();
  // 详情页左图复用图片制作卡片封面
  const cover = SKILL_COVERS[name];
  if (mediaImg && cover) {
    mediaImg.src = cover;
    mediaImg.alt = name;
  }
  if (mediaBadge) mediaBadge.textContent = meta.badge || 'IMAGE STUDIO';
  if (notes) notes.value = '';
  if (count) count.textContent = '0 / 5000';
  formUploadState.studioSkillRefs = [];
  const modeRow = document.getElementById('studioSkillModeRow');
  const ratioRow = document.getElementById('studioSkillRatioRow');
  if (modeRow) modeRow.hidden = meta.mode !== 'fission';
  if (ratioRow) ratioRow.hidden = meta.mode !== 'ratios';
  if (meta.mode === 'ratios') renderStudioRatioChips();
  document.querySelectorAll('#studioSkillRatios .ratio-chip').forEach(b => b.classList.remove('active'));
  renderAllFormSlots();
  switchView('image-skill-form');
}

const studioImageSkillGrid = document.getElementById('studioImageSkillGrid');
if (studioImageSkillGrid) studioImageSkillGrid.addEventListener('click', (e) => {
  const card = e.target.closest('[data-studio-skill]');
  if (!card) return;
  openStudioSkillForm(card.dataset.studioSkill);
});

const studioSkillRatios = document.getElementById('studioSkillRatios');
if (studioSkillRatios) studioSkillRatios.addEventListener('click', (e) => {
  const chip = e.target.closest('.ratio-chip');
  if (!chip) return;
  chip.classList.toggle('active');
});

const studioSkillNotes = document.getElementById('studioSkillNotes');
const studioSkillNotesCount = document.getElementById('studioSkillNotesCount');
if (studioSkillNotes && studioSkillNotesCount) {
  studioSkillNotes.addEventListener('input', () => {
    studioSkillNotesCount.textContent = `${studioSkillNotes.value.length} / 5000`;
  });
}

const studioSkillFormEl = document.getElementById('studioSkillForm');
if (studioSkillFormEl) studioSkillFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const name = state.studioSkill;
  const meta = STUDIO_SKILL_META[name] || {};
  if (!name) { alert('未选择图片制作技能'); return; }
  const refs = (formUploadState.studioSkillRefs || []).filter(it => it.status === 'ok');
  if ((formUploadState.studioSkillRefs || []).some(it => it.status === 'uploading')) {
    alert('参考图还在上传，请稍候再提交'); return;
  }
  if (meta.requiresImage && !refs.length) {
    alert('该技能需要至少 1 张参考图'); return;
  }
  if (meta.mode === 'ratios' && refs.length !== 1) {
    alert('多比例适配需要且仅需要 1 张参考图'); return;
  }
  const ratios = Array.from(document.querySelectorAll('#studioSkillRatios .ratio-chip.active'))
    .map(b => b.dataset.ratio);
  if (meta.mode === 'ratios' && !ratios.length) {
    alert('请至少选择一个目标比例'); return;
  }
  const notes = (document.getElementById('studioSkillNotes')?.value || '').trim();
  const lines = [`图片制作技能：${name}`];
  if (refs.length) lines.push(`参考图： 【图片：${formFileList(refs)}】`);
  if (meta.mode === 'fission') {
    lines.push(`裂变模式：${document.getElementById('studioSkillMode')?.value || 'selling_points'}`);
  }
  if (ratios.length) lines.push(`目标比例：${ratios.join(', ')}`);
  if (notes) lines.push(`需求：${notes}`);
  lines.push(`请按 ${name} 技能协议完成制作；缺资料时先提问，不要编造。`);
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: [name],
    title: '🖼 ' + (notes || name).slice(0, 18),
  });
  formUploadState.studioSkillRefs = [];
  if (studioSkillNotes) studioSkillNotes.value = '';
  if (studioSkillNotesCount) studioSkillNotesCount.textContent = '0 / 5000';
});

const personaNineFormEl = document.getElementById('personaNineForm');
if (personaNineFormEl) personaNineFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  if ((formUploadState.personaProduct || []).some(it => it.status === 'uploading')) {
    alert('商品照还在上传，请稍候再提交'); return;
  }
  const product = (document.getElementById('personaFormProduct')?.value || '').trim();
  const photos = (formUploadState.personaProduct || []).filter(it => it.status === 'ok');
  const personas = (document.getElementById('personaFormList')?.value || '')
    .split('\n').map(x => x.trim()).filter(Boolean).slice(0, 5);
  const notes = (document.getElementById('personaFormNotes')?.value || '').trim();
  const lines = ['图片制作技能：persona-nine'];
  lines.push(product
    ? `商品信息：${product}`
    : '商品信息：未填写，请先向用户确认商品名和真实卖点');
  if (photos.length) lines.push(`商品照： 【图片：${formFileList(photos)}】`);
  lines.push(personas.length
    ? `目标人群（${personas.length} 个）：\n${personas.map(p => `- ${p}`).join('\n')}`
    : '目标人群：未指定，请自动推荐（最多 5 个）');
  if (notes) lines.push(`需求：${notes}`);
  lines.push('请按 persona-nine 技能协议完成制作；缺资料时先提问，不要编造。');
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: ['persona-nine'],
    title: '🎯 人群九图 · ' + (product || notes || personas[0] || 'persona-nine').slice(0, 18),
  });
  resetPersonaNineForm();
});

// ====== 创作资产：跨会话/跨用户画廊 ======
function assetKindText(kind) {
  return ({ image: '图片', nine_grid: '九图', playable: '试玩', video: '视频' })[kind] || '资产';
}

function assetDateText(ts) {
  if (!ts) return '';
  const d = new Date(Number(ts) * 1000);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleDateString('zh-CN', { month: '2-digit', day: '2-digit' });
}

async function loadAssets(reset) {
  const box = state.assets;
  if (box.loading) return;
  if (reset) { box.offset = 0; box.loaded = false; }
  box.loading = true;
  const seq = ++box.seq;
  try {
    const data = await api.listAssets({
      kind: box.kind, q: box.q, source: box.source, user_name: box.user,
      limit: box.limit, offset: box.offset,
      include_hidden: box.showHidden ? 1 : '',
    });
    if (seq !== box.seq) return;   // 竞态：只接受最后一次请求
    const items = data.assets || [];
    box.items = reset ? items : box.items.concat(items);
    box.total = Number(data.total || 0);
    box.canManage = !!data.can_manage;
    const hiddenWrap = document.getElementById('assetShowHiddenWrap');
    if (hiddenWrap) hiddenWrap.hidden = !box.canManage;
    box.offset = box.items.length;
    box.loaded = true;
    renderAssets();
    renderAssetUsers(data.users || []);
    const countEl = document.getElementById('assetsCount');
    if (countEl) countEl.textContent = `共 ${box.total} 个资产`;
    const more = document.getElementById('assetLoadMore');
    if (more) more.hidden = box.items.length >= box.total;
  } catch (err) {
    console.error('loadAssets', err);
    if (seq === box.seq) {
      box.items = reset ? [] : box.items;
      renderAssets();
    }
  } finally {
    if (seq === box.seq) box.loading = false;
  }
}

function renderAssetUsers(users) {
  const sel = document.getElementById('assetUserFilter');
  if (!sel) return;
  const current = sel.value;
  const opts = ['<option value="">全部用户</option>'];
  users.forEach(u => {
    opts.push(`<option value="${escapeAttr(u.user_name)}">${escapeHtml(u.user_name)} (${Number(u.count || 0)})</option>`);
  });
  sel.innerHTML = opts.join('');
  sel.value = current;
}

function _setPlayableSound(frame, on) {
  if (!frame) return;
  try {
    // 1) 普通 <audio>/<video>
    const doc = frame.contentDocument;
    if (doc) {
      doc.querySelectorAll('audio,video').forEach(el => {
        try {
          el.muted = !on;
          if (on) el.play().catch(() => {});
        } catch (_) {}
      });
    }
  } catch (_) {}
  try {
    // 2) Cocos / 常见引擎的全局音量（playable 多为 Cocos 构建）
    const w = frame.contentWindow;
    const ae = w && w.cc && (w.cc.audioEngine || (w.cc.sys && w.cc.sys.audioEngine));
    if (ae) {
      const vol = on ? 1 : 0;
      if (typeof ae.setMusicVolume === 'function') ae.setMusicVolume(vol);
      if (typeof ae.setEffectsVolume === 'function') ae.setEffectsVolume(vol);
      if (on) {
        if (typeof ae.resumeMusic === 'function') ae.resumeMusic();
        if (typeof ae.resumeAllEffects === 'function') ae.resumeAllEffects();
        if (typeof ae.resumeAll === 'function') ae.resumeAll();
      }
    }
  } catch (_) {}
  try {
    frame.setAttribute('allow', on ? 'autoplay' : "autoplay 'none'");
    frame.dataset.soundOn = on ? '1' : '0';
  } catch (_) {}
}

function _enablePlayableSound(frame) {
  if (!frame) return;
  try {
    const src = frame.getAttribute('src') || '';
    frame.setAttribute('allow', 'autoplay');
    frame.dataset.soundOn = '1';
    // 重新加载，让 autoplay 权限在文档创建时生效（沙箱不允许访问子文档）。
    if (src) frame.setAttribute('src', src);
  } catch (_) {}
}

function _wirePlayableCard(card) {
  const frame = card.querySelector('iframe');
  if (!frame) return;
  frame.addEventListener('load', () => {
    // 首次加载强制静音；用户已开启声音时不重置
    if (frame.dataset.soundOn !== '1') _setPlayableSound(frame, false);
  });
  card.addEventListener('mouseleave', () => {
    if (frame.dataset.soundOn === '1') {
      _setPlayableSound(frame, false);
      try {
        const src = frame.getAttribute('src') || '';
        if (src) frame.setAttribute('src', src);
      } catch (_) {}
    }
  });
}

function renderAssets() {
  const grid = document.getElementById('assetGrid');
  const empty = document.getElementById('assetEmpty');
  if (!grid) return;
  const items = state.assets.items || [];
  const hasFilter = !!(state.assets.q || state.assets.kind !== 'all'
                       || state.assets.source || state.assets.user);
  if (empty) {
    empty.hidden = items.length > 0;
    if (items.length === 0) {
      const noAssets = state.assets.total === 0 && !hasFilter;
      const text = document.getElementById('assetEmptyText');
      const start = document.getElementById('assetEmptyStart');
      if (text) {
        text.textContent = noAssets
          ? '您还没有创作过资产，快去'
          : '没有匹配的资产';
      }
      if (start) start.hidden = !noAssets;
    }
  }
  grid.innerHTML = items.map(a => {
    const kind = a.kind;
    let cover = '';
    if (kind === 'playable') {
      cover = `<div class="asset-html-preview">
        <iframe loading="lazy" tabindex="-1" scrolling="no" title="${escapeAttr(a.title || '试玩预览')}"
                allow="autoplay 'none'"
                sandbox="allow-scripts allow-forms allow-popups"
                src="${escapeAttr(a.url)}"></iframe>
        <span class="asset-play-badge">▶ 试玩</span>
        <button type="button" class="asset-sound-btn" data-asset-sound="${escapeAttr(a.id)}">🔊 开启声音</button>
      </div>`;
    } else if (kind === 'video') {
      cover = `<video muted playsinline preload="metadata" src="${escapeAttr(a.url)}#t=0.1"></video>`;
    } else if (kind === 'nine_grid') {
      const cells = (a.meta?.cells || []).slice(0, 9);
      const src = a.thumb_url || a.url || '';
      cover = cells.length
        ? `<div class="asset-cover-nine">${Array.from({ length: 9 }).map((_, i) => {
            const c = cells[i] || {};
            return c.url
              ? `<img loading="lazy" src="${escapeAttr(c.url)}" alt="G${i + 1}" onerror="this.style.opacity=0">`
              : '<span class="asset-nine-cover-empty"></span>';
          }).join('')}</div>`
        : (src ? `<img loading="lazy" src="${escapeAttr(src)}" alt="${escapeAttr(a.title || '')}">`
               : '<div class="asset-playable-cover"></div>');
    } else {
      const src = a.thumb_url || a.url || '';
      cover = src
        ? `<img loading="lazy" src="${escapeAttr(src)}" alt="${escapeAttr(a.title || '')}" onerror="this.style.display='none'">`
        : `<div class="asset-playable-cover"></div>`;
    }
    const badges = [];
    badges.push(`<span class="asset-badge">${escapeHtml(assetKindText(kind))}</span>`);
    if (kind === 'nine_grid') badges.push('<span class="asset-badge">3×3</span>');
    const childCount = (a.meta?.images || []).length;
    if (childCount > 1 && kind !== 'nine_grid') badges.push(`<span class="asset-badge">${childCount} 张</span>`);
    if (a.status === 'hidden') badges.push('<span class="asset-badge asset-badge-hidden">已隐藏</span>');
    const admin = state.assets.canManage
      ? `<div class="asset-admin-actions">
           <button type="button" data-asset-hide="${escapeAttr(a.id)}"
                   data-to-status="${a.status === 'hidden' ? 'visible' : 'hidden'}">${a.status === 'hidden' ? '恢复' : '隐藏'}</button>
           <button type="button" data-asset-del="${escapeAttr(a.id)}">删除</button>
         </div>` : '';
    return `<article class="asset-card" data-asset-id="${escapeAttr(a.id)}" data-kind="${escapeAttr(kind)}">
      <div class="asset-cover">${cover}<div class="asset-badges">${badges.join('')}</div>${admin}</div>
      <div class="asset-body">
        <div class="asset-title" title="${escapeAttr(a.title || '')}">${escapeHtml(a.title || '未命名资产')}</div>
        <div class="asset-meta">
          <span>${escapeHtml(a.user_name || 'unknown')}</span>
          ${a.skill ? `<span>${escapeHtml(a.skill)}</span>` : ''}
        </div>
        <div class="asset-foot">
          <span>${escapeHtml(a.source === 'image_agent_chat' ? '历史导入' : '平台生成')}</span>
          <span>${escapeHtml(assetDateText(a.created_at))}</span>
        </div>
      </div>
    </article>`;
  }).join('');
  grid.querySelectorAll('.asset-card[data-kind="playable"]').forEach(_wirePlayableCard);
}

function openAssetModal(asset) {
  const modal = document.getElementById('assetModal');
  const body = document.getElementById('assetModalBody');
  if (!modal || !body || !asset) return;
  const kind = asset.kind;
  let media = '';
  if (kind === 'playable') {
    media = `<div class="asset-modal-playable">
      <iframe class="asset-frame" allow="autoplay 'none'"
              sandbox="allow-scripts allow-forms allow-popups"
              src="${escapeAttr(asset.url)}" title="${escapeAttr(asset.title || '试玩')}"></iframe>
      <button type="button" class="asset-modal-sound" id="assetModalSound">🔇 已静音 · 点击开启声音</button>
    </div>`;
  } else if (kind === 'video') {
    media = `<video class="asset-modal-video" controls autoplay playsinline src="${escapeAttr(asset.url)}"></video>`;
  } else if (kind === 'nine_grid') {
    const cells = (asset.meta?.cells || []).slice(0, 9);
    media = `<div class="asset-nine-modal">
      <div class="asset-nine-grid">${Array.from({ length: 9 }).map((_, i) => {
        const c = cells[i] || {};
        const name = `G${i + 1}.png`;
        return `<div class="asset-nine-cell">
          ${c.url ? `<a href="${escapeAttr(c.url)}" target="_blank" rel="noopener" title="打开 G${i + 1}"><img src="${escapeAttr(c.url)}" alt="G${i + 1}"></a>` : '<div class="asset-nine-empty"></div>'}
          <span class="asset-nine-label">G${i + 1}</span>
          ${c.url ? `<button type="button" class="asset-nine-dl" data-nine-url="${escapeAttr(c.url)}" data-nine-name="${escapeAttr(name)}" title="下载 G${i + 1}">↓</button>` : ''}
        </div>`;
      }).join('')}</div>
      <div class="asset-nine-actions">
        <span>共 ${cells.filter(c => c && c.url).length}/9 张</span>
        <button type="button" class="btn-ghost" id="assetNineDownloadAll">下载全部</button>
      </div>
    </div>`;
  } else {
    const images = (asset.meta?.images || []).filter(x => x && x.url);
    const main = asset.url || asset.thumb_url;
    media = `${main ? `<img class="asset-modal-img" src="${escapeAttr(main)}" alt="">` : ''}
      ${images.length > 1 ? `<div class="asset-thumb-strip">${images.map(x =>
        `<a href="${escapeAttr(x.url)}" target="_blank" rel="noopener"><img src="${escapeAttr(x.url)}" alt=""></a>`).join('')}</div>` : ''}`;
  }
  body.innerHTML = `<div class="asset-modal-media">${media}</div>
    <div class="asset-modal-meta">
      <h3>${escapeHtml(asset.title || '未命名资产')}</h3>
      <p>${escapeHtml(asset.user_name || 'unknown')} · ${escapeHtml(assetKindText(kind))}
         ${asset.source === 'image_agent_chat' ? ' · 历史导入' : ''}</p>
      ${asset.cos_url ? `<div class="asset-cos-row">
        <span class="asset-cos-label">COS 地址</span>
        <a class="asset-cos-link" href="${escapeAttr(asset.cos_url)}" target="_blank" rel="noopener"
           title="${escapeAttr(asset.cos_url)}">${escapeHtml(asset.cos_url)}</a>
        <button type="button" class="asset-cos-copy" data-copy-cos="${escapeAttr(asset.cos_url)}">复制</button>
      </div>` : ''}
      <a class="btn-ghost" href="${escapeAttr(asset.cos_url || asset.url)}" target="_blank" rel="noopener">在新窗口打开 ↗</a>
    </div>`;
  modal.hidden = false;
  const copyCosBtn = body.querySelector('[data-copy-cos]');
  if (copyCosBtn) copyCosBtn.addEventListener('click', async () => {
    const text = copyCosBtn.dataset.copyCos || '';
    try { await navigator.clipboard.writeText(text); copyCosBtn.textContent = '✓ 已复制'; }
    catch (_) {
      try {
        const ta = document.createElement('textarea');
        ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select(); document.execCommand('copy'); ta.remove();
        copyCosBtn.textContent = '✓ 已复制';
      } catch (_) { copyCosBtn.textContent = '复制失败'; }
    }
    setTimeout(() => { copyCosBtn.textContent = '复制'; }, 1200);
  });
  if (kind === 'nine_grid') {
    body.querySelectorAll('[data-nine-url]').forEach(btn => {
      btn.addEventListener('click', (e) => {
        e.preventDefault(); e.stopPropagation();
        downloadArtifact(btn.dataset.nineUrl, { title: btn.dataset.nineName, path: btn.dataset.nineName });
      });
    });
    const all = body.querySelector('#assetNineDownloadAll');
    if (all) all.addEventListener('click', async () => {
      all.disabled = true;
      const cells = (asset.meta?.cells || []).slice(0, 9);
      for (let i = 0; i < cells.length; i += 1) {
        if (!cells[i] || !cells[i].url) continue;
        downloadArtifact(cells[i].url, { title: `G${i + 1}.png`, path: `G${i + 1}.png` });
        await new Promise(r => setTimeout(r, 350));
      }
      all.disabled = false;
    });
  }
  if (kind === 'playable') {
    const frame = body.querySelector('iframe');
    const soundBtn = body.querySelector('#assetModalSound');
    if (frame) {
      frame.addEventListener('load', () => {
        if (frame.dataset.soundOn !== '1') _setPlayableSound(frame, false);
      });
      _setPlayableSound(frame, false);
    }
    if (soundBtn) soundBtn.addEventListener('click', () => {
      _enablePlayableSound(frame);
      soundBtn.textContent = '🔊 声音已开启';
    });
  }
}

function closeAssetModal() {
  const modal = document.getElementById('assetModal');
  const body = document.getElementById('assetModalBody');
  if (modal) modal.hidden = true;
  if (body) body.innerHTML = '';
}

const assetGridEl = document.getElementById('assetGrid');
if (assetGridEl) assetGridEl.addEventListener('click', async (e) => {
  const soundBtn = e.target.closest('[data-asset-sound]');
  if (soundBtn) {
    e.stopPropagation();
    const card = soundBtn.closest('[data-asset-id]');
    const frame = card?.querySelector('iframe');
    _enablePlayableSound(frame);
    soundBtn.textContent = '🔊 声音已开启';
    return;
  }
  const hideBtn = e.target.closest('[data-asset-hide]');
  const delBtn = e.target.closest('[data-asset-del]');
  if (hideBtn || delBtn) {
    e.stopPropagation();
    const id = (hideBtn || delBtn).dataset.assetHide || (hideBtn || delBtn).dataset.assetDel;
    try {
      if (hideBtn) await api.patchAsset(id, { status: hideBtn.dataset.toStatus || 'hidden' });
      else {
        if (!confirm('确定删除该资产？删除后不会在画廊展示。')) return;
        await api.deleteAsset(id);
      }
      await loadAssets(true);
    } catch (err) { alert(err.message || String(err)); }
    return;
  }
  const card = e.target.closest('[data-asset-id]');
  if (!card) return;
  const asset = state.assets.items.find(a => a.id === card.dataset.assetId);
  if (asset) openAssetModal(asset);
});

const assetFilters = document.getElementById('assetFilters');
if (assetFilters) assetFilters.addEventListener('click', (e) => {
  const btn = e.target.closest('[data-asset-kind]');
  if (!btn) return;
  assetFilters.querySelectorAll('.asset-filter').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  state.assets.kind = btn.dataset.assetKind;
  loadAssets(true);
});

let assetSearchTimer = null;
const assetSearch = document.getElementById('assetSearch');
if (assetSearch) assetSearch.addEventListener('input', () => {
  clearTimeout(assetSearchTimer);
  assetSearchTimer = setTimeout(() => {
    state.assets.q = assetSearch.value.trim();
    loadAssets(true);
  }, 180);
});
const assetSourceFilter = document.getElementById('assetSourceFilter');
if (assetSourceFilter) assetSourceFilter.addEventListener('change', () => {
  state.assets.source = assetSourceFilter.value;
  loadAssets(true);
});
const assetUserFilter = document.getElementById('assetUserFilter');
if (assetUserFilter) assetUserFilter.addEventListener('change', () => {
  state.assets.user = assetUserFilter.value;
  loadAssets(true);
});
const assetShowHidden = document.getElementById('assetShowHidden');
if (assetShowHidden) assetShowHidden.addEventListener('change', () => {
  state.assets.showHidden = assetShowHidden.checked;
  loadAssets(true);
});
const assetLoadMore = document.getElementById('assetLoadMore');
if (assetLoadMore) assetLoadMore.addEventListener('click', () => loadAssets(false));
const assetEmptyStart = document.getElementById('assetEmptyStart');
if (assetEmptyStart) assetEmptyStart.addEventListener('click', () => switchView('home'));
const assetModalClose = document.getElementById('assetModalClose');
if (assetModalClose) assetModalClose.addEventListener('click', closeAssetModal);
const assetModal = document.getElementById('assetModal');
if (assetModal) assetModal.addEventListener('click', (e) => {
  if (e.target === assetModal) closeAssetModal();
});

// ====== Playable Studio：试玩衍生 表单页 ======
const playableDeriveFormEl = document.getElementById('playableDeriveForm');
if (playableDeriveFormEl) playableDeriveFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const files = formUploadState.deriveHtml.filter(it => it.status === 'ok');
  if (formUploadState.deriveHtml.some(it => it.status === 'uploading')) {
    alert('HTML 还在上传，请稍候再提交'); return;
  }
  const link = (document.getElementById('deriveHtmlUrl')?.value || '').trim();
  if (!files.length && !link) { alert('请上传 HTML 文件或填写 HTML 链接'); return; }
  const notes = (document.getElementById('deriveNotes')?.value || '').trim();
  const cta = (document.getElementById('deriveCta')?.value || '').trim();
  const htmlItems = files.map(it => `${it.name}（${it.url}）`);
  if (link) htmlItems.push(link);
  const lines = [`参考游戏试玩的html进行衍生： 【html：${htmlItems.join('、')}】`];
  if (notes) lines.push(`参考创意补充信息： 【文本： ${notes}】`);
  if (cta) lines.push(`游戏转化CTA链接： 【文本： ${cta}】`);
  const placements = window.taskMultiValues ? window.taskMultiValues('playableDeriveForm', 'derivePlacements') : [];
  if (placements.length) lines.push(`投放适配：${placements.join('、')}`);
  lines.push('生成一个类似该游戏玩法试玩广告单文件HTML');
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: ['playable-to-playable'],
    title: '🎮 试玩衍生·' + (notes || files[0]?.name || 'HTML').slice(0, 14),
  });
  formUploadState.deriveHtml = [];
  const n = document.getElementById('deriveNotes');
  const c = document.getElementById('deriveCta');
  const u = document.getElementById('deriveHtmlUrl');
  const o = document.getElementById('deriveNotesCount');
  if (n) n.value = '';
  if (c) c.value = '';
  if (u) u.value = '';
  if (o) o.textContent = '0 / 5000';
  renderAllFormSlots();
});

// ====== 游戏资产生成（code2image）表单页 ======
function resetAssetForm() {
  formUploadState.c2iRefs = [];
  const n = document.getElementById('c2iNotes');
  const o = document.getElementById('c2iNotesCount');
  if (n) n.value = '';
  if (o) o.textContent = '0 / 5000';
  renderAllFormSlots();
}
const assetFormEl = document.getElementById('assetForm');
if (assetFormEl) assetFormEl.addEventListener('submit', (e) => {
  e.preventDefault();
  const refs = formUploadState.c2iRefs.filter(it => it.status === 'ok');
  if (formUploadState.c2iRefs.some(it => it.status === 'uploading')) {
    alert('文件还在上传，请稍候再提交'); return;
  }
  const notes = (document.getElementById('c2iNotes')?.value || '').trim();
  if (!notes) { alert('请填写游戏素材说明'); return; }
  const lines = [];
  if (refs.length) lines.push(`参考图： 【图片：${formFileList(refs)}】`);
  lines.push(
    `游戏素材说明： 【文本： ${notes}】`,
    '使用 code2image-art-assets 生成可直接用于 HTML 试玩的美术素材包，包含透明 PNG、manifest、图集与加载代码。',
  );
  quickCreateAndSend(lines.join('\n'), {
    allowed_skills: ['code2image-art-assets'],
    title: '🎨 资产生成·' + (notes || refs[0].name || '素材').slice(0, 16),
  });
  resetAssetForm();
});

// 首页卡片 / Studio 卡片 / 面板入口：data-target → 切 view
document.addEventListener('click', (e) => {
  const target = e.target.closest('[data-target]');
  if (!target) return;
  // 附件卡片内部也有自己的点击逻辑（删除/预览）；不能把它的 target
  // 当成 view 路由，否则点 × 会把所有 .view 隐藏掉，首页直接白屏。
  if (target.closest('.attachment-item, .attachment-strip')) return;
  const view = target.dataset.target;
  if (!view) return;
  e.preventDefault();
  switchView(view);
});

// Skill 市场：AI 搜索输入 + 快捷词
const skillSearchInput = document.getElementById('skillSearch');
let skillSearchTimer = null;
function applySkillSearch(value) {
  state.skillQuery = (value || '').trim();
  if (skillSearchInput && skillSearchInput.value !== value) skillSearchInput.value = value || '';
  renderSkillGrid();
}
if (skillSearchInput) {
  state.skillQuery = state.skillQuery || '';
  skillSearchInput.addEventListener('input', () => {
    clearTimeout(skillSearchTimer);
    skillSearchTimer = setTimeout(() => applySkillSearch(skillSearchInput.value), 180);
  });
  skillSearchInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      clearTimeout(skillSearchTimer);
      applySkillSearch(skillSearchInput.value);
    }
  });
}
const btnSkillSearch = document.getElementById('skillSearchBtn');
if (btnSkillSearch) {
  btnSkillSearch.addEventListener('click', () => applySkillSearch(skillSearchInput?.value || ''));
}
const skillSearchChips = document.getElementById('skillSearchChips');
if (skillSearchChips) {
  skillSearchChips.addEventListener('click', (e) => {
    const chip = e.target.closest('button[data-q]');
    if (!chip) return;
    applySkillSearch(chip.dataset.q);
    skillSearchInput?.focus();
  });
}

// ====== 输入框技能选择：/ 或 \ 触发，关键字过滤 + 序号选择 ======
const skillPickerEl = document.getElementById('skillPicker');
const landingSkillChipEl = document.getElementById('landingSkillChip');
const chatSkillChipEl = document.getElementById('chatSkillChip');
let skillPickerTarget = null;      // 'landing' | 'chat'
let skillPickerItems = [];
let skillPickerActive = 0;
let skillPickerQuery = '';
let skillPickerHasTrigger = false;
let skillPickerTab = 'all';

let _skillsRefreshing = false;
let _skillsRefreshedAt = 0;
/** 后台刷新 skill 清单（后端每次现扫磁盘；前端只在这份缓存里旧）。
 *  maxAgeMs 内不重复拉：浮层随击键高频触发，30s 窗口足够及时又不刷接口。 */
async function refreshSkillsData(maxAgeMs = 30000) {
  if (Date.now() - _skillsRefreshedAt < maxAgeMs) return state.skillsData;
  if (_skillsRefreshing) return state.skillsData;
  _skillsRefreshing = true;
  try {
    const d = await api.skills();
    state.skillsData = d;
    _skillsRefreshedAt = Date.now();
    } catch (e) { /* 保留旧缓存 */ }
  finally { _skillsRefreshing = false; }
  return state.skillsData;
}

function pickerSkills(query) {
  const q = (query || '').trim().toLowerCase();
  const groups = skillPickerTab === 'all' ? null : skillPickerTab;
  return SKILL_ORDER.map((slug, order) => {
    const meta = SKILL_META[slug];
    return { name: slug, order, ...meta, description: meta.desc };
  }).filter(sk => {
    if (groups && sk.group !== groups) return false;
    if (!q) return true;
    const hay = `${sk.name} ${sk.title} ${sk.desc} ${sk.description}`.toLowerCase();
    return hay.includes(q);
  });
}

function pickerTextBeforeCaret(el) {
  const sel = window.getSelection();
  if (!sel || !sel.rangeCount || !el.contains(sel.anchorNode)) return '';
  const range = document.createRange();
  range.selectNodeContents(el);
  range.setEnd(sel.getRangeAt(0).endContainer, sel.getRangeAt(0).endOffset);
  return range.toString();
}

function detectSkillTrigger(inputEl) {
  if (!inputEl) return null;
  let before = '';
  if (inputEl.tagName === 'TEXTAREA' || inputEl.tagName === 'INPUT') {
    before = inputEl.value.slice(0, inputEl.selectionStart || 0);
  } else {
    before = pickerTextBeforeCaret(inputEl);
  }
  // 行首或空白后的 / 或 \，后面跟关键字
  const m = before.match(/(?:^|\s)[/\\]([^\s/\\]*)$/);
  if (!m) return null;
  return { query: m[1] };
}

function positionSkillPicker() {
  if (!skillPickerEl || skillPickerEl.hidden || !skillPickerTarget) return;
  const anchor = skillPickerTarget === 'chat'
    ? document.getElementById('btnSkill')
    : document.getElementById('btnLandingSkill');
  const inputEl = skillPickerTarget === 'chat' ? el.input : el.landingInput;
  const r = (anchor || inputEl)?.getBoundingClientRect();
  if (!r) return;
  const w = Math.min(480, window.innerWidth - 24);
  const h = skillPickerEl.offsetHeight;
  let left = Math.min(Math.max(8, r.left), window.innerWidth - w - 8);
  let top = r.bottom + 8;
  if (top + h > window.innerHeight - 8) {
    top = Math.max(8, Math.min(window.innerHeight - h - 8, r.top - h - 8));
  }
  skillPickerEl.style.left = left + 'px';
  skillPickerEl.style.top = top + 'px';
  skillPickerEl.style.width = w + 'px';
}

function _skillTabCounts() {
  const counts = { all: SKILL_ORDER.length, image: 0, playable: 0, analysis: 0 };
  SKILL_ORDER.forEach(slug => { const g = SKILL_META[slug].group; if (counts[g] != null) counts[g] += 1; });
  return counts;
}

function renderSkillPicker() {
  if (!skillPickerEl) return;
  const searchFocused = document.activeElement?.classList?.contains('sp-search-input');
  const caret = searchFocused ? (document.activeElement.selectionStart ?? skillPickerQuery.length) : skillPickerQuery.length;
  skillPickerItems = pickerSkills(skillPickerQuery);
  skillPickerActive = Math.max(0, Math.min(skillPickerActive, skillPickerItems.length - 1));
  const counts = _skillTabCounts();
  const tabs = [
    ['all', '全部'], ['image', '图片'], ['playable', '试玩'], ['analysis', '分析'],
  ].map(([key, label]) => `<button type="button" class="sp-tab${skillPickerTab === key ? ' on' : ''}" data-tab="${key}">${label} ${counts[key] || 0}</button>`).join('');
  let lastGroup = '';
  const itemsHtml = skillPickerItems.map((sk, i) => {
    const group = SKILL_META[sk.name].group;
    const groupLabel = group !== lastGroup ? `<div class="sp-group">${escapeHtml(SKILL_META[sk.name].groupName)}</div>` : '';
    lastGroup = group;
    return `${groupLabel}<div class="skill-picker-item${i === skillPickerActive ? ' active' : ''}" data-idx="${i}" role="option" aria-selected="${i === skillPickerActive}">
      <span class="sp-icon">${skillIconSvg(SKILL_META[sk.name].icon)}</span>
      <span class="skill-picker-main">
        <span class="skill-picker-name">${escapeHtml(SKILL_META[sk.name].title)}</span>
        <span class="skill-picker-desc">${escapeHtml(SKILL_META[sk.name].desc)}</span>
      </span>
      <span class="sp-enter">↵</span>
    </div>`;
  }).join('');
  skillPickerEl.innerHTML = `
    <div class="sp-search"><svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><circle cx="8" cy="8" r="5"/><path d="m12 12 3.5 3.5"/></svg>
      <input class="sp-search-input" type="text" autocomplete="off" spellcheck="false" placeholder="搜索技能，或直接描述需求" value="${escapeAttr(skillPickerQuery)}"></div>
    <div class="sp-tabs">${tabs}</div>
    <div class="sp-list">${itemsHtml || '<div class="sp-empty">没有匹配的技能，直接描述需求也可以</div>'}</div>
    <div class="sp-foot"><span>↑↓ 选择 · Enter 确认 · Esc 关闭</span><a href="#" data-picker-market>在 Skill 市场查看全部 →</a></div>`;
  skillPickerEl.hidden = false;
  skillPickerEl.classList.add('is-open');
  const trigger = skillPickerTarget === 'chat' ? document.getElementById('btnSkill') : document.getElementById('btnLandingSkill');
  if (trigger) trigger.setAttribute('aria-expanded', 'true');
  const search = skillPickerEl.querySelector('.sp-search-input');
  if (search) {
    search.addEventListener('input', () => {
      skillPickerQuery = search.value || '';
      skillPickerActive = 0;
      renderSkillPicker();
    });
    search.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Escape') {
        e.stopPropagation();
      }
    });
  }
  skillPickerEl.querySelectorAll('.sp-tab').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.preventDefault();
      skillPickerTab = btn.dataset.tab || 'all';
      skillPickerActive = 0;
      renderSkillPicker();
    });
  });
  const market = skillPickerEl.querySelector('[data-picker-market]');
  if (market) market.addEventListener('click', (e) => {
    e.preventDefault();
    closeSkillPicker();
    document.querySelector('.nav-item[data-view="skill-market"]')?.click();
  });
  if (skillPickerEl.dataset.focusSearch === '1' || searchFocused) {
    requestAnimationFrame(() => {
      const inp = skillPickerEl.querySelector('.sp-search-input');
      if (inp) { inp.focus(); inp.setSelectionRange(caret, caret); }
    });
  }
  positionSkillPicker();
}

function openSkillPicker(target, query, hasTrigger, focusSearch) {
  skillPickerTarget = target;
  skillPickerQuery = query || '';
  skillPickerHasTrigger = !!hasTrigger;
  skillPickerEl.dataset.focusSearch = focusSearch ? '1' : '0';
  refreshSkillsData().then(() => {
    if (skillPickerTarget) renderSkillPicker();
  });
  renderSkillPicker();
}

function closeSkillPicker() {
  if (!skillPickerEl) return;
  skillPickerEl.classList.remove('is-open');
  skillPickerEl.hidden = true;
  skillPickerEl.dataset.focusSearch = '0';
  const trigger = skillPickerTarget === 'chat' ? document.getElementById('btnSkill') : document.getElementById('btnLandingSkill');
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
  skillPickerTarget = null;
  skillPickerItems = [];
}

function setActiveSkillItem(i) {
  if (!skillPickerItems.length) return;
  skillPickerActive = (i + skillPickerItems.length) % skillPickerItems.length;
  skillPickerEl.querySelectorAll('.skill-picker-item').forEach((n, idx) => {
    n.classList.toggle('active', idx === skillPickerActive);
  });
  const active = skillPickerEl.querySelector('.skill-picker-item.active');
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function stripSkillTrigger() {
  if (!skillPickerHasTrigger) return;
  const len = skillPickerQuery.length + 1;
  if (skillPickerTarget === 'landing' && el.landingInput) {
    const inp = el.landingInput;
    const pos = inp.selectionStart || inp.value.length;
    inp.value = inp.value.slice(0, Math.max(0, pos - len)) + inp.value.slice(pos);
    const caret = Math.max(0, pos - len);
    inp.setSelectionRange(caret, caret);
    return;
  }
  if (skillPickerTarget === 'chat' && el.input) {
    el.input.focus();
    const sel = window.getSelection();
    if (sel && sel.rangeCount && typeof sel.modify === 'function') {
      for (let i = 0; i < len; i++) sel.modify('extend', 'backward', 'character');
      document.execCommand('delete');
    } else if (el.input) {
      // 兜底：按纯文本偏移删除触发词
      const full = el.input.textContent || '';
      const before = pickerTextBeforeCaret(el.input).length;
      const start = Math.max(0, before - len);
      el.input.textContent = full.slice(0, start) + full.slice(before);
    }
  }
}

const SKILL_META = {
  'ad-image-replica': { group: 'image', groupName: '图片', title: '单图爆款复刻', desc: '参考一张爆款图，换成你的商品', icon: 'image', placeholder: '参考这张爆款图，为我的商品生成同风格新图' },
  'nine-grid-ad-replica': { group: 'image', groupName: '图片', title: '九图复刻', desc: '参考爆款九宫格，一次生成整组投放图', icon: 'layout-grid', placeholder: '把这组九图换成我家的耳机' },
  'ad-ecommerce-set': { group: 'image', groupName: '图片', title: '电商详情组图', desc: '白底主图、场景图、卖点图一次生成', icon: 'shopping-bag', placeholder: '生成一套电商主图、场景图和卖点图' },
  'persona-nine': { group: 'image', groupName: '图片', title: '个性化九图', desc: '同一商品按 1–5 个目标人群各生成一套九图', icon: 'users', placeholder: '补充商品卖点或本次重点；人群留空则由 Agent 自动推荐' },
  'playable-ad-forge': { group: 'playable', groupName: '试玩', title: '游戏试玩广告', desc: '玩法视频或截图 → 单文件 HTML 试玩', icon: 'gamepad-2', placeholder: '把这个玩法视频做成试玩广告' },
  'playable-to-playable': { group: 'playable', groupName: '试玩', title: '试玩衍生', desc: '已有试玩换皮、改玩法，生成同款变体', icon: 'copy', placeholder: '把这个试玩换成同款不同题材' },
  'interactive-creative-ad': { group: 'playable', groupName: '试玩', title: '创意转互动', desc: '图片或视频创意 → 可交互广告', icon: 'mouse-pointer', placeholder: '把这个创意转化成可交互的互动广告' },
  'code2image-art-assets': { group: 'playable', groupName: '试玩', title: '试玩美术素材', desc: '参考图 → 试玩可用的美术素材包', icon: 'palette', placeholder: '按参考图生成一套试玩美术素材' },
};
const SKILL_ORDER = Object.keys(SKILL_META);
const SKILL_CHIP_LABELS = Object.fromEntries(
  Object.entries(SKILL_META).map(([slug, meta]) => [slug, meta.title]));
SKILL_CHIP_LABELS['playable-delivery'] = '试玩多端适配';
SKILL_CHIP_LABELS['playable-qa'] = '试玩质检';

function skillDisplayName(name) {
  return SKILL_META[name]?.title || SKILL_CHIP_LABELS[name] || name;
}

function skillIconSvg(name) {
  const paths = {
    'image': '<rect x="2" y="2.5" width="14" height="13" rx="2"/><circle cx="6" cy="6.5" r="1"/><path d="m3.5 13 3.5-3.5 2.2 2.2 2-2 3.3 3.3"/>',
    'layout-grid': '<rect x="2" y="2" width="5" height="5" rx="1"/><rect x="11" y="2" width="5" height="5" rx="1"/><rect x="2" y="11" width="5" height="5" rx="1"/><rect x="11" y="11" width="5" height="5" rx="1"/>',
    'shopping-bag': '<path d="M4.5 6.5h9l.8 8.2a1.5 1.5 0 0 1-1.5 1.6H5.2a1.5 1.5 0 0 1-1.5-1.6z"/><path d="M6.5 7V5.2a2.5 2.5 0 0 1 5 0V7"/>',
    'gamepad-2': '<path d="M6.2 5.3h5.6c2.1 0 3.1 1.5 3.5 3.4l.7 3.5c.3 1.4-.3 2.1-1.2 2.1-.7 0-1.1-.4-1.6-1.1l-.8-1.1H5.6l-.8 1.1c-.5.7-.9 1.1-1.6 1.1-.9 0-1.5-.7-1.2-2.1l.7-3.5c.4-1.9 1.4-3.4 3.5-3.4Z"/><path d="M5.3 7.7v3M3.8 9.2h3M11.8 8.4h.01M13.4 10h.01"/>',
    'copy': '<rect x="6" y="6" width="9" height="9" rx="1.6"/><path d="M12 6V4.6A1.6 1.6 0 0 0 10.4 3H4.6A1.6 1.6 0 0 0 3 4.6v5.8A1.6 1.6 0 0 0 4.6 12H6"/>',
    'mouse-pointer': '<path d="m4 2.8 10.2 4.1-4.1 1.8-2.3 4z"/><path d="m9.8 9.1 3.6 3.6"/>',
    'palette': '<path d="M9 2.2a6.8 6.8 0 1 0 0 13.6h1.1a1.7 1.7 0 0 0 1.2-2.9 1.7 1.7 0 0 1 1.2-2.9h1.2a2.3 2.3 0 0 0 2.3-2.3A5.2 5.2 0 0 0 9 2.2Z"/><circle cx="5.4" cy="7" r=".8"/><circle cx="8.1" cy="5" r=".8"/><circle cx="11.2" cy="6" r=".8"/>',
    'search': '<circle cx="8" cy="8" r="5"/><path d="m12 12 3.5 3.5"/>',
    'users': '<circle cx="7" cy="6" r="2.2"/><path d="M3.2 14.5c.5-2.4 2-3.6 3.8-3.6s3.3 1.2 3.8 3.6"/><path d="M12 5.2a2 2 0 0 1 0 3.8M13.2 11c1.4.4 2.2 1.6 2.6 3.5"/>',
    'sparkles': '<path d="m9 1.8 1.4 4.2 4.2 1.4-4.2 1.4L9 13l-1.4-4.2L3.4 7.4l4.2-1.4z"/><path d="M14.2 12.6v2.2M13.1 13.7h2.2"/>',
  };
  return `<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name] || paths.sparkles}</svg>`;
}

function skillButtonEl(kind) {
  return kind === 'chat' ? document.getElementById('btnSkill') : document.getElementById('btnLandingSkill');
}
function resolveSkillSlug(kind, name) {
  const raw = String(name || '').trim();
  if (SKILL_META[raw]) return raw;
  if (raw) {
    const hit = SKILL_ORDER.find(slug => SKILL_META[slug].title === raw);
    if (hit) return hit;
  }
  if (kind === 'landing' && Array.isArray(state.pendingAllowedSkills)
      && state.pendingAllowedSkills.length === 1) return state.pendingAllowedSkills[0];
  if (kind === 'chat' && state.currentSid) {
    const sess = state.sessions.find(x => x.session_id === state.currentSid);
    const allowed = sess?.allowed_skills || [];
    if (allowed.length === 1) return allowed[0];
  }
  return '';
}
function renderSkillButton(kind, slug, fallbackLabel) {
  const btn = skillButtonEl(kind);
  if (!btn) return;
  const meta = slug ? SKILL_META[slug] : null;
  btn.classList.toggle('is-selected', !!meta);
  btn.setAttribute('data-skill', slug || '');
  const icon = btn.querySelector('.skill-btn-icon');
  if (icon) icon.innerHTML = skillIconSvg(meta?.icon || 'sparkles');
  const label = btn.querySelector('.skill-btn-label');
  if (label) label.textContent = meta?.title || fallbackLabel || '技能';
  const kbd = btn.querySelector('.skill-btn-kbd');
  if (kbd) kbd.hidden = !!meta;
  const clear = btn.querySelector('.skill-btn-clear');
  if (clear) clear.hidden = !meta;
}
function syncCategoryChips(slug) {
  document.querySelectorAll('#categoryChips .cat-chip[data-skill]').forEach(chip => {
    const on = !!slug && chip.dataset.skill === slug;
    chip.classList.toggle('is-selected', on);
    chip.setAttribute('aria-pressed', String(on));
  });
}
function renderSkillChip(kind, name) {
  const slug = resolveSkillSlug(kind, name);
  renderSkillButton(kind, slug, String(name || '').trim());
  const chip = kind === 'chat' ? chatSkillChipEl : landingSkillChipEl;
  if (chip) { chip.hidden = true; chip.innerHTML = ''; }
  if (kind === 'landing') syncCategoryChips(slug);
}
function clearSkillSelection(kind) {
  if (kind === 'chat') {
    renderSkillChip('chat', '');
    if (state.currentSid) {
      const sess = state.sessions.find(x => x.session_id === state.currentSid);
      if (sess) sess.allowed_skills = [];
      api.patchSession(state.currentSid, { allowed_skills: [] })
        .then(() => refreshSessionList()).catch(() => {});
    }
    el.input?.focus();
  } else {
    state.pendingAllowedSkills = null;
    renderSkillChip('landing', '');
    el.landingInput?.focus();
  }
}
function bindSkillButtons() {
  [['landing', document.getElementById('btnLandingSkill')],
   ['chat', document.getElementById('btnSkill')]].forEach(([kind, btn]) => {
    if (!btn || btn.dataset.bound === '1') return;
    btn.dataset.bound = '1';
    btn.addEventListener('click', (e) => {
      if (e.target.closest('.skill-btn-clear')) {
        e.preventDefault(); e.stopPropagation();
        clearSkillSelection(kind);
        return;
      }
      openSkillPicker(kind, '', false, true);
    });
    const clear = btn.querySelector('.skill-btn-clear');
    if (clear) clear.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); e.stopPropagation(); clearSkillSelection(kind);
      }
    });
  });
}

async function applySkillSelection(sk) {
  const kind = skillPickerTarget;
  stripSkillTrigger();
  closeSkillPicker();
  if (!sk) return;
  if (kind === 'chat') {
    renderSkillChip('chat', sk.name);
    if (state.currentSid) {
      try {
        await api.patchSession(state.currentSid, { allowed_skills: [sk.name] });
        const sess = state.sessions.find(x => x.session_id === state.currentSid);
        if (sess) sess.allowed_skills = [sk.name];
        await refreshSessionList();
      } catch (e) {
        alert('设置技能失败：' + (e.message || e));
      }
    }
  } else {
    state.pendingAllowedSkills = [sk.name];
    el.landingInput?.focus();
    renderSkillChip('landing', sk.name);
  }
  if (kind === 'chat') el.input?.focus();
}

function handleSkillTrigger(kind) {
  const inputEl = kind === 'chat' ? el.input : el.landingInput;
  const hit = detectSkillTrigger(inputEl);
  if (!hit) { closeSkillPicker(); return; }
  openSkillPicker(kind, hit.query, true);
}

if (el.landingInput) {
  el.landingInput.addEventListener('input', () => handleSkillTrigger('landing'));
  el.landingInput.addEventListener('click', () => handleSkillTrigger('landing'));
}
if (el.input) {
  el.input.addEventListener('input', () => handleSkillTrigger('chat'));
  el.input.addEventListener('click', () => handleSkillTrigger('chat'));
}

// 浮层打开时，键盘事件优先拦截，避免 Enter 直接发送
document.addEventListener('keydown', (e) => {
  if (!skillPickerEl || skillPickerEl.hidden) return;
  if (e.key === 'Escape') {
    e.preventDefault(); e.stopImmediatePropagation(); closeSkillPicker(); return;
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault(); e.stopImmediatePropagation();
    setActiveSkillItem(skillPickerActive + (e.key === 'ArrowDown' ? 1 : -1));
    return;
  }
  if (e.key === 'Enter' || e.key === 'Tab') {
    if (skillPickerItems.length) {
      e.preventDefault(); e.stopImmediatePropagation();
      applySkillSelection(skillPickerItems[skillPickerActive]);
    }
    return;
  }
}, true);

if (skillPickerEl) {
  skillPickerEl.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.skill-picker-item');
    if (!item) return;
    e.preventDefault();
    applySkillSelection(skillPickerItems[Number(item.dataset.idx)]);
  });
}
document.addEventListener('mousedown', (e) => {
  if (!skillPickerEl || skillPickerEl.hidden) return;
  if (e.target.closest('#skillPicker')) return;
  closeSkillPicker();
});
window.addEventListener('resize', positionSkillPicker);
window.addEventListener('scroll', positionSkillPicker, true);

// 技能按钮（landing + chat 共用同一弹层与映射）
bindSkillButtons();
renderSkillChip('landing', '');

// ====== 输入框附件：拖拽 / 选择文件 → 项目临时目录 + COS ======
const fileInputEl = document.getElementById('fileInput');

function activeUploadTarget() {
  return (state.currentView === 'chat' && state.currentSid) ? 'chat' : 'landing';
}

function isImageAttachment(d) {
  return /^image\//.test(d.content_type || '') ||
         /\.(png|jpe?g|webp|gif|bmp|avif)$/i.test(d.name || '');
}
function isVideoAttachment(d) {
  return /^video\//.test(d.content_type || '') ||
         /\.(mp4|webm|mov|m4v|ogv)$/i.test(d.name || '');
}

function parseAttachmentsFromText(text) {
  const items = [];
  const re = /^\[附件\]\s*(.+?):\s*(https?:\/\/\S+)\s*$/gm;
  let m;
  while ((m = re.exec(text || ''))) {
    items.push({ name: m[1].trim(), url: m[2].trim() });
  }
  return items;
}

function visibleMessageText(text) {
  if (!text) return '';
  return text
    .replace(/^\[附件\]\s*.+?:\s*https?:\/\/\S+\s*$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function buildMessageAttachment(d) {
  const item = document.createElement('div');
  item.className = 'attachment-item msg-attachment-item';
  item.dataset.url = d.url;
  item.dataset.name = d.name || '';
  item.title = d.name || '附件';
  const lower = (d.name || '').toLowerCase();
  if (/\.(mp4|webm|mov|m4v|ogv)$/.test(lower) || /^video\//.test(d.content_type || '')) {
    const v = document.createElement('video');
    v.src = d.url + '#t=0.1';
    v.muted = true; v.playsInline = true; v.preload = 'metadata';
    item.appendChild(v);
  } else if (/\.(png|jpe?g|webp|gif|bmp|avif)$/.test(lower) || /^image\//.test(d.content_type || '')) {
    const img = document.createElement('img');
    img.src = d.url;
    img.alt = d.name || '附件';
    item.appendChild(img);
  } else {
    const ico = document.createElement('span');
    ico.className = 'attachment-file-ico';
    ico.textContent = '📎';
    item.appendChild(ico);
  }
  const cap = document.createElement('span');
  cap.className = 'attachment-name';
  cap.textContent = d.name || '';
  item.appendChild(cap);
  return item;
}

function withAttachments(text, target) {
  const items = state.attachments[target] || [];
  if (!items.length) return text;
  const lines = items.map(d => `[附件] ${d.name}: ${d.url}`).join('\n');
  return (text ? text.replace(/\s+$/, '') + '\n\n' : '') + lines;
}

function renderAttachments(target) {
  const host = document.getElementById(target === 'chat' ? 'chatAttachStrip' : 'landingAttachStrip');
  if (!host) return;
  const items = state.attachments[target] || [];
  host.hidden = items.length === 0;
  host.innerHTML = items.map((d, i) => {
    let media;
    if (isImageAttachment(d)) {
      media = `<img src="${escapeAttr(d.url)}" alt="${escapeAttr(d.name)}">`;
    } else if (isVideoAttachment(d)) {
      // #t=0.1 让浏览器取首帧作为缩略图
      media = `<video src="${escapeAttr(d.url)}#t=0.1" muted playsinline preload="metadata"></video>`;
    } else {
      media = `<span class="attachment-file-ico">📎</span>`;
    }
    return `<div class="attachment-item" data-attach-target="${target}" data-idx="${i}" title="${escapeAttr(d.name)}">
      ${media}
      <button type="button" class="attachment-remove" data-remove="${i}" title="移除">×</button>
      <span class="attachment-name">${escapeHtml(d.name)}</span>
    </div>`;
  }).join('');
}

function openMediaLightbox(d) {
  const lb = document.getElementById('mediaLightbox');
  const body = document.getElementById('mediaLightboxBody');
  if (!lb || !body) return;
  if (isVideoAttachment(d)) {
    body.innerHTML = `<video src="${escapeAttr(d.url)}" controls autoplay playsinline></video>`;
  } else if (isImageAttachment(d)) {
    body.innerHTML = `<img src="${escapeAttr(d.url)}" alt="${escapeAttr(d.name)}">`;
  } else {
    body.innerHTML = `<a class="media-lightbox-link" href="${escapeAttr(d.url)}"
      target="_blank" rel="noopener noreferrer">打开文件：${escapeHtml(d.name)}</a>`;
  }
  lb.hidden = false;
}

function closeMediaLightbox() {
  const lb = document.getElementById('mediaLightbox');
  const body = document.getElementById('mediaLightboxBody');
  if (!lb || !body) return;
  lb.hidden = true;
  body.innerHTML = '';
}

// ====== 会话上传文件登记（@ 提及 / 刷新后仍可检索）======
const UPLOAD_LS = 'wbt:uploads:';

function uploadSidForTarget(target) {
  if (target === 'chat') return state.currentSid || 'anon';
  return state.currentSid || 'home';
}

function recordUpload(sid, meta) {
  if (!sid || !meta || !meta.url) return;
  try {
    const key = UPLOAD_LS + sid;
    let list = [];
    try { list = JSON.parse(localStorage.getItem(key) || '[]'); } catch (e) { list = []; }
    if (!Array.isArray(list)) list = [];
    list = list.filter(x => x && x.url !== meta.url);
    list.unshift({
      name: meta.name || '文件',
      url: meta.url,
      size: meta.size || 0,
      content_type: meta.content_type || '',
      uploaded_at: meta.uploaded_at || '',
    });
    localStorage.setItem(key, JSON.stringify(list.slice(0, 100)));
  } catch (e) { /* 隐私模式 / 配额满：静默 */ }
}

function localUploads(sid) {
  if (!sid) return [];
  try {
    const list = JSON.parse(localStorage.getItem(UPLOAD_LS + sid) || '[]');
    return Array.isArray(list) ? list : [];
  } catch (e) { return []; }
}

function adoptUploads(fromSid, toSid) {
  if (!fromSid || !toSid || fromSid === toSid) return;
  for (const it of localUploads(fromSid).slice(0, 100)) recordUpload(toSid, it);
}

const _uploadsApiCache = new Map();    // sid -> {ts, files}
const UPLOAD_CACHE_MS = 5000;

async function fetchSessionUploads(sid) {
  if (!sid) return [];
  const hit = _uploadsApiCache.get(sid);
  const now = Date.now();
  if (hit && now - hit.ts < UPLOAD_CACHE_MS) return hit.files;
  let files = [];
  try {
    const resp = await fetch(`/api/uploads?session_id=${encodeURIComponent(sid)}&limit=200`);
    if (resp.ok) {
      const d = await resp.json();
      files = Array.isArray(d.files) ? d.files : [];
    }
  } catch (e) { /* 离线：退回本地登记 */ }
  _uploadsApiCache.set(sid, { ts: now, files });
  return files;
}

function mergeUploads(...lists) {
  const out = [];
  const seen = new Set();
  for (const list of lists) {
    for (const it of list || []) {
      if (!it || !it.url || seen.has(it.url)) continue;
      seen.add(it.url);
      out.push(it);
    }
  }
  return out;
}

function mentionCandidates(target) {
  if (target === 'chat') {
    const sid = state.currentSid || '';
    const cached = _uploadsApiCache.get(sid);
    return mergeUploads(state.attachments.chat, localUploads(sid),
                        cached ? cached.files : []);
  }
  return mergeUploads(state.attachments.landing, localUploads('home'));
}

// 把文本里的 @文件名 替换成对应文件链接（只替换独立出现的，避免误伤邮箱）
function resolveMentions(text, items) {
  if (!text || !items || !items.length) return text;
  let out = text;
  const names = items.map(i => i && i.name).filter(Boolean)
    .sort((a, b) => b.length - a.length);
  const done = new Set();
  for (const name of names) {
    if (done.has(name)) continue;
    done.add(name);
    const item = items.find(i => i && i.name === name && i.url);
    if (!item) continue;
    const hits = [];
    let from = 0;
    while (true) {
      const p = out.indexOf('@' + name, from);
      if (p < 0) break;
      const prev = p > 0 ? out[p - 1] : '';
      if (!prev || !/[A-Za-z0-9._%+-]/.test(prev)) hits.push(p);
      from = p + 1;
    }
    for (let i = hits.length - 1; i >= 0; i--) {
      const p = hits[i];
      out = out.slice(0, p) + item.url + out.slice(p + 1 + name.length);
    }
  }
  return out;
}

async function uploadFileToCos(file, target) {
  const sid = uploadSidForTarget(target);
  const qs = new URLSearchParams({ filename: file.name, session_id: sid });
  const resp = await fetch(`/api/uploads?${qs.toString()}`, {
    method: 'POST',
    headers: { 'content-type': file.type || 'application/octet-stream' },
    body: file,
  });
  let data = null;
  try { data = await resp.json(); } catch (e) {}
  if (!resp.ok || !data || !data.ok) {
    throw new Error((data && data.detail) || `上传失败（HTTP ${resp.status}）`);
  }
  recordUpload(sid, data);
  _uploadsApiCache.delete(sid);
  return data;
}

async function handleUploadFiles(files, target) {
  if (!files || !files.length) return;
  for (const file of files) {
    try {
      showToast(`正在上传 ${file.name} …`);
      const d = await uploadFileToCos(file, target);
      state.attachments[target].push(d);
      renderAttachments(target);
      showToast(`已上传 ${d.name} → COS 临时目录`);
    } catch (err) {
      alert(`上传 ${file.name} 失败：${err.message || err}`);
    }
  }
}

function bindDropZone(form, target, inner) {
  if (!form) return;
  let depth = 0;
  const hasFiles = (e) => e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files');
  // 直接绑在 textarea 上，确保拖到输入文字区域也能上传；表单本身继续承接
  // 拖到卡片空白处的情况。内层 drop 会阻止冒泡，避免同一文件被上传两次。
  const zones = [form, inner].filter(Boolean);
  for (const zone of zones) {
    zone.addEventListener('dragenter', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault(); depth += 1; form.classList.add('drag-active');
    });
    zone.addEventListener('dragover', (e) => {
      if (!hasFiles(e)) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'copy';
      form.classList.add('drag-active');
    });
    zone.addEventListener('dragleave', () => {
      depth = Math.max(0, depth - 1);
      if (depth === 0) form.classList.remove('drag-active');
    });
    zone.addEventListener('drop', (e) => {
      if (!hasFiles(e) || !e.dataTransfer.files || !e.dataTransfer.files.length) return;
      e.preventDefault(); e.stopPropagation();
      depth = 0; form.classList.remove('drag-active');
      handleUploadFiles(Array.from(e.dataTransfer.files), target);
    });
  }
}
bindDropZone(el.landingForm, 'landing', el.landingInput);
bindDropZone(el.form, 'chat');

let pendingUploadTarget = null;
const btnAttachEl = document.getElementById('btnAttach');
const btnAttachLandingEl = document.getElementById('btnAttachLanding');
function chooseFiles(target) {
  pendingUploadTarget = target;
  fileInputEl?.click();
}
if (btnAttachEl) btnAttachEl.addEventListener('click', () => chooseFiles('chat'));
if (btnAttachLandingEl) btnAttachLandingEl.addEventListener('click', () => chooseFiles('landing'));
if (fileInputEl) {
  fileInputEl.addEventListener('change', () => {
    const files = Array.from(fileInputEl.files || []);
    const target = pendingUploadTarget || activeUploadTarget();
    pendingUploadTarget = null;
    fileInputEl.value = '';
    handleUploadFiles(files, target);
  });
}

// 附件预览条：点击放大 / × 移除
document.addEventListener('click', (e) => {
  const remove = e.target.closest('.attachment-remove');
  if (remove) {
    const card = remove.closest('.attachment-item');
    const target = card?.dataset.attachTarget;
    const idx = Number(remove.dataset.remove);
    const list = target ? state.attachments[target] : null;
    if (Array.isArray(list) && Number.isInteger(idx) && idx >= 0 && idx < list.length) {
      list.splice(idx, 1);
      // 直接移除当前卡片并重排剩余卡片的 index。不要再整块 innerHTML
      // 重绘（大图/视频缩略图会重新解码，删除时容易造成页面长时间无响应）。
      const host = card.parentElement;
      // 视频缩略图在部分浏览器里会持有解码器；先卸载媒体再移除节点。
      card.querySelectorAll('video').forEach(v => {
        try { v.pause(); v.removeAttribute('src'); v.load(); } catch (_) {}
      });
      card.querySelectorAll('img').forEach(img => { img.removeAttribute('src'); });
      card.remove();
      if (host) {
        const rest = Array.from(host.querySelectorAll('.attachment-item'));
        rest.forEach((el, i) => {
          el.dataset.idx = String(i);
          const btn = el.querySelector('.attachment-remove');
          if (btn) btn.dataset.remove = String(i);
        });
        host.hidden = rest.length === 0;
        if (!rest.length) host.innerHTML = '';
      }
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    return;
  }
  const item = e.target.closest('.attachment-item');
  if (!item) return;
  if (item.dataset.url) {
    e.preventDefault();
    openMediaLightbox({ name: item.dataset.name || '附件', url: item.dataset.url });
    return;
  }
  const target = item.dataset.attachTarget;
  const idx = Number(item.dataset.idx);
  const d = state.attachments[target] && state.attachments[target][idx];
  if (d) { e.preventDefault(); openMediaLightbox(d); }
});

// ====== @ 文件提及（会话输入框 + 首页创作框）======
const mentionPickerEl = document.getElementById('mentionPicker');
const mentionState = { target: null, items: [], active: 0, query: '' };

function textBeforeCaretFor(target) {
  if (target === 'chat') return pickerTextBeforeCaret(el.input) || '';
  const t = el.landingInput;
  if (!t) return '';
  const pos = (typeof t.selectionStart === 'number') ? t.selectionStart : (t.value || '').length;
  return (t.value || '').slice(0, pos);
}

function matchMentionTrigger(textBefore) {
  const m = /@([^\s@]{0,60})$/.exec(textBefore || '');
  if (!m) return null;
  const at = textBefore.length - m[0].length;
  if (at > 0 && /[A-Za-z0-9._%+-]/.test(textBefore[at - 1])) return null;  // 邮箱等不触发
  return { query: m[1] };
}

function mentionItemThumb(it) {
  const ct = (it.content_type || '').toLowerCase();
  if (ct.startsWith('image/') && it.url) return `<img src="${escapeAttr(it.url)}" alt="">`;
  if (ct.startsWith('video/')) return '🎬';
  return '📎';
}

function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v >= 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + ' MB';
  if (v >= 1024) return Math.round(v / 1024) + ' KB';
  return v ? v + ' B' : '';
}

function renderMentionPicker() {
  if (!mentionPickerEl || !mentionState.target) return;
  const q = (mentionState.query || '').toLowerCase();
  const items = mentionState.items.filter(it =>
    !q || (it.name || '').toLowerCase().includes(q) || (it.url || '').toLowerCase().includes(q));
  if (!items.length) {
    mentionPickerEl.dataset.items = '[]';
    mentionPickerEl.innerHTML = mentionState.items.length
      ? `<div class="skill-picker-empty">没有匹配的文件</div>`
      : `<div class="skill-picker-empty">本会话还没有上传文件，点 📎 上传后即可 @</div>`;
    mentionPickerEl.hidden = false;
    mentionPickerEl.classList.add('is-open');
    positionMentionPicker();
    return;
  }
  mentionState.active = Math.min(mentionState.active, items.length - 1);
  mentionPickerEl.innerHTML = items.map((it, i) => `
    <div class="skill-picker-item${i === mentionState.active ? ' active' : ''}" data-midx="${i}">
      <span class="skill-picker-idx">${i + 1}</span>
      <span class="mp-thumb">${mentionItemThumb(it)}</span>
      <span class="mp-meta">
        <span class="mp-name">${escapeHtml(it.name || '文件')}</span>
        <span class="mp-sub">${escapeHtml(fmtBytes(it.size))}${it.content_type ? ' · ' + escapeHtml(it.content_type) : ''}</span>
      </span>
    </div>`).join('') +
    `<div class="skill-picker-hint">↑↓ 选择 · Enter 插入 · Esc 关闭</div>`;
  mentionPickerEl.dataset.items = JSON.stringify(items.map(it => ({ name: it.name, url: it.url })));
  mentionPickerEl.hidden = false;
  mentionPickerEl.classList.add('is-open');
  positionMentionPicker();
}

function positionMentionPicker() {
  if (!mentionPickerEl || mentionPickerEl.hidden) return;
  const anchor = mentionState.target === 'chat' ? el.form : el.landingForm;
  const box = anchor || el.input;
  if (!box) return;
  const r = box.getBoundingClientRect();
  const w = Math.min(460, window.innerWidth - 24);
  mentionPickerEl.style.width = w + 'px';
  let left = Math.max(8, Math.min(r.left + 12, window.innerWidth - w - 8));
  let top = r.top - mentionPickerEl.offsetHeight - 10;
  if (top < 8) top = r.bottom + 8;
  if (top + mentionPickerEl.offsetHeight > window.innerHeight - 8) {
    top = Math.max(8, window.innerHeight - mentionPickerEl.offsetHeight - 8);
  }
  mentionPickerEl.style.left = left + 'px';
  mentionPickerEl.style.top = top + 'px';
}

function closeMentionPicker() {
  if (!mentionPickerEl) return;
  mentionPickerEl.classList.remove('is-open');
  mentionPickerEl.hidden = true;
  mentionPickerEl.innerHTML = '';
  mentionState.target = null;
  mentionState.items = [];
  mentionState.query = '';
  mentionState.active = 0;
}

function openMentionPicker(target, query) {
  if (!mentionPickerEl) return;
  if (typeof closeSkillPicker === 'function') closeSkillPicker();
  mentionState.target = target;
  mentionState.query = query || '';
  mentionState.active = 0;
  mentionState.items = mentionCandidates(target);
  renderMentionPicker();
  // 拉一次服务端清单（刷新过页面也能 @ 到之前上传的文件）
  const sid = target === 'chat' ? (state.currentSid || '') : 'home';
  if (sid) {
    fetchSessionUploads(sid).then(files => {
      if (mentionState.target !== target) return;
      mentionState.items = target === 'chat'
        ? mergeUploads(state.attachments.chat, localUploads(sid), files)
        : mergeUploads(state.attachments.landing, localUploads('home'), files);
      renderMentionPicker();
    }).catch(() => {});
  }
}

function replaceMentionToken(target, query, insertText) {
  const len = (query || '').length + 1;   // @ + query
  if (target === 'landing' && el.landingInput) {
    const inp = el.landingInput;
    const pos = (typeof inp.selectionEnd === 'number') ? inp.selectionEnd : (inp.value || '').length;
    const start = Math.max(0, pos - len);
    inp.setRangeText(insertText, start, pos, 'end');
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  }
  if (target === 'chat' && el.input) {
    el.input.focus();
    const sel = window.getSelection();
    if (sel && sel.rangeCount && typeof sel.modify === 'function') {
      for (let i = 0; i < len; i++) sel.modify('extend', 'backward', 'character');
      document.execCommand('insertText', false, insertText);
      return true;
    }
    // 兜底：按纯文本偏移
    const full = el.input.textContent || '';
    const before = pickerTextBeforeCaret(el.input).length;
    const start = Math.max(0, before - len);
    el.input.textContent = full.slice(0, start) + insertText + full.slice(before);
    updateSendButtonState();
    return true;
  }
  return false;
}

function insertMentionTrigger(target) {
  if (target === 'chat' && el.input) {
    el.input.focus();
    const sel = window.getSelection();
    if (!sel) return false;
    // 焦点不在输入框内时，默认把 @ 追加到末尾，避免按钮点击后没有插入位置
    if (!sel.rangeCount || !el.input.contains(sel.anchorNode)) {
      const range = document.createRange();
      range.selectNodeContents(el.input);
      range.collapse(false);
      sel.removeAllRanges();
      sel.addRange(range);
    }
    document.execCommand('insertText', false, '@');
    updateSendButtonState();
    handleMentionTrigger('chat');
    return true;
  }
  if (target === 'landing' && el.landingInput) {
    const inp = el.landingInput;
    inp.focus();
    const start = typeof inp.selectionStart === 'number' ? inp.selectionStart : (inp.value || '').length;
    const end = typeof inp.selectionEnd === 'number' ? inp.selectionEnd : start;
    inp.setRangeText('@', start, end, 'end');
    inp.dispatchEvent(new Event('input', { bubbles: true }));
    handleMentionTrigger('landing');
    return true;
  }
  return false;
}

function applyMention(idx) {
  let items = [];
  try { items = JSON.parse(mentionPickerEl?.dataset.items || '[]'); } catch (e) { items = []; }
  const it = items[idx];
  if (!it) return;
  const target = mentionState.target;
  const query = mentionState.query;
  const ok = replaceMentionToken(target, query, `@${it.name} `);
  closeMentionPicker();
  if (!ok) showToast('插入失败，请把光标放到输入框后再试');
}

function handleMentionTrigger(target) {
  const before = textBeforeCaretFor(target);
  const hit = matchMentionTrigger(before);
  if (!hit) { if (mentionState.target === target) closeMentionPicker(); return; }
  // 触发目标与当前打开的不同 → 重新收集
  if (mentionState.target !== target) openMentionPicker(target, hit.query);
  else { mentionState.query = hit.query; mentionState.active = 0; renderMentionPicker(); }
}

if (el.input) el.input.addEventListener('input', () => handleMentionTrigger('chat'));
if (el.landingInput) el.landingInput.addEventListener('input', () => handleMentionTrigger('landing'));

// @ 按钮：把 @ 插入当前光标位置并打开引用面板；再点一次收起
const btnMentionEl = document.getElementById('btnMention');
if (btnMentionEl) {
  btnMentionEl.addEventListener('mousedown', (e) => e.preventDefault());
  btnMentionEl.addEventListener('click', () => {
    if (mentionPickerEl && !mentionPickerEl.hidden && mentionState.target === 'chat') {
      closeMentionPicker();
      return;
    }
    insertMentionTrigger('chat');
  });
}

// 输入框上方的「@ 添加上下文」提示也可以直接点击
document.querySelectorAll('.chat-input-hints span, .hero-input-hints span').forEach((hint) => {
  if (!(hint.textContent || '').includes('@')) return;
  hint.setAttribute('role', 'button');
  hint.setAttribute('tabindex', '0');
  hint.style.cursor = 'pointer';
  const target = hint.closest('.chat-input-hints') ? 'chat' : 'landing';
  hint.addEventListener('click', () => insertMentionTrigger(target));
  hint.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      insertMentionTrigger(target);
    }
  });
});

// 键盘：↑↓ / Enter / Esc / 数字直选（capture 阶段，避免 Enter 触发发送）
document.addEventListener('keydown', (e) => {
  if (!mentionPickerEl || mentionPickerEl.hidden || !mentionState.target) return;
  let items = [];
  try { items = JSON.parse(mentionPickerEl.dataset.items || '[]'); } catch (err) { items = []; }
  const n = items.length;
  if (e.key === 'Escape') {
    e.preventDefault(); e.stopImmediatePropagation(); closeMentionPicker(); return;
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    if (!n) return;
    e.preventDefault(); e.stopImmediatePropagation();
    mentionState.active = e.key === 'ArrowDown'
      ? (mentionState.active + 1) % n
      : (mentionState.active - 1 + n) % n;
    mentionPickerEl.querySelectorAll('.skill-picker-item').forEach((node, i) => {
      node.classList.toggle('active', i === mentionState.active);
    });
    const active = mentionPickerEl.querySelector('.skill-picker-item.active');
    if (active) active.scrollIntoView({ block: 'nearest' });
    return;
  }
  if (e.key === 'Enter' || e.key === 'Tab') {
    if (!n) { closeMentionPicker(); return; }   // 没候选 → 放行，正常发送/换焦点
    e.preventDefault(); e.stopImmediatePropagation();
    applyMention(mentionState.active);
    return;
  }
  if (/^[1-9]$/.test(e.key) && Number(e.key) <= n) {
    e.preventDefault(); e.stopImmediatePropagation();
    applyMention(Number(e.key) - 1);
  }
}, true);

// 鼠标选择 / 点外部关闭
if (mentionPickerEl) {
  mentionPickerEl.addEventListener('mousedown', (e) => {
    const item = e.target.closest('.skill-picker-item[data-midx]');
    if (!item) return;
    e.preventDefault(); e.stopPropagation();
    applyMention(Number(item.dataset.midx));
  });
}
document.addEventListener('mousedown', (e) => {
  if (!mentionPickerEl || mentionPickerEl.hidden) return;
  if (mentionPickerEl.contains(e.target)) return;
  if (e.target === el.input || e.target === el.landingInput) return;
  closeMentionPicker();
});
window.addEventListener('resize', positionMentionPicker);


const mediaLightboxEl = document.getElementById('mediaLightbox');
const mediaLightboxCloseEl = document.getElementById('mediaLightboxClose');
if (mediaLightboxCloseEl) mediaLightboxCloseEl.addEventListener('click', closeMediaLightbox);
if (mediaLightboxEl) {
  mediaLightboxEl.addEventListener('click', (e) => {
    if (e.target === mediaLightboxEl) closeMediaLightbox();
  });
}
document.addEventListener('keydown', (e) => {
  const lb = document.getElementById('mediaLightbox');
  if (e.key === 'Escape' && lb && !lb.hidden) {
    e.preventDefault();
    closeMediaLightbox();
  }
});

// 阻止浏览器在输入框以外区域直接打开拖入的文件
['dragover', 'drop'].forEach((type) => {
  document.addEventListener(type, (e) => {
    if (e.dataTransfer && Array.from(e.dataTransfer.types || []).includes('Files')) {
      e.preventDefault();
    }
  });
});

// artifact 面板折叠
const btnArtifactToggle = document.getElementById('btnArtifactToggle');
if (btnArtifactToggle) {
  btnArtifactToggle.addEventListener('click', () => {
    const body = document.querySelector('.chat-body');
    if (body) body.classList.toggle('no-artifact');
  });
}

// 模式下拉初始值反映本地偏好（进会话后由会话状态覆盖）
if (el.autoModeSelect) {
  el.autoModeSelect.value = autoModePref() ? 'auto' : 'ask';
  if (window.CbSelect) window.CbSelect.sync(el.autoModeSelect);
}

// ====== 前端版本检查：当前页面版本 != 最新发布版本时提示刷新 ======
const VERSION_CHECK_INTERVAL_MS = 60 * 1000;

function clientAssetVersion() {
  const s = document.querySelector('script[src*="/static/app.js"]');
  if (!s) return '';
  const m = /[?&]v=([0-9A-Za-z._-]+)/.exec(s.getAttribute('src') || '');
  return m ? m[1] : '';
}

const versionState = { client: clientAssetVersion(), latest: '' };

function showVersionModal(client, latest) {
  const modal = document.getElementById('versionModal');
  if (!modal || !modal.hidden) return;
  const txt = document.getElementById('versionModalText');
  if (txt) {
    txt.textContent = `平台已发布新版本（${latest}），当前页面是 ${client}。刷新后生效。`;
  }
  modal.hidden = false;
}

function hideVersionModal() {
  const modal = document.getElementById('versionModal');
  if (modal) modal.hidden = true;
}

async function checkFrontendVersion(force) {
  const client = versionState.client;
  if (!client) return null;
  let latest = '';
  try {
    const r = await fetch('/api/version', { cache: 'no-store' });
    if (!r.ok) return null;
    const d = await r.json();
    latest = String(d.version || '');
  } catch (e) { return null; }
  if (!latest) return null;
  versionState.latest = latest;
  if (latest === client) return latest;
  // 「稍后」只压住同一版本，发布更新的版本仍会再提示
  try {
    if (!force && sessionStorage.getItem('wbt:dismissedVersion') === latest) return latest;
  } catch (e) { /* 隐私模式：忽略 */ }
  showVersionModal(client, latest);
  return latest;
}
window.__checkFrontendVersion = checkFrontendVersion;

const versionReloadBtn = document.getElementById('btnVersionReload');
if (versionReloadBtn) versionReloadBtn.addEventListener('click', () => location.reload());
const versionLaterBtn = document.getElementById('btnVersionLater');
if (versionLaterBtn) versionLaterBtn.addEventListener('click', () => {
  try { sessionStorage.setItem('wbt:dismissedVersion', versionState.latest || ''); } catch (e) {}
  hideVersionModal();
});

setTimeout(() => { checkFrontendVersion(); }, 5000);
setInterval(() => { checkFrontendVersion(); }, VERSION_CHECK_INTERVAL_MS);
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) checkFrontendVersion();
});

// /share/<token> → 只读分享模式；其余正常启动
(function () {
  const m = location.pathname.match(/^\/share\/([A-Za-z0-9_-]+)/);
  if (m) { enterShareView(m[1]); return; }
  bootstrap();
})();

(() => {
  'use strict';

  function esc(text) {
    return String(text ?? '').replace(/[&<>"']/g, ch => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[ch]));
  }

  function fmtBytes(n) {
    let v = Number(n) || 0;
    const units = ['B', 'KB', 'MB', 'GB'];
    let i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i += 1; }
    return (i === 0 ? Math.round(v) : v.toFixed(1)) + ' ' + units[i];
  }

  function kvRow(label, value, strong) {
    return `<div class="dl-kv"><span>${esc(label)}</span>
      <span class="v${strong ? ' strong' : ''}">${esc(value)}</span></div>`;
  }

  // ── 1. 例行更新监控与控制 ──
  const routine = { status: null, logSource: 'pull', logs: [] };

  function renderRoutineStats(d) {
    const s = d.schedule || {}, r = d.runner || {}, sum = d.summary || {};
    const enabled = !!s.enabled;
    const alive = !!r.thread_alive;
    const fmt = (iso) => iso ? String(iso).replace('T', ' ').slice(5, 16) : '—';
    const trendLast = r.last_trend
      ? `${r.last_trend.status === 'done' ? '成功' : r.last_trend.status}`
        + ` · ${r.last_trend.n_materials ?? '—'} 素材`
        + (r.last_trend.snapshot_date ? ` · ${r.last_trend.snapshot_date}` : '')
      : '本次进程未跑过';
    const ecomLast = r.last_ecom
      ? `${r.last_ecom.status === 'done' ? '成功' : r.last_ecom.status}`
        + ` · ${r.last_ecom.n_items ?? '—'} 商品 / ${r.last_ecom.n_images ?? '—'} 图`
      : '本次进程未跑过';
    return [
      { k: '调度状态', v: enabled ? (alive ? '运行中' : '线程未启动') : '已暂停', cls: enabled ? (alive ? 'ok on' : 'warn') : 'warn' },
      { k: '热点·下次', v: enabled ? fmt(r.next_run_at) : '—', cls: 'sm' },
      { k: '今日执行', v: `${sum.n_done || 0}/${sum.n_runs || 0}`, cls: '' },
      { k: '今日新增', v: sum.total_new || 0, cls: 'ok' },
      { k: '失败轮次', v: sum.n_failed || 0, cls: sum.n_failed ? 'bad' : '' },
      { k: '热点·最近成功', v: fmt(sum.last_success_at), cls: 'sm' },
      { k: '趋势·下次（日更）', v: enabled ? fmt(r.next_trend_at) : '—', cls: 'sm' },
      { k: '趋势·上次', v: trendLast, cls: 'sm' },
      { k: '爆款图片·下次（日更）', v: enabled ? fmt(r.next_ecom_at) : '—', cls: 'sm' },
      { k: '爆款图片·上次', v: ecomLast, cls: 'sm' },
    ].map(x => `<div class="hs-rstat ${x.cls}"><div class="k">${esc(x.k)}</div>
      <div class="v ${x.cls.includes('sm') ? 'sm' : ''}">${esc(x.v)}</div></div>`).join('');
  }

  function renderRoutineLedger(d) {
    const rows = (d.ledger && d.ledger.runs) || [];
    const host = document.getElementById('hsLedgerList');
    const cnt = document.getElementById('hsLedgerCount');
    if (cnt) cnt.textContent = rows.length ? `· ${rows.length} 轮` : '';
    if (!host) return;
    if (!rows.length) { host.innerHTML = '<div class="db-empty">暂无执行记录</div>'; return; }
    host.innerHTML = rows.slice().reverse().map(r => {
      const st = r.status || 'unknown';
      const label = { done: '完成', failed: '失败', running: '运行中', skipped_busy: '跳过' }[st] || st;
      const bits = [];
      if (r.kind && r.kind !== 'pull') bits.push(`[${esc(r.kind)}]`);
      if (r.n_fetched != null) bits.push(`池 <span class="num">${r.n_fetched}</span>`);
      if (r.n_new != null) bits.push(`新增 <span class="num">${r.n_new}</span>`);
      if (r.n_blocked != null) bits.push(`阻断 <span class="num">${r.n_blocked}</span>`);
      if (r.n_items != null) bits.push(`商品 <span class="num">${r.n_items}</span>`);
      if (r.n_materials != null) bits.push(`素材 <span class="num">${r.n_materials}</span>`);
      if (r.elapsed_s != null) bits.push(`<span class="num">${r.elapsed_s}s</span>`);
      if (r.error) bits.push(`<span style="color:#c22a1e">${esc(String(r.error).slice(0, 60))}</span>`);
      const t = String(r.started_at || '').replace('T', ' ').slice(11, 19);
      return `<div class="hs-lrow">
        <span class="bid">${esc(String(r.batch_id || '').slice(-9))}</span>
        <span class="mid"><span class="hs-lstatus ${esc(st)}">${esc(label)}</span> ${bits.join(' · ')}</span>
        <span class="t">${esc(t)}</span>
      </div>`;
    }).join('');
  }

  function renderRoutineLogs() {
    const body = document.getElementById('hsLogBody');
    if (!body) return;
    const hit = (routine.logs || []).find(x => x.source === routine.logSource);
    const labelMap = { pull: '拉取', judge: '判定', map: '映射' };
    if (!hit || !(hit.lines || []).length) {
      body.textContent = `（暂无${labelMap[routine.logSource] || routine.logSource}日志）`;
      return;
    }
    body.textContent = hit.lines.slice(-160).join('\n');
    body.scrollTop = body.scrollHeight;
  }

  async function loadRoutine() {
    try {
      const r = await fetch('/api/hotspot/routine/status');
      if (!r.ok) return;
      const d = await r.json();
      routine.status = d;
      const stats = document.getElementById('hsRoutineStats');
      if (stats) stats.innerHTML = renderRoutineStats(d);
      renderRoutineLedger(d);
      const s = d.schedule || {};
      const setVal = (id, val) => {
        const el = document.getElementById(id);
        if (el && document.activeElement !== el) el.value = val;
      };
      setVal('hsCtlMinute', s.minute ?? 5);
      setVal('hsCtlTotal', s.total ?? 200);
      setVal('hsCtlDays', s.days ?? 1);
      setVal('hsCtlTrendHour', s.trend_hour ?? 4);
      setVal('hsCtlEcomHour', s.ecom_hour ?? 3);
      const toggle = document.getElementById('hsRoutineToggle');
      if (toggle) toggle.textContent = s.enabled ? '暂停' : '启用';
    } catch (err) {
      console.warn('[ops routine]', err);
    }
  }

  async function loadRoutineLogs() {
    try {
      const r = await fetch('/api/hotspot/routine/logs');
      if (!r.ok) return;
      const d = await r.json();
      routine.logs = d.logs || [];
      renderRoutineLogs();
    } catch (_) {}
  }

  async function saveRoutineConfig(updates) {
    const note = document.getElementById('hsCtlNote');
    try {
      const r = await fetch('/api/hotspot/routine/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(updates),
      });
      const d = await r.json();
      if (note) {
        note.textContent = r.ok ? '已保存，立即生效' : ('保存失败：' + (d.detail || ''));
        setTimeout(() => { note.textContent = ''; }, 3000);
      }
      await loadRoutine();
    } catch (err) {
      if (note) note.textContent = '保存失败：' + err.message;
    }
  }

  // ── 2. 数据链路配置、总览、SQLite 存储体检与缓存清理 ──
  const dl = { cfg: null, data: null, gc: null, upstream: null, llm: null };

  async function loadDataLinkConfig() {
    try {
      const r = await fetch('/api/hotspot/datalink/config');
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      dl.cfg = await r.json();
      renderDataLinkConfig();
    } catch (err) {
      const note = document.getElementById('dlCfgNote');
      if (note) note.textContent = '读取配置失败：' + err.message;
    }
  }

  function renderDataLinkConfig(verify) {
    const d = dl.cfg || {};
    const badge = document.getElementById('opsRootBadge');
    if (badge && d.platform_root) badge.textContent = `platform_root: ${d.platform_root}`;
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el) el.value = val;
    };
    setVal('dlCfgMode', d.mode || 'local');
    setVal('dlCfgPlatform', d.platform_root || '');
    setVal('dlCfgSource', d.source_root || '');
    setVal('dlCfgApi', d.api_url || '');
    const token = document.getElementById('dlCfgToken');
    if (token) {
      token.value = '';
      token.placeholder = d.token_set ? '已配置（留空表示不修改）' : '未配置';
    }
    renderUpstream(d.upstream);
    const st = document.getElementById('dlCfgState');
    if (st) {
      const ok = d.source_ok || (verify && verify.api && verify.api.ok);
      st.className = 'dl-config-state ' + (ok ? 'ok' : 'warn');
      st.textContent = ok ? `生效中：${d.effective_mode || d.mode}` : '链路未就绪';
    }
    if (verify) showVerify(verify);
  }

  const UP_SOURCE_LABEL = {
    env: '部署脚本注入的环境变量',
    user_file: '后台页保存的令牌文件',
    platform_env: '平台 secrets 文件 dr.env',
    platform_file: '平台令牌文件',
  };

  function renderUpstream(up, check) {
    const state = document.getElementById('upTokenState');
    const detail = document.getElementById('upTokenDetail');
    const urlInput = document.getElementById('upTokenUrl');
    if (urlInput && document.activeElement !== urlInput && up && up.url) {
      urlInput.value = up.url;
    }
    if (!up || !up.token_set) {
      if (state) {
        state.className = 'dl-config-state warn';
        state.textContent = '未配置 · 拉取会 401';
      }
    } else {
      if (state) {
        state.className = 'dl-config-state ok';
        state.textContent = `已配置 · 来源：${UP_SOURCE_LABEL[up.token_source] || up.token_source || '未知'}`;
      }
    }
    if (!detail) return;
    if (!check) {
      detail.hidden = true;
      return;
    }
    detail.hidden = false;
    const ok = !!check.ok;
    const quota = check.quota || {};
    const rows = [
      ['令牌状态', up && up.token_set ? '已配置' : '未配置'],
      ['读取来源', UP_SOURCE_LABEL[up && up.token_source] || (up && up.token_source) || '—'],
      ['上游地址', (up && up.url) || '—'],
      ['令牌文件', up && up.user_token_file_exists ? (up.user_token_file || '存在') : '未创建（可选）'],
    ].map(([k, v]) => `<div class="dl-vrow"><span class="k">${esc(k)}</span>
      <span class="d">${esc(v)}</span></div>`).join('');
    const quotaRow = ok && quota.remaining != null
      ? `<div class="dl-vrow ok"><span class="k">配额</span><span class="s">✓</span>
         <span class="d">剩余 ${esc(String(quota.remaining))} / ${esc(String(quota.total))} 次（24h 已用 ${esc(String(quota.used))}）</span></div>`
      : `<div class="dl-vrow warn"><span class="k">校验</span><span class="s">✕</span>
         <span class="d">${esc(check.message || '上游不可用')}</span></div>`;
    detail.innerHTML = `<div class="dl-verify-head">
      上游自检 <span class="dl-verify-sum ${ok ? 'ok' : 'warn'}">${ok ? '可用' : '不可用'}</span>
    </div>${rows}${quotaRow}`;
  }

  const LLM_SOURCE_LABEL = {
    env: '部署脚本注入的环境变量',
    user_file: '后台页保存的配置文件',
    platform_env: '平台 secrets 文件 dr.env',
  };

  function renderLlm(status, check) {
    const state = document.getElementById('llmState');
    const detail = document.getElementById('llmDetail');
    const setVal = (id, val) => {
      const el = document.getElementById(id);
      if (el && document.activeElement !== el) el.value = val;
    };
    if (status) {
      setVal('llmBase', status.base_url || '');
      setVal('llmModel', status.model || '');
      const key = document.getElementById('llmKey');
      if (key) {
        key.value = '';
        key.placeholder = status.key_set ? '已配置（留空表示不修改）' : '未配置';
      }
      if (state) {
        if (status.configured) {
          state.className = 'dl-config-state ok';
          state.textContent = `已配置 · 来源：${LLM_SOURCE_LABEL[status.source] || status.source || '未知'}`;
        } else {
          state.className = 'dl-config-state warn';
          state.textContent = '未配置 · 判定与映射会失败';
        }
      }
    }
    if (!detail) return;
    if (!check) { detail.hidden = true; return; }
    detail.hidden = false;
    const s = status || {};
    const rows = [
      ['配置状态', s.configured ? '已配置' : '未配置'],
      ['读取来源', LLM_SOURCE_LABEL[s.source] || s.source || '—'],
      ['接入地址', s.base_url || '—'],
      ['模型', s.model || '—'],
      ['配置文件', s.user_env_file_exists ? (s.user_env_file || '存在') : '未创建（可选）'],
    ].map(([k, v]) => `<div class="dl-vrow"><span class="k">${esc(k)}</span>
      <span class="d">${esc(v)}</span></div>`).join('');
    const result = check.ok
      ? `<div class="dl-vrow ok"><span class="k">连通测试</span><span class="s">✓</span>
         <span class="d">模型返回：${esc(check.reply || 'ok')}</span></div>`
      : `<div class="dl-vrow warn"><span class="k">连通测试</span><span class="s">✕</span>
         <span class="d">${esc(check.message || '不可用')}</span></div>`;
    detail.innerHTML = `<div class="dl-verify-head">
      LLM 自检 <span class="dl-verify-sum ${check.ok ? 'ok' : 'warn'}">${check.ok ? '可用' : '不可用'}</span>
    </div>${rows}${result}`;
  }

  async function loadLlm() {
    try {
      const r = await fetch('/api/hotspot/llm');
      if (!r.ok) return;
      dl.llm = await r.json();
      renderLlm(dl.llm);
    } catch (err) {
      console.warn('[ops llm]', err);
    }
  }

  async function saveLlm() {
    const note = document.getElementById('llmNote');
    const payload = {
      base_url: (document.getElementById('llmBase')?.value || '').trim(),
      api_key: (document.getElementById('llmKey')?.value || '').trim(),
      model: (document.getElementById('llmModel')?.value || '').trim(),
    };
    if (!payload.base_url && !payload.api_key && !payload.model) {
      if (note) note.textContent = '请至少填写一项';
      return;
    }
    try {
      const r = await fetch('/api/hotspot/llm/config', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '保存失败');
      const keyInput = document.getElementById('llmKey');
      if (keyInput) keyInput.value = '';
      dl.llm = d;
      renderLlm(d);
      if (note) {
        note.textContent = '已保存，命令行与沙箱立即生效';
        setTimeout(() => { note.textContent = ''; }, 4000);
      }
    } catch (err) {
      if (note) note.textContent = '保存失败：' + err.message;
    }
  }

  async function checkLlm() {
    const btn = document.getElementById('llmCheck');
    const note = document.getElementById('llmNote');
    if (btn) { btn.disabled = true; btn.textContent = '测试中…'; }
    try {
      const r = await fetch('/api/hotspot/llm/check', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '测试失败');
      dl.llm = d;
      renderLlm(d, d);
      if (note) {
        note.textContent = d.ok ? '接入可用' : '接入不可用';
        setTimeout(() => { note.textContent = ''; }, 4000);
      }
    } catch (err) {
      renderLlm(dl.llm, { ok: false, message: err.message });
      if (note) note.textContent = '测试失败：' + err.message;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '测试连通'; }
    }
  }

  async function clearLlm() {
    const note = document.getElementById('llmNote');
    try {
      const r = await fetch('/api/hotspot/llm/clear', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '清除失败');
      dl.llm = d;
      renderLlm(d);
      if (note) {
        note.textContent = '已清除用户级配置（平台 secrets 仍生效）';
        setTimeout(() => { note.textContent = ''; }, 4000);
      }
    } catch (err) {
      if (note) note.textContent = '清除失败：' + err.message;
    }
  }

  async function saveUpstreamToken(clear) {
    const input = document.getElementById('upTokenInput');
    const note = document.getElementById('upTokenNote');
    const urlInput = document.getElementById('upTokenUrl');
    const value = clear ? '' : (input?.value || '').trim();
    const urlValue = (urlInput?.value || '').trim();
    if (!clear && !value && !urlValue) {
      if (note) note.textContent = '请先粘贴 PAT 或填写上游地址';
      return;
    }
    try {
      const payload = {};
      if (clear) payload.api_token = '';
      else if (value) payload.api_token = value;
      if (urlValue) payload.upstream_url = urlValue;
      const r = await fetch('/api/hotspot/datalink/upstream', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '保存失败');
      if (input) input.value = '';
      dl.upstream = d;
      renderUpstream(d);
      if (note) {
        note.textContent = clear ? '已清除令牌' : '已保存，命令行与沙箱立即生效';
        setTimeout(() => { note.textContent = ''; }, 4000);
      }
    } catch (err) {
      if (note) note.textContent = '保存失败：' + err.message;
    }
  }

  async function checkUpstreamToken() {
    const btn = document.getElementById('upTokenCheck');
    const note = document.getElementById('upTokenNote');
    if (btn) { btn.disabled = true; btn.textContent = '校验中…'; }
    try {
      const r = await fetch('/api/hotspot/datalink/upstream/check', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '校验失败');
      dl.upstream = d;
      renderUpstream(d, d);
      if (note) {
        note.textContent = d.ok ? '令牌可用' : '令牌不可用';
        setTimeout(() => { note.textContent = ''; }, 4000);
      }
    } catch (err) {
      renderUpstream(dl.upstream, { ok: false, message: err.message });
      if (note) note.textContent = '校验失败：' + err.message;
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '验证并查看配额'; }
    }
  }

  function showVerify(v) {
    const host = document.getElementById('dlVerify');
    if (!host) return;
    host.hidden = false;
    const row = (label, item) => {
      const ok = item && item.ok;
      return `<div class="dl-vrow ${ok ? 'ok' : 'warn'}">
        <span class="k">${esc(label)}</span>
        <span class="s">${ok ? '✓' : '✕'}</span>
        <span class="d">${esc((item && item.detail) || '—')}</span>
      </div>`;
    };
    const roots = (v.api && v.api.roots) || [];
    const rootRows = roots.map(x => `<div class="dl-vrow sub ${x.exists ? 'ok' : 'warn'}">
      <span class="k">${esc(x.name)}</span>
      <span class="s">${x.exists ? '✓' : '✕'}</span>
      <span class="d">${esc(x.path || '—')}</span>
    </div>`).join('');
    host.innerHTML = `<div class="dl-verify-head">
      自检结果 · ${esc(v.checked_at || '')}
      <span class="dl-verify-sum ${v.ok ? 'ok' : 'warn'}">${v.ok ? '链路可用' : '链路不可用'}</span>
    </div>
    ${row('写入根', v.platform)}
    ${row('本地数据根', v.local)}
    ${row('数据接口', v.api)}
    ${rootRows}`;
  }

  function saveDataLinkConfig() {
    const note = document.getElementById('dlCfgNote');
    if (note) {
      note.textContent = '配置已迁移到 conf/main.conf，请修改后重启服务';
      setTimeout(() => { note.textContent = ''; }, 4000);
    }
  }

  async function verifyDataLink() {
    const btn = document.getElementById('dlCfgVerify');
    if (btn) { btn.disabled = true; btn.textContent = '自检中…'; }
    try {
      const r = await fetch('/api/hotspot/datalink/verify', { method: 'POST' });
      const d = await r.json();
      if (!r.ok) throw new Error(d.detail || '自检失败');
      showVerify(d);
      renderDataLinkConfig(d);
    } catch (err) {
      const host = document.getElementById('dlVerify');
      if (host) {
        host.hidden = false;
        host.innerHTML = `<div class="dl-vrow warn"><span class="k">自检</span><span class="s">✕</span><span class="d">${esc(err.message)}</span></div>`;
      }
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = '连通性自检'; }
    }
  }

  function renderStorageCards(storage) {
    const host = document.getElementById('opsStorageGrid');
    if (!host) return;
    if (!storage || (!storage.hotspot_db && !storage.cache_db)) {
      host.innerHTML = '';
      return;
    }
    const card = (title, info) => {
      const tbls = info.tables || {};
      const rowsHtml = Object.entries(tbls).map(([name, st]) =>
        `<span class="k">${esc(name)}</span><span class="r">${st.rows} 行</span><span class="b">${esc(fmtBytes(st.bytes))}</span>`
      ).join('');
      return `<div class="ops-db-card">
        <div class="ops-db-head">
          <span class="ops-db-name">${esc(title)}</span>
          <span class="ops-db-size">${esc(fmtBytes(info.bytes || 0))}</span>
        </div>
        <div class="ops-db-path">${esc(info.path || '—')}</div>
        <div class="ops-tbl-list">${rowsHtml || '<span class="k">（空库）</span>'}</div>
      </div>`;
    };
    host.innerHTML = card('hotspot.db（主业务库 · WAL）', storage.hotspot_db || {})
      + card('cache.db（缓存与图片 BLOB 库 · WAL）', storage.cache_db || {});
  }

  function renderDataLinkOverview() {
    const d = dl.data;
    const ready = document.getElementById('dlReady');
    const stages = document.getElementById('dlStages');
    if (!ready || !stages) return;
    if (!d) { ready.innerHTML = '<span class="dot"></span><b>加载中…</b>'; return; }

    const ok = !!d.ready;
    const vlmProg = (d.vlm_index && d.vlm_index.progress) || {};
    const profProg = (d.profile && d.profile.progress) || {};
    const items = [
      { name: '① 爆款库', badge: d.library?.exists ? ['ok', '就绪'] : ['bad', '缺失'] },
      {
        name: '② VLM 索引',
        badge: d.vlm_index?.usable
          ? (d.vlm_index?.fresh ? ['ok', '新鲜'] : ['warn', '待重建'])
          : ['idle', '未构建'],
        progress: ['running', 'interrupted', 'failed'].includes(vlmProg.status) ? vlmProg : null,
      },
      { name: '③ 类目目录', badge: d.catalog?.available ? (d.catalog?.fresh ? ['ok', '新鲜'] : ['ok', '可用（略旧）']) : ['idle', '未构建'] },
      {
        name: '④ 类目画像',
        badge: (d.profile?.coverage_ratio || 0) > 0.9 ? ['ok', '已覆盖'] : ((d.profile?.n_profiles || 0) > 0 ? ['warn', '部分'] : ['idle', '未预热']),
        progress: ['running', 'interrupted', 'failed'].includes(profProg.status) ? profProg : null,
      },
    ];
    const blockers = d.blockers || [];
    const warnings = d.warnings || [];
    ready.className = 'dl-ready ' + (ok ? 'ok' : 'warn');
    const detail = ok
      ? (warnings.length ? warnings.map(esc).join('；') : '数据链路可用')
      : '待处理：' + esc(blockers.join('、'));
    ready.innerHTML = `<span class="dot"></span>
      <b>${ok ? '链路就绪' : '链路未完全就绪'}</b>
      <span style="color:var(--ink-3)">·</span>
      <span>${items.map(x => `${esc(x.name.replace(/^[①②③④]\s*/, ''))} ${esc(x.badge[1])}`).join('　')}</span>
      <span class="hint">${detail}</span>`;

    const lib = d.library || {}, vlm = d.vlm_index || {}, cat = d.catalog || {}, prof = d.profile || {};
    const src = vlm.src || {};
    const cards = [
      { name: items[0].name, badge: items[0].badge, rows: [
        kvRow('基线日期', lib.base_date || '—', true),
        kvRow('变更集', (lib.changes || []).length ? (lib.changes || []).join(', ') : '无'),
        kvRow('库大小', fmtBytes(lib.bytes)),
      ], act: [] },
      { name: items[1].name, badge: items[1].badge, rows: [
        kvRow('协议版本', src.version || '—', true),
        kvRow('源分片', `${src.n_shards || 0} 个 · ${fmtBytes(src.shard_bytes)}`),
        kvRow('索引记录', `${vlm.n_records || 0} 条`, true),
        kvRow('逻辑体积', fmtBytes(vlm.bytes)),
        kvRow('上次构建', vlm.built_at ? String(vlm.built_at).replace('T', ' ').slice(0, 16) : '—'),
      ], act: [['构建/更新', 'vlm']], progress: items[1].progress },
      { name: items[2].name, badge: items[2].badge, rows: [
        kvRow('类目总数', `${cat.n_categories || 0}`, true),
        kvRow('有模板叶子', `${cat.n_leaf_with_templates || 0}`, true),
        kvRow('逻辑体积', fmtBytes(cat.bytes)),
        kvRow('基线日期', cat.base_date || cat.current_library_base || '—'),
      ], act: [] },
      { name: items[3].name, badge: items[3].badge, rows: [
        kvRow('已建画像', `${prof.n_profiles || 0}/${prof.n_catalog_leaves || 0}`, true),
        kvRow('覆盖率', `${((prof.coverage_ratio || 0) * 100).toFixed(1)}%`, true),
        kvRow('逻辑体积', fmtBytes(prof.bytes)),
      ], act: [['预热全部', 'profile']], progress: items[3].progress },
    ];
    stages.innerHTML = cards.map(c => {
      const prog = c.progress;
      const abnormal = prog && ['interrupted', 'failed'].includes(prog.status);
      const bar = prog
        ? `<div class="dl-prog${abnormal ? ' is-stale' : ''}">
             <div class="dl-prog-row"><span>${esc(prog.stage || '进行中')}</span>
               <span class="num">${esc(String(prog.percent ?? 0))}%</span></div>
             <div class="dl-prog-bar"><i style="width:${Math.max(2, Math.min(100, Number(prog.percent) || 0))}%"></i></div>
           </div>`
        : '';
      return `<div class="dl-stage">
        <div class="dl-stage-head">
          <span class="dl-stage-name">${esc(c.name)}</span>
          <span class="dl-stage-badge ${c.badge[0]}">${esc(c.badge[1])}</span>
        </div>
        <div class="dl-stage-rows">${c.rows.join('')}</div>
        ${bar}
        ${c.act.length ? `<div class="dl-stage-act">${c.act.map(([label, target]) =>
          `<button class="dl-mini" data-dl-build="${target}">${esc(label)}</button>`).join('')}</div>` : ''}
      </div>`;
    }).join('');

    renderStorageCards(d.storage);

    const gc = dl.gc || {};
    const u = gc.usage || {};
    const total = (u._total || {}).human || '—';
    document.getElementById('dlGc')?.remove();
    stages.insertAdjacentHTML('afterend', `<div class="dl-gc" id="dlGc">
      <div class="dl-gc-head">
        <div>
          <span class="dl-gc-title">🧹 SQLite 过期清理与 VACUUM</span>
          <span class="dl-gc-hint">只删超过保留期的旧版本与旧日期行，绝不动今天与最新一份数据。</span>
        </div>
        <div class="dl-gc-actions">
          <button class="dl-mini" data-dl-gc="preview">试算可清理</button>
          <button class="dl-mini danger" data-dl-gc="run">执行清理 + VACUUM</button>
        </div>
      </div>
      <div class="dl-gc-usage">
        ${['hotspot_db', 'cache_db', 'ecom_images', 'vlm_index', 'category_profile', 'hotspot_daily'].map(k => {
          const row = u[k] || {};
          return `<span class="dl-gc-item"><b>${esc(k)}</b> <span class="num">${esc(row.human || '0 B')}</span></span>`;
        }).join('')}
        <span class="dl-gc-item total"><b>双库合计</b><span class="num">${esc(total)}</span></span>
      </div>
      <div class="dl-gc-result" id="dlGcResult"></div>
    </div>`);
  }

  async function loadDataLinkOverview() {
    try {
      const [r, cr] = await Promise.all([
        fetch('/api/hotspot/datalink?form=2277'),
        fetch('/api/hotspot/cache'),
      ]);
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      dl.data = await r.json();
      if (cr.ok) dl.gc = await cr.json();
      renderDataLinkOverview();
    } catch (err) {
      const ready = document.getElementById('dlReady');
      if (ready) ready.innerHTML = `<span class="dot"></span><b>读取失败</b> <span class="hint">${esc(err.message)}</span>`;
    }
  }

  async function triggerBuild(target) {
    const note = document.getElementById('dlGcResult');
    if (note) note.textContent = '已提交，后台构建中…（进度会显示在对应卡片上）';
    try {
      const r = await fetch(`/api/hotspot/datalink/build?target=${encodeURIComponent(target)}&form=2277`, { method: 'POST' });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || '提交失败');
      // 立刻拉一次让进度条出现，再进入快轮询，避免用户以为没反应
      await loadDataLinkOverview();
      startBuildPolling();
    } catch (err) {
      if (note) note.textContent = '构建提交失败：' + err.message;
    }
  }

  // 构建期间每 3 秒刷新，直到两个任务都不再 running（最多 40 分钟）
  let buildTimer = null;
  let buildTicks = 0;
  function startBuildPolling() {
    if (buildTimer) return;
    buildTicks = 0;
    buildTimer = setInterval(async () => {
      buildTicks += 1;
      await loadDataLinkOverview();
      const d = dl.data || {};
      const running = (d.vlm_index?.progress?.status === 'running')
        || (d.profile?.progress?.status === 'running');
      // 中断（服务重启导致线程消失）也要停轮询，否则会一直空转
      const broken = ['interrupted', 'failed'].includes(d.vlm_index?.progress?.status)
        || ['interrupted', 'failed'].includes(d.profile?.progress?.status);
      if (!running || broken || buildTicks > 800) {
        clearInterval(buildTimer);
        buildTimer = null;
      }
    }, 3000);
  }

  async function runCacheClean(execute) {
    const box = document.getElementById('dlGcResult');
    if (box) box.textContent = execute ? '正在清理并压缩 SQLite…' : '正在试算…';
    try {
      const r = await fetch(`/api/hotspot/cache/clean?dry_run=${execute ? 'false' : 'true'}`, { method: 'POST' });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.detail || '失败');
      if (!d.n_items) {
        if (box) box.innerHTML = '<span class="ok">没有需要清理的项（都还在保留期内）</span>';
      } else {
        const rows = d.items.slice(0, 8).map(i =>
          `<div class="dl-gc-row"><span>${esc(i.kind)}</span>
           <span class="p">${esc(i.path)}</span>
           <span class="n">${esc(fmtBytes(i.freed))}</span></div>`).join('');
        const more = d.n_items > 8 ? `<div class="dl-gc-row"><span>…还有 ${d.n_items - 8} 项</span></div>` : '';
        if (box) box.innerHTML =
          `<div class="dl-gc-sum">${execute ? '已清理' : '可清理'} <b>${d.n_items}</b> 项 ·
            释放约 <b>${esc(d.freed_human)}</b>${execute ? '' : '（预览，未删除）'}</div>${rows}${more}`;
      }
      await loadDataLinkOverview();
    } catch (err) {
      if (box) box.innerHTML = `<span style="color:#c22a1e">操作失败：${esc(err.message)}</span>`;
    }
  }

  // ── 3. 只读数据浏览器 ──
  const dbState = { ready: false, root: '', tree: null, path: '', entries: [], filter: '', suffix: '', activeFile: '' };

  const dbBaseUrl = () => (document.getElementById('dbBase')?.value || '').trim().replace(/\/+$/, '');
  const dbToken = () => (document.getElementById('dbToken')?.value || '').trim();
  const dbSetStatus = (text, kind) => {
    const node = document.getElementById('dbStatus');
    if (!node) return;
    node.textContent = text;
    node.className = 'db-status' + (kind ? ' ' + kind : '');
  };

  async function dbFetch(path, opts) {
    const base = dbBaseUrl();
    if (!base) throw new Error('未填写接口地址');
    const headers = Object.assign({}, (opts && opts.headers) || {});
    const token = dbToken();
    if (token) headers['X-Data-Token'] = token;
    const res = await fetch(base + path, Object.assign({}, opts, { headers }));
    const text = await res.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (_) { data = { raw: text }; }
    if (!res.ok) {
      const detail = (data && (data.detail || data.error)) || res.statusText || '请求失败';
      throw new Error(typeof detail === 'string' ? detail : JSON.stringify(detail));
    }
    return data;
  }

  function dbRenderTree() {
    const box = document.getElementById('dbTree');
    if (!box) return;
    if (!dbState.tree) { box.innerHTML = '<div class="db-empty">连接后加载目录树</div>'; return; }
    const frag = document.createDocumentFragment();
    const walk = (node, depth) => {
      const row = document.createElement('div');
      row.className = 'db-node' + (node.path === dbState.path ? ' active' : '');
      row.style.paddingLeft = (8 + depth * 13) + 'px';
      row.title = node.path || node.name;
      row.innerHTML = `<span class="caret">${node.type === 'dir' ? '▸' : ''}</span>
        <span class="ico">${node.type === 'dir' ? '📁' : '📄'}</span>
        <span class="label"></span>`;
      row.querySelector('.label').textContent = node.name;
      row.addEventListener('click', () => {
        if (node.type === 'dir') dbOpenDir(node.path);
        else { dbOpenDir(node.path.split('/').slice(0, -1).join('/')); dbPreviewFile(node.path); }
      });
      frag.appendChild(row);
      if (node.type === 'dir' && Array.isArray(node.children) && depth < 3) {
        node.children.filter(c => c.type === 'dir').forEach(c => walk(c, depth + 1));
      }
    };
    if (dbState.tree.tree) walk(dbState.tree.tree, 0);
    box.innerHTML = '';
    box.appendChild(frag);
  }

  function dbRenderList() {
    const box = document.getElementById('dbList');
    if (!box) return;
    const kw = dbState.filter.trim().toLowerCase();
    const rows = dbState.entries.filter(e => !kw || e.name.toLowerCase().includes(kw));
    if (!rows.length) { box.innerHTML = '<div class="db-empty">该目录无可显示内容</div>'; return; }
    const frag = document.createDocumentFragment();
    rows.slice(0, 500).forEach(entry => {
      const row = document.createElement('div');
      row.className = 'db-row' + (entry.name === dbState.activeFile ? ' active' : '');
      row.innerHTML = `<span class="ico">${entry.type === 'dir' ? '📁' : '📄'}</span>
        <span class="name"></span><span class="size">${entry.type === 'file' ? fmtBytes(entry.bytes) : ''}</span>`;
      row.querySelector('.name').textContent = entry.name;
      row.addEventListener('click', () => {
        const child = dbState.path ? `${dbState.path}/${entry.name}` : entry.name;
        if (entry.type === 'dir') dbOpenDir(child);
        else { dbState.activeFile = entry.name; dbRenderList(); dbPreviewFile(child); }
      });
      frag.appendChild(row);
    });
    box.innerHTML = '';
    box.appendChild(frag);
  }

  async function dbOpenDir(path) {
    const root = dbState.root || (dbState.tree && dbState.tree.root);
    if (!root) return;
    dbState.path = path || '';
    dbState.activeFile = '';
    dbState.filter = '';
    const filterInput = document.getElementById('dbFilter');
    if (filterInput) filterInput.value = '';
    document.getElementById('dbCrumb').textContent = `${root}/${dbState.path}` || root;
    dbSetStatus('读取中…');
    try {
      const qs = new URLSearchParams({ limit: '300' });
      if (dbState.suffix) qs.set('suffix', dbState.suffix);
      const data = await dbFetch(`/api/data/list/${encodeURI(root + (path ? '/' + path : ''))}?${qs}`);
      dbState.entries = data.entries || [];
      dbRenderList();
      dbRenderTree();
      dbSetStatus(`已连接 · ${root}`, 'ok');
      document.getElementById('dbCount').textContent = `${data.count} 项${data.truncated ? '（已截断）' : ''}`;
    } catch (err) {
      dbSetStatus('读取失败：' + err.message, 'err');
      document.getElementById('dbList').innerHTML = `<div class="db-empty db-err">${esc(err.message)}</div>`;
    }
  }

  async function dbPreviewFile(path) {
    const root = dbState.root;
    const out = document.getElementById('dbPreview');
    const meta = document.getElementById('dbPreviewMeta');
    out.textContent = '读取中…';
    meta.textContent = '';
    try {
      const stat = await dbFetch(`/api/data/stat/${encodeURI(root + '/' + path)}`);
      const size = stat.bytes || 0;
      const headers = dbToken() ? { 'X-Data-Token': dbToken() } : {};
      if (size > 2 * 1024 * 1024) headers.Range = 'bytes=0-262143';
      const r = await fetch(`${dbBaseUrl()}/api/data/get/${encodeURI(root + '/' + path)}`, { headers });
      if (!r.ok && r.status !== 206) throw new Error(`HTTP ${r.status}`);
      let text = await r.text();
      meta.textContent = size > 2 * 1024 * 1024 ? `${fmtBytes(size)} · 仅预览前 256 KB` : fmtBytes(size);
      try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (_) {}
      out.textContent = text.length > 200000 ? text.slice(0, 200000) + '\n…（已截断显示）' : text;
    } catch (err) {
      out.textContent = '读取失败：' + err.message;
    }
  }

  async function dbConnect() {
    const base = dbBaseUrl();
    if (!base) { dbSetStatus('请先填写接口地址', 'err'); return; }
    dbSetStatus('连接中…');
    try {
      const health = await dbFetch('/api/data/healthz');
      const roots = (health.roots && Object.keys(health.roots)) || [];
      if (!roots.length) throw new Error('接口未暴露任何数据根');
      dbState.root = roots.includes('source') ? 'source' : roots[0];
      dbSetStatus(`已连接 · 根：${roots.join(', ')}`, 'ok');
      dbState.tree = await dbFetch(`/api/data/tree/${encodeURI(dbState.root)}?depth=2&limit=200`);
      dbState.ready = true;
      dbRenderTree();
      await dbOpenDir('');
    } catch (err) {
      dbSetStatus('连接失败：' + err.message, 'err');
      dbState.ready = false;
    }
  }

  // ── 事件绑定与定时刷新 ──
  function bindEvents() {
    document.addEventListener('click', (e) => {
      if (e.target.closest('#opsRefreshAll')) {
        refreshAll();
        return;
      }
      if (e.target.closest('#hsRoutineToggle')) {
        saveRoutineConfig({ enabled: !routine.status?.schedule?.enabled });
        return;
      }
      if (e.target.closest('#hsRoutineTrigger')) {
        fetch('/api/hotspot/routine/trigger', { method: 'POST' })
          .then(r => r.json())
          .then(d => {
            const note = document.getElementById('hsCtlNote');
            if (note) {
              note.textContent = d.ok ? '已提交，后台执行中…' : '提交失败';
              setTimeout(() => { note.textContent = ''; }, 4000);
            }
            setTimeout(() => { loadRoutine(); loadRoutineLogs(); }, 3500);
          })
          .catch(() => {});
        return;
      }
      if (e.target.closest('#hsCtlSave')) {
        saveRoutineConfig({
          minute: Number(document.getElementById('hsCtlMinute')?.value || 5),
          total: Number(document.getElementById('hsCtlTotal')?.value || 200),
          days: Number(document.getElementById('hsCtlDays')?.value || 1),
          trend_hour: Number(document.getElementById('hsCtlTrendHour')?.value ?? 4),
          ecom_hour: Number(document.getElementById('hsCtlEcomHour')?.value ?? 3),
        });
        return;
      }
      const tab = e.target.closest('#hsLogTabs button[data-src]');
      if (tab) {
        routine.logSource = tab.dataset.src;
        document.querySelectorAll('#hsLogTabs button').forEach(b =>
          b.classList.toggle('on', b.dataset.src === routine.logSource));
        renderRoutineLogs();
        return;
      }
      if (e.target.closest('#dlCfgSave')) { saveDataLinkConfig(); return; }
      if (e.target.closest('#dlCfgVerify')) { verifyDataLink(); return; }
      if (e.target.closest('#upTokenSave')) { saveUpstreamToken(false); return; }
      if (e.target.closest('#upTokenClear')) { saveUpstreamToken(true); return; }
      if (e.target.closest('#upTokenCheck')) { checkUpstreamToken(); return; }
      if (e.target.closest('#llmSave')) { saveLlm(); return; }
      if (e.target.closest('#llmCheck')) { checkLlm(); return; }
      if (e.target.closest('#llmClear')) { clearLlm(); return; }
      const gcBtn = e.target.closest('[data-dl-gc]');
      if (gcBtn) { runCacheClean(gcBtn.dataset.dlGc === 'run'); return; }
      const buildBtn = e.target.closest('[data-dl-build]');
      if (buildBtn) { triggerBuild(buildBtn.dataset.dlBuild); return; }
    });

    try {
      const savedBase = localStorage.getItem('dbBase') || '';
      const savedToken = localStorage.getItem('dbToken') || '';
      if (savedBase) document.getElementById('dbBase').value = savedBase;
      if (savedToken) document.getElementById('dbToken').value = savedToken;
    } catch (_) {}
    const baseInput = document.getElementById('dbBase');
    if (baseInput && !baseInput.value) baseInput.value = location.origin;

    document.getElementById('dbConnect')?.addEventListener('click', dbConnect);
    document.getElementById('dbRemember')?.addEventListener('click', () => {
      try {
        localStorage.setItem('dbBase', dbBaseUrl());
        localStorage.setItem('dbToken', dbToken());
        dbSetStatus('已记住到本浏览器', 'ok');
      } catch (_) { dbSetStatus('浏览器不支持本地存储', 'err'); }
    });
    document.getElementById('dbRefreshTree')?.addEventListener('click', () => { if (dbState.ready) dbConnect(); });
    document.getElementById('dbUp')?.addEventListener('click', () => {
      if (!dbState.path) return;
      dbOpenDir(dbState.path.split('/').slice(0, -1).join('/'));
    });
    document.getElementById('dbFilter')?.addEventListener('keydown', (e) => {
      if (e.key !== 'Enter') return;
      dbState.filter = e.target.value || '';
      dbRenderList();
    });
    document.getElementById('dbSuffix')?.addEventListener('change', (e) => {
      dbState.suffix = e.target.value || '';
      dbOpenDir(dbState.path);
    });
    document.getElementById('dbToken')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') dbConnect();
    });
  }

  async function refreshAll() {
    await Promise.all([
      loadRoutine(),
      loadRoutineLogs(),
      loadDataLinkConfig(),
      loadDataLinkOverview(),
      loadLlm(),
    ]);
  }

  bindEvents();
  refreshAll();
  setInterval(() => {
    loadRoutine();
    loadRoutineLogs();
  }, 20000);
  setInterval(() => {
    loadDataLinkOverview();
  }, 30000);
})();

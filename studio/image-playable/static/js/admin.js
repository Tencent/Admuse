// ============================================================
// admin.js · 管理员页脚本
// - 拉取 /api/auth/me,展示当前管理员
// - 拉取 /api/admin/users(带 status filter),渲染表格 + 统计卡
// - 提供 approve / reject / disable / enable / set_admin / delete / 修改密码
// ============================================================

(() => {
  const $ = (id) => document.getElementById(id);
  const tbody = $("user-tbody");
  const tabs  = document.querySelectorAll(".admin-tabs .tab");

  let currentStatus = ""; // 无注册体系：默认"全部"（pending 恒为空）
  let me = null;

  // 上次成功加载的数据签名(JSON string);相同则跳过 re-render,避免自动刷新的抖动
  let _lastUserSig = null;
  let _lastActivitySig = null;
  let _lastEventsSig = null;

  // 事件区状态
  let evState = { type: "", user_id: 0, days: 7, offset: 0, limit: 10, total: 0 };
  const EVENT_TYPE_LABEL = {
    page_view:      "页面访问",
    session_create: "新建会话",
    chat_send:      "发送消息",
    image_gen:      "生图",
    skill_run:      "Skill 执行",
    deliver:        "交付产物",
    share_view:     "分享浏览",
  };

  // 表格分页(每页固定 10 条)
  const PAGE_SIZE = 10;
  // 最活跃用户:客户端分页,一次拉取较大 top,再本地切片
  let topUsersAll = [];
  let topUsersPage = 0;
  // 知识库版本管理:客户端分页
  // 用户管理:服务端分页
  let usersOffset = 0;
  let usersTotal = 0;

  // ── HTTP 辅助 ──────────────────────────────────────────
  async function api(method, path, body) {
    const resp = await fetch(path, {
      method,
      headers: body ? { "Content-Type": "application/json" } : undefined,
      credentials: "same-origin",
      body: body ? JSON.stringify(body) : undefined,
    });
    if (resp.status === 401) {
      const next = encodeURIComponent(location.pathname + location.search);
      location.href = "/login.html?next=" + next;
      throw new Error("session expired");
    }
    let payload = null;
    try { payload = await resp.json(); } catch (_) { payload = null; }
    if (!resp.ok) {
      const detail = (payload && (payload.detail || payload.message)) || `HTTP ${resp.status}`;
      throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return payload;
  }

  function toast(text, level) {
    const el = $("toast");
    el.textContent = text;
    el.className = "toast-mini show " + (level || "");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.className = "toast-mini"; }, 2400);
  }

  function esc(s) {
    if (s === null || s === undefined) return "";
    return String(s).replace(/[&<>"']/g,
      (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function shortDate(s) {
    // 后端时间是 UTC ISO8601;这里换算成浏览器本地时区显示。
    if (!s) return "-";
    const t = Date.parse(s);
    if (!Number.isFinite(t)) return String(s).slice(0, 19).replace("T", " ");
    const d = new Date(t);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  }
  function fmtInt(n) {
    const v = Number(n || 0);
    return Number.isFinite(v) ? v.toLocaleString("en-US") : "0";
  }
  function fmtCost(n) {
    const v = Number(n || 0);
    return Number.isFinite(v) ? `¥${v.toFixed(6)}` : "¥0.000000";
  }
  function shortMonthDay(iso) {
    // "2026-08-20" -> "08-20"
    return iso && iso.length >= 10 ? iso.slice(5) : (iso || "");
  }
  function relTime(iso) {
    if (!iso) return { text: "从未活跃", cls: "stale", none: true };
    const t = Date.parse(iso);
    if (!Number.isFinite(t)) return { text: "-", cls: "stale" };
    const s = Math.max(0, Math.floor((Date.now() - t) / 1000));
    if (s < 60)         return { text: `${s} 秒前`,        cls: "hot" };
    if (s < 3600)       return { text: `${Math.floor(s/60)} 分钟前`,   cls: "hot" };
    if (s < 24*3600)    return { text: `${Math.floor(s/3600)} 小时前`, cls: "hot" };
    const d = Math.floor(s / 86400);
    if (d < 7)          return { text: `${d} 天前`, cls: "" };
    if (d < 30)         return { text: `${d} 天前`, cls: "stale" };
    return { text: `${Math.floor(d/30)} 月前`, cls: "stale" };
  }
  function lastActiveCell(iso) {
    const r = relTime(iso);
    if (r.none) return `<td class="last-active-cell none">从未活跃</td>`;
    return `<td class="last-active-cell">${shortDate(iso)}<span class="rel ${r.cls}">${r.text}</span></td>`;
  }

  // ── 渲染 ───────────────────────────────────────────────
  function renderStats(counts) {
    $("c-total").textContent    = counts.total ?? 0;
    $("c-pending").textContent  = counts.pending ?? 0;
    $("c-approved").textContent = counts.approved ?? 0;
    $("c-rejected").textContent = counts.rejected ?? 0;
    $("c-disabled").textContent = counts.disabled ?? 0;
    $("c-admins").textContent   = counts.admins ?? 0;
  }

  function renderRows(items) {
    if (!items || items.length === 0) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-hint">没有匹配的用户</td></tr>`;
      return;
    }
    const html = items.map((u) => {
      const isSelf = me && u.id === me.id;
      const approverLabel = u.approved_by_name
        ? esc(u.approved_by_name)
        : (u.approved_by ? `#${u.approved_by}` : "");
      return `<tr data-uid="${u.id}">
        <td>${u.id}</td>
        <td>
          <span class="name">${esc(u.username)}</span>
          ${u.is_admin ? `<span class="badge-admin">ADMIN</span>` : ""}
          ${isSelf ? `<span class="badge-admin" style="background:rgba(33,212,164,0.12);color:var(--accent-2);border-color:rgba(33,212,164,0.35);">你</span>` : ""}
        </td>
        <td><span class="badge-status ${u.status}">${u.status}</span></td>
        ${lastActiveCell(u.last_active_at)}
        <td>${shortDate(u.created_at)}</td>
        <td>${shortDate(u.approved_at)}${approverLabel ? `<div style="font-size:11px;color:var(--muted);">by ${approverLabel}</div>` : ""}</td>
        <td style="max-width:220px;">${esc(u.note || "")}</td>
        <td class="actions">${actionButtons(u, isSelf)}</td>
      </tr>`;
    }).join("");
    tbody.innerHTML = html;
  }

  function actionButtons(u, isSelf) {
    const btns = [];
    if (u.status === "pending") {
      btns.push(`<button class="btn small" data-act="approve">批准</button>`);
      btns.push(`<button class="btn danger small" data-act="reject">拒绝</button>`);
    } else if (u.status === "approved") {
      if (!isSelf) {
        btns.push(`<button class="btn warn small" data-act="disable">禁用</button>`);
      }
      if (u.is_admin) {
        if (!isSelf) btns.push(`<button class="btn ghost small" data-act="unset_admin">取消管理员</button>`);
      } else {
        btns.push(`<button class="btn ghost small" data-act="set_admin">设为管理员</button>`);
      }
    } else if (u.status === "disabled" || u.status === "rejected") {
      btns.push(`<button class="btn small" data-act="enable">启用</button>`);
    }
    if (!isSelf) {
      btns.push(`<button class="btn ghost small" data-act="delete" style="color:var(--danger);border-color:rgba(255,107,120,0.4);">删除</button>`);
    }
    return btns.join(" ");
  }

  // ── 活跃度面板 ──────────────────────────────────────────
  async function loadActivity(opts = {}) {
    const bg = !!opts.background;
    const hadData = _lastActivitySig !== null;
    // 首次加载时展示"加载中"占位符;后台刷新不动 DOM
    if (!hadData && !bg) {
      $("dau-chart").innerHTML = `<div class="empty-hint" style="grid-column:1/-1;">加载中…</div>`;
      $("token-chart").innerHTML = `<div class="empty-hint" style="grid-column:1/-1;">加载中…</div>`;
      $("cost-chart").innerHTML = `<div class="empty-hint" style="grid-column:1/-1;">加载中…</div>`;
      $("top-users-tbody").innerHTML = `<tr><td colspan="5" class="empty-hint">加载中…</td></tr>`;
    }
    try {
      const r = await api("GET", "/api/admin/stats/activity?days=30&top=100");
      // 用有意义的字段生成签名,避免 generated_at 每次都变
      const sig = JSON.stringify({
        today: r.today,
        wau_7d: r.wau_7d,
        mau_30d: r.mau_30d,
        series: r.series,
        top_users: r.top_users,
        tz: r.local_tz_offset_hours,
        window_days: r.window_days,
      });
      if (sig === _lastActivitySig) return;   // 无变化,不 re-render
      _lastActivitySig = sig;
      renderActivity(r);
    } catch (e) {
      if (bg) return;                          // 后台刷新失败:静默,不打扰用户
      if (!hadData) {
        $("a-dau-today").textContent = "-";
        $("a-wau").textContent       = "-";
        $("a-mau").textContent       = "-";
        $("a-hits-today").textContent= "-";
        $("dau-chart").innerHTML = `<div class="empty-hint" style="color:var(--danger);grid-column:1/-1;">加载失败: ${esc(e.message || e)}</div>`;
        $("token-chart").innerHTML = `<div class="empty-hint" style="color:var(--danger);grid-column:1/-1;">加载失败</div>`;
        $("cost-chart").innerHTML = `<div class="empty-hint" style="color:var(--danger);grid-column:1/-1;">加载失败</div>`;
        $("top-users-tbody").innerHTML = `<tr><td colspan="5" class="empty-hint" style="color:var(--danger);">加载失败</td></tr>`;
      } else {
        toast(String(e.message || e), "err");
      }
    }
  }

  function renderActivity(r) {
    const today = r.today || {};
    $("a-dau-today").textContent  = String(today.dau ?? 0);
    $("a-dau-date").textContent   = today.date || "-";
    $("a-wau").textContent        = String(r.wau_7d ?? 0);
    $("a-mau").textContent        = String(r.mau_30d ?? 0);
    $("a-hits-today").textContent = Number(today.requests || 0).toLocaleString();
    if (typeof r.local_tz_offset_hours === "number") {
      $("activity-sub").textContent = `最近 ${r.window_days || 30} 天 · 本地时区 UTC${r.local_tz_offset_hours >= 0 ? "+" : ""}${r.local_tz_offset_hours}`;
    }
    renderDauChart(r.series || []);
    renderTokenChart(r.series || []);
    renderCostChart(r.series || []);
    renderTopUsers(r.top_users || []);
  }

  function renderDauChart(series) {
    const el = $("dau-chart");
    if (!series.length) {
      el.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:40px 0;">暂无活跃数据</div>`;
      return;
    }
    const maxDau = series.reduce((m, s) => Math.max(m, s.dau || 0), 0) || 1;
    const maxReq = series.reduce((m, s) => Math.max(m, s.requests || 0), 0) || 1;
    const n = series.length;

    // SVG 内部固定视图坐标 + preserveAspectRatio=none 拉伸到容器
    const W = 720, H = 180;
    const PAD_L = 14, PAD_R = 14, PAD_T = 18, PAD_B = 24;
    const chartW = W - PAD_L - PAD_R;
    const chartH = H - PAD_T - PAD_B;
    const step = n > 1 ? chartW / (n - 1) : 0;
    const xAt  = (i) => PAD_L + i * step;
    const yDau = (v) => PAD_T + chartH - (v / maxDau) * chartH;
    const yReq = (v) => PAD_T + chartH - (v / maxReq) * chartH;

    const dauPath = series.map((s, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yDau(s.dau || 0).toFixed(1)}`).join(" ");
    const reqPath = series.map((s, i) => `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yReq(s.requests || 0).toFixed(1)}`).join(" ");
    const dauArea = dauPath + ` L${xAt(n - 1).toFixed(1)},${(PAD_T + chartH).toFixed(1)} L${xAt(0).toFixed(1)},${(PAD_T + chartH).toFixed(1)} Z`;

    const grid = [0.25, 0.5, 0.75, 1].map((f) => {
      const y = (PAD_T + chartH * (1 - f)).toFixed(1);
      return `<line x1="${PAD_L}" x2="${W - PAD_R}" y1="${y}" y2="${y}" stroke="rgba(255,255,255,0.05)" stroke-dasharray="2 3"/>`;
    }).join("");

    // 每个 DAU 点:一个可见小圆 + 一个透明大 hitbox(方便鼠标 hover)
    // 数值不再常驻显示,由 hover 事件驱动的 HTML 浮层展示
    // hitbox 宽度取 step 或最小 24px,让稀疏的图也容易命中
    const hitHalf = Math.max(12, step / 2);
    const dots = series.map((s, i) => {
      const x  = xAt(i).toFixed(1);
      const yD = yDau(s.dau || 0).toFixed(1);
      return `<g class="dau-pt" data-idx="${i}">
        <rect class="hit" x="${(xAt(i) - hitHalf).toFixed(1)}" y="${PAD_T}" width="${(hitHalf * 2).toFixed(1)}" height="${chartH}" fill="transparent"/>
        <circle class="dot" cx="${x}" cy="${yD}" r="3.2" fill="var(--accent)" stroke="rgba(6,9,15,0.95)" stroke-width="1.4"/>
      </g>`;
    }).join("");

    const labelStep = n <= 15 ? 1 : Math.ceil(n / 12);
    const xLabels = series.map((s, i) => {
      if (i !== 0 && i !== n - 1 && i % labelStep !== 0) return "";
      return `<text x="${xAt(i).toFixed(1)}" y="${H - 6}" fill="var(--muted)" font-size="9.5" text-anchor="middle">${esc(shortMonthDay(s.date))}</text>`;
    }).join("");

    el.innerHTML = `<svg class="dau-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <linearGradient id="dau-fill" x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stop-color="#4d8dff" stop-opacity="0.35"/>
          <stop offset="1" stop-color="#4d8dff" stop-opacity="0"/>
        </linearGradient>
      </defs>
      ${grid}
      <path d="${dauArea}" fill="url(#dau-fill)"/>
      <path d="${reqPath}" fill="none" stroke="rgba(33,212,164,0.55)" stroke-width="1.3" stroke-dasharray="4 3"/>
      <path d="${dauPath}" fill="none" stroke="var(--accent)" stroke-width="2"/>
      ${dots}
      ${xLabels}
    </svg>
    <div class="dau-tooltip" id="dau-tooltip" hidden></div>`;

    // ── hover 交互:显示 HTML 浮层,含日期 + DAU + 请求数 ─────
    const tooltip = $("dau-tooltip");
    const svg = el.querySelector(".dau-svg");
    svg.addEventListener("mousemove", (ev) => {
      const g = ev.target.closest(".dau-pt");
      if (!g) { tooltip.hidden = true; return; }
      const idx = Number(g.dataset.idx);
      const s = series[idx];
      if (!s) return;
      tooltip.innerHTML = `<div class="tt-date">${esc(s.date)}</div>
        <div class="tt-line"><span class="tt-k">DAU</span><b class="tt-vd">${s.dau || 0}</b></div>
        <div class="tt-line"><span class="tt-k">请求</span><b class="tt-vr">${Number(s.requests || 0).toLocaleString()}</b></div>`;
      tooltip.hidden = false;
      const rect = el.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      // 靠近右边界时把浮层放到光标左侧,避免溢出
      const tw = tooltip.offsetWidth || 130;
      const th = tooltip.offsetHeight || 60;
      const left = (x + tw + 16 > rect.width) ? Math.max(4, x - tw - 12) : x + 12;
      const top  = (y - th - 8 < 0) ? Math.min(rect.height - th - 4, y + 16) : y - th - 8;
      tooltip.style.left = left + "px";
      tooltip.style.top  = top + "px";
    });
    svg.addEventListener("mouseleave", () => { tooltip.hidden = true; });
  }

  function renderTokenChart(series) {
    const el = $("token-chart");
    if (!series || !series.length) {
      el.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:30px 0;">暂无 token 用量</div>`;
      return;
    }
    const W = 720, H = 170;
    const PAD_L = 14, PAD_R = 14, PAD_T = 16, PAD_B = 24;
    const chartW = W - PAD_L - PAD_R, chartH = H - PAD_T - PAD_B;
    const n = series.length;
    const step = n > 1 ? chartW / (n - 1) : 0;
    const xAt = (i) => PAD_L + i * step;
    const maxV = Math.max(1, ...series.map((x) => Math.max(
      Number(x.total_tokens || 0), Number(x.input_tokens || 0), Number(x.output_tokens || 0))));
    const yAt = (v) => PAD_T + chartH - (Number(v || 0) / maxV) * chartH;
    const path = (key) => series.map((x, i) =>
      `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(x[key]).toFixed(1)}`).join(" ");
    const grid = [0.25, 0.5, 0.75, 1].map((f) => {
      const y = (PAD_T + chartH * (1 - f)).toFixed(1);
      return `<line x1="${PAD_L}" x2="${W - PAD_R}" y1="${y}" y2="${y}" stroke="rgba(255,255,255,0.05)" stroke-dasharray="2 3"/>`;
    }).join("");
    const hitHalf = Math.max(12, step / 2);
    const dots = series.map((x, i) => {
      const px = xAt(i).toFixed(1);
      return `<g class="usage-pt" data-idx="${i}">
        <rect x="${(xAt(i) - hitHalf).toFixed(1)}" y="${PAD_T}" width="${(hitHalf * 2).toFixed(1)}" height="${chartH}" fill="transparent"/>
        <circle cx="${px}" cy="${yAt(x.total_tokens).toFixed(1)}" r="3" fill="var(--accent)" stroke="rgba(6,9,15,0.95)" stroke-width="1.2"/>
      </g>`;
    }).join("");
    const labelStep = n <= 15 ? 1 : Math.ceil(n / 12);
    const xLabels = series.map((x, i) => {
      if (i !== 0 && i !== n - 1 && i % labelStep !== 0) return "";
      return `<text x="${xAt(i).toFixed(1)}" y="${H - 6}" fill="var(--muted)" font-size="9.5" text-anchor="middle">${esc(shortMonthDay(x.date))}</text>`;
    }).join("");
    el.innerHTML = `<svg class="dau-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
      ${grid}
      <path d="${path("input_tokens")}" fill="none" stroke="rgba(33,212,164,0.65)" stroke-width="1.3" stroke-dasharray="4 3"/>
      <path d="${path("output_tokens")}" fill="none" stroke="rgba(255,174,72,0.75)" stroke-width="1.3" stroke-dasharray="4 3"/>
      <path d="${path("total_tokens")}" fill="none" stroke="var(--accent)" stroke-width="2"/>
      ${dots}${xLabels}
    </svg><div class="dau-tooltip" id="token-tooltip" hidden></div>`;
    const tooltip = $("token-tooltip");
    const svg = el.querySelector(".dau-svg");
    svg.addEventListener("mousemove", (ev) => {
      const g = ev.target.closest(".usage-pt");
      if (!g) { tooltip.hidden = true; return; }
      const x = series[Number(g.dataset.idx)];
      if (!x) return;
      tooltip.innerHTML = `<div class="tt-date">${esc(x.date)}</div>
        <div class="tt-line"><span class="tt-k">总 Token</span><b class="tt-vd">${fmtInt(x.total_tokens)}</b></div>
        <div class="tt-line"><span class="tt-k">输入</span><b class="tt-vd">${fmtInt(x.input_tokens)}</b></div>
        <div class="tt-line"><span class="tt-k">输出</span><b class="tt-vr">${fmtInt(x.output_tokens)}</b></div>`;
      tooltip.hidden = false;
      const rect = el.getBoundingClientRect();
      const px = ev.clientX - rect.left, py = ev.clientY - rect.top;
      const tw = tooltip.offsetWidth || 150, th = tooltip.offsetHeight || 80;
      tooltip.style.left = ((px + tw + 16 > rect.width) ? Math.max(4, px - tw - 12) : px + 12) + "px";
      tooltip.style.top = ((py - th - 8 < 0) ? Math.min(rect.height - th - 4, py + 16) : py - th - 8) + "px";
    });
    svg.addEventListener("mouseleave", () => { tooltip.hidden = true; });
  }

  function renderCostChart(series) {
    const el = $("cost-chart");
    if (!series || !series.length) {
      el.innerHTML = `<div class="empty-hint" style="grid-column:1/-1;text-align:center;padding:30px 0;">暂无费用数据</div>`;
      return;
    }
    const W = 720, H = 150;
    const PAD_L = 14, PAD_R = 14, PAD_T = 16, PAD_B = 24;
    const chartW = W - PAD_L - PAD_R, chartH = H - PAD_T - PAD_B;
    const n = series.length;
    const step = n > 1 ? chartW / (n - 1) : 0;
    const xAt = (i) => PAD_L + i * step;
    const maxV = Math.max(0.000001, ...series.map((x) => Number(x.cost_cny || x.cost_usd || 0)));
    const yAt = (v) => PAD_T + chartH - (Number(v || 0) / maxV) * chartH;
    const path = series.map((x, i) =>
      `${i === 0 ? "M" : "L"}${xAt(i).toFixed(1)},${yAt(x.cost_cny ?? x.cost_usd).toFixed(1)}`).join(" ");
    const grid = [0.25, 0.5, 0.75, 1].map((f) => {
      const y = (PAD_T + chartH * (1 - f)).toFixed(1);
      return `<line x1="${PAD_L}" x2="${W - PAD_R}" y1="${y}" y2="${y}" stroke="rgba(255,255,255,0.05)" stroke-dasharray="2 3"/>`;
    }).join("");
    const hitHalf = Math.max(12, step / 2);
    const dots = series.map((x, i) => `<g class="cost-pt" data-idx="${i}">
      <rect x="${(xAt(i) - hitHalf).toFixed(1)}" y="${PAD_T}" width="${(hitHalf * 2).toFixed(1)}" height="${chartH}" fill="transparent"/>
      <circle cx="${xAt(i).toFixed(1)}" cy="${yAt(x.cost_cny ?? x.cost_usd).toFixed(1)}" r="3" fill="#21d4a4" stroke="rgba(6,9,15,0.95)" stroke-width="1.2"/>
    </g>`).join("");
    const labelStep = n <= 15 ? 1 : Math.ceil(n / 12);
    const xLabels = series.map((x, i) => {
      if (i !== 0 && i !== n - 1 && i % labelStep !== 0) return "";
      return `<text x="${xAt(i).toFixed(1)}" y="${H - 6}" fill="var(--muted)" font-size="9.5" text-anchor="middle">${esc(shortMonthDay(x.date))}</text>`;
    }).join("");
    el.innerHTML = `<svg class="dau-svg" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">
      ${grid}
      <path d="${path}" fill="none" stroke="#21d4a4" stroke-width="2"/>
      ${dots}${xLabels}
    </svg><div class="dau-tooltip" id="cost-tooltip" hidden></div>`;
    const tooltip = $("cost-tooltip");
    const svg = el.querySelector(".dau-svg");
    svg.addEventListener("mousemove", (ev) => {
      const g = ev.target.closest(".cost-pt");
      if (!g) { tooltip.hidden = true; return; }
      const x = series[Number(g.dataset.idx)];
      if (!x) return;
      const status = x.cost_complete ? "完整" : `部分（${fmtInt(x.cost_unavailable_calls)} 次缺价）`;
      tooltip.innerHTML = `<div class="tt-date">${esc(x.date)}</div>
        <div class="tt-line"><span class="tt-k">费用</span><b class="tt-vr">${fmtCost(x.cost_cny ?? x.cost_usd)}</b></div>
        <div class="tt-line"><span class="tt-k">费用完整性</span><b class="tt-vd">${status}</b></div>`;
      tooltip.hidden = false;
      const rect = el.getBoundingClientRect();
      const px = ev.clientX - rect.left, py = ev.clientY - rect.top;
      const tw = tooltip.offsetWidth || 150, th = tooltip.offsetHeight || 70;
      tooltip.style.left = ((px + tw + 16 > rect.width) ? Math.max(4, px - tw - 12) : px + 12) + "px";
      tooltip.style.top = ((py - th - 8 < 0) ? Math.min(rect.height - th - 4, py + 16) : py - th - 8) + "px";
    });
    svg.addEventListener("mouseleave", () => { tooltip.hidden = true; });
  }

  function renderTopUsers(items) {
    topUsersAll = items || [];
    const totalPages = Math.max(1, Math.ceil(topUsersAll.length / PAGE_SIZE));
    if (topUsersPage >= totalPages) topUsersPage = totalPages - 1;
    if (topUsersPage < 0) topUsersPage = 0;
    renderTopUsersPage();
  }

  function renderTopUsersPage() {
    const tb = $("top-users-tbody");
    if (!topUsersAll.length) {
      tb.innerHTML = `<tr><td colspan="5" class="empty-hint">窗口内暂无活跃用户</td></tr>`;
      updateTopUsersPager();
      return;
    }
    const start = topUsersPage * PAGE_SIZE;
    const slice = topUsersAll.slice(start, start + PAGE_SIZE);
    tb.innerHTML = slice.map((u) => `
      <tr>
        <td><span class="name">${esc(u.username)}</span>${u.is_admin ? '<span class="chip-role-admin">ADMIN</span>' : ""}</td>
        <td><span class="badge-status ${u.status}">${esc(u.status || "-")}</span></td>
        <td><b style="color:var(--accent);">${u.days_active}</b> <span style="color:var(--muted);font-size:11px;">/ 30 天</span></td>
        <td>${Number(u.total_hits || 0).toLocaleString()}</td>
        ${lastActiveCell(u.last_active_at)}
      </tr>
    `).join("");
    updateTopUsersPager();
  }

  function updateTopUsersPager() {
    const total = topUsersAll.length;
    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    const cur = Math.min(topUsersPage + 1, totalPages);
    if ($("tu-page-info")) $("tu-page-info").textContent = `第 ${cur} / ${totalPages} 页 · 共 ${total} 人`;
    if ($("tu-prev")) $("tu-prev").disabled = topUsersPage <= 0;
    if ($("tu-next")) $("tu-next").disabled = topUsersPage >= totalPages - 1;
  }

  // ── 用户消费区 ─────────────────────────────────────────
  let usageState = { preset: "6m", granularity: "month", from: "", to: "", data: null };
  let _lastUsageSig = null;
  const usageExpanded = new Set();

  function fmtCny(n) {
    const v = Number(n || 0);
    if (!Number.isFinite(v)) return "¥0.00";
    if (v >= 1000) return `¥${v.toFixed(1)}`;
    if (v >= 1) return `¥${v.toFixed(2)}`;
    return `¥${v.toFixed(4)}`;
  }
  function fmtCompact(n) {
    const v = Number(n || 0);
    if (!Number.isFinite(v)) return "0";
    if (v >= 1e8) return (v / 1e8).toFixed(2) + "亿";
    if (v >= 1e4) return (v / 1e4).toFixed(1) + "万";
    return fmtInt(v);
  }
  function ymd(d) {
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  }
  function addMonths(d, n) {
    const x = new Date(d.getFullYear(), d.getMonth() + n, 1);
    return x;
  }
  function usageRange() {
    const today = new Date();
    const first = new Date(today.getFullYear(), today.getMonth(), 1);
    let from, to;
    switch (usageState.preset) {
      case "this_month": from = first; to = today; break;
      case "last_month":
        from = addMonths(first, -1);
        to = new Date(first.getFullYear(), first.getMonth(), 0);
        break;
      case "3m": from = addMonths(first, -2); to = today; break;
      case "year": from = new Date(today.getFullYear(), 0, 1); to = today; break;
      case "custom":
        return {
          from: $("usage-from").value || ymd(addMonths(first, -5)),
          to: $("usage-to").value || ymd(today),
        };
      case "6m":
      default: from = addMonths(first, -5); to = today; break;
    }
    return { from: ymd(from), to: ymd(to) };
  }
  function syncUsageControls() {
    const custom = usageState.preset === "custom";
    $("usage-custom").hidden = !custom;
    const r = usageRange();
    if (r.from) $("usage-from").value = r.from;
    if (r.to) $("usage-to").value = r.to;
  }
  async function loadUsage(opts = {}) {
    const bg = !!(opts && opts.background);
    const range = usageRange();
    usageState.from = range.from;
    usageState.to = range.to;
    const qs = new URLSearchParams({
      from: range.from, to: range.to, granularity: usageState.granularity,
    });
    try {
      const r = await api("GET", "/api/admin/stats/usage?" + qs.toString());
      const sig = JSON.stringify({
        from: r.from, to: r.to, granularity: r.granularity,
        totals: r.totals, period_totals: r.period_totals, users: r.users,
      });
      if (sig === _lastUsageSig) return;
      _lastUsageSig = sig;
      renderUsage(r);
    } catch (e) {
      if (bg) return;
      $("usage-user-tbody").innerHTML =
        `<tr><td colspan="9" class="empty-hint" style="color:var(--danger);">加载失败: ${esc(e.message || e)}</td></tr>`;
      $("usage-period-tbody").innerHTML =
        `<tr><td colspan="7" class="empty-hint" style="color:var(--danger);">加载失败</td></tr>`;
      $("usage-hint").textContent = "加载失败";
    }
  }
  function usageCostCell(b) {
    const calls = Number(b.calls || 0);
    const complete = !!b.cost_complete;
    const text = fmtCny(b.cost_cny) + (calls && !complete ? "*" : "");
    const title = calls
      ? (complete ? "费用完整：所有调用都有价格" : `费用不完整：${fmtInt(b.cost_unavailable_calls)} 次调用缺少价格`)
      : "无模型调用";
    return `<span title="${esc(title)}">${text}</span>`;
  }
  function renderUsage(r) {
    usageState.data = r;
    const t = r.totals || {};
    $("u-cost").textContent = fmtCny(t.cost_cny) + (t.calls && !t.cost_complete ? "*" : "");
    $("u-cost-foot").textContent = `USD $${Number(t.cost_usd || 0).toFixed(4)} · ${t.cost_complete ? "价格完整" : `${fmtInt(t.cost_unavailable_calls)} 次缺价`}`;
    $("u-tokens").textContent = fmtCompact(t.total_tokens);
    $("u-token-foot").textContent = `输入 ${fmtCompact(t.input_tokens)} / 输出 ${fmtCompact(t.output_tokens)}`;
    $("u-sessions").textContent = `${fmtInt(t.sessions_created)} / ${fmtInt(t.sessions_active)}`;
    $("u-requests").textContent = `${fmtInt(t.chat_requests)} / ${fmtInt(t.calls)}`;
    $("usage-hint").textContent = `${r.from} ~ ${r.to} · ${r.periods.length} 个时段 · ${r.users.length} 位用户`;
    $("usage-range-label").textContent = `${r.from} ~ ${r.to}`;
    $("usage-period-label").textContent =
      r.granularity === "day" ? "按日" : "按月";

    const pt = r.period_totals || [];
    $("usage-period-tbody").innerHTML = pt.length ? pt.map((p) => `
      <tr>
        <td>${esc(p.period)}</td>
        <td>${fmtInt(p.users)}</td>
        <td>${fmtInt(p.sessions_created)} / ${fmtInt(p.sessions_active)}</td>
        <td>${fmtInt(p.chat_requests)}</td>
        <td>${fmtInt(p.calls)}</td>
        <td title="输入 ${fmtInt(p.input_tokens)} / 输出 ${fmtInt(p.output_tokens)} / 缓存读 ${fmtInt(p.cache_read_tokens)}">${fmtInt(p.total_tokens)}</td>
        <td style="text-align:right;">${usageCostCell(p)}</td>
      </tr>`).join("")
      : `<tr><td colspan="7" class="empty-hint">该时段没有用量</td></tr>`;

    const users = r.users || [];
    if (!users.length) {
      $("usage-user-tbody").innerHTML = `<tr><td colspan="9" class="empty-hint">该时段没有用户用量</td></tr>`;
      return;
    }
    $("usage-user-tbody").innerHTML = users.map((u) => {
      const key = u.user_key || u.username;
      const tot = u.totals || {};
      const open = usageExpanded.has(key);
      const status = u.status
        ? `<span class="badge-status ${esc(u.status)}">${esc(u.status)}</span>`
        : `<span class="dim">-</span>`;
      const admin = u.is_admin ? `<span class="badge-admin">ADMIN</span>` : "";
      const row = `<tr class="usage-user-row" data-user="${esc(key)}" style="cursor:pointer;">
        <td><span class="name">${esc(u.username || key)}</span> ${admin}</td>
        <td>${status}</td>
        <td>${fmtInt(tot.sessions_created)} / ${fmtInt(tot.sessions_active)}</td>
        <td>${fmtInt(tot.chat_requests)}</td>
        <td>${fmtInt(tot.calls)}</td>
        <td>${fmtInt(tot.input_tokens)}</td>
        <td>${fmtInt(tot.output_tokens)}</td>
        <td title="缓存读 ${fmtInt(tot.cache_read_tokens)}">${fmtInt(tot.total_tokens)}</td>
        <td style="text-align:right;">${usageCostCell(tot)}</td>
      </tr>`;
      if (!open) return row;
      const periods = r.periods || [];
      const detailRows = periods.map((p) => {
        const b = (u.periods || {})[p] || {};
        const touched = ["sessions_created", "sessions_active", "chat_requests", "calls"]
          .some((k) => Number(b[k] || 0) > 0);
        if (!touched) return "";
        return `<tr>
          <td>${esc(p)}</td>
          <td>${fmtInt(b.sessions_created)} / ${fmtInt(b.sessions_active)}</td>
          <td>${fmtInt(b.chat_requests)}</td>
          <td>${fmtInt(b.calls)}</td>
          <td>${fmtInt(b.total_tokens)}</td>
          <td style="text-align:right;">${usageCostCell(b)}</td>
        </tr>`;
      }).join("");
      const detail = `<tr class="usage-detail-row" data-for="${esc(key)}">
        <td colspan="9" style="padding:0 0 8px 18px;">
          <table class="user-table usage-subtable">
            <thead><tr>
              <th style="width:110px;">时段</th>
              <th style="width:130px;">会话(新建/活跃)</th>
              <th style="width:90px;">请求数</th>
              <th style="width:90px;">模型调用</th>
              <th style="width:120px;">总 Token</th>
              <th style="text-align:right;">金额</th>
            </tr></thead>
            <tbody>${detailRows || `<tr><td colspan="6" class="empty-hint">该用户没有分时段用量</td></tr>`}</tbody>
          </table>
        </td>
      </tr>`;
      return row + detail;
    }).join("");
  }

  $("usage-user-tbody").addEventListener("click", (ev) => {
    const row = ev.target.closest("tr.usage-user-row");
    if (!row) return;
    const key = row.dataset.user;
    if (usageExpanded.has(key)) usageExpanded.delete(key);
    else usageExpanded.add(key);
    if (usageState.data) renderUsage(usageState.data);
  });
  $("usage-preset").addEventListener("change", () => {
    usageState.preset = $("usage-preset").value;
    syncUsageControls();
    if (usageState.preset !== "custom") loadUsage();
  });
  $("usage-gran").addEventListener("change", () => {
    usageState.granularity = $("usage-gran").value;
    loadUsage();
  });
  $("usage-refresh").addEventListener("click", () => loadUsage());

  // ── 行为事件区 ─────────────────────────────────────────
  function evParamsQS() {
    const p = new URLSearchParams();
    if (evState.type)    p.set("type", evState.type);
    if (evState.user_id) p.set("user_id", String(evState.user_id));
    p.set("days",   String(evState.days));
    p.set("limit",  String(evState.limit));
    p.set("offset", String(evState.offset));
    return p.toString();
  }

  async function loadEvents(opts = {}) {
    const bg = !!opts.background;
    const hadData = _lastEventsSig !== null;
    const tb = $("event-tbody");
    if (!hadData && !bg) {
      tb.innerHTML = `<tr><td colspan="5" class="empty-hint">加载中…</td></tr>`;
    }
    try {
      const r = await api("GET", "/api/admin/events?" + evParamsQS());
      // 更新分页 total(即便签名不变,分页 UI 也可能要 disable/enable)
      evState.total = r.total || 0;
      const sig = JSON.stringify({
        counts_by_type: r.counts_by_type,
        counts_by_user: r.counts_by_user,
        items: r.items,
        total: r.total,
        window_days: r.window_days,
      });
      if (sig === _lastEventsSig) {
        updateEventPager();
        return;
      }
      _lastEventsSig = sig;
      renderEventsPanel(r);
    } catch (e) {
      if (bg) return;
      if (!hadData) {
        tb.innerHTML = `<tr><td colspan="5" class="empty-hint" style="color:var(--danger);">加载失败: ${esc(e.message || e)}</td></tr>`;
      } else {
        toast(String(e.message || e), "err");
      }
    }
  }

  function renderEventsPanel(r) {
    // 概览
    const c = r.counts_by_type || {};
    $("e-total").textContent = String(c.total || 0);
    $("e-cv").textContent    = String(c.chat_send || 0);
    $("e-rg").textContent    = String(c.image_gen || 0);
    if ($("e-pv")) $("e-pv").textContent = String(c.page_view || 0);
    $("e-window-label").textContent = `最近 ${r.window_days || evState.days} 天`;

    // 用户下拉:根据窗口内出现过的用户填充,保留当前选择
    const sel = $("e-user");
    const prev = String(evState.user_id || 0);
    const seenIds = new Set();
    const opts = [`<option value="0">全部用户</option>`];
    (r.counts_by_user || []).forEach((u) => {
      if (seenIds.has(u.user_id)) return;
      seenIds.add(u.user_id);
      const total = (u.chat_sends || 0) + (u.image_gens || 0) + (u.skill_runs || 0);
      opts.push(`<option value="${u.user_id}">${esc(u.username)} (${total})</option>`);
    });
    sel.innerHTML = opts.join("");
    // 若之前选中的用户在新的窗口里没出现,补一个占位选项,防止选择丢失
    if (prev !== "0" && !seenIds.has(Number(prev))) {
      const opt = document.createElement("option");
      opt.value = prev;
      opt.textContent = `#${prev}`;
      sel.appendChild(opt);
    }
    sel.value = prev;

    // 事件表
    const tb = $("event-tbody");
    const items = r.items || [];
    if (!items.length) {
      tb.innerHTML = `<tr><td colspan="5" class="empty-hint">窗口内暂无匹配事件</td></tr>`;
    } else {
      tb.innerHTML = items.map((it) => {
        const typeCls = it.event_type;
        const typeLbl = EVENT_TYPE_LABEL[it.event_type] || it.event_type;
        let cellBody;
        if (it.event_type === "page_view" && it.cluster_id) {
          cellBody = `<a class="cid" href="${esc(it.cluster_id)}" target="_blank" rel="noopener">${esc(it.cluster_id)}</a>`;
        } else {
          const cid = it.cluster_id ? `<span class="cid">${esc(it.cluster_id)}</span>` : `<span style="color:var(--muted);">-</span>`;
          let extraTxt = "";
          try {
            extraTxt = it.extra ? esc(String(it.extra).slice(0, 160)) : "";
          } catch (_) {}
          cellBody = `${cid}${extraTxt ? ` <span class="ek">${extraTxt}</span>` : ""}`;
        }
        return `<tr>
          <td>${shortDate(it.created_at)}</td>
          <td>
            <span class="name">${esc(it.username)}</span>
            ${it.is_admin ? '<span class="chip-role-admin">ADMIN</span>' : ""}
          </td>
          <td><span class="ev-type ${typeCls}">${esc(typeLbl)}</span></td>
          <td>${cellBody}</td>
          <td style="color:var(--muted);font-size:11.5px;">${esc(it.ip || "-")}</td>
        </tr>`;
      }).join("");
    }
    updateEventPager();
  }

  function updateEventPager() {
    const page = Math.floor(evState.offset / evState.limit) + 1;
    const totalPages = Math.max(1, Math.ceil(evState.total / evState.limit));
    $("e-page-info").textContent = `第 ${page} / ${totalPages} 页 · 共 ${evState.total} 条`;
    $("e-page-hint").textContent = `窗口内匹配 ${evState.total} 条事件`;
    $("e-prev").disabled = evState.offset <= 0;
    $("e-next").disabled = evState.offset + evState.limit >= evState.total;
  }

  function bindEventFilters() {
    $("e-type").addEventListener("change", () => {
      evState.type = $("e-type").value || "";
      evState.offset = 0;
      _lastEventsSig = null;   // 强制 re-render
      loadEvents();
    });
    $("e-user").addEventListener("change", () => {
      evState.user_id = Number($("e-user").value || 0);
      evState.offset = 0;
      _lastEventsSig = null;
      loadEvents();
    });
    $("e-days").addEventListener("change", () => {
      evState.days = Number($("e-days").value || 7);
      evState.offset = 0;
      _lastEventsSig = null;
      loadEvents();
    });
    $("e-refresh").addEventListener("click", () => {
      _lastEventsSig = null;
      loadEvents();
    });
    $("e-prev").addEventListener("click", () => {
      if (evState.offset <= 0) return;
      evState.offset = Math.max(0, evState.offset - evState.limit);
      _lastEventsSig = null;
      loadEvents();
    });
    $("e-next").addEventListener("click", () => {
      if (evState.offset + evState.limit >= evState.total) return;
      evState.offset += evState.limit;
      _lastEventsSig = null;
      loadEvents();
    });
  }

  // ── 数据加载 ───────────────────────────────────────────
  async function refresh(opts = {}) {
    const bg = !!opts.background;
    const hadData = _lastUserSig !== null;
    // 首次加载才展示占位符;后台自动刷新完全不动 DOM 避免闪烁
    if (!hadData && !bg) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-hint">加载中…</td></tr>`;
    }
    try {
      const qs = "status=" + encodeURIComponent(currentStatus)
               + "&limit=" + PAGE_SIZE
               + "&offset=" + usersOffset;
      const r = await api("GET", "/api/admin/users?" + qs);
      usersTotal = Number(r.total || 0);
      // 若 offset 超出当前 total(例如切 tab 后回退到最后一页),回到最后一页并重拉
      if (usersOffset > 0 && usersOffset >= usersTotal) {
        const lastPage = Math.max(0, Math.ceil(usersTotal / PAGE_SIZE) - 1);
        const newOffset = lastPage * PAGE_SIZE;
        if (newOffset !== usersOffset) {
          usersOffset = newOffset;
          _lastUserSig = null;
          return refresh(opts);
        }
      }
      const sig = JSON.stringify({ counts: r.counts, items: r.items, total: r.total, offset: usersOffset });
      if (sig === _lastUserSig) { updateUsersPager(); return; }
      _lastUserSig = sig;
      renderStats(r.counts || {});
      renderRows(r.items || []);
      updateUsersPager();
    } catch (e) {
      if (bg) return;                     // 后台失败静默,下次前台刷新时才提示
      if (!hadData) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-hint" style="color:var(--danger);">加载失败: ${esc(e.message || e)}</td></tr>`;
      } else {
        toast(String(e.message || e), "err");
      }
    }
  }

  function updateUsersPager() {
    const total = usersTotal;
    const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
    const cur = Math.min(Math.floor(usersOffset / PAGE_SIZE) + 1, totalPages);
    if ($("u-page-info")) $("u-page-info").textContent = `第 ${cur} / ${totalPages} 页 · 共 ${total} 人`;
    if ($("u-prev")) $("u-prev").disabled = usersOffset <= 0;
    if ($("u-next")) $("u-next").disabled = usersOffset + PAGE_SIZE >= total;
  }

  // ── 操作 ──────────────────────────────────────────────
  tbody.addEventListener("click", async (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn) return;
    const tr = btn.closest("tr[data-uid]");
    if (!tr) return;
    const uid = Number(tr.dataset.uid);
    const act = btn.dataset.act;
    const usernameCell = tr.querySelector("td:nth-child(2) .name");
    const username = usernameCell ? usernameCell.textContent : `#${uid}`;

    try {
      if (act === "approve") {
        if (!confirm(`批准用户 ${username} ?`)) return;
        await api("POST", `/api/admin/users/${uid}/approve`);
        toast("已批准", "ok");
      } else if (act === "reject") {
        const note = await promptNote(`拒绝 ${username}?`);
        if (note === null) return;
        await api("POST", `/api/admin/users/${uid}/reject`, { note });
        toast("已拒绝", "ok");
      } else if (act === "disable") {
        const note = await promptNote(`禁用 ${username}?(该用户当前会话将立即失效)`);
        if (note === null) return;
        await api("POST", `/api/admin/users/${uid}/disable`, { note });
        toast("已禁用", "ok");
      } else if (act === "enable") {
        if (!confirm(`启用 ${username}?`)) return;
        await api("POST", `/api/admin/users/${uid}/enable`);
        toast("已启用", "ok");
      } else if (act === "set_admin") {
        if (!confirm(`将 ${username} 提升为管理员?`)) return;
        await api("POST", `/api/admin/users/${uid}/set_admin`, { is_admin: true });
        toast("已设为管理员", "ok");
      } else if (act === "unset_admin") {
        if (!confirm(`取消 ${username} 的管理员权限?`)) return;
        await api("POST", `/api/admin/users/${uid}/set_admin`, { is_admin: false });
        toast("已取消管理员", "ok");
      } else if (act === "delete") {
        if (!confirm(`永久删除 ${username}?此操作不可撤销`)) return;
        await api("DELETE", `/api/admin/users/${uid}`);
        toast("已删除", "ok");
      }
      // 触发刷新但不阻塞按钮反馈:toast 已经显示,后台把最新数据拉回来即可
      refresh();
    } catch (e) {
      toast(String(e.message || e), "err");
    }
  });

  // ── note modal(拒绝/禁用备注) ──────────────────────
  function promptNote(title) {
    return new Promise((resolve) => {
      const mask = $("note-modal");
      $("note-title").textContent = title;
      $("note-input").value = "";
      mask.classList.add("show");
      setTimeout(() => $("note-input").focus(), 50);
      const close = (val) => {
        mask.classList.remove("show");
        $("note-cancel").onclick = null;
        $("note-confirm").onclick = null;
        resolve(val);
      };
      $("note-cancel").onclick  = () => close(null);
      $("note-confirm").onclick = () => close($("note-input").value.trim());
    });
  }

  // ── tab 切换 ─────────────────────────────────────────
  tabs.forEach((t) => t.addEventListener("click", () => {
    tabs.forEach((x) => x.classList.remove("active"));
    t.classList.add("active");
    currentStatus = t.dataset.status || "";
    usersOffset = 0;
    _lastUserSig = null;
    refresh();
  }));

  // ── 用户表分页 ───────────────────────────────────────
  if ($("u-prev")) $("u-prev").addEventListener("click", () => {
    if (usersOffset <= 0) return;
    usersOffset = Math.max(0, usersOffset - PAGE_SIZE);
    _lastUserSig = null;
    refresh();
  });
  if ($("u-next")) $("u-next").addEventListener("click", () => {
    if (usersOffset + PAGE_SIZE >= usersTotal) return;
    usersOffset += PAGE_SIZE;
    _lastUserSig = null;
    refresh();
  });

  // ── 最活跃用户分页 ────────────────────────────────────
  if ($("tu-prev")) $("tu-prev").addEventListener("click", () => {
    if (topUsersPage <= 0) return;
    topUsersPage -= 1;
    renderTopUsersPage();
  });
  if ($("tu-next")) $("tu-next").addEventListener("click", () => {
    const totalPages = Math.max(1, Math.ceil(topUsersAll.length / PAGE_SIZE));
    if (topUsersPage >= totalPages - 1) return;
    topUsersPage += 1;
    renderTopUsersPage();
  });

  // ── 顶部:me / logout / 修改密码 ─────────────────────
  async function loadMe() {
    try {
      const r = await api("GET", "/api/auth/me");
      me = r.user;
      $("me-name").textContent = me.username + (me.is_admin ? "" : "");
    } catch (e) { /* 401 已被 api() 内部跳转 */ }
  }

  $("btn-logout").addEventListener("click", async () => {
    try { await api("POST", "/api/auth/logout"); } catch (_) {}
    location.href = "/login.html";
  });

  $("change-pw").addEventListener("click", (ev) => {
    ev.preventDefault();
    $("pw-old").value = "";
    $("pw-new").value = "";
    $("pw-new2").value = "";
    $("pw-msg").className = "msg";
    $("pw-msg").textContent = "";
    $("pw-modal").classList.add("show");
    setTimeout(() => $("pw-old").focus(), 50);
  });
  $("pw-cancel").addEventListener("click", () => $("pw-modal").classList.remove("show"));
  $("pw-confirm").addEventListener("click", async () => {
    const oldP = $("pw-old").value;
    const newP = $("pw-new").value;
    const newP2 = $("pw-new2").value;
    const msg = $("pw-msg");
    if (!oldP || !newP) { msg.className = "msg err"; msg.textContent = "请填写全部字段"; return; }
    if (newP.length < 6) { msg.className = "msg err"; msg.textContent = "新密码至少 6 位"; return; }
    if (newP !== newP2)  { msg.className = "msg err"; msg.textContent = "两次输入不一致"; return; }
    try {
      const r = await api("POST", "/api/auth/change_password",
                          { old_password: oldP, new_password: newP });
      msg.className = "msg ok";
      msg.textContent = (r && r.message) || "已更新";
      setTimeout(() => $("pw-modal").classList.remove("show"), 900);
    } catch (e) {
      msg.className = "msg err";
      msg.textContent = String(e.message || e);
    }
  });


  // ── API Key 管理 ──────────────────────────────────────
  const akTbody = $("api-keys-tbody");
  let _lastApiKeysSig = null;

  async function loadApiKeys(opts = {}) {
    try {
      const showRevoked = $("ak-show-revoked").checked ? "true" : "false";
      const r = await api("GET", `/api/admin/api_keys?include_revoked=${showRevoked}`);
      const sig = JSON.stringify(r.items || []);
      if (opts.background && sig === _lastApiKeysSig) return;
      _lastApiKeysSig = sig;
      renderApiKeys(r.items || []);
    } catch (e) {
      if (!opts.background) toast(String(e.message || e), "err");
    }
  }

  function renderApiKeys(items) {
    if (!items.length) {
      akTbody.innerHTML = `<tr><td colspan="10" class="empty-hint">暂无 API Key</td></tr>`;
      return;
    }
    const now = Date.now();
    akTbody.innerHTML = items.map((k) => {
      const revoked = !!k.revoked_at;
      const expired = k.expires_at && Date.parse(k.expires_at) <= now;
      let badge;
      if (revoked)      badge = `<span class="badge-status disabled">已撤销</span>`;
      else if (expired) badge = `<span class="badge-status disabled">已过期</span>`;
      else              badge = `<span class="badge-status active">生效中</span>`;
      const actionBtn = (revoked || expired)
        ? `<button class="btn ghost small" disabled>-</button>`
        : `<button class="btn danger small" data-act="revoke" data-id="${k.id}">撤销</button>`;
      const useCount = Number(k.use_count || 0);
      return `<tr>
        <td>${k.id}</td>
        <td><code>${esc(k.masked)}</code></td>
        <td>${esc(k.name)}</td>
        <td>${esc(k.username || `#${k.user_id}`)}</td>
        <td>${shortDate(k.created_at)}</td>
        <td>${k.expires_at ? shortDate(k.expires_at) : '<span class="foot-hint-inline">永不过期</span>'}</td>
        <td>${k.last_used_at ? shortDate(k.last_used_at) : '<span class="foot-hint-inline">从未使用</span>'}</td>
        <td>${useCount.toLocaleString()}</td>
        <td>${badge}</td>
        <td style="text-align:right;">${actionBtn}</td>
      </tr>`;
    }).join("");
  }

  async function createApiKey() {
    const name = ($("ak-name").value || "").trim();
    if (!name) {
      toast("请填写备注名", "err");
      return;
    }
    const expiresRaw = ($("ak-expires").value || "").trim();
    const body = { name };
    if (expiresRaw) {
      const n = parseInt(expiresRaw, 10);
      if (!Number.isFinite(n) || n < 1 || n > 3650) {
        toast("过期天数需在 1..3650 之间", "err");
        return;
      }
      body.expires_days = n;
    }
    try {
      const r = await api("POST", "/api/admin/api_keys", body);
      // 清空表单
      $("ak-name").value = "";
      $("ak-expires").value = "";
      // 弹出明文
      $("ak-reveal-key").value = r.key;
      $("ak-reveal-meta").textContent =
        `ID: ${r.id} · 前缀: ${r.key_prefix} · 绑定: ${r.username} · ` +
        `创建: ${shortDate(r.created_at)} · 过期: ${r.expires_at ? shortDate(r.expires_at) : "永不过期"}`;
      $("ak-reveal-modal").classList.add("show");
      _lastApiKeysSig = null;   // 强制下次 render
      loadApiKeys();
    } catch (e) {
      toast(String(e.message || e), "err");
    }
  }

  akTbody.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-act='revoke']");
    if (!btn) return;
    const id = btn.dataset.id;
    if (!confirm(`确认撤销 API Key #${id}？撤销后对应 key 立即失效，无法恢复。`)) return;
    try {
      await api("POST", `/api/admin/api_keys/${id}/revoke`);
      toast("已撤销", "ok");
      _lastApiKeysSig = null;
      loadApiKeys();
    } catch (err) {
      toast(String(err.message || err), "err");
    }
  });

  $("ak-create").addEventListener("click", createApiKey);
  $("ak-refresh").addEventListener("click", () => loadApiKeys());
  $("ak-show-revoked").addEventListener("change", () => {
    _lastApiKeysSig = null;
    loadApiKeys();
  });

  $("ak-reveal-close").addEventListener("click", () => {
    $("ak-reveal-modal").classList.remove("show");
    $("ak-reveal-key").value = "";
  });
  $("ak-reveal-copy").addEventListener("click", async () => {
    const txt = $("ak-reveal-key").value;
    try {
      await navigator.clipboard.writeText(txt);
      toast("已复制到剪贴板", "ok");
    } catch {
      // 回退：选中让用户 Ctrl+C
      $("ak-reveal-key").select();
      toast("请手动 Ctrl+C 复制", "err");
    }
  });


  // ── 公共会话管理 ────────────────────────────────────────
  let psAll = [];            // 全部会话（服务端已按最近活跃倒序）
  let psOffset = 0;
  const PS_PAGE = 20;

  function psFiltered() {
    const q = $("ps-search").value.trim().toLowerCase();
    const onlyPublic = $("ps-only-public").checked;
    return psAll.filter((s) => {
      if (onlyPublic && !s.is_public) return false;
      if (!q) return true;
      return (s.session_id || "").toLowerCase().includes(q)
          || (s.title || "").toLowerCase().includes(q)
          || (s.prompt || "").toLowerCase().includes(q)
          || (s.user_id || "").toLowerCase().includes(q);
    });
  }

  function renderPublicSessions() {
    const items = psFiltered();
    const total = items.length;
    const maxOffset = Math.max(0, total - 1);
    if (psOffset > maxOffset) psOffset = Math.floor(maxOffset / PS_PAGE) * PS_PAGE;
    const pageItems = items.slice(psOffset, psOffset + PS_PAGE);
    const tbodyPs = $("ps-tbody");

    if (!pageItems.length) {
      tbodyPs.innerHTML = `<tr><td colspan="11" class="empty-hint">没有匹配的会话</td></tr>`;
    } else {
      tbodyPs.innerHTML = pageItems.map((s) => {
        const skills = (s.allowed_skills || []).join(",") || "全部";
        const prompt = s.prompt || s.title || "(未开始)";
        const createdAt = isoFromTs(s.created_at);
        const lastActivity = isoFromTs(s.last_activity);
        const createdText = shortDate(createdAt);
        const lastRel = relTime(lastActivity);
        const u = s.usage || {};
        const hasUsage = Number(u.calls || 0) > 0;
        const usageTitle = hasUsage
          ? `输入 ${fmtInt(u.total_input_tokens)} / 输出 ${fmtInt(u.total_output_tokens)} / 缓存读 ${fmtInt(u.total_cache_read_tokens)} / 调用 ${fmtInt(u.calls)} 次`
          : "暂无用量记录";
        const costAvailable = !!u.cost_available;
        const costComplete = !!u.cost_complete;
        let costText = costAvailable ? fmtCost(u.total_cost_cny) : "—";
        if (costAvailable && !costComplete) costText += "*";
        const costTitle = costAvailable
          ? (costComplete ? "按 model_pricing.json 计算，费用完整" : `费用不完整：${fmtInt(u.cost_unavailable_calls)} 次调用缺少价格`)
          : "没有可用的模型价格";
        const promptTitle = `${prompt}\n创建时间：${createdText === "-" ? "未知" : createdText}\n最后活跃：${lastRel.text}`;
        return `<tr data-sid="${esc(s.session_id)}">
          <td><a href="/admin-trace.html#${encodeURIComponent(s.session_id)}"
                 title="查看会话运行时间线"
                 style="font-family:ui-monospace,Menlo,Consolas,monospace;font-size:11px;">
                ${esc(s.session_id)}
              </a></td>
          <td class="session-prompt-cell" style="max-width:300px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
              title="${esc(promptTitle)}">${esc(prompt)}</td>
          <td>${esc(s.user_id)}</td>
          <td>${s.message_count ?? 0}</td>
          <td style="font-size:11.5px;color:var(--muted);">${esc(skills)}</td>
          <td class="usage-cell" title="${esc(usageTitle)}">${hasUsage ? fmtInt(u.total_tokens) : "—"}</td>
          <td class="cost-cell" title="${esc(costTitle)}">${costText}</td>
          <td style="white-space:nowrap;">${createdText}</td>
          <td class="last-active-cell">${shortDate(lastActivity)}<span class="rel ${lastRel.cls}">${lastRel.text}</span></td>
          <td>${s.is_public
              ? '<span class="badge-status approved" style="text-transform:none;">公共</span>'
              : '<span class="badge-status disabled" style="text-transform:none;">私有</span>'}</td>
          <td class="actions" style="text-align:right;">
            ${s.is_public
              ? `<button class="btn warn small" data-act="unset_public">取消公共</button>`
              : `<button class="btn small" data-act="set_public">设为公共</button>`}
          </td>
        </tr>`;
      }).join("");
    }
    const page = total === 0 ? 0 : Math.floor(psOffset / PS_PAGE) + 1;
    const pages = Math.max(1, Math.ceil(total / PS_PAGE));
    $("ps-page-info").textContent = total === 0 ? "0" : `${page} / ${pages}`;
    $("ps-page-hint").textContent = `共 ${psAll.length} 个会话 · 公共 ${psAll.filter(s => s.is_public).length} 个`
      + (total !== psAll.length ? ` · 筛选后 ${total} 个` : "");
  }

  // 时间戳(秒) → ISO 字符串，供 relTime 展示
  function isoFromTs(ts) {
    if (!ts) return "";
    return new Date(ts * 1000).toISOString();
  }

  async function loadPublicSessions() {
    try {
      const r = await api("GET", "/api/admin/sessions");
      psAll = r.sessions || [];
      renderPublicSessions();
    } catch (e) {
      $("ps-tbody").innerHTML =
        `<tr><td colspan="11" class="empty-hint">加载失败: ${esc(e.message)}</td></tr>`;
    }
  }

  async function togglePublicSession(sid, isPublic) {
    const row = document.querySelector(`#ps-tbody tr[data-sid="${CSS.escape(sid)}"]`);
    const btn = row && row.querySelector("button");
    if (btn) btn.disabled = true;
    try {
      await api("POST", `/api/admin/sessions/${encodeURIComponent(sid)}/public`,
                { is_public: isPublic });
      const s = psAll.find((x) => x.session_id === sid);
      if (s) s.is_public = isPublic;
      renderPublicSessions();
      toast(isPublic ? "已设为公共会话，所有用户可见" : "已取消公共会话", "ok");
    } catch (e) {
      toast("操作失败: " + e.message, "err");
      if (btn) btn.disabled = false;
    }
  }

  $("ps-tbody").addEventListener("click", (ev) => {
    const btn = ev.target.closest("button[data-act]");
    if (!btn) return;
    const sid = btn.closest("tr").dataset.sid;
    if (btn.dataset.act === "set_public") togglePublicSession(sid, true);
    else if (btn.dataset.act === "unset_public") togglePublicSession(sid, false);
  });
  $("ps-search").addEventListener("input", () => { psOffset = 0; renderPublicSessions(); });
  $("ps-only-public").addEventListener("change", () => { psOffset = 0; renderPublicSessions(); });
  $("ps-refresh").addEventListener("click", () => { psOffset = 0; loadPublicSessions(); });
  $("ps-prev").addEventListener("click", () => {
    psOffset = Math.max(0, psOffset - PS_PAGE); renderPublicSessions();
  });
  $("ps-next").addEventListener("click", () => {
    if (psOffset + PS_PAGE < psFiltered().length) { psOffset += PS_PAGE; renderPublicSessions(); }
  });


  // 启动
  loadMe();
  refresh();
  loadActivity();
  syncUsageControls();
  loadUsage();
  bindEventFilters();
  loadEvents();
  loadApiKeys();
  loadPublicSessions();
  // 定时自动刷新:数据无变化时跳过 re-render;失败静默,不打断当前操作
  setInterval(() => loadActivity({ background: true }), 60000);
  setInterval(() => loadUsage({ background: true }),     120000);
  setInterval(() => refresh({ background: true }),      30000);
  setInterval(() => loadEvents({ background: true }),   30000);
  setInterval(() => loadApiKeys({ background: true }),    60000);
})();

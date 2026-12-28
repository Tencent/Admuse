/* CreativeBuddy home · auto mode popover and section links. */
(function () {
  'use strict';
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  function initAutoPanel() {
    const btn = $('#heroAutoBtn');
    const panel = $('#heroAutoPanel');
    const reset = $('#heroAutoReset');
    if (!btn || !panel) return;
    const modelIds = ['landingLlm', 'landingImage', 'landingVideo'];
    const label = $('#heroAutoLabel');
    const modelSelects = modelIds.map(id => document.getElementById(id)).filter(Boolean);

    const syncLabel = () => {
      const custom = modelSelects.some(el => (el.value || '').trim());
      if (label) label.textContent = custom ? '自定义模型' : 'auto模式';
      btn.classList.toggle('is-custom', custom);
    };
    const setOpen = (open) => {
      panel.hidden = !open;
      btn.setAttribute('aria-expanded', String(open));
    };
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      setOpen(panel.hidden);
    });
    document.addEventListener('click', (e) => {
      if (panel.hidden) return;
      if (panel.contains(e.target) || btn.contains(e.target)
          || e.target.closest('.cb-menu')) return;
      setOpen(false);
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !panel.hidden) { setOpen(false); btn.focus(); }
    });
    if (reset) reset.addEventListener('click', () => {
      modelSelects.forEach(el => {
        el.value = '';
        el.dispatchEvent(new Event('change', { bubbles: true }));
      });
      syncLabel();
      if (window.CbSelect) modelSelects.forEach(el => window.CbSelect.sync(el));
    });
    modelSelects.forEach(el => el.addEventListener('change', syncLabel));
    // CbSelect may replace the visible trigger after initialization.
    const timer = setInterval(() => {
      if (window.CbSelect && modelSelects.every(el => window.CbSelect.instances.get(el))) {
        clearInterval(timer); syncLabel();
      }
    }, 200);
    setTimeout(() => clearInterval(timer), 4000);
    syncLabel();
  }

  function initSectionLinks() {
    $$('[data-section-view]').forEach(link => {
      link.addEventListener('click', (e) => {
        e.preventDefault();
        const view = link.dataset.sectionView;
        const nav = document.querySelector(`.nav-item[data-view="${view}"]`);
        if (nav) nav.click();
      });
    });
  }

  const TYPE_SENTENCES = [
    '把这组九图换成我家的无线降噪耳机，白底，突出主动降噪和 40 小时续航',
    '参考这张爆款图，为我的香氛做一版同风格的秋冬主视觉',
    '把这段三消玩法录屏，做成可离线打开的单文件 HTML 试玩广告',
    '用这个商品链接拆解玩法，生成一套 9:16 的投放素材',
    '把这张海报变成可点击的互动广告，结尾引导下载',
  ];

  function initPlaceholderTyper() {
    const input = $('#landingInput');
    const root = $('.ph-typer');
    if (!input || !root || root.dataset.typerBound === '1') return;
    root.dataset.typerBound = '1';
    const lead = $('.ph-lead', root);
    const textEl = $('.ph-text', root);
    const reduced = window.matchMedia
      && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    let sentence = 0;
    let pos = 0;
    let deleting = false;
    let timer = null;

    const charsOf = text => Array.from(text || '');
    const current = () => TYPE_SENTENCES[sentence % TYPE_SENTENCES.length];

    const render = () => {
      const shown = charsOf(current()).slice(0, pos).join('');
      textEl.textContent = shown;
      if (lead) lead.hidden = charsOf(shown).length <= 4;
      root.classList.toggle('is-hidden', !!input.value.trim());
    };

    const stop = () => {
      if (timer) { clearTimeout(timer); timer = null; }
    };

    const tick = () => {
      timer = null;
      if (document.hidden || reduced || input.value.trim()) return;
      const chars = charsOf(current());
      if (!deleting) {
        if (pos < chars.length) {
          pos += 1;
          render();
          if (pos === chars.length) {
            deleting = true;
            timer = setTimeout(tick, 2200);
          } else {
            timer = setTimeout(tick, 58);
          }
        }
      } else if (pos > 0) {
        pos -= 1;
        render();
        if (pos === 0) {
          deleting = false;
          sentence = (sentence + 1) % TYPE_SENTENCES.length;
          timer = setTimeout(tick, 420);
        } else {
          timer = setTimeout(tick, 22);
        }
      } else {
        deleting = false;
        timer = setTimeout(tick, 420);
      }
    };

    const start = () => {
      stop();
      if (reduced) {
        pos = charsOf(TYPE_SENTENCES[0]).length;
        render();
        return;
      }
      if (document.hidden || input.value.trim()) return;
      root.classList.remove('is-hidden');
      tick();
    };

    input.addEventListener('input', () => {
      if (input.value.trim()) {
        stop();
        root.classList.add('is-hidden');
        return;
      }
      // 清空后从当前句开头重新播放
      root.classList.remove('is-hidden');
      pos = 0;
      deleting = false;
      if (reduced) {
        pos = charsOf(TYPE_SENTENCES[0]).length;
        render();
      } else {
        start();
      }
    });

    document.addEventListener('visibilitychange', () => {
      if (document.hidden) {
        stop();
      } else if (!input.value.trim()) {
        if (reduced) render();
        else start();
      }
    });

    render();
    if (reduced) {
      pos = charsOf(TYPE_SENTENCES[0]).length;
      render();
    } else if (input.value.trim()) {
      root.classList.add('is-hidden');
    } else {
      start();
    }
  }

  const TASK_ICONS = {
    clock: '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="9" r="6.5"/><path d="M9 5.5V9l2.5 1.5"/></svg>',
    info: '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="9" r="6.5"/><path d="M9 8v4M9 5.6h.01"/></svg>',
    play: '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><circle cx="9" cy="9" r="6.5"/><path d="m7.5 6.5 4 2.5-4 2.5z"/></svg>',
    check: '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="m3.5 9.5 3.2 3.2 7.8-8"/></svg>',
    sparkles: '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m9 1.8 1.4 4.2 4.2 1.4-4.2 1.4L9 13l-1.4-4.2L3.4 7.4l4.2-1.4z"/><path d="M14.2 12.6v2.2M13.1 13.7h2.2"/></svg>',
  };

  function taskUploads(key) {
    try {
      if (typeof formUploadState === 'undefined') return [];
      return formUploadState[key] || [];
    } catch (_) { return []; }
  }
  function taskHasUpload(key) { return taskUploads(key).some(it => it.status === 'ok'); }
  function taskUploadPending(keys) { return keys.some(k => taskUploads(k).some(it => it.status === 'uploading')); }
  function taskNote(id) { return ((document.getElementById(id) || {}).value || '').trim(); }

  const TASK_PLACEMENTS = [
    'Meta', 'Google Ads', 'AppLovin', 'Unity', 'MRAID通用',
    'TikTok/Pangle', 'Snapchat', 'Moloco', 'Mintegral', 'Liftoff',
    'Vungle Adaptive', 'InMobi', 'Yandex', 'Kwai', 'BIGO',
    'DT Exchange', 'Chartboost Exchange', 'Vungle Exchange', 'AppLovin RTB',
  ];
  const TASK_FORM_CONFIG = {
    imageSingleForm: {
      view: 'studio-image', crumbs: ['开始创作', '图片制作', '单图爆款复刻'],
      badge: '单图爆款复刻', title: '单图爆款复刻',
      desc: '参考一张爆款广告图，换成你的商品，保留原版式与镜头语言，生成一张可直接投放的同风格广告图。',
      tip: '参考广告图与商品图至少各上传 1 张；补充商品卖点、使用场景与画面风格，生成结果会更稳定。',
      fields: [
        { title: '参考广告图', meta: '必填 · 可多张', hint: '建议 1–3 张，构图清晰、主体完整' },
        { title: '商品图', meta: '必填 · 1–5 张', hint: '优先白底或干净背景，避免遮挡商品主体' },
        { title: '主体描述', meta: '选填 · 5000 字', hint: '写作建议：卖点 + 场景 + 风格', guides: ['突出商品卖点', '补充使用场景', '指定画面风格', '控制画面文字'] },
      ],
      segments: [{ after: 1, name: 'imgSingleDirection', label: '画面方向', options: ['自动', '1:1', '4:5', '9:16', '16:9'] }],
      status() {
        const done = (taskHasUpload('imgSingleRef') ? 1 : 0) + (taskHasUpload('imgSingleProduct') ? 1 : 0);
        return { done, total: 2, pending: taskUploadPending(['imgSingleRef', 'imgSingleProduct']), reason: '请先上传至少 1 张参考广告图和 1 张商品图' };
      },
      outputs: ['按参考版式生成 1 张同风格广告图', '商品主体清晰，保留卖点与文字层级', '生成后自动进入画布，可继续编辑与下载'],
      ratio: '支持 1:1 / 4:5 / 9:16 · 可二次编辑',
    },
    imageGridForm: {
      view: 'studio-image', crumbs: ['开始创作', '图片制作', '九图复刻'],
      badge: '九图复刻', title: '九图复刻',
      desc: '参考一张 3×3 爆款九宫格，用你的商品生成整组九张投放单图，并自动在画布中按九宫格展示。',
      tip: '参考九宫格建议使用 3×3 合图；商品图优先白底或干净背景，避免主体被遮挡。',
      fields: [
        { title: '参考九宫格', meta: '必填 · 1 张 3×3 合图', hint: '建议上传完整九宫格截图或合成图' },
        { title: '商品图', meta: '必填 · 1–5 张', hint: '优先白底或干净背景，主体完整' },
        { title: '主体描述', meta: '选填 · 5000 字', hint: '写作建议：卖点 + 人群 + 场景', guides: ['说明核心卖点', '指定目标人群', '补充使用场景', '统一画面风格'] },
      ],
      segments: [{ after: 1, name: 'imgGridRatio', label: '目标比例', options: ['自动', '1:1', '4:5', '9:16'] }],
      status() {
        const done = (taskHasUpload('imgGridRef') ? 1 : 0) + (taskHasUpload('imgGridProduct') ? 1 : 0);
        return { done, total: 2, pending: taskUploadPending(['imgGridRef', 'imgGridProduct']), reason: '请先上传 1 张参考九宫格和至少 1 张商品图' };
      },
      outputs: ['一次生成 G1–G9 共 9 张投放单图', '按参考九宫格保持版式与节奏', '画布自动 3×3 展示，支持单格下载'],
      ratio: '支持 1:1 / 4:5 / 9:16 · 可二次编辑',
    },
    playableForm: {
      view: 'studio-playable', crumbs: ['开始创作', '游戏试玩', '游戏试玩广告'],
      badge: '游戏试玩广告', title: '游戏试玩广告',
      desc: '上传玩法视频、UI 参考图或补充玩法描述，生成一个可离线打开的单文件 HTML 试玩广告。',
      tip: '玩法视频、UI 参考图、玩法描述至少填写一项；有视频时优先按视频证据还原玩法。',
      fields: [
        { title: '玩法视频', meta: '选填 · 可多个', hint: '完整录屏更容易还原关卡与操作' },
        { title: 'UI 参考图', meta: '选填 · 可多张', hint: '建议包含主界面、结算页与按钮样式' },
        { title: '玩法补充', meta: '选填 · 5000 字', hint: '写作建议：核心玩法 + 关卡 + 结束卡', guides: ['保留核心玩法', '补充关卡数量', '说明结束卡时机', '强调下载引导'] },
        { title: 'CTA 链接', meta: '选填 · 转化地址', hint: '例如应用商店或落地页链接' },
      ],
      multiSelects: [{ name: 'playablePlacements', label: '投放适配', hint: '可多选；不选则由 Agent 根据素材自适应' }],
      status() {
        const ready = taskHasUpload('playableVideo') || taskHasUpload('playableUi') || !!taskNote('playableNotes');
        return { done: ready ? 1 : 0, total: 1, pending: taskUploadPending(['playableVideo', 'playableUi']), reason: '请上传玩法素材，或填写玩法补充' };
      },
      outputs: ['单文件 HTML5 试玩广告，可离线打开', '按视频还原核心玩法与操作反馈', '包含结束卡与下载引导，可二次编辑'],
      ratio: '支持竖版 / 横版 · 可二次编辑',
    },
    playableDeriveForm: {
      view: 'studio-playable', crumbs: ['开始创作', '游戏试玩', '试玩衍生'],
      badge: '试玩衍生', title: '试玩衍生',
      desc: '上传已有试玩 HTML 或填写链接，保留核心玩法，替换题材、素材与结束卡，生成同玩法的新试玩广告。',
      tip: '上传试玩 HTML 或填写在线链接；补充要保留/修改的玩法、关卡与结束卡时机。',
      fields: [
        { title: '试玩 HTML', meta: '上传或链接', hint: '支持本地上传 .html，或填写在线链接' },
        { title: '玩法补充', meta: '选填 · 5000 字', hint: '写作建议：保留玩法 + 修改点', guides: ['保留哪些玩法', '调整关卡难度', '修改结束卡时机'] },
        { title: 'CTA 链接', meta: '选填 · 转化地址', hint: '例如应用商店或落地页链接' },
      ],
      multiSelects: [{ name: 'derivePlacements', label: '投放适配', hint: '可多选；不选则由 Agent 根据素材自适应' }],
      status() {
        const files = taskHasUpload('deriveHtml');
        const link = !!taskNote('deriveHtmlUrl');
        return { done: files || link ? 1 : 0, total: 1, pending: taskUploadPending(['deriveHtml']), reason: '请上传试玩 HTML，或填写在线链接' };
      },
      outputs: ['同玩法的新单文件 HTML 试玩', '替换题材、素材与结束卡', '保留原有操作节奏，可二次编辑'],
      ratio: '支持竖版 / 横版 · 可二次编辑',
    },
    interactiveForm: {
      view: 'studio-playable', crumbs: ['开始创作', '游戏试玩', '创意转互动'],
      badge: '创意转互动', title: '创意转互动',
      desc: '上传创意视频或图片，把静态创意转成可点击、可游玩的互动广告，并在结尾引导下载。',
      tip: '创意视频/图片至少上传 1 个；补充卖点、互动机制与下载引导，生成会更贴近投放目标。',
      fields: [
        { title: '创意素材', meta: '必填 · 视频 / 图片', hint: '建议上传完整创意视频或主视觉' },
        { title: '创意补充', meta: '选填 · 5000 字', hint: '写作建议：卖点 + 互动 + 引导', guides: ['说明互动机制', '强调核心卖点', '结尾引导下载'] },
        { title: 'CTA 链接', meta: '选填 · 转化地址', hint: '例如应用商店或落地页链接' },
      ],
      segments: [{ after: 0, name: 'interactivePlatform', label: '投放平台', options: ['自动', 'Android', 'iOS'] }],
      status() {
        return { done: taskHasUpload('interactiveAsset') ? 1 : 0, total: 1, pending: taskUploadPending(['interactiveAsset']), reason: '请先上传至少 1 个创意视频或图片' };
      },
      outputs: ['可点击、可游玩的互动广告', '保留原创意视觉与节奏', '结尾下载引导，可二次编辑'],
      ratio: '支持竖版 / 横版 · 可二次编辑',
    },
    assetForm: {
      view: 'studio-playable', crumbs: ['开始创作', '游戏试玩', '试玩美术素材'],
      badge: '试玩美术素材', title: '游戏资产生成',
      desc: '上传参考图并描述需要的素材，生成可直接用于 HTML 试玩的美术素材包。',
      tip: '参考图可选；游戏素材说明请尽量写清元素、数量、尺寸与交付格式。',
      fields: [
        { title: '参考图', meta: '选填 · 可多张', hint: '风格、材质与 UI 参考' },
        { title: '游戏素材说明', meta: '必填 · 5000 字', hint: '写作建议：元素 + 数量 + 格式', guides: ['列出元素清单', '说明数量尺寸', '指定透明 PNG / 图集'] },
      ],
      status() {
        return { done: taskNote('c2iNotes') ? 1 : 0, total: 1, pending: taskUploadPending(['c2iRefs']), reason: '请填写游戏素材说明' };
      },
      outputs: ['透明 PNG / 图集 / manifest', '可直接加载到 HTML 试玩', '素材包进入创作资产'],
      ratio: '支持透明 PNG / 图集 · 可二次编辑',
    },
    studioSkillForm: {
      view: 'studio-image', crumbs: ['开始创作', '图片制作', '图片制作'],
      badge: '图片制作', title: '图片制作', crumbId: 'studioSkillCrumb',
      desc: '上传参考图并描述需求，Agent 会按技能协议完成制作。',
      tip: '参考图与需求描述越完整，生成越稳定；缺资料时 Agent 会先提问。',
      fields: [
        { title: '参考图', meta: '按技能要求上传', hint: '支持 JPG / PNG / WebP' },
        { title: '裂变模式', meta: '按技能显示', hint: '不同模式影响创意发散方向' },
        { title: '目标比例', meta: '可多选', hint: '多比例需要且仅需要 1 张参考图' },
        { title: '需求描述', meta: '选填 · 5000 字', hint: '写作建议：商品 + 卖点 + 风格', guides: ['补充商品卖点', '指定画面风格', '说明输出类型'] },
      ],
      status() {
        let requires = true;
        try { requires = !!((STUDIO_SKILL_META[state.studioSkill] || {}).requiresImage); } catch (_) {}
        if (!requires) return { done: 1, total: 1, pending: false, reason: '' };
        return { done: taskHasUpload('studioSkillRefs') ? 1 : 0, total: 1, pending: taskUploadPending(['studioSkillRefs']), reason: '该技能需要至少 1 张参考图' };
      },
      outputs: ['按技能协议输出可投放图片', '自动命名并进入创作资产', '可继续在画布中编辑与下载'],
      ratio: '支持常用电商比例 · 可二次编辑',
    },
    personaNineForm: {
      view: 'studio-image', crumbs: ['开始创作', '图片制作', '人群个性化九图'],
      badge: '人群个性化九图', title: '人群个性化九图',
      desc: '同一商品按 1–5 个目标人群各出一套九图；卖点、首图钩子、场景人物和文案都针对该人群。',
      tip: '填写商品名、真实卖点并上传商品照，生成结果会更贴近真实商品；留空时由 Agent 先提问。',
      fields: [
        { title: '商品信息', meta: '选填 · 2000 字', hint: '商品名、真实卖点、规格、品牌' },
        { title: '商品照', meta: '选填 · 建议 1–5 张', hint: '决定商品外观保真度' },
        { title: '目标人群', meta: '选填 · 最多 5 个', hint: '每行一个人群，留空由 Agent 推荐' },
        { title: '补充说明', meta: '选填 · 5000 字', hint: '写作建议：商品卖点 + 人群差异', guides: ['补充核心卖点', '强调人群差异'] },
      ],
      required: false,
      status() {
        const filled = (taskNote('personaFormProduct') ? 1 : 0)
          + (taskHasUpload('personaProduct') ? 1 : 0)
          + (taskNote('personaFormList') ? 1 : 0)
          + (taskNote('personaFormNotes') ? 1 : 0);
        return { done: filled, total: 4, pending: taskUploadPending(['personaProduct']), reason: '' };
      },
      outputs: ['每个目标人群一套九图', '人群化卖点、首图钩子与文案', '画布按套展示，可分别下载'],
      ratio: '支持 1:1 / 4:5 / 9:16 · 可二次编辑',
    },
  };

  function buildTaskBreadcrumb(cfg) {
    const nav = document.createElement('nav');
    nav.className = 'task-crumbs';
    nav.setAttribute('aria-label', '面包屑');
    cfg.crumbs.forEach((label, i) => {
      if (i) {
        const sep = document.createElement('span');
        sep.className = 'task-crumb-sep';
        sep.textContent = '›';
        nav.appendChild(sep);
      }
      if (i < cfg.crumbs.length - 1) {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'task-crumb';
        btn.textContent = label;
        btn.addEventListener('click', () => switchView(i === 0 ? 'home' : cfg.view));
        nav.appendChild(btn);
      } else {
        const cur = document.createElement('span');
        cur.className = 'task-crumb is-current';
        cur.textContent = label;
        if (cfg.crumbId) cur.id = cfg.crumbId;
        nav.appendChild(cur);
      }
    });
    return nav;
  }

  function buildTaskTip(text) {
    const tip = document.createElement('div');
    tip.className = 'task-tip';
    tip.innerHTML = `<span class="task-tip-icon">${TASK_ICONS.info}</span><span>${escapeHtml(text)}</span>`;
    return tip;
  }

  function buildTaskSegments(list) {
    const wrap = document.createElement('div');
    wrap.className = 'task-seg-block';
    list.forEach(seg => {
      const row = document.createElement('div');
      row.className = 'task-seg-row';
      row.innerHTML = `<span class="task-seg-label">${escapeHtml(seg.label)}</span>`;
      const ctl = document.createElement('div');
      ctl.className = 'task-seg-control';
      seg.options.forEach((opt, i) => {
        const label = document.createElement('label');
        label.className = 'task-seg-opt';
        const input = document.createElement('input');
        input.type = 'radio';
        input.name = seg.name;
        input.value = opt;
        if (i === 0) input.checked = true;
        const span = document.createElement('span');
        span.textContent = opt;
        label.append(input, span);
        ctl.appendChild(label);
      });
      row.appendChild(ctl);
      wrap.appendChild(row);
    });
    return wrap;
  }

  function buildTaskMultiSelect(cfg) {
    const wrap = document.createElement('div');
    wrap.className = 'task-multi';
    wrap.dataset.multiName = cfg.name;
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'task-multi-trigger';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    trigger.innerHTML = `<span class="task-multi-label">选择投放平台</span><svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="m5 7 4 4 4-4"/></svg>`;
    const menu = document.createElement('div');
    menu.className = 'task-multi-menu';
    menu.setAttribute('role', 'listbox');
    menu.setAttribute('aria-multiselectable', 'true');
    menu.hidden = true;
    TASK_PLACEMENTS.forEach((opt, i) => {
      const label = document.createElement('label');
      label.className = 'task-multi-option';
      label.innerHTML = `<input type="checkbox" value="${escapeAttr(opt)}" id="${cfg.name}-${i}"><span>${escapeHtml(opt)}</span>`;
      menu.appendChild(label);
    });
    const summary = document.createElement('div');
    summary.className = 'task-multi-summary';
    const label = trigger.querySelector('.task-multi-label');
    const sync = () => {
      const vals = Array.from(menu.querySelectorAll('input:checked')).map(x => x.value);
      label.textContent = vals.length ? `已选 ${vals.length} 个投放平台` : '选择投放平台';
      summary.innerHTML = vals.map(v => `<span class="task-multi-chip">${escapeHtml(v)}</span>`).join('');
    };
    menu.addEventListener('change', sync);
    trigger.addEventListener('click', (e) => {
      e.stopPropagation();
      menu.hidden = !menu.hidden;
      trigger.setAttribute('aria-expanded', String(!menu.hidden));
      wrap.classList.toggle('is-open', !menu.hidden);
    });
    const onDoc = (e) => {
      if (wrap.contains(e.target)) return;
      menu.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
      wrap.classList.remove('is-open');
    };
    const onKey = (e) => {
      if (e.key !== 'Escape' || menu.hidden) return;
      menu.hidden = true;
      trigger.setAttribute('aria-expanded', 'false');
      wrap.classList.remove('is-open');
      trigger.focus();
    };
    setTimeout(() => {
      document.addEventListener('mousedown', onDoc, true);
      document.addEventListener('keydown', onKey, true);
    }, 0);
    wrap.append(trigger, menu, summary);
    return wrap;
  }

  function buildTaskSide(cfg, media) {
    const side = document.createElement('aside');
    side.className = 'task-side';
    const img = media && media.querySelector('img');
    const example = document.createElement('div');
    example.className = 'task-side-card';
    example.innerHTML = `<div class="task-side-title">${TASK_ICONS.play}<span>你会得到</span></div>
      <div class="task-phone"><span class="task-phone-badge">示例产物</span></div>`;
    const phone = example.querySelector('.task-phone');
    if (img) {
      img.className = 'task-phone-img';
      img.alt = '示例产物';
      phone.appendChild(img);
    } else if (cfg.example) {
      const im = document.createElement('img');
      im.className = 'task-phone-img';
      im.src = cfg.example;
      im.alt = '示例产物';
      phone.appendChild(im);
    }

    side.appendChild(example);
    return side;
  }

  function enhanceTaskForm(formId, cfg) {
    const form = document.getElementById(formId);
    if (!form || form.dataset.taskEnhanced === '1') return;
    const card = form.closest('.launch-card');
    const page = form.closest('.studio-page');
    if (!card || !page) return;
    form.dataset.taskEnhanced = '1';
    page.classList.add('task-page');
    card.classList.add('task-layout');
    form.classList.add('task-form-card');

    const media = card.querySelector('.launch-media');
    const head = form.querySelector('.lf-head');
    const eyebrow = head && head.querySelector('.eyebrow');
    const titleEl = head && head.querySelector('h2');
    const descEl = head && head.querySelector('p');
    if (head) head.remove();

    const nav = buildTaskBreadcrumb(cfg);
    const header = document.createElement('header');
    header.className = 'task-head';
    const copy = document.createElement('div');
    copy.className = 'task-head-copy';
    const badge = eyebrow || document.createElement('span');
    badge.className = 'task-badge';
    badge.textContent = cfg.badge || 'AI 创意';
    const title = titleEl || document.createElement('h1');
    title.className = 'task-title';
    title.textContent = cfg.title || title.textContent;
    const desc = descEl || document.createElement('p');
    desc.className = 'task-desc';
    desc.textContent = cfg.desc || desc.textContent;
    copy.append(badge, title, desc);
    const eta = document.createElement('span');
    eta.className = 'task-eta';
    eta.innerHTML = `${TASK_ICONS.clock}<span>预计 3–5 分钟</span>`;
    header.append(copy, eta);

    page.insertBefore(nav, card);
    page.insertBefore(header, card);

    const rows = Array.from(form.querySelectorAll(':scope > .lf-row'));
    const secList = document.createElement('div');
    secList.className = 'task-sec-list';
    rows.forEach((row, i) => {
      const cfgField = (cfg.fields && cfg.fields[i]) || {};
      const label = row.querySelector('.lf-label');
      const labelText = label ? (label.textContent || '').replace(/\s+/g, ' ').trim() : '';
      const titleText = cfgField.title || labelText.split('（')[0].split('(')[0] || `字段 ${i + 1}`;
      const metaText = cfgField.meta || '';
      const sec = document.createElement('section');
      sec.className = 'task-sec';
      sec.dataset.fieldIndex = String(i);
      const secHead = document.createElement('div');
      secHead.className = 'task-sec-head';
      secHead.innerHTML = `<span class="task-sec-no">${String(i + 1).padStart(2, '0')}</span>
        <span class="task-sec-title">${escapeHtml(titleText)}</span>
        ${metaText ? `<span class="task-sec-meta">${escapeHtml(metaText)}</span>` : ''}
        ${cfgField.hint ? `<span class="task-sec-hint">${escapeHtml(cfgField.hint)}</span>` : ''}`;
      sec.appendChild(secHead);

      let countEl = null;
      if (label) {
        countEl = label.querySelector('.lf-count');
        label.hidden = true;
      }
      row.querySelectorAll('input, textarea, select').forEach(el => {
        if (!el.getAttribute('aria-label') && el.type !== 'checkbox') el.setAttribute('aria-label', titleText);
      });

      const ta = row.querySelector('textarea');
      if (ta) {
        const wrap = document.createElement('div');
        wrap.className = 'task-ta-wrap';
        row.insertBefore(wrap, ta);
        wrap.appendChild(ta);
        if (countEl) wrap.appendChild(countEl);
        const guides = cfgField.guides || [];
        if (guides.length) {
          const bar = document.createElement('div');
          bar.className = 'task-guides';
          guides.forEach(text => {
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'task-guide-chip';
            chip.textContent = text;
            chip.addEventListener('click', () => {
              const cur = ta.value;
              const sep = cur && !/\s$/.test(cur) ? '，' : '';
              ta.value = cur + sep + text;
              ta.dispatchEvent(new Event('input', { bubbles: true }));
              ta.focus();
            });
            bar.appendChild(chip);
          });
          row.appendChild(bar);
        }
      }
      sec.appendChild(row);
      (cfg.segments || []).filter(seg => seg.after === i).forEach(seg => {
        sec.appendChild(buildTaskSegments([seg]));
      });
      secList.appendChild(sec);
    });

    (cfg.multiSelects || []).forEach((multi, i) => {
      const sec = document.createElement('section');
      sec.className = 'task-sec task-sec-multi';
      sec.innerHTML = `<div class="task-sec-head">
        <span class="task-sec-no">${String(rows.length + i + 1).padStart(2, '0')}</span>
        <span class="task-sec-title">${escapeHtml(multi.label)}</span>
        <span class="task-sec-meta">多选</span>
        <span class="task-sec-hint">${escapeHtml(multi.hint || '')}</span>
      </div>`;
      sec.appendChild(buildTaskMultiSelect(multi));
      secList.appendChild(sec);
    });

    const submit = form.querySelector('.lf-submit');
    const tip = buildTaskTip(cfg.tip || '');
    form.insertBefore(tip, form.firstChild);
    form.appendChild(secList);

    const footer = document.createElement('footer');
    footer.className = 'task-footer';
    const count = document.createElement('span');
    count.className = 'task-footer-count';
    const actions = document.createElement('div');
    actions.className = 'task-footer-actions';
    const exampleBtn = document.createElement('button');
    exampleBtn.type = 'button';
    exampleBtn.className = 'task-ghost';
    exampleBtn.textContent = '查看示例';
    if (submit) {
      submit.classList.add('task-submit');
      submit.innerHTML = `${TASK_ICONS.sparkles}<span>开始生成</span>`;
      actions.append(exampleBtn, submit);
    } else {
      actions.append(exampleBtn);
    }
    footer.append(count, actions);
    form.appendChild(footer);

    const side = buildTaskSide(cfg, media);
    exampleBtn.addEventListener('click', () => side.scrollIntoView({ behavior: 'smooth', block: 'nearest' }));
    if (media) media.remove();
    card.appendChild(side);

    const sync = () => {
      const visibleSecs = Array.from(form.querySelectorAll('.task-sec'))
        .filter(sec => getComputedStyle(sec).display !== 'none');
      visibleSecs.forEach((sec, i) => {
        const no = sec.querySelector('.task-sec-no');
        if (no) no.textContent = String(i + 1).padStart(2, '0');
      });
      const st = cfg.status ? cfg.status() : { done: 0, total: 0, pending: false, reason: '' };
      const total = Math.max(0, st.total || 0);
      const done = Math.min(total, st.done || 0);
      count.innerHTML = `已填写 <b>${done}</b> / <b>${total}</b> 项`;
      if (submit) {
        const blocked = cfg.required !== false && (st.pending || done < total);
        submit.disabled = !!blocked;
        submit.title = blocked ? (st.reason || '请先完成必填项') : '';
        submit.classList.toggle('is-disabled', !!blocked);
      }
      form.dataset.done = String(done);
    };
    form._taskSync = sync;
    form.addEventListener('input', sync);
    form.addEventListener('change', sync);
    sync();
  }

  const TASK_FORMS = TASK_FORM_CONFIG;
  function initTaskForms() {
    Object.keys(TASK_FORMS).forEach(id => {
      try { enhanceTaskForm(id, TASK_FORMS[id]); } catch (err) { console.warn('task form enhance failed', id, err); }
    });
    window.taskSegmentValue = (formId, name) => {
      const el = document.querySelector(`#${formId} input[name="${name}"]:checked`);
      return el ? el.value : '';
    };
    window.taskMultiValues = (formId, name) => {
      const box = document.querySelector(`#${formId} .task-multi[data-multi-name="${name}"]`);
      return box ? Array.from(box.querySelectorAll('input:checked')).map(x => x.value) : [];
    };
    window.CBTemplateSync = () => {
      Object.keys(TASK_FORMS).forEach(id => {
        const form = document.getElementById(id);
        if (form && form._taskSync) form._taskSync();
      });
    };
    if (typeof renderAllFormSlots === 'function') renderAllFormSlots();
  }

  function initNewSessionEmpty() {
    const view = document.querySelector('.view-chat');
    const floater = document.getElementById('chatFloater');
    const empty = document.getElementById('chatNewEmpty');
    if (!view || !floater || !empty) return;
    const input = document.getElementById('input');
    const defaultPlaceholder = input ? (input.dataset.placeholder || '') : '';
    const title = document.getElementById('sessionTitle');
    const tag = document.getElementById('newSessionTag');
    const fitPill = document.getElementById('canvasFitPill');

    window.CBNewSessionMode = (on) => {
      // 分享页 / 只读回放永远不是新会话
      if (document.body.classList.contains('share-readonly')
          || (typeof state !== 'undefined' && state.shareToken)) on = false;
      on = !!on;
      view.classList.toggle('is-new-session', on);
      floater.classList.toggle('is-new-session', on);
      empty.hidden = !on;
      if (tag) tag.hidden = !on;
      const messages = document.getElementById('messages');
      if (messages) messages.hidden = on;
      if (fitPill) fitPill.hidden = !on;
      if (title && on) title.textContent = '新会话';
      if (input) input.dataset.placeholder = on
        ? '描述你的创意，或从上面的例子开始'
        : defaultPlaceholder;
    };

    document.querySelectorAll('.cne-card').forEach(card => {
      card.addEventListener('click', () => {
        const prompt = card.dataset.cnePrompt || '';
        const skill = card.dataset.cneSkill || '';
        const skillTitle = card.dataset.cneTitle || '';
        if (typeof setInputText === 'function') setInputText(prompt);
        else if (input) input.textContent = prompt;
        if (input) input.focus();
        if (!skill) return;
        try {
          if (typeof renderSkillChip === 'function') renderSkillChip('chat', skill);
          if (skill === 'hotspot-fetch') {
            const btn = document.getElementById('btnSkill');
            if (btn) {
              btn.classList.add('is-selected');
              btn.dataset.skill = skill;
              const label = btn.querySelector('.skill-btn-label');
              if (label) label.textContent = skillTitle || '爆款洞察';
            }
          }
          const sess = (state.sessions || []).find(x => x.session_id === state.currentSid);
          if (sess) sess.allowed_skills = [skill];
          if (state.currentSid && typeof api !== 'undefined' && api.patchSession) {
            api.patchSession(state.currentSid, { allowed_skills: [skill] }).catch(() => {});
          }
        } catch (_) { /* 选择失败不阻塞输入 */ }
      });
    });

    if (fitPill) fitPill.addEventListener('click', () => {
      const fit = document.querySelector('.cv-btn[data-cv-tool="fit"]');
      if (fit) fit.click();
    });
    // 页面首次进入空会话时，bootstrap 可能早于本脚本；补一次状态判断
    const messages = document.getElementById('messages');
    const hasUser = !!(messages && messages.querySelector('.msg.user'));
    if (window.CBNewSessionMode) window.CBNewSessionMode(!hasUser);
  }

  function init() {
    initAutoPanel();
    initSectionLinks();
    initPlaceholderTyper();
    initTaskForms();
    initNewSessionEmpty();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else setTimeout(init, 0);
})();

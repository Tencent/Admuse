/* CreativeBuddy · homepage hero motion (no dependencies) */
(function () {
  'use strict';
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  const coarse = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
  const home = $('.view-home');
  const hero = $('.hero-banner') || $('.tcs-hero');
  const input = $('#landingInput');
  const chips = $('#categoryChips');
  if (!home || !hero) return;
  const state = { visible: true, hoverChip: null, twTimer: null, carouselTimer: null, subIndex: 0 };

  const SCENES = {
    replica: { label: '爆款复刻', image: '/static/assets/home/v10/card-ad-image-replica.webp', desc: '参考爆款构图，换成你的商品生成同风格新图' },
    nine: { label: '朋友圈九图', image: '/static/assets/home/v10/card-nine-grid-ad-replica.webp', desc: '用一张九宫格参考，生成 9 张可投放单图' },
    game: { label: '游戏试玩', image: '/static/assets/home/v10/card-playable-ad-forge.webp', desc: '把玩法视频变成可玩的 HTML5 试玩广告' },
    spark: { label: '创意转互动', image: '/static/assets/home/v10/card-interactive-creative-ad.webp', desc: '把创意视频或图片转成可交互的互动广告' },
  };
  const SUBTITLES = ['从爆款洞察到投放素材，只需一句话。', '一键复刻爆款九图', '把创意变成可玩的互动广告'];
  const TYPEWRITER = [
    '参考这张爆款图，为我的商品生成同风格新图',
    '把这组九图换成我家的耳机',
    '把这个视频做成可玩的试玩广告',
  ];
  const PLACEHOLDER_ORIGINAL = input ? input.getAttribute('placeholder') || '' : '';

  /* ── first-load entrance ───────────────────────────────── */
  function playEntrance() {
    if (reduced) {
      home.classList.add('hero-motion-play');
      return;
    }
    home.classList.add('hero-motion-armed');
    requestAnimationFrame(() => requestAnimationFrame(() => {
      home.classList.add('hero-motion-play');
      setTimeout(() => home.classList.remove('hero-motion-armed'), 80);
      setTimeout(() => {
        home.classList.remove('hero-motion-play');
        if (!reduced) home.classList.add('hero-title-idle');
      }, 1300);
    }));
  }

  /* ── bubbles ───────────────────────────────────────────── */
  function createBubbles() {
    const host = $('#heroBubbles');
    if (!host || reduced) return;
    host.innerHTML = '';
    for (let i = 0; i < 7; i += 1) {
      const b = document.createElement('span');
      const size = 8 + Math.random() * 32;
      b.className = 'hero-bubble';
      b.style.left = (4 + Math.random() * 92) + '%';
      b.style.top = (8 + Math.random() * 72) + '%';
      b.style.setProperty('--size', size.toFixed(0) + 'px');
      b.style.setProperty('--opacity', (0.3 + Math.random() * 0.3).toFixed(2));
      b.style.setProperty('--dx', (-18 + Math.random() * 36).toFixed(0) + 'px');
      b.style.setProperty('--duration', (8 + Math.random() * 8).toFixed(1) + 's');
      b.style.setProperty('--delay', (-Math.random() * 8).toFixed(1) + 's');
      host.appendChild(b);
    }
  }

  /* ── subtitle carousel ─────────────────────────────────── */
  function setSubtitle(text, animate) {
    const el = $('#heroSubText');
    if (!el) return;
    if (!animate || reduced) { el.textContent = text; return; }
    el.classList.add('is-leaving');
    setTimeout(() => {
      el.textContent = text;
      el.classList.remove('is-leaving');
      el.classList.add('is-entering');
      requestAnimationFrame(() => requestAnimationFrame(() => el.classList.remove('is-entering')));
    }, 260);
  }
  function startCarousel() {
    if (reduced) return;
    if (state.carouselTimer) clearInterval(state.carouselTimer);
    state.carouselTimer = setInterval(() => {
      if (document.hidden || !state.visible || hero.matches(':hover')) return;
      state.subIndex = (state.subIndex + 1) % SUBTITLES.length;
      setSubtitle(SUBTITLES[state.subIndex], true);
    }, 4000);
  }

  /* ── legacy placeholder typewriter ───────────────────────
     #landingInput now uses the .ph-typer overlay in home-redesign.js.
     Keep these no-op helpers because chip/focus handlers still call them,
     but never mutate the native placeholder again. */
  function stopTypewriter() {
    if (state.twTimer) { clearTimeout(state.twTimer); state.twTimer = null; }
  }
  function startTypewriter() { stopTypewriter(); }
  function pauseTypewriter(_placeholder) { stopTypewriter(); }

  /* ── parallax ──────────────────────────────────────────── */
  let parallaxFrame = 0;
  function onHeroMove(e) {
    if (reduced || coarse || !state.visible) return;
    if (parallaxFrame) return;
    parallaxFrame = requestAnimationFrame(() => {
      parallaxFrame = 0;
      const r = hero.getBoundingClientRect();
      const nx = ((e.clientX - r.left) / Math.max(1, r.width) - .5) * 2;
      const ny = ((e.clientY - r.top) / Math.max(1, r.height) - .5) * 2;
      home.style.setProperty('--hero-mx', (nx * 4).toFixed(1) + 'px');
      home.style.setProperty('--hero-my', (ny * 4).toFixed(1) + 'px');
      home.style.setProperty('--hero-bg-x', (-nx * 8).toFixed(1) + 'px');
      home.style.setProperty('--hero-bg-y', (-ny * 8).toFixed(1) + 'px');
    });
  }
  function resetParallax() {
    home.style.setProperty('--hero-mx', '0px');
    home.style.setProperty('--hero-my', '0px');
    home.style.setProperty('--hero-bg-x', '0px');
    home.style.setProperty('--hero-bg-y', '0px');
  }

  /* ── mascot interactions ───────────────────────────────── */
  function mascot() { return $('.hero-mascot-wrap'); }
  function spawnParticles() {
    const wrap = mascot();
    if (!wrap || reduced) return;
    for (let i = 0; i < 5; i += 1) {
      const p = document.createElement('span');
      p.className = 'hero-particle';
      p.style.left = '50%'; p.style.top = '40%';
      p.style.setProperty('--px', (Math.random() * 44 - 22).toFixed(0) + 'px');
      p.style.setProperty('--py', (-28 - Math.random() * 34).toFixed(0) + 'px');
      p.style.animationDelay = (Math.random() * .12).toFixed(2) + 's';
      wrap.appendChild(p);
      setTimeout(() => p.remove(), 1000);
    }
  }
  function bounceMascot() {
    const wrap = mascot();
    if (!wrap) return;
    wrap.classList.remove('is-bouncing');
    void wrap.offsetWidth;
    wrap.classList.add('is-bouncing');
    spawnParticles();
    setTimeout(() => wrap.classList.remove('is-bouncing'), 620);
  }

  /* ── chip previews + selection + FLIP ──────────────────── */
  let previewEl = null;
  let previewTimer = null;
  function ensurePreview() {
    if (previewEl) return previewEl;
    previewEl = document.createElement('div');
    previewEl.className = 'hero-chip-preview';
    previewEl.id = 'heroChipPreview';
    previewEl.setAttribute('role', 'tooltip');
    document.body.appendChild(previewEl);
    return previewEl;
  }
  function showPreview(chip) {
    if (coarse || reduced) return;
    const scene = SCENES[chip.dataset.scene] || {};
    const el = ensurePreview();
    el.innerHTML = `<img src="${scene.image || ''}" alt=""><div class="hc-body"><div class="hc-title">${scene.label || chip.dataset.skillLabel || ''}</div><div class="hc-desc">${scene.desc || ''}</div><div class="hc-cta">点击开始 →</div></div>`;
    const r = chip.getBoundingClientRect();
    const w = 200;
    const h = el.offsetHeight || 170;
    let left = Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2));
    // Prefer below the chip so the preview never covers the hero input.
    let top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) {
      // Not enough room below: place it to the side of the chip.
      top = Math.max(8, Math.min(window.innerHeight - h - 8, r.top - h / 2));
      const rightLeft = r.right + 10;
      left = rightLeft + w <= window.innerWidth - 8 ? rightLeft : r.left - w - 10;
      left = Math.max(8, left);
    }
    el.style.left = left + 'px';
    el.style.top = top + 'px';
    el.classList.add('is-open');
    chip.setAttribute('aria-describedby', el.id);
  }
  function hidePreview() {
    if (previewEl) previewEl.classList.remove('is-open');
    $$('.cat-chip[aria-describedby="heroChipPreview"]').forEach(c => c.removeAttribute('aria-describedby'));
  }
  function schedulePreview(chip) {
    hidePreview();
    if (previewTimer) clearTimeout(previewTimer);
    previewTimer = setTimeout(() => showPreview(chip), 300);
  }
  function clearChipSelection(except) {
    $$('.cat-chip[data-skill]').forEach(c => {
      if (c === except) return;
      c.classList.remove('is-selected');
      c.setAttribute('aria-pressed', 'false');
    });
  }
  function clearSkillChip() {
    const btn = $('#btnLandingSkill .skill-btn-clear');
    if (btn) btn.click();
  }
  function flySkill(chip) {
    const target = $('#btnLandingSkill');
    if (!target || target.hidden) return;
    const from = chip.getBoundingClientRect();
    const to = target.getBoundingClientRect();
    const el = document.createElement('span');
    el.className = 'skill-fly';
    el.textContent = chip.dataset.skillLabel || chip.textContent.trim();
    el.style.left = (from.left + from.width / 2) + 'px';
    el.style.top = (from.top + from.height / 2) + 'px';
    document.body.appendChild(el);
    requestAnimationFrame(() => {
      el.style.left = (to.left + to.width / 2) + 'px';
      el.style.top = (to.top + to.height / 2) + 'px';
      el.style.opacity = '0.25';
    });
    setTimeout(() => {
      el.remove();
      target.classList.remove('is-dropping');
      void target.offsetWidth;
      target.classList.add('is-dropping');
      setTimeout(() => target.classList.remove('is-dropping'), 320);
    }, 380);
  }
  function bindChips() {
    if (!chips) return;
    // Capture before the app's bubble handler updates the selected classes.
    chips.addEventListener('click', (e) => {
      const chip = e.target.closest('.cat-chip[data-skill]');
      if (chip) chip.dataset.wasSelected = chip.classList.contains('is-selected') ? '1' : '0';
    }, true);
    chips.addEventListener('click', (e) => {
      const chip = e.target.closest('.cat-chip[data-skill]');
      if (!chip) return;
      const wasSelected = chip.dataset.wasSelected === '1';
      delete chip.dataset.wasSelected;
      // App handler already set/cleared the pending skill before this listener.
      if (wasSelected) {
        clearSkillChip();
        chip.classList.remove('is-selected');
        chip.setAttribute('aria-pressed', 'false');
        if (input) input.focus();
        return;
      }
      clearChipSelection(chip);
      chip.classList.add('is-selected');
      chip.setAttribute('aria-pressed', 'true');
      if (!reduced) {
        chip.style.setProperty('--rx', (e.clientX - chip.getBoundingClientRect().left) + 'px');
        chip.style.setProperty('--ry', (e.clientY - chip.getBoundingClientRect().top) + 'px');
        const ripple = document.createElement('span');
        ripple.className = 'cat-chip-ripple';
        chip.appendChild(ripple);
        setTimeout(() => ripple.remove(), 450);
        requestAnimationFrame(() => flySkill(chip));
      }
      if (input) input.focus();
    });
    $$('.cat-chip[data-skill]').forEach(chip => {
      chip.setAttribute('aria-pressed', 'false');
      chip.addEventListener('mouseenter', () => {
        // 首页快捷入口不再弹预览卡；hover 只保留按钮自身反馈。
        if (input) pauseTypewriter(chip.dataset.placeholder || PLACEHOLDER_ORIGINAL);
      });
      chip.addEventListener('mouseleave', () => {
        hidePreview();
        if (input && document.activeElement !== input) startTypewriter();
      });
      chip.addEventListener('blur', () => { hidePreview(); if (input && document.activeElement !== input) startTypewriter(); });
    });
    // Clearing the Skill capsule should also clear chip selected state.
    document.addEventListener('click', (e) => {
      if (!e.target.closest('#btnLandingSkill .skill-btn-clear')) return;
      $$('.cat-chip[data-skill]').forEach(c => {
        c.classList.remove('is-selected');
        c.setAttribute('aria-pressed', 'false');
      });
    });
  }

  /* ── input bindings ────────────────────────────────────── */
  function bindInput() {
    if (!input) return;
    const submit = $('.hero-input .btn-submit');
    const popSubmit = () => {
      if (!submit) return;
      submit.classList.toggle('has-content', !!(input.value || '').trim());
    };
    popSubmit();
    input.addEventListener('input', popSubmit);
    const form = $('#landingForm');
    if (form) form.addEventListener('submit', () => setTimeout(popSubmit, 0));
    input.addEventListener('focus', () => {
      home.classList.add('hero-input-focused');
      if (!document.querySelector('#btnLandingSkill.is-selected')) {
        pauseTypewriter(PLACEHOLDER_ORIGINAL);
      }
    });
    input.addEventListener('blur', () => {
      home.classList.remove('hero-input-focused');
      if (!(input.value || '').trim()) startTypewriter();
    });
    let lastNod = 0;
    input.addEventListener('input', () => {
      if (!input.value.trim()) return;
      const wrap = mascot();
      const now = Date.now();
      if (wrap && now - lastNod > 300 && !reduced) {
        lastNod = now;
        wrap.classList.remove('is-nodding');
        void wrap.offsetWidth;
        wrap.classList.add('is-nodding');
        setTimeout(() => wrap.classList.remove('is-nodding'), 160);
      }
      const btn = $('.tcs-input .btn-submit');
      if (btn) {
        btn.classList.remove('is-popping');
        void btn.offsetWidth;
        btn.classList.add('is-popping');
        setTimeout(() => btn.classList.remove('is-popping'), 320);
      }
    });
  }

  function bindLogo() {
    const logo = $('.sidebar .brand-logo');
    if (!logo || logo.dataset.heroLogoBound === '1') return;
    logo.dataset.heroLogoBound = '1';
    logo.setAttribute('role', 'button');
    logo.setAttribute('tabindex', '0');
    logo.setAttribute('aria-label', 'AdCreativeBuddy');
    const pop = () => {
      if (reduced) return;
      logo.classList.remove('is-logo-pop');
      void logo.offsetWidth;
      logo.classList.add('is-logo-pop');
      setTimeout(() => logo.classList.remove('is-logo-pop'), 600);
    };
    logo.addEventListener('click', pop);
    logo.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pop(); }
    });
  }

  /* ── visibility / reduced motion ───────────────────────── */
  function initVisibility() {
    if ('IntersectionObserver' in window) {
      new IntersectionObserver((entries) => {
        state.visible = !!(entries[0] && entries[0].isIntersecting);
        home.classList.toggle('hero-paused', !state.visible);
        if (state.visible && !reduced && document.activeElement !== input && !(input && input.value.trim())) {
          startTypewriter();
        }
      }, { threshold: .15 }).observe(hero);
    }
    document.addEventListener('visibilitychange', () => {
      home.classList.toggle('hero-paused', document.hidden);
      if (!document.hidden && state.visible && document.activeElement !== input) startTypewriter();
    });
  }

  function init() {
    // 首页背景气泡由 hero-fx.js 的 5 层背景统一渲染，避免两套气泡叠加。
    playEntrance();
    bindChips();
    bindInput();
    bindLogo();
    initVisibility();
    if (!reduced) {
      startCarousel();
      startTypewriter();
      setInterval(() => {
        if (document.hidden || !state.visible) return;
        home.classList.remove('hero-converge');
        void home.offsetWidth;
        home.classList.add('hero-converge');
        setTimeout(() => home.classList.remove('hero-converge'), 1180);
      }, 7000);
      hero.addEventListener('pointermove', onHeroMove, { passive: true });
      hero.addEventListener('pointerleave', resetParallax, { passive: true });
      const wrap = mascot();
      if (wrap) {
        wrap.addEventListener('click', bounceMascot);
        wrap.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); bounceMascot(); }
        });
      }
    }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else setTimeout(init, 0);
})();
/* CreativeBuddy 首页灵动背景 hero-fx.js
 * 自动挂载到 .view-home；也可手动：CBHeroFX.mount('.view-home', { image: '...' })
 */
(function () {
  var BUBBLES = [
    { x: 4.5, y: 30, s: 54, t: 'float', d: 14, dx: 12, dy: 16, depth: 22 },
    { x: 18,  y: 9,  s: 20, t: 'float', d: 9,  dx: 6,  dy: 10, depth: 30, o: 1 },
    { x: 25.5,y: 22, s: 34, t: 'float', d: 12, dx: -10,dy: 12, depth: 16 },
    { x: 33,  y: 12, s: 14, t: 'float', d: 10, dx: 8,  dy: 8,  depth: 26 },
    { x: 14,  y: 46, s: 16, t: 'rise',  d: 16, dx: 14, dy: 0,  depth: 12 },
    { x: 8,   y: 52, s: 10, t: 'rise',  d: 19, dx: -10,dy: 0,  depth: 10, dl: -7 },
    { x: 61,  y: 14, s: 26, t: 'float', d: 13, dx: -8, dy: 12, depth: 20 },
    { x: 69,  y: 8,  s: 12, t: 'float', d: 8,  dx: 6,  dy: 8,  depth: 32, o: 1 },
    { x: 77,  y: 30, s: 40, t: 'float', d: 15, dx: 10, dy: 14, depth: 18 },
    { x: 90,  y: 12, s: 18, t: 'float', d: 11, dx: -6, dy: 10, depth: 24 },
    { x: 85,  y: 44, s: 14, t: 'rise',  d: 18, dx: -12,dy: 0,  depth: 12 },
    { x: 94,  y: 36, s: 28, t: 'float', d: 16, dx: -10,dy: 12, depth: 14 },
    { x: 72,  y: 48, s: 10, t: 'rise',  d: 14, dx: 10, dy: 0,  depth: 10, o: 1, dl: -5 }
  ];
  var AURORA = [
    { x: '-8%', y: '-30%', w: 680, c: 'rgba(var(--c-glow-rgb),.22)', d: 22, ax: 60,  ay: 40,  depth: 8 },
    { x: '10%', y: '0%',   w: 440, c: 'rgba(var(--c-glow-rgb),.16)', d: 25, ax: -40, ay: 50,  depth: 6 },
    { x: '66%', y: '-34%', w: 660, c: 'rgba(var(--c-glow-rgb),.18)', d: 27, ax: -60, ay: 40,  depth: 8 },
    { x: '80%', y: '14%',  w: 480, c: 'rgba(var(--c-glow-rgb),.12)', d: 21, ax: -40, ay: -30, depth: 6 }
  ];
  function rnd(seed) { return function () { seed = (seed * 9301 + 49297) % 233280; return seed / 233280; }; }
  function el(cls, style, parent) {
    var e = document.createElement('div');
    e.className = cls;
    if (style) e.setAttribute('style', style);
    if (parent) parent.appendChild(e);
    return e;
  }

  function mount(selector, opt) {
    opt = opt || {};
    var host = typeof selector === 'string' ? document.querySelector(selector) : selector;
    if (!host || host.querySelector(':scope > .cb-fx')) return null;
    var img = opt.image || host.getAttribute('data-fx-image') || '/static/assets/home/hero-bg-2.webp?v=20261204-3';
    var root = el('cb-fx', '--img:url("' + img + '")');
    root.setAttribute('aria-hidden', 'true');
    var layers = [];
    function layer(depth) { var p = el('px', null, root); p.dataset.depth = depth; layers.push(p); return p; }

    AURORA.forEach(function (a) {
      el('aurora', 'left:' + a.x + ';top:' + a.y + ';width:' + a.w + 'px;height:' + a.w + 'px;--c:' + a.c + ';--d:' + a.d + 's;--ax:' + a.ax + 'px;--ay:' + a.ay + 'px', layer(a.depth));
    });
    var fl = layer(10); el('fluid l', null, fl); el('fluid r', null, fl);
    el('sheen', null, layer(0));
    var sp = layer(14), r = rnd(7), colors = ['#FFFFFF', '#FFD9C4', '#E6DCFF', '#FFC2A3'];
    for (var i = 0; i < 30; i++) {
      var left = r() < .5 ? 2 + r() * 32 : 64 + r() * 34;
      el('spk', '--x:' + left.toFixed(1) + '%;--y:' + (3 + r() * 50).toFixed(1) + '%;--s:' + (2 + r() * 3).toFixed(1) + 'px;--c:' + colors[i % 4] + ';--d:' + (2.4 + r() * 3).toFixed(1) + 's;--dl:-' + (r() * 5).toFixed(1) + 's', sp);
    }
    BUBBLES.forEach(function (b, k) {
      var w = el('bub ' + b.t + (b.o ? ' o' : ''), '--x:' + b.x + '%;--y:' + b.y + '%;--s:' + b.s + 'px;--d:' + b.d + 's;--dx:' + b.dx + 'px;--dy:' + b.dy + 'px;--dl:' + (b.dl != null ? b.dl : -(k * 1.3)) + 's', layer(b.depth));
      w.appendChild(document.createElement('i'));
    });
    host.insertBefore(root, host.firstChild);

    var reduce = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    var tx = 0, ty = 0, cx = 0, cy = 0, raf = 0, running = true;
    function tick() {
      cx += (tx - cx) * .06; cy += (ty - cy) * .06;
      for (var j = 0; j < layers.length; j++) {
        var d = +layers[j].dataset.depth;
        layers[j].style.transform = 'translate3d(' + (cx * d).toFixed(2) + 'px,' + (cy * d).toFixed(2) + 'px,0)';
      }
      if (running && (Math.abs(tx - cx) > .001 || Math.abs(ty - cy) > .001)) raf = requestAnimationFrame(tick); else raf = 0;
    }
    if (!reduce) {
      window.addEventListener('pointermove', function (e) {
        tx = (e.clientX / window.innerWidth - .5) * -1;
        ty = (e.clientY / window.innerHeight - .5) * -1;
        if (!raf && running) raf = requestAnimationFrame(tick);
      }, { passive: true });
    }
    function setRun(v) { running = v; root.classList.toggle('is-paused', !v); }
    document.addEventListener('visibilitychange', function () { setRun(!document.hidden); });
    if ('IntersectionObserver' in window) {
      new IntersectionObserver(function (es) {
        setRun(es[0].isIntersecting && !document.hidden);
      }).observe(root);
    }
    return root;
  }
  window.CBHeroFX = { mount: mount };
  function auto() { if (document.querySelector('.view-home')) mount('.view-home'); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', auto);
  else auto();
})();

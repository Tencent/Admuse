/* CreativeBuddy CbSelect — one native-select shell, eight scene skins.
 *
 * The original <select> stays in the DOM (id/name/options/change untouched),
 * becomes visually hidden, and remains the single source of truth. All
 * business code keeps calling select.value / listening for change.
 */
(function () {
  'use strict';

  const SVG = (path, extra) => `<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" ${extra || ''}>${path}</svg>`;
  const ICONS = {
    chevron: SVG('<path d="m4 6 4 4 4-4"/>', 'class="cb-chevron"'),
    check: SVG('<path d="m3.5 8.5 3 3 6-6"/>', 'class="cb-check-icon"'),
    bolt: SVG('<path d="m8.8 1.8-5 7h3.1l-.7 5.4 5-7H8.1z"/>', 'class="cb-icon-svg"'),
    hand: SVG('<path d="M5.3 8.1V4.3a1 1 0 0 1 2 0v3.3-4a1 1 0 0 1 2 0v4-3.2a1 1 0 0 1 2 0v3.2-2a1 1 0 0 1 2 0v4.2c0 2.7-1.8 4.7-4.6 4.7H7.4c-1.4 0-2.3-.6-3-1.8L2.6 9.5a1.2 1.2 0 0 1 2-1.3l.7 1.1"/>', 'class="cb-icon-svg"'),
    sparkle: SVG('<path d="m8 1.8 1.5 4.7L14.2 8l-4.7 1.5L8 14.2 6.5 9.5 1.8 8l4.7-1.5z"/>', 'class="cb-icon-svg"'),
    image: SVG('<rect x="1.8" y="2.5" width="12.4" height="11" rx="1.8"/><circle cx="5.2" cy="5.8" r="1"/><path d="m2.5 12 3.4-3.4 2.2 2.2 2-2 3.1 3.1"/>', 'class="cb-icon-svg"'),
    film: SVG('<rect x="1.8" y="2.5" width="12.4" height="11" rx="1.8"/><path d="M5 2.5v11M11 2.5v11M1.8 6h3.2M1.8 10h3.2M11 6h3.2M11 10h3.2"/>', 'class="cb-icon-svg"'),
    layers: SVG('<path d="m8 1.9 5.6 2.9L8 7.7 2.4 4.8z"/><path d="m2.4 8.2 5.6 2.9 5.6-2.9M2.4 11.4l5.6 2.9 5.6-2.9"/>', 'class="cb-icon-svg"'),
    calendar: SVG('<rect x="2.2" y="3.2" width="11.6" height="10.6" rx="1.8"/><path d="M5 1.8v2.8M11 1.8v2.8M2.2 6.3h11.6"/>', 'class="cb-icon-svg"'),
    search: SVG('<circle cx="7" cy="7" r="4.4"/><path d="m10.3 10.3 3.1 3.1"/>', 'class="cb-icon-svg"'),
    close: SVG('<path d="m4 4 8 8M12 4l-8 8"/>', 'class="cb-icon-svg"'),
  };

  const ID_SCENE = {
    autoModeSelect: 'hero-mode',
    landingLlm: 'hero-model', landingImage: 'hero-model', landingVideo: 'hero-model',
    llmPickerFooter: 'composer',
    llmPicker: 'floater', imagePicker: 'floater', videoPicker: 'floater',
    newLlm: 'form', newImage: 'form', newVideo: 'form',
    studioSkillMode: 'choice',
    trCategory: 'filter', trEvidence: 'filter', trMinImp: 'filter', trForm: 'filter',
    ecGroup: 'filter', ecDate: 'filter', assetSourceFilter: 'filter',
    hsDate: 'header',
    hsMoreSources: 'chip-more',
  };
  const MODEL_SCENES = new Set(['hero-model', 'composer', 'floater', 'form']);
  const OLD_CLASSES = new Set(['auto-pick', 'model-pill', 'model-picker', 'lf-input', 'ti-select', 'ti-source-more', 'auto-mode-select']);

  const HERO_MODE = {
    auto: { title: '自动', desc: '媒体生成不弹确认卡，工具循环上限放宽', icon: 'bolt', brand: true },
    ask: { title: '主动询问', desc: '生成前弹确认卡', icon: 'hand', brand: false },
  };
  const MODEL_META = {
    landingLlm: { icon: 'sparkle', group: '对话模型' },
    landingImage: { icon: 'image', group: '生图模型' },
    landingVideo: { icon: 'film', group: '生视频模型' },
    llmPicker: { icon: 'sparkle', group: '对话模型' },
    llmPickerFooter: { icon: 'sparkle', group: '对话模型' },
    imagePicker: { icon: 'image', group: '生图模型' },
    videoPicker: { icon: 'film', group: '生视频模型' },
    newLlm: { icon: 'sparkle', group: '对话模型' },
    newImage: { icon: 'image', group: '生图模型' },
    newVideo: { icon: 'film', group: '生视频模型' },
  };
  const CHOICE_META = {
    selling_points: { icon: 'layers', title: '按卖点裂变', desc: '围绕商品核心卖点拆分画面' },
    scenarios: { icon: 'image', title: '按场景裂变', desc: '按不同使用场景生成创意' },
    ai: { icon: 'sparkle', title: 'AI 自由策略', desc: '由 Agent 自主决定裂变方向' },
  };

  const instances = new WeakMap();
  let openInstance = null;
  let uid = 0;
  let bodyObserver = null;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }

  function sceneOf(select) {
    if (select.dataset.scene) return select.dataset.scene;
    if (ID_SCENE[select.id]) return ID_SCENE[select.id];
    if (select.classList.contains('ti-select')) return 'filter';
    if (select.classList.contains('model-picker')) return 'floater';
    if (select.classList.contains('auto-pick')) return 'filter';
    return 'default';
  }

  function labelText(select) {
    if (select.getAttribute('aria-label')) return select.getAttribute('aria-label');
    if (select.title) return select.title;
    const id = select.id;
    const explicit = id ? document.querySelector(`label[for="${CSS.escape(id)}"]`) : null;
    if (explicit) return explicit.textContent.replace(/\s+/g, ' ').trim();
    const parent = select.closest('label');
    if (parent) return parent.textContent.replace(/\s+/g, ' ').trim();
    return id || '选择';
  }

  function cleanText(value) {
    return String(value == null ? '' : value).replace(/▾/g, '').replace(/\s+/g, ' ').trim();
  }

  function dateMeta(value, fallback) {
    const raw = String(value || '').trim();
    let date = null;
    if (/^\d{8}$/.test(raw)) date = new Date(Number(raw.slice(0, 4)), Number(raw.slice(4, 6)) - 1, Number(raw.slice(6, 8)));
    else if (/^\d{4}-\d{2}-\d{2}/.test(raw)) {
      const parts = raw.slice(0, 10).split('-').map(Number);
      date = new Date(parts[0], parts[1] - 1, parts[2]);
    }
    if (!date || Number.isNaN(date.getTime())) return { title: fallback || raw, desc: '' };
    const week = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][date.getDay()];
    const now = new Date();
    const today = date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate();
    return { title: fallback || `${date.getMonth() + 1}月${date.getDate()}日`, desc: week, today };
  }

  function splitOption(option) {
    let text = cleanText(option.label || option.textContent);
    let count = cleanText(option.dataset.count || '');
    if (!count) {
      let match = text.match(/^(.*?)\s*[（(]\s*([\d,]+)\s*[）)]\s*$/);
      if (match) { text = match[1].trim(); count = match[2]; }
    }
    if (!count && option.dataset.sceneCount === '1') {
      const match = text.match(/^(.*\S)\s+([\d,]{2,4})$/);
      if (match) { text = match[1].trim(); count = match[2]; }
    }
    return { title: text || '未命名', count: count || '', desc: cleanText(option.dataset.desc || ''), tag: cleanText(option.dataset.tag || '') };
  }

  function optionEntries(select) {
    const entries = [];
    const walk = (parent, group) => {
      for (const node of Array.from(parent.children)) {
        if (node.tagName === 'OPTGROUP') {
          walk(node, cleanText(node.label));
        } else if (node.tagName === 'OPTION') {
          if (node.hidden) continue;
          if (select.dataset.scene === 'chip-more' && !node.value && entries.length === 0) continue;
          const meta = splitOption(node);
          entries.push({ option: node, group, ...meta });
        }
      }
    };
    walk(select, '');
    return entries;
  }

  function sceneIcon(scene, select, value, brand) {
    let name = '';
    if (scene === 'hero-mode') name = (HERO_MODE[value] || HERO_MODE.ask).icon;
    else if (scene === 'hero-model' || scene === 'composer' || scene === 'floater' || scene === 'form') {
      name = (MODEL_META[select.id] || {}).icon || '';
    } else if (scene === 'header') name = 'calendar';
    if (!name || !ICONS[name]) return '';
    return `<span class="cb-icon${brand ? ' is-brand' : ''}">${ICONS[name]}</span>`;
  }

  function sceneGroupLabel(scene, select) {
    if (!MODEL_SCENES.has(scene)) return '';
    return (MODEL_META[select.id] || {}).group || '';
  }

  function defaultValue(select) {
    if (select.dataset.default != null) return select.dataset.default;
    const first = select.options[0];
    return first ? String(first.value) : '';
  }

  function isDefaultValue(select) {
    return String(select.value || '') === String(defaultValue(select));
  }

  function triggerText(instance) {
    const { select, scene } = instance;
    const opt = select.selectedOptions && select.selectedOptions[0];
    const loading = instance.isLoading();
    if (loading) return select.dataset.placeholder || '加载中…';
    if (scene === 'hero-mode') return (HERO_MODE[select.value] || HERO_MODE.ask).title;
    if (MODEL_SCENES.has(scene)) {
      if (!select.value) return '默认';
      return opt ? splitOption(opt).title : '默认';
    }
    if (scene === 'chip-more') {
      if (!select.value) return '更多来源';
      return opt ? splitOption(opt).title : '更多来源';
    }
    if (opt) {
      const meta = splitOption(opt);
      return meta.count ? `${meta.title} ${meta.count}` : meta.title;
    }
    return select.dataset.placeholder || '请选择';
  }

  class CbSelect {
    constructor(select) {
      this.select = select;
      this.scene = sceneOf(select);
      select.dataset.scene = this.scene;
      this.id = `cb-select-${++uid}`;
      this.menuId = `${this.id}-menu`;
      this.root = document.createElement('span');
      this.root.className = 'cb-select cb-scene-' + this.scene;
      for (const cls of Array.from(select.classList)) {
        if (!OLD_CLASSES.has(cls)) this.root.classList.add(cls);
      }
      select.parentNode.insertBefore(this.root, select);
      this.root.appendChild(select);
      select.classList.add('cb-select-native');
      select.setAttribute('aria-hidden', 'true');
      select.setAttribute('tabindex', '-1');
      this.menu = null;
      this.searchEl = null;
      this.itemsEl = null;
      this.entries = [];
      this.visible = [];
      this.activeIndex = -1;
      this.filter = '';
      this.choiceGrid = null;

      if (this.scene === 'choice') {
        this.renderChoice();
      } else {
        this.renderTrigger();
        this.bindSelectSync();
        this.bindLabel();
      }
      this.observe();
    }

    isLoading() {
      const select = this.select;
      if (select.dataset.loading === '1') return true;
      return select.options.length === 0;
    }

    syncScene() {
      const next = sceneOf(this.select);
      if (next === this.scene) return;
      this.scene = next;
      this.select.dataset.scene = next;
      this.root.className = this.root.className.replace(/cb-scene-[^\s]+/g, '').trim();
      this.root.classList.add('cb-select', 'cb-scene-' + next);
    }

    bindSelectSync() {
      this.select.addEventListener('change', () => this.syncValue());
      this.select.addEventListener('input', () => this.syncValue());
    }

    bindLabel() {
      const id = this.select.id;
      const label = (id && document.querySelector(`label[for="${CSS.escape(id)}"]`)) || this.select.closest('label');
      if (!label || label.dataset.cbSelectLabel === '1') return;
      label.dataset.cbSelectLabel = '1';
      label.addEventListener('click', event => {
        if (event.target.closest('.cb-select')) {
          event.preventDefault();
          return;
        }
        if (event.target.closest('select')) return;
        event.preventDefault();
        if (this.trigger) {
          this.trigger.focus({ preventScroll: true });
          this.open(false);
        }
      });
    }

    observe() {
      this.observer = new MutationObserver(() => this.scheduleRefresh());
      this.observer.observe(this.select, {
        childList: true, subtree: true, characterData: true,
        attributes: true, attributeFilter: ['disabled', 'label', 'selected', 'data-loading', 'data-placeholder'],
      });
    }

    scheduleRefresh() {
      if (this.refreshQueued) return;
      this.refreshQueued = true;
      requestAnimationFrame(() => {
        this.refreshQueued = false;
        this.refresh();
      });
    }

    refresh() {
      this.syncScene();
      if (this.scene === 'choice') {
        this.renderChoice();
      } else {
        this.renderTrigger();
        if (this.menu && !this.menu.hidden) this.renderMenuItems();
      }
    }

    renderTrigger() {
      if (!this.trigger) {
        this.trigger = document.createElement('button');
        this.trigger.type = 'button';
        this.trigger.className = 'cb-trigger';
        this.trigger.id = this.id;
        this.trigger.setAttribute('role', 'combobox');
        this.trigger.setAttribute('aria-haspopup', 'listbox');
        this.trigger.setAttribute('aria-expanded', 'false');
        this.trigger.setAttribute('aria-controls', this.menuId);
        this.trigger.addEventListener('click', event => {
          if (event.target.closest('.cb-clear')) return;
          this.toggle();
        });
        this.trigger.addEventListener('keydown', event => this.onTriggerKey(event));
        this.root.appendChild(this.trigger);
      }
      const select = this.select;
      const scene = this.scene;
      const disabled = select.disabled;
      const loading = this.isLoading();
      const active = scene === 'filter' && !isDefaultValue(select);
      const meta = scene === 'hero-mode' ? (HERO_MODE[select.value] || HERO_MODE.ask) : null;
      const text = triggerText(this);
      const icon = sceneIcon(scene, select, select.value, meta && meta.brand);
      this.trigger.disabled = disabled;
      this.trigger.classList.toggle('is-loading', loading);
      this.trigger.classList.toggle('is-active', active);
      this.trigger.setAttribute('aria-label', labelText(select));
      this.trigger.setAttribute('aria-expanded', 'false');
      this.trigger.innerHTML = [
        icon,
        `<span class="cb-value${MODEL_SCENES.has(scene) && !select.value ? ' is-muted' : ''}">${esc(text)}</span>`,
        active ? '<span class="cb-clear" role="button" tabindex="0" aria-label="清除筛选">' + ICONS.close + '</span>' : '',
        loading ? '<span class="cb-spinner" aria-hidden="true"></span>' : ICONS.chevron,
      ].join('');
      this.root.classList.toggle('is-active', active);
      this.root.classList.toggle('is-selected', scene === 'chip-more' && !!select.value);
      const clear = this.trigger.querySelector('.cb-clear');
      if (clear) {
        clear.addEventListener('click', event => {
          event.preventDefault(); event.stopPropagation();
          this.reset();
        });
        clear.addEventListener('keydown', event => {
          if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault(); event.stopPropagation(); this.reset();
          }
        });
      }
    }

    syncValue() {
      this.refresh();
      if (this.menu && !this.menu.hidden) this.renderMenuItems();
    }

    reset() {
      const value = defaultValue(this.select);
      this.select.value = value;
      this.select.dispatchEvent(new Event('change', { bubbles: true }));
      this.close();
      this.refresh();
    }

    ensureMenu() {
      if (this.menu) return;
      this.menu = document.createElement('div');
      this.menu.className = 'cb-menu';
      this.menu.id = this.menuId;
      this.menu.setAttribute('role', 'listbox');
      this.menu.hidden = true;
      this.menu.tabIndex = -1;
      this.menu.addEventListener('keydown', event => this.onMenuKey(event));
      this.menu.addEventListener('mousedown', event => {
        if (event.target.closest('.cb-opt')) event.preventDefault();
      });
      this.searchEl = null;
      this.itemsEl = document.createElement('div');
      this.itemsEl.className = 'cb-menu-items';
      this.menu.appendChild(this.itemsEl);
      document.body.appendChild(this.menu);
    }

    open(preferLast) {
      if (this.select.disabled || this.isLoading()) return;
      closeOpen(this);
      this.ensureMenu();
      this.filter = '';
      this.renderMenuItems();
      this.menu.hidden = false;
      this.menu.classList.add('is-open');
      this.root.classList.add('is-open');
      this.trigger.setAttribute('aria-expanded', 'true');
      openInstance = this;
      this.position();
      requestAnimationFrame(() => {
        if (this.searchEl) this.searchEl.focus();
        else this.menu.focus({ preventScroll: true });
        const index = preferLast ? this.visible.length - 1 : this.activeIndex;
        this.setActive(index < 0 ? 0 : index);
      });
    }

    close(restoreFocus) {
      if (!this.menu) return;
      this.menu.hidden = true;
      this.menu.classList.remove('is-open');
      this.root.classList.remove('is-open');
      if (this.trigger) this.trigger.setAttribute('aria-expanded', 'false');
      if (openInstance === this) openInstance = null;
      if (restoreFocus && this.trigger) this.trigger.focus({ preventScroll: true });
    }

    toggle() {
      if (this.menu && !this.menu.hidden) this.close(true);
      else this.open(false);
    }

    position() {
      if (!this.menu || this.menu.hidden) return;
      const rect = this.trigger.getBoundingClientRect();
      this.menu.style.visibility = 'hidden';
      this.menu.style.left = '0px';
      this.menu.style.top = '0px';
      const menuRect = this.menu.getBoundingClientRect();
      const margin = 8;
      const gap = 6;
      const widths = {
        'hero-mode': 260, 'hero-model': 280, composer: 260, floater: 260,
        form: Math.max(260, rect.width), filter: 220, header: 220, 'chip-more': 240,
      };
      const preferred = widths[this.scene] || menuRect.width || 240;
      const width = Math.min(preferred, window.innerWidth - margin * 2);
      this.menu.style.width = `${Math.round(width)}px`;
      let left = rect.left;
      if (left + width > window.innerWidth - margin) left = window.innerWidth - margin - width;
      left = Math.max(margin, left);
      const preferTop = this.scene === 'hero-mode' || this.scene === 'hero-model' || this.scene === 'composer';
      const below = rect.bottom + gap;
      const above = rect.top - menuRect.height - gap;
      let top = below;
      if (preferTop && above >= margin) top = above;
      else if (below + menuRect.height > window.innerHeight - margin && above >= margin) top = above;
      this.menu.classList.toggle('is-up', top < rect.top);
      this.menu.style.left = `${Math.round(left)}px`;
      this.menu.style.top = `${Math.round(top)}px`;
      this.menu.style.minWidth = `${Math.round(rect.width)}px`;
      this.menu.style.visibility = '';
    }

    renderMenuItems() {
      if (!this.menu) return;
      this.entries = optionEntries(this.select);
      const query = this.filter.trim().toLowerCase();
      this.visible = [];
      const fragment = document.createDocumentFragment();
      let lastGroup = null;
      let addedModelGroup = false;
      const scene = this.scene;
      const showSearch = this.entries.length > 8 || scene === 'chip-more';

      // Search input lives above the list and is created only when needed.
      if (showSearch && !this.searchEl) {
        const wrap = document.createElement('div');
        wrap.className = 'cb-search-wrap';
        wrap.innerHTML = ICONS.search + '<input class="cb-search" type="text" autocomplete="off" spellcheck="false" placeholder="搜索…" aria-label="搜索选项">';
        this.searchEl = wrap.querySelector('input');
        this.searchEl.addEventListener('input', () => {
          this.filter = this.searchEl.value || '';
          this.renderMenuItems();
          if (this.searchEl) this.searchEl.focus();
        });
        this.menu.insertBefore(wrap, this.itemsEl);
      } else if (!showSearch && this.searchEl) {
        this.searchEl.parentElement.remove();
        this.searchEl = null;
      }

      this.entries.forEach(entry => {
        const hay = `${entry.title} ${entry.count} ${entry.desc}`.toLowerCase();
        if (query && !hay.includes(query)) return;
        if (entry.group && entry.group !== lastGroup) {
          const group = document.createElement('div');
          group.className = 'cb-group-label';
          group.textContent = entry.group;
          fragment.appendChild(group);
          lastGroup = entry.group;
        } else if (!entry.group && MODEL_SCENES.has(scene) && !addedModelGroup && entry.option.value !== '') {
          const group = document.createElement('div');
          group.className = 'cb-group-label';
          group.textContent = sceneGroupLabel(scene, this.select);
          fragment.appendChild(group);
          lastGroup = '__model__';
          addedModelGroup = true;
        }
        if (scene === 'header') {
          const dateInfo = dateMeta(entry.option.value, entry.title);
          entry.title = dateInfo.title;
          entry.desc = dateInfo.desc;
          entry.today = dateInfo.today;
        } else if (scene === 'floater') {
          // S4 浮层只保留名称，不展示简介行。
          entry.desc = '';
        }
        const isSelected = String(entry.option.value) === String(this.select.value) && entry.option.selected;
        const item = document.createElement('div');
        item.className = 'cb-opt' + (entry.option.disabled ? ' is-disabled' : '') + (isSelected ? ' is-selected' : '') + (entry.desc ? ' has-desc' : '');
        item.id = `${this.menuId}-opt-${this.visible.length}`;
        item.setAttribute('role', 'option');
        item.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        if (entry.option.disabled) item.setAttribute('aria-disabled', 'true');
        const visual = menuIcon(scene, this.select, entry);
        item.innerHTML = [
          visual ? `<span class="cb-opt-icon">${visual}</span>` : '',
          `<span class="cb-opt-main"><span class="cb-opt-title">${esc(entry.title)}</span>${entry.desc ? `<span class="cb-opt-desc">${esc(entry.desc)}</span>` : ''}</span>`,
          `<span class="cb-opt-side">${entry.today ? '<span class="cb-opt-tag">今天</span>' : ''}${entry.tag ? `<span class="cb-opt-tag">${esc(entry.tag)}</span>` : ''}${entry.count ? `<span class="cb-opt-count">${esc(entry.count)}</span>` : ''}${isSelected ? ICONS.check : ''}</span>`,
        ].join('');
        item.addEventListener('mousedown', event => event.preventDefault());
        item.addEventListener('click', () => {
          if (entry.option.disabled) return;
          this.choose(entry.option);
        });
        const itemIndex = this.visible.length;
        item.addEventListener('mousemove', () => this.setActive(itemIndex));
        fragment.appendChild(item);
        this.visible.push(item);
        if (MODEL_SCENES.has(scene) && entry.option.value === '' && this.visible.length) {
          const divider = document.createElement('div');
          divider.className = 'cb-divider';
          fragment.appendChild(divider);
        }
      });

      if (!this.visible.length) {
        const empty = document.createElement('div');
        empty.className = 'cb-empty';
        empty.textContent = query ? '没有匹配项' : '暂无可选项';
        fragment.appendChild(empty);
      }
      this.itemsEl.replaceChildren(fragment);
      const selected = this.visible.findIndex(el => el.classList.contains('is-selected'));
      this.activeIndex = selected >= 0 ? selected : (this.visible.length ? 0 : -1);
      this.setActive(this.activeIndex);
      if (this.menu && !this.menu.hidden) requestAnimationFrame(() => this.position());
    }

    choose(option) {
      if (!option || option.disabled) return;
      const value = String(option.value);
      if (String(this.select.value) !== value) {
        this.select.value = value;
        this.select.dispatchEvent(new Event('change', { bubbles: true }));
      }
      this.close(true);
      this.refresh();
    }

    setActive(index) {
      if (!this.visible.length) {
        this.activeIndex = -1;
        if (this.trigger) this.trigger.removeAttribute('aria-activedescendant');
        return;
      }
      const next = Math.max(0, Math.min(this.visible.length - 1, Number(index) || 0));
      this.visible.forEach((el, i) => el.classList.toggle('is-active', i === next));
      this.activeIndex = next;
      const active = this.visible[next];
      if (this.menu) this.menu.setAttribute('aria-activedescendant', active.id);
      if (this.trigger) this.trigger.setAttribute('aria-activedescendant', active.id);
      active.scrollIntoView({ block: 'nearest' });
    }

    move(delta) {
      if (!this.visible.length) return;
      let next = this.activeIndex + delta;
      if (next < 0) next = this.visible.length - 1;
      if (next >= this.visible.length) next = 0;
      this.setActive(next);
    }

    onTriggerKey(event) {
      if (event.key === 'Enter' || event.key === ' ' || event.key === 'ArrowDown') {
        event.preventDefault(); this.open(false);
      } else if (event.key === 'ArrowUp') {
        event.preventDefault(); this.open(true);
      }
    }

    onMenuKey(event) {
      if (event.key === 'ArrowDown') { event.preventDefault(); this.move(1); return; }
      if (event.key === 'ArrowUp') { event.preventDefault(); this.move(-1); return; }
      if (event.key === 'Home') { event.preventDefault(); this.setActive(0); return; }
      if (event.key === 'End') { event.preventDefault(); this.setActive(this.visible.length - 1); return; }
      if (event.key === 'Enter' || event.key === ' ') {
        if (event.target.closest('.cb-search')) return;
        event.preventDefault();
        const active = this.visible[this.activeIndex];
        if (active) active.click();
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault(); this.close(true); return;
      }
      if (event.key.length === 1 && !event.metaKey && !event.ctrlKey && !event.altKey) {
        this.typeahead(event.key);
      }
    }

    typeahead(char) {
      const needle = char.toLowerCase();
      const start = (this.activeIndex + 1) % Math.max(this.visible.length, 1);
      for (let offset = 0; offset < this.visible.length; offset += 1) {
        const index = (start + offset) % this.visible.length;
        const text = (this.visible[index].textContent || '').toLowerCase();
        if (text.startsWith(needle)) { this.setActive(index); return; }
      }
    }

    renderChoice() {
      if (!this.choiceGrid) {
        this.choiceGrid = document.createElement('div');
        this.choiceGrid.className = 'cb-choice-grid';
        this.choiceGrid.setAttribute('role', 'radiogroup');
        this.choiceGrid.setAttribute('aria-label', labelText(this.select));
        this.choiceGrid.addEventListener('keydown', event => this.onChoiceKey(event));
        this.root.appendChild(this.choiceGrid);
      }
      const options = Array.from(this.select.options);
      this.choiceGrid.replaceChildren();
      options.forEach(option => {
        const meta = splitOption(option);
        const choice = CHOICE_META[option.value] || {};
        const card = document.createElement('button');
        card.type = 'button';
        card.className = 'cb-choice-card' + (option.selected ? ' is-selected' : '') + (option.disabled ? ' is-disabled' : '');
        card.setAttribute('role', 'radio');
        card.setAttribute('aria-checked', option.selected ? 'true' : 'false');
        card.dataset.value = option.value;
        card.tabIndex = option.selected ? 0 : -1;
        card.innerHTML = [
          `<span class="cb-choice-icon">${ICONS[choice.icon] || ICONS.sparkle}</span>`,
          `<span class="cb-choice-copy"><b>${esc(meta.title)}</b><small>${esc(choice.desc || meta.desc || '')}</small></span>`,
          '<span class="cb-choice-check">' + ICONS.check + '</span>',
        ].join('');
        card.addEventListener('click', () => this.chooseChoice(option));
        this.choiceGrid.appendChild(card);
      });
    }

    chooseChoice(option) {
      if (!option || option.disabled) return;
      this.select.value = option.value;
      this.select.dispatchEvent(new Event('change', { bubbles: true }));
      this.refresh();
      requestAnimationFrame(() => {
        const selected = this.choiceGrid && this.choiceGrid.querySelector('.cb-choice-card.is-selected');
        if (selected) selected.focus({ preventScroll: true });
      });
    }

    onChoiceKey(event) {
      const cards = Array.from(this.choiceGrid.querySelectorAll('.cb-choice-card:not(.is-disabled)'));
      const current = cards.findIndex(card => card.getAttribute('aria-checked') === 'true');
      let next = current;
      if (event.key === 'ArrowRight' || event.key === 'ArrowDown') next = (current + 1) % cards.length;
      else if (event.key === 'ArrowLeft' || event.key === 'ArrowUp') next = (current - 1 + cards.length) % cards.length;
      else if (event.key === 'Home') next = 0;
      else if (event.key === 'End') next = cards.length - 1;
      else if (event.key === ' ' || event.key === 'Enter') {
        event.preventDefault();
        if (cards[current]) cards[current].click();
        return;
      } else return;
      event.preventDefault();
      const target = cards[next];
      if (target) {
        target.focus();
        const value = target.dataset.value;
        const option = Array.from(this.select.options).find(item => String(item.value) === String(value));
        if (option) this.chooseChoice(option);
      }
    }
  }

  function menuIcon(scene, select, entry) {
    if (scene === 'hero-mode') {
      const meta = HERO_MODE[entry.option.value] || HERO_MODE.ask;
      return ICONS[meta.icon] || '';
    }
    if (MODEL_SCENES.has(scene)) {
      return (MODEL_META[select.id] || {}).icon ? ICONS[(MODEL_META[select.id] || {}).icon] : '';
    }
    if (scene === 'header') return ICONS.calendar;
    return '';
  }

  function closeOpen(except) {
    if (openInstance && openInstance !== except) openInstance.close(false);
  }

  function instanceOf(select) {
    if (!select) return null;
    return instances.get(select) || null;
  }

  function enhance(select) {
    if (!select || select.tagName !== 'SELECT' || select.classList.contains('cb-select-native')) return null;
    let instance = instances.get(select);
    if (!instance) {
      instance = new CbSelect(select);
      instances.set(select, instance);
    } else {
      instance.refresh();
    }
    return instance;
  }

  function enhanceAll(root) {
    const scope = root || document;
    let count = 0;
    scope.querySelectorAll('select').forEach(select => {
      if (select.closest('.cb-select') && select.classList.contains('cb-select-native')) return;
      if (enhance(select)) count += 1;
    });
    return count;
  }

  function init() {
    enhanceAll(document);
    if (bodyObserver) return;
    bodyObserver = new MutationObserver(mutations => {
      for (const mutation of mutations) {
        for (const node of mutation.addedNodes) {
          if (!(node instanceof Element)) continue;
          if (node.tagName === 'SELECT') enhance(node);
          else if (node.querySelector && node.querySelector('select')) enhanceAll(node);
        }
      }
    });
    bodyObserver.observe(document.body, { childList: true, subtree: true });
    document.addEventListener('mousedown', event => {
      if (!openInstance) return;
      if (openInstance.menu.contains(event.target) || openInstance.trigger.contains(event.target)) return;
      openInstance.close(false);
    });
    window.addEventListener('resize', () => { if (openInstance) openInstance.position(); });
    window.addEventListener('scroll', () => { if (openInstance) openInstance.close(false); }, true);
    document.addEventListener('focusin', event => {
      if (!openInstance) return;
      if (openInstance.menu.contains(event.target) || openInstance.trigger.contains(event.target)) return;
      openInstance.close(false);
    });
  }

  const api = {
    enhance,
    enhanceAll,
    sync(selectOrId) {
      const select = typeof selectOrId === 'string' ? document.getElementById(selectOrId) : selectOrId;
      const instance = instanceOf(select);
      if (instance) instance.syncValue();
    },
    refreshAll(root) { (root || document).querySelectorAll('select').forEach(select => instances.get(select)?.refresh()); },
    open(selectOrId) {
      const select = typeof selectOrId === 'string' ? document.getElementById(selectOrId) : selectOrId;
      instances.get(select)?.open(false);
    },
    closeAll() { closeOpen(null); },
    instances,
  };
  window.CbSelect = api;

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    setTimeout(init, 0);
  }
})();

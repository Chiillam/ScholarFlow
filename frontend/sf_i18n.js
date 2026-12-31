/**
 * ScholarFlow language switch: Traditional Chinese (default) and English.
 * Choice persists in localStorage and applies to the hub plus embedded platforms.
 */
(function () {
  'use strict';

  const STORAGE_KEY = 'scholarflow_lang_v1';
  const ZH = 'zh-Hant';
  const EN = 'en';
  const CATALOG = window.SF_I18N_EN || {};
  const PHRASES = Object.keys(CATALOG)
    .filter((key) => key.length >= 2)
    .sort((a, b) => b.length - a.length);

  const origText = new WeakMap();
  const origAttr = new WeakMap();
  const ATTRS = ['placeholder', 'title', 'aria-label', 'alt', 'aria-description'];
  // Surfaces that render stored titles, names, tags, and record labels.
  const USER_SURFACE = '[data-open-note], [data-pm-note], [data-open-excal], [data-filter-tag], [data-hist-tag], [data-rm-note-tag], [data-open-paper], [data-sel-node], [data-sel-proj], [data-tag], [data-keyword], [data-kn-view], [data-sf-user]';

  let lang = readLang();
  let applying = false;
  let observer = null;
  let scheduled = 0;
  let userStringCache = null;

  function invalidateUserStrings() {
    userStringCache = null;
  }

  function readLang() {
    try {
      const saved = localStorage.getItem(STORAGE_KEY);
      if (saved === EN || saved === 'en-US') return EN;
    } catch (_) {}
    return ZH;
  }

  function isEnglish() {
    return lang === EN;
  }

  function hasHan(text) {
    return /[\u4e00-\u9fff]/.test(text || '');
  }

  function lookup(text) {
    if (!text) return '';
    if (Object.prototype.hasOwnProperty.call(CATALOG, text)) return CATALOG[text];
    const collapsed = text.replace(/\s+/g, ' ').trim();
    if (collapsed !== text && Object.prototype.hasOwnProperty.call(CATALOG, collapsed)) {
      return CATALOG[collapsed];
    }
    return '';
  }

  function collectUserStrings() {
    if (userStringCache) return userStringCache;
    const out = new Set();
    const add = (value) => {
      const s = String(value || '').trim();
      if (s.length >= 1) out.add(s);
    };
    const readJson = (key) => {
      try {
        // Match the hub: current localStorage wins over a stale memory copy.
        let raw = null;
        try { raw = localStorage.getItem(key); } catch (_) {}
        if (raw == null && window.__SF_MEM__ && window.__SF_MEM__[key] != null) {
          raw = window.__SF_MEM__[key];
        }
        return raw ? JSON.parse(raw) : null;
      } catch (_) {
        return null;
      }
    };
    try {
      const state = readJson('scholarflow_state_v2') || {};
      (state.topics || []).forEach((topic) => {
        add(topic && topic.name);
        add(topic && topic.description);
        (topic && topic.keywords ? topic.keywords : []).forEach(add);
      });
      (state.papers || []).forEach((paper) => {
        add(paper && paper.title);
        const authors = paper && paper.authors;
        if (Array.isArray(authors)) authors.forEach(add);
        else add(authors);
        (paper && paper.tags ? paper.tags : []).forEach(add);
      });
      (state.excalidrawRecords || []).forEach((rec) => {
        add(rec && rec.name);
        (rec && rec.tags ? rec.tags : []).forEach(add);
      });
    } catch (_) {}
    const addItems = (list) => {
      (Array.isArray(list) ? list : []).forEach((item) => {
        add(item && item.title);
        add(item && item.text);
        add(item && (item.content || item.notes));
        add(item && item.noteType);
        (item && item.tags ? item.tags : []).forEach(add);
      });
    };
    addItems(readJson('scholarflow_unified_items_v1'));
    addItems(readJson('scholarflow_inbox_v1'));
    addItems(readJson('scholarflow_quick_inbox_v1'));
    try {
      const boards = readJson('scholarflow_sketch_v1') || {};
      const records = boards.excalidrawRecords || boards.records || [];
      (Array.isArray(records) ? records : []).forEach((rec) => {
        add(rec && rec.name);
        (rec && rec.tags ? rec.tags : []).forEach(add);
      });
    } catch (_) {}
    userStringCache = out;
    return out;
  }

  function protectUser(text, userStrings) {
    const slots = [];
    let next = text;
    const stash = (value) => {
      const token = '\u0000' + slots.length + '\u0000';
      slots.push(value);
      return token;
    };
    const protectQuoted = (pattern) => {
      next = next.replace(pattern, (full, inner) => {
        if (/^\u0000\d+\u0000$/.test(inner)) return full;
        return full.charAt(0) + stash(inner) + full.charAt(full.length - 1);
      });
    };
    // Quote the stored name before replacing bare copies, so the quote pass
    // cannot stash a placeholder and leave it unrestored.
    protectQuoted(/「([^」]+)」/g);
    protectQuoted(/“([^”]+)”/g);
    const names = Array.from(userStrings).sort((a, b) => b.length - a.length);
    names.forEach((name) => {
      if (!name || name.length < 1 || !next.includes(name)) return;
      // Keep very short UI words translatable when they are the whole node.
      if (name.length <= 2 && lookup(name) && next.trim() === name) return;
      next = next.split(name).join(stash(name));
    });
    return { text: next, slots: slots };
  }

  function restoreUser(text, slots) {
    let next = text;
    for (let i = 0; i < 4; i++) {
      const restored = next.replace(/\u0000(\d+)\u0000/g, (_, idx) => (
        Object.prototype.hasOwnProperty.call(slots, idx) ? slots[Number(idx)] : ''
      ));
      if (restored === next) break;
      next = restored;
    }
    return next;
  }

  function translatePatterns(text) {
    return text
      .replace(/共\s*(\d+)\s*篇/g, '$1 papers')
      .replace(/(\d+)\s*篇文獻/g, '$1 papers')
      .replace(/(\d+)\s*篇/g, '$1 papers')
      .replace(/(\d+)\s*則/g, '$1 items')
      .replace(/(\d+)\s*筆/g, '$1 items')
      .replace(/(\d+)\s*個專案/g, '$1 projects')
      .replace(/(\d+)\s*個/g, '$1')
      .replace(/(\d+)\s*物件/g, '$1 objects')
      .replace(/(\d+)\s*字\/詞/g, '$1 words')
      .replace(/(\d+)\s*字/g, '$1 words')
      .replace(/(\d+)\s*段/g, '$1 paragraphs')
      .replace(/(\d+)\s*天/g, '$1 days')
      .replace(/(\d+)\s*次/g, '$1 times')
      .replace(/(\d+)\s*分/g, '$1 min')
      .replace(/(\d+)月/g, '$1')
      .replace(/剩\s*(\d+)\s*天/g, '$1 days left')
      .replace(/全部\s*(\d+)/g, 'All $1')
      .replace(/完成\s*(\d+)/g, 'Done $1')
      .replace(/進行\s*(\d+)/g, 'In progress $1')
      .replace(/未始\s*(\d+)/g, 'Not started $1')
      .replace(/引用\s*(\d+)/g, 'Citations $1')
      .replace(/第\s*(\d+)\s*頁/g, 'p. $1')
      .replace(/(\d+)\s*分鐘前/g, '$1 min ago')
      .replace(/(\d+)\s*小時前/g, '$1 hr ago')
      .replace(/(\d+)\s*天前/g, '$1 days ago')
      .replace(/刪除畫布紀錄「([^」]+)」？/g, 'Delete canvas “$1”?');
  }

  function translatePhrases(text) {
    let next = text;
    for (let i = 0; i < PHRASES.length; i++) {
      const zh = PHRASES[i];
      if (next.indexOf(zh) !== -1) next = next.split(zh).join(CATALOG[zh]);
    }
    return next;
  }

  function translateString(input, opts) {
    if (!isEnglish()) return input;
    const raw = String(input == null ? '' : input);
    if (!hasHan(raw)) return raw;
    const deleteCanvas = raw.trim().match(/^刪除畫布紀錄「([^」]+)」？$/);
    if (deleteCanvas) return 'Delete canvas “' + deleteCanvas[1] + '”?';
    const userContent = !!(opts && opts.userContent);
    const userStrings = collectUserStrings();
    const trimmed = raw.trim();
    if (userContent || (userStrings.has(trimmed) && opts && opts.preferUser)) return raw;

    const exact = lookup(trimmed);
    if (exact && !(opts && opts.skipExactUser && userStrings.has(trimmed))) {
      return raw.replace(trimmed, exact);
    }

    const prefix = raw.match(/^(\s*[+＋⌂⚡✦★☆☰✎✓✨⧉←→？?！!\-–—\d.\s]*)([\s\S]+?)(\s*)$/);
    if (prefix) {
      const mid = prefix[2].trim();
      const midExact = lookup(mid);
      if (midExact && !(opts && opts.skipExactUser && userStrings.has(mid))) {
        return prefix[1] + midExact + prefix[3];
      }
    }

    if (userStrings.has(trimmed) && !lookup(trimmed)) return raw;

    const protectedText = protectUser(raw, userStrings);
    let next = translatePatterns(protectedText.text);
    next = translatePhrases(next);
    next = restoreUser(next, protectedText.slots);
    // Keep the original Chinese when only part of a sentence has a catalog hit.
    // Partial replacement produced mixed fragments such as "Literature review自動化".
    if (hasHan(next)) return raw;
    return next;
  }

  function shouldSkipElement(el) {
    if (!el || el.nodeType !== 1) return false;
    if (el.closest('#sf-lang-switch, [data-sf-i18n-skip], [data-sf-user], script, style, noscript, code, pre, textarea, .excalidraw, .excalidraw-wrapper')) {
      return true;
    }
    if (el.isContentEditable) return true;
    const tag = el.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
    return false;
  }

  function markUserContent(root) {
    const scope = root && root.querySelectorAll ? root : document;
    const mark = (node) => {
      if (node && node.setAttribute) node.setAttribute('data-sf-user', '');
    };
    scope.querySelectorAll('[data-open-note] .font-semibold, [data-pm-note] .font-semibold, [data-open-excal] .font-semibold').forEach(mark);
    scope.querySelectorAll('[data-filter-tag], [data-rm-note-tag], [data-open-paper], [data-sel-node]').forEach(mark);
    scope.querySelectorAll('[data-sel-proj] span.truncate').forEach(mark);
    scope.querySelectorAll('#note-tag-preview span, #excal-history-tags button, #excal-history-list [data-filter-tag]').forEach(mark);
    scope.querySelectorAll('#sf-ai-msgs').forEach((box) => {
      box.querySelectorAll('[data-ai-role="user"], .sf-ai-user').forEach(mark);
    });
    scope.querySelectorAll('[data-hist-tag], [data-tag], [data-keyword]').forEach(mark);
    const userStrings = collectUserStrings();
    scope.querySelectorAll('select option').forEach((opt) => {
      const value = String(opt.value || '');
      const label = (opt.textContent || '').trim();
      if (!value || value === 'all' || value === '__none__' || value === 'none' || value === '__unlinked__') return;
      // Topic, paper, and record ids keep the stored label even when it matches a UI phrase.
      if (/^(top_|topic_|paper_|nte_|note_|ex_|rec_|ms_|para_)/.test(value) || userStrings.has(label)) {
        if (label !== value || /^(top_|topic_|paper_|nte_|note_|ex_|rec_|ms_|para_)/.test(value)) {
          mark(opt);
          return;
        }
      }
      // Tag filters store the tag itself. Role menus use a UI prefix, so they still translate.
      if (userStrings.has(value) && (label === value || label === '#' + value)) mark(opt);
    });
    const markIfUserLabel = (el) => {
      if (!el || el.closest('#sf-lang-switch, #sf-switcher, #sf-sidebar, nav, [role="toolbar"]')) return;
      const text = (el.textContent || '').trim();
      const bare = text.replace(/^#/, '');
      if (keepStoredLabel(el, text, bare, userStrings)) mark(el);
    };
    scope.querySelectorAll('h1, h2, h3, h4, h5, p, span, div, li, td, strong').forEach((el) => {
      if (el.children.length > 3) return;
      markIfUserLabel(el);
    });
  }

  function rememberAttr(el, attr, value) {
    let bag = origAttr.get(el);
    if (!bag) {
      bag = {};
      origAttr.set(el, bag);
    }
    if (!(attr in bag)) bag[attr] = value;
  }

  function applyAttrs(el) {
    if (!el || el.nodeType !== 1 || el.closest('#sf-lang-switch, [data-sf-i18n-skip], .excalidraw, .excalidraw-wrapper')) return;
    ATTRS.forEach((attr) => {
      if (!el.hasAttribute(attr)) return;
      const current = el.getAttribute(attr);
      if (isEnglish()) {
        if (hasHan(current)) {
          rememberAttr(el, attr, current);
          const translated = translateString(current);
          if (translated !== current) el.setAttribute(attr, translated);
        }
      } else {
        const bag = origAttr.get(el);
        if (bag && attr in bag) el.setAttribute(attr, bag[attr]);
      }
    });
    if (el.tagName === 'OPTION' && !el.hasAttribute('data-sf-user') && !el.closest('[data-sf-user]')) {
      const current = el.textContent;
      if (isEnglish()) {
        if (hasHan(current)) {
          if (!origText.has(el)) origText.set(el, current);
          const translated = translateString(current);
          if (translated !== current) el.textContent = translated;
        }
      } else if (origText.has(el)) {
        el.textContent = origText.get(el);
      }
    }
  }

  function isUiChrome(el) {
    if (!el) return false;
    if (el.closest('#sf-switcher, #sf-sidebar, nav, [role="toolbar"], [role="tablist"], [role="menubar"]')) return true;
    const tag = el.tagName;
    return tag === 'BUTTON' || tag === 'A' || tag === 'LABEL' || tag === 'OPTION' || tag === 'TH' || tag === 'LEGEND';
  }

  function isUserSurface(el) {
    return !!(el && el.closest && el.closest(USER_SURFACE));
  }

  function keepStoredLabel(el, text, bare, userStrings) {
    if (!el || !userStrings) return false;
    if (!(userStrings.has(text) || userStrings.has(bare))) return false;
    // Stored titles stay on every user surface, including short catalog matches.
    if (isUserSurface(el)) return true;
    const shortCatalog = String(bare || '').length <= 2 && !!lookup(bare);
    // A short catalog label, such as empty-state 無, still translates off user surfaces.
    if (shortCatalog) return false;
    // A matching chrome label can still translate.
    if (isUiChrome(el) || el.closest('button, a, label')) return false;
    return true;
  }

  function applyTextNode(node) {
    const parent = node.parentElement;
    if (!parent || shouldSkipElement(parent) || parent.closest('[data-sf-user]')) return;
    if (parent.tagName === 'OPTION') return;
    const current = node.nodeValue;
    if (isEnglish()) {
      if (!hasHan(current)) return;
      const trimmed = String(current || '').trim();
      const bare = trimmed.replace(/^#/, '');
      const userStrings = collectUserStrings();
      // Short stored titles stay on user surfaces. Matching chrome labels still translate.
      if (keepStoredLabel(parent, trimmed, bare, userStrings)) {
        return;
      }
      if (!origText.has(node)) origText.set(node, current);
      const translated = translateString(current);
      if (translated !== current) node.nodeValue = translated;
    } else if (origText.has(node)) {
      node.nodeValue = origText.get(node);
    }
  }

  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) {
      applyTextNode(root);
      return;
    }
    if (root.nodeType !== 1 && root.nodeType !== 9 && root.nodeType !== 11) return;
    if (root.nodeType === 1) applyAttrs(root);
    const tree = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    let node = tree.currentNode;
    while (node) {
      if (node.nodeType === 1) applyAttrs(node);
      else if (node.nodeType === 3) applyTextNode(node);
      node = tree.nextNode();
    }
  }

  function applyDocument(doc) {
    if (!doc || !doc.documentElement) return;
    applying = true;
    invalidateUserStrings();
    try {
      doc.documentElement.lang = isEnglish() ? 'en' : 'zh-Hant';
      if (doc.title && (isEnglish() ? hasHan(doc.title) : true)) {
        if (isEnglish()) {
          if (!doc.documentElement.hasAttribute('data-sf-title-zh')) {
            doc.documentElement.setAttribute('data-sf-title-zh', doc.title);
          }
          doc.title = translateString(doc.documentElement.getAttribute('data-sf-title-zh') || doc.title);
        } else if (doc.documentElement.hasAttribute('data-sf-title-zh')) {
          doc.title = doc.documentElement.getAttribute('data-sf-title-zh');
        }
      }
      markUserContent(doc);
      walk(doc.documentElement);
      ensureControl(doc);
      syncIframes(doc);
    } finally {
      applying = false;
    }
  }

  function syncIframes(doc) {
    doc.querySelectorAll('iframe').forEach((frame) => {
      try {
        const child = frame.contentDocument;
        if (child) applyDocument(child);
      } catch (_) {}
    });
  }

  function ensureControl(doc) {
    const hostDoc = doc || document;
    const bar = hostDoc.getElementById('sf-switcher');
    const mount = bar || hostDoc.body;
    if (!mount) return;
    if (!bar && hostDoc.defaultView && hostDoc.defaultView !== hostDoc.defaultView.top) return;
    let wrap = hostDoc.getElementById('sf-lang-switch');
    if (!wrap) {
      wrap = hostDoc.createElement('div');
      wrap.id = 'sf-lang-switch';
      wrap.setAttribute('data-sf-i18n-skip', '');
      wrap.setAttribute('role', 'group');
      wrap.setAttribute('aria-label', '中文 / English');
      wrap.style.cssText = 'display:inline-flex;align-items:center;gap:0;padding:2px;border:1px solid var(--border, #e6e4dd);border-radius:8px;background:var(--content, #f3f2ee);flex-shrink:0;';
      const makeBtn = (value, label) => {
        const btn = hostDoc.createElement('button');
        btn.type = 'button';
        btn.setAttribute('data-sf-lang', value);
        btn.textContent = label;
        btn.style.cssText = 'border:0;background:transparent;padding:3px 8px;border-radius:6px;font:600 11px/1.3 inherit;cursor:pointer;color:var(--muted-foreground, #64748b);';
        btn.addEventListener('click', (event) => {
          event.preventDefault();
          event.stopPropagation();
          setLang(value);
        });
        return btn;
      };
      wrap.appendChild(makeBtn(ZH, '中文'));
      wrap.appendChild(makeBtn(EN, 'English'));
    }
    if (bar) {
      // Keep the control outside #sf-switcher. The hub clears that bar, which
      // would otherwise remove the control and drop focus.
      const parent = bar.parentElement || mount;
      if (wrap.parentElement !== parent) parent.insertBefore(wrap, bar.nextSibling);
      const rect = bar.getBoundingClientRect();
      const hidden = !rect.width || !rect.height || hostDoc.defaultView.getComputedStyle(bar).display === 'none';
      wrap.style.position = 'fixed';
      // Stay with the top bar, and below the platform-picker backdrop (z-40).
      const barZ = parseInt(hostDoc.defaultView.getComputedStyle(bar).zIndex, 10);
      wrap.style.zIndex = String(Number.isFinite(barZ) ? Math.min(barZ, 30) : 30);
      wrap.style.margin = '0';
      if (hidden) {
        wrap.style.display = 'none';
        bar.style.marginRight = '';
      } else {
        wrap.style.display = 'inline-flex';
        const height = wrap.offsetHeight || 26;
        const width = wrap.offsetWidth || 132;
        wrap.style.top = Math.round(rect.top + Math.max(0, (rect.height - height) / 2)) + 'px';
        wrap.style.right = '12px';
        wrap.style.left = 'auto';
        // Shrink the bar itself so scrolling switcher links end before the control.
        bar.style.paddingRight = '';
        bar.style.marginRight = (width + 16) + 'px';
      }
      if (!wrap.dataset.sfPlaced) {
        wrap.dataset.sfPlaced = '1';
        const view = hostDoc.defaultView;
        if (view && !view.__sfLangPlaceBound) {
          view.__sfLangPlaceBound = true;
          view.addEventListener('resize', () => ensureControl(hostDoc));
          view.addEventListener('scroll', () => ensureControl(hostDoc), true);
        }
      }
    } else if (!wrap.parentElement) {
      wrap.style.position = 'fixed';
      wrap.style.top = '10px';
      wrap.style.right = '10px';
      wrap.style.zIndex = '80';
      mount.appendChild(wrap);
    }
    wrap.querySelectorAll('[data-sf-lang]').forEach((btn) => {
      const active = btn.getAttribute('data-sf-lang') === lang;
      btn.setAttribute('aria-pressed', active ? 'true' : 'false');
      btn.style.background = active ? 'var(--card, #fff)' : 'transparent';
      btn.style.color = active ? 'var(--foreground, #18181b)' : 'var(--muted-foreground, #64748b)';
      btn.style.boxShadow = active ? '0 0 0 1px var(--border, #e6e4dd)' : 'none';
    });
  }

  function scheduleApply() {
    if (scheduled) return;
    scheduled = requestAnimationFrame(() => {
      scheduled = 0;
      applyDocument(document);
    });
  }

  function startObserver() {
    if (observer || !document.documentElement) return;
    observer = new MutationObserver((mutations) => {
      if (applying) return;
      for (let i = 0; i < mutations.length; i++) {
        const m = mutations[i];
        const target = m.target;
        const bar = target && target.id === 'sf-switcher' ? target : (target && target.closest && target.closest('#sf-switcher'));
        if (bar) ensureControl(document);
        if (m.type === 'childList' || m.type === 'characterData' || m.type === 'attributes') {
          scheduleApply();
          return;
        }
      }
    });
    observer.observe(document.documentElement, {
      subtree: true,
      childList: true,
      characterData: true,
      attributes: true,
      attributeFilter: ATTRS.concat(['title']),
    });
  }

  function setLang(next, opts) {
    const value = next === EN ? EN : ZH;
    const persist = !opts || opts.persist !== false;
    const unchanged = lang === value && readLang() === value;
    lang = value;
    if (persist) {
      try {
        localStorage.setItem(STORAGE_KEY, value);
        if (window.__SF_MEM__) window.__SF_MEM__[STORAGE_KEY] = value;
      } catch (_) {}
      if (window.SFBackend && typeof window.SFBackend.syncKey === 'function') {
        window.SFBackend.syncKey(STORAGE_KEY, value);
      }
    }
    applyDocument(document);
    if (unchanged) return;
    try {
      window.dispatchEvent(new CustomEvent('sf-lang-change', { detail: { lang: value } }));
    } catch (_) {}
    document.querySelectorAll('iframe').forEach((frame) => {
      try {
        frame.contentWindow && frame.contentWindow.dispatchEvent(new CustomEvent('sf-lang-change', { detail: { lang: value } }));
      } catch (_) {}
    });
  }

  function wrapDialogs() {
    if (window.__sfI18nDialogsWrapped) return;
    window.__sfI18nDialogsWrapped = true;
    ['confirm', 'alert', 'prompt'].forEach((name) => {
      const native = window[name];
      if (typeof native !== 'function') return;
      window[name] = function (message) {
        const args = Array.prototype.slice.call(arguments);
        if (typeof message === 'string') args[0] = translateString(message);
        return native.apply(window, args);
      };
    });
  }

  window.SF_I18N = {
    lang: function () { return lang; },
    setLang: setLang,
    t: translateString,
    apply: function () { applyDocument(document); },
  };

  wrapDialogs();

  function boot() {
    applyDocument(document);
    startObserver();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }

  window.addEventListener('storage', (event) => {
    if (event.key === STORAGE_KEY) {
      lang = readLang();
      applyDocument(document);
      return;
    }
    if (event.key === 'scholarflow_state_v2' || event.key === 'scholarflow_unified_items_v1' || event.key === 'scholarflow_inbox_v1' || event.key === 'scholarflow_quick_inbox_v1' || event.key === 'scholarflow_sketch_v1') {
      invalidateUserStrings();
      scheduleApply();
    }
  });
  window.addEventListener('sf-lang-change', () => {
    lang = readLang();
    applyDocument(document);
  });
})();

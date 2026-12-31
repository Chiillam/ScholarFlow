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

  let lang = readLang();
  let applying = false;
  let observer = null;
  let scheduled = 0;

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
    const out = new Set();
    const add = (value) => {
      const s = String(value || '').trim();
      if (s.length >= 1) out.add(s);
    };
    try {
      const state = JSON.parse(localStorage.getItem('scholarflow_state_v2') || '{}');
      (state.topics || []).forEach((topic) => {
        add(topic && topic.name);
        (topic && topic.keywords ? topic.keywords : []).forEach(add);
      });
      (state.papers || []).forEach((paper) => {
        add(paper && paper.title);
        add(paper && paper.authors);
      });
    } catch (_) {}
    try {
      const notes = JSON.parse(localStorage.getItem('scholarflow_unified_items_v1') || '[]');
      (Array.isArray(notes) ? notes : []).forEach((item) => {
        add(item && item.title);
        (item && item.tags ? item.tags : []).forEach(add);
      });
    } catch (_) {}
    try {
      const inbox = JSON.parse(localStorage.getItem('scholarflow_quick_inbox_v1') || '[]');
      (Array.isArray(inbox) ? inbox : []).forEach((item) => {
        add(item && (item.text || item.title || item.content));
        (item && item.tags ? item.tags : []).forEach(add);
      });
    } catch (_) {}
    try {
      const boards = JSON.parse(localStorage.getItem('scholarflow_sketch_v1') || '{}');
      const records = boards.excalidrawRecords || boards.records || [];
      (Array.isArray(records) ? records : []).forEach((rec) => {
        add(rec && rec.name);
        (rec && rec.tags ? rec.tags : []).forEach(add);
      });
    } catch (_) {}
    return out;
  }

  function protectUser(text, userStrings) {
    const slots = [];
    let next = text;
    const names = Array.from(userStrings).sort((a, b) => b.length - a.length);
    names.forEach((name) => {
      if (!name || name.length < 1 || !next.includes(name)) return;
      // Keep very short UI words translatable when they are the whole node.
      if (name.length <= 2 && lookup(name) && next.trim() === name) return;
      const token = '\u0000' + slots.length + '\u0000';
      slots.push(name);
      next = next.split(name).join(token);
    });
    next = next.replace(/「([^」]+)」/g, (full, inner) => {
      const translated = lookup(inner);
      if (translated) return '「' + translated + '」';
      const token = '\u0000' + slots.length + '\u0000';
      slots.push(inner);
      return '「' + token + '」';
    });
    return { text: next, slots: slots };
  }

  function restoreUser(text, slots) {
    return text.replace(/\u0000(\d+)\u0000/g, (_, idx) => slots[Number(idx)] || '');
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

  function translateString(input) {
    if (!isEnglish()) return input;
    const raw = String(input == null ? '' : input);
    if (!hasHan(raw)) return raw;
    const exact = lookup(raw.trim());
    if (exact) return raw.replace(raw.trim(), exact);

    const prefix = raw.match(/^(\s*[+＋⌂⚡✦★☆☰✎✓✨⧉←→？?！!\-–—\d.\s]*)([\s\S]+?)(\s*)$/);
    if (prefix) {
      const mid = prefix[2].trim();
      const midExact = lookup(mid);
      if (midExact) return prefix[1] + midExact + prefix[3];
    }

    const userStrings = collectUserStrings();
    if (userStrings.has(raw.trim()) && !lookup(raw.trim())) return raw;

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
    scope.querySelectorAll('[data-open-note] .font-semibold, [data-open-excal] .font-semibold').forEach(mark);
    scope.querySelectorAll('[data-filter-tag], [data-rm-note-tag]').forEach(mark);
    scope.querySelectorAll('#note-tag-preview span, #excal-history-tags button, #excal-history-list [data-filter-tag]').forEach(mark);
    scope.querySelectorAll('#sf-ai-msgs').forEach((box) => {
      box.querySelectorAll('[data-ai-role="user"], .sf-ai-user').forEach(mark);
    });
    scope.querySelectorAll('select option').forEach((opt) => {
      const value = opt.value;
      const label = (opt.textContent || '').trim();
      if (!value || value === 'all' || value === '__none__' || value === 'none') return;
      if (lookup(label)) return;
      mark(opt);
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
    if (el.tagName === 'OPTION' && !el.hasAttribute('data-sf-user')) {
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

  function applyTextNode(node) {
    const parent = node.parentElement;
    if (!parent || shouldSkipElement(parent) || parent.closest('[data-sf-user]')) return;
    if (parent.tagName === 'OPTION') return;
    const current = node.nodeValue;
    if (isEnglish()) {
      if (!hasHan(current)) return;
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
      if (wrap.parentElement !== bar) bar.appendChild(wrap);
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

  function setLang(next) {
    const value = next === EN ? EN : ZH;
    lang = value;
    try { localStorage.setItem(STORAGE_KEY, value); } catch (_) {}
    applyDocument(document);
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
    }
  });
  window.addEventListener('sf-lang-change', () => {
    lang = readLang();
    applyDocument(document);
  });
})();

/**
 * ScholarFlow interface density: simple (default) and full.
 * Uses the hub's existing scholarflow_ui_mode_v1 choice. Full mode keeps every control.
 */
(function () {
  'use strict';

  const KEY = 'scholarflow_ui_mode_v1';
  let memoryMode = 'simple';

  function normalize(mode) {
    return mode === 'full' ? 'full' : 'simple';
  }

  function loadStoredMode() {
    try {
      const stored = localStorage.getItem(KEY);
      if (stored === 'full' || stored === 'simple') memoryMode = stored;
    } catch (_) {}
    return memoryMode;
  }

  function readMode() {
    return memoryMode;
  }

  function applyMode(mode) {
    const next = normalize(mode);
    memoryMode = next;
    const root = document.documentElement;
    const prev = root.getAttribute('data-sf-ui');
    root.setAttribute('data-sf-ui', next);
    root.classList.toggle('sf-ui-simple', next === 'simple');
    root.classList.toggle('sf-ui-full', next === 'full');
    document.querySelectorAll('details.sf-fold').forEach((el) => {
      if (next === 'full') el.open = true;
      else if (prev !== 'simple') el.open = false;
    });
    syncCiteStyleMenus();
    return next;
  }

  function setMode(mode, opts) {
    const next = normalize(mode);
    memoryMode = next;
    if (!opts || opts.persist !== false) {
      try { localStorage.setItem(KEY, next); } catch (_) {}
    }
    applyMode(next);
    try {
      window.dispatchEvent(new CustomEvent('sf-ui-mode', { detail: { mode: next } }));
    } catch (_) {}
    return next;
  }

  function injectCss() {
    if (document.getElementById('sf-ui-mode-css')) return;
    const style = document.createElement('style');
    style.id = 'sf-ui-mode-css';
    style.textContent = `
      html[data-sf-ui="simple"] .sf-full-only { display: none !important; }
      html[data-sf-ui="full"] .sf-simple-only { display: none !important; }
      html[data-sf-ui="full"] details.sf-fold > summary { display: none !important; }
      html[data-sf-ui="simple"] .sf-simple-short { display: inline !important; }
      html[data-sf-ui="full"] .sf-simple-short { display: none !important; }
      html[data-sf-ui="simple"] .sf-full-copy { display: none !important; }
      .sf-more-wrap { position: relative; display: inline-flex; }
      .sf-more-panel { min-width: 11rem; }
      html[data-sf-ui="simple"] .sf-help-quiet { display: none !important; }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function paneRoot(el) {
    return el?.closest?.('.sf-app-root, [data-sf-pane], #hub-shell') || document;
  }

  function findInScope(fromEl, id) {
    if (!id) return null;
    const scope = paneRoot(fromEl);
    const escaped = (window.CSS && CSS.escape) ? CSS.escape(id) : id.replace(/([^\w-])/g, '\\$1');
    return scope.querySelector?.('#' + escaped) || document.getElementById(id);
  }

  function syncCiteStyleMenus(scope) {
    const roots = scope ? [scope] : [document];
    roots.forEach((root) => {
      const orig = root.querySelector?.('#da-cite-style') || (root === document ? document.getElementById('da-cite-style') : null);
      const simple = root.querySelector?.('#da-cite-style-simple') || (root === document ? document.getElementById('da-cite-style-simple') : null);
      if (orig && simple) simple.value = orig.value;
    });
    if (!scope) {
      document.querySelectorAll('.sf-app-root').forEach((root) => syncCiteStyleMenus(root));
    }
  }

  function resetPanelPosition(panel) {
    if (!panel) return;
    panel.style.position = '';
    panel.style.top = '';
    panel.style.left = '';
    panel.style.right = '';
    panel.style.zIndex = '';
  }

  function placeMorePanel(toggle, panel) {
    resetPanelPosition(panel);
    const rect = toggle.getBoundingClientRect();
    panel.style.position = 'fixed';
    panel.style.zIndex = '80';
    panel.style.right = 'auto';
    const width = Math.max(panel.offsetWidth || 176, 176);
    let left = rect.right - width;
    if (left < 8) left = 8;
    if (left + width > window.innerWidth - 8) left = Math.max(8, window.innerWidth - width - 8);
    let top = rect.bottom + 6;
    const height = panel.offsetHeight || 0;
    if (top + height > window.innerHeight - 8) top = Math.max(8, rect.top - height - 6);
    panel.style.top = top + 'px';
    panel.style.left = left + 'px';
  }

  function closeMorePanels(except) {
    document.querySelectorAll('.sf-more-panel').forEach((panel) => {
      if (panel !== except) {
        panel.classList.add('hidden');
        resetPanelPosition(panel);
      }
    });
    document.querySelectorAll('.sf-more-toggle').forEach((btn) => {
      const wrap = btn.closest('.sf-more-wrap');
      const panel = wrap?.querySelector('.sf-more-panel');
      if (panel !== except) btn.setAttribute('aria-expanded', 'false');
    });
  }

  function bindUi() {
    document.addEventListener('click', (e) => {
      const toggle = e.target.closest?.('.sf-more-toggle');
      if (toggle) {
        e.preventDefault();
        e.stopPropagation();
        const wrap = toggle.closest('.sf-more-wrap');
        const panel = wrap?.querySelector('.sf-more-panel');
        if (!panel) return;
        const open = panel.classList.contains('hidden');
        closeMorePanels(panel);
        panel.classList.toggle('hidden', !open);
        toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open) {
          syncCiteStyleMenus(paneRoot(toggle));
          placeMorePanel(toggle, panel);
        } else {
          resetPanelPosition(panel);
        }
        return;
      }
      const proxy = e.target.closest?.('[data-sf-click]');
      if (proxy) {
        e.preventDefault();
        const id = proxy.getAttribute('data-sf-click');
        closeMorePanels();
        const target = findInScope(proxy, id);
        if (target) target.click();
        return;
      }
      if (!e.target.closest?.('.sf-more-wrap')) closeMorePanels();
    });
    document.addEventListener('change', (e) => {
      if (e.target && e.target.id === 'da-cite-style-simple') {
        const orig = findInScope(e.target, 'da-cite-style');
        if (orig) {
          orig.value = e.target.value;
          orig.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }
      if (e.target && e.target.id === 'da-cite-style') {
        const simple = findInScope(e.target, 'da-cite-style-simple');
        if (simple) simple.value = e.target.value;
      }
    });
    window.addEventListener('resize', () => closeMorePanels());
    window.addEventListener('scroll', () => closeMorePanels(), true);
    window.addEventListener('storage', (e) => {
      if (e.key === KEY) applyMode(loadStoredMode());
    });
    window.addEventListener('sf-ui-mode', (e) => {
      const next = e && e.detail && e.detail.mode ? e.detail.mode : readMode();
      applyMode(next);
    });
  }

  injectCss();
  applyMode(loadStoredMode());
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      bindUi();
      applyMode(loadStoredMode());
    });
  } else {
    bindUi();
  }

  window.SF_UI = {
    key: KEY,
    get: readMode,
    set: setMode,
    apply: applyMode,
    syncFromStorage: () => applyMode(loadStoredMode()),
    isSimple: () => (document.documentElement.getAttribute('data-sf-ui') || readMode()) === 'simple',
    foldOpen: () => (readMode() === 'full' ? ' open' : ''),
    syncCiteStyle: syncCiteStyleMenus,
  };
})();

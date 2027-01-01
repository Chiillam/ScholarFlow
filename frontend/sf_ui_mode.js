/**
 * ScholarFlow interface density: simple (default) and full.
 * Uses the hub's existing scholarflow_ui_mode_v1 choice. Full mode keeps every control.
 */
(function () {
  'use strict';

  const KEY = 'scholarflow_ui_mode_v1';

  function readMode() {
    try {
      return localStorage.getItem(KEY) === 'full' ? 'full' : 'simple';
    } catch (_) {
      return 'simple';
    }
  }

  function applyMode(mode) {
    const next = mode === 'full' ? 'full' : 'simple';
    const root = document.documentElement;
    root.setAttribute('data-sf-ui', next);
    root.classList.toggle('sf-ui-simple', next === 'simple');
    root.classList.toggle('sf-ui-full', next === 'full');
    document.querySelectorAll('details.sf-fold').forEach((el) => {
      if (next === 'full') el.open = true;
    });
    return next;
  }

  function setMode(mode, opts) {
    const next = mode === 'full' ? 'full' : 'simple';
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

  function closeMorePanels(except) {
    document.querySelectorAll('.sf-more-panel').forEach((panel) => {
      if (panel !== except) panel.classList.add('hidden');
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
        return;
      }
      const proxy = e.target.closest?.('[data-sf-click]');
      if (proxy) {
        e.preventDefault();
        const id = proxy.getAttribute('data-sf-click');
        closeMorePanels();
        const target = id ? document.getElementById(id) : null;
        if (target) target.click();
        return;
      }
      if (!e.target.closest?.('.sf-more-wrap')) closeMorePanels();
    });
    document.addEventListener('change', (e) => {
      if (e.target && e.target.id === 'da-cite-style-simple') {
        const orig = document.getElementById('da-cite-style');
        if (orig) {
          orig.value = e.target.value;
          orig.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }
      if (e.target && e.target.id === 'da-cite-style') {
        const simple = document.getElementById('da-cite-style-simple');
        if (simple) simple.value = e.target.value;
      }
    });
    window.addEventListener('storage', (e) => {
      if (e.key === KEY) applyMode(readMode());
    });
    window.addEventListener('sf-ui-mode', () => applyMode(readMode()));
  }

  injectCss();
  applyMode(readMode());
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', () => {
      bindUi();
      applyMode(readMode());
    });
  } else {
    bindUi();
  }

  window.SF_UI = {
    key: KEY,
    get: readMode,
    set: setMode,
    apply: applyMode,
    isSimple: () => readMode() === 'simple',
    foldOpen: () => (readMode() === 'full' ? ' open' : ''),
  };
})();

/**
 * ScholarFlow Frontend ↔ Python FastAPI Backend Bridge (v2.21)
 * - Auto-detects local/remote FastAPI backend with zero errors when running statically on GitHub Pages
 * - Transparently syncs all scholarflow_* localStorage keys to SQLite WAL database
 * - Exposes window.SFBackend for PDF PyMuPDF + AI Organize, Full-Text RAG, Secure AI Proxy, Academic Lookup & .ics Calendar
 * - Renders the interactive "⚙️ 後端控制中心" modal (SQLite/Snapshots, PDF Archive & RAG Search, AI Proxy, Academic/Zotero/ICS, Scheduler/Reports)
 */
(function () {
  'use strict';

  const BACKEND_URL_KEY = 'scholarflow_backend_url_v1';

  function getStoredBaseUrl() {
    try {
      const saved = localStorage.getItem(BACKEND_URL_KEY);
      if (saved !== null) return saved.trim().replace(/\/+$/, '');
    } catch (_) {}
    if (location.protocol === 'http:' || location.protocol === 'https:') {
      return ''; // same-origin by default when served by FastAPI
    }
    return 'http://127.0.0.1:8000';
  }

  let baseUrl = getStoredBaseUrl();
  let connected = false;
  let healthInfo = null;
  let syncingKeys = new Map();
  let hydrated = false;
  let initialHydrateDone = false;
  let storeReplacementPending = false;
  let vaultLocalModePending = false;
  let hydrateChain = Promise.resolve();
  let lastUserModeWriteAt = 0;
  let hydrationModeWriteDepth = 0;
  let reschedulingModeUpload = false;
  let abortedModeUpload = false;
  const UI_MODE_KEY = 'scholarflow_ui_mode_v1';
  let activeModalTab = 'vault';
  let vaultInfo = null;
  let lastAppliedTs = {};
  let lastLocalWrite = {};
  let pollTimer = null;
  let pollRunning = false;
  let applyingRemote = false;
  const inflightKeys = new Set();
  const WATCH_KEYS = [
    'scholarflow_state_v2',
    'scholarflow_unified_items_v1',
    'scholarflow_inbox_v1',
    'scholarflow_lang_v1',
    'scholarflow_calendar_v1',
  ];

  function apiUrl(path) {
    return (baseUrl ? baseUrl : '') + path;
  }

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtBytes(n) {
    const v = Number(n || 0);
    if (v < 1024) return `${v} B`;
    if (v < 1024 * 1024) return `${(v / 1024).toFixed(1)} KB`;
    return `${(v / (1024 * 1024)).toFixed(2)} MB`;
  }

  function fmtTime(ms) {
    if (!ms) return '—';
    try {
      return new Date(ms).toLocaleString('zh-TW', { hour12: false });
    } catch (_) {
      return String(ms);
    }
  }

  function showToast(msg, type) {
    const root = document.getElementById('toast-root') || document.body;
    const d = document.createElement('div');
    d.className =
      'fixed bottom-5 right-5 z-[120] px-3.5 py-2 rounded-lg bg-[var(--card)] text-[var(--foreground)] border shadow-lg text-xs font-medium';
    d.style.borderColor =
      type === 'error' ? 'var(--error)' : type === 'success' ? 'var(--success)' : 'var(--primary)';
    d.textContent = msg;
    document.body.appendChild(d);
    setTimeout(() => {
      d.style.opacity = '0';
      d.style.transition = 'opacity 180ms';
      setTimeout(() => d.remove(), 220);
    }, 2600);
  }

  async function apiJson(path, opts) {
    const controller = new AbortController();
    const timeoutMs = (opts && opts.timeoutMs) || 30000;
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      if (opts && opts.signal) {
        if (opts.signal.aborted) controller.abort();
        else opts.signal.addEventListener('abort', () => controller.abort(), { once: true });
      }
      const fetchOpts = Object.assign({}, opts || {});
      delete fetchOpts.timeoutMs;
      delete fetchOpts.signal;
      fetchOpts.signal = controller.signal;
      const r = await fetch(apiUrl(path), fetchOpts);
      const text = await r.text();
      let data = {};
      try {
        data = text ? JSON.parse(text) : {};
      } catch (_) {
        data = { raw: text };
      }
      if (!r.ok) {
        throw new Error(data.detail || data.error || `HTTP ${r.status}`);
      }
      return data;
    } finally {
      clearTimeout(timer);
    }
  }

  // -------------------- Bidirectional SQLite KV Sync --------------------

  function currentModeRaw() {
    try {
      const stored = localStorage.getItem(UI_MODE_KEY);
      if (stored != null) return stored;
    } catch (_) {}
    if (window.__SF_MEM__ && Object.prototype.hasOwnProperty.call(window.__SF_MEM__, UI_MODE_KEY)) {
      return window.__SF_MEM__[UI_MODE_KEY];
    }
    return null;
  }

  function noteUserModeChoice() {
    lastUserModeWriteAt = Date.now();
  }

  function beginHydrationModeWrite() {
    hydrationModeWriteDepth += 1;
  }

  function endHydrationModeWrite() {
    hydrationModeWriteDepth = Math.max(0, hydrationModeWriteDepth - 1);
  }

  function userChoseModeAfter(requestedAt) {
    return !!(lastUserModeWriteAt && requestedAt && lastUserModeWriteAt > requestedAt);
  }

  async function settleOlderModeUpload(requestedAt) {
    if (userChoseModeAfter(requestedAt)) return;
    // Cancel only an upload that has not been sent. An in-flight PUT can still
    // commit after the browser request is aborted, so wait for it to finish
    // before reading or replacing the store.
    if (syncingKeys.has(UI_MODE_KEY)) {
      clearTimeout(syncingKeys.get(UI_MODE_KEY));
      syncingKeys.delete(UI_MODE_KEY);
      abortedModeUpload = true;
    }
    const waitUntil = Date.now() + 10000;
    while (inflightKeys.has(UI_MODE_KEY) && Date.now() < waitUntil) {
      await new Promise((resolve) => setTimeout(resolve, 20));
    }
  }

  function rescheduleAbortedModeUpload() {
    if (!abortedModeUpload) return;
    abortedModeUpload = false;
    const raw = currentModeRaw();
    if (raw == null) return;
    reschedulingModeUpload = true;
    try {
      syncKey(UI_MODE_KEY, raw);
    } finally {
      reschedulingModeUpload = false;
    }
  }

  function syncKey(key, rawValue) {
    if (!connected || !key || !String(key).startsWith('scholarflow_')) return;
    if (key === BACKEND_URL_KEY) return;
    if (!(key === UI_MODE_KEY && reschedulingModeUpload)) lastLocalWrite[key] = Date.now();
    if (key === UI_MODE_KEY && hydrationModeWriteDepth === 0 && !reschedulingModeUpload) {
      lastUserModeWriteAt = Date.now();
    }
    if (syncingKeys.has(key)) clearTimeout(syncingKeys.get(key));
    const timer = setTimeout(async () => {
      syncingKeys.delete(key);
      inflightKeys.add(key);
      try {
        let parsed = rawValue;
        try {
          parsed = JSON.parse(rawValue);
        } catch (_) {}
        await apiJson(`/api/store/${encodeURIComponent(key)}`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ value: parsed }),
          timeoutMs: 10000,
        });
      } catch (_) {}
      finally {
        inflightKeys.delete(key);
      }
    }, 400);
    syncingKeys.set(key, timer);
  }

  async function pushAllLocalToSqlite() {
    if (!connected) return { count: 0 };
    const items = {};
    try {
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i);
        if (!k || !k.startsWith('scholarflow_') || k === BACKEND_URL_KEY) continue;
        const raw = localStorage.getItem(k);
        if (raw == null) continue;
        try {
          items[k] = JSON.parse(raw);
        } catch (_) {
          items[k] = raw;
        }
      }
    } catch (_) {}
    if (window.__SF_MEM__) {
      Object.keys(window.__SF_MEM__).forEach((k) => {
        if (!k.startsWith('scholarflow_') || k === BACKEND_URL_KEY || k in items) return;
        try {
          items[k] = JSON.parse(window.__SF_MEM__[k]);
        } catch (_) {
          items[k] = window.__SF_MEM__[k];
        }
      });
    }
    if (!Object.keys(items).length) return { count: 0 };
    return apiJson('/api/store', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
      timeoutMs: 15000,
    });
  }

  async function hydrateFromSqlite(opts) {
    if (!connected) return false;
    // Startup retries stay initial even if they wait behind an earlier fetch.
    // An explicit pull or restore is never initial, including when it is queued.
    // A vault switch or snapshot restore replaces the store, so a later
    // checkHealth retry must apply that store. A failed pull does not.
    const explicit = !!(opts && opts.initial === false);
    const requestedAt = Date.now();
    if (opts && opts.replaceStore) storeReplacementPending = true;
    const initial = !explicit && !initialHydrateDone && !storeReplacementPending;
    const keepLocalMode = !!(opts && opts.keepLocalMode);
    const ctx = { initial, explicit, requestedAt, keepLocalMode };
    const run = hydrateChain.then(() => hydrateFromSqliteOnce(ctx), () => hydrateFromSqliteOnce(ctx));
    hydrateChain = run.then(() => {}, () => {});
    return run;
  }

  async function hydrateFromSqliteOnce(ctx) {
    if (!connected) return false;
    const startedAt = Date.now();
    const initial = ctx && ctx.initial != null ? ctx.initial : (!initialHydrateDone && !storeReplacementPending);
    const explicit = !!(ctx && ctx.explicit);
    const requestedAt = (ctx && ctx.requestedAt) || startedAt;
    const keepNewerModeChoice = explicit && userChoseModeAfter(requestedAt);
    // Finish or cancel an older mode upload before reading, so a pull cannot
    // apply a stale store value while that upload later writes the previous
    // choice. A mode chosen after this hydrate was requested is left alone.
    // If the read fails, a cancelled upload is scheduled again.
    // Vault hydrate keeps the local mode, so it must not cancel the upload
    // that was just scheduled again after the folder switch.
    if (explicit && !keepNewerModeChoice && !(ctx && ctx.keepLocalMode)) {
      await settleOlderModeUpload(requestedAt);
    }
    try {
      const res = await apiJson('/api/store', { timeoutMs: 8000 });
      const store = res.store || {};
      const serverKeys = Object.keys(store);
      if (serverKeys.length === 0) {
        // Fresh SQLite DB: seed it with existing browser data so nothing is lost
        await pushAllLocalToSqlite();
        hydrated = true;
        initialHydrateDone = true;
        if (ctx && ctx.keepLocalMode) vaultLocalModePending = false;
        else abortedModeUpload = false;
        return false;
      }
      let changed = false;
      const changedKeys = [];
      serverKeys.forEach((k) => {
        if (!k.startsWith('scholarflow_') || k === BACKEND_URL_KEY) return;
        if (k === UI_MODE_KEY) {
          if (ctx && ctx.keepLocalMode) return;
          if (initial && keyWritePending(k, startedAt)) return;
          if (keepNewerModeChoice) return;
          const wroteAt = Number(lastLocalWrite[k] || 0);
          if (!initial && wroteAt && wroteAt >= startedAt) return;
        }
        const val = store[k].value;
        const str = typeof val === 'string' ? val : JSON.stringify(val);
        let prev = null;
        let readable = true;
        try {
          prev = localStorage.getItem(k);
        } catch (_) {
          readable = false;
        }
        if (!readable && window.__SF_MEM__ && Object.prototype.hasOwnProperty.call(window.__SF_MEM__, k)) {
          prev = window.__SF_MEM__[k];
        }
        if (store[k] && store[k].updated_at) lastAppliedTs[k] = store[k].updated_at;
        if (prev !== str) {
          if (window.__SF_MEM__) window.__SF_MEM__[k] = str;
          applyingRemote = true;
          try {
            localStorage.setItem(k, str);
          } catch (_) {}
          finally {
            applyingRemote = false;
          }
          changed = true;
          changedKeys.push(k);
        }
      });
      hydrated = true;
      initialHydrateDone = true;
      // A vault hydrate keeps the local mode, so it must not drop a mode
      // upload that another in-flight restore or pull already cancelled.
      if (ctx && ctx.keepLocalMode) vaultLocalModePending = false;
      else abortedModeUpload = false;
      if (changed) {
        window.dispatchEvent(new CustomEvent('sf-backend-hydrated', { detail: { keys: changedKeys, initial } }));
      }
      return changed;
    } catch (_) {
      rescheduleAbortedModeUpload();
      return false;
    }
  }

  async function checkHealth(silent) {
    try {
      const data = await apiJson('/api/health', { timeoutMs: 2500 });
      if (data && data.status === 'ok') {
        connected = true;
        healthInfo = data;
        updateStatusPills();
        if (!hydrated) {
          // A failed vault read must retry with the same mode rule as the
          // switch. Otherwise SQLite replaces the mode the folder left alone.
          if (vaultLocalModePending) {
            await hydrateFromSqlite({ initial: false, replaceStore: true, keepLocalMode: true });
          } else {
            await hydrateFromSqlite();
          }
        }
        startRemotePoll();
        return true;
      }
    } catch (_) {}
    connected = false;
    healthInfo = null;
    stopRemotePoll();
    updateStatusPills();
    if (!silent) showToast('無法連線至 Python FastAPI 後端，目前維持純前端離線模式', 'error');
    return false;
  }

  // -------------------- UI Status Pill & Control Center Modal --------------------

  function updateStatusPills() {
    document.querySelectorAll('.sf-backend-pill').forEach((btn) => {
      if (connected && healthInfo) {
        const unread = (healthInfo.stats && healthInfo.stats.unread_notifications) || 0;
        const pdfs = (healthInfo.rag && healthInfo.rag.indexed_pdfs) || 0;
        const vaultName = (healthInfo.vault && healthInfo.vault.active && (healthInfo.vault.user_name || '資料夾')) || '';
        btn.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-[var(--success)] shrink-0"></span><span class="truncate">${vaultName ? '資料夾已開啟' : '後端已連線'}</span>${
          vaultName ? `<span class="opacity-70 text-[10px]">· ${esc(vaultName)}</span>` : ''
        }${
          pdfs ? `<span class="opacity-70 text-[10px]">· ${pdfs} PDF</span>` : ''
        }${unread ? `<span class="px-1.5 rounded-full bg-[var(--warning)] text-[var(--primary-foreground)] text-[10px] font-bold">${unread}</span>` : ''}`;
        btn.title = vaultName
          ? `已開啟 Markdown 資料夾：${healthInfo.vault.path || ''}（點擊開啟控制中心）`
          : `已連線至 ScholarFlow FastAPI v${healthInfo.version}（點擊開啟後端控制中心）`;
      } else {
        btn.innerHTML = `<span class="w-1.5 h-1.5 rounded-full bg-[var(--muted-foreground)] shrink-0"></span><span class="truncate">離線模式</span>`;
        btn.title = '未偵測到本機 Python FastAPI 後端（點擊設定連線或查看啟動指令）';
      }
    });
    document.querySelectorAll('.sf-ics-link').forEach((el) => {
      if (connected) {
        el.classList.remove('hidden');
        el.setAttribute('href', apiUrl('/api/calendar/feed.ics'));
      } else {
        el.classList.add('hidden');
      }
    });
  }

  function injectHeaderPill() {
    const slot = document.getElementById('sf-backend-slot');
    if (slot && !document.getElementById('sf-backend-pill-hub')) {
      const btn = document.createElement('button');
      btn.id = 'sf-backend-pill-hub';
      btn.type = 'button';
      btn.className =
        'sf-backend-pill px-2.5 py-1 rounded-lg border border-[var(--border)] bg-[var(--card)] text-[11px] text-[var(--foreground)] hover:border-[var(--primary)] inline-flex items-center gap-1.5 transition-colors cursor-pointer';
      btn.addEventListener('click', () => openControlCenter());
      slot.appendChild(btn);
    } else {
      const backupPill = document.getElementById('sf-backup-pill');
      if (backupPill && !document.getElementById('sf-backend-pill-hub')) {
        const btn = document.createElement('button');
        btn.id = 'sf-backend-pill-hub';
        btn.type = 'button';
        btn.className =
          'sf-backend-pill px-2.5 py-0.5 rounded-full border border-[var(--border)] bg-[var(--card)] text-[11px] text-[var(--foreground)] hover:border-[var(--primary)] inline-flex items-center gap-1.5 transition-colors cursor-pointer';
        btn.addEventListener('click', () => openControlCenter());
        backupPill.insertAdjacentElement('afterend', btn);
      }
    }
    updateStatusPills();
  }

  function ensureModalRoot() {
    let modal = document.getElementById('sf-backend-modal');
    if (modal) return modal;
    modal = document.createElement('div');
    modal.id = 'sf-backend-modal';
    modal.className = 'hidden fixed inset-0 z-[100] flex items-center justify-center p-3 bg-black/55';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.innerHTML = `
      <div class="bg-[var(--card)] text-[var(--foreground)] border border-[var(--border)] rounded-2xl w-full max-w-4xl max-h-[88vh] flex flex-col overflow-hidden shadow-2xl">
        <div class="px-5 py-3.5 border-b border-[var(--border)] bg-[var(--sidebar)] flex flex-wrap items-center justify-between gap-2">
          <div class="flex items-center gap-2.5">
            <span class="text-base">🐍</span>
            <div>
              <h2 class="text-sm font-bold leading-tight">ScholarFlow Python FastAPI 後端控制中心</h2>
              <p id="sfb-subtitle" class="text-[11px] text-[var(--muted-foreground)]">Markdown 資料夾 · SQLite 跨裝置同步 · PyMuPDF 表格與雙欄解析 · 全文 RAG 頁碼檢索 · 安全 AI 代理 · ICS 日曆與背景排程</p>
            </div>
          </div>
          <button id="sfb-close" type="button" class="px-2.5 py-1 rounded-lg border border-[var(--border)] bg-[var(--card)] text-xs hover:border-[var(--primary)]">關閉</button>
        </div>
        <div id="sfb-tabs" class="px-4 py-2 border-b border-[var(--border)] bg-[var(--content)] flex flex-wrap gap-1.5 text-xs"></div>
        <div id="sfb-body" class="p-5 overflow-y-auto flex-1 space-y-4 text-xs"></div>
      </div>
    `;
    document.body.appendChild(modal);
    modal.addEventListener('click', (e) => {
      if (e.target === modal) modal.classList.add('hidden');
    });
    modal.querySelector('#sfb-close').addEventListener('click', () => modal.classList.add('hidden'));
    return modal;
  }

  async function openControlCenter(tab) {
    if (tab) activeModalTab = tab;
    const modal = ensureModalRoot();
    modal.classList.remove('hidden');
    await checkHealth(true);
    renderControlCenter();
  }

  async function prepareVaultSwitch() {
    let active = false;
    try {
      const status = await apiJson('/api/vault', { timeoutMs: 8000 });
      active = !!(status && status.active);
    } catch (_) {
      active = !!(healthInfo && healthInfo.capabilities && healthInfo.capabilities.vault_active);
    }
    if (active) {
      try {
        await apiJson('/api/vault/scan', { method: 'POST', timeoutMs: 8000 });
      } catch (_) {}
      return;
    }
    await pushAllLocalToSqlite();
  }

  async function applyVaultSwitch() {
    hydrated = false;
    vaultLocalModePending = true;
    // Vault folders do not store the interface mode. Keep the current choice
    // and send any upload that was cancelled before the switch.
    rescheduleAbortedModeUpload();
    await hydrateFromSqlite({ initial: false, replaceStore: true, keepLocalMode: true });
    try {
      window.dispatchEvent(new CustomEvent('sf-backend-hydrated', {
        detail: {
          keys: [
            'scholarflow_state_v2',
            'scholarflow_unified_items_v1',
            'scholarflow_inbox_v1',
            'scholarflow_calendar_v1',
          ],
          source: 'vault-switch',
        },
      }));
    } catch (_) {}
    await checkHealth(true);
  }

  async function renderVaultTab(bodyEl) {
    let status = { active: false, suggested_location: '' };
    try {
      status = await apiJson('/api/vault', { timeoutMs: 8000 });
      vaultInfo = status;
    } catch (err) {
      bodyEl.innerHTML = `<div class="p-4 rounded-xl border border-[var(--error)]/40 text-[var(--error)]">無法讀取 Markdown 資料夾狀態：${esc(err.message || err)}</div>`;
      return;
    }
    const tree = Array.isArray(status.tree) ? status.tree : [];
    const suggested = status.suggested_location || '';
    bodyEl.innerHTML = `
      <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
        <div class="font-bold">目前使用的 Markdown 資料夾</div>
        ${
          status.active
            ? `<div class="text-[var(--foreground)]">帳戶：<strong>${esc(status.user_name || '未命名')}</strong></div>
               <div class="font-mono text-[11px] break-all text-[var(--muted-foreground)]">${esc(status.path)}</div>
               <div class="text-[var(--muted-foreground)]">平台會依這個資料夾即時更新。在平台裡改筆記、待辦、研究資料或文稿，會寫回同一批 Markdown 檔。</div>`
            : `<div class="text-[var(--muted-foreground)] leading-relaxed">尚未開啟資料夾。可以新建帳戶，或開啟已有的 ScholarFlow 資料夾。雲端硬碟若已同步成一個本機路徑，直接填那個路徑即可。瀏覽器本身不會當成資料來源。</div>`
        }
      </div>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">新建帳戶</div>
          <p class="text-[var(--muted-foreground)] leading-relaxed">填寫使用者名稱，再選擇位置。平台會在該位置自動建立符合 ScholarFlow 格式的資料夾。</p>
          <label class="block text-[var(--muted-foreground)]">使用者名稱</label>
          <input id="sfb-vault-user" placeholder="例如：Chi Lam" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" />
          <label class="block text-[var(--muted-foreground)]">位置（本機資料夾路徑）</label>
          <input id="sfb-vault-location" value="${esc(suggested)}" placeholder="/home/you/ScholarFlow" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
          <button id="sfb-vault-create" type="button" class="px-3.5 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">建立資料夾並開始使用</button>
        </div>
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">開啟既有資料夾</div>
          <p class="text-[var(--muted-foreground)] leading-relaxed">選擇已經存在的 ScholarFlow 資料夾。若資料夾裡已有 Markdown，會以資料夾內容為準，不會用舊的瀏覽器資料覆蓋。</p>
          <label class="block text-[var(--muted-foreground)]">資料夾路徑</label>
          <input id="sfb-vault-open-path" value="${esc(status.path || '')}" placeholder="/home/you/ScholarFlow/ScholarFlow-Chi-Lam" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
          <button id="sfb-vault-open" type="button" class="px-3.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)] font-semibold">開啟這個資料夾</button>
        </div>
      </div>
      <div class="p-3.5 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2">
        <div class="font-bold">資料夾內容</div>
        <div class="text-[11px] text-[var(--muted-foreground)]">密鑰、介面設定和圖譜快取留在本機後端，不會寫進這個資料夾。附件依圖片、PDF、白板、方法流程與其他類型存放。</div>
        <pre id="sfb-vault-tree" class="max-h-56 overflow-auto p-2.5 rounded-lg bg-[var(--background)] border border-[var(--border)] font-mono text-[11px] whitespace-pre-wrap">${
          tree.length ? esc(tree.join('\n')) : '尚未列出檔案。'
        }</pre>
      </div>
    `;
    bodyEl.querySelector('#sfb-vault-create').addEventListener('click', async () => {
      const userName = bodyEl.querySelector('#sfb-vault-user').value.trim();
      const location = bodyEl.querySelector('#sfb-vault-location').value.trim();
      if (!userName) {
        showToast('請先填寫使用者名稱', 'error');
        return;
      }
      if (!location) {
        showToast('請先選擇資料夾位置', 'error');
        return;
      }
      try {
        await prepareVaultSwitch();
        await settleOlderModeUpload(Date.now());
        const res = await apiJson('/api/vault/create', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ user_name: userName, location }),
          timeoutMs: 20000,
        });
        await applyVaultSwitch();
        showToast('已建立帳戶並開啟資料夾', 'success');
        renderControlCenter();
      } catch (err) {
        rescheduleAbortedModeUpload();
        showToast(err.message || '建立資料夾失敗', 'error');
      }
    });
    bodyEl.querySelector('#sfb-vault-open').addEventListener('click', async () => {
      const path = bodyEl.querySelector('#sfb-vault-open-path').value.trim();
      if (!path) {
        showToast('請先填寫要開啟的資料夾路徑', 'error');
        return;
      }
      try {
        await prepareVaultSwitch();
        await settleOlderModeUpload(Date.now());
        const res = await apiJson('/api/vault/open', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path }),
          timeoutMs: 20000,
        });
        await applyVaultSwitch();
        showToast(res.mode === 'imported' ? '已開啟資料夾，並以資料夾內容更新平台' : '已開啟空白資料夾，並匯出目前研究資料', 'success');
        renderControlCenter();
      } catch (err) {
        rescheduleAbortedModeUpload();
        showToast(err.message || '開啟資料夾失敗', 'error');
      }
    });
  }

  async function renderControlCenter() {
    const modal = ensureModalRoot();
    const tabsEl = modal.querySelector('#sfb-tabs');
    const bodyEl = modal.querySelector('#sfb-body');

    const tabs = [
      { id: 'vault', label: '📁 Markdown 資料夾' },
      { id: 'sync', label: '💾 SQLite 同步與快照' },
      { id: 'rag', label: '📄 PDF 檔案庫與全文 RAG' },
      { id: 'ai', label: '🤖 安全 AI 代理設定' },
      { id: 'academic', label: '🎓 學術代理 · Zotero · ICS 日曆' },
      { id: 'scheduler', label: '⏰ 排程 · 截稿提醒 · 週報' },
    ];
    tabsEl.innerHTML = tabs
      .map(
        (t) =>
          `<button type="button" data-sfb-tab="${t.id}" class="px-3 py-1.5 rounded-lg font-medium transition-colors ${
            activeModalTab === t.id
              ? 'bg-[var(--primary)] text-[var(--primary-foreground)]'
              : 'bg-[var(--card)] border border-[var(--border)] text-[var(--muted-foreground)] hover:text-[var(--foreground)]'
          }">${t.label}</button>`
      )
      .join('');
    tabsEl.querySelectorAll('[data-sfb-tab]').forEach((b) =>
      b.addEventListener('click', () => {
        activeModalTab = b.getAttribute('data-sfb-tab');
        renderControlCenter();
      })
    );

    if (!connected) {
      bodyEl.innerHTML = `
        <div class="p-4 rounded-xl border border-[var(--warning)]/50 bg-[var(--content)] space-y-3">
          <div class="font-bold text-sm">目前尚未連線至本機 Python FastAPI 後端（純前端模式）</div>
          <p class="text-[var(--muted-foreground)] leading-relaxed">在您的電腦或實驗室伺服器上啟動後端，即可解鎖 SQLite 持久化同步、PyMuPDF 雙欄與表格解析、全文 PDF 頁碼 RAG、無 CORS 外部 LLM/Zotero/Crossref 代理、.ics 日曆訂閱與自動週報。</p>
          <div class="p-3 rounded-lg bg-[var(--background)] border border-[var(--border)] font-mono text-[11px] space-y-1">
            <div># 1. 安裝依賴（僅需執行一次）</div>
            <div class="text-[var(--link)]">pip install -r backend/requirements.txt</div>
            <div class="pt-1"># 2. 啟動後端（自動開啟瀏覽器於 http://127.0.0.1:8000）</div>
            <div class="text-[var(--link)]">python run_server.py</div>
          </div>
          <div class="flex flex-wrap items-center gap-2 pt-1">
            <input id="sfb-url-inp" value="${esc(baseUrl || 'http://127.0.0.1:8000')}" placeholder="http://127.0.0.1:8000" class="flex-1 min-w-[220px] px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
            <button id="sfb-connect-btn" type="button" class="px-4 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">連線測試</button>
          </div>
        </div>
      `;
      bodyEl.querySelector('#sfb-connect-btn').addEventListener('click', async () => {
        const val = bodyEl.querySelector('#sfb-url-inp').value.trim().replace(/\/+$/, '');
        baseUrl = val;
        try {
          localStorage.setItem(BACKEND_URL_KEY, val);
        } catch (_) {}
        const ok = await checkHealth(false);
        if (ok) {
          showToast('已成功連線至 ScholarFlow FastAPI 後端！', 'success');
          renderControlCenter();
        }
      });
      return;
    }

    bodyEl.innerHTML = `<div class="py-10 text-center text-[var(--muted-foreground)]">載入後端狀態中…</div>`;

    if (activeModalTab === 'vault') {
      await renderVaultTab(bodyEl);
      return;
    }

    if (activeModalTab === 'sync') {
      const [h, sn] = await Promise.all([apiJson('/api/health'), apiJson('/api/snapshots')]);
      healthInfo = h;
      updateStatusPills();
      const st = h.stats || {};
      const snaps = sn.snapshots || [];
      bodyEl.innerHTML = `
        <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
          <div class="p-3 rounded-xl border border-[var(--border)] bg-[var(--content)]"><div class="text-[var(--muted-foreground)]">SQLite 資料庫</div><div class="text-sm font-bold mt-0.5">${fmtBytes(st.db_size_bytes)}</div></div>
          <div class="p-3 rounded-xl border border-[var(--border)] bg-[var(--content)]"><div class="text-[var(--muted-foreground)]">已同步命名空間</div><div class="text-sm font-bold mt-0.5">${st.kv_keys || 0} 鍵</div></div>
          <div class="p-3 rounded-xl border border-[var(--border)] bg-[var(--content)]"><div class="text-[var(--muted-foreground)]">已建庫 PDF / 段落</div><div class="text-sm font-bold mt-0.5">${st.pdf_documents || 0} 篇 / ${st.rag_chunks || 0} 段</div></div>
          <div class="p-3 rounded-xl border border-[var(--border)] bg-[var(--content)]"><div class="text-[var(--muted-foreground)]">版本快照數</div><div class="text-sm font-bold mt-0.5">${st.snapshots || 0} 份</div></div>
        </div>
        <div class="flex flex-wrap items-center gap-2">
          <button id="sfb-push-now" type="button" class="px-3.5 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">⬆️ 立即同步本機資料至 SQLite</button>
          <button id="sfb-pull-now" type="button" class="px-3.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">⬇️ 從 SQLite 重新拉取</button>
          <a href="${esc(apiUrl('/api/snapshots/export'))}" download="scholarflow_sqlite_backup.json" class="px-3.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">📦 下載完整 SQLite 備份 JSON</a>
        </div>
        <div class="p-3.5 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">建立命名快照（自動同步存檔至 backend/data/backups/）</div>
          <div class="flex gap-2">
            <input id="sfb-snap-label" placeholder="例如：投稿前里程碑備份" class="flex-1 px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" />
            <button id="sfb-snap-create" type="button" class="px-3.5 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold shrink-0">+ 建立快照</button>
          </div>
          <div class="space-y-1.5 max-h-60 overflow-y-auto">
            ${
              snaps.length
                ? snaps
                    .map(
                      (s) => `
              <div class="p-2.5 rounded-lg border border-[var(--border)] bg-[var(--card)] flex flex-wrap items-center justify-between gap-2">
                <div>
                  <div class="font-semibold">${esc(s.label)} <span class="text-[10px] px-1.5 py-0.5 rounded bg-[var(--content)] text-[var(--muted-foreground)]">${esc(s.source)}</span></div>
                  <div class="text-[11px] text-[var(--muted-foreground)]">${fmtTime(s.created_at)} · ${fmtBytes(s.size_bytes)}</div>
                </div>
                <button data-restore-snap="${esc(s.id)}" type="button" class="px-2.5 py-1 rounded border border-[var(--border)] hover:border-[var(--primary)]">還原此版本</button>
              </div>`
                    )
                    .join('')
                : '<div class="text-[var(--muted-foreground)] py-3 text-center">尚無快照，點擊上方按鈕建立第一份備份。</div>'
            }
          </div>
        </div>
      `;
      bodyEl.querySelector('#sfb-push-now').addEventListener('click', async () => {
        const r = await pushAllLocalToSqlite();
        showToast(`已同步 ${r.count || 0} 組資料至 SQLite！`, 'success');
        renderControlCenter();
      });
      bodyEl.querySelector('#sfb-pull-now').addEventListener('click', async () => {
        await hydrateFromSqlite({ initial: false });
        showToast('已從 SQLite 同步最新資料（重新整理頁面可套用全部視圖）', 'success');
      });
      bodyEl.querySelector('#sfb-snap-create').addEventListener('click', async () => {
        const label = bodyEl.querySelector('#sfb-snap-label').value.trim() || '手動備份快照';
        await pushAllLocalToSqlite();
        await apiJson('/api/snapshots', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ label, write_file: true }),
        });
        showToast(`已建立快照「${label}」`, 'success');
        renderControlCenter();
      });
      bodyEl.querySelectorAll('[data-restore-snap]').forEach((b) =>
        b.addEventListener('click', async () => {
          const sid = b.getAttribute('data-restore-snap');
          try {
            await settleOlderModeUpload(Date.now());
            await apiJson(`/api/snapshots/${encodeURIComponent(sid)}/restore`, { method: 'POST' });
            await hydrateFromSqlite({ initial: false, replaceStore: true });
            showToast('快照已還原並同步回瀏覽器！建議重新整理頁面。', 'success');
            renderControlCenter();
          } catch (err) {
            rescheduleAbortedModeUpload();
            showToast(err.message || '還原快照失敗', 'error');
          }
        })
      );
      return;
    }

    if (activeModalTab === 'rag') {
      const [pdfsRes, stats] = await Promise.all([apiJson('/api/pdfs'), apiJson('/api/rag/stats')]);
      const pdfs = pdfsRes.pdfs || [];
      bodyEl.innerHTML = `
        <div class="p-3.5 rounded-xl border border-[var(--primary)]/35 bg-[var(--content)] space-y-2.5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="font-bold">🔍 跨 PDF 全文 RAG 檢索測試（SQLite FTS5 + BM25 + 精確頁碼定位）</div>
            <span class="text-[11px] text-[var(--muted-foreground)]">已索引 ${stats.indexed_pdfs} 篇 PDF · ${stats.indexed_pages} 頁 · ${stats.indexed_chunks} 段落</span>
          </div>
          <div class="flex gap-2">
            <input id="sfb-rag-q" placeholder="輸入中英文關鍵字或研究問題，例如：causal fairness、DIF、表格數據…" class="flex-1 px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" />
            <button id="sfb-rag-go" type="button" class="px-4 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold shrink-0">檢索頁碼</button>
          </div>
          <div id="sfb-rag-out" class="space-y-2"></div>
        </div>
        <div class="space-y-2">
          <div class="font-bold">📚 後端本地 PDF 檔案庫（存於 backend/data/pdfs/）</div>
          ${
            pdfs.length
              ? pdfs
                  .map(
                    (p) => `
            <div class="p-3 rounded-xl border border-[var(--border)] bg-[var(--content)] flex flex-wrap items-center justify-between gap-2">
              <div class="min-w-0">
                <div class="font-semibold truncate">${esc(p.title || p.filename)}</div>
                <div class="text-[11px] text-[var(--muted-foreground)]">[@${esc(p.cite_key || 'pdf')}] · ${p.page_count} 頁 · ${p.table_count} 表格 · ${p.char_count} 字元 · 引擎：${esc(p.parser_engine)}${p.ocr_used ? ' (OCR)' : ''}</div>
              </div>
              <div class="flex items-center gap-1.5 shrink-0">
                <a href="${esc(apiUrl(`/api/pdfs/${p.id}/file`))}" target="_blank" class="px-2.5 py-1 rounded border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">檢視原檔</a>
                <button data-del-pdf="${esc(p.id)}" type="button" class="px-2.5 py-1 rounded border border-[var(--error)]/40 text-[var(--error)] hover:bg-[var(--error)]/10">刪除</button>
              </div>
            </div>`
                  )
                  .join('')
              : '<div class="p-6 rounded-xl border border-dashed border-[var(--border)] text-center text-[var(--muted-foreground)]">尚未上傳任何 PDF 至後端。前往「ScholarFlow Reader」上傳 PDF 即會自動以 PyMuPDF 解析並建入全文 RAG 索引！</div>'
          }
        </div>
      `;
      bodyEl.querySelector('#sfb-rag-go').addEventListener('click', async () => {
        const q = bodyEl.querySelector('#sfb-rag-q').value.trim();
        if (!q) return;
        const out = bodyEl.querySelector('#sfb-rag-out');
        out.innerHTML = '<div class="text-[var(--muted-foreground)]">檢索中…</div>';
        const r = await apiJson('/api/rag/query', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ query: q, top_k: 6 }),
        });
        const hits = r.hits || [];
        out.innerHTML = hits.length
          ? hits
              .map(
                (h) => `
            <div class="p-2.5 rounded-lg border border-[var(--border)] bg-[var(--card)] space-y-1">
              <div class="flex items-center justify-between gap-2">
                ${
                  h.pdf_url
                    ? `<a href="${esc(apiUrl(h.pdf_url))}" target="_blank" class="font-bold text-[var(--link)] hover:underline">${esc(h.citation_tag)} ${esc(h.title)} ↗</a>`
                    : `<span class="font-bold text-[var(--link)]">${esc(h.citation_tag)} ${esc(h.title)}</span>`
                }
                <span class="text-[10px] text-[var(--muted-foreground)]">${esc(h.section)} · 分數 ${h.score}</span>
              </div>
              <div class="text-[var(--foreground)] leading-relaxed">${esc(h.snippet)}</div>
            </div>`
              )
              .join('')
          : '<div class="text-[var(--muted-foreground)]">查無符合段落。</div>';
      });
      bodyEl.querySelectorAll('[data-del-pdf]').forEach((b) =>
        b.addEventListener('click', async () => {
          const id = b.getAttribute('data-del-pdf');
          await apiJson(`/api/pdfs/${encodeURIComponent(id)}`, { method: 'DELETE' });
          showToast('已從後端 PDF 庫與 RAG 索引移除', 'success');
          renderControlCenter();
        })
      );
      return;
    }

    if (activeModalTab === 'ai') {
      const { settings: s } = await apiJson('/api/settings');
      bodyEl.innerHTML = `
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-3">
          <div class="font-bold">🔐 後端安全 AI 代理設定（API Key 僅保存於本機後端，免 CORS 限制）</div>
          <div class="flex flex-wrap gap-3">
            <label class="inline-flex items-center gap-1.5 cursor-pointer"><input type="radio" name="sfb-ai-mode" value="local" ${s.ai_mode !== 'api' ? 'checked' : ''} /> 離線模式（SQLite FTS5 RAG + 內建語意引擎）</label>
            <label class="inline-flex items-center gap-1.5 cursor-pointer"><input type="radio" name="sfb-ai-mode" value="api" ${s.ai_mode === 'api' ? 'checked' : ''} /> 外部 LLM / 本機 Ollama（經後端代理串流與精讀）</label>
          </div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <div class="sm:col-span-2"><label class="block text-[var(--muted-foreground)] mb-1">LLM Chat Endpoint（OpenAI 相容）</label><input id="sfb-llm-ep" value="${esc(s.llm_endpoint)}" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">Model 名稱</label><input id="sfb-llm-model" value="${esc(s.llm_model)}" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">API Key ${s.has_llm_api_key ? '<span class="text-[var(--success)]">(後端已安全保存)</span>' : '(留空適用本機 Ollama)'}</label><input id="sfb-llm-key" type="password" value="${esc(s.llm_api_key)}" placeholder="sk-..." class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">可選 Embedding Endpoint（進階語意 RAG）</label><input id="sfb-emb-ep" value="${esc(s.embed_endpoint)}" placeholder="http://127.0.0.1:11434/v1/embeddings" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">可選 Embedding Model</label><input id="sfb-emb-model" value="${esc(s.embed_model)}" placeholder="nomic-embed-text" class="w-full px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
          </div>
          <div class="flex justify-end gap-2">
            <button id="sfb-ai-save" type="button" class="px-4 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">儲存後端 AI 設定</button>
          </div>
        </div>
      `;
      bodyEl.querySelector('#sfb-ai-save').addEventListener('click', async () => {
        await apiJson('/api/settings', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            ai_mode: bodyEl.querySelector('input[name="sfb-ai-mode"]:checked')?.value || 'local',
            llm_endpoint: bodyEl.querySelector('#sfb-llm-ep').value.trim(),
            llm_model: bodyEl.querySelector('#sfb-llm-model').value.trim(),
            llm_api_key: bodyEl.querySelector('#sfb-llm-key').value.trim(),
            embed_endpoint: bodyEl.querySelector('#sfb-emb-ep').value.trim(),
            embed_model: bodyEl.querySelector('#sfb-emb-model').value.trim(),
          }),
        });
        await checkHealth(true);
        showToast('後端安全 AI 設定已儲存！', 'success');
        renderControlCenter();
      });
      return;
    }

    if (activeModalTab === 'academic') {
      const [{ settings: s }, cal] = await Promise.all([apiJson('/api/settings'), apiJson('/api/calendar/events')]);
      const icsUrl = new URL(apiUrl('/api/calendar/feed.ics'), location.href).href;
      bodyEl.innerHTML = `
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">📅 跨平台行程日曆 .ics 訂閱（Apple Calendar / Google Calendar / Outlook）</div>
          <div class="text-[var(--muted-foreground)]">目前已同步 <strong>${cal.count || 0}</strong> 筆行程（涵蓋專案里程碑、期刊截稿、審稿期限、統一待辦與自訂事件，並自動附帶截稿前 1 天提醒）。</div>
          <div class="flex flex-wrap gap-2">
            <input readonly value="${esc(icsUrl)}" class="flex-1 min-w-[220px] px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
            <button id="sfb-copy-ics" type="button" class="px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">複製訂閱網址</button>
            <a href="${esc(icsUrl)}" download="scholarflow_calendar.ics" class="px-3.5 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">下載 .ics 檔</a>
          </div>
        </div>
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">🔎 無 CORS 學術元資料與期刊分區查補（Crossref + OpenAlex）</div>
          <div class="flex gap-2">
            <input id="sfb-acad-q" placeholder="輸入 DOI（如 10.1037/met0000123）或論文標題…" class="flex-1 px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" />
            <button id="sfb-acad-go" type="button" class="px-4 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold shrink-0">查補分區</button>
          </div>
          <div id="sfb-acad-out"></div>
        </div>
        <div class="p-4 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">📚 Zotero Web API v3 後端代理同步</div>
          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2">
            <input id="sfb-zot-uid" value="${esc(s.zotero_user_id)}" placeholder="Zotero User ID（數字）" class="px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
            <input id="sfb-zot-key" type="password" value="${esc(s.zotero_api_key)}" placeholder="Zotero Private API Key" class="px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" />
          </div>
          <div class="flex gap-2">
            <button id="sfb-zot-save" type="button" class="px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">儲存 Zotero 金鑰</button>
            <button id="sfb-zot-pull" type="button" class="px-3.5 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">立即從 Zotero 拉取文獻</button>
          </div>
        </div>
      `;
      bodyEl.querySelector('#sfb-copy-ics').addEventListener('click', () => {
        navigator.clipboard?.writeText(icsUrl);
        showToast('已複製 .ics 日曆訂閱網址', 'success');
      });
      bodyEl.querySelector('#sfb-acad-go').addEventListener('click', async () => {
        const val = bodyEl.querySelector('#sfb-acad-q').value.trim();
        if (!val) return;
        const out = bodyEl.querySelector('#sfb-acad-out');
        out.innerHTML = '<div class="text-[var(--muted-foreground)]">透過後端查詢 Crossref 與 OpenAlex 中…</div>';
        const isDoi = /^10\.\d{4,9}\//i.test(val) || val.includes('doi.org/');
        const qs = isDoi ? `doi=${encodeURIComponent(val)}` : `title=${encodeURIComponent(val)}`;
        const r = await apiJson(`/api/academic/lookup?${qs}`);
        if (!r.found) {
          out.innerHTML = '<div class="text-[var(--warning)]">查無相符文獻（或目前環境無外部學術 API 連線）。</div>';
          return;
        }
        const jm = r.journal_metrics || {};
        out.innerHTML = `
          <div class="p-3 rounded-lg border border-[var(--border)] bg-[var(--card)] space-y-1">
            <div class="font-bold">${esc(r.title)} (${esc(r.year || '')})</div>
            <div class="text-[var(--muted-foreground)]">${esc((r.authors || []).join('; '))} · ${esc(r.venue || '')}</div>
            <div class="flex flex-wrap gap-2 pt-1">
              <span class="px-2 py-0.5 rounded bg-[var(--primary)]/15 text-[var(--link)] font-semibold">${esc(jm.estimated_tier || '已查詢')}</span>
              ${jm.impact_proxy_2yr ? `<span class="px-2 py-0.5 rounded bg-[var(--content)]">2年平均引用 ≈ ${jm.impact_proxy_2yr}</span>` : ''}
              ${jm.h_index ? `<span class="px-2 py-0.5 rounded bg-[var(--content)]">期刊 h-index: ${jm.h_index}</span>` : ''}
              <span class="px-2 py-0.5 rounded bg-[var(--content)]">被引次數：${r.citations || 0}</span>
              ${r.oa_pdf_url ? `<a href="${esc(r.oa_pdf_url)}" target="_blank" class="text-[var(--link)] underline">開啟 OA 原文 →</a>` : ''}
            </div>
          </div>`;
      });
      bodyEl.querySelector('#sfb-zot-save').addEventListener('click', async () => {
        await apiJson('/api/settings', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            zotero_user_id: bodyEl.querySelector('#sfb-zot-uid').value.trim(),
            zotero_api_key: bodyEl.querySelector('#sfb-zot-key').value.trim(),
          }),
        });
        showToast('已儲存 Zotero 後端憑證', 'success');
      });
      bodyEl.querySelector('#sfb-zot-pull').addEventListener('click', async () => {
        const r = await apiJson('/api/academic/zotero/pull', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ limit: 50, merge_into_state: true }),
        });
        if (!r.ok) {
          showToast(r.error || 'Zotero 同步失敗', 'error');
          return;
        }
        await hydrateFromSqlite({ initial: false });
        showToast(`Zotero 同步完成：拉取 ${r.fetched} 筆、新增 ${r.added} 筆至文獻庫！`, 'success');
      });
      return;
    }

    if (activeModalTab === 'scheduler') {
      const [{ settings: s }, ntfRes, rptRes] = await Promise.all([
        apiJson('/api/settings'),
        apiJson('/api/notifications'),
        apiJson('/api/reports/weekly'),
      ]);
      const ntfs = ntfRes.notifications || [];
      const rpts = rptRes.reports || [];
      bodyEl.innerHTML = `
        <div class="grid grid-cols-1 lg:grid-cols-2 gap-3">
          <div class="p-3.5 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
            <div class="flex items-center justify-between">
              <span class="font-bold">🔔 截稿預警與排程通知</span>
              <div class="flex gap-1.5">
                <button id="sfb-scan-now" type="button" class="px-2.5 py-1 rounded bg-[var(--primary)] text-[var(--primary-foreground)] font-medium">立即掃描截稿</button>
                <button id="sfb-read-all" type="button" class="px-2.5 py-1 rounded border border-[var(--border)] bg-[var(--card)]">全部已讀</button>
              </div>
            </div>
            <div class="space-y-1.5 max-h-52 overflow-y-auto">
              ${
                ntfs.length
                  ? ntfs
                      .map(
                        (n) => `
                <div class="p-2.5 rounded-lg border border-[var(--border)] bg-[var(--card)] ${n.read ? 'opacity-65' : ''}">
                  <div class="font-semibold">${esc(n.title)}</div>
                  <div class="text-[11px] text-[var(--muted-foreground)] whitespace-pre-wrap">${esc(n.body)}</div>
                </div>`
                      )
                      .join('')
                  : '<div class="text-[var(--muted-foreground)] text-center py-4">目前無未讀通知。</div>'
              }
            </div>
          </div>

          <div class="p-3.5 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
            <div class="flex items-center justify-between">
              <span class="font-bold">📋 每週組會週報自動生成</span>
              <button id="sfb-gen-rpt" type="button" class="px-3 py-1 rounded bg-[var(--primary)] text-[var(--primary-foreground)] font-medium">✨ 立即生成本週週報</button>
            </div>
            ${
              rpts.length
                ? `<div class="space-y-1.5">
                    <div class="flex items-center justify-between text-[11px] text-[var(--muted-foreground)]">
                      <span>最新：${esc(rpts[0].title)}</span>
                      <button id="sfb-copy-rpt" type="button" class="text-[var(--link)] underline">複製 Markdown</button>
                    </div>
                    <pre class="p-2.5 rounded-lg border border-[var(--border)] bg-[var(--card)] max-h-48 overflow-y-auto whitespace-pre-wrap font-sans text-[11px]">${esc(rpts[0].markdown)}</pre>
                  </div>`
                : '<div class="text-[var(--muted-foreground)] text-center py-4">尚未生成週報，點擊右上方按鈕立即產出。</div>'
            }
          </div>
        </div>

        <div class="p-3.5 rounded-xl border border-[var(--border)] bg-[var(--content)] space-y-2.5">
          <div class="font-bold">📡 外部推播與排程設定（Telegram Bot / Webhook / Email）</div>
          <div class="grid grid-cols-1 sm:grid-cols-3 gap-2">
            <div><label class="block text-[var(--muted-foreground)] mb-1">自動備份間隔（小時）</label><input id="sfb-bk-hr" type="number" value="${esc(s.backup_interval_hours)}" class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">截稿預警天數</label><input id="sfb-dl-days" type="number" value="${esc(s.deadline_alert_days)}" class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">Webhook URL（Slack/Discord/n8n）</label><input id="sfb-wh-url" value="${esc(s.webhook_url)}" placeholder="https://..." class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">Telegram Bot Token</label><input id="sfb-tg-tok" type="password" value="${esc(s.telegram_bot_token)}" class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">Telegram Chat ID</label><input id="sfb-tg-chat" value="${esc(s.telegram_chat_id)}" class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] font-mono" /></div>
            <div><label class="block text-[var(--muted-foreground)] mb-1">收件 Email（選填）</label><input id="sfb-smtp-to" value="${esc(s.smtp_to)}" class="w-full px-2.5 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)]" /></div>
          </div>
          <div class="flex flex-wrap justify-end gap-2">
            <button id="sfb-test-push" type="button" class="px-3 py-1.5 rounded-lg border border-[var(--border)] bg-[var(--card)] hover:border-[var(--primary)]">發送測試通知</button>
            <button id="sfb-sched-save" type="button" class="px-4 py-1.5 rounded-lg bg-[var(--primary)] text-[var(--primary-foreground)] font-semibold">儲存排程與推播設定</button>
          </div>
        </div>
      `;
      bodyEl.querySelector('#sfb-scan-now').addEventListener('click', async () => {
        const r = await apiJson('/api/notifications/scan', { method: 'POST' });
        showToast(`截稿掃描完成：未來 ${r.window_days} 天共 ${r.upcoming_count} 項（新增 ${r.new_alerts} 則提醒）`, 'success');
        renderControlCenter();
      });
      bodyEl.querySelector('#sfb-read-all').addEventListener('click', async () => {
        await apiJson('/api/notifications/read', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
        await checkHealth(true);
        renderControlCenter();
      });
      bodyEl.querySelector('#sfb-gen-rpt').addEventListener('click', async () => {
        await pushAllLocalToSqlite();
        await apiJson('/api/reports/weekly/generate', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ push_external: true }),
        });
        showToast('已生成最新一週博士組會週報！', 'success');
        renderControlCenter();
      });
      bodyEl.querySelector('#sfb-copy-rpt')?.addEventListener('click', () => {
        if (rpts[0]) {
          navigator.clipboard?.writeText(rpts[0].markdown);
          showToast('已複製週報 Markdown', 'success');
        }
      });
      bodyEl.querySelector('#sfb-sched-save').addEventListener('click', async () => {
        await apiJson('/api/settings', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            backup_interval_hours: parseInt(bodyEl.querySelector('#sfb-bk-hr').value, 10) || 24,
            deadline_alert_days: parseInt(bodyEl.querySelector('#sfb-dl-days').value, 10) || 7,
            webhook_url: bodyEl.querySelector('#sfb-wh-url').value.trim(),
            telegram_bot_token: bodyEl.querySelector('#sfb-tg-tok').value.trim(),
            telegram_chat_id: bodyEl.querySelector('#sfb-tg-chat').value.trim(),
            smtp_to: bodyEl.querySelector('#sfb-smtp-to').value.trim(),
          }),
        });
        showToast('排程與推播設定已儲存', 'success');
      });
      bodyEl.querySelector('#sfb-test-push').addEventListener('click', async () => {
        const r = await apiJson('/api/notifications/test', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({}),
        });
        showToast(r.message || '測試完成', 'success');
      });
    }
  }

  function keyWritePending(key, startedAt) {
    if (syncingKeys.has(key) || inflightKeys.has(key)) return true;
    const wroteAt = Number(lastLocalWrite[key] || 0);
    if (wroteAt && startedAt && wroteAt >= startedAt) return true;
    if (Date.now() - wroteAt < 1200) return true;
    return false;
  }

  function applyRemoteStore(store, startedAt) {
    const changedKeys = [];
    WATCH_KEYS.forEach((k) => {
      if (keyWritePending(k, startedAt)) return;
      const row = store[k];
      if (!row) return;
      const val = row.value;
      const str = typeof val === 'string' ? val : JSON.stringify(val);
      let prev = null;
      try {
        prev = localStorage.getItem(k);
      } catch (_) {}
      if (row.updated_at) lastAppliedTs[k] = row.updated_at;
      if (prev === str) return;
      if (window.__SF_MEM__) window.__SF_MEM__[k] = str;
      applyingRemote = true;
      try {
        localStorage.setItem(k, str);
      } catch (_) {}
      finally {
        applyingRemote = false;
      }
      changedKeys.push(k);
    });
    if (changedKeys.length) {
      window.dispatchEvent(new CustomEvent('sf-backend-hydrated', { detail: { keys: changedKeys, source: 'remote-poll' } }));
    }
  }

  async function pollRemoteChanges() {
    if (!connected || pollRunning) return;
    pollRunning = true;
    const startedAt = Date.now();
    try {
      // Compare stored values. A browser clock that ran ahead can leave an
      // older server timestamp on a newer editor write, so timestamps alone
      // cannot decide whether the open hub should pull.
      if (healthInfo && healthInfo.capabilities && healthInfo.capabilities.vault_active) {
        try {
          await apiJson('/api/vault/scan', { method: 'POST', timeoutMs: 8000 });
        } catch (_) {}
      }
      const res = await apiJson('/api/store', { timeoutMs: 8000 });
      applyRemoteStore(res.store || {}, startedAt);
    } catch (_) {}
    finally {
      pollRunning = false;
    }
  }

  function watchLocalWrites() {
    if (window.__sfStoreWriteHook) return;
    window.__sfStoreWriteHook = true;
    const proto = Object.getPrototypeOf(localStorage);
    const nativeSetItem = proto.setItem;
    proto.setItem = function (key, value) {
      nativeSetItem.call(this, key, value);
      if (this !== localStorage || applyingRemote) return;
      const name = String(key || '');
      if (!name.startsWith('scholarflow_') || name === BACKEND_URL_KEY) return;
      syncKey(name, String(value));
    };
  }

  function startRemotePoll() {
    if (pollTimer) return;
    pollTimer = setInterval(pollRemoteChanges, 1200);
  }

  function stopRemotePoll() {
    if (!pollTimer) return;
    clearInterval(pollTimer);
    pollTimer = null;
  }

  // -------------------- Public SFBackend API --------------------

  window.SFBackend = {
    isConnected: () => connected,
    getHealth: () => healthInfo,
    getBaseUrl: () => baseUrl,
    getIcsUrl: () => apiUrl('/api/calendar/feed.ics'),
    apiUrl,
    checkHealth,
    syncKey,
    noteUserModeChoice,
    beginHydrationModeWrite,
    endHydrationModeWrite,
    watchLocalWrites,
    pushAllLocalToSqlite,
    hydrateFromSqlite: (opts) => hydrateFromSqlite(opts == null ? { initial: false } : opts),
    openControlCenter,
    openVaultCenter: () => openControlCenter('vault'),

    async uploadPdfAndOrganize(file, topics) {
      const fd = new FormData();
      fd.append('file', file);
      if (Array.isArray(topics) && topics.length) {
        fd.append('topics_json', JSON.stringify(topics));
      }
      const res = await apiJson('/api/pdf/ai-organize', {
        method: 'POST',
        body: fd,
        timeoutMs: 90000,
      });
      checkHealth(true);
      return res;
    },

    async uploadPdfsBatch(files, topics) {
      const fd = new FormData();
      Array.from(files || []).forEach((f) => fd.append('files', f));
      if (Array.isArray(topics) && topics.length) {
        fd.append('topics_json', JSON.stringify(topics));
      }
      const res = await apiJson('/api/pdf/ai-organize-batch', {
        method: 'POST',
        body: fd,
        timeoutMs: 180000,
      });
      checkHealth(true);
      return res;
    },

    async organizeText(rawText, filename, topics) {
      const res = await apiJson('/api/pdf/ai-organize-text', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ raw_text: rawText, filename: filename || 'pasted_paper.txt', topics: topics || null }),
        timeoutMs: 90000,
      });
      checkHealth(true);
      return res;
    },

    async queryRag(query, topK = 6, docIds = null) {
      return apiJson('/api/rag/query', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, top_k: topK, doc_ids: docIds }),
        timeoutMs: 25000,
      });
    },

    async chat(messages, opts = {}) {
      return apiJson('/api/ai/chat', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          messages,
          use_rag: opts.useRag !== false,
          top_k: opts.topK || 6,
          temperature: opts.temperature ?? 0.25,
        }),
        timeoutMs: 65000,
      });
    },

    async lookupPaper(doi, title) {
      const qs = new URLSearchParams();
      if (doi) qs.set('doi', doi);
      if (title) qs.set('title', title);
      return apiJson(`/api/academic/lookup?${qs.toString()}`, { timeoutMs: 20000 });
    },

    async similarityGraph(opts = {}) {
      const qs = new URLSearchParams();
      if (opts.q) qs.set('q', opts.q);
      if (opts.doi) qs.set('doi', opts.doi);
      if (opts.title) qs.set('title', opts.title);
      if (opts.openalexId) qs.set('openalex_id', opts.openalexId);
      return apiJson(`/api/academic/similarity-graph?${qs.toString()}`, { timeoutMs: 60000 });
    },

    async similarityGraphRelations(payload = {}) {
      return apiJson('/api/academic/similarity-graph/relations', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          nodes: payload.nodes || [],
          edges: payload.edges || [],
          citation_edges: payload.citation_edges || [],
        }),
        timeoutMs: 70000,
      });
    },

    async similarityGraphSurprise() {
      return apiJson('/api/academic/similarity-graph/surprise', { timeoutMs: 25000 });
    },

    async similarityGraphNeighbours(openalexId) {
      const qs = new URLSearchParams();
      if (openalexId) qs.set('openalex_id', openalexId);
      return apiJson(`/api/academic/similarity-graph/neighbours?${qs.toString()}`, { timeoutMs: 45000 });
    },

    async similarityGraphIdeaTerms(openalexId) {
      const qs = new URLSearchParams();
      if (openalexId) qs.set('openalex_id', openalexId);
      return apiJson(`/api/academic/similarity-graph/idea-terms?${qs.toString()}`, { timeoutMs: 25000 });
    },

    async similarityGraphJump(payload = {}) {
      return apiJson('/api/academic/similarity-graph/jump', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          seed_id: payload.seed_id || '',
          route: payload.route || 'cocite',
          field: payload.field || 'any',
          idea_term_ids: payload.idea_term_ids || [],
          tried_ids: payload.tried_ids || [],
        }),
        timeoutMs: 90000,
      });
    },

    async similarityGraphBridge(payload = {}) {
      return apiJson('/api/academic/similarity-graph/bridge', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          a_id: payload.a_id || '',
          b_id: payload.b_id || '',
          b_query: payload.b_query || '',
          mode: payload.mode || 'fewest',
        }),
        timeoutMs: 90000,
      });
    },
  };

  function boot() {
    watchLocalWrites();
    injectHeaderPill();
    checkHealth(true);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();

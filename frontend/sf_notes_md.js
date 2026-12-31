/**
 * Shared ScholarFlow note Markdown: sanitized render, insert image/link, live preview.
 * Stored note text stays Markdown/plain text so existing notes remain readable.
 */
(function (global) {
  'use strict';

  const MAX_IMAGE_BYTES = 1.5 * 1024 * 1024;
  const STYLE_ID = 'sf-notes-md-style';

  function esc(s) {
    return String(s ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function decodeBasic(s) {
    return String(s ?? '')
      .replace(/&quot;/g, '"')
      .replace(/&#39;/g, "'")
      .replace(/&lt;/g, '<')
      .replace(/&gt;/g, '>')
      .replace(/&amp;/g, '&');
  }

  function safeUrl(raw, kind) {
    const url = decodeBasic(String(raw || '')).trim();
    if (!url) return '';
    if (/[\u0000-\u001F\u007F]/.test(url)) return '';
    const lower = url.toLowerCase();
    if (lower.startsWith('javascript:') || lower.startsWith('vbscript:') || lower.startsWith('data:text')) return '';
    if (kind === 'image') {
      if (/^https?:\/\//i.test(url)) return url;
      if (/^data:image\/(png|jpeg|jpg|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(url)) return url.replace(/\s+/g, '');
      return '';
    }
    if (/^https?:\/\//i.test(url) || /^mailto:/i.test(url)) return url;
    return '';
  }

  function renderInline(src) {
    const raw = String(src || '');
    const slots = [];
    const park = (html) => {
      const key = '\u0000SF' + slots.length + '\u0000';
      slots.push(html);
      return key;
    };

    let text = raw.replace(/`([^`]+)`/g, (_, code) => park('<code>' + esc(code) + '</code>'));

    text = text.replace(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (_, alt, href) => {
      const safe = safeUrl(href, 'image');
      if (!safe) return park('<span class="sf-md-bad">' + esc(alt) + '</span>');
      return park('<img src="' + esc(safe) + '" alt="' + esc(alt) + '" loading="lazy" referrerpolicy="no-referrer" />');
    });

    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/g, (_, label, href) => {
      const safe = safeUrl(href, 'link');
      if (!safe) return park(esc(label));
      return park('<a href="' + esc(safe) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + '</a>');
    });

    text = text.replace(/(^|[\s(])((?:https?:\/\/)[^\s<]+)/g, (full, lead, url) => {
      const trimmed = url.replace(/[),.;!?]+$/, '');
      const tail = url.slice(trimmed.length);
      const safe = safeUrl(trimmed, 'link');
      if (!safe) return full;
      return lead + park('<a href="' + esc(safe) + '" target="_blank" rel="noopener noreferrer">' + esc(safe) + '</a>') + tail;
    });

    text = text.replace(/\[\[([^\]]+)\]\]/g, (_, name) => park('<span class="sf-md-wiki">[[' + esc(name) + ']]</span>'));
    text = esc(text);
    text = text.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    text = text.replace(/__([^_]+)__/g, '<strong>$1</strong>');
    text = text.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
    text = text.replace(/(^|[^_])_([^_\n]+)_(?!_)/g, '$1<em>$2</em>');
    text = text.replace(/~~([^~]+)~~/g, '<del>$1</del>');

    return text.replace(/\u0000SF(\d+)\u0000/g, (_, i) => slots[Number(i)] || '');
  }

  function isTableSep(line) {
    return /^\s*\|?(\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$/.test(line);
  }

  function splitRow(line) {
    let s = line.trim();
    if (s.startsWith('|')) s = s.slice(1);
    if (s.endsWith('|')) s = s.slice(0, -1);
    return s.split('|').map((c) => c.trim());
  }

  function render(src) {
    const raw = String(src || '').replace(/\r\n?/g, '\n');
    if (!raw.trim()) return '';
    const lines = raw.split('\n');
    const out = [];
    let i = 0;

    const flushPara = (buf) => {
      if (!buf.length) return;
      out.push('<p>' + buf.map(renderInline).join('<br />') + '</p>');
      buf.length = 0;
    };

    while (i < lines.length) {
      const line = lines[i];

      if (/^```/.test(line)) {
        const lang = line.slice(3).trim();
        const body = [];
        i += 1;
        while (i < lines.length && !/^```/.test(lines[i])) {
          body.push(lines[i]);
          i += 1;
        }
        if (i < lines.length) i += 1;
        out.push('<pre><code' + (lang ? ' data-lang="' + esc(lang) + '"' : '') + '>' + esc(body.join('\n')) + '</code></pre>');
        continue;
      }

      if (/^\s*([-*_])\1{2,}\s*$/.test(line)) {
        out.push('<hr />');
        i += 1;
        continue;
      }

      const heading = /^(#{1,6})\s+(.+)$/.exec(line);
      if (heading) {
        const level = heading[1].length;
        out.push('<h' + level + '>' + renderInline(heading[2]) + '</h' + level + '>');
        i += 1;
        continue;
      }

      if (/^\s*>/.test(line)) {
        const quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) {
          quote.push(lines[i].replace(/^\s*>\s?/, ''));
          i += 1;
        }
        out.push('<blockquote>' + render(quote.join('\n')) + '</blockquote>');
        continue;
      }

      if (line.includes('|') && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        const headers = splitRow(line);
        i += 2;
        const rows = [];
        while (i < lines.length && lines[i].includes('|') && lines[i].trim()) {
          rows.push(splitRow(lines[i]));
          i += 1;
        }
        out.push(
          '<table><thead><tr>' +
            headers.map((h) => '<th>' + renderInline(h) + '</th>').join('') +
            '</tr></thead><tbody>' +
            rows.map((r) => '<tr>' + headers.map((_, idx) => '<td>' + renderInline(r[idx] || '') + '</td>').join('') + '</tr>').join('') +
            '</tbody></table>'
        );
        continue;
      }

      const ul = /^\s*[-*+]\s+(.+)$/.exec(line);
      const ol = /^\s*\d+[.)]\s+(.+)$/.exec(line);
      if (ul || ol) {
        const ordered = !!ol;
        const items = [];
        while (i < lines.length) {
          const m = ordered ? /^\s*\d+[.)]\s+(.+)$/.exec(lines[i]) : /^\s*[-*+]\s+(.+)$/.exec(lines[i]);
          if (!m) break;
          items.push('<li>' + renderInline(m[1]) + '</li>');
          i += 1;
        }
        out.push((ordered ? '<ol>' : '<ul>') + items.join('') + (ordered ? '</ol>' : '</ul>'));
        continue;
      }

      if (!line.trim()) {
        i += 1;
        continue;
      }

      const para = [];
      while (
        i < lines.length &&
        lines[i].trim() &&
        !/^```/.test(lines[i]) &&
        !/^(#{1,6})\s+/.test(lines[i]) &&
        !/^\s*>/.test(lines[i]) &&
        !/^\s*[-*+]\s+/.test(lines[i]) &&
        !/^\s*\d+[.)]\s+/.test(lines[i]) &&
        !/^\s*([-*_])\1{2,}\s*$/.test(lines[i])
      ) {
        para.push(lines[i]);
        i += 1;
      }
      flushPara(para);
    }

    return out.join('');
  }

  function ensureStyle() {
    if (typeof document === 'undefined') return;
    if (document.getElementById(STYLE_ID)) return;
    const style = document.createElement('style');
    style.id = STYLE_ID;
    style.textContent = [
      '.sf-note-toolbar{display:flex;flex-wrap:wrap;gap:.4rem;align-items:center;margin:.15rem 0 .35rem}',
      '.sf-note-toolbar button{padding:.28rem .65rem;border-radius:.55rem;border:1px solid var(--border);background:var(--content);color:var(--foreground);font-size:12px;cursor:pointer}',
      '.sf-note-toolbar button:hover{border-color:var(--primary)}',
      '.sf-note-hint{font-size:11px;color:var(--muted-foreground)}',
      '.sf-md-preview{margin-top:.45rem;padding:.7rem .85rem;border:1px solid var(--border);border-radius:.8rem;background:var(--background);min-height:2.4rem}',
      '.sf-md-preview-label{font-size:11px;font-weight:600;color:var(--muted-foreground);margin-bottom:.35rem}',
      '.sf-md,.sf-md-preview{line-height:1.65;word-break:break-word}',
      '.sf-md p,.sf-md-preview p{margin:.35rem 0}',
      '.sf-md h1,.sf-md h2,.sf-md h3,.sf-md h4,.sf-md-preview h1,.sf-md-preview h2,.sf-md-preview h3,.sf-md-preview h4{font-weight:700;margin:.55rem 0 .3rem;line-height:1.35}',
      '.sf-md h1,.sf-md-preview h1{font-size:1.2rem}.sf-md h2,.sf-md-preview h2{font-size:1.08rem}.sf-md h3,.sf-md-preview h3{font-size:1rem}',
      '.sf-md ul,.sf-md ol,.sf-md-preview ul,.sf-md-preview ol{margin:.35rem 0 .35rem 1.2rem}',
      '.sf-md ul,.sf-md-preview ul{list-style:disc}.sf-md ol,.sf-md-preview ol{list-style:decimal}',
      '.sf-md blockquote,.sf-md-preview blockquote{margin:.4rem 0;padding:.15rem 0 .15rem .7rem;border-left:3px solid var(--border);color:var(--muted-foreground)}',
      '.sf-md pre,.sf-md-preview pre{margin:.45rem 0;padding:.55rem .7rem;border-radius:.55rem;background:var(--content);overflow:auto;font-size:12px}',
      '.sf-md code,.sf-md-preview code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.92em}',
      '.sf-md img,.sf-md-preview img{max-width:100%;height:auto;border-radius:.5rem;margin:.35rem 0;border:1px solid var(--border)}',
      '.sf-md a,.sf-md-preview a{color:var(--link);text-decoration:underline}',
      '.sf-md table,.sf-md-preview table{border-collapse:collapse;margin:.45rem 0;width:100%;font-size:12px}',
      '.sf-md th,.sf-md td,.sf-md-preview th,.sf-md-preview td{border:1px solid var(--border);padding:.3rem .45rem;text-align:left}',
      '.sf-md-wiki{color:var(--link)}',
      '.sf-md-empty{color:var(--muted-foreground);font-size:12px}',
      '.sf-md-dialog{position:fixed;inset:0;z-index:90;background:rgba(15,23,42,.38);display:flex;align-items:center;justify-content:center;padding:1rem}',
      '.sf-md-dialog-card{width:min(28rem,100%);background:var(--card);color:var(--foreground);border:1px solid var(--border);border-radius:1rem;padding:1rem;display:flex;flex-direction:column;gap:.65rem;box-shadow:0 12px 40px rgba(15,23,42,.18)}',
      '.sf-md-dialog-card h3{font-size:14px;font-weight:700;margin:0}',
      '.sf-md-dialog-card label{display:flex;flex-direction:column;gap:.25rem;font-size:12px}',
      '.sf-md-dialog-card input[type=text],.sf-md-dialog-card input[type=url]{padding:.45rem .6rem;border-radius:.55rem;border:1px solid var(--border);background:var(--background);color:var(--foreground)}',
      '.sf-md-dialog-actions{display:flex;justify-content:flex-end;gap:.4rem}',
      '.sf-md-dialog-actions button{padding:.35rem .7rem;border-radius:.55rem;border:1px solid var(--border);background:var(--content);cursor:pointer}',
      '.sf-md-dialog-actions .sf-md-ok{background:var(--primary);color:var(--primary-foreground);border-color:var(--primary)}'
    ].join('');
    document.head.appendChild(style);
  }

  function insertAtCursor(textarea, snippet) {
    if (!textarea) return;
    const start = textarea.selectionStart ?? textarea.value.length;
    const end = textarea.selectionEnd ?? textarea.value.length;
    const before = textarea.value.slice(0, start);
    const after = textarea.value.slice(end);
    const padBefore = before && !before.endsWith('\n') ? '\n' : '';
    const padAfter = after && !after.startsWith('\n') ? '\n' : '';
    const next = before + padBefore + snippet + padAfter + after;
    textarea.value = next;
    const caret = (before + padBefore + snippet).length;
    textarea.focus();
    try { textarea.setSelectionRange(caret, caret); } catch (_) {}
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function closeDialog() {
    document.querySelectorAll('.sf-md-dialog').forEach((el) => el.remove());
  }

  function openDialog(title, bodyHtml, onSubmit) {
    ensureStyle();
    closeDialog();
    const wrap = document.createElement('div');
    wrap.className = 'sf-md-dialog';
    wrap.innerHTML = '<form class="sf-md-dialog-card">' +
      '<h3>' + esc(title) + '</h3>' + bodyHtml +
      '<div class="sf-md-dialog-actions">' +
      '<button type="button" class="sf-md-cancel">取消</button>' +
      '<button type="submit" class="sf-md-ok">插入</button>' +
      '</div></form>';
    document.body.appendChild(wrap);
    const form = wrap.querySelector('form');
    wrap.addEventListener('click', (e) => { if (e.target === wrap) closeDialog(); });
    wrap.querySelector('.sf-md-cancel')?.addEventListener('click', closeDialog);
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      onSubmit(form);
    });
    const first = form.querySelector('input');
    if (first) setTimeout(() => first.focus(), 20);
    return form;
  }

  function promptLink(textarea) {
    const selected = textarea.value.slice(textarea.selectionStart || 0, textarea.selectionEnd || 0);
    openDialog('插入連結',
      '<label>顯示文字<input name="label" type="text" value="' + esc(selected) + '" placeholder="例如：研究方法說明" /></label>' +
      '<label>網址<input name="url" type="url" required placeholder="https://" /></label>',
      (form) => {
        const url = safeUrl(form.url.value, 'link');
        if (!url) {
          form.url.focus();
          return;
        }
        const label = (form.label.value || url).trim() || url;
        insertAtCursor(textarea, '[' + label.replace(/[\[\]]/g, '') + '](' + url + ')');
        closeDialog();
      }
    );
  }

  function readImageFile(file) {
    return new Promise((resolve, reject) => {
      if (!file) return reject(new Error('沒有選擇圖片'));
      if (!/^image\/(png|jpeg|jpg|gif|webp)$/i.test(file.type)) return reject(new Error('只支援 PNG、JPEG、GIF 或 WebP 圖片'));
      if (file.size > MAX_IMAGE_BYTES) return reject(new Error('圖片請小於 1.5 MB，或改插入圖片網址'));
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || ''));
      reader.onerror = () => reject(new Error('讀取圖片失敗'));
      reader.readAsDataURL(file);
    });
  }

  function promptImage(textarea) {
    const form = openDialog('插入圖片',
      '<label>圖片網址<input name="url" type="url" placeholder="https://" /></label>' +
      '<label>或選擇本機圖片<input name="file" type="file" accept="image/png,image/jpeg,image/gif,image/webp" /></label>' +
      '<label>替代文字<input name="alt" type="text" placeholder="圖片說明" /></label>' +
      '<div class="sf-md-hint" data-sf-img-err></div>',
      (formEl) => {
        const alt = (formEl.alt.value || '圖片').trim() || '圖片';
        const file = formEl.file.files && formEl.file.files[0];
        const err = formEl.querySelector('[data-sf-img-err]');
        const finish = (src) => {
          const safe = safeUrl(src, 'image');
          if (!safe) {
            if (err) err.textContent = '請提供 https 圖片網址，或選擇本機圖片';
            return;
          }
          insertAtCursor(textarea, '![' + alt.replace(/[\[\]]/g, '') + '](' + safe + ')');
          closeDialog();
        };
        if (file) {
          readImageFile(file).then(finish).catch((e) => { if (err) err.textContent = e.message || '無法插入圖片'; });
          return;
        }
        finish(formEl.url.value);
      }
    );
    return form;
  }

  function refresh(textarea) {
    if (!textarea || !textarea._sfMdPreview) return;
    const html = render(textarea.value);
    textarea._sfMdPreview.innerHTML = html || '<div class="sf-md-empty">Markdown 預覽會顯示在這裡，圖片與連結會編譯出來。</div>';
  }

  function bind(textarea) {
    if (!textarea || textarea._sfMdBound) {
      refresh(textarea);
      return textarea;
    }
    ensureStyle();
    textarea._sfMdBound = true;
    textarea.setAttribute('data-sf-note-editor', '1');
    if (!textarea.getAttribute('placeholder')) {
      textarea.setAttribute('placeholder', '可用 Markdown 撰寫，例如 **粗體**、[連結](https://)、![圖片](https://)');
    } else if (!/Markdown/i.test(textarea.getAttribute('placeholder') || '')) {
      textarea.setAttribute('placeholder', textarea.getAttribute('placeholder') + '（可用 Markdown）');
    }

    const toolbar = document.createElement('div');
    toolbar.className = 'sf-note-toolbar';
    toolbar.innerHTML =
      '<button type="button" data-sf-insert-image>插入圖片</button>' +
      '<button type="button" data-sf-insert-link>插入連結</button>' +
      '<span class="sf-note-hint">支援 Markdown 寫法與編譯預覽</span>';

    const previewWrap = document.createElement('div');
    previewWrap.className = 'sf-md-preview';
    previewWrap.setAttribute('data-sf-user', '1');
    previewWrap.innerHTML = '<div class="sf-md-preview-label">Markdown 預覽</div><div class="sf-md-preview-body"></div>';

    const parent = textarea.parentNode;
    parent.insertBefore(toolbar, textarea);
    if (textarea.nextSibling) parent.insertBefore(previewWrap, textarea.nextSibling);
    else parent.appendChild(previewWrap);

    textarea._sfMdPreview = previewWrap.querySelector('.sf-md-preview-body');
    toolbar.querySelector('[data-sf-insert-image]')?.addEventListener('click', () => promptImage(textarea));
    toolbar.querySelector('[data-sf-insert-link]')?.addEventListener('click', () => promptLink(textarea));
    textarea.addEventListener('input', () => refresh(textarea));
    textarea.addEventListener('paste', (e) => {
      const items = e.clipboardData && e.clipboardData.items;
      if (!items) return;
      for (let i = 0; i < items.length; i++) {
        const item = items[i];
        if (item.kind === 'file' && /^image\//.test(item.type)) {
          const file = item.getAsFile();
          e.preventDefault();
          readImageFile(file).then((src) => {
            const safe = safeUrl(src, 'image');
            if (safe) insertAtCursor(textarea, '![圖片](' + safe + ')');
          }).catch(() => {});
          return;
        }
      }
    });
    refresh(textarea);
    return textarea;
  }

  function bindAll(root) {
    const scope = root && root.querySelectorAll ? root : document;
    scope.querySelectorAll('textarea[data-sf-note-editor]').forEach((ta) => bind(ta));
  }

  function viewHtml(src, emptyText) {
    const html = render(src);
    if (!html) return '<div class="sf-md-empty">' + esc(emptyText || '（無內容）') + '</div>';
    return '<div class="sf-md" data-sf-user="1">' + html + '</div>';
  }

  function fillView(el, src, emptyText) {
    if (!el) return;
    ensureStyle();
    el.setAttribute('data-sf-user', '1');
    el.innerHTML = viewHtml(src, emptyText);
  }

  global.SFNotesMd = {
    render,
    esc,
    safeUrl,
    bind,
    bindAll,
    refresh,
    insertAtCursor,
    viewHtml,
    fillView
  };
})(typeof window !== 'undefined' ? window : globalThis);

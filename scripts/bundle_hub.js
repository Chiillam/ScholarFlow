#!/usr/bin/env node
/**
 * Reproducible bundler for ScholarFlow Unified Hub:
 * Packs all 9 sub-platform HTML files into window.__SF_APPS__ inside scholar_hub.html
 * and keeps index.html in sync, with strict CSP/HTML5 & vm.Script verification.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..');
const FRONTEND_DIR = path.join(ROOT, 'frontend');
const PLATFORMS_DIR = path.join(FRONTEND_DIR, 'platforms');
const FILES = [
  'project_manager.html',
  'scholar_workbench.html',
  'pdf_reader.html',
  'sketch_board.html',
  'notes_studio.html',
  'draft_architect.html',
  'ai_writing_studio.html',
  'rebuttal_studio.html',
  'analytics_studio.html',
];

function escapeJsStr(s) {
  return JSON.stringify(s)
    .replace(/<\//g, '<\\/')
    .replace(/<!--/g, '<\\!--')
    .replace(/-->/g, '--\\>');
}

function escapeScriptCode(code) {
  return code
    .replace(/<\/script/gi, '<\\/script')
    .replace(/<\/head/gi, '<\\/head')
    .replace(/<\/body/gi, '<\\/body')
    .replace(/<\/html/gi, '<\\/html')
    .replace(/<!--/g, '<\\!--')
    .replace(/-->/g, '--\\>');
}

function extractSubApp(filePath) {
  const html = fs.readFileSync(filePath, 'utf8');
  const bodyMatch = html.match(/<body([^>]*)>([\s\S]*?)<\/body>/i);
  if (!bodyMatch) throw new Error(`Missing <body> in ${filePath}`);
  const classMatch = bodyMatch[1].match(/class="([^"]*)"/i);
  const bodyClass = classMatch ? classMatch[1] : '';

  const styles = [];
  const headMatch = html.match(/<head[^>]*>([\s\S]*?)<\/head>/i);
  if (headMatch) {
    const styleRe = /<style([^>]*)>([\s\S]*?)<\/style>/gi;
    let m;
    while ((m = styleRe.exec(headMatch[1])) !== null) {
      if (/id="sf-theme-vars"/i.test(m[1])) continue;
      styles.push(m[2]);
    }
  }

  let rawBody = bodyMatch[2];
  const scripts = [];
  rawBody = rawBody.replace(/<script([^>]*)>([\s\S]*?)<\/script>/gi, (full, attrs, code) => {
    if (/id="sf-theme-sync"/i.test(attrs)) return '';
    if (/sf-switcher/.test(code) && code.includes('data-sf-current')) return '';
    if (code.trim()) scripts.push(code);
    return '';
  });
  rawBody = rawBody.replace(/<nav[^>]*id="sf-switcher"[^>]*>[\s\S]*?<\/nav>/i, '');

  return {
    bodyClass,
    styles: styles.join('\n'),
    bodyHtml: rawBody.trim(),
    scriptCode: scripts.join('\n;\n'),
  };
}

let appsBundle = 'window.__SF_APPS__ = {\n';
for (let i = 0; i < FILES.length; i++) {
  const f = FILES[i];
  const app = extractSubApp(path.join(PLATFORMS_DIR, f));
  new vm.Script(`(function(window, document, localStorage, self, globalThis){\n${app.scriptCode}\n})`);
  appsBundle += `  ${JSON.stringify(f)}: {\n`;
  appsBundle += `    bodyClass: ${escapeJsStr(app.bodyClass)},\n`;
  appsBundle += `    styles: ${escapeJsStr(app.styles)},\n`;
  appsBundle += `    bodyHtml: ${escapeJsStr(app.bodyHtml)},\n`;
  appsBundle += `    mount: function(window, document, localStorage, self, globalThis) {\n${escapeScriptCode(app.scriptCode)}\n    }\n`;
  appsBundle += `  }${i < FILES.length - 1 ? ',' : ''}\n`;
}
appsBundle += '};\n';

const sandbox = { window: {} };
new vm.Script(appsBundle).runInNewContext(sandbox);
const keys = Object.keys(sandbox.window.__SF_APPS__);
if (keys.length !== FILES.length) throw new Error('Sub-app key count mismatch');

const hubPath = path.join(FRONTEND_DIR, 'scholar_hub.html');
const hub = fs.readFileSync(hubPath, 'utf8');
const sIdx = hub.indexOf('<script id="sf-apps-bundle">');
if (sIdx === -1) throw new Error('Missing <script id="sf-apps-bundle"> in frontend/scholar_hub.html');
const eIdx = hub.indexOf('</script>', sIdx);
if (eIdx === -1) throw new Error('Missing closing </script> for sf-apps-bundle');

const updatedHub = hub.slice(0, sIdx) + `<script id="sf-apps-bundle">\n${appsBundle}</script>` + hub.slice(eIdx + '</script>'.length);

const count = (re) => (updatedHub.match(re) || []).length;
const stats = {
  html: [count(/<html\b/gi), count(/<\/html>/gi)],
  head: [count(/<head\b/gi), count(/<\/head>/gi)],
  body: [count(/<body\b/gi), count(/<\/body>/gi)],
  script: [count(/<script\b/gi), count(/<\/script>/gi)],
};
if (stats.html[0] !== 1 || stats.html[1] !== 1 || stats.body[0] !== 1 || stats.body[1] !== 1 || stats.script[0] !== stats.script[1]) {
  throw new Error('Corrupted HTML structure: ' + JSON.stringify(stats));
}

fs.writeFileSync(hubPath, updatedHub, 'utf8');
fs.writeFileSync(path.join(FRONTEND_DIR, 'index.html'), updatedHub, 'utf8');
console.log('Bundled all', keys.length, 'platforms from frontend/platforms/ into frontend/scholar_hub.html & frontend/index.html | tags:', JSON.stringify(stats));

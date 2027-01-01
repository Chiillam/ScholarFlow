'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

function extractFn(src, name) {
  const start = src.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`missing ${name}`);
  const brace = src.indexOf('{', start);
  let depth = 0;
  for (let i = brace; i < src.length; i++) {
    if (src[i] === '{') depth += 1;
    else if (src[i] === '}') {
      depth -= 1;
      if (depth === 0) return src.slice(start, i + 1);
    }
  }
  throw new Error(`unclosed ${name}`);
}

const hub = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'scholar_hub.html'), 'utf8');
assert(hub.includes('id="qc-title"'), 'compact inbox has a title field');
assert(hub.includes('id="qc-input"'), 'compact inbox keeps the body textarea');
assert(!hub.includes('splitQuickCaptureText'), 'first-line title split is gone');
assert(hub.includes('title, content: body'), 'compact save stores typed text as body');
assert(hub.includes('id="fi-add-title"'), 'full inbox add form has a title field');

const sandbox = {};
vm.runInNewContext(
  [
    extractFn(hub, 'formatQuickCaptureDateTimeTitle'),
    extractFn(hub, 'resolveQuickCaptureTitle'),
    extractFn(hub, 'quickCaptureBody'),
    'this.formatQuickCaptureDateTimeTitle = formatQuickCaptureDateTimeTitle;',
    'this.resolveQuickCaptureTitle = resolveQuickCaptureTitle;',
    'this.quickCaptureBody = quickCaptureBody;'
  ].join('\n'),
  sandbox
);

const fixed = new Date(2027, 0, 1, 11, 49, 32);
assert(sandbox.formatQuickCaptureDateTimeTitle(fixed) === '2027年1月1日 11:49:32', 'datetime title format');
assert(sandbox.resolveQuickCaptureTitle('  自訂標題  ', fixed) === '自訂標題', 'custom title kept');
assert(sandbox.resolveQuickCaptureTitle('   ', fixed) === '2027年1月1日 11:49:32', 'blank title uses datetime');
assert(sandbox.quickCaptureBody('\n靈感內文第一行\n第二行\n') === '靈感內文第一行\n第二行', 'body keeps all typed lines');

console.log('quick capture title/body helpers ok');

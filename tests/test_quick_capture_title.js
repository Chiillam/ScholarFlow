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
assert(!/function formatQuickCaptureDateTimeTitle[\s\S]*?getUTC/.test(hub), 'datetime title does not use UTC getters');
assert(hub.includes('browserLocalTimeZone'), 'datetime title reads the browser local timezone');
assert(hub.includes('paperProbe'), 'paper classification ignores generated datetime titles');
assert(hub.includes('extractQuickCaptureDueDate'), 'due dates read title and body');

const sandbox = { Intl, Date };
vm.runInNewContext(
  [
    extractFn(hub, 'browserLocalTimeZone'),
    extractFn(hub, 'formatQuickCaptureDateTimeTitle'),
    extractFn(hub, 'isQuickCaptureDateTimeTitle'),
    extractFn(hub, 'resolveQuickCaptureTitle'),
    extractFn(hub, 'quickCaptureBody'),
    extractFn(hub, 'extractQuickCaptureDueDate'),
    extractFn(hub, 'isStructuralNonTitlePaperLine'),
    'this.formatQuickCaptureDateTimeTitle = formatQuickCaptureDateTimeTitle;',
    'this.isQuickCaptureDateTimeTitle = isQuickCaptureDateTimeTitle;',
    'this.resolveQuickCaptureTitle = resolveQuickCaptureTitle;',
    'this.quickCaptureBody = quickCaptureBody;',
    'this.extractQuickCaptureDueDate = extractQuickCaptureDueDate;',
    'this.isStructuralNonTitlePaperLine = isStructuralNonTitlePaperLine;'
  ].join('\n'),
  sandbox
);

const instant = new Date('2027-01-01T03:52:51.000Z');
const localTitle = sandbox.formatQuickCaptureDateTimeTitle(instant);
const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
if (tz === 'Asia/Shanghai') {
  assert(localTitle === '2027年1月1日 11:52:51', 'Shanghai local title, got ' + localTitle);
} else if (tz === 'UTC') {
  assert(localTitle === '2027年1月1日 03:52:51', 'UTC local title, got ' + localTitle);
} else {
  assert(sandbox.isQuickCaptureDateTimeTitle(localTitle), 'local title matches datetime pattern: ' + localTitle);
}

assert(sandbox.resolveQuickCaptureTitle('  自訂標題  ', '2027年1月1日 11:52:51') === '自訂標題', 'custom title kept');
assert(sandbox.resolveQuickCaptureTitle('   ', '2027年1月1日 11:52:51') === '2027年1月1日 11:52:51', 'blank title keeps the shown local default');
assert(sandbox.quickCaptureBody('\n靈感內文第一行\n第二行\n') === '靈感內文第一行\n第二行', 'body keeps all typed lines');
assert(sandbox.extractQuickCaptureDueDate('交報告 2027-02-15', '沒有日期') === '2027-02-15', 'title date becomes due date');
assert(sandbox.extractQuickCaptureDueDate('2027年1月1日 11:52:51', '正文 2027-03-01') === '2027-03-01', 'generated title is not a due date');
assert(sandbox.isQuickCaptureDateTimeTitle('2027年1月1日 11:52:51'), 'generated title recognized');
assert(sandbox.isStructuralNonTitlePaperLine('2027年1月1日 11:52:51'), 'datetime title is not a paper name');
assert(sandbox.isStructuralNonTitlePaperLine('2027年1月1日'), 'date-only title stays a non-title');

console.log('quick capture title/body helpers ok', tz, localTitle);

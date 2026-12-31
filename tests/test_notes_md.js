'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'sf_notes_md.js'), 'utf8');
const sandbox = { window: {}, document: undefined, console };
sandbox.globalThis = sandbox;
vm.runInNewContext(src, sandbox);
const md = sandbox.window.SFNotesMd;

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

const html = md.render('# Title\n\nSee [lab](https://example.com) and ![plot](https://example.com/a.png)\n\n**bold**');
assert(html.includes('<h1>Title</h1>'), 'heading');
assert(html.includes('href="https://example.com"'), 'link');
assert(html.includes('src="https://example.com/a.png"'), 'image');
assert(html.includes('<strong>bold</strong>'), 'bold');

const xss = md.render('<script>alert(1)</script>\n\n[x](javascript:alert(1))\n\n![x](javascript:alert(1))\n\n<img src=x onerror=alert(1)>');
assert(!/<script/i.test(xss), 'raw script stripped');
assert(!/javascript:/i.test(xss), 'javascript urls dropped');
assert(!/<img src=x/i.test(xss), 'raw html img stripped');
assert(xss.includes('&lt;script&gt;'), 'script shown as text');

const plain = md.render('既有筆記：雙重穩健估計適用條件');
assert(plain.includes('既有筆記：雙重穩健估計適用條件'), 'legacy plain notes stay readable');

const wiki = md.render('連到 [[文獻摘錄]]');
assert(wiki.includes('[[文獻摘錄]]'), 'wiki links preserved');

assert(md.safeUrl('javascript:alert(1)', 'link') === '', 'reject js link');
assert(md.safeUrl('https://ok.example/a', 'link') === 'https://ok.example/a', 'allow https');
assert(md.safeUrl('data:image/svg+xml;base64,PHN2Zy8+', 'image') === '', 'reject svg data');

console.log('test_notes_md.js ok');

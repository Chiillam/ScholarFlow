'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');

function assert(cond, msg) {
  if (!cond) throw new Error(msg);
}

function makeStorage(seed) {
  const data = Object.assign({}, seed || {});
  return {
    getItem(key) { return Object.prototype.hasOwnProperty.call(data, key) ? data[key] : null; },
    setItem(key, value) { data[key] = String(value); },
    removeItem(key) { delete data[key]; },
    _data: data
  };
}

function loadFields(storage) {
  const src = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'sf_note_fields.js'), 'utf8');
  const sandbox = { window: { localStorage: storage }, console, module: { exports: {} } };
  sandbox.globalThis = sandbox.window;
  vm.runInNewContext(src, sandbox);
  return sandbox.window.SFNoteFields;
}

const empty = makeStorage();
const fields = loadFields(empty);

assert(fields.noteTypeOf({}) === '研究筆記', 'missing type defaults');
assert(fields.noteTypeOf({ noteType: '組會準備' }) === '組會準備', 'custom type kept');
assert(fields.collectNoteTypes([{ noteType: '組會準備' }]).includes('組會準備'), 'custom type listed');

const created = fields.resolveProjectInput('口試準備專案');
assert(created.ok && created.created && created.topicId, 'new project created');
const state = JSON.parse(empty.getItem('scholarflow_state_v2'));
assert(state.topics.some(topic => topic.id === created.topicId && topic.name === '口試準備專案'), 'project stored');
assert(state.projects[created.topicId] && Array.isArray(state.projects[created.topicId].milestones), 'project roadmap stored');

const again = fields.resolveProjectInput('口試準備專案');
assert(again.ok && !again.created && again.topicId === created.topicId, 'existing name reuses project');

const byId = fields.resolveProjectInput(created.topicId);
assert(byId.ok && byId.topicId === created.topicId, 'project id still resolves');

const unlinked = fields.resolveProjectInput('不綁定特定專案');
assert(unlinked.ok && unlinked.topicId === '', 'unlinked label clears project');

const seeded = makeStorage({
  scholarflow_state_v2: JSON.stringify({
    topics: [{ id: 'top_edu', name: '教育測量', colorVar: '--chart-1', keywords: [], description: '' }],
    projects: { top_edu: { topicId: 'top_edu', milestones: [] } }
  })
});
const seededFields = loadFields(seeded);
const linked = seededFields.resolveProjectInput('教育測量');
assert(linked.ok && linked.topicId === 'top_edu' && !linked.created, 'existing project name links');
const extra = seededFields.resolveProjectInput('新主題');
assert(extra.ok && extra.created, 'creates beside existing projects');
const seededState = JSON.parse(seeded.getItem('scholarflow_state_v2'));
assert(seededState.topics.length === 2, 'kept original project');

console.log('test_note_fields.js passed');

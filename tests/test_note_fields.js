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

function loadFields(storage, mem) {
  const src = fs.readFileSync(path.join(__dirname, '..', 'frontend', 'sf_note_fields.js'), 'utf8');
  const sandbox = { window: { localStorage: storage, __SF_MEM__: mem || null }, console, module: { exports: {} } };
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

const dupStorage = makeStorage({
  scholarflow_state_v2: JSON.stringify({
    topics: [
      { id: 'top_first', name: '共同名稱', colorVar: '--chart-1', keywords: [], description: '' },
      { id: 'top_later', name: '共同名稱', colorVar: '--chart-2', keywords: [], description: '' }
    ],
    projects: {
      top_first: { topicId: 'top_first', milestones: [] },
      top_later: { topicId: 'top_later', milestones: [] }
    }
  })
});
const dupFields = loadFields(dupStorage);
assert(dupFields.projectFieldValue('top_later') === '共同名稱 · top_later', 'duplicate names are labeled with id');
const kept = dupFields.resolveProjectInput('共同名稱', { currentTopicId: 'top_later' });
assert(kept.ok && kept.topicId === 'top_later' && !kept.created, 'unchanged duplicate name keeps the later project');
const labeled = dupFields.resolveProjectInput('共同名稱 · top_later');
assert(labeled.ok && labeled.topicId === 'top_later', 'disambiguated label resolves the later project');
const firstBare = dupFields.resolveProjectInput('共同名稱');
assert(firstBare.ok && firstBare.topicId === 'top_first', 'bare duplicate name without current id uses the first match');

const caseStorage = makeStorage({
  scholarflow_state_v2: JSON.stringify({
    topics: [
      { id: 'top_upper', name: 'Research', colorVar: '--chart-1', keywords: [], description: '' },
      { id: 'top_lower', name: 'research', colorVar: '--chart-2', keywords: [], description: '' }
    ],
    projects: {
      top_upper: { topicId: 'top_upper', milestones: [] },
      top_lower: { topicId: 'top_lower', milestones: [] }
    }
  })
});
const caseFields = loadFields(caseStorage);
const exactOther = caseFields.resolveProjectInput('research', { currentTopicId: 'top_upper' });
assert(exactOther.ok && exactOther.topicId === 'top_lower' && !exactOther.created, 'exact name of another project wins over a case-only match');
const keepExact = caseFields.resolveProjectInput('Research', { currentTopicId: 'top_upper' });
assert(keepExact.ok && keepExact.topicId === 'top_upper', 'unchanged exact name keeps the current project');
const caseOnly = caseFields.resolveProjectInput('RESEARCH', { currentTopicId: 'top_upper' });
assert(caseOnly.ok && caseOnly.topicId === 'top_upper' && !caseOnly.created, 'case-only text still keeps current when no exact name matches');

const implicitStorage = makeStorage({
  scholarflow_state_v2: JSON.stringify({
    topics: [{ id: 'top_edu', name: '教育測量', colorVar: '--chart-1', keywords: [], description: '' }],
    projects: { top_edu: { topicId: 'top_edu', milestones: [] } }
  })
});
const implicitFields = loadFields(implicitStorage);
const skipped = implicitFields.resolveProjectInput('還沒打完的新專案', { currentTopicId: 'top_edu', createMissing: false });
assert(skipped.ok && skipped.unresolved && skipped.topicId === 'top_edu' && !skipped.created, 'implicit save does not create an unfinished project');
const implicitState = JSON.parse(implicitStorage.getItem('scholarflow_state_v2'));
assert(implicitState.topics.length === 1, 'implicit save left projects unchanged');

const memOnly = { scholarflow_state_v2: JSON.stringify({
  topics: [{ id: 'top_mem', name: '記憶體專案', colorVar: '--chart-1', keywords: [], description: '' }],
  projects: { top_mem: { topicId: 'top_mem', milestones: [] } }
}) };
const blocked = {
  getItem() { throw new Error('blocked'); },
  setItem() { throw new Error('blocked'); }
};
const memFields = loadFields(blocked, memOnly);
assert(memFields.loadTopics().some(topic => topic.id === 'top_mem'), 'hub memory is used when localStorage is empty');
const memCreated = memFields.resolveProjectInput('記憶體新專案');
assert(memCreated.ok && memCreated.created, 'project can be created into hub memory');
assert(JSON.parse(memOnly.scholarflow_state_v2).topics.some(topic => topic.id === memCreated.topicId), 'created project written to hub memory');

const scoped = makeStorage({
  scholarflow_state_v2: JSON.stringify({
    topics: [{ id: 'top_scoped', name: '範圍內專案', colorVar: '--chart-1', keywords: [], description: '' }],
    projects: { top_scoped: { topicId: 'top_scoped', milestones: [] } }
  })
});
const staleWindow = makeStorage({
  scholarflow_state_v2: JSON.stringify({ topics: [], projects: {} })
});
const scopedFields = loadFields(staleWindow);
const scopedLinked = scopedFields.resolveProjectInput('範圍內專案', { storage: scoped });
assert(scopedLinked.ok && scopedLinked.topicId === 'top_scoped', 'caller storage is used instead of window localStorage');
assert(JSON.parse(staleWindow.getItem('scholarflow_state_v2')).topics.length === 0, 'window localStorage stayed unchanged');

console.log('test_note_fields.js passed');

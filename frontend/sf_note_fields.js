/**
 * Shared note type / linked-project fields for 研究筆記台, 專案筆記管理, and unified notes.
 * Note type is free text with existing suggestions. Linked project accepts an
 * existing project or a new name; unknown names create a project on save.
 */
(function (root) {
  'use strict';

  const STATE_KEY = 'scholarflow_state_v2';
  const NOTES_KEY = 'scholarflow_unified_items_v1';
  const DEFAULT_NOTE_TYPES = ['研究筆記', '會議紀錄', '文獻摘錄', '方法備忘', '靈感'];
  const UNLINKED_LABELS = ['不綁定特定專案', '（不限定專案）', '不限定專案', 'No linked project'];
  const CHART_VARS = ['--chart-1', '--chart-2', '--chart-3', '--chart-4', '--chart-5', '--chart-6'];
  const FALLBACK_TOPICS = [
    { id: 'top_slr', name: '系統性文獻回顧自動化', colorVar: '--chart-1', keywords: ['systematic review', 'screening', 'extraction', 'synthesis', '文獻回顧'], description: '探討自動化篩選、結構化提取與證據整合（範例主題）' },
    { id: 'top_kg', name: '學術知識圖譜與關聯分析', colorVar: '--chart-2', keywords: ['knowledge graph', 'citation network', 'graph', '知識圖譜'], description: '研究文獻主題歸屬與跨域橋樑發現（範例主題）' },
    { id: 'top_write', name: 'AI 輔助學術寫作與潤飾', colorVar: '--chart-3', keywords: ['academic writing', 'grammar', 'revision', '學術寫作', '語法'], description: '段落層級寫作、語法解釋與去 AI 味（範例主題）' }
  ];

  const defaultStore = {
    getItem(key) {
      try {
        const value = root.localStorage.getItem(key);
        if (value !== null) return value;
      } catch (_) {}
      const mem = root.__SF_MEM__;
      if (mem && Object.prototype.hasOwnProperty.call(mem, key) && mem[key] != null) return mem[key];
      return null;
    },
    setItem(key, value) {
      const str = String(value);
      try {
        root.localStorage.setItem(key, str);
      } catch (err) {
        let readable = true;
        try { root.localStorage.getItem(key); } catch (_) { readable = false; }
        if (readable) throw err;
      }
      if (root.__SF_MEM__) root.__SF_MEM__[key] = str;
      if (root.SFBackend && typeof root.SFBackend.syncKey === 'function') {
        root.SFBackend.syncKey(key, str);
      }
    }
  };

  function resolveStore(store) {
    if (store && typeof store.getItem === 'function' && typeof store.setItem === 'function') return store;
    return defaultStore;
  }

  function esc(s) {
    return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function uid(prefix) {
    return prefix + '_' + Math.random().toString(36).slice(2, 9);
  }

  function readJson(key, fallback, store) {
    try {
      const raw = resolveStore(store).getItem(key);
      if (!raw) return fallback;
      const parsed = JSON.parse(raw);
      return parsed == null ? fallback : parsed;
    } catch (_) {
      return fallback;
    }
  }

  function writeJson(key, value, store) {
    try {
      resolveStore(store).setItem(key, JSON.stringify(value));
      return true;
    } catch (_) {
      return false;
    }
  }

  function noteTypeOf(item) {
    const value = String((item && item.noteType) || '').trim();
    return value || '研究筆記';
  }

  function collectNoteTypes(notes) {
    const seen = new Set();
    const out = [];
    DEFAULT_NOTE_TYPES.forEach((type) => {
      seen.add(type);
      out.push(type);
    });
    (Array.isArray(notes) ? notes : []).forEach((note) => {
      const type = noteTypeOf(note);
      if (!type || seen.has(type)) return;
      seen.add(type);
      out.push(type);
    });
    return out;
  }

  function sampleWorkspace(topics) {
    const now = Date.now();
    return {
      isSample: true,
      citeStyle: 'apa',
      aiConfig: { mode: 'local', endpoint: 'http://localhost:11434/v1/chat/completions', model: 'llama3.1', apiKey: '' },
      topics: topics,
      papers: [
        { id: 'p_1', citeKey: 'example_lin2024', title: '範例｜Automated Evidence Extraction in Doctoral Systematic Reviews', authors: ['Lin, Wei-Ting', 'Chen, Mei-Hua'], year: 2024, venue: 'Journal of Scholarly Workflows', doi: '', status: 'cited', topicIds: ['top_slr', 'top_kg'], tags: ['範例'], abstract: '', extract: { researchQuestion: '', methodology: '', keyFindings: '', limitations: '', researchGap: '', keyQuote: '' }, addedAt: now },
        { id: 'p_2', citeKey: 'example_wang2025', title: '範例｜Paragraph-Level Academic Writing Feedback and Humanization', authors: ['Wang, Yi-Hsuan'], year: 2025, venue: 'Academic Writing Systems', doi: '', status: 'read', topicIds: ['top_write'], tags: ['範例'], abstract: '', extract: { researchQuestion: '', methodology: '', keyFindings: '', limitations: '', researchGap: '', keyQuote: '' }, addedAt: now }
      ],
      docs: [{
        id: 'doc_s1', title: '博士論文段落草稿庫', updatedAt: now,
        paragraphs: [
          { id: 'para_1', label: 'P1｜研究背景與問題意識', role: '研究背景', topicId: 'top_slr', secondaryTopicIds: ['top_kg'], tags: ['範例', '引言'], status: '撰寫中', text: 'Doctoral researchers face substantial overhead when synthesizing literature across overlapping research themes [@example_lin2024].' },
          { id: 'para_2', label: 'P2｜AI 段落潤飾機制', role: '文獻回顧', topicId: 'top_write', secondaryTopicIds: [], tags: ['範例', '待潤飾'], status: '已定稿', text: 'Paragraph-level feedback tools help doctoral writers tighten academic tone while preserving authorial voice [@example_wang2025].' }
        ]
      }],
      activeDocId: 'doc_s1',
      activeParaId: 'para_1',
      projects: {},
      rebuttals: []
    };
  }

  function defaultMilestonesForTopic(topic) {
    return [
      { id: uid('ms'), phase: 'scoping', title: '建立布林檢索式並完成初篩', dueDate: '2027-01-15', status: 'todo', note: '涵蓋 Google Scholar、OpenAlex 與領域頂會' },
      { id: 'ms_' + topic.id + '_2', phase: 'reading', title: '完成核心文獻 PDF 精讀與要點矩陣', dueDate: '2027-02-05', status: 'todo', note: '標註跨主題共用橋樑文獻' },
      { id: 'ms_' + topic.id + '_3', phase: 'experiment', title: '完成研究架構設計與實證評估', dueDate: '2027-03-01', status: 'todo', note: '確認樣本量與基線對照組' },
      { id: 'ms_' + topic.id + '_4', phase: 'writing', title: '完成文獻回顧與方法論初稿並去 AI 味', dueDate: '2027-03-25', status: 'todo', note: '於 AI 寫作台完成 5 維度評分檢查' },
      { id: 'ms_' + topic.id + '_5', phase: 'submission', title: '定稿投稿並準備審稿回覆表', dueDate: '2027-04-20', status: 'todo', note: '對照目標期刊格式規範' }
    ];
  }

  function ensureProjectRecord(state, topic) {
    if (!state.projects || typeof state.projects !== 'object') state.projects = {};
    if (state.projects[topic.id] && typeof state.projects[topic.id] === 'object') return;
    state.projects[topic.id] = {
      topicId: topic.id,
      phase: 'scoping',
      priority: 'high',
      targetVenue: '',
      deadline: '',
      goalWords: 3000,
      notes: topic.description || '',
      milestones: defaultMilestonesForTopic(topic),
      methodFlow: { title: topic.name + ' 路線圖', labelKey: 'fig:method_route', caption: '', width: 840, height: 380, showStatusBadge: true, nodes: [], edges: [] }
    };
  }

  function loadStateObject(store) {
    const raw = readJson(STATE_KEY, null, store);
    if (raw && typeof raw === 'object') {
      if (!Array.isArray(raw.topics)) raw.topics = [];
      return raw;
    }
    return null;
  }

  function loadTopics(store) {
    const state = loadStateObject(store);
    if (state) return state.topics.filter((topic) => topic && topic.id);
    return FALLBACK_TOPICS.slice();
  }

  function namesEqual(a, b) {
    return String(a || '').trim() === String(b || '').trim();
  }

  function topicById(topics, id) {
    const text = String(id || '').trim();
    if (!text) return null;
    return (Array.isArray(topics) ? topics : []).find((topic) => topic && topic.id === text) || null;
  }

  function nameMatches(topics, raw) {
    const text = String(raw || '').trim();
    if (!text) return [];
    const list = Array.isArray(topics) ? topics : [];
    const exact = list.filter((topic) => topic && namesEqual(topic.name, text));
    if (exact.length) return exact;
    const lower = text.toLowerCase();
    return list.filter((topic) => topic && String(topic.name || '').trim().toLowerCase() === lower);
  }

  function findTopic(topics, raw) {
    const text = String(raw || '').trim();
    if (!text) return null;
    return topicById(topics, text) || nameMatches(topics, text)[0] || null;
  }

  function isUnlinked(raw) {
    const text = String(raw || '').trim();
    if (!text) return true;
    return UNLINKED_LABELS.some((label) => namesEqual(label, text) || label.toLowerCase() === text.toLowerCase());
  }

  function projectFieldLabels(topics) {
    const list = (Array.isArray(topics) ? topics : []).filter((topic) => topic && topic.id);
    const counts = {};
    list.forEach((topic) => {
      const name = String(topic.name || '').trim();
      if (!name) return;
      counts[name] = (counts[name] || 0) + 1;
    });
    return list.map((topic) => {
      const name = String(topic.name || topic.id);
      const trimmed = String(topic.name || '').trim();
      const label = trimmed && counts[trimmed] > 1 ? (name + ' · ' + topic.id) : name;
      return { id: topic.id, name: name, label: label };
    });
  }

  function projectFieldValue(topicId, store) {
    if (!topicId) return '';
    const topics = loadTopics(store);
    const topic = topicById(topics, topicId);
    if (!topic) return String(topicId);
    const entry = projectFieldLabels(topics).find((item) => item.id === topic.id);
    return entry ? entry.label : String(topic.name || topic.id);
  }

  function topicName(topicId, store) {
    if (!topicId) return '';
    const topic = topicById(loadTopics(store), topicId);
    return topic ? String(topic.name || topic.id) : String(topicId);
  }

  function textMatchesTopic(text, topic, topics) {
    if (!topic) return false;
    if (String(text || '').trim() === topic.id) return true;
    const entry = projectFieldLabels(topics).find((item) => item.id === topic.id);
    if (entry && namesEqual(entry.label, text)) return true;
    if (namesEqual(topic.name, text)) return true;
    return String(topic.name || '').trim().toLowerCase() === String(text || '').trim().toLowerCase();
  }

  function persistState(state, store) {
    return writeJson(STATE_KEY, state, store);
  }

  function rememberTopic(topic, store) {
    if (!topic || !topic.id) return { ok: true };
    let state = loadStateObject(store);
    if (!state) {
      const topics = FALLBACK_TOPICS.some((item) => item.id === topic.id)
        ? FALLBACK_TOPICS.slice()
        : FALLBACK_TOPICS.concat([topic]);
      state = sampleWorkspace(topics);
      const savedTopic = topicById(state.topics, topic.id) || topic;
      ensureProjectRecord(state, savedTopic);
      return persistState(state, store) ? { ok: true } : { ok: false, error: '儲存空間不足，研究專案沒有寫入。' };
    }
    if (!Array.isArray(state.topics)) state.topics = [];
    let existing = topicById(state.topics, topic.id);
    if (!existing) {
      state.topics.push(topic);
      existing = topic;
    }
    ensureProjectRecord(state, existing);
    return persistState(state, store) ? { ok: true } : { ok: false, error: '儲存空間不足，研究專案沒有寫入。' };
  }

  function createTopic(name, store) {
    const topics = loadTopics(store);
    const topic = {
      id: uid('top'),
      name: String(name || '').trim(),
      colorVar: CHART_VARS[topics.length % CHART_VARS.length],
      keywords: [String(name || '').trim()].filter(Boolean),
      description: ''
    };
    const saved = rememberTopic(topic, store);
    if (!saved.ok) return saved;
    return { ok: true, topic: topic, created: true };
  }

  function resolveProjectInput(raw, options) {
    const opts = options && typeof options === 'object' ? options : {};
    const store = opts.storage;
    const currentTopicId = String(opts.currentTopicId || '').trim();
    const createMissing = opts.createMissing !== false;
    if (isUnlinked(raw)) return { ok: true, topicId: '', created: false, name: '', unresolved: false };
    const text = String(raw || '').trim();
    const topics = loadTopics(store);
    const current = topicById(topics, currentTopicId);
    if (current && textMatchesTopic(text, current, topics)) {
      const saved = rememberTopic(current, store);
      if (!saved.ok) return { ok: false, topicId: '', created: false, name: current.name, unresolved: false, error: saved.error };
      return { ok: true, topicId: current.id, created: false, name: current.name, unresolved: false };
    }
    const byId = topicById(topics, text);
    if (byId) {
      const saved = rememberTopic(byId, store);
      if (!saved.ok) return { ok: false, topicId: '', created: false, name: byId.name, unresolved: false, error: saved.error };
      return { ok: true, topicId: byId.id, created: false, name: byId.name, unresolved: false };
    }
    const labeled = projectFieldLabels(topics).find((item) => namesEqual(item.label, text));
    if (labeled) {
      const topic = topicById(topics, labeled.id);
      if (topic) {
        const saved = rememberTopic(topic, store);
        if (!saved.ok) return { ok: false, topicId: '', created: false, name: topic.name, unresolved: false, error: saved.error };
        return { ok: true, topicId: topic.id, created: false, name: topic.name, unresolved: false };
      }
    }
    const matches = nameMatches(topics, text);
    if (matches.length) {
      const chosen = (current && matches.some((topic) => topic.id === current.id)) ? current : matches[0];
      const saved = rememberTopic(chosen, store);
      if (!saved.ok) return { ok: false, topicId: '', created: false, name: chosen.name, unresolved: false, error: saved.error };
      return { ok: true, topicId: chosen.id, created: false, name: chosen.name, unresolved: false };
    }
    if (!createMissing) {
      return { ok: true, topicId: currentTopicId, created: false, name: current ? String(current.name || '') : '', unresolved: true };
    }
    const created = createTopic(text, store);
    if (!created.ok) return { ok: false, topicId: '', created: false, name: text, unresolved: false, error: created.error };
    return { ok: true, topicId: created.topic.id, created: true, name: created.topic.name, unresolved: false };
  }

  function fillDatalist(listEl, values, userValues) {
    if (!listEl) return;
    const user = new Set(userValues || []);
    listEl.innerHTML = (values || []).map((value) => {
      const mark = user.has(value) ? ' data-sf-user' : '';
      return `<option value="${esc(value)}"${mark}></option>`;
    }).join('');
  }

  function fillTypeField(input, listEl, notes, current) {
    const types = collectNoteTypes(notes);
    fillDatalist(listEl, types, types.filter((type) => DEFAULT_NOTE_TYPES.indexOf(type) < 0));
    if (input && current != null) input.value = current;
  }

  function fillProjectField(input, listEl, currentTopicId, keepTyped, store) {
    const topics = loadTopics(store);
    const labels = projectFieldLabels(topics).map((item) => item.label);
    fillDatalist(listEl, labels, labels);
    if (!input) return;
    if (keepTyped) return;
    input.value = currentTopicId ? projectFieldValue(currentTopicId, store) : '';
    if (input.dataset) input.dataset.topicId = currentTopicId || '';
  }

  function fillTypeFilter(select, notes, current) {
    if (!select) return;
    const types = collectNoteTypes(notes);
    select.innerHTML = `<option value="">全部類型</option>` + types.map((type) => {
      const mark = DEFAULT_NOTE_TYPES.indexOf(type) < 0 ? ' data-sf-user' : '';
      return `<option value="${esc(type)}"${mark}>${esc(type)}</option>`;
    }).join('');
    select.value = current || '';
    if (current && select.value !== current) {
      select.insertAdjacentHTML('beforeend', `<option value="${esc(current)}" data-sf-user>${esc(current)}</option>`);
      select.value = current;
    }
  }

  function loadNotes(store) {
    const raw = readJson(NOTES_KEY, [], store);
    return Array.isArray(raw) ? raw.filter((item) => item && item.itemType === 'note' && item.status !== 'archived') : [];
  }

  const api = {
    STATE_KEY: STATE_KEY,
    NOTES_KEY: NOTES_KEY,
    DEFAULT_NOTE_TYPES: DEFAULT_NOTE_TYPES,
    FALLBACK_TOPICS: FALLBACK_TOPICS,
    noteTypeOf: noteTypeOf,
    collectNoteTypes: collectNoteTypes,
    loadTopics: loadTopics,
    findTopic: findTopic,
    topicName: topicName,
    projectFieldValue: projectFieldValue,
    projectFieldLabels: projectFieldLabels,
    isUnlinked: isUnlinked,
    resolveProjectInput: resolveProjectInput,
    fillTypeField: fillTypeField,
    fillProjectField: fillProjectField,
    fillTypeFilter: fillTypeFilter,
    loadNotes: loadNotes,
    esc: esc
  };

  root.SFNoteFields = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})(typeof window !== 'undefined' ? window : globalThis);

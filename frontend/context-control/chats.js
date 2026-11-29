'use strict';

window.ContextChats = (() => {
  const api = window.ContextServices;
  const prefix = 'context-control.chats.v1:';
  const storageKey = key => prefix + encodeURIComponent(key);
  const validRole = value => value === 'user' || value === 'assistant';

  const empty = () => ({ threads: [], active: [], automatic: false });
  const titleFor = text => text.trim().replace(/\s+/g, ' ').slice(0, 85);

  function create(store, scope, name) {
    const thread = { id: api.id(), scope, name, title: '', updated: api.now(), messages: [] };
    store.threads.unshift(thread);
    setActive(store, thread);
    return thread;
  }

  function setActive(store, thread) {
    store.active = store.active.filter(entry => entry.scope !== thread.scope);
    store.active.push({ scope: thread.scope, id: thread.id });
  }

  function active(store, scope) {
    const id = store.active.find(entry => entry.scope === scope)?.id;
    return store.threads.find(thread => thread.id === id && thread.scope === scope);
  }

  function append(thread, message) {
    const item = { id: message.id ?? api.id(), ...message };
    thread.messages.push(item);
    if (message.role === 'user' && !thread.title) thread.title = titleFor(message.text);
    thread.updated = api.now();
    return item;
  }

  function load(key, legacy = []) {
    try {
      const input = JSON.parse(localStorage.getItem(storageKey(key)));
      if (input && Array.isArray(input.threads) && Array.isArray(input.active) && input.threads.every(thread =>
        typeof thread.id === 'string' && typeof thread.scope === 'string' && typeof thread.updated === 'string'
        && Array.isArray(thread.messages) && thread.messages.every(message => validRole(message.role) && typeof message.text === 'string'))) {
        for (const thread of input.threads) {
          const legacySources = new Set();
          for (const message of thread.messages) {
            if (Array.isArray(message.attachments)) {
              for (const file of message.attachments) if (typeof file?.id === 'string') legacySources.add(file.id);
            }
            if (message.role === 'assistant' && !Array.isArray(message.fileSources) && legacySources.size) {
              message.fileSources = [...legacySources];
            }
          }
        }
        return input;
      }
    } catch { /* Local storage may be unavailable. */ }
    const store = empty();
    for (const scope of new Set(legacy.map(message => message.scope || ''))) {
      const thread = create(store, scope, '');
      for (const message of api.chatHistory(legacy, scope)) {
        if (validRole(message.role) && typeof message.text === 'string') append(thread, message);
      }
    }
    return store;
  }

  function save(key, store) {
    localStorage.setItem(storageKey(key), JSON.stringify({ ...store, threads: store.threads.filter(thread => thread.messages.length) }));
  }

  const levelRank = level => api.levels.indexOf(level);
  const ownSources = message => !(Array.isArray(message.fileSources) && message.fileSources.length)
    && !(Array.isArray(message.attachments) && message.attachments.length);

  // Highest sensitivity of the context files a thread's capturable messages drew on (-1 when none),
  // or null when a source cannot be attributed to a known file and level.
  function sourceLevel(thread, documents) {
    const byId = new Map(documents.map(doc => [doc.id, doc]));
    let rank = thread.scope && byId.has(thread.scope) ? levelRank(byId.get(thread.scope).level) : -1;
    for (const message of (Array.isArray(thread.messages) ? thread.messages : []).filter(ownSources)) {
      for (const source of Array.isArray(message.sources) ? message.sources : []) {
        if (source?.original) continue;
        const doc = byId.get(source?.id);
        const known = Math.max(doc ? levelRank(doc.level) : -1, levelRank(source?.level));
        if (known < 0) return null;
        rank = Math.max(rank, known);
      }
    }
    return rank;
  }

  // Destinations a thread may be saved to: never a file less sensitive than the context it used, and
  // only the most sensitive files when that context cannot be attributed.
  function allowedTargets(thread, documents) {
    const scoped = thread.scope ? documents.filter(doc => doc.id === thread.scope) : documents;
    const rank = sourceLevel(thread, documents);
    const floor = rank === null ? api.levels.length - 1 : rank;
    return floor < 0 ? scoped : scoped.filter(doc => levelRank(doc.level) >= floor);
  }

  // Automatic capture runs without review, so full-context threads need fully attributed sources.
  function canCaptureAutomatically(thread, documents) {
    return Boolean(thread.scope) || sourceLevel(thread, documents) !== null;
  }

  async function summarize(endpoint, thread, documents, target = '') {
    const candidates = allowedTargets(thread, documents).filter(doc => !target || doc.id === target);
    if (!candidates.length) throw new Error('No suitable destination file is available for this chat.');
    const result = await api.runtimeRequest(endpoint, '/capture-chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        messages: thread.messages.map(({ role, text }) => ({ role, text })),
        documents: candidates.map(({ id, name, title, description }) => ({ id, name, title, description }))
      })
    });
    const allowed = new Set(candidates.map(doc => doc.id));
    const seen = new Set();
    if (!Array.isArray(result?.suggestions)) throw new Error('The local service returned no valid suggestions.');
    return result.suggestions.map(item => {
      if (!item || !allowed.has(item.docId) || seen.has(item.docId) || typeof item.markdown !== 'string' || !item.markdown.trim()) {
        throw new Error('A summary has an invalid destination or is empty.');
      }
      seen.add(item.docId);
      return { docId: item.docId, markdown: item.markdown.trim() };
    });
  }

  function additions(thread, documents, summaries) {
    if (!/^[\w-]{1,120}$/.test(thread.id)) throw new Error('The chat ID is invalid.');
    const map = new Map(allowedTargets(thread, documents).map(doc => [doc.id, doc]));
    const marker = `<!-- context-control:chat:${thread.id} -->`;
    const seen = new Set();
    return summaries.flatMap(({ docId, markdown }) => {
      const doc = map.get(docId);
      if (!doc || seen.has(docId) || typeof doc.content !== 'string' || typeof markdown !== 'string' || !markdown.trim()) {
        throw new Error('Check the destination and content of the context note.');
      }
      seen.add(docId);
      if (doc.content.includes(marker)) return [];
      return [{
        id: doc.id, version: doc.version || doc.updated,
        content: `${doc.content.trimEnd()}\n\n${marker}\n${markdown.trim()}\n`
      }];
    });
  }

  return { active, create, setActive, append, load, save, allowedTargets, canCaptureAutomatically, sourceLevel, summarize, additions };
})();

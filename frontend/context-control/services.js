'use strict';

window.ContextServices = (() => {
  const levels = ['low', 'medium', 'high'];
  const storageKey = 'context-control.demo.v1';
  const previousStorageKey = 'context-layer.workspace.v1';
  const seed = window.ContextSeed;
  const id = () => crypto.randomUUID?.() ?? `${Date.now()}-${Math.random().toString(36).slice(2)}`;
  const now = () => new Date().toISOString();
  const normalize = (text) => text.toLocaleLowerCase('en').normalize('NFD').replace(/\p{Diacritic}/gu, '').replace(/ß/g, 'ss');
  const commonWords = new Set('what which how this from with about current am are our the does could would please show list summarise summarize ask want know who have can into only also much then where auch eine einen einem über fuer aber kann kannst ihre ihren unseren unsere steht steht sind wird bitte fasse etwas alle beim welche welcher welches zusammen fasse welche informationen haben'.split(' '));
  const sensitivity = (docs) => levels[Math.max(0, ...docs.map(doc => levels.indexOf(doc.level)))];
  const wholeContext = (docs, name = 'Studio Nord') => [`# Full context · ${name}`, ...docs.map(doc => `<!-- ${doc.name} -->\n${doc.content.trim()}`)].join('\n\n---\n\n') + '\n';

  const fenceMarker = (line) => /^ {0,3}(`{3,}|~{3,})/.exec(line)?.[1];
  const closeFence = (line, marker) => {
    const closing = fenceMarker(line);
    return closing?.[0] === marker[0] && closing.length >= marker.length && line.trim() === closing;
  };

  function sections(doc) {
    const parts = [];
    let fence = '';
    let heading = doc.title;
    let lines = [];
    const flush = () => {
      const text = lines.join('\n').replace(/^\n+|\n+$/g, '');
      if (text.trim()) parts.push({ docId: doc.id, index: parts.length, name: doc.name, level: doc.level, heading, text });
      lines = [];
    };
    for (const line of doc.content.replace(/\r\n?/g, '\n').split('\n')) {
      if (fence) {
        lines.push(line);
        if (closeFence(line, fence)) fence = '';
        continue;
      }
      const marker = fenceMarker(line);
      const title = !marker && /^ {0,3}#{1,6}[ \t]+(.+)$/.exec(line);
      if (title) {
        flush();
        heading = title[1].trim();
      } else {
        if (marker) fence = marker;
        lines.push(line);
      }
    }
    flush();
    return parts;
  }

  function selectSections(prompt, docs, getSections = sections) {
    const query = normalize(prompt);
    const terms = [...new Set(query.match(/[a-z0-9]{3,}/g) || [])].filter(word => !commonWords.has(word));
    const namedDocs = docs.filter((doc) => {
      const names = [doc.name.replace(/\.md$/i, ''), doc.title, ...doc.terms];
      return names.some(name => new RegExp(`(^|[^a-z0-9])${normalize(name).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`).test(query));
    });
    let ranked = (namedDocs.length ? namedDocs : docs).flatMap(doc => getSections(doc).map(section => {
      const heading = normalize(section.heading);
      const body = normalize(section.text);
      const score = terms.reduce((total, term) => total + (heading.includes(term) ? 6 : 0) + (body.includes(term) ? 1 : 0), 0);
      return { section, score };
    }));
    ranked.sort((left, right) => right.score - left.score);
    if (ranked[0]?.score) {
      return ranked.filter(item => item.score >= Math.max(1, ranked[0].score / 2)).slice(0, 3).map(item => item.section);
    }
    return namedDocs.flatMap(doc => getSections(doc).slice(0, 1)).slice(0, 3);
  }

  function simulate(state, { prompt, agentId, date = now(), actor }) {
    const agent = state.agents.find(item => item.id === agentId);
    const relevant = selectSections(prompt, state.docs);
    const trusted = Boolean(agent?.enabled);
    const shared = trusted ? relevant.filter(section => levels.indexOf(section.level) <= levels.indexOf(state.threshold)) : [];
    const pending = trusted ? relevant.filter(section => !shared.includes(section)) : [];
    const candidates = state.docs.flatMap(sections);
    const key = (section) => `${section.docId}:${section.index}`;
    const sharedKeys = new Set(shared.map(key));
    const pendingKeys = new Set(pending.map(key));
    const withheld = candidates.filter(section => !sharedKeys.has(key(section)));
    const withheldFiles = [...new Set(withheld.map(section => section.name))].map(name => ({
      name,
      total: withheld.filter(section => section.name === name).length,
      needsApproval: withheld.filter(section => section.name === name && pendingKeys.has(key(section))).length
    }));
    const status = pending.length ? 'pending' : shared.length ? 'allowed' : 'blocked';
    return {
      id: id(), date, agentId, agent: agent?.name ?? 'Unknown agent',
      actor: actor ?? agent?.actor ?? '—',
      prompt, status, shared, pending, withheldCount: withheld.length, withheldFiles,
      reason: !trusted ? 'This MCP client is not active.' : !relevant.length ? 'No relevant section was found for this task.' : '',
      threshold: state.threshold
    };
  }

  function initialState() {
    const state = seed.make();
    const example = (prompt, agentId, hours, actor) => simulate(state, { prompt, agentId, date: seed.hoursAgo(hours), actor });
    state.audit = [
      example('What are our current business goals?', 'chatgpt', 0.09, 'Lena Fischer'),
      example('Summarise funding for the investor meeting.', 'claude', 0.37, 'Mara Engel'),
      example('What is our brand voice?', 'chatgpt', 0.75, 'Noah Weber'),
      example('Show internal metrics from the investor context.', 'unknown', 1.2),
      example('What are the team responsibilities?', 'claude', 2.3, 'Mara Engel'),
      example('What core features are planned for the product?', 'chatgpt', 4.2, 'Lena Fischer'),
      example('What approval rules apply to our operations?', 'claude', 26.3, 'Mara Engel'),
      example('What is our business model?', 'chatgpt', 54, 'Lena Fischer'),
      example('Which internal metrics are relevant to investors?', 'claude', 78, 'Mara Engel'),
      example('What are our brand values?', 'chatgpt', 101, 'Noah Weber'),
      example('How is team onboarding organised?', 'claude', 128, 'Mara Engel')
    ];
    return state;
  }

  function load() {
    try {
      const stored = localStorage.getItem(storageKey) || localStorage.getItem(previousStorageKey);
      return stored ? seed.localise(JSON.parse(stored)) : initialState();
    } catch {
      return initialState();
    }
  }

  function save(state) {
    localStorage.setItem(storageKey, JSON.stringify(state));
  }

  function runtimeUrl(input) {
    const url = new URL(input);
    const pageOrigin = typeof globalThis.location?.origin === 'string' && globalThis.location.origin !== 'null'
      ? globalThis.location.origin
      : '';
    const isLocalHost = ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
    const isSameOrigin = Boolean(pageOrigin) && url.origin === pageOrigin;
    if (!['http:', 'https:'].includes(url.protocol) || (!isLocalHost && !isSameOrigin) || url.username || url.password || url.search || url.hash) {
      throw new Error('Use an HTTP(S) address on localhost, 127.0.0.1 or [::1].');
    }
    return url.href.replace(/\/+$/, '');
  }

  async function runtimeRequest(base, path, options = {}) {
    const response = await fetch(runtimeUrl(base) + path, {
      ...options, credentials: 'omit', redirect: 'error', cache: 'no-store', signal: options.signal ? AbortSignal.any([options.signal, AbortSignal.timeout(45000)]) : AbortSignal.timeout(45000)
    });
    if (!response.ok) {
      let detail = '';
      try {
        const err = await response.json();
        if (typeof err?.detail === 'string' && err.detail.trim()) detail = err.detail.trim();
      } catch { /* Non-JSON error response. */ }
      throw new Error(detail || `The local service returned HTTP ${response.status}.`);
    }
    return response.json();
  }

  const chatHistory = (messages, scope) => messages.filter(message => (message.scope || '') === scope);

  async function chat(base, messages, context, options = {}) {
    const current = messages.findLast(message => message.role === 'user');
    if (!base) {
      const text = !context.length
        ? 'I found no relevant passage. Try a topic from the library or select a context file.'
        : context.map(section => `### ${section.heading}\n\n${section.text}`).join('\n\n');
      return options?.detailed ? { text, provider: 'offline', model: '', webSearchUsed: false, webSources: [] } : text;
    }
    const payload = {
      messages: messages.map(({ role, text }) => ({ role, text })),
      prompt: current.text,
      context
    };
    if (options && options.provider === 'gemini') {
      payload.provider = 'gemini';
      if (options.model) payload.model = options.model;
    }
    if (options && options.webSearch === true) {
      payload.webSearch = true;
    }
    const result = await runtimeRequest(base, '/chat', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload)
    });
    if (typeof result.text !== 'string' || !result.text.trim()) throw new Error('The local service returned no reply.');
    if (options?.detailed) {
      return {
        text: result.text,
        provider: typeof result.provider === 'string' ? result.provider : '',
        model: typeof result.model === 'string' ? result.model : '',
        webSearchUsed: Boolean(result.webSearchUsed),
        webSources: Array.isArray(result.webSources) ? result.webSources : []
      };
    }
    return result.text;
  }

  async function organize(base, doc, instruction) {
    if (!base) {
      const output = [];
      let fence = '';
      let previous = null;
      for (const raw of doc.content.replace(/\r\n/g, '\n').split('\n')) {
        const delimiter = fenceMarker(raw);
        if (fence || delimiter) {
          output.push(raw);
          if (!fence) fence = delimiter;
          else if (closeFence(raw, fence)) fence = '';
          previous = null;
          continue;
        }
        const line = raw.trim() ? raw : '';
        if (line !== previous || /^(\s{4}|\t|\s*[-*+]\s|\s*\d+\.)/.test(line)) output.push(line);
        previous = line;
      }
      return output.join('\n').trimEnd() + '\n';
    }
    const result = await runtimeRequest(base, '/organize', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ document: { title: doc.title, name: doc.name, markdown: doc.content }, instruction })
    });
    if (typeof result.markdown !== 'string' || !result.markdown.trim()) throw new Error('The local service returned no Markdown proposal.');
    return result.markdown;
  }

  function collectionChanges(documents, drafts) {
    return documents.flatMap(doc => {
      const content = drafts.get(doc.id);
      if (content === undefined || content === doc.content) return [];
      if (!content.trim()) throw new Error(`Add some content to ${doc.name}.`);
      return [{ id: doc.id, version: doc.version || doc.updated, content }];
    });
  }

  async function organizeCollection(base, documents, instruction, signal) {
    if (!base) {
      const proposals = await Promise.all(documents.map(async doc => [doc.id, await organize('', doc, instruction)]));
      return new Map(proposals.filter(([id, content], index) => content.trim() !== documents[index].content.trim()));
    }
    const result = await runtimeRequest(base, '/organize-context', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
      body: JSON.stringify({
        documents: documents.map(({ id, title, name, content }) => ({ id, title, name, markdown: content })),
        instruction
      })
    });
    const originals = new Map(documents.map(doc => [doc.id, doc.content]));
    const proposals = new Map();
    const seen = new Set();
    if (!Array.isArray(result.documents)) throw new Error('The local service returned no file proposals.');
    for (const candidate of result.documents) {
      if (!candidate || !originals.has(candidate.id) || seen.has(candidate.id) || typeof candidate.markdown !== 'string' || !candidate.markdown.trim()) {
        throw new Error('The local service returned an invalid file proposal.');
      }
      seen.add(candidate.id);
      if (candidate.markdown !== originals.get(candidate.id)) proposals.set(candidate.id, candidate.markdown);
    }
    return proposals;
  }

  async function transcribe(base, blob) {
    const form = new FormData();
    const extension = blob.type.includes('mp4') ? 'm4a' : blob.type.includes('ogg') ? 'ogg' : 'webm';
    form.append('audio', blob, `aufnahme.${extension}`);
    form.append('language', 'en');
    const result = await runtimeRequest(base, '/transcribe', { method: 'POST', body: form });
    if (typeof result.text !== 'string') throw new Error('The local service returned no transcript.');
    return result.text.trim();
  }

  return { levels, id, now, sensitivity, wholeContext, sections, selectSections, simulate, load, save, runtimeUrl, runtimeRequest, chatHistory, chat, organize, collectionChanges, organizeCollection, transcribe };
})();

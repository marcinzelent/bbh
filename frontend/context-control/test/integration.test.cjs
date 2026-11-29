'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');

globalThis.window = {};
const storage = new Map();
globalThis.localStorage = {
  getItem(key) { return storage.has(key) ? storage.get(key) : null; },
  setItem(key, value) { storage.set(key, String(value)); },
  removeItem(key) { storage.delete(key); }
};

require('../data.js');
require('../services.js');
require('../workspace.js');
require('../file-library.js');

const { create, defaultEndpoints, hasSavedPreferences, savePreferences, savedPreferences } = window.ContextWorkspace;

const json = (payload, status = 200) =>
  new Response(JSON.stringify(payload), { status, headers: { 'Content-Type': 'application/json' } });

test('defaultEndpoints resolves same-origin under /context-control/ and :8001 for standalone dev servers', () => {
  const hosted = defaultEndpoints({
    protocol: 'http:',
    hostname: '127.0.0.1',
    origin: 'http://127.0.0.1:9001',
    pathname: '/context-control/index.html'
  });
  assert.equal(hosted.backend, 'http://127.0.0.1:9001/context-control/api/v1');
  assert.equal(hosted.runtime, 'http://127.0.0.1:9001/context-control/api/runtime');

  const standalone = defaultEndpoints({
    protocol: 'http:',
    hostname: '127.0.0.1',
    origin: 'http://127.0.0.1:4173',
    pathname: '/'
  });
  assert.equal(standalone.backend, 'http://127.0.0.1:8001/context-control/api/v1');
  assert.equal(standalone.runtime, 'http://127.0.0.1:8001/context-control/api/runtime');

  assert.equal(hasSavedPreferences(), false);
  savePreferences({ backend: '', runtime: '' });
  assert.equal(hasSavedPreferences(), true);
  assert.deepEqual(savedPreferences(), { backend: '', runtime: '' });
});

test('ContextWorkspace client supports status, library file KG sync, and live Guardian test requests', async () => {
  const calls = [];
  const base = 'http://127.0.0.1:8001/context-control/api/v1';
  const sampleActivity = {
    id: 'req_12ab34cd',
    version: 'req_12ab34cd-pending-0-1',
    agentId: 'claude',
    agent: 'Claude',
    actor: 'Vault Owner',
    prompt: 'What is our pre-seed fundraising target?',
    date: '2026-11-29T12:00:00Z',
    status: 'pending',
    threshold: 'medium',
    sharedCount: 0,
    withheldCount: 1,
    reason: 'Stated purpose: Preparing investor deck. SECRET sensitivity requires explicit human approval.',
    shared: [],
    pending: [
      {
        docId: 'investors',
        index: 0,
        name: 'INVESTORS.md',
        heading: 'Awaiting approval · SECRET',
        level: 'high',
        text: 'The fundraising target is €1.2 million.'
      }
    ],
    withheldFiles: [{ name: 'INVESTORS.md', total: 1, needsApproval: 1 }]
  };

  const gateway = create(base, async (url, options) => {
    calls.push({ url, method: options.method, body: options.body ? JSON.parse(options.body) : null });
    if (url.endsWith('/status')) {
      return json({ guardianReachable: true, guardianModel: 'guardian-0.8b-q8_0.gguf', encryptedAtRest: true });
    }
    if (url.includes('/library-files/') && options.method === 'PUT') {
      return json({ status: 'indexed', id: 'f1', kgFileId: 'cc_lib_f1', access: 'mcp' });
    }
    if (url.includes('/library-files/') && options.method === 'DELETE') {
      return json({ status: 'deleted', id: 'f1' });
    }
    if (url.endsWith('/test-request')) {
      return json({
        activity: sampleActivity,
        agentRun: { answer: 'Held for approval.', model: 'gemini-4-hydrogen', executionMode: 'gemini_live' }
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  });

  assert.equal(gateway.baseOrigin, 'http://127.0.0.1:8001');
  const st = await gateway.status();
  assert.equal(st.guardianReachable, true);

  const syncRes = await gateway.syncLibraryFile('f1', {
    name: 'Deck.pdf',
    folder: 'investors',
    folderName: 'Investors',
    sensitivity: 'confidential',
    access: 'mcp',
    trashed: false,
    content: '# Investor Deck'
  });
  assert.equal(syncRes.kgFileId, 'cc_lib_f1');

  const testRes = await gateway.testRequest({
    prompt: 'What is our pre-seed fundraising target?',
    statedReason: 'Preparing investor deck',
    agent: 'gemini:hydrogen',
    workspaceId: 'investors'
  });
  assert.equal(testRes.activity.status, 'pending');
  assert.equal(testRes.agentRun.model, 'gemini-4-hydrogen');

  await gateway.removeLibraryFile('f1');
  assert.equal(calls.length, 4);
  assert.equal(calls[1].method, 'PUT');
  assert.equal(calls[3].method, 'DELETE');
});

test('ContextFileLibrary exposes MCP + Local AI access option while keeping CSP clean', async () => {
  const seed = window.ContextSeed.make();
  const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const e = (v = '') => String(v).replace(/[&<>"']/g, ch => escapes[ch]);
  let rendered = '';
  globalThis.location = { hash: '#library' };
  globalThis.document = {
    activeElement: null,
    getElementById: () => null,
    querySelector: () => null,
    querySelectorAll: () => []
  };

  const item = {
    id: 'f-mcp',
    folder: 'business',
    name: 'Partner_Agreement.pdf',
    size: 240_000,
    trashed: false,
    sensitivity: 'confidential',
    access: 'mcp',
    status: 'indexed',
    hasContext: true
  };

  const lib = window.ContextFileLibrary({
    attachments: {
      inbox: '',
      levels: { public: 'Public', internal: 'Internal', confidential: 'Confidential', secret: 'Secret' },
      contextDocument: entry => ({ id: entry.id, title: 'Partner_Agreement', name: 'Partner_Agreement.md', content: '', terms: [], level: 'high' }),
      excerpts: () => [],
      async list() { return [item]; },
      async folders() { return []; },
      async file() { return null; },
      async change(_ws, _ids, action, value) {
        if (action === 'access') item.access = value;
        return [item];
      }
    },
    icon: name => `<svg data-icon="${name}"></svg>`,
    e,
    button: (action, text) => `<button type="button" data-action="${action}">${text}</button>`,
    options: (items, cur) => items.map(([id, lbl]) => `<option value="${e(id)}"${id === cur ? ' selected' : ''}>${e(lbl)}</option>`).join(''),
    fileSize: b => `${b} B`,
    download: () => {},
    modal: () => {},
    formError: () => {},
    toast: () => {},
    render: () => { rendered = lib.explorer(); },
    workspace: () => 'vaultgraph',
    docs: () => seed.docs,
    writable: () => true,
    exportable: () => true,
    viewing: () => true,
    contextId: () => ''
  });

  lib.sync();
  await lib.refresh();
  assert.doesNotMatch(rendered, /\sstyle=/i);
  assert.match(rendered, /<option value="mcp" selected>MCP \+ Local AI<\/option>/);
  assert.match(rendered, /<option value="local">Local only<\/option>/);
  assert.match(rendered, /<option value="off">Blocked<\/option>/);
  assert.equal(lib.folderName('business'), 'Business');
});

test('ContextWorkspace persists Gemini chatModel preference and ContextServices.chat forwards provider/model', async () => {
  savePreferences({
    backend: 'http://127.0.0.1:8001/context-control/api/v1',
    runtime: 'http://127.0.0.1:8001/context-control/api/runtime',
    chatModel: 'gemini-4-neon'
  });
  assert.deepEqual(savedPreferences(), {
    backend: 'http://127.0.0.1:8001/context-control/api/v1',
    runtime: 'http://127.0.0.1:8001/context-control/api/runtime',
    chatModel: 'gemini-4-neon'
  });

  const sent = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    sent.push({ url, body: JSON.parse(options.body) });
    if (sent.length === 1) {
      return json({ text: 'Gemini reply from Vaultr context.', provider: 'gemini', model: 'gemini-4-neon' });
    }
    return json({ detail: 'GEMINI_API_KEY is not configured.' }, 503);
  };
  try {
    const reply = await window.ContextServices.chat(
      'http://127.0.0.1:8001/context-control/api/runtime',
      [{ role: 'user', text: 'What are our goals?' }],
      [{ docId: 'business', index: 0, name: 'BUSINESS.md', heading: 'Goals', level: 'low', text: 'Ship pilot.' }],
      { provider: 'gemini', model: 'gemini-4-neon' }
    );
    assert.equal(reply, 'Gemini reply from Vaultr context.');
    assert.equal(sent[0].body.provider, 'gemini');
    assert.equal(sent[0].body.model, 'gemini-4-neon');

    await assert.rejects(
      () => window.ContextServices.chat(
        'http://127.0.0.1:8001/context-control/api/runtime',
        [{ role: 'user', text: 'Hi' }],
        [],
        { provider: 'gemini', model: 'gemini-4-neon' }
      ),
      /GEMINI_API_KEY is not configured\./
    );
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('ContextWorkspace persists optional Tavily webSearch preference and ContextServices.chat returns webSources', async () => {
  savePreferences({
    backend: 'http://127.0.0.1:8001/context-control/api/v1',
    runtime: 'http://127.0.0.1:8001/context-control/api/runtime',
    webSearch: true
  });
  assert.deepEqual(savedPreferences(), {
    backend: 'http://127.0.0.1:8001/context-control/api/v1',
    runtime: 'http://127.0.0.1:8001/context-control/api/runtime',
    webSearch: true
  });

  const sent = [];
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    sent.push({ url, body: JSON.parse(options.body) });
    return json({
      text: 'Combined local context and Tavily web search answer.',
      provider: 'local',
      webSearchUsed: true,
      webSources: [{ title: 'Tavily Docs', url: 'https://docs.tavily.com/', snippet: 'Search API' }]
    });
  };
  try {
    const detailed = await window.ContextServices.chat(
      'http://127.0.0.1:8001/context-control/api/runtime',
      [{ role: 'user', text: 'What is Tavily?' }],
      [],
      { webSearch: true, detailed: true }
    );
    assert.equal(sent[0].body.webSearch, true);
    assert.equal(detailed.text, 'Combined local context and Tavily web search answer.');
    assert.equal(detailed.webSearchUsed, true);
    assert.equal(detailed.webSources.length, 1);
    assert.equal(detailed.webSources[0].url, 'https://docs.tavily.com/');
  } finally {
    globalThis.fetch = originalFetch;
  }
});

test('ContextWorkspace supports cloud library file upload, listing, and blob download', async () => {
  const calls = [];
  const base = 'http://127.0.0.1:8001/context-control/api/v1';
  const gateway = create(base, async (url, options) => {
    calls.push({ url, method: options.method, headers: options.headers });
    if (url.includes('/library-files/f-cloud/blob') && options.method === 'POST') {
      return json({ id: 'f-cloud', name: 'deck.pdf', size: 11, type: 'application/pdf', storedInCloud: true });
    }
    if (url.endsWith('/library-files') && options.method === 'GET') {
      return json([{ id: 'f-cloud', name: 'deck.pdf', size: 11, storedInCloud: true }]);
    }
    if (url.endsWith('/library-files/f-cloud/blob') && options.method === 'GET') {
      return new Response(new Blob(['hello cloud'], { type: 'application/pdf' }), {
        status: 200,
        headers: { 'Content-Type': 'application/pdf' }
      });
    }
    throw new Error(`Unexpected URL: ${url}`);
  });

  const up = await gateway.uploadLibraryBlob('f-cloud', new Blob(['hello cloud'], { type: 'application/pdf' }), {
    name: 'deck.pdf',
    folder: 'investors',
    folderName: 'Investors',
    sensitivity: 'confidential',
    access: 'mcp'
  });
  assert.equal(up.storedInCloud, true);
  assert.equal(calls[0].headers['X-Context-Control'], 'upload');

  const files = await gateway.listLibraryFiles();
  assert.equal(files.length, 1);
  assert.equal(files[0].id, 'f-cloud');

  const blob = await gateway.fetchLibraryBlob('f-cloud');
  assert.equal(await blob.text(), 'hello cloud');
});

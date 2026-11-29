'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');

globalThis.window = {};
require('../data.js');
require('../services.js');
require('../file-library.js');

function createHarness({ writable = true, exportable = true, initialFiles = [], initialFolders = [] } = {}) {
  const seed = window.ContextSeed.make();
  const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const e = (value = '') => String(value).replace(/[&<>"']/g, char => escapes[char]);
  const levels = { public: 'Public', internal: 'Internal', confidential: 'Confidential', secret: 'Secret' };
  const files = initialFiles.map(item => ({
    trashed: false,
    sensitivity: 'internal',
    access: 'local',
    status: 'indexed',
    hasContext: true,
    type: 'application/pdf',
    content: '# Extracted preview\n\nKey metrics and strategy.',
    blob: new Blob(['sample'], { type: item.type || 'application/pdf' }),
    ...item
  }));
  const folders = [...initialFolders];
  const processed = [];
  const toasts = [];
  let modals = [];
  let html = '';
  let contextId = '';
  let hash = '#library';

  const elements = new Map();
  globalThis.location = {
    get hash() { return hash; },
    set hash(value) { hash = value.startsWith('#') ? value : `#${value}`; }
  };
  globalThis.document = {
    activeElement: null,
    getElementById: id => elements.get(id) || null,
    querySelector: selector => elements.get(selector) || null,
    querySelectorAll: () => []
  };

  const dialogEl = {
    classList: { add() {} },
    close() { this.open = false; }
  };
  elements.set('dialog', dialogEl);

  const attachments = {
    inbox: '',
    levels,
    contextDocument: entry => {
      const title = entry.name.replace(/\.[^.]+$/, '') || entry.name;
      return { id: entry.id, title, name: `${title}.md`, content: entry.content || '', terms: [], level: 'medium' };
    },
    excerpts: entry => [{ docId: entry.id, index: 0, name: `${entry.name}.md`, level: 'medium', heading: 'Overview', text: entry.content || '' }],
    async list() {
      return files.map(({ blob, content, ...meta }) => ({ ...meta, hasContext: Boolean(content) }));
    },
    async folders() {
      return [...folders];
    },
    async file(_workspace, { id }) {
      return files.find(item => item.id === id) || null;
    },
    async store(_workspace, folder, incoming) {
      const stored = incoming.map((item, idx) => {
        const record = {
          id: `added-${files.length + idx + 1}`,
          folder,
          name: item.name,
          size: item.size,
          trashed: false,
          sensitivity: 'internal',
          access: 'local',
          status: 'queued',
          hasContext: false,
          type: item.type || 'application/pdf',
          content: '',
          blob: new Blob(['data'], { type: item.type || 'application/pdf' })
        };
        files.push(record);
        return { ...record };
      });
      return stored;
    },
    async process(_workspace, id) {
      processed.push(id);
      const target = files.find(item => item.id === id);
      if (target && !target.trashed) {
        target.status = 'indexed';
        target.content = `Extracted content for ${target.name}`;
        target.hasContext = true;
      }
    },
    async createFolder(_workspace, name, reserved) {
      if (reserved.some(existing => existing.toLowerCase() === name.toLowerCase())) {
        throw new Error('A folder with this name already exists.');
      }
      const id = `folder-${folders.length + 1}`;
      folders.push({ id, name });
      return id;
    },
    async change(_workspace, ids, action, value) {
      const selected = new Set(ids);
      const updated = [];
      for (const item of files.filter(candidate => selected.has(candidate.id))) {
        if (action === 'copy') {
          const clone = { ...item, id: `${item.id}-copy`, name: item.name.replace(/(\.[^.]+)$/, ' copy$1'), folder: value };
          files.push(clone);
          updated.push(clone);
        } else if (action === 'move') {
          item.folder = value;
          updated.push(item);
        } else if (action === 'rename') {
          const ext = item.name.includes('.') ? item.name.slice(item.name.lastIndexOf('.')) : '';
          item.name = value.toLowerCase().endsWith(ext.toLowerCase()) ? value : value + ext;
          updated.push(item);
        } else if (action === 'trash') {
          item.trashed = true;
          updated.push(item);
        } else if (action === 'restore') {
          item.trashed = false;
          updated.push(item);
        } else if (action === 'sensitivity') {
          item.sensitivity = value;
          updated.push(item);
        } else if (action === 'access') {
          item.access = value;
          updated.push(item);
        }
      }
      return updated;
    }
  };

  const fileSize = bytes => bytes < 1000 ? `${bytes} B` : bytes < 1_000_000 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
  const icon = name => `<svg data-icon="${name}"></svg>`;
  const button = (action, text, glyph, classes = '', attrs = '') => `<button type="button" class="${classes}" data-action="${action}" ${attrs}>${glyph ? icon(glyph) : ''}${text}</button>`;
  const options = (items, current) => items.map(([id, label]) => `<option value="${e(id)}"${id === current ? ' selected' : ''}>${e(label)}</option>`).join('');

  let library;
  const render = () => {
    html = contextId ? library.extracted() : library.explorer();
  };

  library = window.ContextFileLibrary({
    attachments,
    icon,
    e,
    button,
    options,
    fileSize,
    download: () => {},
    modal: (kind, title, detail, body, footer) => { modals.push({ kind, title, detail, body, footer }); },
    formError: () => {},
    toast: msg => toasts.push(msg),
    render,
    workspace: () => 'demo',
    docs: () => seed.docs,
    writable: () => writable,
    exportable: () => exportable,
    viewing: () => true,
    contextId: () => contextId
  });

  return {
    library,
    files,
    folders,
    processed,
    toasts,
    modals,
    elements,
    getHtml: () => html,
    getHash: () => hash,
    setContextId: value => { contextId = value; render(); }
  };
}

test('Unified Context Library renders category cards, Markdown link, Inbox/Trash, file list and inspector without separate tabs', async () => {
  const harness = createHarness({
    initialFiles: [
      { id: 'f1', folder: 'business', name: 'Business plan.pdf', size: 1_400_000, sensitivity: 'confidential', status: 'indexed' },
      { id: 'f2', folder: 'business', name: 'Strategy.docx', size: 496_000, sensitivity: 'internal', status: 'queued', content: '', hasContext: false },
      { id: 'f3', folder: 'product', name: 'Roadmap.pdf', size: 820_000, sensitivity: 'public', status: 'indexed' },
      { id: 'f4', folder: '', name: 'Note.txt', size: 12_000, sensitivity: 'internal', status: 'indexed' },
      { id: 'f5', folder: 'business', name: 'Old-draft.pdf', size: 200_000, trashed: true }
    ]
  });

  harness.library.sync();
  await harness.library.refresh();
  const view = harness.getHtml();

  // Merged view has no legacy Files/Context tab bar and obeys CSP (no inline style attributes).
  assert.doesNotMatch(view, /vault-tabs/);
  assert.doesNotMatch(view, /\sstyle=/i);

  // Top Context category cards show Full context + Studio Nord categories with live non-trashed counts.
  assert.match(view, /<strong>Full context<\/strong><small>All sources<\/small>/);
  assert.match(view, /class="vault-category-card selected"[^>]*data-id="business"[^>]*>[\s\S]*?<strong>Business<\/strong><small>2 files<\/small>/);
  assert.match(view, /<strong>Product<\/strong><small>1 file<\/small>/);
  assert.match(view, /<strong>Investors<\/strong><small>0 files<\/small>/);

  // Selected Business category exposes BUSINESS.md + Open context, file summary, Inbox (1) and Trash.
  assert.match(view, /<h2 id="vault-folder-heading">Business<\/h2>/);
  assert.match(view, /href="#file\/business"[^>]*>[\s\S]*?<span>BUSINESS\.md<\/span>/);
  assert.match(view, /href="#file\/business"[^>]*>[\s\S]*?<span>Open context<\/span>/);
  assert.match(view, /2 source files · 1\.9 MB/);
  assert.match(view, /Inbox \(1\)/);
  assert.match(view, /<span>Trash<\/span>/);

  // Only Business active files appear in the table; trashed and Product files do not.
  assert.match(view, /Business plan\.pdf/);
  assert.match(view, /Strategy\.docx/);
  assert.doesNotMatch(view, /Roadmap\.pdf/);
  assert.doesNotMatch(view, /Old-draft\.pdf/);

  // Right-hand inspector displays selected file's metadata, Linked context (BUSINESS.md), sensitivity and AI access.
  assert.match(view, /<h3>Business plan\.pdf<\/h3><p>PDF document · 1\.4 MB<\/p>/);
  assert.match(view, /<dt>Location<\/dt><span class="vault-detail-sep" aria-hidden="true">·<\/span><dd>On this device<\/dd>/);
  assert.match(view, /<dt>Linked context<\/dt><span class="vault-detail-sep" aria-hidden="true">·<\/span><dd><a href="#file\/business">BUSINESS\.md<\/a><\/dd>/);
  assert.match(view, /id="vault-access"[\s\S]*?<option value="local" selected>Local only<\/option>/);
});

test('Selecting categories, Full context, Inbox and Trash updates files in place without navigating away', async () => {
  const harness = createHarness({
    initialFiles: [
      { id: 'f1', folder: 'business', name: 'Business plan.pdf', size: 1_400_000, sensitivity: 'confidential', status: 'indexed' },
      { id: 'f2', folder: 'product', name: 'Spec.docx', size: 320_000, sensitivity: 'internal', status: 'indexed' },
      { id: 'f3', folder: '', name: 'Unfiled.pdf', size: 150_000, sensitivity: 'public', status: 'indexed' },
      { id: 'f4', folder: 'product', name: 'Removed.pdf', size: 90_000, trashed: true }
    ]
  });

  harness.library.sync();
  await harness.library.refresh();

  // Switch dynamically to Product without changing location.hash.
  harness.library.actions['vault-folder']({ id: 'product' });
  assert.equal(harness.getHash(), '#library');
  assert.match(harness.getHtml(), /<h2 id="vault-folder-heading">Product<\/h2>/);
  assert.match(harness.getHtml(), /href="#file\/product"[^>]*>[\s\S]*?<span>PRODUCT\.md<\/span>/);
  assert.match(harness.getHtml(), /Spec\.docx/);
  assert.doesNotMatch(harness.getHtml(), /Business plan\.pdf/);

  // Switch to Full context: shows CONTEXT.md link and all non-trashed files across categories & Inbox.
  harness.library.actions['vault-folder']({ id: ':all' });
  assert.equal(harness.getHash(), '#library');
  assert.match(harness.getHtml(), /<h2 id="vault-folder-heading">Full context<\/h2>/);
  assert.match(harness.getHtml(), /href="#file\/master"[^>]*>[\s\S]*?<span>CONTEXT\.md<\/span>/);
  assert.match(harness.getHtml(), /Business plan\.pdf/);
  assert.match(harness.getHtml(), /Spec\.docx/);
  assert.match(harness.getHtml(), /Unfiled\.pdf/);
  assert.doesNotMatch(harness.getHtml(), /Removed\.pdf/);

  // Switch to Inbox: shows uncategorised file and links its local extracted context.
  harness.library.actions['vault-folder']({ id: '' });
  assert.match(harness.getHtml(), /<h2 id="vault-folder-heading">Inbox<\/h2>/);
  assert.match(harness.getHtml(), /Unfiled\.pdf/);
  assert.match(harness.getHtml(), /href="#library\/context\/f3">Unfiled\.md<\/a>/);

  // Switch to Trash: shows trashed file and Restore toolbar action.
  harness.library.actions['vault-folder']({ id: ':trash' });
  assert.match(harness.getHtml(), /<h2 id="vault-folder-heading">Trash<\/h2>/);
  assert.match(harness.getHtml(), /Removed\.pdf/);
  assert.match(harness.getHtml(), /data-action="vault-restore"/);
});

test('File operations preserve import, sensitivity, AI access, folder creation, move, copy, rename and trash', async () => {
  const harness = createHarness({
    initialFiles: [
      { id: 'f1', folder: 'business', name: 'Revenue.xlsx', size: 642_000, sensitivity: 'secret', status: 'indexed' }
    ]
  });

  harness.library.sync();
  await harness.library.refresh();

  // Import/drop directly into Investors category indexes and selects the new file.
  await harness.library.importFiles([{ name: 'Deck.pdf', size: 512_000, type: 'application/pdf' }], 'investors');
  assert.equal(harness.processed.length, 1);
  assert.match(harness.getHtml(), /<h2 id="vault-folder-heading">Investors<\/h2>/);
  assert.match(harness.getHtml(), /Deck\.pdf/);
  assert.match(harness.getHtml(), /href="#file\/investors">INVESTORS\.md<\/a>/);

  // Update AI access and sensitivity on the selected file.
  harness.library.change({ id: 'vault-access', value: 'off', hasAttribute: () => false });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(harness.files.find(f => f.name === 'Deck.pdf').access, 'off');

  harness.library.change({ id: 'vault-sensitivity', value: 'confidential', hasAttribute: () => false });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(harness.files.find(f => f.name === 'Deck.pdf').sensitivity, 'confidential');

  // Create a custom folder and submit via vault-operation form.
  const submitBtn = { disabled: false };
  harness.elements.set('[form="vault-operation"]', submitBtn);
  harness.library.actions['vault-folder-new']({});
  assert.equal(harness.modals.at(-1).title, 'New folder');
  const folderForm = new FormData();
  folderForm.set('name', 'Legal');
  const fakeForm = { isConnected: true };
  const originalFormData = globalThis.FormData;
  globalThis.FormData = function () { return folderForm; };
  try {
    await harness.library.submit(fakeForm);
  } finally {
    globalThis.FormData = originalFormData;
  }
  assert.equal(harness.folders.length, 1);
  assert.match(harness.getHtml(), /<strong>Legal<\/strong><small>0 files<\/small>/);
});

test('Search, sort, copy, move, rename, delete, restore and extracted passage reader work end-to-end', async () => {
  const harness = createHarness({
    initialFiles: [
      { id: 'f1', folder: 'business', name: 'Strategy.docx', size: 496_000, sensitivity: 'internal', status: 'indexed', content: '# Strategy\n\nExpand pilot accounts.' },
      { id: 'f2', folder: 'business', name: 'Business plan.pdf', size: 1_400_000, sensitivity: 'confidential', status: 'indexed', content: '# Plan\n\nTargets for Q1.' }
    ]
  });

  harness.library.sync();
  await harness.library.refresh();

  // Default ascending sort puts Business plan.pdf before Strategy.docx; toggling sort reverses order.
  assert.ok(harness.getHtml().indexOf('Business plan.pdf') < harness.getHtml().indexOf('Strategy.docx'));
  harness.library.actions['vault-sort']();
  assert.ok(harness.getHtml().indexOf('Strategy.docx') < harness.getHtml().indexOf('Business plan.pdf'));

  // Search filters visible files dynamically and updates inspector selection.
  const toolsBox = { innerHTML: '' };
  const tableBox = { innerHTML: '' };
  const inspectorBox = { innerHTML: '' };
  harness.elements.set('.vault-tools', toolsBox);
  harness.elements.set('.vault-table-wrap', tableBox);
  harness.elements.set('.vault-inspector', inspectorBox);
  harness.library.search({ value: 'Strategy' });
  assert.match(tableBox.innerHTML, /Strategy\.docx/);
  assert.doesNotMatch(tableBox.innerHTML, /Business plan\.pdf/);
  assert.match(inspectorBox.innerHTML, /<h3>Strategy\.docx<\/h3>/);
  harness.library.search({ value: '' });

  // Run rename, copy, move, trash and restore operations.
  const submitBtn = { disabled: false };
  harness.elements.set('[form="vault-operation"]', submitBtn);
  const runOp = async (action, id, fields) => {
    harness.library.actions[`vault-${action}`]({ id });
    const data = new FormData();
    for (const [k, v] of Object.entries(fields)) data.set(k, v);
    const originalFormData = globalThis.FormData;
    globalThis.FormData = function () { return data; };
    try {
      await harness.library.submit({ isConnected: true });
    } finally {
      globalThis.FormData = originalFormData;
    }
  };

  await runOp('rename', 'f1', { name: 'Company strategy' });
  assert.equal(harness.files.find(f => f.id === 'f1').name, 'Company strategy.docx');

  await runOp('copy', 'f1', { folder: 'team' });
  assert.ok(harness.files.some(f => f.folder === 'team' && f.name === 'Company strategy copy.docx'));

  await runOp('move', 'f1', { folder: 'operations' });
  assert.equal(harness.files.find(f => f.id === 'f1').folder, 'operations');

  await runOp('trash', 'f2', {});
  assert.equal(harness.files.find(f => f.id === 'f2').trashed, true);
  harness.library.actions['vault-folder']({ id: ':trash' });
  assert.match(harness.getHtml(), /Business plan\.pdf/);

  await runOp('restore', 'f2', {});
  assert.equal(harness.files.find(f => f.id === 'f2').trashed, false);

  // Extracted context reader links back to unified #library and locates source folder.
  harness.setContextId('f2');
  assert.match(harness.getHtml(), /href="#library"[\s\S]*?Context library/);
  assert.match(harness.getHtml(), /Business plan\.md/);
});


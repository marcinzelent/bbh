'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('Vaultr design system tokens, local Inter font, and CSP-clean HTML are configured', () => {
  const root = path.resolve(__dirname, '..');
  const html = fs.readFileSync(path.join(root, 'index.html'), 'utf8');
  const css = fs.readFileSync(path.join(root, 'styles.css'), 'utf8');

  assert.match(html, /<title>Vaultr<\/title>/);
  assert.doesNotMatch(html, /\sstyle=/i);
  assert.ok(fs.existsSync(path.join(root, 'assets/fonts/inter-latin-wght-normal.woff2')));
  assert.ok(fs.existsSync(path.join(root, 'assets/fonts/inter-latin-ext-wght-normal.woff2')));

  for (const token of [
    '--vaultr-blue: #0593C6',
    '--vaultr-white: #FCFFFF',
    '--bg-workspace: #FCFFFF',
    '--bg-sidebar: #F7F7F7',
    '--bg-secondary: #F4F4F4',
    '--bg-selected: rgba(5, 147, 198, 0.08)',
    '--border-subtle: rgba(5, 147, 198, 0.15)',
    '--text-primary: #111111',
    '--text-secondary: #666666',
    '--text-muted: #858585',
    '--action-primary: #0593C6',
    '--radius-md: 12px',
    '--radius-lg: 16px'
  ]) {
    assert.ok(css.includes(token), `Missing token: ${token}`);
  }
  // Shared animated landing background: stationary ribbed glass over moving light, reduced-motion aware
  assert.match(html, /class="vaultr-backdrop" id="vaultr-backdrop" aria-hidden="true"/);
  assert.match(css, /\.vaultr-backdrop__glass\s*\{[\s\S]*?repeating-linear-gradient\(90deg/);
  assert.match(css, /\.vaultr-backdrop__light\s*\{[\s\S]*?animation: vaultr-light-drift 18s/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.vaultr-backdrop__light/);
  assert.match(css, /\.wordmark\s*\{[\s\S]*?font-weight:\s*600;[\s\S]*?color:\s*var\(--text-primary\);/);
});

test('App opens on Welcome screen, transitions into Chat without resetting state, and unifies navigation', async () => {
  const storage = new Map();
  const listeners = new Map();
  const docListeners = new Map();
  let currentHash = '';

  const makeEl = (id = '') => ({
    id,
    innerHTML: '',
    textContent: '',
    value: '',
    scrollHeight: 32,
    scrollTop: 0,
    hidden: false,
    inert: false,
    open: false,
    disabled: false,
    dataset: {},
    style: {},
    className: '',
    classList: {
      classes: new Set(),
      add(c) { this.classes.add(c); },
      remove(c) { this.classes.delete(c); },
      toggle(c, force) {
        const on = force === undefined ? !this.classes.has(c) : Boolean(force);
        if (on) this.classes.add(c); else this.classes.delete(c);
        return on;
      },
      contains(c) { return this.classes.has(c); }
    },
    setAttribute(k, v) { this[k] = v; },
    removeAttribute(k) { delete this[k]; },
    addEventListener() {},
    focus() {},
    append() {},
    showModal() { this.open = true; },
    close() { this.open = false; },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    getBoundingClientRect() { return { left: 20, top: 20, width: 80, height: 25, x: 20, y: 20 }; }
  });

  const nodes = {
    '#shell': makeEl('shell'),
    '#sidebar': makeEl('sidebar'),
    '#main': makeEl('main'),
    '#dialog': makeEl('dialog'),
    '#toast': makeEl('toast'),
    '#edge-menu': makeEl('edge-menu'),
    '.workspace': makeEl('workspace')
  };

  globalThis.localStorage = {
    getItem: k => storage.get(k) || null,
    setItem: (k, v) => storage.set(k, String(v))
  };
  // Pre-seed a conversation to ensure welcome -> workspace transition never resets existing data
  storage.set('context-control.chats.v1:demo', JSON.stringify({
    threads: [{
      id: 't1',
      scope: '',
      name: 'Full context',
      title: 'Pilot launch plan',
      updated: new Date().toISOString(),
      messages: [
        { id: 'm1', role: 'user', text: 'What are our goals?' },
        { id: 'm2', role: 'assistant', text: 'Onboard three pilot workspaces.', sources: [{ id: 'business', name: 'BUSINESS.md', original: false }] }
      ]
    }],
    active: [{ scope: '', id: 't1' }],
    automatic: false
  }));

  globalThis.location = {
    hostname: '127.0.0.1',
    pathname: '/',
    origin: 'http://127.0.0.1:8080',
    get hash() { return currentHash; },
    set hash(v) {
      currentHash = v.startsWith('#') ? v : `#${v}`;
      for (const fn of listeners.get('hashchange') || []) fn();
    }
  };

  globalThis.matchMedia = query => ({
    matches: query.includes('prefers-reduced-motion') || query.includes('min-width'),
    addEventListener() {}
  });
  globalThis.ResizeObserver = class { observe() {} };
  globalThis.Element = class {};
  globalThis.indexedDB = {
    open() {
      const req = {};
      setImmediate(() => { if (req.onerror) req.onerror(); });
      return req;
    }
  };

  globalThis.document = {
    title: '',
    visibilityState: 'visible',
    activeElement: null,
    body: makeEl('body'),
    getElementById: id => nodes[`#${id}`] || null,
    querySelector: sel => nodes[sel] || null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    }
  };

  globalThis.window = globalThis;
  globalThis.window.scrollTo = () => {};
  globalThis.window.addEventListener = (type, fn) => {
    if (!listeners.has(type)) listeners.set(type, []);
    listeners.get(type).push(fn);
  };
  globalThis.window.history = {
    pushState(_s, _t, url) { currentHash = url; }
  };

  const realSetInterval = globalThis.setInterval;
  globalThis.setInterval = () => 0;
  try {
    require('../data.js');
    require('../services.js');
    require('../workspace.js');
    require('../document.js');
    require('../chats.js');
    require('../attachments.js');
    require('../file-library.js');
    require('../app.js');
  } finally {
    globalThis.setInterval = realSetInterval;
  }

  // 1. Initial load opens the branded Welcome screen without sidebar or prompt box
  assert.ok(nodes['#shell'].classList.contains('welcome-mode'));
  assert.equal(nodes['#sidebar'].innerHTML, '');
  assert.match(nodes['#main'].innerHTML, /Vaultr/);
  assert.match(nodes['#main'].innerHTML, /Your personal<br>context for AI\.<br>Private by design\./);
  assert.match(nodes['#main'].innerHTML, /Store your knowledge locally, organise your context, and control what you share with AI\./);
  assert.match(nodes['#main'].innerHTML, /data-action="get-started">Get started<\/button>/);
  assert.doesNotMatch(nodes['#main'].innerHTML, /Learn [Mm]ore/);
  assert.doesNotMatch(nodes['#main'].innerHTML, /chat-input/);

  // 2. Clicking Get started transitions to #home with persistent sidebar and centered composer
  const clickHandlers = docListeners.get('click') || [];
  const getStartedControl = {
    disabled: false,
    dataset: { action: 'get-started' },
    closest: sel => sel === '[data-action]' ? getStartedControl : null
  };
  for (const fn of clickHandlers) fn({ target: getStartedControl, preventDefault() {} });
  await new Promise(resolve => setImmediate(resolve));

  assert.equal(currentHash, '#home');
  assert.equal(nodes['#shell'].classList.contains('welcome-mode'), false);
  assert.match(nodes['#sidebar'].innerHTML, />Vaultr</);
  assert.match(nodes['#sidebar'].innerHTML, /data-action="sidebar-new-chat"/);
  assert.match(nodes['#main'].innerHTML, /placeholder="Ask anything\.\.\."/);

  // 3. History preserves existing conversation, groups by date, and uses contextual three-dot menu
  globalThis.location.hash = '#history';
  assert.match(nodes['#main'].innerHTML, /<h1>History<\/h1>/);
  assert.match(nodes['#main'].innerHTML, /Today/);
  assert.match(nodes['#main'].innerHTML, /Pilot launch plan/);
  assert.match(nodes['#main'].innerHTML, /class="context-menu/);

  // 4. Reopening thread from History restores active chat with discreet message menu (no permanent buttons)
  const openThreadBtn = {
    disabled: false,
    dataset: { action: 'open-thread', id: 't1' },
    closest: sel => sel === '[data-action]' ? openThreadBtn : null
  };
  for (const fn of clickHandlers) fn({ target: openThreadBtn, preventDefault() {} });
  assert.equal(currentHash, '#home');
  assert.match(nodes['#main'].innerHTML, /Onboard three pilot workspaces\./);
  assert.match(nodes['#main'].innerHTML, /class="context-menu message-menu"/);
  assert.doesNotMatch(nodes['#main'].innerHTML, /conversation-new/);

  // 5. Privacy page uses clear privacy decision labels (Shared, Kept local, Needs approval, Blocked)
  globalThis.location.hash = '#dashboard';
  assert.match(nodes['#main'].innerHTML, /<h1>Privacy<\/h1>/);
  assert.match(nodes['#main'].innerHTML, /Shared/);
  assert.match(nodes['#main'].innerHTML, /Kept local/);
  assert.match(nodes['#main'].innerHTML, /Needs approval/);
});

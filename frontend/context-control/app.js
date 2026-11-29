'use strict';

(() => {
  const api = window.ContextServices;
  const workspace = window.ContextWorkspace;
  const documentTools = window.ContextDocument;
  const chats = window.ContextChats;
  const attachments = window.ContextAttachments;
  const { markdown } = documentTools;
  const demo = api.load();
  let preferences = workspace.savedPreferences(demo.settings);
  let gateway = preferences.backend ? workspace.create(preferences.backend) : null;
  const emptyWorkspace = () => ({ docs: [], audit: [], agents: [], suggestions: [], chat: [], settings: { runtime: preferences.runtime, mcp: '' } });
  let state = gateway ? emptyWorkspace() : demo;
  if (!gateway) demo.settings.runtime = preferences.runtime;
  let historyKey = gateway ? '' : 'demo';
  let history = chats.load(historyKey, gateway ? [] : demo.chat);
  const $ = (selector, root = document) => root.querySelector(selector);
  const main = $('#main');
  const dialog = $('#dialog');
  const toastNode = $('#toast');
  const ui = {
    page: 'home', menuOpen: false, homeThreads: new Map(), sensitivity: 'all', sort: 'workspace',
    dateRange: '7', auditStatus: 'all', auditAgent: 'all', auditActor: 'all', chatDraft: '', chatSource: '', busy: false,
    document: null, modal: '', voice: null, voicePending: false, fileId: '', file: null, fileError: '', fileView: 'preview',
    evidence: null, editMode: false, proposals: new Map(), chatAttachments: [], folderId: '', folder: null, upload: null,
    libraryTab: 'files', libraryContext: '', workspaceError: '', checked: '', reading: false, writing: false, resourceRequest: 0
  };
  const pages = { file: 'File', folder: 'Folder', home: 'Home', library: 'Context library', history: 'Chat history', dashboard: 'Dashboard', connections: 'Connections' };
  const levelLabels = { low: 'Low', medium: 'Medium', high: 'High' };
  const statusLabels = { allowed: 'Approved', pending: 'Awaiting approval', blocked: 'Blocked', approved: 'Manually approved', rejected: 'Rejected' };
  const iconPaths = {
    home: '<path d="m3 11 9-8 9 8m-16-1.5V20h5v-5h4v5h5V9.5"/>',
    back: '<path d="m12 6-6 6 6 6M6 12h13"/>',
    logo: '<path d="m12 2.8 9 5.2-9 5.2L3 8l9-5.2Z"/><path d="m3 12 9 5.2 9-5.2M3 16l9 5.2 9-5.2"/>',
    layers: '<path d="m12 3 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 16l9 5 9-5"/>',
    library: '<rect x="4" y="4" width="16" height="16" rx="3"/><path d="M9 4v16m4-11h4m-4 4h4"/>',
    chat: '<path d="M7 18 4 20v-4a4 4 0 0 1-1-2.7V8a4 4 0 0 1 4-4h10a4 4 0 0 1 4 4v6a4 4 0 0 1-4 4H7Z"/><path d="M8 10.8h.01m4-.0h.01m4-.0h.01" stroke-width="2.8"/>',
    dashboard: '<rect x="3" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="3" width="7" height="7" rx="1.2"/><rect x="14" y="14" width="7" height="7" rx="1.2"/><rect x="3" y="14" width="7" height="7" rx="1.2"/>',
    plug: '<path d="M9 3v5m6-5v5M6 8h12v3a6 6 0 0 1-6 6v4m0-4a6 6 0 0 1-6-6V8Z"/>',
    shield: '<path d="M12 22s7.5-3.8 7.5-10V5L12 2 4.5 5v7c0 6.2 7.5 10 7.5 10Z"/><path d="m9 12 2 2 4-4"/>',
    lock: '<rect x="5" y="10" width="14" height="11" rx="2"/><path d="M8 10V7a4 4 0 0 1 8 0v3m-4 5v2"/>',
    search: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
    bell: '<path d="M17.5 8.5a5.5 5.5 0 0 0-11 0c0 6.2-2.5 6-2.5 7.5h16c0-1.5-2.5-1.3-2.5-7.5ZM10 20h4"/>',
    plus: '<path d="M12 5v14M5 12h14"/>',
    file: '<path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z"/><path d="M14 3v5h5M8 12h8m-8 4h6"/>',
    folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    original: '<path d="M4.5 1.5H14L20.5 8v14.5h-16ZM14 1.5V8h6.5"/>',
    trash: '<path d="M3 6h18m-16 0 1 15h12l1-15M9 6V3h6v3m-5 4v7m4-7v7"/>',
    restore: '<path d="M3 5v6h6M3 11a9 9 0 1 1 2 7"/>',
    forward: '<path d="M4 12h16m-6-6 6 6-6 6"/>',
    'up-arrow': '<path d="M12 19V5m-5 5 5-5 5 5"/>',
    'down-arrow': '<path d="M12 5v14m-5-5 5 5 5-5"/>',
    'folder-plus': '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Zm9 3v7m-3.5-3.5h7"/>',
    'upload-cloud': '<path d="M7 17H6a4 4 0 0 1-.5-8 6.7 6.7 0 0 1 13 1 3.5 3.5 0 0 1-.5 7h-1m-9 0 4-4 4 4m-4-4v8"/>',
    more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
    external: '<path d="M13 4h7v7m-9 2 9-9m-1 10v6H4V5h6"/>',
    attachment: '<path d="m8 13 6-6a2.5 2.5 0 0 1 3.5 3.5l-8 8a4 4 0 0 1-5.7-5.7l8.2-8.2a5.5 5.5 0 0 1 7.8 7.8l-8 8"/>',
    copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
    chevron: '<path d="m9 6 6 6-6 6"/>',
    down: '<path d="m6 9 6 6 6-6"/>',
    sort: '<path d="m8 6 4-4 4 4m-4-4v8m-4 8 4 4 4-4m-4 4v-8"/>',
    list: '<path d="M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01"/>',
    clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
    briefcase: '<rect x="3" y="7" width="18" height="13" rx="2"/><path d="M8 7V5a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2M3 12a26 26 0 0 0 18 0m-9 1.5v2"/>',
    cube: '<path d="M12 3 3.5 7.5v9l8.5 4.5 8.5-4.5v-9L12 3Zm0 9L3.5 7.5M12 12l8.5-4.5M12 12v9M8 5.1l8.4 4.5"/>',
    trend: '<path d="m3 17 6-6 4 4 7-8m-5 0h5v5"/>',
    users: '<circle cx="9" cy="8" r="3"/><path d="M3 20v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2m2-15a3 3 0 0 1 0 6m1 3a4 4 0 0 1 3 4v2"/>',
    palette: '<path d="M12 3a9 9 0 0 0 0 18h1a2 2 0 0 0 1.3-3.5 1.2 1.2 0 0 1 .8-2.1H17a4 4 0 0 0 4-4c0-4.6-4.2-8.4-9-8.4Z"/><path d="M7.8 9.5h.01m3.2-2.1h.01m4 1h.01M6.7 13.7h.01" stroke-width="2.6"/>',
    workflow: '<rect x="3" y="3" width="6" height="6" rx="1"/><rect x="15" y="15" width="6" height="6" rx="1"/><path d="M9 6h6a3 3 0 0 1 3 3v6M6 9v6a3 3 0 0 0 3 3h6"/>',
    sparkles: '<path d="M10 3.5 12 9l5.5 2-5.5 2-2 5.5L8 13l-5.5-2L8 9l2-5.5Z"/><path d="M18.5 3v5m-2.5-2.5h5m-1.5 10v5m-2.5-2.5h5"/>',
    close: '<path d="m6 6 12 12M18 6 6 18"/>',
    edit: '<path d="m14 5 5 5M5 19l4-.8L20 7.4a2 2 0 0 0-2.8-2.8L6 15l-1 4Zm7 1h8"/>',
    download: '<path d="M12 3v12m-4-4 4 4 4-4M5 16v4h14v-4"/>',
    upload: '<path d="M12 16V4m-4 4 4-4 4 4M5 16v4h14v-4"/>',
    micro: '<rect x="9" y="3" width="6" height="12" rx="3"/><path d="M5 11v1a7 7 0 0 0 14 0v-1m-7 8v3m-3 0h6"/>',
    send: '<path d="m6 14 6-6 6 6m-6-6v11"/>',
    square: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    menu: '<path d="M4 6h16M4 12h16M4 18h16"/>',
    check: '<path d="m5 12 4 4L19 6"/>',
    settings: '<circle cx="12" cy="12" r="3"/><path d="m9 3-.8 2.3-2 .9-2.3-.7-2 3.6 1.7 1.6v2.6L2 15l2 3.6 2.3-.7 2 .9.7 2.2h4l.8-2.2 2-.9 2.3.7 2-3.6-1.7-1.7v-2.6L20 9.1l-2-3.6-2.3.7-2-.9L13 3H9Z" transform="translate(1)"/>',
    pulse: '<path d="M2 12h5l3-7 4 14 3-7h5"/>',
    filter: '<path d="M4 7h16M7 12h10m-7 5h4"/>',
    calendar: '<rect x="4" y="6" width="16" height="15" rx="2"/><path d="M8 3v6m8-6v6M4 11h16"/>',
    link: '<path d="m10 13 4-4m-6 6-1 1a3.5 3.5 0 1 1-5-5l4-4a3.5 3.5 0 0 1 5 0m2 10a3.5 3.5 0 0 0 5 0l4-4a3.5 3.5 0 0 0-5-5l-1 1" transform="translate(0 -1)"/>',
    info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-8h.01"/>',
    eye: '<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="2.5"/>',
    building: '<path d="M4 21V7l8-4 8 4v14M2 21h20M9 10h.01m6 0h.01M9 14h.01m6 0h.01M10 21v-3h4v3"/>'
  };
  const icon = (name, size = 18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${iconPaths[name] || iconPaths.file}</svg>`;
  const escapes = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const e = (value = '') => String(value).replace(/[&<>"']/g, char => escapes[char]);
  const plural = (count, singular, pluralValue) => `${count} ${count === 1 ? singular : pluralValue}`;
  const stamp = (value) => new Intl.DateTimeFormat('en-US', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }).format(new Date(value));
  const ago = (value) => {
    const minutes = Math.max(0, Math.floor((Date.now() - new Date(value)) / 60000));
    if (minutes < 1) return 'Just now';
    if (minutes < 60) return `${minutes} min ago`;
    const hours = Math.floor(minutes / 60);
    if (hours < 24) return `${hours} hr ago`;
    return `${plural(Math.floor(hours / 24), 'day', 'days')} ago`;
  };
  const badge = (level) => `<span class="badge ${e(level)}"><span></span>${levelLabels[level]}</span>`;
  const fileIcon = (doc, size = 22) => `<span class="file-icon ${e(doc.color || 'purple')}">${icon(doc.icon, size)}</span>`;
  const iconButton = (action, name, label, extra = '') => `<button type="button" class="icon-button ${extra}" data-action="${action}" title="${label}" aria-label="${label}">${icon(name)}</button>`;
  const button = (action, text, name, classes = 'button secondary', attrs = '') => `<button type="button" class="${classes}" data-action="${action}" ${attrs}>${name ? icon(name, 17) : ''}${text}</button>`;
  const options = (items, selected) => items.map(([id, label]) => `<option value="${e(id)}"${id === selected ? ' selected' : ''}>${e(label)}</option>`).join('');
  const levelOptions = () => api.levels.map(level => [level, levelLabels[level]]);
  const actionLink = (action, text, attrs = '') => `<button class="text-button" type="button" data-action="${action}" ${attrs}>${text}</button>`;
  const docById = (id) => state.docs.find(doc => doc.id === id);
  const can = (permission) => !gateway || state.account?.permissions[permission] === true;
  const changed = () => {
    if (gateway) return;
    try { api.save(state); } catch { toast('The browser could not save this change.'); }
  };

  const desktopLibrary = matchMedia('(min-width: 1000px)');
  const vault = window.ContextFileLibrary({
    attachments, icon, e, button, options, fileSize, download, modal, formError, toast, render,
    workspace: () => historyKey, docs: () => state.docs, writable: () => can('writeDocuments'),
    tab: () => ui.libraryTab, contextId: () => ui.libraryContext,
    viewing: () => ui.page === 'library' && (!gateway || Boolean(state.account))
  });
  let snapshotRequest = 0;
  function installSnapshot(snapshot) {
    const same = state.account?.id === snapshot.account.id && state.account?.person.id === snapshot.account.person.id;
    if (state.account && !same) {
      clearChatDraft();
      if (dialog.open) dialog.close();
    }
    state = { ...snapshot, settings: { runtime: preferences.runtime, mcp: snapshot.account.mcpEndpoint || '' } };
    useChatHistory(JSON.stringify([preferences.backend, snapshot.account.id, snapshot.account.person.id]));
    ui.checked = api.now();
    ui.workspaceError = '';
  }

  async function refreshWorkspace(repaint = true) {
    const client = gateway;
    if (!client) return;
    const request = ++snapshotRequest;
    ui.reading = true;
    try {
      const snapshot = await client.snapshot();
      if (gateway !== client || snapshotRequest !== request) return;
      installSnapshot(snapshot);
      if (ui.fileId && !ui.file && repaint && ui.page === 'file' && !ui.fileError) loadFile(ui.fileId);
      if (ui.page === 'folder' && ui.folder?.key !== historyKey) loadFolder(ui.folderId);
    } catch (error) {
      if (gateway !== client || snapshotRequest !== request) return;
      if (error.status === 401 || error.status === 403) {
        state = emptyWorkspace();
        useChatHistory('');
        ui.checked = '';
        clearChatDraft();
        if (dialog.open) dialog.close();
      }
      ui.workspaceError = error.message;
    } finally {
      if (gateway === client && snapshotRequest === request) {
        ui.reading = false;
        if (repaint) render();
      }
    }
  }

  async function loadResource(title, read, show) {
    const client = gateway;
    const request = ++ui.resourceRequest;
    modal('loading', title, '', '<p class="dialog-intro" role="status">Loading from the local workspace…</p>');
    try {
      const result = await read(client);
      if (client === gateway && ui.resourceRequest === request && dialog.open) show(result);
    } catch (error) {
      if (client !== gateway || ui.resourceRequest !== request || !dialog.open) return;
      modal('error', title, '', `<p class="inline-error" role="alert">${e(error.message)}</p>`, button('close', 'Close'));
    }
  }

  async function writeWorkspace(write, success, failure = error => toast(error.message)) {
    if (ui.writing) return;
    const client = gateway;
    ui.writing = true;
    snapshotRequest += 1;
    ui.reading = false;
    try {
      const result = await write(client);
      await refreshWorkspace(false);
      if (client === gateway) success(result);
    } catch (error) {
      if ([401, 403, 409, 412].includes(error.status)) await refreshWorkspace(false);
      if (client === gateway) failure(error);
    } finally {
      if (client === gateway) ui.writing = false;
    }
  }

  function clearChatDraft() {
    stopVoice(true);
    ui.chatDraft = '';
    ui.chatAttachments = [];
    ui.chatError = '';
    ui.chatSource = '';
    ui.evidence = null;
    ui.proposals.clear();
    ui.file = null;
    fileRequest += 1;
  }

  function useChatHistory(key) {
    if (historyKey === key) return;
    historyKey = key;
    ui.homeThreads.clear();
    ui.chatAttachments = [];
    ui.folder = null;
    history = chats.load(key, key === 'demo' ? demo.chat : []);
    void resumeFileIndex(key);
  }

  function rememberChats() {
    if (!historyKey) return;
    try { chats.save(historyKey, history); } catch { toast('The browser could not save your chat history.'); }
  }

  const freshness = (doc) => doc.freshness || (state.suggestions.some(suggestion => suggestion.docId === doc.id) ? 'review' : gateway ? 'unknown' : 'current');
  const freshnessLabels = { current: 'Current', review: 'Change to review', stale: 'Review due', unknown: 'Review status unknown' };
  const freshnessBadge = (doc) => `<span class="freshness ${freshness(doc)}">${icon(freshness(doc) === 'current' ? 'check' : 'clock', 13)}${freshnessLabels[freshness(doc)]}</span>`;
  const backendStatus = () => ui.workspaceError ? 'Connection lost' : state.account ? 'Workspace connected' : 'Loading workspace';

  function navigation() {
    const active = ui.page === 'file' || ui.page === 'folder' ? 'library' : ui.page;
    const modern = ui.page === 'library';
    const nav = (key, glyph) => `<a class="nav-item ${active === key ? 'active' : ''}" href="#${key}" aria-label="${pages[key]}" title="${pages[key]}"${active === key ? ' aria-current="page"' : ''}>${icon(glyph, 18)}<span>${pages[key]}</span></a>`;
    const workspaceName = state.account?.name || (gateway ? 'Local workspace' : 'Studio Nord');
    const person = gateway ? state.account?.person.name || 'Workspace' : 'Lena Fischer';
    $('#sidebar').inert = !ui.menuOpen && !(modern && desktopLibrary.matches);
    $('#sidebar').innerHTML = `
      <a class="brand" href="#home" aria-label="Context Control" title="Context Control"><span class="brand-mark">${icon('logo', 23)}</span><span>Context Control</span></a>
      <button class="workspace-select" type="button" data-action="settings" aria-label="${e(workspaceName)} · Settings" title="${e(workspaceName)}">
        <span class="workspace-mark">${icon('building', 17)}</span><span class="workspace-name"><strong>${e(workspaceName)}</strong><small>Workspace</small></span>${icon('down', 13)}
      </button>
      <button type="button" class="sidebar-search" data-action="search" aria-label="Search context" title="Search context">${icon('search', 17)}<span>Search</span><kbd>⌘ K</kbd></button>
      <nav class="primary-nav" aria-label="Main navigation">
        <p>Workspace</p>${nav('home', 'home')}${nav('library', modern ? 'folder' : 'library')}${nav('history', modern ? 'chat' : 'clock')}
        <p>Admin</p>${can('viewActivity') ? nav('dashboard', 'dashboard') : ''}${nav('connections', modern ? 'link' : 'plug')}
      </nav>
      <div class="sidebar-bottom">
        <div class="local-status"><span class="local-icon">${icon('shield', 16)}</span><span><strong>Local workspace</strong><small><i class="${gateway && ui.workspaceError ? 'status-error' : ''}"></i> ${gateway ? backendStatus() : 'On this device'}</small></span></div>
        <button type="button" class="profile" data-action="settings" aria-label="Workspace settings" title="Workspace settings">
          <span class="avatar">${e(person.split(/\s+/).slice(0, 2).map(word => word[0]).join(''))}</span><span><strong>${e(person)}</strong><small>${e(gateway ? state.account?.person.role || 'Local access' : 'Workspace admin')}</small></span>${icon('settings', 16)}
        </button>
      </div>`;
  }

  function heading(title, description, actions = '') {
    return `<div class="page-heading"><div><h1>${title}</h1><p>${description}</p></div>${actions ? `<div class="heading-actions">${actions}</div>` : ''}</div>`;
  }

  const inChatArea = (page = ui.page) => page === 'home' || page === 'file';
  const activeFile = () => ui.page === 'file' ? ui.file : null;
  const chatScope = () => ui.page === 'file' ? (ui.fileId === 'master' ? '' : ui.fileId) : ui.chatSource;

  function library() {
    vault.sync();
    const files = ui.libraryTab === 'files';
    const add = files ? button('vault-add', 'Add files', 'plus', 'vault-primary') : button('new', 'New context file', 'plus', 'vault-primary');
    return `<section class="vault-page">${heading('Context library', 'Your files and knowledge, stored locally.', can('writeDocuments') ? add : '')}
      <nav class="vault-tabs" aria-label="Context library">
        <a href="#library"${files ? ' aria-current="page"' : ''}>Files</a>
        <a href="#library/context"${files ? '' : ' aria-current="page"'}>Context</a>
      </nav>
      <input type="file" id="vault-picker" multiple hidden>
      ${files ? vault.explorer() : `<div class="vault-context">${ui.libraryContext ? '' : contextLibrary()}${vault.extracted()}</div>`}
    </section>`;
  }

  function contextLibrary() {
    const masterEditor = can('writeDocuments') && state.docs.length > 0;
    return `${can('exportContext') ? `<section class="vault-master" aria-labelledby="master-title">
      ${icon('layers', 27)}<div><h2 id="master-title">Full context</h2><p>CONTEXT.md · ${plural(state.docs.length, 'document', 'documents')}</p></div>
      <div class="vault-master-actions">
        ${button('master', 'Open', 'file', 'vault-secondary', 'aria-label="Open full context"')}
        ${masterEditor ? iconButton('master-ai', 'sparkles', 'Edit full context with AI') : ''}
        ${iconButton('copy-master', 'copy', 'Copy full context')}${iconButton('download-master', 'download', 'Download full context')}
      </div>
    </section>` : ''}
    <section class="vault-context-section" aria-labelledby="files-title">
      <header><h2 id="files-title">Context documents</h2><span>${state.docs.length}</span></header>
      <div class="vault-context-tools">
        ${button('search', 'Search context', 'search', 'vault-secondary')}
        ${state.suggestions.length ? button('updates', `Review updates (${state.suggestions.length})`, 'sparkles', 'vault-secondary') : ''}
        <label class="select-control"><select id="sensitivity-filter" aria-label="Filter by sensitivity">${options([['all', 'All levels'], ...levelOptions()], ui.sensitivity)}</select>${icon('down', 13)}</label>
        <label class="select-control"><select id="sort" aria-label="Sort context files">${options([['workspace', 'File order'], ['updated', 'Last updated'], ['name', 'Name A–Z'], ['sensitivity', 'Sensitivity']], ui.sort)}</select>${icon('down', 13)}</label>
      </div>
      ${fileResults()}
      ${gateway && state.account ? `<div class="source-status">
        <span>${icon('clock', 14)}${state.checkedAt ? `Source review · ${ago(state.checkedAt).toLowerCase()}` : 'Source review pending'}</span>
        ${can('writeDocuments') ? actionLink('check-sources', 'Review sources') : ''}
      </div>` : ''}
    </section>`;
  }

  function folderTone(doc) {
    const palette = { business: 'ocean', product: 'iris', investors: 'copper', team: 'sage', brand: 'rose', operations: 'ink' };
    const accents = ['ocean', 'iris', 'copper', 'sage', 'rose', 'ink'];
    return Object.hasOwn(palette, doc.id) ? palette[doc.id] : accents[state.docs.indexOf(doc) % accents.length];
  }

  function fileResults() {
    const docs = state.docs.filter(doc => ui.sensitivity === 'all' || doc.level === ui.sensitivity);
    if (ui.sort === 'updated') docs.sort((a, b) => b.updated.localeCompare(a.updated));
    if (ui.sort === 'name') docs.sort((a, b) => a.title.localeCompare(b.title, 'en'));
    if (ui.sort === 'sensitivity') docs.sort((a, b) => api.levels.indexOf(a.level) - api.levels.indexOf(b.level));
    if (!docs.length) return '<p class="vault-empty">No context documents match these filters.</p>';
    return `<ul class="vault-context-list">${docs.map(doc => `<li>
      <a href="#file/${encodeURIComponent(doc.id)}">${icon('file', 22)}<span><strong>${e(doc.title)}</strong><small>${e(doc.name)}</small></span>
        <span class="vault-sensitivity">${e(levelLabels[doc.level])}</span>${icon('chevron', 16)}</a>
      <a class="vault-context-folder" href="${folderLink(doc.id)}" aria-label="${e(`Open ${doc.title} folder`)}" title="Open related files">${icon('folder', 20)}</a>
    </li>`).join('')}</ul>`;
  }

  const folderLink = id => `#folder/${encodeURIComponent(id)}`;
  const libraryBack = () => `<a class="file-back" href="#library/context">${icon('back', 15)} Context library</a>`;

  const folderMark = doc => `<span class="folder-picker-mark tone-${doc ? folderTone(doc) : 'ink'}" aria-hidden="true"><span class="cover-art"></span>${icon(doc ? 'folder' : 'layers', 17)}</span>`;

  function folderChoices({ legend, selected, full = false }) {
    const entry = doc => {
      const id = doc?.id ?? '';
      return `<label class="folder-option${doc ? '' : ' all-folders'}">
        <input class="sr-only" type="radio" name="folder" value="${e(id)}" required${id === selected ? ' checked' : ''}>
        <span class="folder-option-body">${folderMark(doc)}
          <span class="folder-option-name"><strong>${e(doc?.title || 'Full context')}</strong><small>${e(doc?.name || 'All context documents')}</small></span>
          <span class="folder-option-check" aria-hidden="true">${icon('check', 12)}</span>
        </span>
      </label>`;
    };
    return `<fieldset class="folder-picker"><legend>${legend}</legend><div class="folder-options">${full ? entry(null) : ''}${state.docs.map(entry).join('')}</div></fieldset>`;
  }

  function fileSize(bytes) {
    if (bytes < 1000) return `${bytes} B`;
    return bytes < 1_000_000 ? `${Math.round(bytes / 1000)} KB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
  }

  function folderPage() {
    const doc = docById(ui.folderId);
    if (!doc) return `${libraryBack()}${heading('Folder unavailable', 'Return to the library to choose another folder.')}`;
    const uploaded = ui.folder?.files || [];
    return `<section class="folder-page">
      ${libraryBack()}${heading(e(doc.title), e(doc.description || 'Context document and related files.'), can('writeDocuments') ? button('folder-upload', 'Upload files', 'plus', 'button primary') : '')}
      <section class="panel folder-files" aria-labelledby="folder-files-title">
        <header><h2 id="folder-files-title">Files</h2><span>Uploads on this device</span></header>
        <ul>
          <li><a class="folder-row" href="#file/${encodeURIComponent(doc.id)}"><span class="folder-file-icon">${icon('file', 19)}</span><span class="folder-file-name"><strong>${e(doc.name)}</strong><small>Context document</small></span>${icon('chevron', 16)}</a></li>
          ${uploaded.map(file => `<li><button type="button" class="folder-row" data-action="download-attachment" data-id="${e(file.id)}" data-folder="${e(doc.id)}" aria-label="${e(`Download ${file.name}`)}"><span class="folder-file-icon">${icon('attachment', 19)}</span><span class="folder-file-name"><strong>${e(file.name)}</strong><small>${fileSize(file.size)}</small></span>${icon('download', 17)}</button></li>`).join('')}
        </ul>
        ${ui.folder?.error ? `<p class="folder-note" role="alert">${e(ui.folder.error)} ${actionLink('retry-folder', 'Retry')}</p>` : !ui.folder?.files ? '<p class="folder-note" role="status">Loading uploads…</p>' : ''}
      </section>
    </section>`;
  }

  async function loadFolder(id) {
    if (!historyKey || !docById(id)) return;
    const view = { key: historyKey, id, files: null };
    ui.folder = view;
    try {
      view.files = await attachments.list(view.key, id);
    } catch (error) {
      view.error = error.message;
    }
    if (ui.page === 'folder' && ui.folder === view && historyKey === view.key) render();
  }

  function currentChat() {
    const scope = chatScope();
    if (ui.page !== 'home') return chats.active(history, scope);
    const id = ui.homeThreads.get(scope);
    return history.threads.find(thread => thread.id === id && thread.scope === scope);
  }

  function home() {
    return chatPage(false);
  }

  function starterActions() {
    const items = [
      ['product', 'Product goals', 'What are our current product goals?', 'cube'],
      ['business', 'Business model', 'What is our business model?', 'briefcase'],
      ['team', 'Team roles', 'Who owns what on the team?', 'users']
    ];
    const available = items.filter(([id]) => state.docs.some(doc => doc.id === id));
    return available.length ? `<div class="starter-actions" aria-label="Suggested questions">${available.map(([, title, prompt, glyph]) =>
      button('starter-question', title, glyph, 'starter-question', `data-value="${e(prompt)}"`)
    ).join('')}</div>` : '';
  }

  function evidenceForChat() {
    return ui.evidence?.thread === currentChat()?.id ? ui.evidence : null;
  }

  function evidencePanel(evidence, file) {
    if (!evidence || !evidence.sections.length) return '';
    const sections = evidence.sections;
    return `<details class="evidence-panel ${evidence.active ? 'context-in-use' : 'context-settled'}">
      <summary>${icon('sparkles', 15)} ${evidence.active ? 'Context in use' : 'Context used'} · ${evidence.whole ? 'full file' : plural(sections.length, 'section', 'sections')}</summary>
      <div>${sections.map(piece => `<blockquote><strong>${e(piece.name)} · ${e(piece.heading)}</strong>${file ? '' : `<mark class="context-mark">${e(piece.text)}</mark>`}</blockquote>`).join('')}</div>
    </details>`;
  }

  const attachmentFolderName = id => docById(id)?.title || 'Inbox';

  function messageAttachments(files) {
    if (!Array.isArray(files) || !files.length) return '';
    const visible = files.filter(file => file && typeof file.id === 'string');
    return visible.length ? `<div class="message-attachments">${visible.map(file => button('download-attachment', e(file.name), 'attachment', 'source-pill', `data-folder="${e(file.folder)}" data-id="${e(file.id)}" title="Download attachment"`)).join('')}</div>` : '';
  }

  function chatPage(embedded = false, file = null) {
    const scope = chatScope();
    const thread = currentChat();
    const messages = thread?.messages ?? [];
    const finished = thread?.closedAt;
    const chatStarted = Boolean(messages.length);
    const mode = state.settings.runtime ? 'Local AI service' : 'Local context search';
    const scopeName = scope ? docById(scope)?.title || 'Folder unavailable' : 'Full context';
    const currentRequest = ui.busy && ui.busyThread === thread?.id;
    const proposal = file && ui.proposals.get(file.id);
    const flow = !embedded || messages.length || currentRequest || ui.chatError || proposal ? `<div class="chat-flow" id="chat-flow" role="log" aria-label="Chat history" aria-live="polite">
          ${messages.length ? messages.map((message, index) => `<div class="message ${message.role}">${message.role === 'assistant' ? `<div class="message-head"><span class="mini-brand">${icon('logo', 15)}</span><strong>${message.demo ? 'Context search' : 'Local assistant'}</strong></div>` : ''}
            ${messageAttachments(message.attachments)}
            <div class="message-text ${message.role === 'assistant' ? 'markdown' : ''}">${message.role === 'assistant' ? markdown(message.text) : e(message.text)}</div>
            ${message.role === 'assistant' && !file ? `<div class="chat-sources">
              ${message.sources?.map(source => source.original
                ? `<a href="${vault.contextLink(source.id)}" class="source-pill">${icon('file', 17)}${e(source.name)}</a>`
                : button('open', e(source.name), 'file', 'source-pill', `data-id="${e(source.id)}"`)).join('') || ''}
              ${button('copy-answer', 'Copy answer', 'copy', 'source-pill', `data-value="${index}"`)}
            </div>` : ''}
          </div>`).join('') : embedded ? '' : ``}
          ${currentRequest ? `<div class="message assistant working">${e(ui.busyLabel || 'Finding relevant context…')}</div>` : ''}
          ${ui.chatError ? `<div class="inline-error" role="alert">${e(ui.chatError)}</div>` : ''}
          ${proposal ? `<div class="proposal-callout">${icon('edit', 17)}<span>Edit proposal ready</span>${button('review-file-edit', 'Review proposal', 'eye')}</div>` : ''}
        </div>` : '';
    const contextControl = file
      ? `<span class="context-chip pinned" title="${e(file.name)}">${icon('lock', 14)} <span>${file.id === 'master' ? 'Full context' : e(file.title)}</span></span>`
      : `<button class="context-chip context-picker" type="button" id="chat-source" data-action="chat-context" aria-label="${e(`Chat context: ${scopeName}`)}" aria-haspopup="dialog"${ui.busy || ui.voice || ui.voicePending ? ' disabled' : ''}>${icon(scope ? 'folder' : 'layers', 16)}<span>${e(scopeName)}</span>${icon('down', 13)}</button>`;
    const canAttach = can('writeDocuments') && Boolean(historyKey) && (!scope || docById(scope));
    const pending = ui.chatAttachments.length ? `<ul class="composer-attachments" aria-label="Attached files">${ui.chatAttachments.map(file => `<li>
      ${icon('attachment', 15)}<span><strong title="${e(file.name)}">${e(file.name)}</strong><small>${e(attachmentFolderName(file.folder))}</small></span>
      <button type="button" data-action="detach-file" data-id="${e(file.id)}" aria-label="${e(`Remove ${file.name} from this message`)}" title="Remove from message">${icon('close', 13)}</button>
    </li>`).join('')}</ul>` : '';
    const composer = finished ? `<div class="finished-chat">
      <span>${icon('check', 15)} Chat closed</span>
      ${button('capture-thread', 'Add to context', 'layers', 'button secondary', `data-id="${e(thread.id)}"`)}
      ${button('new-chat', 'New chat', 'plus', 'button secondary')}
    </div>` : `<div class="composer-area">
          <form class="composer" id="chat-form">
            ${pending}
            <label class="sr-only" for="chat-input">Message</label><textarea id="chat-input" rows="2" placeholder="Ask anything"></textarea>
            <div class="composer-tools">
              <div class="composer-context">${canAttach ? `<button type="button" class="icon-button add-attachment" data-action="chat-upload" aria-label="Attach files" title="Attach files"${ui.busy ? ' disabled' : ''}>${icon('plus', 18)}</button>` : ''}${contextControl}${file && can('writeDocuments') ? `<button class="context-chip edit-intent" type="button" data-action="toggle-chat-edit" aria-pressed="${ui.editMode}"${ui.busy ? ' disabled' : ''} aria-label="Suggest an edit" title="Suggest an edit">${icon('sparkles', 15)} <span>Edit</span></button>` : ''}</div>
              <div><span class="voice-label" id="voice-label">${ui.voice ? 'Recording' : ui.voicePending ? 'Preparing microphone…' : ''}</span>
                ${embedded && messages.length ? iconButton('new-chat', 'chat', 'New chat in this context') : ''}
                ${iconButton('voice', ui.voice ? 'square' : 'micro', ui.voice ? 'Stop recording' : 'Dictate locally', ui.voice ? 'recording' : '')}
                <button class="button primary send" ${ui.busy ? 'disabled' : ''} type="submit" aria-label="Send message">${icon('send', 21)}</button>
              </div>
            </div>
          </form>
        </div>`;
    const evidence = evidencePanel(evidenceForChat(), file);
    const sessionActions = messages.length && !finished ? `<div class="session-actions">
      ${button('capture-thread', 'Add to context', 'layers', 'button secondary', `data-id="${e(thread.id)}"`)}
      ${button('finish-thread', 'Close chat', 'check', 'button secondary', `data-id="${e(thread.id)}"`)}
    </div>` : '';
    if (!embedded) {
      return `<section class="start-page ${chatStarted ? 'has-conversation' : 'start-welcome'}" aria-label="Local chat">
        ${chatStarted ? `<header class="conversation-header"><div><a href="#home" data-action="fresh-home">Context Control</a><span>${e(thread.title || 'Chat')}</span></div>
          ${button('new-chat', 'New chat', 'plus', 'conversation-new')}</header>` : `<div class="start-heading">
          <h1>Context Control</h1>
          <p>Ask questions about your team’s knowledge in a private, local chat.</p>
        </div>`}
        <div class="chat-frame start-frame">
          ${chatStarted ? `<div class="start-transcript">${evidence}${flow}</div><div class="start-dock">${composer}${sessionActions}</div>` : `
            ${ui.chatError ? `<p class="inline-error" role="alert">${e(ui.chatError)}</p>` : ''}
            ${composer}
            ${starterActions()}
            <div class="start-mode">${icon('lock', 13)} ${mode}</div>
          `}
        </div>
      </section>`;
    }
    return `<section class="chat-page inline-chat file-chat" aria-label="Local chat">
      <div class="inline-chat-head"><h2>File chat</h2><div><span class="chat-mode">${icon('lock', 14)} ${mode}</span></div></div>
      <div class="chat-frame">${composer}${sessionActions}${evidence}${flow}</div>
    </section>`;
  }

  function startEvidence(thread, sections, whole = false) {
    const evidence = { thread: thread.id, active: true, sections, whole };
    ui.evidence = evidence;
    return evidence;
  }

  function repaintChat(reveal = false) {
    if (!inChatArea()) return;
    render();
    if (!reveal) return;
    const reader = $('.reader-content');
    const match = reader?.querySelector('.context-mark');
    if (reader && match) {
      const frame = reader.getBoundingClientRect();
      const location = match.getBoundingClientRect();
      if (location.top < frame.top || location.bottom > frame.bottom) reader.scrollTop += location.top - frame.top - 28;
    }
  }

  function reviewFileEdit() {
    const file = activeFile();
    const proposal = file && ui.proposals.get(file.id);
    if (!proposal) return;
    const stale = file.content !== proposal.before || (file.version || file.updated) !== proposal.version;
    modal('file-proposal', 'Review edit proposal', e(file.name), `
      ${stale ? '<p class="notice">The file has changed since this proposal. Ask for the edit again.</p>' : ''}
      <div class="compare"><div><h3>Current</h3><pre>${e(proposal.before)}</pre></div><div><h3>Proposal</h3><pre>${e(proposal.after)}</pre></div></div>
      <p class="form-error" id="proposal-error" role="alert" hidden></p>`,
      `${button('close', 'Close')}${button('dismiss-file-edit', 'Discard proposal')}<span class="spacer"></span>${button('apply-file-edit', 'Save edit', 'check', 'button primary', stale ? 'disabled' : '')}`);
  }

  function historyRows() {
    const query = (ui.historyQuery || '').trim().toLocaleLowerCase('en');
    const threads = history.threads.filter(thread => thread.messages.length && (!query ||
      [thread.title, thread.name, ...thread.messages.map(message => message.text)].join(' ').toLocaleLowerCase('en').includes(query)
    )).sort((a, b) => b.updated.localeCompare(a.updated));
    if (!threads.length) return `<div class="empty">${query ? 'No chats match your search.' : 'Conversations appear here after your first message.'}</div>`;
    return threads.map(thread => {
      const name = thread.name || (thread.scope ? docById(thread.scope)?.name || thread.scope : 'Full context');
      const last = thread.messages.at(-1);
      const status = thread.captured?.length ? 'Saved' : thread.captureError ? 'Add to context pending' : thread.closedAt ? 'Closed' : 'Open';
      return `<article class="history-row">
        <button type="button" class="history-open" data-action="open-thread" data-id="${e(thread.id)}">
          ${fileIcon({ icon: 'chat', color: thread.scope ? 'blue' : 'purple' }, 18)}
          <span><strong>${e(thread.title || 'Chat')}</strong><small>${e(name)} · ${stamp(thread.updated)} · ${e(status)}</small><span>${e(last.text.replace(/\s+/g, ' ').slice(0, 124))}</span></span>
        </button>
        ${can('writeDocuments') ? button('capture-thread', 'Add to context', 'layers', 'button secondary', `data-id="${e(thread.id)}"`) : ''}
      </article>`;
    }).join('');
  }

  function historyPage() {
    const canAutomate = Boolean(state.settings.runtime) && can('writeDocuments');
    return `${heading('Chat history', 'Reopen earlier chats and save relevant notes to your library.')}
      <section class="panel history-prefs">
        <div><h2>Save notes when a chat closes</h2><p>${canAutomate ? 'The local AI service summarises relevant information and adds it to the matching Markdown files.' : 'Automatic capture requires a local AI service and permission to edit files.'}</p></div>
        <button class="switch" type="button" role="switch" aria-label="Automatically save notes from closed chats" aria-checked="${history.automatic}" data-action="automatic-capture" ${!canAutomate && !history.automatic ? 'disabled' : ''}><span></span></button>
      </section>
      <section class="panel history-list">
        <div class="history-list-head"><h2>Conversations</h2><label class="search-field">${icon('search', 16)}<input id="history-query" type="search" placeholder="Search chats" aria-label="Search chats" value="${e(ui.historyQuery || '')}"></label></div>
        <div id="history-results" aria-live="polite">${historyRows()}</div>
      </section>`;
  }

  function captureModal() {
    const capture = ui.capture;
    if (!capture) return;
    const { thread, targets, target, proposals } = capture;
    const configured = Boolean(state.settings.runtime) && thread.messages.some(message => !originalDependencies(message).length);
    const proposed = Array.isArray(proposals);
    const multiple = targets.length > 1;
    const source = thread.scope ? (targets[0] ? `File chat · ${targets[0].name}` : 'File chat') : 'Full context';
    const fields = !targets.length ? '<p class="notice">The destination file for this chat is unavailable.</p>' : proposed
      ? proposals.length ? proposals.map(entry => `<label>${e(targets.find(doc => doc.id === entry.docId)?.name || '')}<textarea name="summary:${e(entry.docId)}" rows="5">${e(entry.markdown)}</textarea></label>`).join('')
        : '<p class="notice">The local service found no lasting information to save.</p>'
      : `${multiple ? `<label>Destination file<select id="capture-target" name="target">${options([['', configured ? 'Pick files automatically' : 'Choose a file'], ...targets.map(doc => [doc.id, doc.name])], target)}</select></label>` :
        `<input name="target" type="hidden" value="${e(targets[0].id)}"><p class="notice">${icon('lock', 15)} ${e(targets[0].name)}</p>`}
        <label>Context note<textarea name="manual:summary" rows="5" placeholder="What decision or detail should be saved?"></textarea></label>`;
    modal('chat-capture', 'Add chat to context', e(source), `
      <form id="capture-form" class="form">
        <p class="dialog-intro">${e(thread.title || 'Chat')} · ${plural(thread.messages.length, 'Message', 'messages')}</p>
        ${fields}
        <p class="form-error" role="alert" hidden></p>
      </form>`, `${button('close', 'Close')}<span class="spacer"></span>
      ${configured && targets.length && !proposed ? button('capture-summarize', 'Summarise with AI', 'sparkles', 'button secondary') : ''}
      ${targets.length && (!proposed || proposals.length) ? `<button class="button primary" form="capture-form" type="submit">${icon('check', 17)} Save to Markdown</button>` : ''}`);
  }

  async function applyCapture(thread, proposals, key) {
    if (key !== historyKey || !can('writeDocuments')) throw new Error('The workspace is no longer available.');
    const client = gateway;
    const originalTargets = chats.allowedTargets(thread, state.docs);
    const selected = new Set(proposals.map(item => item.docId));
    const targets = originalTargets.filter(doc => selected.has(doc.id));
    if (targets.length !== selected.size) throw new Error('A destination file is unavailable for this chat.');
    const latest = !client ? api.load() : null;
    const documents = client ? await Promise.all(targets.map(doc => client.document(doc.id))) : latest.docs.filter(doc => selected.has(doc.id));
    if (key !== historyKey || client !== gateway) throw new Error('The workspace is no longer available.');
    const additions = chats.additions(thread, documents, proposals);
    if (additions.length) {
      if (client && additions.length === 1) {
        const { id, version, content } = additions[0];
        const doc = documents.find(candidate => candidate.id === id);
        const updated = await client.saveDocument({ id, version, content, title: doc.title, description: doc.description, level: doc.level });
        if (key === historyKey && ui.fileId === id) ui.file = updated;
      } else if (client) {
        await client.saveCollection(additions);
      } else {
        const contents = new Map(additions.map(item => [item.id, item.content]));
        const updated = api.now();
        latest.docs = latest.docs.map(doc => contents.has(doc.id) ? { ...doc, content: contents.get(doc.id), updated } : doc);
        api.save(latest);
        demo.docs = latest.docs;
        if (activeFile()?.id && activeFile().id !== 'master') ui.file = docById(activeFile().id);
      }
    }
    if (key !== historyKey || client !== gateway) return 0;
    thread.captured = [...new Set([...(thread.captured || []), ...proposals.map(item => item.docId)])];
    thread.captureError = '';
    rememberChats();
    if (client && additions.length) await refreshWorkspace(false);
    if (ui.fileId && additions.some(item => item.id === ui.fileId || ui.fileId === 'master')) await loadFile(ui.fileId);
    return additions.length;
  }

  function finishThread(thread) {
    if (!thread.messages.length || thread.closedAt) return;
    thread.closedAt = api.now();
    rememberChats();
    if (history.automatic && can('writeDocuments') && !thread.messages.some(message => originalDependencies(message).length)) {
      const key = historyKey;
      const runtime = state.settings.runtime;
      const targets = chats.allowedTargets(thread, state.docs);
      void (async () => {
        try {
          if (!runtime) throw new Error('Set up a local AI service to continue.');
          const proposals = await chats.summarize(runtime, thread, targets);
          if (key !== historyKey) return;
          const count = proposals.length ? await applyCapture(thread, proposals, key) : 0;
          if (key !== historyKey) return;
          render();
          toast(count ? `Automatically saved to ${plural(count, 'Markdown file', 'Markdown files')}.` : 'No new context notes to save.');
        } catch (error) {
          if (key !== historyKey) return;
          thread.captureError = error.message;
          rememberChats();
          render();
          toast(`Add to context pending. ${error.message}`);
        }
      })();
    }
  }

  function dashboard() {
    const days = Number(ui.dateRange);
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const day = (offset) => {
      const date = new Date(today);
      date.setDate(date.getDate() + offset);
      return date;
    };
    const start = day(1 - days);
    const tomorrow = day(1);
    const recent = state.audit.filter(entry => {
      const date = new Date(entry.date);
      return date >= start && date < tomorrow;
    });
    const actors = [...new Set(recent.map(entry => entry.actor).filter(actor => actor && actor !== '—'))].sort();
    const approved = recent.filter(entry => ['allowed', 'approved'].includes(entry.status));
    const pending = recent.filter(entry => entry.status === 'pending');
    const withheld = recent.reduce((sum, entry) => sum + entry.withheldCount, 0);
    const filtered = recent.filter(entry => (ui.auditStatus === 'all' || entry.status === ui.auditStatus)
      && (ui.auditAgent === 'all' || entry.agentId === ui.auditAgent)
      && (ui.auditActor === 'all' || entry.actor === ui.auditActor));
    const metrics = [
      ['MCP requests', recent.length, 'pulse', 'purple', 'Logged requests'],
      ['Approved', approved.length, 'check', 'green', 'Automatic or manual'],
      ['Withheld', withheld, 'shield', 'blue', 'Sections kept private'],
      ['Awaiting approval', pending.length, 'clock', 'peach', 'Requests to review']
    ];
    const intervals = Array.from({ length: days }, (_, index) => {
      const from = day(1 - days + index);
      const to = day(2 - days + index);
      return recent.filter(entry => new Date(entry.date) >= from && new Date(entry.date) < to).length;
    });
    const top = Math.max(4, ...intervals);
    const graphHeight = 110;
    const step = 500 / intervals.length;
    const bars = intervals.map((count, index) => {
      const height = Math.max(2, count * graphHeight / top);
      const x = index * step + step * .2 + 1;
      const date = day(1 - days + index);
      const dateLabel = new Intl.DateTimeFormat('en-US', { weekday: 'short' }).format(date);
      const dateText = new Intl.DateTimeFormat('en-US', { day: 'numeric', month: 'long' }).format(date);
      return `<rect x="${x}" y="${graphHeight - height + 4}" width="${Math.min(step * .6, 58)}" height="${height}" rx="3" class="${index === days - 1 ? 'peak' : ''}"><title>${dateText} · ${plural(count, 'Request', 'requests')}</title></rect>${(days <= 7 || index % 5 === 0 || index === days - 1) ? `<text x="${x + Math.min(step * .6, 58) / 2}" y="137" text-anchor="middle">${days <= 7 ? dateLabel : date.getDate() + '.'}</text>` : ''}`;
    }).join('');
    return `${heading('MCP dashboard', 'See what your agents request and what they receive.', gateway ? button('reload-workspace', 'Refresh', 'clock') : button('simulate', 'Test request', 'pulse', 'button primary'))}
      <div class="dashboard-top"><span class="soft-label">${icon(gateway ? 'pulse' : 'info', 16)} ${gateway ? (ui.checked ? `Updated ${stamp(ui.checked)}` : 'MCP activity') : 'Simulated MCP activity'}</span><label class="select-control">${icon('calendar', 16)}<select id="date-range" aria-label="Date range">${options([['7', 'Last 7 days'], ['30', 'Last 30 days']], ui.dateRange)}</select>${icon('down', 13)}</label></div>
      <div class="metrics">${metrics.map(([label, value, glyph, color, note]) => `<article class="panel metric"><div><span>${label}</span>${fileIcon({ icon: glyph, color }, 18)}</div><strong>${new Intl.NumberFormat('en-US').format(value)}</strong><small>${note}</small></article>`).join('')}</div>
      <div class="dashboard-panels">
        <section class="panel chart-panel"><h2>Request history</h2><p>MCP requests per day over this period.</p>
          <svg class="chart" viewBox="0 0 502 144" role="img" aria-label="Request history · ${intervals.join(', ')} requests per day">${[4, 40, 77, 114].map(y => `<path d="M0 ${y}H502"></path>`).join('')}${bars}</svg>
        </section>
        <section class="panel policy-panel"><div class="policy-title">${fileIcon({ color: 'purple', icon: 'shield' }, 19)}<h2>Sharing policy</h2></div><p>Relevant sections up to the selected level are shared automatically. Higher levels require approval.</p>
          <div class="policy-options" aria-label="Maximum level for automatic sharing">${levelOptions().map(([level, label]) => `<button type="button" data-action="policy" data-value="${level}" aria-pressed="${level === state.threshold}"${can('managePolicy') && !ui.workspaceError ? '' : ' disabled'}>${level === state.threshold ? icon('check', 14) : ''}${label}</button>`).join('')}</div>
          <small>${state.threshold === 'high' ? 'All three levels are shared automatically.' : `Approval is required for ${levelLabels[api.levels[api.levels.indexOf(state.threshold) + 1]]}.`}</small>
        </section>
      </div>
      <section class="panel audit-panel">
        <div class="audit-heading"><div><h2>MCP activity</h2><p>Request details, agents and decisions.</p></div><div class="audit-filters">
          <label class="select-control"><select id="audit-agent" aria-label="Filter by agent">${options([['all', 'All agents'], ...state.agents.map(agent => [agent.id, agent.name]), ['unknown', 'Unknown agent']], ui.auditAgent)}</select>${icon('down', 13)}</label>
          <label class="select-control"><select id="audit-actor" aria-label="Filter by person">${options([['all', 'All people'], ...actors.map(name => [name, name])], ui.auditActor)}</select>${icon('down', 13)}</label>
          <label class="select-control">${icon('filter', 15)}<select id="audit-status" aria-label="Filter by status">${options([['all', 'All statuses'], ...Object.entries(statusLabels)], ui.auditStatus)}</select>${icon('down', 13)}</label>
        </div></div>
        <div class="table-scroll"><table><thead><tr><th>Request</th><th>Agent / person</th><th>Status</th><th>Time</th><th><span class="sr-only">Details</span></th></tr></thead><tbody>
          ${filtered.length ? filtered.map(entry => `<tr>
            <td><button type="button" class="log-link" data-action="audit" data-id="${e(entry.id)}">${e(entry.prompt)}</button><small>${plural(entry.sharedCount ?? entry.shared.length, 'section shared', 'sections shared')} · ${plural(entry.withheldCount, 'withheld', 'withheld')}</small></td>
            <td>${e(entry.agent)}<small>${e(entry.actor)}</small></td>
            <td><span class="badge audit-badge ${entry.status}"><span></span>${statusLabels[entry.status]}</span></td><td class="date-cell">${stamp(entry.date)}</td><td>${button('audit', '<span class="sr-only">Open details</span>', 'chevron', 'icon-button', `data-id="${e(entry.id)}"`)}</td>
          </tr>`).join('') : '<tr><td colspan="5" class="empty">No requests match these filters.</td></tr>'}
        </tbody></table></div>
      </section>`;
  }

  function connections() {
    return `${heading('Connections', 'Manage MCP access for your team’s assistants.')}
      <div class="connection-grid">${state.agents.map((agent) => `<section class="panel connector">
        <div class="connector-top">${fileIcon({ icon: agent.id === 'claude' ? 'sparkles' : 'chat', color: agent.color })}<span class="badge ${agent.enabled ? 'low' : 'neutral'}"><span></span>${agent.enabled ? (gateway ? 'Access active' : 'Testing enabled') : (gateway ? 'Access paused' : 'Testing paused')}</span></div>
        <h2>${e(agent.name)}</h2><p>${gateway ? (agent.lastSeenAt ? `Last request ${stamp(agent.lastSeenAt)}` : 'No requests have been recorded for this client.') : 'Test this client’s requests on the dashboard.'}</p>
        ${button('connection', 'View setup', 'plug', 'button secondary', `data-id="${e(agent.id)}"`)}
      </section>`).join('')}</div>
      <section class="panel endpoint"><div>${fileIcon({ icon: 'link', color: 'purple' })}<div><h2>MCP endpoint</h2><p>${state.settings.mcp ? e(state.settings.mcp) : 'This workspace has no MCP endpoint yet.'}</p></div></div>${state.settings.mcp ? button('copy-endpoint', 'Copy endpoint', 'copy') : gateway ? '' : button('settings', 'Configure', 'settings')}</section>`;
  }

  function render(focus = false) {
    const previousReader = $('.reader-content');
    const readerOffset = previousReader?.dataset.document === ui.fileId ? previousReader.scrollTop : 0;
    $('#shell').classList.toggle('library-shell', ui.page === 'library');
    navigation();
    const workspaceNotice = ui.workspaceError ? `<div class="workspace-notice" role="status"><span>${icon('info', 18)} ${e(ui.workspaceError)}${ui.checked ? ` · Updated ${stamp(ui.checked)}` : ''}</span>${actionLink('reload-workspace', 'Reload')}</div>` : '';
    const restricted = ui.page === 'dashboard' && !can('viewActivity');
    const clearWorkspace = gateway && !state.account;
    main.innerHTML = workspaceNotice + (clearWorkspace
      ? `${heading('Local workspace', ui.reading ? 'Loading workspace …' : 'Check the connection in workspace settings.', button('settings', 'Settings', 'settings'))}`
      : restricted
        ? heading('MCP dashboard', 'Your role cannot view MCP activity.')
        : { home, library, history: historyPage, dashboard, connections, file: filePage, folder: folderPage }[ui.page]());
    main.classList.toggle('main-library', ui.page === 'library' && !clearWorkspace);
    vault.hydrate();
    main.classList.toggle('main-start', ui.page === 'home' && !clearWorkspace);
    showChatDraft();
    document.title = ui.page === 'home' ? 'Context Control' : `${activeFile()?.title || docById(ui.folderId)?.title || pages[ui.page]} · Context Control`;
    const reader = $('.reader-content');
    if (reader) reader.scrollTop = readerOffset;
    if (focus) main.focus({ preventScroll: true });
    if (inChatArea()) scrollChat();
  }

  function resizeChatPrompt(input) {
    if (!input) return;
    input.style.height = 'auto';
    input.style.height = `${input.scrollHeight}px`;
  }

  function showChatDraft() {
    const input = $('#chat-input');
    if (!input) return;
    input.value = ui.chatDraft;
    resizeChatPrompt(input);
    return input;
  }

  function scrollChat() {
    const flow = $('#chat-flow');
    if (flow) flow.scrollTop = flow.scrollHeight;
  }

  function route() {
    const hash = location.hash.slice(1);
    if (hash === 'main') return;
    const [kind, encoded, original] = hash.split('/');
    const libraryContext = kind === 'library' && encoded === 'context';
    let originalId = '';
    if (libraryContext && original) {
      try { originalId = decodeURIComponent(original); } catch { originalId = ''; }
    }
    let id = '';
    if (encoded && (kind === 'file' || kind === 'folder')) {
      try { id = decodeURIComponent(encoded); } catch { id = ''; }
    }
    const next = libraryContext ? 'library' : id ? kind : !['file', 'folder'].includes(hash) && Object.hasOwn(pages, hash) ? hash : 'home';
    const libraryTab = libraryContext ? 'context' : 'files';
    const moved = next !== ui.page || (next === 'library' && (ui.libraryTab !== libraryTab || ui.libraryContext !== originalId)) || (next === 'file' && id !== ui.fileId) || (next === 'folder' && id !== ui.folderId);
    if (moved) {
      stopVoice(true);
      ui.chatDraft = '';
      ui.chatAttachments = [];
      ui.chatError = '';
      ui.editMode = false;
    }
    ui.page = next;
    ui.libraryTab = libraryTab;
    ui.libraryContext = originalId;
    setMenu(false);
    ui.fileId = next === 'file' ? id : '';
    ui.folderId = next === 'folder' ? id : '';
    ui.folder = null;
    ui.resourceRequest += 1;
    if (dialog.open) dialog.close();
    if (ui.fileId) loadFile(ui.fileId);
    else {
      fileRequest += 1;
      ui.file = null;
      render(moved);
      if (next === 'library') void vault.refresh();
      if (ui.folderId) loadFolder(ui.folderId);
    }
    if (moved) window.scrollTo(0, 0);
  }

  let toastTimer;
  function toast(text) {
    const node = toastNode;
    (dialog.open ? dialog : document.body).append(node);
    clearTimeout(toastTimer);
    node.innerHTML = `${icon('info', 18)}<span>${e(text)}</span>`;
    node.classList.add('visible');
    toastTimer = setTimeout(() => node.classList.remove('visible'), 3400);
  }

  async function copy(text, notification = 'Copied to clipboard.') {
    try {
      if (!navigator.clipboard?.writeText) throw new Error();
      await navigator.clipboard.writeText(text);
    } catch {
      const field = document.createElement('textarea');
      field.value = text;
      field.className = 'sr-only';
      (dialog.open ? dialog : document.body).append(field);
      field.select();
      const success = document.execCommand('copy');
      field.remove();
      if (!success) { toast('The clipboard is unavailable in this browser.'); return; }
    }
    toast(notification);
  }

  function download(content, name) {
    const binary = content instanceof Blob;
    const url = URL.createObjectURL(new Blob([content], { type: binary ? 'application/octet-stream' : 'text/markdown;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function modal(kind, title, detail, body, footer = '', heroIcon = '') {
    ui.modal = kind;
    dialog.className = ['document', 'audit', 'suggestion', 'collection', 'collection-review', 'file-proposal'].includes(kind) ? 'wide-dialog'
      : ['chat-context', 'upload'].includes(kind) ? 'folder-dialog' : '';
    dialog.innerHTML = `<div class="dialog-top">
      <div class="dialog-heading">${heroIcon}<div><h2 id="dialog-title">${e(title)}</h2>${detail ? `<p>${detail}</p>` : ''}</div></div>
      ${iconButton('close', 'close', 'Close')}
    </div><div class="dialog-body">${body}</div>${footer ? `<div class="dialog-footer">${footer}</div>` : ''}`;
    if (!dialog.open) dialog.showModal();
    $('.dialog-body', dialog).scrollTop = 0;
  }

  function chooseChatContext() {
    if (ui.page !== 'home' || ui.busy || ui.voice || ui.voicePending) return;
    const selected = docById(ui.chatSource)?.id || '';
    modal('chat-context', 'Chat context', 'Choose what this chat can use.', `
      <form id="chat-context-form">
        ${folderChoices({ legend: 'Available context', selected, full: true })}
        <p class="form-error" role="alert" hidden></p>
      </form>`, `<button class="button primary" form="chat-context-form" type="submit">Use this context</button>`);
    $('input[name="folder"]:checked', dialog)?.focus();
  }

  function newDocument() {
    ui.document = null;
    modal('new', 'New context file', 'Create a context file or import Markdown.', `
      <form id="new-form" class="form">
        <div class="form-row"><label>Title<input name="title" autocomplete="off" placeholder="e.g. Sales" maxlength="70" required autofocus></label><label>Sensitivity<select name="level">${options(levelOptions(), 'medium')}</select></label></div>
        <label>Description<input name="description" placeholder="What is this file about?" maxlength="130"></label>
        <label>Markdown<textarea name="content" rows="7" placeholder="# Sales"></textarea></label>
        <label class="upload-button">${icon('upload', 17)} Import Markdown<input type="file" id="import-file" accept=".md,.markdown,.txt,text/markdown,text/plain"></label>
        <p class="form-error" role="alert" hidden></p>
      </form>`, `${button('close', 'Cancel', '', 'button secondary')}<button class="button primary" form="new-form" type="submit">${icon('plus', 17)} Create file</button>`, fileIcon({ color: 'purple', icon: 'plus' }));
  }

  const originalDependencies = message => [
    ...(Array.isArray(message.fileSources) ? message.fileSources : []),
    ...(Array.isArray(message.attachments) ? message.attachments.map(file => file?.id).filter(Boolean) : [])
  ];

  async function indexFiles(key, files) {
    try {
      for (const file of files) await attachments.process(key, file.id);
      if (key === historyKey && ui.page === 'library') await vault.refresh();
    } catch (error) {
      if (key === historyKey) toast(error.message);
    }
  }

  async function resumeFileIndex(key) {
    if (!key || !can('writeDocuments')) return;
    try {
      const files = await attachments.list(key);
      const pending = files.filter(file => !file.trashed && file.status === 'queued');
      if (pending.length) await indexFiles(key, pending);
    } catch {
      // The library reports storage errors when opened.
    }
  }

  async function dropOnHome(files) {
    if (!can('writeDocuments') || !historyKey) return;
    const key = historyKey;
    const folder = docById(chatScope())?.id || attachments.inbox;
    try {
      const stored = await attachments.store(key, folder, files);
      if (key === historyKey && ui.page === 'home') {
        const room = Math.max(0, attachments.batchLimit - ui.chatAttachments.length);
        const added = !ui.busy && !currentChat()?.closedAt && chatScope() === folder ? stored.slice(0, room) : [];
        ui.chatAttachments.push(...added);
        render();
        toast(`${plural(stored.length, 'file', 'files')} saved to ${attachmentFolderName(folder)}${added.length ? ` · ${added.length} attached` : ''}.`);
      }
      void indexFiles(key, stored);
    } catch (error) {
      if (key === historyKey) toast(error.message);
    }
  }

  function uploadFiles(intoChat) {
    if (!can('writeDocuments') || !historyKey || (intoChat && ui.busy)) return;
    const scope = intoChat ? chatScope() : ui.folderId;
    const folder = scope ? docById(scope) : null;
    if (scope && !folder) return;
    if (intoChat && ui.chatAttachments.length >= attachments.batchLimit) {
      toast(`You can attach up to ${attachments.batchLimit} files to a message.`);
      return;
    }
    ui.upload = { key: historyKey, intoChat, scope, page: ui.page };
    const title = intoChat ? 'Attach files' : 'Upload files';
    modal('upload', title, 'Uploads stay on this device.', `
      <form id="upload-form" class="attachment-form">
        ${folder ? `<div class="upload-destination">${folderMark(folder)}<div><small>Save to</small><strong>${e(folder.title)}</strong></div><span class="destination-lock">${icon('lock', 15)}</span></div>` : `<label class="upload-target">Save to<select name="folder">${options([['', 'Inbox'], ...state.docs.map(doc => [doc.id, doc.title])], '')}</select></label>`}
        <label class="attachment-file-control">
          <input class="sr-only" type="file" name="files" multiple required${folder ? ' autofocus' : ''}>
          <span class="attachment-file-tile"><span class="attachment-file-icon">${icon('upload', 20)}</span><span><strong>Choose files</strong><small>Up to ${attachments.batchLimit} files · 25 MB each</small></span>${icon('plus', 17)}</span>
        </label>
        <ul class="upload-selection" aria-label="Selected files" hidden></ul>
        ${intoChat ? '<p class="upload-hint">Indexed files can be used in local chat.</p>' : ''}
        <p class="form-error" role="alert" hidden></p>
      </form>`, `${button('close', 'Cancel')}<button class="button primary" form="upload-form" type="submit">${icon('upload', 17)} ${intoChat ? 'Upload and attach' : 'Upload files'}</button>`);
  }

  let fileRequest = 0;

  function openDocument(id) {
    if (!id || (id === 'master' && gateway && state.account && !can('exportContext'))) return;
    const hash = `#file/${encodeURIComponent(id)}`;
    if (dialog.open) dialog.close();
    if (location.hash === hash) loadFile(id);
    else location.hash = hash;
  }

  async function loadFile(id) {
    const request = ++fileRequest;
    const client = gateway;
    const person = state.account?.person.id;
    ui.file = null;
    ui.fileError = '';
    ui.fileView = 'preview';
    render();
    try {
      const file = id === 'master'
        ? { id, title: 'Full context', name: 'CONTEXT.md', level: api.sensitivity(state.docs), icon: 'layers', color: 'blue', content: client ? await client.exportContext() : api.wholeContext(state.docs) }
        : client ? await client.document(id) : docById(id);
      if (!file) throw new Error('This context file is unavailable.');
      if (request === fileRequest && client === gateway && (!person || person === state.account?.person.id)) ui.file = file;
    } catch (error) {
      if (request === fileRequest && client === gateway) ui.fileError = error.message;
    } finally {
      if (request === fileRequest && client === gateway && ui.fileId === id) render();
    }
  }

  function filePage() {
    const doc = activeFile();
    const folder = docById(ui.fileId);
    const back = folder ? `<a class="file-back" href="${folderLink(folder.id)}">${icon('back', 15)} ${e(folder.title)} folder</a>` : libraryBack();
    if (!doc) return `${back}<section class="panel reader-loading" role="status">${e(ui.fileError || 'Loading context file…')}</section>`;
    const master = doc.id === 'master';
    const evidence = evidenceForChat();
    const excerpts = evidence?.sections.filter(section => master || section.docId === doc.id) || [];
    const ranges = evidence?.whole && !master ? [{ start: 0, end: doc.content.length }] : documentTools.contextRanges(doc.content, excerpts);
    const reader = ui.fileView === 'raw'
      ? `<pre id="file-content" class="reader-raw">${documentTools.markText(doc.content.replace(/\r\n?/g, '\n'), 0, ranges)}</pre>`
      : `<article id="file-content" class="markdown reader-prose ${doc.content.split(/\r?\n/, 1)[0]?.trim() === `# ${doc.title}` ? 'duplicate-heading' : ''}">${markdown(doc.content, ranges)}</article>`;
    return `<section class="file-page" aria-label="${e(doc.name)}">
      ${back}
      <header class="reader-head">
        <div class="reader-identity">${fileIcon(doc, 23)}<div><h1>${e(doc.title)}</h1><span class="filename">${e(doc.name)}</span>${badge(doc.level)}</div></div>
        ${can('writeDocuments') ? button(master ? 'master-edit' : 'edit-current', 'Edit', 'edit', 'button primary') : ''}
      </header>
      <section class="reader-panel">
        <div class="reader-toolbar">
          <div class="reader-tabs" aria-label="File view">
            ${[['preview', 'Preview'], ['raw', 'Markdown']].map(([key, name]) => `<button type="button" data-action="file-view" data-value="${key}" aria-pressed="${ui.fileView === key}">${name}</button>`).join('')}
          </div>
          <div class="reader-utilities">
            <details class="reader-copy"><summary class="icon-button" aria-label="Copy" title="Copy">${icon('copy', 17)}</summary><div class="reader-copy-menu">
              ${button('copy-current', 'Copy file', 'copy', 'reader-copy-option')}${master ? '' : button('share-selection', 'Choose sections', 'list', 'reader-copy-option')}
            </div></details>
            ${iconButton('download-current', 'download', 'Download Markdown')}
          </div>
        </div>
        <div data-document="${e(doc.id)}" class="reader-content ${evidence?.active ? 'context-in-use' : 'context-settled'}">${reader}</div>
      </section>
      ${chatPage(true, doc)}
    </section>`;
  }

  function documentModal(id, mode = 'edit', supplied) {
    const existing = ui.document?.id === id ? ui.document : null;
    const doc = supplied ?? existing?.record ?? activeFile() ?? docById(id);
    if (!doc || doc.id !== id || typeof doc.content !== 'string') return;
    ui.document = { id, mode, record: doc, draft: supplied ? null : existing?.draft };
    const data = ui.document.draft ?? doc;
    modal('document', `Edit ${doc.title}`, `<span class="filename">${e(doc.name)}</span>`, `
      <form id="edit-form" class="form">
        <div class="form-row"><label>Title<input name="title" maxlength="70" value="${e(data.title)}" required></label><label>Sensitivity<select name="level">${options(levelOptions(), data.level)}</select></label></div>
        <label>Description<input name="description" maxlength="130" value="${e(data.description)}"></label>
        <label>Markdown<textarea name="content" rows="14" spellcheck="false" required>${e(data.content)}</textarea></label>
        <p class="form-error" role="alert" hidden></p>
      </form>`, `${button('close', 'Cancel')}<span class="spacer"></span><button class="button primary" form="edit-form" type="submit">${icon('check', 17)} Save</button>`, fileIcon(doc));
  }

  async function withMasterContent(use) {
    if (!can('exportContext')) return;
    const client = gateway;
    try {
      const markdown = client ? await client.exportContext() : api.wholeContext(state.docs);
      if (client === gateway) use(markdown);
    } catch (error) {
      if (client === gateway) toast(error.message);
    }
  }

  function openCollection(withAi = false, instruction = '') {
    if (!can('exportContext') || !can('writeDocuments')) return;
    const open = documents => {
      if (!documents.length) { toast('Create a context file first.'); return; }
      ui.collection = { documents, drafts: new Map(), selected: documents[0].id, instruction };
      if (withAi) collectionAi();
      else collectionEditor();
    };
    if (gateway) loadResource('Full context', client => client.collection(), open);
    else open(structuredClone(state.docs));
  }

  function collectionEditor() {
    const collection = ui.collection;
    if (!collection) return;
    collection.request?.abort();
    const { documents, drafts, selected } = collection;
    const doc = documents.find(candidate => candidate.id === selected);
    if (!doc) return;
    const content = drafts.get(doc.id) ?? doc.content;
    modal('collection', 'Full context edit', 'Changes are saved to the individual files.', `
      <div class="collection-editor">
        <div class="collection-index" aria-label="Edit context file">
          ${documents.map(candidate => `<button type="button" data-action="collection-file" data-id="${e(candidate.id)}" aria-pressed="${candidate.id === selected}">
            ${fileIcon(candidate, 15)}<span><strong>${e(candidate.title)}</strong><small class="filename">${e(candidate.name)}</small></span><i data-draft-for="${e(candidate.id)}" title="Edited" ${drafts.has(candidate.id) ? '' : 'hidden'}></i>
          </button>`).join('')}
        </div>
        <form id="collection-form" class="form"><label>Markdown · ${e(doc.name)}<textarea name="content" id="collection-content" rows="14" spellcheck="false">${e(content)}</textarea></label>
          <p class="form-error" role="alert" hidden></p>
        </form>
      </div>`,
      `${button('collection-ai', 'Mit KI edit', 'sparkles', 'button glass-button')}<span class="spacer"></span>
        <span class="muted" id="collection-count" aria-live="polite">${plural(drafts.size, 'edited file', 'edited files')}</span>
        <button class="button primary" form="collection-form" type="submit" ${drafts.size ? '' : 'disabled'}>${icon('check', 17)} Save changes</button>`);
  }

  function updateCollectionDraft(content) {
    const collection = ui.collection;
    const doc = collection?.documents.find(candidate => candidate.id === collection.selected);
    if (!doc) return;
    if (doc.content === content) collection.drafts.delete(doc.id);
    else collection.drafts.set(doc.id, content);
    const marker = [...dialog.querySelectorAll('[data-draft-for]')].find(item => item.dataset.draftFor === doc.id);
    if (marker) marker.hidden = !collection.drafts.has(doc.id);
    $('#collection-count').textContent = plural(collection.drafts.size, 'edited file', 'edited files');
    $('[form="collection-form"]', dialog).disabled = !collection.drafts.size;
  }

  function collectionAi() {
    const collection = ui.collection;
    if (!collection) return;
    const runtime = state.settings.runtime;
    const supported = runtime || !gateway;
    modal('collection-ai', 'Edit full context with AI', `CONTEXT.md · ${plural(collection.documents.length, 'file', 'files')}`, `
      <form class="form" id="collection-ai-form">
        <p class="dialog-intro">${runtime ? 'The local AI service receives the files as a collection. Review each proposed edit before applying it.' : gateway ? 'Set up a local AI endpoint in workspace settings to edit with AI.' : 'Local cleanup removes consecutive duplicate lines and extra blank lines.'}</p>
        ${supported ? `<label>Instruction<textarea name="instruction" rows="4" required ${runtime ? '' : 'readonly'}>${e(collection.instruction || 'Organise the full context and remove duplicate statements. Keep content assigned to its original files.')}</textarea></label>` : ''}
        <p class="form-error" role="alert" hidden></p>
      </form>`, `${button('collection-edit', 'Back to editing')}<span class="spacer"></span>
        ${supported ? `<button class="button primary" form="collection-ai-form" type="submit">${icon('sparkles', 17)} Generate proposal</button>` : ''}`);
  }

  function collectionReview() {
    const collection = ui.collection;
    if (!collection?.proposals) return;
    const { proposals, drafts, documents } = collection;
    const changed = documents.filter(doc => proposals.has(doc.id));
    const selected = changed.find(doc => doc.id === collection.reviewing) ?? changed[0];
    if (selected) collection.reviewing = selected.id;
    modal('collection-review', 'Review changes', plural(changed.length, 'file with a proposal', 'files with proposals'), selected ? `
      <div class="form"><label>file<select id="collection-review-file">${options(changed.map(doc => [doc.id, doc.name]), selected.id)}</select></label></div>
      <div class="compare"><div><h3>Current draft</h3><pre>${e(drafts.get(selected.id) ?? selected.content)}</pre></div>
        <div><h3>Proposal</h3><pre>${e(proposals.get(selected.id))}</pre></div></div>` :
        '<p class="dialog-intro">There are no proposed changes for these files.</p>',
      `${button('collection-edit', 'Back to editing')}<span class="spacer"></span>
      ${selected ? button('collection-accept', 'Apply to draft', 'check', 'button primary') : ''}`);
  }

  function saveCollection(form) {
    const collection = ui.collection;
    if (!collection || !can('writeDocuments') || !can('exportContext')) return;
    try {
      const changes = api.collectionChanges(collection.documents, collection.drafts);
      if (!changes.length) return;
      const success = () => {
        render();
        if (form.isConnected && dialog.open) {
          ui.collection = null;
          ui.document = null;
          openDocument('master');
        }
        toast(plural(changes.length, 'file saved.', 'files saved.'));
      };
      if (gateway) {
        writeWorkspace(client => client.saveCollection(changes), success, error => {
          if (form.isConnected && dialog.open) formError(form, error.message);
        });
        return;
      }
      const latest = api.load();
      for (const change of changes) {
        const original = collection.documents.find(doc => doc.id === change.id);
        const current = latest.docs.find(doc => doc.id === change.id);
        if (!current || current.content !== original.content) throw new Error('A file changed while you were editing. Your draft is still open.');
      }
      const patch = new Map(changes.map(change => [change.id, change.content]));
      const updated = api.now();
      latest.docs = latest.docs.map(doc => patch.has(doc.id) ? { ...doc, content: patch.get(doc.id), updated } : doc);
      api.save(latest);
      state.docs = latest.docs;
      success();
    } catch (error) { formError(form, error.message); }
  }

  function shareModal() {
    const doc = activeFile();
    if (!doc || doc.id === 'master') return;
    const parts = api.sections(doc);
    ui.share = { doc, parts: parts.length ? parts : [{ heading: doc.title, text: doc.content }] };
    modal('share', 'Share an excerpt', `${e(doc.name)} · Sensitivity ${levelLabels[doc.level]}`, `<form class="form share-form" id="share-form">
      <fieldset><legend>Choose sections</legend>
        ${ui.share.parts.map((part, index) => `<label class="share-option"><input type="checkbox" name="part" value="${index}"><span>${e(part.heading)}</span></label>`).join('')}
      </fieldset>
      <label>Format<select name="format">${options([['text', 'Plain text'], ['markdown', 'Markdown']], 'text')}</select></label>
      <label>Preview<textarea id="share-preview" rows="7" readonly placeholder="Choose the sections you want to copy."></textarea></label>
    </form>`, `${button('close', 'Back to file')}<span class="spacer"></span><button class="button primary" form="share-form" type="submit" disabled>${icon('copy', 17)} Copy excerpt</button>`);
  }

  function sharePreview(form) {
    const values = new FormData(form);
    const markdownFormat = values.get('format') === 'markdown';
    const indices = new Set(values.getAll('part').map(Number));
    const text = ui.share.parts.filter((_, index) => indices.has(index)).map(part => {
      const heading = markdownFormat ? `## ${part.heading}` : part.heading;
      return `${heading}\n${part.text}`.trimEnd();
    }).join('\n\n');
    $('#share-preview', form).value = text;
    $('[form="share-form"]', dialog).disabled = !text;
    return text;
  }

  function searchModal() {
    modal('search', 'Search context', '', `<label class="search-field">${icon('search', 20)}<input type="search" id="search-input" placeholder="Filename, topic or content" autocomplete="off" autofocus aria-label="Filename, topic or content"></label><div class="search-results" id="search-results" aria-live="polite">${renderSearchResults(state.docs)}</div>`);
    $('#search-input').focus();
  }

  let searchTimer;
  function searchInput(input) {
    clearTimeout(searchTimer);
    const target = $('#search-results');
    const query = input.value.trim();
    if (!gateway || !query) {
      target.innerHTML = renderSearchResults(gateway ? state.docs : searchDocuments(query));
      return;
    }
    const client = gateway;
    target.innerHTML = '<p class="dialog-intro" role="status">Searching the workspace…</p>';
    searchTimer = setTimeout(async () => {
      try {
        const matches = await client.search(query);
        if (input.isConnected && client === gateway && input.value.trim() === query && dialog.open) target.innerHTML = renderSearchResults(matches);
      } catch (error) {
        if (input.isConnected && client === gateway && input.value.trim() === query && dialog.open) target.innerHTML = `<p class="inline-error" role="alert">${e(error.message)}</p>`;
      }
    }, 200);
  }

  function searchDocuments(query) {
    const normalize = (value) => value.toLocaleLowerCase('en').normalize('NFD').replace(/\p{Diacritic}/gu, '');
    const tokens = normalize(query.trim()).split(/\s+/).filter(Boolean);
    return state.docs.filter(doc => {
      const searchable = normalize([doc.title, doc.name, doc.description, doc.content].join(' '));
      return tokens.every(token => searchable.includes(token));
    });
  }

  function renderSearchResults(docs) {
    return docs.length ? docs.map(doc => `<button type="button" class="search-result" data-action="open" data-id="${e(doc.id)}">${fileIcon(doc, 18)}<span><strong>${e(doc.title)}</strong><small>${e(doc.name)}</small></span>${icon('chevron', 15)}</button>`).join('') : '<div class="empty">No matching context files.</div>';
  }

  function updatesModal() {
    modal('updates', 'Update suggestions', 'Review proposed changes before applying them.', state.suggestions.length ? state.suggestions.map(suggestion => `
      <button type="button" class="search-result suggestion-row" data-action="review-update" data-id="${e(suggestion.id)}">
        ${fileIcon({ icon: 'sparkles', color: 'purple' }, 19)}<span><strong>${e(suggestion.title)}</strong><small>${e(docById(suggestion.docId)?.name || '')}</small></span>${icon('chevron', 15)}
      </button>`).join('') : '<div class="empty">No pending update suggestions.</div>', '', fileIcon({ color: 'purple', icon: 'sparkles' }));
  }

  function reviewUpdate(suggestion) {
    if (!suggestion) return;
    ui.suggestion = suggestion;
    const doc = docById(suggestion.docId);
    const stale = gateway ? doc?.version !== suggestion.documentVersion : doc?.content !== suggestion.original;
    modal('suggestion', suggestion.title, `${e(doc?.name || '')}${gateway ? '' : ' · Sample suggestion'}`, `
      <p class="dialog-intro">${e(suggestion.instruction)}</p>
      ${stale ? '<p class="inline-error">The file changed after this proposal. Open the current file to apply the change manually.</p>' : ''}
      <div class="compare"><div><h3>${stale ? 'Previous version' : 'Current'}</h3><pre>${e(gateway ? suggestion.original : doc?.content || '')}</pre></div><div><h3>Proposal</h3><pre>${e(suggestion.proposed)}</pre></div></div>`,
      `${button('updates', 'Back to overview', '', 'button secondary')}<span class="spacer"></span>${can('writeDocuments') ? `${button('dismiss-update', 'Discard', '', 'button secondary', `data-id="${e(suggestion.id)}"`)}${button('apply-update', 'Apply', 'check', 'button primary', `data-id="${e(suggestion.id)}" ${stale ? 'disabled' : ''}`)}` : ''}`);
  }

  function auditDetail(entry) {
    if (!entry) return;
    ui.inspectedActivity = entry;
    const excerpts = pieces => pieces.map(piece => `<div class="excerpt"><div><strong>${e(piece.heading)}</strong>${badge(piece.level)}</div><span class="filename">${e(piece.name)}</span><div class="markdown">${markdown(piece.text)}</div></div>`).join('');
    modal('audit', 'MCP request details', `${e(entry.agent)} · ${e(entry.actor)} · ${stamp(entry.date)}`, `
      <div class="request-summary"><span class="badge audit-badge ${entry.status}"><span></span>${statusLabels[entry.status]}</span><p>${e(entry.prompt)}</p><small>Automatic sharing for this request was set to <strong>${levelLabels[entry.threshold]}</strong>.</small></div>
      ${entry.reason ? `<p class="notice">${icon('info', 17)}${e(entry.reason)}</p>` : ''}
      <h3>Shared context</h3>${entry.shared.length ? excerpts(entry.shared) : '<p class="muted">No sections have been shared for this request.</p>'}
      ${entry.pending.length ? `<h3>${entry.status === 'pending' ? 'Awaiting approval' : 'Rejected sections'}</h3>
        <p class="muted">These sections exceed the automatic sharing level.</p>${excerpts(entry.pending)}` : ''}
      ${entry.withheldCount ? `
        <details class="withheld-details"><summary>${icon('shield', 17)}${plural(entry.withheldCount, 'section', 'sections')} withheld</summary>
          ${entry.reason ? `<p>${e(entry.reason)}</p>` : ''}
          ${entry.withheldFiles?.length ? `<ul>${entry.withheldFiles.map(item => `<li><span class="filename">${e(item.name)}</span><span>${plural(item.total, 'section', 'sections')}${!entry.reason ? ` · ${[
            item.total - item.needsApproval ? `${item.total - item.needsApproval} skipped` : '',
            item.needsApproval ? `${item.needsApproval} ${entry.status === 'rejected' ? 'rejected' : 'require approval'}` : ''
          ].filter(Boolean).join(', ')}` : ''}</span></li>`).join('')}</ul>` : ''}
        </details>` : ''}`,
      entry.status === 'pending' && can('reviewRequests') ? `${button('close', 'Close')}<span class="spacer"></span>${button('decision', 'Reject', '', 'button secondary', `data-id="${e(entry.id)}" data-value="rejected"`)}${button('decision', 'Approve once', 'check', 'button primary', `data-id="${e(entry.id)}" data-value="approved"`)}` : button('close', 'Close'),
      fileIcon({ color: 'purple', icon: 'pulse' }));
  }

  function simulateModal() {
    modal('simulate', 'Test an MCP request', 'Preview how your sharing policy would respond.', `<form id="simulate-form" class="form">
      <div class="form-row"><label>Agent<select name="agent">${options([...state.agents.map(agent => [agent.id, agent.name]), ['unknown', 'Unknown agent']], 'chatgpt')}</select></label><label>Team member<input name="actor" placeholder="Name from the selected client"></label></div>
      <label>What is the agent asking?<textarea name="prompt" rows="4" required placeholder="e.g. What are our current business goals?"></textarea></label>
      <p class="notice">${icon('shield', 17)} Automatic sharing up to <strong>${levelLabels[state.threshold]}</strong>.</p><p class="form-error" role="alert" hidden></p>
    </form>`, `${button('close', 'Cancel')}<button class="button primary" form="simulate-form" type="submit">${icon('pulse', 17)} Run request</button>`);
  }

  function settingsModal() {
    modal('settings', 'Workspace settings', 'Context Control', `<form class="form" id="settings-form">
      <label>Local workspace API<input name="backend" type="url" value="${e(preferences.backend)}" placeholder="http://127.0.0.1:8765/api/context-control/v1"><small>Connect file storage, MCP activity and approvals. Leave blank to work in this browser.</small></label>
      <label>Local AI endpoint<input name="runtime" type="url" value="${e(preferences.runtime)}" placeholder="http://127.0.0.1:8765"><small>Used for chat, Markdown edits and optional transcription.</small></label>
      ${gateway ? '' : `<label>MCP endpoint<input name="mcp" type="url" value="${e(demo.settings.mcp)}" placeholder="https://mcp.example.com"><small>A connected workspace provides its own endpoint.</small></label>`}
      <p class="form-error" role="alert" hidden></p>
    </form>`, `${button('close', 'Close')}<button class="button primary" form="settings-form" type="submit">${icon('check', 17)} Save</button>`, fileIcon({ color: 'purple', icon: 'settings' }));
  }

  function connectionModal(agent) {
    if (!agent) return;
    const endpoint = agent.endpoint || state.settings.mcp;
    const label = gateway ? 'MCP access' : 'Local request testing';
    modal('connection', `Connect ${agent.name}`, 'MCP setup', `
      <div class="form"><p class="dialog-intro">Enter the workspace MCP endpoint in your client.</p>
      <label>MCP endpoint<input readonly value="${e(endpoint)}" placeholder="No endpoint configured"></label>
      <div class="switch-row"><span>${label} for ${e(agent.name)}</span><button type="button" role="switch" aria-checked="${agent.enabled}" aria-label="${label} for ${e(agent.name)}" class="switch" data-action="toggle-agent" data-id="${e(agent.id)}"${can('manageConnections') ? '' : ' disabled'}><span></span></button></div></div>`,
      `${gateway ? '' : button('settings', 'Settings', 'settings')}${endpoint ? button('copy-endpoint', 'Copy endpoint', 'copy', 'button primary', `data-id="${e(agent.id)}"`) : ''}`,
      fileIcon({ color: agent.color, icon: 'plug' }));
  }

  function formError(form, message) {
    const output = $('.form-error', form);
    output.textContent = message;
    output.hidden = false;
  }

  function saveDoc(doc, values) {
    Object.assign(doc, values, { updated: api.now() });
    changed();
  }

  function documentValues(form) {
    const values = new FormData(form);
    const title = values.get('title').trim();
    return { title, content: values.get('content').replace(/\r\n?/g, '\n'), level: values.get('level'), description: values.get('description').trim() };
  }

  function renderAndRefocus(action, value) {
    render();
    $(`[data-action="${action}"][data-value="${value}"]`)?.focus({ preventScroll: true });
  }

  function setMenu(open, restore = false) {
    if (ui.page === 'library' && desktopLibrary.matches) open = false;
    if (ui.menuOpen === open && !restore) return;
    ui.menuOpen = open;
    $('#shell').classList.toggle('navigation-open', open);
    $('#sidebar').inert = !open && !(ui.page === 'library' && desktopLibrary.matches);
    $('.workspace').inert = open;
    const toggle = $('#edge-menu');
    toggle.setAttribute('aria-expanded', String(open));
    toggle.setAttribute('aria-label', open ? 'Close menu' : 'Open menu');
    if (open) $('.nav-item[aria-current="page"]', $('#sidebar'))?.focus();
    else if (restore) toggle.focus();
  }

  function beginConversation() {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) {
      repaintChat();
      return Promise.resolve();
    }
    if (typeof document.startViewTransition === 'function') {
      const transition = document.startViewTransition(() => repaintChat());
      return transition.finished.catch(() => {});
    }
    const previous = $('#chat-form')?.getBoundingClientRect();
    repaintChat();
    const composer = $('#chat-form');
    if (!previous || typeof composer?.animate !== 'function') return Promise.resolve();
    const current = composer.getBoundingClientRect();
    const options = { duration: 340, easing: 'cubic-bezier(.22,.73,.15,1)' };
    $('.start-transcript')?.animate([{ opacity: 0, transform: 'translateY(6px)' }, { opacity: 1, transform: 'none' }], options);
    return composer.animate([
      { transform: `translate(${previous.x - current.x}px, ${previous.y - current.y}px)` },
      { transform: 'none' }
    ], options).finished.catch(() => {});
  }

  const actions = {
    ...vault.actions,
    'toggle-menu': () => setMenu(!ui.menuOpen, ui.menuOpen),
    'close-menu': () => setMenu(false, true),
    'fresh-home': () => actions['new-chat'](),
    'chat-context': chooseChatContext,
    'chat-upload': () => uploadFiles(true),
    'folder-upload': () => uploadFiles(false),
    'retry-folder': () => loadFolder(ui.folderId),
    'detach-file': ({ id }) => {
      ui.chatAttachments = ui.chatAttachments.filter(file => file.id !== id);
      render();
      $('[data-action="chat-upload"]')?.focus({ preventScroll: true });
    },
    'download-attachment': async ({ id }) => {
      if (!historyKey) return;
      const key = historyKey;
      try {
        const file = await attachments.file(key, { id });
        if (key !== historyKey) return;
        if (!file || file.trashed) { toast('This file is unavailable on this device.'); return; }
        download(file.blob, file.name);
      } catch (error) {
        if (key === historyKey) toast(error.message);
      }
    },
    'starter-question': ({ value }) => {
      ui.chatDraft = value;
      showChatDraft()?.focus();
    },
    new: () => { if (can('writeDocuments')) newDocument(); },
    master: () => openDocument('master'),
    'copy-master': () => withMasterContent(markdown => copy(markdown, 'Full context copied.')),
    'download-master': () => withMasterContent(markdown => download(markdown, 'CONTEXT.md')),
    'master-edit': () => openCollection(),
    'master-ai': () => openCollection(true),
    'collection-edit': collectionEditor,
    'collection-ai': collectionAi,
    'collection-file': ({ id }) => {
      if (!ui.collection?.documents.some(doc => doc.id === id)) return;
      ui.collection.selected = id;
      collectionEditor();
      const active = dialog.querySelector('[data-action="collection-file"][aria-pressed="true"]');
      active?.focus({ preventScroll: true });
    },
    'collection-accept': () => {
      const collection = ui.collection;
      if (!collection?.proposals) return;
      for (const doc of collection.documents) {
        if (!collection.proposals.has(doc.id)) continue;
        const content = collection.proposals.get(doc.id);
        if (content === doc.content) collection.drafts.delete(doc.id);
        else collection.drafts.set(doc.id, content);
      }
      collection.selected = collection.reviewing ?? collection.selected;
      collection.proposals = null;
      collectionEditor();
    },
    open: ({ id }) => openDocument(id),
    'share-selection': shareModal,
    'copy-answer': ({ value }) => {
      const message = currentChat()?.messages[Number(value)];
      if (message?.role === 'assistant') copy(message.text, 'Antwort kopiert.');
    },
    'file-view': ({ value }) => {
      ui.fileView = value === 'raw' ? 'raw' : 'preview';
      renderAndRefocus('file-view', ui.fileView);
    },
    'edit-current': () => {
      const doc = activeFile();
      if (doc && can('writeDocuments')) documentModal(doc.id, 'edit', doc);
    },
    'copy-current': () => {
      const doc = activeFile();
      if (doc) copy(doc.content);
      const menu = $('.reader-copy');
      if (menu) menu.open = false;
    },
    'download-current': () => {
      const doc = activeFile();
      if (doc) download(doc.content, doc.name);
    },
    'reload-workspace': () => { if (gateway && !ui.writing) refreshWorkspace(); },
    'check-sources': () => {
      if (!gateway || !can('writeDocuments')) return;
      writeWorkspace(client => client.checkSources(), () => {
        render();
        toast('Source review requested.');
      });
    },
    search: searchModal,
    close: () => dialog.close(),
    'toggle-chat-edit': () => {
      if (!activeFile() || !can('writeDocuments') || ui.busy) return;
      ui.editMode = !ui.editMode;
      render();
      $('#chat-input')?.focus({ preventScroll: true });
    },
    'review-file-edit': reviewFileEdit,
    'dismiss-file-edit': () => {
      if (!activeFile()) return;
      ui.proposals.delete(activeFile().id);
      dialog.close();
      render();
    },
    'apply-file-edit': () => {
      const file = activeFile();
      const proposal = file && ui.proposals.get(file.id);
      if (!proposal || !can('writeDocuments')) return;
      if (file.content !== proposal.before || (file.version || file.updated) !== proposal.version) { reviewFileEdit(); return; }
      const success = updated => {
        ui.proposals.delete(file.id);
        if (ui.fileId === file.id) ui.file = updated;
        if (dialog.open && ui.modal === 'file-proposal') dialog.close();
        render();
        toast('Edit saved to the file.');
      };
      const values = { title: file.title, description: file.description, level: file.level, content: proposal.after };
      if (gateway) {
        writeWorkspace(client => client.saveDocument({ id: file.id, version: file.version, ...values }), success, error => {
          const target = $('#proposal-error', dialog);
          if (target) { target.textContent = error.message; target.hidden = false; }
        });
      } else {
        const latest = api.load().docs.find(doc => doc.id === file.id);
        if (!latest || latest.content !== proposal.before) {
          const target = $('#proposal-error', dialog);
          if (target) { target.textContent = 'The file has changed. Open it again before applying this edit.'; target.hidden = false; }
          return;
        }
        saveDoc(file, values);
        success(file);
      }
    },
    updates: updatesModal,
    'review-update': ({ id }) => {
      if (gateway) loadResource('Suggested update', client => client.suggestion(id), reviewUpdate);
      else reviewUpdate(state.suggestions.find(suggestion => suggestion.id === id));
    },
    'dismiss-update': ({ id }) => {
      if (!can('writeDocuments')) return;
      if (gateway) {
        const suggestion = ui.suggestion;
        if (suggestion?.id !== id) return;
        writeWorkspace(client => client.decideSuggestion(id, suggestion.version, 'dismiss', suggestion.documentVersion), () => {
          render();
          if (dialog.open && ui.suggestion === suggestion) updatesModal();
          toast('Proposal discarded.');
        });
        return;
      }
      state.suggestions = state.suggestions.filter(suggestion => suggestion.id !== id);
      changed(); render(); updatesModal(); toast('Proposal discarded.');
    },
    'apply-update': ({ id }) => {
      if (!can('writeDocuments')) return;
      const suggestion = gateway ? ui.suggestion : state.suggestions.find(item => item.id === id);
      if (!suggestion || suggestion.id !== id) return;
      const doc = docById(suggestion.docId);
      if (gateway) {
        if (doc?.version !== suggestion.documentVersion) { reviewUpdate(suggestion); return; }
        writeWorkspace(client => client.decideSuggestion(id, suggestion.version, 'apply', suggestion.documentVersion), () => {
          render();
          if (dialog.open && ui.suggestion === suggestion) openDocument(doc.id);
          toast('Update applied.');
        });
        return;
      }
      if (!doc || doc.content !== suggestion.original) { reviewUpdate(suggestion); return; }
      state.suggestions = state.suggestions.filter(item => item.id !== id);
      saveDoc(doc, { content: suggestion.proposed });
      render(); openDocument(doc.id); toast('Update applied.');
    },
    'new-chat': () => {
      if (ui.busy) { toast('Wait for the current reply.'); return; }
      stopVoice(true);
      const previous = currentChat();
      if (previous?.messages.length && !previous.closedAt) finishThread(previous);
      const scope = chatScope();
      const fresh = chats.create(history, scope, scope ? docById(scope)?.name || activeFile()?.name || scope : 'Full context');
      if (ui.page === 'home') ui.homeThreads.set(scope, fresh.id);
      ui.chatDraft = '';
      ui.chatAttachments = [];
      ui.chatError = '';
      ui.evidence = null;
      rememberChats();
      render();
      $('#chat-input')?.focus({ preventScroll: true });
    },
    'open-thread': ({ id }) => {
      if (ui.busy) { toast('Wait for the current reply.'); return; }
      const thread = history.threads.find(item => item.id === id);
      if (!thread) return;
      chats.setActive(history, thread);
      rememberChats();
      ui.chatSource = thread.scope;
      ui.chatDraft = '';
      ui.chatAttachments = [];
      ui.chatError = '';
      if (thread.scope && docById(thread.scope)) openDocument(thread.scope);
      else {
        ui.homeThreads.set(thread.scope, thread.id);
        if (ui.page === 'home') render();
        else location.hash = 'home';
      }
    },
    'capture-thread': ({ id }) => {
      if (!can('writeDocuments')) { toast('You need permission to edit the destination file.'); return; }
      const thread = history.threads.find(item => item.id === id);
      if (thread?.messages.length && (!ui.busy || thread.id !== ui.busyThread)) {
        ui.capture = { key: historyKey, thread, targets: chats.allowedTargets(thread, state.docs) };
        ui.capture.target = ui.capture.targets.length === 1 ? ui.capture.targets[0].id : '';
        captureModal();
      }
    },
    'finish-thread': ({ id }) => {
      if (ui.busy) { toast('Wait for the current reply.'); return; }
      const thread = history.threads.find(item => item.id === id);
      if (thread) { finishThread(thread); render(); }
    },
    'automatic-capture': () => {
      if ((!state.settings.runtime || !can('writeDocuments')) && !history.automatic) return;
      history.automatic = !history.automatic;
      rememberChats(); render();
      $('[data-action="automatic-capture"]')?.focus({ preventScroll: true });
    },
    'capture-summarize': async () => {
      const capture = ui.capture;
      const control = $('[data-action="capture-summarize"]', dialog);
      if (!capture || !control || control.disabled || !state.settings.runtime) return;
      control.disabled = true;
      control.textContent = 'Summarising…';
      try {
        const messages = capture.thread.messages.filter(message => !originalDependencies(message).length);
        const proposals = await chats.summarize(state.settings.runtime, { ...capture.thread, messages }, capture.targets, capture.target);
        if (ui.capture === capture && dialog.open && capture.key === historyKey) {
          capture.proposals = proposals;
          captureModal();
        }
      } catch (error) {
        if (ui.capture === capture && dialog.open) {
          const output = $('.form-error', dialog);
          output.textContent = error.message;
          output.hidden = false;
        }
      } finally {
        control.disabled = false;
        control.textContent = 'Summarise with AI';
      }
    },
    voice: startVoice,
    'install-voice': installVoice,
    policy: ({ value }) => {
      if (!can('managePolicy') || !api.levels.includes(value) || value === state.threshold) return;
      const success = () => { renderAndRefocus('policy', value); toast('Sharing policy saved for new requests.'); };
      if (gateway) writeWorkspace(client => client.setPolicy(value, state.policyVersion), success);
      else { state.threshold = value; changed(); success(); }
    },
    simulate: () => { if (!gateway) simulateModal(); },
    audit: ({ id }) => {
      if (!can('viewActivity')) return;
      if (gateway) loadResource('MCP request details', client => client.activity(id), auditDetail);
      else auditDetail(state.audit.find(entry => entry.id === id));
    },
    decision: ({ id, value }) => {
      if (!can('reviewRequests') || !['approved', 'rejected'].includes(value)) return;
      const entry = gateway ? ui.inspectedActivity : state.audit.find(item => item.id === id);
      if (!entry || entry.id !== id || entry.status !== 'pending') return;
      if (gateway) {
        writeWorkspace(client => client.decideActivity(id, entry.version, value), () => {
          render();
          if (dialog.open && ui.inspectedActivity === entry) actions.audit({ id });
          toast(value === 'approved' ? 'Approval recorded.' : 'Rejection recorded.');
        });
        return;
      }
      entry.status = value;
      if (value === 'approved') {
        entry.shared.push(...entry.pending);
        entry.withheldCount = Math.max(0, entry.withheldCount - entry.pending.length);
        entry.withheldFiles = entry.withheldFiles?.map(item => ({
          ...item, total: item.total - item.needsApproval, needsApproval: 0
        })).filter(item => item.total > 0);
        entry.pending = [];
      }
      changed(); render(); auditDetail(entry);
      toast(value === 'approved' ? 'Sections approved for this request.' : 'Request rejected.');
    },
    settings: settingsModal,
    connection: ({ id }) => connectionModal(state.agents.find(agent => agent.id === id)),
    'toggle-agent': ({ id }) => {
      const agent = state.agents.find(item => item.id === id);
      if (!agent || !can('manageConnections')) return;
      const success = () => {
        render();
        const updated = state.agents.find(item => item.id === id);
        if (dialog.open && ui.modal === 'connection' && updated) {
          connectionModal(updated);
          $('[role="switch"]', dialog)?.focus();
        }
      };
      if (gateway) writeWorkspace(client => client.setAgent(id, agent.version, !agent.enabled), success);
      else { agent.enabled = !agent.enabled; changed(); success(); }
    },
    'copy-endpoint': ({ id }) => {
      const endpoint = state.agents.find(agent => agent.id === id)?.endpoint || state.settings.mcp;
      if (endpoint) copy(endpoint);
    }
  };

  const forms = {
    'vault-operation': vault.submit,
    'capture-form': async (form) => {
      const capture = ui.capture;
      if (!capture || capture.key !== historyKey) return;
      const values = new FormData(form);
      const summaries = capture.proposals
        ? capture.proposals.map(entry => ({ docId: entry.docId, markdown: values.get(`summary:${entry.docId}`).trim() })).filter(entry => entry.markdown)
        : [{ docId: values.get('target'), markdown: values.get('manual:summary').trim() }].filter(entry => entry.docId && entry.markdown);
      if (!summaries.length) { formError(form, 'Choose a destination file and enter a context note.'); return; }
      const submit = $('[form="capture-form"]', dialog);
      if (!submit || submit.disabled) return;
      submit.disabled = true;
      try {
        const count = await applyCapture(capture.thread, summaries, capture.key);
        if (capture.key !== historyKey) return;
        if (dialog.open && ui.capture === capture) dialog.close();
        render();
        toast(count ? `Saved to ${plural(count, 'Markdown file', 'Markdown files')}.` : 'This chat note is already in the destination file.');
      } catch (error) {
        if (form.isConnected && dialog.open) formError(form, error.message);
      } finally {
        submit.disabled = false;
      }
    },
    'collection-form': saveCollection,
    'collection-ai-form': async (form) => {
      const collection = ui.collection;
      if (!collection || (gateway && !state.settings.runtime)) return;
      const submit = $('[form="collection-ai-form"]', dialog);
      if (!submit || submit.disabled) return;
      submit.disabled = true;
      submit.textContent = 'Generating proposals…';
      const controller = new AbortController();
      collection.request = controller;
      try {
        const instruction = new FormData(form).get('instruction').trim();
        if (!instruction) { formError(form, 'Enter an instruction.'); return; }
        const documents = collection.documents.map(doc => ({ ...doc, content: collection.drafts.get(doc.id) ?? doc.content }));
        const proposals = await api.organizeCollection(state.settings.runtime, documents, instruction, controller.signal);
        if (form.isConnected && dialog.open && ui.collection === collection) {
          collection.proposals = proposals;
          collectionReview();
        }
      } catch (error) {
        if (form.isConnected && dialog.open) formError(form, error.message);
      } finally {
        collection.request = null;
        submit.disabled = false;
        submit.textContent = 'Generate proposal';
      }
    },
    'share-form': (form) => {
      const selection = sharePreview(form);
      if (selection) copy(selection, 'Selected sections copied.');
    },
    'new-form': (form) => {
      if (!can('writeDocuments')) return;
      const values = documentValues(form);
      if (!values.title) { formError(form, 'Enter a title.'); return; }
      if (!values.content.trim()) values.content = `# ${values.title}\n`;
      if (gateway) {
        writeWorkspace(client => client.saveDocument(values), doc => {
          ui.sensitivity = 'all';
          render();
          if (form.isConnected && dialog.open) openDocument(doc.id);
          toast('Context file created.');
        }, error => { if (form.isConnected && dialog.open) formError(form, error.message); });
        return;
      }
      const base = values.title.toUpperCase().normalize('NFD').replace(/\p{Diacritic}/gu, '').replace(/[^A-Z0-9]+/g, '-').replace(/^-|-$/g, '') || 'KONTEXT';
      const names = new Set(['CONTEXT.md', ...state.docs.map(doc => doc.name)]);
      let name = `${base}.md`;
      for (let suffix = 2; names.has(name); suffix += 1) name = `${base}-${suffix}.md`;
      const doc = { id: api.id(), icon: 'file', color: 'purple', name, terms: [], ...values, updated: api.now() };
      state.docs.unshift(doc);
      ui.sensitivity = 'all';
      changed(); render(); openDocument(doc.id); toast('Context file created.');
    },
    'edit-form': (form) => {
      if (!can('writeDocuments')) return;
      const values = documentValues(form);
      if (!values.title || !values.content.trim()) { formError(form, 'A title and Markdown content are required.'); return; }
      const doc = ui.document.record;
      if (gateway) {
        writeWorkspace(client => client.saveDocument({ id: doc.id, version: doc.version, ...values }), updated => {
          render();
          if (form.isConnected && dialog.open) { dialog.close(); ui.file = updated; render(); }
          toast('Context file saved.');
        }, error => { if (form.isConnected && dialog.open) formError(form, error.message); });
        return;
      }
      saveDoc(doc, values);
      ui.document.draft = null;
      dialog.close(); ui.file = doc; render(); toast('Context file saved.');
    },
    'simulate-form': (form) => {
      if (gateway) return;
      const values = new FormData(form);
      const prompt = values.get('prompt').trim();
      if (!prompt) { formError(form, 'Enter a request.'); return; }
      const entry = api.simulate(state, { prompt, agentId: values.get('agent'), actor: values.get('actor').trim() || undefined });
      state.audit.unshift(entry);
      ui.auditAgent = 'all'; ui.auditStatus = 'all'; ui.auditActor = 'all';
      changed(); render(); auditDetail(entry);
    },
    'settings-form': async (form) => {
      if (ui.writing || ui.busy) { formError(form, 'Another action is still running.'); return; }
      const values = new FormData(form);
      const submit = $('[form="settings-form"]', dialog);
      submit.disabled = true;
      ui.writing = true;
      try {
        const backend = workspace.endpoint(values.get('backend'));
        const runtime = workspace.endpoint(values.get('runtime'));
        const mcp = values.has('mcp') ? values.get('mcp').trim() : demo.settings.mcp;
        if (mcp) {
          const address = new URL(mcp);
          if (!['http:', 'https:'].includes(address.protocol) || address.username || address.password || address.search || address.hash) {
            throw new Error('The MCP URL must use HTTP or HTTPS and contain no credentials.');
          }
        }
        const client = backend ? workspace.create(backend) : null;
        const snapshot = client ? await client.snapshot() : null;
        if (!form.isConnected || !dialog.open) return;
        workspace.savePreferences({ backend, runtime });
        const changedWorkspace = backend !== preferences.backend;
        preferences = { backend, runtime };
        snapshotRequest += 1;
        ui.resourceRequest += 1;
        ui.reading = false;
        gateway = client;
        if (snapshot) {
          if (changedWorkspace) { clearChatDraft(); state = emptyWorkspace(); }
          installSnapshot(snapshot);
        } else {
          if (changedWorkspace) clearChatDraft();
          demo.settings = { runtime, mcp };
          state = demo;
          useChatHistory('demo');
          ui.workspaceError = '';
          ui.checked = '';
          changed();
        }
        dialog.close();
        if (ui.fileId) loadFile(ui.fileId);
        else {
          render();
          if (ui.folderId) loadFolder(ui.folderId);
        }
        toast(client ? 'Local workspace connected.' : 'Settings saved.');
      } catch (error) {
        if (form.isConnected && dialog.open) formError(form, error.message);
      } finally {
        submit.disabled = false;
        ui.writing = false;
      }
    },
    'chat-context-form': (form) => {
      if (ui.page !== 'home' || ui.busy || ui.voice || ui.voicePending) return;
      const selected = new FormData(form).get('folder');
      if (selected === null || (selected && !docById(selected))) {
        formError(form, 'Choose an available folder.');
        return;
      }
      const previous = ui.chatAttachments.length;
      if (selected !== ui.chatSource) {
        ui.chatSource = selected;
        ui.chatError = '';
        ui.chatAttachments = ui.chatAttachments.filter(file => !selected || file.folder === selected);
      }
      dialog.close();
      render();
      ($('#chat-source') || main).focus({ preventScroll: true });
      if (previous > ui.chatAttachments.length) toast('Files from other folders were left in their folders.');
    },
    'upload-form': async (form) => {
      const upload = ui.upload;
      const folder = upload?.scope || new FormData(form).get('folder');
      if (!upload || upload.key !== historyKey || !can('writeDocuments')) return;
      if (typeof folder !== 'string' || (folder && !docById(folder))) { formError(form, 'Choose an available folder.'); return; }
      const submit = $('[form="upload-form"]', dialog);
      if (submit.disabled) return;
      const files = [...form.elements.files.files];
      if (upload.intoChat && ui.chatAttachments.length + files.length > attachments.batchLimit) {
        formError(form, `You can attach up to ${attachments.batchLimit} files to a message.`);
        return;
      }
      submit.disabled = true;
      $('.form-error', form).hidden = true;
      try {
        const stored = await attachments.store(upload.key, folder, files);
        if (upload.key !== historyKey) return;
        const attach = ui.upload === upload && dialog.open && upload.intoChat && ui.page === upload.page && chatScope() === upload.scope && !ui.busy;
        if (attach) ui.chatAttachments.push(...stored);
        if (ui.upload === upload && dialog.open) dialog.close();
        if (attach) {
          render();
          $('#chat-input')?.focus({ preventScroll: true });
        }
        if (ui.page === 'folder' && ui.folderId === folder) loadFolder(folder);
        toast(`${plural(stored.length, 'file', 'files')} ${attach ? 'attached and saved to' : 'saved to'} ${attachmentFolderName(folder)}.`);
        void indexFiles(upload.key, stored);
      } catch (error) {
        if (ui.upload === upload && dialog.open) formError(form, error.message);
      } finally {
        submit.disabled = false;
      }
    },
    'chat-form': async () => {
      const draft = ui.chatDraft.trim();
      if ((!draft && !ui.chatAttachments.length) || ui.busy) return;
      if (ui.voice || ui.voicePending) { toast('Stop dictation before sending.'); return; }
      const file = activeFile();
      if (ui.page === 'file' && !file) return;
      const scope = chatScope();
      const selected = scope ? file ?? docById(scope) : null;
      const attached = ui.chatAttachments.filter(item => !scope || item.folder === scope);
      const prompt = draft || 'Summarize the attached files.';
      if (!draft && !attached.length) return;
      if (scope && !selected) {
        ui.chatError = 'The selected file is no longer available. Choose another context.';
        render();
        return;
      }
      const edit = file && (ui.editMode || documentTools.isEditRequest(prompt));
      if (edit && attached.length) {
        toast('Remove attachments to send a Markdown edit request. The uploaded files stay in their folder.');
        return;
      }
      if (edit && !can('writeDocuments')) {
        ui.chatError = 'Your role cannot save edits to this file.';
        render();
        return;
      }
      if (edit && file.id === 'master') {
        ui.chatDraft = '';
        ui.chatError = '';
        ui.editMode = false;
        openCollection(true, prompt);
        return;
      }
      const client = gateway;
      const account = state.account;
      const runtime = state.settings.runtime;
      const thread = currentChat() || chats.create(history, scope, selected?.name ?? 'Full context');
      if (thread.closedAt) return;
      const firstAtHome = ui.page === 'home' && !thread.messages.length;
      if (ui.page === 'home') ui.homeThreads.set(scope, thread.id);
      const key = historyKey;
      const message = chats.append(thread, { role: 'user', text: prompt, ...(attached.length ? { attachments: attached } : {}) });
      const sessionActive = () => client === gateway && (!client || (state.account?.id === account?.id && state.account?.person.id === account?.person.id));
      rememberChats();
      ui.chatDraft = '';
      ui.chatAttachments = [];
      ui.chatError = '';
      ui.editMode = false;
      ui.evidence = null;
      ui.busy = true;
      ui.busyThread = thread.id;
      ui.busyLabel = edit ? 'Preparing an edit…' : 'Finding relevant sections…';
      const entrance = firstAtHome ? beginConversation() : (repaintChat(), Promise.resolve());
      let evidence;
      try {
        if (edit) {
          evidence = startEvidence(thread, [{ docId: file.id, name: file.name, heading: 'Edit file', text: '' }], true);
          repaintChat();
          const after = runtime ? await api.organize(runtime, file, prompt) : documentTools.demoEdit(file.content, prompt);
          if (!sessionActive()) return;
          if (after === null) {
            chats.append(thread, { role: 'assistant', demo: true, text: 'Free-form editing requires a local AI service. For a direct change, ask to replace “old text” with “new text”.', scope });
          } else if (after === file.content) {
            chats.append(thread, { role: 'assistant', demo: !runtime, text: 'The proposal matches the current file.', scope });
          } else {
            ui.proposals.set(file.id, { before: file.content, after, version: file.version || file.updated });
            chats.append(thread, { role: 'assistant', demo: !runtime, text: 'I have prepared an edit for this file.', scope });
          }
          return;
        }
        const context = !draft ? [] : client
          ? await client.context(prompt, selected?.id)
          : api.selectSections(prompt, selected ? [selected] : state.docs);
        if (draft && !client && !context.length && selected && !attached.length) context.push(...api.sections(selected).slice(0, 3));
        for (const item of attached) await attachments.process(key, item.id).catch(() => {});
        await entrance;
        if (!sessionActive()) return;
        const entries = await attachments.retrieval(key).catch(() => []);
        if (!sessionActive()) return;
        const byId = new Map(entries.map(entry => [entry.id, entry]));
        const attachedIds = new Set(attached.map(item => item.id));
        const indexed = entries.filter(entry => entry.content && (!scope || entry.folder === scope));
        const matching = draft ? api.selectSections(prompt, indexed.filter(entry => !attachedIds.has(entry.id)).map(attachments.contextDocument),
          doc => attachments.excerpts(byId.get(doc.id))) : [];
        const attachedContext = indexed.filter(entry => attachedIds.has(entry.id)).flatMap(entry => {
          const chosen = api.selectSections(prompt, [attachments.contextDocument(entry)], () => attachments.excerpts(entry));
          return chosen.length ? chosen : attachments.excerpts(entry).slice(0, 3);
        });
        const uploadedContext = [...attachedContext, ...matching];
        const usedAttachments = new Set(attachedContext.map(section => section.originalId));
        const sources = [...new Map([...uploadedContext, ...context].map(section => [section.docId,
          { id: section.docId, name: section.name, original: Boolean(section.originalId) }])).values()];
        const previousMessages = thread.messages.filter(item => item === message || originalDependencies(item).every(id => byId.has(id)));
        const fileSources = [...new Set([
          ...uploadedContext.map(section => section.originalId),
          ...(runtime ? previousMessages.flatMap(originalDependencies) : [])
        ])];
        const excerpts = uploadedContext.map(({ originalId, ...section }) => section);
        evidence = startEvidence(thread, [...excerpts, ...context]);
        ui.busyLabel = 'Writing the reply…';
        repaintChat(true);
        const unread = attached.length - usedAttachments.size;
        const note = unread ? `${plural(unread, 'attachment has', 'attachments have')} no context available for this chat.` : '';
        const canAnswer = draft || uploadedContext.length;
        const reply = canAnswer ? await api.chat(runtime, previousMessages, [...excerpts, ...context]) : '';
        const text = [reply, note].filter(Boolean).join('\n\n');
        if (sessionActive()) chats.append(thread, { role: 'assistant', text, demo: !runtime || !canAnswer, sources, fileSources, scope });
      } catch (error) {
        if (thread.messages.includes(message)) {
          thread.messages = thread.messages.filter(item => item !== message);
          if (!thread.messages.length) thread.title = '';
          if (currentChat() === thread) {
            ui.chatDraft = draft;
            ui.chatAttachments = attached;
            ui.chatError = `The local service could not complete the request. ${error.message}`;
          }
        }
        if (client && error.status === 401) await refreshWorkspace(false);
      } finally {
        await entrance;
        if (evidence && ui.evidence === evidence) {
          evidence.active = false;
          setTimeout(() => { if (ui.evidence === evidence) ui.evidence = null; }, 4200);
        }
        ui.busy = false;
        ui.busyThread = null;
        if (key === historyKey) rememberChats();
        if (inChatArea()) {
          repaintChat();
          if (!dialog.open && currentChat() === thread) $('#chat-input')?.focus({ preventScroll: true });
        }
      }
    }
  };

  function speechLabel() {
    const label = $('#voice-label');
    const control = $('[data-action="voice"]');
    if (label) label.textContent = ui.voice ? 'Recording' : ui.voicePending ? 'Preparing dictation…' : '';
    const scope = $('#chat-source');
    if (scope) scope.disabled = Boolean(ui.busy || ui.voice || ui.voicePending);
    if (control) {
      control.classList.toggle('recording', !!ui.voice);
      const name = ui.voice ? 'Stop recording' : 'Dictate locally';
      control.setAttribute('aria-label', name);
      control.title = name;
      control.innerHTML = icon(ui.voice ? 'square' : 'micro');
    }
  }

  function appendSpeech(transcript) {
    if (!transcript || !inChatArea()) return;
    ui.chatDraft = [ui.chatDraft.trim(), transcript.trim()].filter(Boolean).join(' ');
    showChatDraft()?.focus();
  }

  function stopVoice(cancel = false) {
    if (ui.voiceCheck && cancel) {
      ui.voiceCheck = null;
      ui.voicePending = false;
      speechLabel();
    }
    if (!ui.voice) return;
    const voice = ui.voice;
    voice.cancelled = cancel;
    if (voice.recognition) {
      if (cancel) voice.recognition.abort();
      else voice.recognition.stop();
    } else if (voice.recorder.state !== 'inactive') voice.recorder.stop();
    if (cancel) ui.voice = null;
    speechLabel();
  }

  async function startVoice() {
    if (ui.voice) { stopVoice(); return; }
    if (ui.voicePending) return;
    const request = {};
    ui.voiceCheck = request;
    ui.voicePending = true;
    speechLabel();
    const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
    const speechOptions = { langs: ['en-US'], processLocally: true };
    try {
      const canUseNative = Speech && 'processLocally' in Speech.prototype && typeof Speech.available === 'function';
      const availability = canUseNative ? await Speech.available(speechOptions).catch(() => 'unavailable') : 'unavailable';
      if (ui.voiceCheck !== request || !inChatArea()) return;
      if (availability === 'available') {
        const recognition = new Speech();
        recognition.lang = 'en-US';
        recognition.processLocally = true;
        recognition.interimResults = false;
        const voice = { recognition };
        ui.voice = voice;
        recognition.onresult = event => {
          if (!voice.cancelled) appendSpeech([...event.results].map(result => result[0].transcript).join(' '));
        };
        recognition.onerror = event => { if (!voice.cancelled) toast(`Local dictation failed (${event.error}).`); };
        recognition.onend = () => { if (ui.voice === voice) ui.voice = null; speechLabel(); };
        recognition.start();
      } else if (state.settings.runtime && navigator.mediaDevices?.getUserMedia && window.MediaRecorder) {
        const runtime = state.settings.runtime;
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (ui.voiceCheck !== request || !inChatArea()) { stream.getTracks().forEach(track => track.stop()); return; }
        try {
          const recorder = new MediaRecorder(stream);
          const chunks = [];
          const voice = { recorder };
          ui.voice = voice;
          recorder.ondataavailable = event => { if (event.data.size) chunks.push(event.data); };
          recorder.onstop = async () => {
            stream.getTracks().forEach(track => track.stop());
            if (ui.voice === voice) ui.voice = null;
            if (voice.cancelled || !inChatArea() || !chunks.length) { speechLabel(); return; }
            const transfer = {};
            ui.voiceCheck = transfer;
            ui.voicePending = true;
            speechLabel();
            try {
              const transcript = await api.transcribe(runtime, new Blob(chunks, { type: recorder.mimeType || chunks[0].type }));
              if (ui.voiceCheck === transfer) appendSpeech(transcript);
            } catch (error) {
              if (ui.voiceCheck === transfer) toast(`Local transcription failed. ${error.message}`);
            } finally {
              if (ui.voiceCheck === transfer) { ui.voicePending = false; ui.voiceCheck = null; speechLabel(); }
            }
          };
          recorder.start();
        } catch (error) {
          stream.getTracks().forEach(track => track.stop());
          throw error;
        }
      } else {
        const install = ['downloadable', 'downloading'].includes(availability) && typeof Speech?.install === 'function';
        modal('voice', 'Local dictation', '', `
          <p class="dialog-intro">${install ? 'Local dictation needs an English language pack. Use the install button to download it.' : 'Local dictation requires an installed English language pack or a local transcription service.'}</p>`,
          `${button('settings', 'Set up local service', 'settings')}${install ? button('install-voice', 'Install language pack', 'download', 'button primary') : ''}`,
          fileIcon({ color: 'purple', icon: 'micro' }));
      }
    } catch {
      if (ui.voiceCheck === request) { ui.voice = null; toast('The microphone could not start. Check your browser permissions.'); }
    } finally {
      if (ui.voiceCheck === request) { ui.voicePending = false; ui.voiceCheck = null; speechLabel(); }
    }
  }

  async function installVoice() {
    const Speech = window.SpeechRecognition || window.webkitSpeechRecognition;
    const control = $('[data-action="install-voice"]', dialog);
    if (!control) return;
    control.disabled = true;
    control.textContent = 'Downloading language pack…';
    try {
      if (await Speech.install({ langs: ['en-US'], processLocally: true })) {
        if (control.isConnected && dialog.open) dialog.close();
        toast('Language pack installed. You can now dictate.');
      } else toast('The language pack could not be installed.');
    } catch { toast('The language pack could not be installed.'); }
    finally {
      control.disabled = false;
      control.textContent = 'Install language pack';
    }
  }

  const fileDrag = event => event.dataTransfer?.types.includes('Files') &&
    (ui.page === 'home' || (ui.page === 'library' && ui.libraryTab === 'files'));

  document.addEventListener('dragover', event => {
    if (!fileDrag(event)) return;
    event.preventDefault();
    const target = event.target.closest('.vault-drop, .vault-explorer, .start-page');
    const allowed = target && !dialog.open && can('writeDocuments') && (ui.page === 'home' || $('.vault-drop'));
    event.dataTransfer.dropEffect = allowed ? 'copy' : 'none';
    $('.vault-drop')?.classList.toggle('dragging', Boolean(allowed));
  });

  document.addEventListener('dragleave', event => {
    if (!event.relatedTarget || !event.relatedTarget.closest?.('.vault-explorer')) $('.vault-drop')?.classList.remove('dragging');
  });

  document.addEventListener('drop', event => {
    if (!fileDrag(event)) return;
    event.preventDefault();
    $('.vault-drop')?.classList.remove('dragging');
    if (dialog.open) return;
    const files = [...event.dataTransfer.files];
    if (!files.length) return;
    if (event.target.closest('.vault-explorer') && $('.vault-drop')) void vault.importFiles(files);
    else if (event.target.closest('.start-page')) void dropOnHome(files);
  });

  document.addEventListener('click', (event) => {
    const control = event.target.closest('[data-action]');
    if (control?.closest('#sidebar')) setMenu(false);
    if (control && !control.disabled) {
      if (['fresh-home', 'vault-download'].includes(control.dataset.action)) event.preventDefault();
      actions[control.dataset.action]?.(control.dataset);
    }
    if (event.target.closest('#sidebar a')) setMenu(false);
    for (const menu of document.querySelectorAll('.vault-row-menu[open]')) {
      if (!menu.contains(event.target) || control?.dataset.action.startsWith('vault-')) menu.open = false;
    }
    const copyMenu = $('.reader-copy[open]');
    if (copyMenu && (!copyMenu.contains(event.target) || control?.dataset.action === 'share-selection')) copyMenu.open = false;
  });

  document.addEventListener('submit', (event) => {
    const form = event.target;
    if (!forms[form.id]) return;
    event.preventDefault();
    forms[form.id](form);
  });

  document.addEventListener('input', (event) => {
    const input = event.target;
    if (input.id === 'vault-search') { vault.search(input); return; }
    if (input.id === 'chat-input') {
      ui.chatDraft = input.value;
      resizeChatPrompt(input);
    }
    if (input.id === 'search-input') searchInput(input);
    if (input.id === 'history-query') {
      ui.historyQuery = input.value;
      const results = $('#history-results');
      if (results) results.innerHTML = historyRows();
    }
    if (input.id === 'collection-content') updateCollectionDraft(input.value);
  });

  document.addEventListener('change', async (event) => {
    const control = event.target;
    if (control.id.startsWith('vault-') || control.hasAttribute('data-vault-check')) { vault.change(control); return; }
    if (control.id === 'capture-target' && ui.capture) {
      ui.capture.target = control.value;
      ui.capture.proposals = null;
      return;
    }
    if (control.id === 'collection-review-file' && ui.collection) {
      ui.collection.reviewing = control.value;
      collectionReview();
      $('#collection-review-file')?.focus();
      return;
    }
    if (control.form?.id === 'share-form') { sharePreview(control.form); return; }
    if (control.form?.id === 'upload-form' && control.name === 'files') {
      const list = $('.upload-selection', control.form);
      const files = [...control.files];
      list.innerHTML = files.slice(0, attachments.batchLimit).map(file => `<li>${icon('attachment', 14)}<span>${e(file.name)}</span><small>${fileSize(file.size)}</small></li>`).join('');
      list.hidden = !files.length;
      $('.form-error', control.form).hidden = true;
      return;
    }
    const filters = { sort: 'sort', 'sensitivity-filter': 'sensitivity', 'date-range': 'dateRange', 'audit-agent': 'auditAgent', 'audit-actor': 'auditActor', 'audit-status': 'auditStatus' };
    if (filters[control.id]) {
      ui[filters[control.id]] = control.value;
      if (control.id === 'date-range') ui.auditActor = 'all';
      render();
      document.getElementById(control.id)?.focus({ preventScroll: true });
      return;
    }
    if (control.id !== 'import-file') return;
    const file = control.files[0];
    const form = $('#new-form', dialog);
    if (!file || !form) return;
    if (file.size > 2_000_000) { formError(form, 'Choose a file up to 2 MB.'); return; }
    try {
      const content = await file.text();
      if (!form.isConnected) return;
      form.elements.content.value = content;
      if (!form.elements.title.value.trim()) form.elements.title.value = (/^#\s+(.+)$/m.exec(content)?.[1] ?? file.name.replace(/\.[^.]+$/, '')).slice(0, 70);
      $('.form-error', form).hidden = true;
      toast('Markdown imported.');
    } catch { formError(form, 'The file could not be read.'); }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && ui.menuOpen && !dialog.open) setMenu(false, true);
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
      event.preventDefault();
      searchModal();
    }
    if (event.target.id === 'chat-input' && event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      $('#chat-form').requestSubmit();
    }
  });

  dialog.addEventListener('close', () => {
    if (dialog.open) return;
    ui.resourceRequest += 1;
    ui.document = null;
    ui.collection?.request?.abort();
    ui.collection = null;
    ui.inspectedActivity = null;
    ui.suggestion = null;
    ui.share = null;
    ui.capture = null;
    ui.upload = null;
    ui.modal = '';
  });
  window.addEventListener('hashchange', route);
  desktopLibrary.addEventListener('change', () => {
    if (ui.page !== 'library') return;
    setMenu(false);
    $('#sidebar').inert = !desktopLibrary.matches;
  });
  let mainWidth;
  new ResizeObserver(([{ contentRect }]) => {
    if (contentRect.width === mainWidth) return;
    mainWidth = contentRect.width;
    requestAnimationFrame(() => resizeChatPrompt($('#chat-input')));
  }).observe(main);
  route();
  if (gateway) refreshWorkspace();
  else void resumeFileIndex(historyKey);
  setInterval(() => {
    if (!gateway || ui.reading || ui.writing || ui.busy || dialog.open || document.visibilityState !== 'visible' || ui.page === 'home') return;
    const focus = document.activeElement;
    if (focus && focus !== document.body && focus !== main && focus.matches('button, select, input, textarea')) return;
    refreshWorkspace();
  }, 30000);
})();

'use strict';

window.ContextFileLibrary = function ({
  attachments, icon, e, button, options, fileSize, download, modal, formError, toast, render,
  workspace, docs, writable, exportable = () => true, viewing, contextId, cloudStorage = () => false
}) {
  const ALL = ':all';
  const TRASH = ':trash';
  const statusLabel = key => key === 'stored' && cloudStorage()
    ? 'Stored in cloud'
    : ({ queued: 'Processing', indexed: 'Indexed', stored: 'Stored locally', failed: 'Needs review' }[key] || key);
  const baseFolders = [{ id: ALL, name: 'Full context' }, { id: attachments.inbox, name: 'Inbox' }];
  const trashFolder = { id: TRASH, name: 'Trash' };
  const localContextLink = id => `#library/context/${encodeURIComponent(id)}`;
  let model = {};
  let imageUrl;

  const defaultFolder = () => docs()[0]?.id ?? ALL;

  function locations() {
    return [...baseFolders, ...docs().map(doc => ({ id: doc.id, name: doc.title })), ...(model.folders || []), trashFolder];
  }

  const locationName = id => locations().find(folder => folder.id === id)?.name || 'Inbox';
  const files = () => model.files || [];
  const active = () => files().filter(file => !file.trashed);
  const effectiveFolder = folder => locations().some(location => location.id === folder) ? folder : attachments.inbox;
  const activeCount = id => active().filter(file => effectiveFolder(file.folder) === id).length;
  const inFolder = file => model.folder === TRASH ? file.trashed : !file.trashed && (model.folder === ALL || effectiveFolder(file.folder) === model.folder);
  const currentFiles = () => files().filter(inFolder);
  const matches = () => currentFiles().filter(file => file.name.toLocaleLowerCase().includes(model.query.trim().toLocaleLowerCase()))
    .sort((first, second) => model.direction * first.name.localeCompare(second.name, undefined, { numeric: true }));
  const selected = () => matches().find(file => file.id === model.selected);
  const checked = () => matches().filter(file => model.checked.has(file.id));
  const destination = () => model.folder === ALL || model.folder === TRASH ? attachments.inbox : model.folder;
  const mark = (name) => name.includes('.') ? name.split('.').at(-1).slice(0, 4).toUpperCase() : '';
  const fileType = file => ({ PDF: 'PDF document', DOCX: 'Word document', XLSX: 'Excel workbook', PPTX: 'PowerPoint presentation', MD: 'Markdown document' }[mark(file.name)] || (mark(file.name) ? `${mark(file.name)} file` : 'File'));
  const glyph = (name, large = false) => `<span class="vault-file-glyph${large ? ' large' : ''}" aria-hidden="true">${icon('original', large ? 36 : 26)}<span>${e(mark(name))}</span></span>`;
  const status = file => `<span class="vault-status ${e(file.status)}"><i></i>${statusLabel(file.status)}</span>`;
  const sensitivity = file => `<span class="vault-sensitivity">${e(attachments.levels[file.sensitivity])}</span>`;
  const count = number => `${number} ${number === 1 ? 'file' : 'files'}`;
  const sourceCount = number => `${number} ${number === 1 ? 'source file' : 'source files'}`;

  function sync() {
    const key = workspace();
    if (model.key === key) {
      if (model.autoSelected && model.folder === ALL && docs().length && !active().length) {
        model.folder = docs()[0].id;
      }
      return;
    }
    const pending = model.pendingFolder;
    const initial = pending !== undefined ? pending : defaultFolder();
    model = {
      key,
      folder: locations().some(folder => folder.id === initial) ? initial : defaultFolder(),
      autoSelected: pending === undefined,
      query: '',
      direction: 1,
      selected: null,
      checked: new Set()
    };
    if (key) void refresh(model);
  }

  function selectFolder(id, file) {
    if (!model.key) {
      model.pendingFolder = id;
      return;
    }
    model.folder = locations().some(folder => folder.id === id) ? id : ALL;
    model.autoSelected = false;
    model.query = '';
    model.checked.clear();
    model.selected = file || matches()[0]?.id || null;
  }

  async function refresh(view) {
    if (!view.key) return;
    const request = view.request = (view.request || 0) + 1;
    try {
      const [items, folders] = await Promise.all([attachments.list(view.key), attachments.folders(view.key)]);
      if (model !== view || view.request !== request) return;
      view.files = items;
      view.folders = folders.sort((a, b) => a.name.localeCompare(b.name));
      view.error = '';
      if (!locations().some(folder => folder.id === view.folder)) view.folder = defaultFolder();
      if (view.autoSelected && view.folder !== ALL && !currentFiles().length && active().length) {
        view.folder = ALL;
      }
      if (!selected()) view.selected = matches()[0]?.id || null;
      if (viewing()) repaint();
    } catch (error) {
      if (model !== view || view.request !== request) return;
      view.error = error.message;
      if (viewing()) repaint();
    }
  }

  function repaint() {
    const focused = document.activeElement;
    const search = focused?.id === 'vault-search';
    const focusId = focused?.id;
    const action = focused?.closest('.vault-page') && focused.dataset.action;
    const id = focused?.dataset.id;
    render();
    if (focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
    else if (action) [...document.querySelectorAll('.vault-page [data-action]')].find(node => node.dataset.action === action && node.dataset.id === id)?.focus({ preventScroll: true });
    if (search) {
      const input = document.getElementById('vault-search');
      if (input) input.value = model.query;
    }
  }

  function categories() {
    const cards = [
      { id: ALL, title: 'Full context', subtitle: 'All sources', icon: 'layers', dropFolder: attachments.inbox },
      ...docs().map(doc => ({ id: doc.id, title: doc.title, subtitle: count(activeCount(doc.id)), icon: 'layers', dropFolder: doc.id })),
      ...(model.folders || []).map(folder => ({ id: folder.id, title: folder.name, subtitle: count(activeCount(folder.id)), icon: 'folder', dropFolder: folder.id }))
    ];
    return `<section class="vault-context-band" aria-labelledby="vault-context-heading">
      <h2 id="vault-context-heading" class="vault-section-heading">Categories</h2>
      <div class="vault-categories" role="group" aria-label="Context categories">
        ${cards.map(card => {
          const isSelected = model.folder === card.id;
          return `<button type="button" class="vault-category-card${isSelected ? ' selected' : ''}" data-action="vault-folder" data-id="${e(card.id)}" data-drop-folder="${e(card.dropFolder)}" aria-pressed="${isSelected}">
            <span class="vault-category-icon">${icon(card.icon, 18)}</span>
            <span class="vault-category-copy"><strong>${e(card.title)}</strong><small>${e(card.subtitle)}</small></span>
          </button>`;
        }).join('')}
      </div>
    </section>`;
  }

  function categoryBar() {
    const currentDoc = docs().find(doc => doc.id === model.folder);
    const isAll = model.folder === ALL;
    const isInbox = model.folder === attachments.inbox;
    const isTrash = model.folder === TRASH;
    const title = isAll ? 'Full context' : locationName(model.folder);
    const contextDoc = currentDoc
      ? { name: currentDoc.name, href: `#file/${encodeURIComponent(currentDoc.id)}` }
      : isAll && exportable() && docs().length
        ? { name: 'CONTEXT.md', href: '#file/master' }
        : null;
    const items = currentFiles();
    const totalBytes = items.reduce((sum, file) => sum + file.size, 0);
    const summaryLabel = `${isInbox || isTrash ? count(items.length) : sourceCount(items.length)} · ${fileSize(totalBytes)}`;
    const inboxTotal = activeCount(attachments.inbox);
    return `<div class="vault-category-bar">
      <div class="vault-category-meta">
        <h2 id="vault-folder-heading">${e(title)}</h2>
        ${contextDoc ? `
          <a class="vault-doc-link" href="${contextDoc.href}">${icon('file', 15)}<span>${e(contextDoc.name)}</span></a>
          <a class="vault-open-context" href="${contextDoc.href}">${icon('external', 14)}<span>Open context</span></a>
          <span class="vault-bar-sep" aria-hidden="true"></span>
        ` : ''}
        <span class="vault-summary">${e(summaryLabel)}</span>
      </div>
      <div class="vault-system-nav" aria-label="System folders">
        <button type="button" class="vault-system-btn${isInbox ? ' selected' : ''}" data-action="vault-folder" data-id="${e(attachments.inbox)}" data-drop-folder="${e(attachments.inbox)}" aria-pressed="${isInbox}">
          ${icon('inbox', 16)}<span>Inbox (${inboxTotal})</span>
        </button>
        <button type="button" class="vault-system-btn${isTrash ? ' selected' : ''}" data-action="vault-folder" data-id="${TRASH}" aria-pressed="${isTrash}">
          ${icon('trash', 16)}<span>Trash</span>
        </button>
      </div>
    </div>`;
  }

  function table() {
    const items = matches();
    const allChecked = Boolean(items.length && items.every(file => model.checked.has(file.id)));
    const rows = items.map(file => `<tr class="${file.id === model.selected ? 'selected' : ''}" data-vault-row="${e(file.id)}">
      <td><input type="checkbox" data-vault-check="${e(file.id)}" aria-label="Select ${e(file.name)}"${model.checked.has(file.id) ? ' checked' : ''}></td>
      <td><button type="button" class="vault-file-name" data-action="vault-select" data-id="${e(file.id)}" aria-pressed="${file.id === model.selected}" title="${e(file.name)}">${glyph(file.name)}<span>${e(file.name)}</span></button></td>
      <td>${fileSize(file.size)}</td><td>${sensitivity(file)}</td><td>${status(file)}</td>
      <td>${writable() ? `<details class="vault-row-menu"><summary aria-label="Actions for ${e(file.name)}">${icon('more', 16)}</summary><div>${(file.trashed ? [['restore', 'Restore', 'restore']] : [['copy', 'Copy', 'copy'], ['move', 'Move', 'forward'], ['rename', 'Rename', 'edit'], ['trash', 'Move to Trash', 'trash']])
        .map(([action, label, itemIcon]) => button(`vault-${action}`, label, itemIcon, 'vault-tool', `data-id="${e(file.id)}"`)).join('')}</div></details>` : ''}</td>
    </tr>`).join('');
    const empty = model.error ? `${e(model.error)} ${button('vault-reload', 'Retry', 'restore', 'vault-tool')}`
      : !model.files ? 'Loading files…' : model.query.trim() ? 'No matching files.' : model.folder === TRASH ? 'Trash is empty.' : 'No source files in this category yet.';
    return `<table class="vault-table"><thead><tr>
      <th scope="col"><input type="checkbox" id="vault-check-all" aria-label="Select all visible files"${allChecked ? ' checked' : ''}${!items.length ? ' disabled' : ''}></th>
      <th scope="col" aria-sort="${model.direction === 1 ? 'ascending' : 'descending'}">${button('vault-sort', `Name ${icon(model.direction === 1 ? 'up-arrow' : 'down-arrow', 13)}`, '', 'vault-sort')}</th>
      <th scope="col">Size</th><th scope="col">Sensitivity</th><th scope="col">Status</th><th scope="col"><span class="sr-only">Actions</span></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="6" class="vault-no-files">${empty}</td></tr>`}</tbody></table>`;
  }

  function toolbar() {
    if (!writable()) return '';
    const bulkCount = checked().length;
    if (model.folder === TRASH) {
      const total = bulkCount || Number(Boolean(selected()));
      return total > 0 ? button('vault-restore', 'Restore', 'restore', 'vault-tool') : '';
    }
    if (bulkCount > 0) {
      const tools = [
        ['copy', 'Copy', 'copy', true],
        ['move', 'Move', 'forward', true],
        ...(bulkCount === 1 ? [['rename', 'Rename', 'edit', true]] : []),
        ['trash', 'Delete', 'trash', true]
      ];
      return `<span class="vault-summary">${count(bulkCount)} selected</span>` +
        tools.map(([action, label, itemIcon]) => button(`vault-${action}`, label, itemIcon, 'vault-tool')).join('');
    }
    return button('vault-folder-new', 'New folder', 'folder-plus', 'vault-tool');
  }

  function inspector() {
    const file = selected();
    if (!file) return `<div class="vault-inspector-empty">${icon('file', 22)}<p>Select a file to inspect its source and permissions.</p></div>`;
    const location = file.trashed ? TRASH : effectiveFolder(file.folder);
    const categoryDoc = !file.trashed ? docs().find(doc => doc.id === location) : null;
    const localExtract = file.hasContext && !file.trashed;
    const linkedHtml = categoryDoc
      ? `<a href="#file/${encodeURIComponent(categoryDoc.id)}">${e(categoryDoc.name)}</a>`
      : localExtract
        ? `<a href="${localContextLink(file.id)}">${e(attachments.contextDocument(file).name)}</a>`
        : '—';
    const storageOrigin = cloudStorage() ? 'Cloud Storage' : 'On this device';
    const locationLabel = location === model.folder && location !== TRASH
      ? storageOrigin
      : `${storageOrigin} · ${e(locationName(location))}`;
    const details = file.trashed ? 'Restore this file to make its context available again.' : file.error;
    const docTitle = attachments.contextDocument(file).title;
    return `<header class="vault-inspector-head">${glyph(file.name, true)}<div><h3>${e(file.name)}</h3><p>${fileType(file)} · ${fileSize(file.size)}</p></div></header>
      <div class="vault-preview" data-preview-id="${e(file.id)}">
        <div class="vault-paper">
          <strong>${e(docTitle)}</strong>
          <span class="vault-paper-sub">${e(fileType(file))} · ${e(statusLabel(file.status))}</span>
          <div class="vault-paper-lines" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></div>
        </div>
      </div>
      <div class="vault-inspector-actions">
        <a class="vault-primary vault-open-original" id="vault-original" aria-disabled="true">${icon('external', 16)}<span>Open original</span></a>
        ${location !== model.folder ? button('vault-folder', 'Show in folder', 'folder', 'vault-secondary vault-show-folder', `data-id="${e(location)}" data-file="${e(file.id)}"`) : ''}
      </div>
      <dl class="vault-details">
        <div><dt>Location</dt><span class="vault-detail-sep" aria-hidden="true">·</span><dd>${locationLabel}</dd></div>
        <div><dt>Sensitivity</dt><span class="vault-detail-sep" aria-hidden="true">·</span><dd>${writable() && !file.trashed ? `<select id="vault-sensitivity" aria-label="File sensitivity">${options(Object.entries(attachments.levels), file.sensitivity)}</select>` : sensitivity(file)}</dd></div>
        <div><dt>Status</dt><span class="vault-detail-sep" aria-hidden="true">·</span><dd>${status(file)}</dd></div>
        <div><dt>Linked context</dt><span class="vault-detail-sep" aria-hidden="true">·</span><dd>${linkedHtml}</dd></div>
      </dl>
      ${details ? `<div class="vault-inspector-note"><p>${e(details)}</p>${!file.trashed && writable() ? button('vault-retry', 'Retry indexing', 'restore', 'vault-tool', `data-id="${e(file.id)}"`) : ''}</div>` : ''}
      <label class="vault-access">
        ${icon('shield', 16)}
        <span class="vault-access-prefix">AI access <span aria-hidden="true">·</span></span>
        <select id="vault-access" aria-label="AI access"${writable() && !file.trashed ? '' : ' disabled'}>
          <option value="mcp"${file.access === 'mcp' ? ' selected' : ''}>MCP + Local AI</option>
          <option value="local"${file.access === 'local' ? ' selected' : ''}>Local only</option>
          <option value="off"${file.access === 'off' ? ' selected' : ''}>Blocked</option>
        </select>
        ${icon('down', 14)}
      </label>`;
  }

  function explorer() {
    const showDropzone = writable() && model.folder !== TRASH && !currentFiles().length;
    return `${categories()}${categoryBar()}<div class="vault">
      <section class="vault-explorer" aria-labelledby="vault-folder-heading">
        <div class="vault-toolbar"><div class="vault-tools">${toolbar()}</div>
          <label class="vault-search">${icon('search', 16)}<input id="vault-search" type="search" placeholder="Search files..." aria-label="Search files" autocomplete="off" value="${e(model.query)}"></label>
        </div>
        ${showDropzone ? button('vault-add', cloudStorage() ? 'Drop files here to upload to cloud' : 'Drop files here to store locally', 'upload-cloud', 'vault-drop') : ''}
        <div class="vault-table-wrap">${table()}</div>
        <p class="vault-footer">${icon('lock', 14)} ${cloudStorage() ? 'Uploaded files are stored in Google Cloud Storage.' : 'Original files stay on this device.'}</p>
      </section>
      <aside class="vault-inspector" aria-label="File inspector">${inspector()}</aside>
    </div>`;
  }

  function extracted() {
    const id = contextId();
    const items = active().filter(file => file.hasContext);
    const file = id && items.find(item => item.id === id);
    return `<section class="vault-context-reader">
      <a class="vault-inline" href="#library">${icon('back', 16)} Context library</a>
      ${file ? `<header><h2>${e(attachments.contextDocument(file).name)}</h2><p>Extracted from <button type="button" class="vault-inline" data-action="vault-original-location" data-id="${e(file.id)}">${e(file.name)}</button> · ${e(attachments.levels[file.sensitivity])}</p></header>
        <div id="vault-context-content" data-id="${e(file.id)}"></div>`
        : `<p class="vault-empty" role="status">${model.files ? 'This context is unavailable.' : 'Loading context…'}</p>`}
    </section>`;
  }

  function hydrate() {
    if (imageUrl) URL.revokeObjectURL(imageUrl);
    imageUrl = null;
    if (!viewing()) return;
    const preview = document.querySelector('[data-preview-id]');
    const context = document.getElementById('vault-context-content');
    const visible = preview || context;
    const all = document.getElementById('vault-check-all');
    if (all) all.indeterminate = !all.checked && checked().length > 0;
    if (!visible || !model.key) return;
    const id = preview?.dataset.previewId ?? context.dataset.id;
    attachments.file(model.key, { id }).then(entry => {
      if (!visible.isConnected || !entry) return;
      if (context) {
        if (entry.trashed || !entry.content) return;
        context.innerHTML = attachments.excerpts(entry).map(section => `<section class="vault-passage"><h3>${e(section.heading)}</h3><p>${e(section.text)}</p></section>`).join('');
        return;
      }
      const image = /^image\/(png|jpeg|gif|webp|bmp|avif)$/.test(entry.type);
      const pdf = entry.blob.type === 'application/pdf' || /\.pdf$/i.test(entry.name);
      const link = document.getElementById('vault-original');
      if (link) {
        if (image || pdf || entry.readable) {
          const safeType = image ? entry.type : pdf ? 'application/pdf' : 'text/plain';
          imageUrl = URL.createObjectURL(entry.blob.slice(0, entry.size, safeType));
          link.href = imageUrl;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.removeAttribute('aria-disabled');
        } else {
          link.href = '#';
          link.dataset.action = 'vault-download';
          link.dataset.id = id;
          link.removeAttribute('aria-disabled');
        }
      }
      if (image) preview.innerHTML = `<img alt="${e(entry.name)}" src="${imageUrl}">`;
      else if (entry.content) preview.innerHTML = `<div class="vault-paper has-content"><strong>${e(attachments.contextDocument(entry).title)}</strong><pre>${e(entry.content.slice(0, 1800))}</pre></div>`;
    }).catch(error => { if (visible.isConnected) toast(error.message); });
  }

  async function finishImport(view, stored) {
    for (const file of stored) {
      await attachments.process(view.key, file.id);
      if (model === view && viewing()) await refresh(view);
    }
  }

  async function importFiles(items, targetFolder) {
    const view = model;
    if (!writable() || !view.key) return;
    const folder = targetFolder !== undefined && targetFolder !== ALL && targetFolder !== TRASH
      ? effectiveFolder(targetFolder)
      : destination();
    try {
      const stored = await attachments.store(view.key, folder, items);
      if (model === view) {
        if (targetFolder !== undefined && targetFolder !== ALL && targetFolder !== TRASH) view.folder = folder;
        else if (view.folder === TRASH) view.folder = attachments.inbox;
        view.autoSelected = false;
        view.query = '';
        view.selected = stored[0].id;
        view.checked.clear();
        toast(`${count(stored.length)} ${cloudStorage() ? 'uploaded to cloud storage.' : 'saved locally.'}`);
        await refresh(view);
      }
      await finishImport(view, stored);
    } catch (error) {
      if (model === view) toast(error.message);
    }
  }

  function chooseFolder(id, file) {
    selectFolder(id, file);
    if (contextId()) location.hash = 'library';
    else repaint();
  }

  const operationLabels = { 'folder-new': 'New folder', copy: 'Copy files', move: 'Move files', rename: 'Rename file', trash: 'Move to Trash', restore: 'Restore files' };
  let operation;

  function openOperation(action, id) {
    if (!writable()) return;
    const entries = id ? files().filter(file => file.id === id) : checked().length ? checked() : [selected()].filter(Boolean);
    if (action !== 'folder-new' && !entries.length) return;
    if (action === 'rename' && entries.length !== 1) return;
    const folders = locations().filter(folder => folder.id !== ALL && folder.id !== TRASH);
    const nameField = ['folder-new', 'rename'].includes(action);
    const move = ['move', 'copy'].includes(action);
    operation = { view: model, entries, action };
    const fields = nameField ? `<label>${action === 'folder-new' ? 'Folder name' : 'File name'}<input name="name" required maxlength="255" value="${action === 'rename' ? e(entries[0].name) : ''}" autofocus></label>`
      : move ? `<label>Destination<select name="folder" autofocus>${options(folders.map(folder => [folder.id, folder.name]), destination())}</select></label>`
        : `<p class="dialog-intro">${action === 'trash' ? 'Linked context will be excluded from retrieval immediately.' : 'Files will return to their original folders.'}</p>`;
    const submitLabel = { 'folder-new': 'Create folder', copy: 'Copy', move: 'Move', rename: 'Rename', trash: 'Move to Trash', restore: 'Restore' }[action];
    modal('vault-operation', operationLabels[action], entries.length ? entries.map(entry => e(entry.name)).join(', ') : '', `<form id="vault-operation" class="form">${fields}<p class="form-error" role="alert" hidden></p></form>`,
      `${button('close', 'Cancel', '', 'vault-secondary')}<button type="submit" class="vault-primary" form="vault-operation">${submitLabel}</button>`);
  }

  async function submit(form) {
    const { view, entries, action } = operation || {};
    if (!view?.key || view !== model || !writable()) return;
    const control = document.querySelector('[form="vault-operation"]');
    if (!control || control.disabled) return;
    const values = new FormData(form);
    const name = values.get('name')?.trim();
    if (values.has('name') && (!name || /[\\/\u0000-\u001f]/.test(name) || ['.', '..'].includes(name))) {
      formError(form, 'Enter a valid name without slashes.');
      return;
    }
    control.disabled = true;
    try {
      let updated = [];
      if (action === 'folder-new') {
        view.folder = await attachments.createFolder(view.key, name, locations().map(folder => folder.name));
        view.autoSelected = false;
        view.selected = null;
        view.query = '';
      } else {
        updated = await attachments.change(view.key, entries.map(file => file.id), action, name ?? values.get('folder'));
        view.selected = updated.find(file => !file.trashed && inFolder(file))?.id;
      }
      view.checked.clear();
      if (form.isConnected) document.getElementById('dialog').close();
      if (model === view) {
        toast(action === 'folder-new' ? 'Folder created.' : action === 'trash' ? `${count(entries.length)} moved to Trash.` : 'Changes saved.');
        await refresh(view);
      }
      if (action === 'copy' || action === 'restore') await finishImport(view, updated);
    } catch (error) {
      if (form.isConnected) formError(form, error.message);
    } finally {
      control.disabled = false;
    }
  }

  async function changeSetting(action, value) {
    const file = selected();
    const view = model;
    if (!writable() || !file || file.trashed) return;
    try {
      await attachments.change(view.key, [file.id], action, value);
      if (model === view) toast(action === 'access' ? 'AI access updated.' : 'Sensitivity updated.');
    } catch (error) {
      if (model === view) toast(error.message);
    } finally {
      if (model === view) await refresh(view);
    }
  }

  function search(input) {
    model.query = input.value;
    if (!selected()) model.selected = matches()[0]?.id || null;
    const tools = document.querySelector('.vault-tools');
    if (tools) tools.innerHTML = toolbar();
    const wrap = document.querySelector('.vault-table-wrap');
    if (wrap) wrap.innerHTML = table();
    const panel = document.querySelector('.vault-inspector');
    if (panel) panel.innerHTML = inspector();
    hydrate();
  }

  const actions = {
    'vault-add': () => document.getElementById('vault-picker')?.click(),
    'vault-folder': ({ id, file }) => chooseFolder(id, file),
    'vault-original-location': ({ id }) => {
      const item = active().find(file => file.id === id);
      if (item) chooseFolder(effectiveFolder(item.folder), item.id);
    },
    'vault-select': ({ id }) => {
      if (model.selected === id) return;
      model.selected = id;
      repaint();
    },
    'vault-sort': () => { model.direction *= -1; repaint(); },
    'vault-reload': () => refresh(model),
    'vault-retry': async ({ id }) => {
      const view = model;
      if (!writable()) return;
      try {
        await attachments.process(view.key, id, true);
        if (model === view) await refresh(view);
      } catch (error) { if (model === view) toast(error.message); }
    },
    'vault-download': async ({ id }) => {
      const key = model.key;
      try {
        const entry = await attachments.file(key, { id });
        if (entry && model.key === key) download(entry.blob, entry.name);
      } catch (error) { if (model.key === key) toast(error.message); }
    },
    ...Object.fromEntries(Object.keys(operationLabels).map(action => [`vault-${action}`, ({ id }) => openOperation(action, id)]))
  };

  function change(control) {
    if (control.id === 'vault-picker') return void importFiles([...control.files]);
    if (control.id === 'vault-access') return void changeSetting('access', control.value);
    if (control.id === 'vault-sensitivity') return void changeSetting('sensitivity', control.value);
    if (control.id === 'vault-check-all') {
      for (const file of matches()) control.checked ? model.checked.add(file.id) : model.checked.delete(file.id);
    } else if (control.hasAttribute('data-vault-check')) {
      const id = control.dataset.vaultCheck;
      if (control.checked) {
        model.checked.add(id);
        model.selected = id;
      } else model.checked.delete(id);
    } else return;
    const id = control.dataset.vaultCheck;
    repaint();
    if (id) [...document.querySelectorAll('[data-vault-check]')].find(input => input.dataset.vaultCheck === id)?.focus({ preventScroll: true });
  }

  return {
    sync, selectFolder, explorer, extracted, hydrate, actions, submit, search, change, importFiles,
    refresh: () => refresh(model), contextLink: localContextLink, folderName: locationName
  };
};

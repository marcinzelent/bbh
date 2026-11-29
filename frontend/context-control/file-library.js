'use strict';

window.ContextFileLibrary = function ({ attachments, icon, e, button, options, fileSize, download, modal, formError, toast, render, workspace, docs, writable, tab, viewing, contextId }) {
  const ALL = ':all';
  const TRASH = ':trash';
  const statusLabels = { queued: 'Processing', indexed: 'Indexed', stored: 'Stored only', failed: 'Needs review' };
  const baseFolders = [{ id: ALL, name: 'All files' }, { id: attachments.inbox, name: 'Inbox' }];
  const trashFolder = { id: TRASH, name: 'Trash' };
  const localContextLink = id => `#library/context/${encodeURIComponent(id)}`;
  let model = {};
  let imageUrl;

  function locations() {
    return [...baseFolders, ...docs().map(doc => ({ id: doc.id, name: doc.title })), ...(model.folders || []), trashFolder];
  }

  const locationName = id => locations().find(folder => folder.id === id)?.name || 'Inbox';
  const files = () => model.files || [];
  const active = () => files().filter(file => !file.trashed);
  const effectiveFolder = folder => locations().some(location => location.id === folder) ? folder : attachments.inbox;
  const inFolder = file => model.folder === TRASH ? file.trashed : !file.trashed && (model.folder === ALL || effectiveFolder(file.folder) === model.folder);
  const currentFiles = () => files().filter(inFolder);
  const matches = () => currentFiles().filter(file => file.name.toLocaleLowerCase().includes(model.query.trim().toLocaleLowerCase()))
    .sort((first, second) => model.direction * first.name.localeCompare(second.name, undefined, { numeric: true }));
  const selected = () => matches().find(file => file.id === model.selected);
  const checked = () => matches().filter(file => model.checked.has(file.id));
  const destination = () => model.folder === ALL || model.folder === TRASH ? attachments.inbox : model.folder;
  const mark = (name) => name.includes('.') ? name.split('.').at(-1).slice(0, 4).toUpperCase() : '';
  const fileType = file => ({ PDF: 'PDF document', DOCX: 'Word document', XLSX: 'Excel workbook', PPTX: 'PowerPoint presentation', MD: 'Markdown document' }[mark(file.name)] || (mark(file.name) ? `${mark(file.name)} file` : 'File'));
  const glyph = (name, large = false) => `<span class="vault-file-glyph${large ? ' large' : ''}" aria-hidden="true">${icon('original', large ? 43 : 31)}<span>${e(mark(name))}</span></span>`;
  const status = file => `<span class="vault-status ${e(file.status)}"><i></i>${statusLabels[file.status]}</span>`;
  const sensitivity = file => `<span class="vault-sensitivity">${e(attachments.levels[file.sensitivity])}</span>`;
  const count = number => `${number} ${number === 1 ? 'file' : 'files'}`;

  function sync() {
    const key = workspace();
    if (model.key === key) return;
    model = { key, folder: ALL, query: '', direction: 1, selected: null, checked: new Set() };
    if (key) void refresh(model);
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
      if (!locations().some(folder => folder.id === view.folder)) view.folder = ALL;
      if (!view.selected) view.selected = matches()[0]?.id;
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
    const action = focused?.closest('.vault') && focused.dataset.action;
    const id = focused?.dataset.id;
    render();
    if (focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
    else if (action) [...document.querySelectorAll('.vault [data-action]')].find(node => node.dataset.action === action && node.dataset.id === id)?.focus({ preventScroll: true });
    if (search) {
      const input = document.getElementById('vault-search');
      if (input) input.value = model.query;
    }
  }

  function sidebar() {
    return `<nav class="vault-folders" aria-label="File folders">${locations().map(folder => {
      const selected = model.folder === folder.id;
      return `<button type="button" class="vault-folder${selected ? ' selected' : ''}" data-action="vault-folder" data-id="${e(folder.id)}"${selected ? ' aria-current="true"' : ''}>
        ${icon(folder.id === TRASH ? 'trash' : 'folder', 21)}<span>${e(folder.name)}</span>${folder.id === attachments.inbox ? `<small>${active().filter(file => effectiveFolder(file.folder) === attachments.inbox).length}</small>` : ''}
      </button>`;
    }).join('')}</nav>`;
  }

  function table() {
    const items = matches();
    const allChecked = Boolean(items.length && items.every(file => model.checked.has(file.id)));
    const rows = items.map(file => `<tr class="${file.id === model.selected ? 'selected' : ''}" data-vault-row="${e(file.id)}">
      <td><input type="checkbox" data-vault-check="${e(file.id)}" aria-label="Select ${e(file.name)}"${model.checked.has(file.id) ? ' checked' : ''}></td>
      <td><button type="button" class="vault-file-name" data-action="vault-select" data-id="${e(file.id)}" aria-pressed="${file.id === model.selected}" title="${e(file.name)}">${glyph(file.name)}<span>${e(file.name)}</span></button></td>
      <td>${fileSize(file.size)}</td><td>${sensitivity(file)}</td><td>${status(file)}</td>
      <td>${writable() ? `<details class="vault-row-menu"><summary aria-label="Actions for ${e(file.name)}">${icon('more', 18)}</summary><div>${(file.trashed ? [['restore', 'Restore', 'restore']] : [['copy', 'Copy', 'copy'], ['move', 'Move', 'forward'], ['rename', 'Rename', 'edit'], ['trash', 'Move to Trash', 'trash']])
        .map(([action, label, glyph]) => button(`vault-${action}`, label, glyph, 'vault-tool', `data-id="${e(file.id)}"`)).join('')}</div></details>` : ''}</td>
    </tr>`).join('');
    const empty = model.error ? `${e(model.error)} ${button('vault-reload', 'Retry', 'restore', 'vault-tool')}`
      : !model.files ? 'Loading files…' : model.query.trim() ? 'No matching files.' : model.folder === TRASH ? 'Trash is empty.' : 'No files in this folder.';
    return `<table class="vault-table"><thead><tr>
      <th scope="col"><input type="checkbox" id="vault-check-all" aria-label="Select all visible files"${allChecked ? ' checked' : ''}${!items.length ? ' disabled' : ''}></th>
      <th scope="col" aria-sort="${model.direction === 1 ? 'ascending' : 'descending'}">${button('vault-sort', `Name ${icon(model.direction === 1 ? 'up-arrow' : 'down-arrow', 15)}`, '', 'vault-sort')}</th>
      <th scope="col">Size</th><th scope="col">Sensitivity</th><th scope="col">Status</th><th scope="col"><span class="sr-only">Actions</span></th>
    </tr></thead><tbody>${rows || `<tr><td colspan="6" class="vault-no-files">${empty}</td></tr>`}</tbody></table>`;
  }

  function toolbar() {
    const total = checked().length || Number(Boolean(selected()));
    const tools = model.folder === TRASH ? [['restore', 'Restore', 'restore', total > 0]] : [
      ['folder-new', 'New folder', 'folder-plus', true], ['copy', 'Copy', 'copy', total > 0],
      ['move', 'Move', 'forward', total > 0], ['rename', 'Rename', 'edit', total === 1], ['trash', 'Delete', 'trash', total > 0]
    ];
    return writable() ? tools.map(([action, label, glyph, enabled]) => button(`vault-${action}`, label, glyph, 'vault-tool', enabled ? '' : 'disabled')).join('') : '';
  }

  function inspector() {
    const file = selected();
    if (!file) return `<div class="vault-inspector-empty">${icon('file', 28)}<p>Select a file to see its preview and details.</p></div>`;
    const location = file.trashed ? TRASH : effectiveFolder(file.folder);
    const linked = file.hasContext && !file.trashed;
    const details = file.trashed ? 'Restore this file to make its context available again.' : file.error;
    return `<header class="vault-inspector-head">${glyph(file.name, true)}<div><h3>${e(file.name)}</h3><p>${fileType(file)} · ${fileSize(file.size)}</p></div></header>
      <div class="vault-preview" data-preview-id="${e(file.id)}"><div class="vault-paper">${glyph(file.name, true)}<p>Preview unavailable</p></div></div>
      <div class="vault-inspector-actions">
        <a class="vault-primary" id="vault-original" aria-disabled="true">${icon('external', 17)}Open original</a>
        ${button('vault-folder', 'Show in folder', 'folder', 'vault-tool', `data-id="${e(location)}" data-file="${e(file.id)}"`)}
      </div>
      <dl class="vault-details">
        <div><dt>Location</dt><dd>On this device · ${e(locationName(location))}</dd></div>
        <div><dt>Sensitivity</dt><dd>${writable() && !file.trashed ? `<select id="vault-sensitivity" aria-label="File sensitivity">${options(Object.entries(attachments.levels), file.sensitivity)}</select>` : sensitivity(file)}</dd></div>
        <div><dt>Status</dt><dd>${status(file)}</dd></div>
        <div><dt>Linked context</dt><dd>${linked ? `<a href="${localContextLink(file.id)}">${e(attachments.contextDocument(file).name)}</a>` : '—'}</dd></div>
      </dl>
      ${details ? `<div class="vault-inspector-note"><p>${e(details)}</p>${!file.trashed && writable() ? button('vault-retry', 'Retry indexing', 'restore', 'vault-tool', `data-id="${e(file.id)}"`) : ''}</div>` : ''}
      <label class="vault-access">${icon('lock', 19)}<span>AI access</span><select id="vault-access" aria-label="AI access"${writable() && !file.trashed ? '' : ' disabled'}><option value="local"${file.access === 'local' ? ' selected' : ''}>Local only</option><option value="off"${file.access === 'off' ? ' selected' : ''}>No AI access</option></select></label>`;
  }

  function explorer() {
    const name = e(locationName(model.folder));
    const items = currentFiles();
    return `<div class="vault">${sidebar()}<section class="vault-explorer" aria-label="File explorer">
      <div class="vault-breadcrumb">Files <span>/</span> <strong>${name}</strong></div>
      <h2>${name}</h2><p class="vault-summary">${count(items.length)} · ${fileSize(items.reduce((sum, file) => sum + file.size, 0))}</p>
      <div class="vault-toolbar"><div class="vault-tools">${toolbar()}</div>
        <label class="vault-search">${icon('search', 17)}<input id="vault-search" type="search" placeholder="Search files…" aria-label="Search this folder" autocomplete="off" value="${e(model.query)}"></label>
      </div>
      ${writable() && model.folder !== TRASH ? button('vault-add', 'Drop files here to save locally', 'upload-cloud', 'vault-drop') : ''}
      <div class="vault-table-wrap">${table()}</div>
      <p class="vault-footer">${icon('info', 17)} Original files stay on this device.</p>
    </section><aside class="vault-inspector" aria-label="File inspector">${inspector()}</aside></div>`;
  }

  function extracted() {
    const id = contextId();
    const items = active().filter(file => file.hasContext);
    const file = id && items.find(item => item.id === id);
    if (id) return `<section class="vault-context vault-context-reader">
      <a class="vault-inline" href="#library/context">${icon('back', 17)} All context</a>
      ${file ? `<header><h2>${e(attachments.contextDocument(file).name)}</h2><p>Extracted from <button type="button" class="vault-inline" data-action="vault-original-location" data-id="${e(file.id)}">${e(file.name)}</button> · ${e(attachments.levels[file.sensitivity])}</p></header>
        <div id="vault-context-content" data-id="${e(file.id)}"></div>`
        : `<p class="vault-empty" role="status">${model.files ? 'This context is unavailable.' : 'Loading context…'}</p>`}
    </section>`;
    return `<section class="vault-context-section"><header><h2>Extracted context</h2><span>${items.length}</span></header>
      ${items.length ? `<ul class="vault-context-list">${items.map(item => `<li><a href="${localContextLink(item.id)}">${icon('file', 22)}<span><strong>${e(attachments.contextDocument(item).name)}</strong><small>${e(item.name)} · ${e(locationName(effectiveFolder(item.folder)))}</small></span>${sensitivity(item)}${icon('chevron', 16)}</a></li>`).join('')}</ul>`
        : '<p class="vault-empty">Indexed originals will appear here.</p>'}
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
      if (image) preview.innerHTML = `<img alt="${e(entry.name)}" src="${imageUrl}">`;
      else if (entry.content) preview.innerHTML = `<div class="vault-paper"><strong>${e(attachments.contextDocument(entry).title)}</strong><pre>${e(entry.content.slice(0, 1800))}</pre></div>`;
    }).catch(error => { if (visible.isConnected) toast(error.message); });
  }

  async function finishImport(view, stored) {
    for (const file of stored) {
      await attachments.process(view.key, file.id);
      if (model === view && viewing()) await refresh(view);
    }
  }

  async function importFiles(items) {
    const view = model;
    if (!writable() || !view.key) return;
    try {
      const stored = await attachments.store(view.key, destination(), items);
      if (model === view) {
        if (view.folder === TRASH) view.folder = attachments.inbox;
        view.query = '';
        view.selected = stored[0].id;
        view.checked.clear();
        toast(`${count(stored.length)} saved locally.`);
        await refresh(view);
      }
      await finishImport(view, stored);
    } catch (error) {
      if (model === view) toast(error.message);
    }
  }

  function chooseFolder(id, file) {
    model.folder = id;
    model.query = '';
    model.checked.clear();
    model.selected = file || matches()[0]?.id;
    if (tab() === 'context') location.hash = 'library';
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
        : `<p>${action === 'trash' ? 'Linked context will be excluded from retrieval immediately.' : 'Files will return to their original folders.'}</p>`;
    const submitLabel = { 'folder-new': 'Create folder', copy: 'Copy', move: 'Move', rename: 'Rename', trash: 'Move to Trash', restore: 'Restore' }[action];
    modal('vault-operation', operationLabels[action], entries.length ? entries.map(entry => e(entry.name)).join(', ') : '', `<form id="vault-operation" class="form">${fields}<p class="form-error" role="alert" hidden></p></form>`,
      `${button('close', 'Cancel', '', 'vault-secondary')}<button type="submit" class="vault-primary" form="vault-operation">${submitLabel}</button>`);
    document.getElementById('dialog').classList.add('vault-dialog');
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
    if (!selected()) model.selected = matches()[0]?.id;
    document.querySelector('.vault-tools').innerHTML = toolbar();
    document.querySelector('.vault-table-wrap').innerHTML = table();
    document.querySelector('.vault-inspector').innerHTML = inspector();
    hydrate();
  }

  const actions = {
    'vault-add': () => document.getElementById('vault-picker')?.click(),
    'vault-folder': ({ id, file }) => chooseFolder(id, file),
    'vault-original-location': ({ id }) => {
      const item = active().find(file => file.id === id);
      if (item) chooseFolder(effectiveFolder(item.folder), item.id);
    },
    'vault-select': ({ id }) => { model.selected = id; repaint(); },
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

  return { sync, explorer, extracted, hydrate, actions, submit, search, change, importFiles, refresh: () => refresh(model), contextLink: localContextLink };
};

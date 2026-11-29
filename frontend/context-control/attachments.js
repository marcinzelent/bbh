'use strict';

window.ContextAttachments = (() => {
  const limit = 25_000_000;
  const batchLimit = 10;
  const contextLimit = 200_000;
  const inbox = '';
  const levels = { public: 'Public', internal: 'Internal', confidential: 'Confidential', secret: 'Secret' };
  const contextLevels = { public: 'low', internal: 'medium', confidential: 'high', secret: 'high' };
  const textExtension = /\.(txt|md|markdown|csv|tsv|json|log|xml|ya?ml)$/i;
  const parsedExtension = /\.(pdf|docx|pptx|xlsx|eml)$/i;
  const localHosts = ['127.0.0.1', 'localhost', '[::1]'];
  const isText = (file) => textExtension.test(file.name) || /^text\/(plain|markdown|csv|tab-separated-values)(;|$)/i.test(file.type);
  let connection;
  let syncHooks = { gateway: () => null, folderName: () => '', cloudStorage: () => false };

  function configure(hooks = {}) {
    syncHooks = { ...syncHooks, ...hooks };
  }

  function isCloudStorage() {
    return Boolean(syncHooks.cloudStorage?.() && syncHooks.gateway?.()?.uploadLibraryBlob);
  }

  function database() {
    if (connection) return connection;
    connection = new Promise((resolve, reject) => {
      const request = indexedDB.open('context-control.attachments', 2);
      request.onupgradeneeded = (event) => {
        const db = request.result;
        const files = event.oldVersion ? request.transaction.objectStore('files') : db.createObjectStore('files', { keyPath: ['workspace', 'folder', 'id'] });
        if (!event.oldVersion) files.createIndex('folder', ['workspace', 'folder']);
        files.createIndex('source', ['workspace', 'id'], { unique: true });
        files.createIndex('workspace', 'workspace');
        const folders = db.createObjectStore('folders', { keyPath: ['workspace', 'id'] });
        folders.createIndex('workspace', 'workspace');
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => { db.close(); connection = null; };
        resolve(db);
      };
      request.onerror = () => reject(new Error('Local file storage is unavailable.'));
      request.onblocked = () => reject(new Error('Close other Context Control tabs to update local file storage.'));
    }).catch(error => { connection = null; throw error; });
    return connection;
  }

  function defaults(entry) {
    return { sensitivity: 'internal', access: 'mcp', status: 'queued', type: entry.blob.type, ...entry };
  }

  function metadata(entry) {
    const { blob, content, ...file } = defaults(entry);
    return { ...file, hasContext: Boolean(content) };
  }

  async function read(store, query) {
    const db = await database();
    return new Promise((resolve, reject) => {
      const request = query(db.transaction(store).objectStore(store));
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(new Error('The local library could not be read.'));
    });
  }

  async function write(store, update) {
    const db = await database();
    return new Promise((resolve, reject) => {
      const transaction = db.transaction(store, 'readwrite');
      const items = transaction.objectStore(store);
      let result;
      let failure;
      transaction.oncomplete = () => resolve(result);
      transaction.onabort = () => reject(failure || new Error('The change could not be saved. Check available browser storage.'));
      const commit = callback => {
        try { result = callback(); } catch (error) { failure = error; transaction.abort(); }
      };
      commit(() => update(items, commit));
    });
  }

  async function store(workspace, folder, files) {
    if (!workspace || typeof folder !== 'string') throw new Error('Choose an available workspace.');
    if (!files.length) throw new Error('Choose at least one file.');
    if (files.length > batchLimit) throw new Error(`Choose up to ${batchLimit} files at a time.`);
    const oversized = files.find(file => file.size > limit);
    if (oversized) throw new Error(`${oversized.name} exceeds the 25 MB file limit.`);
    const entries = files.map(file => defaults({
      workspace, folder, id: window.ContextServices.id(), name: file.name, size: file.size,
      readable: isText(file), added: Date.now(), blob: file.slice(0, file.size, file.type)
    }));
    await write('files', items => { for (const entry of entries) items.add(entry); });
    if (isCloudStorage()) {
      const client = syncHooks.gateway();
      const folderLabel = syncHooks.folderName?.(folder) || '';
      await Promise.all(entries.map(entry => client.uploadLibraryBlob(entry.id, entry.blob, {
        name: entry.name,
        folder: entry.folder || '',
        folderName: folderLabel,
        sensitivity: entry.sensitivity,
        access: entry.access
      })));
    }
    return entries.map(metadata);
  }

  async function list(workspace, folder) {
    const rows = await read('files', items => folder === undefined
      ? items.index('workspace').getAll(workspace)
      : items.index('folder').getAll([workspace, folder]));
    const localItems = rows.filter(row => folder === undefined || !row.trashed).map(metadata);
    if (isCloudStorage() && syncHooks.gateway()?.listLibraryFiles) {
      try {
        const cloudRows = await syncHooks.gateway().listLibraryFiles();
        if (Array.isArray(cloudRows)) {
          const seen = new Set(localItems.map(item => item.id));
          for (const item of cloudRows) {
            if (!item || seen.has(item.id)) continue;
            if (folder !== undefined && (item.trashed || (item.folder || '') !== folder)) continue;
            localItems.push({
              workspace,
              folder: item.folder || '',
              id: item.id,
              name: item.name,
              size: item.size || 0,
              type: item.type || 'application/octet-stream',
              readable: isText({ name: item.name, type: item.type || '' }),
              added: item.added || 0,
              sensitivity: item.sensitivity || 'internal',
              access: item.access || 'mcp',
              status: item.status || 'stored',
              trashed: Boolean(item.trashed),
              hasContext: Boolean(item.hasContext),
              storedInCloud: true
            });
          }
        }
      } catch {
        // Keep local IndexedDB list when cloud listing is temporarily unreachable.
      }
    }
    return localItems.sort((a, b) => b.added - a.added || a.name.localeCompare(b.name));
  }

  async function file(workspace, { id }) {
    const row = await read('files', items => items.index('source').get([workspace, id]));
    if (row) return defaults(row);
    if (isCloudStorage() && syncHooks.gateway()?.fetchLibraryBlob && syncHooks.gateway()?.listLibraryFiles) {
      try {
        const client = syncHooks.gateway();
        const [cloudRows, blob] = await Promise.all([client.listLibraryFiles(), client.fetchLibraryBlob(id)]);
        const meta = Array.isArray(cloudRows) ? cloudRows.find(item => item.id === id) : null;
        if (!meta || !blob) return null;
        return defaults({
          workspace,
          folder: meta.folder || '',
          id: meta.id,
          name: meta.name,
          size: meta.size || blob.size,
          type: meta.type || blob.type || 'application/octet-stream',
          readable: isText({ name: meta.name, type: meta.type || blob.type || '' }),
          added: meta.added || Date.now(),
          sensitivity: meta.sensitivity || 'internal',
          access: meta.access || 'mcp',
          status: meta.status || 'stored',
          trashed: Boolean(meta.trashed),
          blob,
          storedInCloud: true
        });
      } catch {
        return null;
      }
    }
    return null;
  }

  const folders = workspace => read('folders', items => items.index('workspace').getAll(workspace));

  function createFolder(workspace, name, reserved) {
    return write('folders', (items, commit) => {
      const request = items.index('workspace').getAll(workspace);
      request.onsuccess = () => commit(() => {
        const names = [...reserved, ...request.result.map(folder => folder.name)];
        if (names.some(label => label.toLocaleLowerCase() === name.toLocaleLowerCase())) throw new Error('A folder with this name already exists.');
        const id = `folder-${window.ContextServices.id()}`;
        items.add({ workspace, id, name });
        return id;
      });
    });
  }

  function renameTarget(entry, name) {
    const extension = entry.name.lastIndexOf('.');
    if (extension < 1) return name;
    const suffix = entry.name.slice(extension);
    return name.toLowerCase().endsWith(suffix.toLowerCase()) ? name : name + suffix;
  }

  function copyName(entry, names) {
    const dot = entry.name.lastIndexOf('.');
    const stem = dot > 0 ? entry.name.slice(0, dot) : entry.name;
    let name = renameTarget(entry, `${stem} copy`);
    for (let number = 2; names.has(name); number += 1) name = renameTarget(entry, `${stem} copy ${number}`);
    return name;
  }

  async function syncEntryToBackend(entry, { includeContent = false } = {}) {
    const client = syncHooks.gateway?.();
    if (!client?.syncLibraryFile || !entry?.id) return;
    try {
      if (entry.trashed || entry.access === 'off') {
        await client.removeLibraryFile(entry.id);
        return;
      }
      const folderLabel = syncHooks.folderName?.(entry.folder) || '';
      const payload = {
        name: entry.name,
        folder: entry.folder || '',
        folderName: folderLabel,
        sensitivity: entry.sensitivity || 'internal',
        access: entry.access || 'mcp',
        trashed: Boolean(entry.trashed),
        ...(includeContent && typeof entry.content === 'string' && entry.content ? { content: entry.content } : {})
      };
      const res = await client.syncLibraryFile(entry.id, payload);
      if (!includeContent && res?.status === 'stored_metadata' && typeof entry.content === 'string' && entry.content) {
        await client.syncLibraryFile(entry.id, { ...payload, content: entry.content });
      }
    } catch {
      // Local IndexedDB remains authoritative when the VaultGraph service is offline.
    }
  }

  async function syncWorkspace(workspace) {
    if (!workspace) return;
    const client = syncHooks.gateway?.();
    if (!client?.syncLibraryFile) return;
    try {
      const rows = (await read('files', items => items.index('workspace').getAll(workspace))).map(defaults);
      for (const row of rows) {
        if (!row.trashed && row.access !== 'off' && row.content) {
          await syncEntryToBackend(row, { includeContent: true });
        }
      }
    } catch {
      // Ignore background sync failures when IndexedDB is unavailable.
    }
  }

  async function change(workspace, ids, action, value) {
    const updated = await write('files', (items, commit) => {
      const request = items.index('workspace').getAll(workspace);
      request.onsuccess = () => commit(() => {
        const selected = new Set(ids);
        const rows = request.result;
        const changes = rows.filter(row => selected.has(row.id) && Boolean(row.trashed) === (action === 'restore'));
        if (changes.length !== selected.size) throw new Error('A selected file has changed. Refresh the library and try again.');
        const changedRows = [];
        for (const row of changes) {
          const current = defaults(row);
          const next = { ...current };
          switch (action) {
            case 'copy': {
              const names = new Set([...rows, ...changedRows].filter(other => !other.trashed && other.folder === value).map(other => other.name));
              next.id = window.ContextServices.id();
              next.name = copyName(current, names);
              next.folder = value;
              next.added = Date.now();
              break;
            }
            case 'move': next.folder = value; break;
            case 'rename': next.name = renameTarget(current, value); break;
            case 'trash': next.trashed = true; break;
            case 'restore': next.trashed = false; break;
            case 'sensitivity': next.sensitivity = value; break;
            case 'access': next.access = value; break;
            default: throw new Error('Unknown file operation.');
          }
          if (next.id === current.id && next.folder !== current.folder) items.delete([workspace, current.folder, current.id]);
          items.put(next);
          changedRows.push(next);
        }
        return changedRows;
      });
    });
    const sendContent = ['copy', 'restore', 'access'].includes(action);
    void Promise.all(updated.map(entry => syncEntryToBackend(entry, { includeContent: sendContent })));
    return updated.map(metadata);
  }

  async function extract(entry) {
    if (entry.readable) {
      const prefix = await entry.blob.slice(0, contextLimit + 4).text();
      const shortened = entry.size > contextLimit;
      const content = prefix.slice(0, contextLimit).replace(/\ufffd$/, '').trim();
      return content && shortened ? `${content}\n\n[Extract limited to the first 200 KB]` : content;
    }
    const extension = parsedExtension.exec(entry.name)?.[0].toLowerCase();
    if (!extension) return '';
    const client = syncHooks.gateway?.();
    if (!client?.baseOrigin && !localHosts.includes(location.hostname)) {
      throw new Error('Open the library on localhost with the local parser running to index this format.');
    }
    const base = client?.baseOrigin || (location.pathname.startsWith('/context-control/') ? location.origin : 'http://127.0.0.1:8001');
    let response;
    try {
      response = await fetch(`${base}/context-control/api/extract?extension=${extension}`, {
        method: 'POST', body: entry.blob, headers: { 'X-Context-Control': 'extract' },
        credentials: 'omit', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(45000)
      });
    } catch {
      throw new Error('Start the local VaultGraph service to index this format.');
    }
    const result = await response.json().catch(() => ({}));
    if (!response.ok || typeof result.content !== 'string') {
      throw new Error(typeof result.detail === 'string' ? result.detail : 'The local parser is unavailable or could not read this file.');
    }
    return result.content;
  }

  const processing = new Map();
  function process(workspace, id, retry = false) {
    const key = JSON.stringify([workspace, id]);
    if (processing.has(key)) return processing.get(key);
    const job = (async () => {
      const entry = await file(workspace, { id });
      if (!entry || entry.trashed || (entry.status !== 'queued' && !(retry && entry.status === 'failed'))) return;
      let result;
      try {
        const content = await extract(entry);
        result = { content, status: content ? 'indexed' : 'stored', error: '' };
      } catch (error) {
        result = { status: 'failed', error: error.message };
      }
      const saved = await write('files', (items, commit) => {
        const request = items.index('source').get([workspace, id]);
        request.onsuccess = () => commit(() => {
          const current = request.result;
          if (current && defaults(current).status === entry.status) {
            const merged = defaults({ ...current, ...result });
            items.put(merged);
            return merged;
          }
          return null;
        });
      });
      if (saved && saved.content) await syncEntryToBackend(saved, { includeContent: true });
    })().finally(() => processing.delete(key));
    processing.set(key, job);
    return job;
  }

  function contextDocument(entry) {
    const title = entry.name.replace(/\.[^.]+$/, '') || entry.name;
    return { id: entry.id, title, name: `${title}.md`, content: entry.content, terms: [], level: contextLevels[entry.sensitivity] };
  }

  const available = entry => !entry.trashed && (entry.access === 'local' || entry.access === 'mcp');
  async function retrieval(workspace) {
    return (await read('files', items => items.index('workspace').getAll(workspace))).map(defaults)
      .filter(available);
  }

  function excerpts(entry) {
    const doc = contextDocument(entry);
    const sections = window.ContextServices.sections(doc);
    if (!sections.length) sections.push({ docId: doc.id, name: doc.name, level: doc.level, heading: doc.title, text: doc.content });
    // Give long sections bounded, individually searchable passages.
    return sections.flatMap(section => {
      const passages = [];
      let rest = section.text;
      while (rest.length > 1800) {
        const prefix = rest.slice(0, 1800);
        const split = Math.max(prefix.lastIndexOf('\n'), prefix.lastIndexOf(' '));
        const end = split >= 900 ? split : 1800;
        passages.push({ ...section, text: rest.slice(0, end) });
        rest = rest.slice(end).trimStart();
      }
      if (rest) passages.push({ ...section, text: rest });
      return passages;
    }).map((section, index) => ({ ...section, index, originalId: entry.id }));
  }

  return { inbox, levels, batchLimit, configure, syncWorkspace, store, list, file, folders, createFolder, change, process, contextDocument, retrieval, excerpts };
})();

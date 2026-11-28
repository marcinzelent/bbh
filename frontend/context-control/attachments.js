'use strict';

window.ContextAttachments = (() => {
  const limit = 25_000_000;
  const batchLimit = 10;
  const textLimit = 12_000;
  const textExtension = /\.(txt|md|markdown|csv|tsv|json|log|xml|ya?ml)$/i;
  const isText = (file) => textExtension.test(file.name) || /^text\/(plain|markdown|csv|tab-separated-values)(;|$)/i.test(file.type);
  let connection;

  function database() {
    if (connection) return connection;
    connection = new Promise((resolve, reject) => {
      const request = indexedDB.open('context-control.attachments', 1);
      request.onupgradeneeded = () => {
        const files = request.result.createObjectStore('files', { keyPath: ['workspace', 'folder', 'id'] });
        files.createIndex('folder', ['workspace', 'folder']);
      };
      request.onsuccess = () => {
        const db = request.result;
        db.onversionchange = () => { db.close(); connection = null; };
        resolve(db);
      };
      request.onerror = () => reject(new Error('Local file storage is unavailable.'));
    }).catch(error => { connection = null; throw error; });
    return connection;
  }

  const metadata = ({ id, folder, name, size, readable }) => ({ id, folder, name, size, readable });

  async function store(workspace, folder, files) {
    if (!workspace || !folder) throw new Error('Choose a context folder.');
    if (!files.length) throw new Error('Choose at least one file.');
    if (files.length > batchLimit) throw new Error(`Choose up to ${batchLimit} files at a time.`);
    const oversized = files.find(file => file.size > limit);
    if (oversized) throw new Error(`${oversized.name} exceeds the 25 MB file limit.`);
    const entries = files.map(file => ({
      workspace, folder, id: window.ContextServices.id(), name: file.name, size: file.size,
      readable: isText(file), added: Date.now(), blob: file.slice()
    }));
    const db = await database();
    return new Promise((resolve, reject) => {
      const transaction = db.transaction('files', 'readwrite');
      transaction.oncomplete = () => resolve(entries.map(metadata));
      transaction.onabort = () => reject(new Error('The files could not be saved. Check available browser storage.'));
      const items = transaction.objectStore('files');
      for (const entry of entries) items.add(entry);
    });
  }

  async function read(query) {
    const db = await database();
    return new Promise((resolve, reject) => {
      const request = query(db.transaction('files').objectStore('files'));
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(new Error('The saved files could not be read.'));
    });
  }

  async function list(workspace, folder) {
    const rows = await read(items => items.index('folder').getAll([workspace, folder]));
    return rows.sort((a, b) => b.added - a.added || a.name.localeCompare(b.name)).map(metadata);
  }

  const file = (workspace, { folder, id }) => read(items => items.get([workspace, folder, id]));

  async function textExcerpt(entry) {
    if (!entry?.readable) return '';
    const text = (await entry.blob.slice(0, textLimit).text()).trim().replace(/\ufffd$/, '');
    if (!text) return '';
    return entry.blob.size > textLimit ? `${text}\n\n[Excerpt limited to the first 12 KB]` : text;
  }

  return { batchLimit, store, list, file, textExcerpt };
})();

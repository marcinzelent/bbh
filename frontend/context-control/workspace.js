'use strict';

window.ContextWorkspace = (() => {
  const preferenceKey = 'context-control.connection.v1';
  const permissions = ['writeDocuments', 'exportContext', 'viewActivity', 'managePolicy', 'reviewRequests', 'manageConnections'];
  const levels = window.ContextServices.levels;
  const statuses = ['allowed', 'pending', 'blocked', 'approved', 'rejected'];

  class WorkspaceError extends Error {
    constructor(status, message) {
      super(message);
      this.status = status;
    }
  }

  function requireValue(condition, resource) {
    if (!condition) throw new WorkspaceError(0, `Invalid workspace response (${resource}).`);
  }

  const record = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const strings = (value, keys) => record(value) && keys.every(key => typeof value[key] === 'string');
  const stamp = value => typeof value === 'string' && Number.isFinite(Date.parse(value));
  const optionalStamp = value => value == null || stamp(value);
  const count = value => Number.isSafeInteger(value) && value >= 0;
  const version = value => typeof value === 'string' && /^[A-Za-z0-9._:-]{1,120}$/.test(value);
  const list = (value, check) => Array.isArray(value) && value.every(check);
  const unique = items => new Set(items.map(item => item.id)).size === items.length;
  const validAddress = value => {
    try {
      const address = new URL(value);
      return ['http:', 'https:'].includes(address.protocol) && !address.username && !address.password && !address.search && !address.hash;
    } catch { return false; }
  };

  const documentMeta = doc => strings(doc, ['id', 'title', 'name', 'description']) && stamp(doc.updated)
    && optionalStamp(doc.reviewedAt) && levels.includes(doc.level) && version(doc.version)
    && [undefined, 'current', 'review', 'stale'].includes(doc.freshness);
  const suggestionMeta = suggestion => strings(suggestion, ['id', 'docId', 'title', 'instruction']) && version(suggestion.version);
  const agentMeta = agent => strings(agent, ['id', 'name', 'color']) && typeof agent.enabled === 'boolean' && version(agent.version)
    && (agent.endpoint == null || validAddress(agent.endpoint)) && optionalStamp(agent.lastSeenAt);
  const activityMeta = entry => strings(entry, ['id', 'agentId', 'agent', 'actor', 'prompt']) && stamp(entry.date)
    && statuses.includes(entry.status) && levels.includes(entry.threshold) && count(entry.sharedCount) && count(entry.withheldCount)
    && version(entry.version);
  const excerpt = piece => strings(piece, ['docId', 'name', 'heading', 'text']) && count(piece.index) && levels.includes(piece.level);
  const withheldMeta = item => strings(item, ['name']) && count(item.total) && count(item.needsApproval) && item.needsApproval <= item.total;
  const project = (value, keys) => Object.fromEntries(keys.filter(key => value[key] !== undefined).map(key => [key, value[key]]));
  const publicDoc = value => project(value, ['id', 'title', 'name', 'description', 'icon', 'color', 'level', 'version', 'updated', 'reviewedAt', 'freshness']);
  const publicSuggestion = value => project(value, ['id', 'docId', 'title', 'instruction', 'version']);
  const auditSummary = value => project(value, ['id', 'agentId', 'agent', 'actor', 'prompt', 'date', 'status', 'threshold', 'sharedCount', 'withheldCount', 'version']);

  function hasSavedPreferences() {
    try {
      const stored = JSON.parse(localStorage.getItem(preferenceKey));
      return strings(stored, ['backend', 'runtime']);
    } catch {
      return false;
    }
  }

  function defaultEndpoints(loc = globalThis.location) {
    let origin = 'http://127.0.0.1:8001';
    try {
      if (
        loc &&
        ['http:', 'https:'].includes(loc.protocol) &&
        typeof loc.origin === 'string' &&
        loc.origin !== 'null' &&
        typeof loc.pathname === 'string' &&
        loc.pathname.startsWith('/context-control')
      ) {
        origin = loc.origin;
      }
    } catch { /* Default to 127.0.0.1:8001 when location is synthetic. */ }
    return {
      origin,
      backend: `${origin}/context-control/api/v1`,
      runtime: `${origin}/context-control/api/runtime`
    };
  }

  function savedPreferences(fallback = {}) {
    try {
      const stored = JSON.parse(localStorage.getItem(preferenceKey));
      if (strings(stored, ['backend', 'runtime'])) {
        const result = { backend: endpoint(stored.backend), runtime: endpoint(stored.runtime) };
        const chatModel = typeof stored.chatModel === 'string' ? stored.chatModel.trim() : '';
        if (chatModel) result.chatModel = chatModel;
        if (stored.webSearch === true) result.webSearch = true;
        return result;
      }
    } catch { /* Unavailable or invalid preference storage. */ }
    return { backend: '', runtime: fallback.runtime || '' };
  }

  function savePreferences(preferences) {
    const payload = { backend: preferences.backend, runtime: preferences.runtime };
    if (typeof preferences.chatModel === 'string' && preferences.chatModel.trim()) {
      payload.chatModel = preferences.chatModel.trim();
    }
    if (preferences.webSearch === true) {
      payload.webSearch = true;
    }
    localStorage.setItem(preferenceKey, JSON.stringify(payload));
  }

  const endpoint = value => value ? window.ContextServices.runtimeUrl(value.trim()) : '';
  const segment = value => encodeURIComponent(value);
  const errors = {
    401: 'Your workspace session has expired.',
    403: 'Your role cannot perform this action.',
    404: 'The workspace or selected item is unavailable.',
    409: 'The resource has changed. Reload and review your input.',
    412: 'The resource has changed. Your draft is still in the editor.',
    429: 'The local workspace is handling too many requests.'
  };

  function create(base, send = fetch) {
    const origin = endpoint(base);
    requireValue(origin, 'API address');

    async function request(path, { method = 'GET', body, revision, response = 'json' } = {}) {
      const headers = { Accept: response === 'text' ? 'text/markdown, text/plain' : 'application/json' };
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      if (revision !== undefined) {
        requireValue(version(revision), 'Version');
        headers['If-Match'] = `"${revision}"`;
      }
      let result;
      try {
        result = await send(origin + path, {
          method, headers, body: body === undefined ? undefined : JSON.stringify(body),
          credentials: 'include', cache: 'no-store', redirect: 'error', signal: AbortSignal.timeout(12000)
        });
      } catch {
        throw new WorkspaceError(0, 'The local workspace is currently unreachable.');
      }
      if (!result.ok) throw new WorkspaceError(result.status, errors[result.status] || `The workspace returned HTTP ${result.status}.`);
      if (response === 'empty') return;
      if (response === 'text') {
        requireValue(/^(text\/markdown|text\/plain)(;|$)/i.test(result.headers.get('Content-Type') || ''), 'Markdown export');
        return result.text();
      }
      try { return await result.json(); } catch { throw new WorkspaceError(0, 'The workspace returned invalid JSON.'); }
    }

    async function snapshot() {
      const value = await request('/workspace');
      requireValue(record(value) && strings(value.account, ['id', 'name']) && strings(value.account.person, ['id', 'name', 'role'])
        && permissions.every(permission => typeof value.account.permissions?.[permission] === 'boolean')
        && (value.account.mcpEndpoint == null || validAddress(value.account.mcpEndpoint))
        && record(value.policy) && levels.includes(value.policy.threshold) && version(value.policy.version)
        && list(value.documents, documentMeta) && unique(value.documents)
        && list(value.agents, agentMeta) && unique(value.agents)
        && list(value.suggestions, suggestionMeta) && unique(value.suggestions)
        && list(value.activity, activityMeta) && unique(value.activity)
        && optionalStamp(value.checkedAt), 'Workspace');
      const { policy, checkedAt } = value;
      const account = project(value.account, ['id', 'name', 'person', 'permissions', 'mcpEndpoint']);
      account.person = project(account.person, ['id', 'name', 'role']);
      return {
        account, threshold: policy.threshold, policyVersion: policy.version, checkedAt,
        agents: value.agents.map(agent => project(agent, ['id', 'name', 'color', 'enabled', 'version', 'endpoint', 'lastSeenAt'])),
        docs: value.documents.map(publicDoc),
        suggestions: value.suggestions.map(publicSuggestion),
        audit: account.permissions.viewActivity ? value.activity.map(auditSummary).sort((a, b) => Date.parse(b.date) - Date.parse(a.date)) : []
      };
    }

    const baseOrigin = new URL(origin).origin;

    return {
      baseOrigin,
      snapshot,
      status: () => request('/status'),
      async document(id) {
        const value = await request(`/documents/${segment(id)}`);
        requireValue(documentMeta(value) && value.id === id && typeof value.content === 'string', 'Context file');
        return value;
      },
      async saveDocument({ id, version: revision, ...values }) {
        const value = await request(id ? `/documents/${segment(id)}` : '/documents', { method: id ? 'PUT' : 'POST', body: values, revision });
        requireValue(documentMeta(value) && (!id || value.id === id) && typeof value.content === 'string', 'Saved context file');
        return value;
      },
      async collection() {
        const documents = await request('/documents/collection');
        requireValue(list(documents, doc => documentMeta(doc) && typeof doc.content === 'string')
          && unique(documents), 'Full context for editing');
        return documents;
      },
      saveCollection(changes) {
        requireValue(list(changes, item => strings(item, ['id', 'content']) && item.content.trim() && version(item.version))
          && unique(changes) && changes.length > 0, 'Batch edit');
        return request('/documents/collection', { method: 'PUT', body: { changes }, response: 'empty' });
      },
      exportContext: () => request('/export', { response: 'text' }),
      async search(query) {
        const value = await request('/search', { method: 'POST', body: { query } });
        requireValue(list(value, documentMeta), 'Search');
        return value.map(publicDoc);
      },
      async context(prompt, docId) {
        const value = await request('/context/resolve', { method: 'POST', body: { prompt, docId: docId || null } });
        requireValue(list(value, excerpt) && (!docId || value.every(piece => piece.docId === docId)), 'Local chat context');
        return value;
      },
      async activity(id) {
        const value = await request(`/activity/${segment(id)}`);
        requireValue(activityMeta(value) && value.id === id && list(value.shared, excerpt) && list(value.pending, excerpt)
          && (value.withheldFiles === undefined || list(value.withheldFiles, withheldMeta)), 'MCP request details');
        return value;
      },
      async suggestion(id) {
        const value = await request(`/suggestions/${segment(id)}`);
        requireValue(suggestionMeta(value) && value.id === id && strings(value, ['original', 'proposed']) && version(value.documentVersion), 'Update suggestion');
        return value;
      },
      decideSuggestion: (id, revision, action, documentVersion) => request(`/suggestions/${segment(id)}/decision`, {
        method: 'POST', revision, body: { action, documentVersion }, response: 'empty'
      }),
      decideActivity: (id, revision, decision) => request(`/activity/${segment(id)}/decision`, {
        method: 'POST', revision, body: { decision }, response: 'empty'
      }),
      setPolicy: (threshold, revision) => request('/policy', { method: 'PUT', revision, body: { threshold }, response: 'empty' }),
      setAgent: (id, revision, enabled) => request(`/agents/${segment(id)}`, { method: 'PATCH', revision, body: { enabled }, response: 'empty' }),
      checkSources: () => request('/sync', { method: 'POST', body: {}, response: 'empty' }),
      listLibraryFiles: () => request('/library-files'),
      async uploadLibraryBlob(id, blob, { name, folder = '', folderName = '', sensitivity = 'internal', access = 'mcp' } = {}) {
        const params = new URLSearchParams({
          name: name || blob?.name || 'file',
          folder: folder || '',
          folderName: folderName || '',
          sensitivity: sensitivity || 'internal',
          access: access || 'mcp'
        });
        let result;
        try {
          result = await send(`${origin}/library-files/${segment(id)}/blob?${params.toString()}`, {
            method: 'POST',
            headers: {
              'Content-Type': blob?.type || 'application/octet-stream',
              'X-Context-Control': 'upload'
            },
            body: blob,
            credentials: 'include',
            cache: 'no-store',
            redirect: 'error',
            signal: AbortSignal.timeout(60000)
          });
        } catch {
          throw new WorkspaceError(0, 'Cloud file upload failed: workspace unreachable.');
        }
        if (!result.ok) throw new WorkspaceError(result.status, errors[result.status] || `Cloud upload failed (HTTP ${result.status}).`);
        return result.json();
      },
      async fetchLibraryBlob(id) {
        let result;
        try {
          result = await send(`${origin}/library-files/${segment(id)}/blob`, {
            method: 'GET',
            credentials: 'include',
            cache: 'no-store',
            redirect: 'error',
            signal: AbortSignal.timeout(60000)
          });
        } catch {
          throw new WorkspaceError(0, 'Could not download file from cloud storage.');
        }
        if (!result.ok) throw new WorkspaceError(result.status, errors[result.status] || `Cloud download failed (HTTP ${result.status}).`);
        return result.blob();
      },
      syncLibraryFile: (id, payload) => request(`/library-files/${segment(id)}`, { method: 'PUT', body: payload }),
      removeLibraryFile: (id) => request(`/library-files/${segment(id)}`, { method: 'DELETE' }),
      async testRequest(payload) {
        const value = await request('/test-request', { method: 'POST', body: payload });
        requireValue(record(value) && (value.activity === null || (activityMeta(value.activity)
          && list(value.activity.shared, excerpt) && list(value.activity.pending, excerpt)
          && (value.activity.withheldFiles === undefined || list(value.activity.withheldFiles, withheldMeta)))), 'MCP test request');
        return value;
      }
    };
  }

  return { create, endpoint, savedPreferences, savePreferences, hasSavedPreferences, defaultEndpoints };
})();

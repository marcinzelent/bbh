'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');

globalThis.window = {};
require('../data.js');
require('../services.js');
require('../workspace.js');

const { create } = window.ContextWorkspace;
const service = window.ContextServices;
const base = 'http://127.0.0.1:8765/api/context-control/v1';
const date = '2026-11-28T12:00:00Z';
const doc = { id: 'brief', version: 'd1', title: 'Business', name: 'BUSINESS.md', description: 'Unternehmensziele', level: 'low', updated: date, content: '# Schutzbeispiel' };
const excerpt = { docId: 'brief', index: 1, name: 'BUSINESS.md', heading: 'Ziele', level: 'low', text: 'Drei Pilotkunden.' };
const activity = { id: 'a1', version: 'a1', agentId: 'claude', agent: 'Claude', actor: 'Demo Admin', prompt: 'Was sind unsere Ziele?', status: 'pending', sharedCount: 1, withheldCount: 4, threshold: 'medium', date, shared: [excerpt], pending: [] };
const summary = {
  account: { id: 'team', name: 'Studio Nord', person: { id: 'admin', name: 'Demo Admin', role: 'Admin' }, permissions: {
    writeDocuments: true, exportContext: true, viewActivity: true, managePolicy: true, reviewRequests: true, manageConnections: true
  }},
  policy: { threshold: 'medium', version: 'p1' },
  documents: [doc], agents: [],
  suggestions: [{ id: 's1', docId: 'brief', title: 'Prüfen', instruction: 'Prüfen', version: 's1', original: 'alt', proposed: 'neu' }],
  activity: [activity]
};

const json = (payload, status = 200) => new Response(JSON.stringify(payload), { status, headers: { 'Content-Type': 'application/json' } });

test('Workspace-Übersicht hält Datei- und Ausschnittinhalte aus dem UI-Zustand', async () => {
  const gateway = create(base, async (url, options) => {
    assert.equal(url, base + '/workspace');
    assert.equal(options.redirect, 'error');
    return json(summary);
  });
  const snapshot = await gateway.snapshot();
  assert.equal(snapshot.docs[0].title, 'Business');
  assert.equal(snapshot.docs[0].content, undefined);
  assert.equal(snapshot.audit[0].shared, undefined);
  assert.equal(snapshot.suggestions[0].proposed, undefined);
});

test('Workspace ohne Aktivitätsberechtigung erhält im UI keine Protokolle', async () => {
  const payload = structuredClone(summary);
  payload.account.permissions.viewActivity = false;
  const snapshot = await create(base, async () => json(payload)).snapshot();
  assert.deepEqual(snapshot.audit, []);
});

test('Dokument wird mit seiner gelesenen Version an die API gesendet', async () => {
  const gateway = create(base, async (url, options) => {
    assert.equal(url, base + '/documents/brief');
    assert.equal(options.method, 'PUT');
    assert.equal(options.headers['If-Match'], '"d1"');
    assert.deepEqual(JSON.parse(options.body), { content: 'Neuer Stand' });
    return json({ ...doc, version: 'd2', content: 'Neuer Stand' });
  });
  assert.equal((await gateway.saveDocument({ id: 'brief', version: 'd1', content: 'Neuer Stand' })).version, 'd2');
});

test('Konflikte werden an den Editor weitergegeben', async () => {
  const gateway = create(base, async () => json({}, 412));
  await assert.rejects(gateway.saveDocument({ id: 'brief', version: 'd1', content: 'Entwurf' }), { status: 412 });
});

test('Einzelentscheidung schickt Version und Entscheidung, keine Ausschnitte', async () => {
  const gateway = create(base, async (url, options) => {
    assert.equal(url, base + '/activity/a1/decision');
    assert.equal(options.headers['If-Match'], '"a1"');
    assert.deepEqual(JSON.parse(options.body), { decision: 'approved' });
    return new Response(null, { status: 204 });
  });
  await gateway.decideActivity('a1', 'a1', 'approved');
});

test('Dateiauswahl im Chat akzeptiert keine Ausschnitte aus anderen Dokumenten', async () => {
  const gateway = create(base, async (url, options) => {
    assert.equal(url, base + '/context/resolve');
    assert.deepEqual(JSON.parse(options.body), { prompt: 'Ziele?', docId: 'private' });
    return json([excerpt]);
  });
  await assert.rejects(gateway.context('Ziele?', 'private'), /Local chat context/);
});

test('Anbindung bleibt lokal und behandelt fehlende Rechte als Fehler', async () => {
  assert.throws(() => create('https://firma.example/api'), /localhost/);
  const gateway = create(base, async () => json({}, 403));
  await assert.rejects(gateway.exportContext(), { status: 403 });
});

test('Demo-Freigabe trennt passende hochsensible Ausschnitte vom geteilten Kontext', () => {
  const state = window.ContextSeed.make();
  const entry = service.simulate(state, { prompt: 'Fasse die Finanzierung für das Investorengespräch zusammen.', agentId: 'claude' });
  assert.equal(entry.status, 'pending');
  assert.equal(entry.shared.length, 0);
  assert.equal(entry.pending[0].heading, 'Funding');
});

test('Auswahl von Markdown-Abschnitten trennt Überschriften in Codeblöcken nicht ab', () => {
  const text = '# Team\n\n## Abläufe\nLeitfaden\n\n```sh\n# Beispieldatei\n  command\n```\n\n## Rollen\nAnsprechpersonen';
  const parts = service.sections({ ...doc, content: text });
  assert.deepEqual(parts.map(part => part.heading), ['Abläufe', 'Rollen']);
  assert.match(parts[0].text, /# Beispieldatei\n  command/);
  assert.match(parts[1].text, /^Ansprechpersonen$/);
});

test('Volltextsuche fragt den lokalen Workspace an und hält Rohtext aus der Trefferliste', async () => {
  const gateway = create(base, async (url, options) => {
    assert.equal(url, base + '/search');
    assert.equal(options.method, 'POST');
    assert.deepEqual(JSON.parse(options.body), { query: 'Pilotkunden' });
    return json([doc]);
  });
  const results = await gateway.search('Pilotkunden');
  assert.equal(results[0].name, 'BUSINESS.md');
  assert.equal(results[0].content, undefined);
});

test('Chatverläufe verwenden nur Nachrichten aus dem gewählten Kontext', () => {
  const messages = [
    { role: 'user', text: 'Vorhandene Frage ohne Scope' },
    { role: 'assistant', text: 'Business-Infos', scope: 'business' },
    { role: 'assistant', text: 'Produkt-Infos', scope: 'product' },
    { role: 'user', text: 'Weitere Frage zum Business', scope: 'business' }
  ];
  assert.deepEqual(service.chatHistory(messages, 'business').map(item => item.text), ['Business-Infos', 'Weitere Frage zum Business']);
  assert.deepEqual(service.chatHistory(messages, '').map(item => item.text), ['Vorhandene Frage ohne Scope']);
});

test('Gesamtkontext speichert nur geänderte Unterdateien und ihre Originalversionen', () => {
  const series = [doc, { ...doc, id: 'other', version: 'd2', name: 'TEAM.md' }];
  const changes = service.collectionChanges(series, new Map([['brief', 'Neue Fassung'], ['other', doc.content]]));
  assert.deepEqual(changes, [{ id: 'brief', version: 'd1', content: 'Neue Fassung' }]);
  assert.throws(() => service.collectionChanges(series, new Map([['other', '  ']])), /TEAM.md/);
});

test('Verbundener Gesamtkontext speichert seine Änderungen in einem API-Vorgang', async () => {
  const calls = [];
  const gateway = create(base, async (url, request) => {
    calls.push([url, request]);
    if (request.method === 'GET') return json([doc]);
    return new Response(null, { status: 204 });
  });
  assert.deepEqual(await gateway.collection(), [doc]);
  const changes = [{ id: 'brief', content: '# Neue Datei', version: 'd1' }];
  await gateway.saveCollection(changes);
  assert.equal(calls[0][0], base + '/documents/collection');
  assert.equal(calls[1][1].method, 'PUT');
  assert.deepEqual(JSON.parse(calls[1][1].body), { changes });
  assert.throws(() => gateway.saveCollection([...changes, ...changes]), /Batch edit/);
});

test('KI-Bearbeitung des Gesamtkontexts akzeptiert nur Vorschläge für enthaltene Dateien', async (t) => {
  const substitute = t.mock.method(globalThis, 'fetch', async (url, request) => {
    assert.equal(url, 'http://127.0.0.1:8765/organize-context');
    assert.deepEqual(JSON.parse(request.body).documents, [{ id: doc.id, title: doc.title, name: doc.name, markdown: doc.content }]);
    return json({ documents: [{ id: 'unrelated', markdown: '# Ausgabefehler' }] });
  });
  await assert.rejects(service.organizeCollection('http://127.0.0.1:8765', [doc], 'Ordnen'), /invalid file proposal/);
  substitute.mock.mockImplementation(async () => json({ documents: [{ id: doc.id, markdown: '# Neuer Inhalt' }] }));
  const result = await service.organizeCollection('http://127.0.0.1:8765', [doc], 'Ordnen');
  assert.equal(result.get(doc.id), '# Neuer Inhalt');
});

test('English demo context keeps custom files and user edits intact', () => {
  const seed = window.ContextSeed;
  const workspace = seed.make();
  workspace.docs[1].title = 'Produkt';
  workspace.docs[1].content = '# Custom project notes';
  workspace.docs[1].description = 'Produktvision, Kernfunktionen und die nächste Ausbaustufe.';
  workspace.docs.push({ id: 'custom', title: 'Kunden', content: '# Persönliche Notizen' });
  seed.localise(workspace);
  assert.equal(workspace.docs[1].title, 'Product');
  assert.equal(workspace.docs[1].content, '# Custom project notes');
  assert.equal(workspace.docs[1].description, 'Product vision, core features and the next milestone.');
  assert.equal(workspace.docs.at(-1).content, '# Persönliche Notizen');
});

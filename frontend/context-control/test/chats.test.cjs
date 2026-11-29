'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
globalThis.window = {};
const data = new Map();
globalThis.localStorage = {
  getItem(key) { return data.get(key) || null; },
  setItem(key, value) { data.set(key, value); }
};
require('../data.js');
require('../services.js');
require('../chats.js');

const chats = window.ContextChats;
const business = { id: 'business', title: 'Business', name: 'BUSINESS.md', description: '', content: '# Business', version: 'b1' };
const product = { id: 'product', title: 'Produkt', name: 'PRODUCT.md', description: '', content: '# Produkt', version: 'p1' };

test('bestehende Nachrichten bleiben erhalten und neue Chats ersetzen den Verlauf nicht', () => {
  const old = [{ role: 'user', text: 'Wo stehen die Ziele?', scope: 'business' }];
  const history = chats.load('demo', old);
  const previous = chats.active(history, 'business');
  assert.equal(previous.messages[0].text, old[0].text);
  const current = chats.create(history, 'business', 'BUSINESS.md');
  chats.append(current, { role: 'user', text: 'Neues Thema' });
  chats.save('demo', history);
  const restored = chats.load('demo');
  assert.equal(restored.threads.length, 2);
  assert.equal(chats.active(restored, 'business').title, 'Neues Thema');
  assert.equal(chats.load('different-account').threads.length, 0);
});

test('legacy chat replies retain the provenance of earlier attachments', () => {
  const history = chats.load('attachments');
  const thread = chats.create(history, 'business', 'BUSINESS.md');
  chats.append(thread, { role: 'assistant', text: 'Earlier reply.' });
  chats.append(thread, { role: 'user', text: 'Summarize this file.', attachments: [{ id: 'original' }] });
  chats.append(thread, { role: 'assistant', text: 'Summary from the original.' });
  chats.append(thread, { role: 'assistant', text: 'Reply with explicit provenance.', fileSources: ['different-file'] });
  chats.save('attachments', history);
  const messages = chats.active(chats.load('attachments'), 'business').messages;
  assert.equal(messages[0].fileSources, undefined);
  assert.deepEqual(messages[2].fileSources, ['original']);
  assert.deepEqual(messages[3].fileSources, ['different-file']);
});

test('Datei-Chats können nur in ihre eigene Datei übernommen werden', async (t) => {
  const history = chats.load('scoped');
  const thread = chats.create(history, 'business', 'BUSINESS.md');
  chats.append(thread, { role: 'user', text: 'Wir haben heute das Ziel beschlossen.' });
  t.mock.method(globalThis, 'fetch', async (url, request) => {
    assert.equal(url, 'http://127.0.0.1:8765/capture-chat');
    const body = JSON.parse(request.body);
    assert.deepEqual(body.documents, [{ id: business.id, name: business.name, title: business.title, description: business.description }]);
    assert.equal(body.messages.length, 1);
    return new Response(JSON.stringify({ suggestions: [{ docId: 'product', markdown: 'Falsches Ziel' }] }));
  });
  await assert.rejects(chats.summarize('http://127.0.0.1:8765', thread, [business, product]), /invalid destination/);
  assert.throws(() => chats.additions(thread, [business, product], [{ docId: 'product', markdown: 'Falsches Ziel' }]), /destination and content/);
});

test('Chatnotiz wird genau einmal als Markdown ergänzt und behält die Dateiversion', () => {
  const thread = { id: 'capture-a', scope: 'business' };
  const summaries = [{ docId: business.id, markdown: '## Beschluss\n\nPilotumfang bestätigt.' }];
  const [change] = chats.additions(thread, [business], summaries);
  assert.equal(change.version, 'b1');
  assert.match(change.content, /^# Business\n\n<!-- context-control:chat:capture-a -->\n## Beschluss/);
  assert.deepEqual(chats.additions(thread, [{ ...business, content: change.content }], summaries), []);
});

test('captured chats never flow into files less sensitive than the context they used', () => {
  const low = { ...business, id: 'low', level: 'low' };
  const high = { ...product, id: 'high', level: 'high' };
  const thread = { id: 'level-a', scope: '', messages: [
    { role: 'user', text: 'What are the investor terms?' },
    { role: 'assistant', text: 'The terms are confidential.', sources: [{ id: 'high', name: 'INVESTORS.md', original: false }] }
  ] };
  assert.deepEqual(chats.allowedTargets(thread, [low, high]).map(doc => doc.id), ['high']);
  assert.equal(chats.canCaptureAutomatically(thread, [low, high]), true);

  // Unattributable context: only the most sensitive files, and no unattended capture of full-context chats
  const unknown = { ...thread, messages: [{ role: 'assistant', text: 'From a deleted file.', sources: [{ id: 'gone', name: 'GONE.md' }] }] };
  assert.deepEqual(chats.allowedTargets(unknown, [low, high]).map(doc => doc.id), ['high']);
  assert.equal(chats.canCaptureAutomatically(unknown, [low, high]), false);

  // Chats that used no file context may still go anywhere
  const plain = { ...thread, messages: [{ role: 'user', text: 'Note: kickoff moved to Monday.' }] };
  assert.deepEqual(chats.allowedTargets(plain, [low, high]).map(doc => doc.id), ['low', 'high']);
});

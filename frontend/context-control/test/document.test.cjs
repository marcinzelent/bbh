'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');

globalThis.window = {};
require('../document.js');
const { contextRanges, markdown, markText, isEditRequest, demoEdit } = window.ContextDocument;

test('markierte Vorschau ist quellgetreu und erhält Markdown-Auszeichnung', () => {
  const doc = '# Team\r\n\r\n## Ziel\r\n- **Nur dieses Ziel** <prüfen>\r\n\r\n- Nicht markieren';
  const matches = contextRanges(doc, [{ text: '**Nur dieses Ziel** <prüfen>', heading: 'Ziel' }]);
  const result = markdown(doc, matches);
  assert.match(result, /<strong><mark class="context-mark">Nur dieses Ziel<\/mark><\/strong>/);
  assert.match(result, /&lt;prüfen&gt;/);
  assert.match(result, /<li>Nicht markieren<\/li>/);
  assert.doesNotMatch(result, /<prüfen>/);
});

test('uneindeutige oder unbekannte Textstellen erzeugen keine irreführende Markierung', () => {
  const doc = '# Team\n\n## Ziel\nGleiche Zeile.\n\n## Stand\nGleiche Zeile.';
  const matches = contextRanges(doc, [{ text: 'Gleiche Zeile.', heading: 'Stand' }, { text: 'Nicht vorhanden', heading: 'Ziel' }]);
  assert.deepEqual(matches, [{ start: doc.lastIndexOf('Gleiche Zeile.'), end: doc.length }]);
  assert.deepEqual(contextRanges(doc, [{ text: 'Gleiche Zeile.', heading: 'Etwas anderes' }]), []);
});

test('Nachbarbereiche bleiben in der Markdown-Quellansicht unmarkiert', () => {
  assert.equal(markText('a<x>b', 0, [{ start: 1, end: 4 }]), 'a<mark class="context-mark">&lt;x&gt;</mark>b');
});

test('deutsche und englische Änderungswünsche sind von Leseanfragen unterscheidbar', () => {
  assert.ok(isEditRequest('Kannst du die Einleitung kürzen?'));
  assert.ok(isEditRequest('Ersetze „Februar“ durch „März“'));
  assert.ok(isEditRequest('Rewrite the title'));
  assert.equal(isEditRequest('Was soll ich bearbeiten?'), false);
  assert.equal(isEditRequest('Was steht über die Produktziele in dieser Datei?'), false);
});

test('Demo-Änderung bleibt auf exakten Ersatz im übergebenen Markdown begrenzt', () => {
  assert.equal(demoEdit('Frist Februar', 'Ersetze „Februar“ durch „März“'), 'Frist März');
  assert.equal(demoEdit('Frist Februar', 'Mach die Datei schöner.'), null);
  assert.throws(() => demoEdit('Frist Februar', 'Ersetze „Januar“ durch „März“'), /does not occur/);
});

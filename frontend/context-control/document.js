'use strict';

window.ContextDocument = (() => {
  const html = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  const escape = text => text.replace(/[&<>"']/g, char => html[char]);
  const normal = text => text.replace(/\r\n?/g, '\n');

  function contextRanges(markdown, excerpts) {
    const source = normal(markdown);
    const headings = [...source.matchAll(/^ {0,3}#{1,6} +(.+?)\s*$/gm)];
    const result = [];
    for (const excerpt of excerpts) {
      const text = normal(excerpt.text).trim();
      if (!text) continue;
      const candidates = [];
      for (let start = source.indexOf(text); start >= 0; start = source.indexOf(text, start + Math.max(text.length, 1))) {
        candidates.push(start);
      }
      const inHeading = candidates.length > 1 ? candidates.filter(offset => {
        const heading = headings.findLast(match => match.index < offset);
        return heading?.[1].trim() === excerpt.heading;
      }) : candidates;
      const start = inHeading.length === 1 ? inHeading[0] : undefined;
      if (start !== undefined) result.push({ start, end: start + text.length });
    }
    const merged = [];
    for (const range of result.sort((a, b) => a.start - b.start)) {
      const last = merged.at(-1);
      if (last && range.start <= last.end) last.end = Math.max(last.end, range.end);
      else merged.push(range);
    }
    return merged;
  }

  function markText(text, start, ranges = []) {
    if (!ranges.length) return escape(text);
    const end = start + text.length;
    let cursor = start;
    let rendered = '';
    for (const range of ranges) {
      if (range.start >= end) break;
      if (range.end <= cursor) continue;
      const first = Math.max(cursor, range.start);
      const last = Math.min(end, range.end);
      rendered += escape(text.slice(cursor - start, first - start));
      rendered += `<mark class="context-mark">${escape(text.slice(first - start, last - start))}</mark>`;
      cursor = last;
    }
    return rendered + escape(text.slice(cursor - start));
  }

  function inline(text, start, ranges) {
    let output = '';
    let cursor = 0;
    for (const match of text.matchAll(/(\x60[^\x60]+\x60|\*\*[^*]+\*\*)/g)) {
      const token = match[0];
      const length = token.startsWith('**') ? 2 : 1;
      const tag = length === 2 ? 'strong' : 'code';
      output += markText(text.slice(cursor, match.index), start + cursor, ranges);
      output += `<${tag}>${markText(token.slice(length, -length), start + match.index + length, ranges)}</${tag}>`;
      cursor = match.index + token.length;
    }
    return output + markText(text.slice(cursor), start + cursor, ranges);
  }

  function markdown(text, ranges = []) {
    const output = [];
    let body = [];
    let list = null;
    let code = null;
    let offset = 0;
    const flushBody = () => {
      if (body.length) output.push(`<p>${body.join('<br>')}</p>`);
      body = [];
    };
    const flushList = () => {
      if (list) output.push(`<${list.tag}>${list.items.map(item => `<li>${item}</li>`).join('')}</${list.tag}>`);
      list = null;
    };
    for (const line of normal(text).split('\n')) {
      const start = offset;
      offset += line.length + 1;
      const fence = /^ {0,3}(\x60{3,}|~{3,})(.*)$/.exec(line);
      if (code) {
        if (fence && fence[1][0] === code.fence[0] && fence[1].length >= code.fence.length && !fence[2].trim()) {
          output.push(`<pre><code>${code.lines.join('\n')}</code></pre>`);
          code = null;
        } else code.lines.push(markText(line, start, ranges));
        continue;
      }
      if (fence) { flushBody(); flushList(); code = { fence: fence[1], lines: [] }; continue; }
      const heading = /^ {0,3}(#{1,6})\s+(.+)/.exec(line);
      const item = /^(\s*(?:-|\*|\d+\.)\s+)(.+)/.exec(line);
      if (item) {
        flushBody();
        const tag = /\d/.test(item[1]) ? 'ol' : 'ul';
        if (list?.tag !== tag) { flushList(); list = { tag, items: [] }; }
        list.items.push(inline(item[2], start + item[1].length, ranges));
        continue;
      }
      flushList();
      if (heading || !line.trim() || /^---+$/.test(line) || /^<!--.*-->$/.test(line)) {
        flushBody();
        if (heading) {
          const level = Math.min(heading[1].length + 1, 6);
          output.push(`<h${level}>${inline(heading[2], start + line.indexOf(heading[2], heading[1].length), ranges)}</h${level}>`);
        } else if (/^---+$/.test(line)) output.push('<hr>');
      } else body.push(inline(line, start, ranges));
    }
    if (code) output.push(`<pre><code>${code.lines.join('\n')}</code></pre>`);
    flushList();
    flushBody();
    return output.join('');
  }

  function isEditRequest(prompt) {
    const query = prompt.trim();
    if (/^(wie|warum|wo|wann|was|welch\w*|how|why|when|what|where)\b/i.test(query)) return false;
    if (/^(bitte\s+)?(änder[en]?|bearbeite|ergänze|streiche|entferne|kürze|aktualisiere|überarbeite|korrigiere|ersetze|füge|schreib(?:e)?\s+.{1,70}\s+um|edit|update|rewrite|replace|remove|add|shorten|revise|fix)\b/i.test(query)) return true;
    return /^(kannst du|könntest du|ich (?:will|möchte)|(?:could|can|would) you|please)\b/i.test(query)
      && /\b(ändern|bearbeiten|ergänzen|streichen|entfernen|kürzen|aktualisieren|überarbeiten|umschreiben|korrigieren|ersetzen|hinzufügen|edit|update|rewrite|replace|remove|add|shorten|revise|fix)\b/i.test(query);
  }

  function demoEdit(content, prompt) {
    const replacement = /(?:ersetze\s+|replace\s+)[„“"'](.+?)[“”"']\s+(?:durch|with)\s+[„“"'](.*?)[“”"']/is.exec(prompt);
    if (!replacement) return null;
    if (!content.includes(replacement[1])) throw new Error('The text to replace does not occur in this file.');
    return content.replaceAll(replacement[1], () => replacement[2]);
  }

  return { contextRanges, markText, markdown, isEditRequest, demoEdit };
})();

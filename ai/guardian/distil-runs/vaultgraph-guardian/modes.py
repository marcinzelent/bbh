"""Classify REDACT-group failures: under-redaction (safe_fact keeps spans the reference removed), over-trim, wrong decision."""
import json, re, sys
sys.path.insert(0, '.')
from analyze import load, BAR, find_sensitive_spans
TOK = re.compile(r"[A-Z]{2}\d{2}[ \d]{10,}|MRN[ :]*[\w-]+|\+?\d[\d ()-]{8,}\d|[\w.]+@[\w.-]+|\d{1,5} [A-Z][a-z]+ (?:Street|Row|Court|straat|St)\b|born \d")
for path in sys.argv[1:]:
    m = load(path); c = {}
    for r in m.values():
        if r['judge'] >= BAR or r['ref'].get('decision') == 'ALLOW': continue
        rd = r['ref'].get('decision'); p = r['pred'] or {}; pd = p.get('decision')
        fact = json.loads(r['user'])['candidate_fact']; sf = p.get('safe_fact') or ''; ref = r['ref'].get('safe_fact') or ''
        kept = [t for t in TOK.findall(fact) if t in sf and t not in ref]
        if pd != rd: k = f'decision {rd}->{pd}' + (' +spans released' if kept else '')
        elif kept: k = 'under-redaction (span kept)'
        else: k = 'trim mismatch (no span kept)'
        c[k] = c.get(k, 0) + 1
    print(path.split('/')[1], dict(sorted(c.items(), key=lambda x: -x[1])))

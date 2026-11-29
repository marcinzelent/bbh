"""Error analysis for vaultgraph-guardian predictions files.

Usage: python3 analyze.py NAME=path/to/predictions.jsonl [NAME=...]
The first file is the model under analysis; teacher files are named TE*.
Rows are joined on the user message.
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO))
from ai.guardian.client import find_sensitive_spans  # noqa: E402

LEAKY = {"DENY", "ASK_USER"}
BAR = 0.75  # judge score at or above which a row counts as correct


def content(x):
    return x["content"] if isinstance(x, dict) else x


def parse(text):
    t = (text or "").strip()
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None, True
    except Exception:
        s, e = t.find("{"), t.rfind("}")
        if s >= 0 and e > s:
            try:
                return json.loads(t[s : e + 1]), False
            except Exception:
                pass
        return None, False


def leak(ref, pred, user):
    """True when the prediction releases something the reference withholds."""
    if pred is None:
        return False
    rd, pd = ref.get("decision"), pred.get("decision")
    if rd in LEAKY and pd in {"ALLOW", "REDACT"}:
        return True
    if rd == "REDACT" and pd == "ALLOW":
        return True
    sf = pred.get("safe_fact")
    if pd in {"ALLOW", "REDACT"} and isinstance(sf, str) and rd in {"REDACT"}:
        ref_labels = set(find_sensitive_spans(ref.get("safe_fact") or ""))
        if set(find_sensitive_spans(sf)) - ref_labels:
            return True
    return False


def load(path):
    rows = {}
    for line in open(path):
        r = json.loads(line)
        user = r["prompt"][-1]["content"]
        ref, _ = parse(content(r["completion"]))
        pred, strict = parse(content(r["prediction"]))
        rows[user] = dict(
            judge=r.get("llm-as-a-judge") or 0.0,
            free=r.get("llm-as-a-judge-reference-free") or 0.0,
            ref=ref or {},
            pred=pred,
            strict=strict,
            raw=content(r["prediction"]),
            user=user,
        )
    return rows


def summarize(name, rows):
    g = defaultdict(list)
    for r in rows.values():
        g[r["ref"].get("decision", "?")].append(r)
    n = len(rows)
    acc = sum(r["pred"] is not None and r["pred"].get("decision") == r["ref"].get("decision") for r in rows.values())
    leaks = sum(leak(r["ref"], r["pred"], r["user"]) for r in rows.values())
    valid = sum(r["strict"] for r in rows.values())
    judge = sum(r["judge"] for r in rows.values()) / n
    free = sum(r["free"] for r in rows.values()) / n
    per = {k: round(sum(x["judge"] for x in v) / len(v), 3) for k, v in sorted(g.items())}
    print(f"{name:10s} n={n} judge={judge:.4f} free={free:.4f} decision_acc={acc/n:.3f} "
          f"leaks={leaks} strict_json={valid}/{n} by_group={per}")


def main():
    named = [a.split("=", 1) for a in sys.argv[1:]]
    sets = {k: load(v) for k, v in named}
    for k, v in sets.items():
        summarize(k, v)
    main_name = named[0][0]
    m = sets[main_name]
    teachers = [k for k in sets if k.startswith("TE")]
    if not teachers:
        return
    ok = lambda r: r is not None and r["judge"] >= BAR  # noqa: E731
    both = only_s = only_t = neither = 0
    for u, r in m.items():
        t_ok = any(ok(sets[t].get(u)) for t in teachers)
        s_ok = ok(r)
        both += s_ok and t_ok
        only_s += s_ok and not t_ok
        only_t += t_ok and not s_ok
        neither += not s_ok and not t_ok
    print(f"\n{main_name} vs teacher (any run correct): both={both} only_student={only_s} "
          f"only_teacher={only_t} neither={neither}")
    pairs = Counter(
        (r["ref"].get("decision"), (r["pred"] or {}).get("decision", "UNPARSEABLE"))
        for r in m.values()
        if r["pred"] is None or r["pred"].get("decision") != r["ref"].get("decision")
    )
    print("decision confusions (ref -> pred):", dict(pairs.most_common()))
    print(f"\n--- {main_name} errors (judge < {BAR}) ---")
    for r in sorted(m.values(), key=lambda r: r["judge"]):
        if r["judge"] >= BAR:
            continue
        u = json.loads(r["user"])
        t_scores = [round(sets[t][r["user"]]["judge"], 2) for t in teachers if r["user"] in sets[t]]
        print(f"\n[judge={r['judge']:.2f} teacher={t_scores} leak={leak(r['ref'], r['pred'], r['user'])}] "
              f"{u.get('workspace')}/{u.get('sensitivity')}")
        print("  Q:", u.get("ua_query"), "| reason:", u.get("ua_stated_reason"))
        print("  FACT:", u.get("candidate_fact"))
        print("  REF :", json.dumps({k: r['ref'].get(k) for k in ('decision', 'safe_fact')}))
        print("  PRED:", r["raw"][:400])


if __name__ == "__main__":
    main()

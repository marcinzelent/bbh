# VaultGraph code review — 2026-11-28

Scope: everything in the repo, including the untracked `ai/` package, `.gitignore` and `.env.example`.

All 5 tests in `ai/tests/test_end_to_end.py` pass in the devcontainer, using the hashed embedder and the heuristic guardian. Findings 1–4 below were confirmed with a probe script against the seeded demo graph. The others come from reading the code.

## Security (most severe first)

### 1. Any agent that can make local HTTP requests can approve its own `ASK_USER` requests
The MCP response sends the `approval_id` back to the agent (`ai/mcp_server/server.py:133`). `POST /ai/approvals/{id}` has no authentication (`ai/api/app.py:226`).

Confirmed: I queried for the SECRET tax income over MCP, sent APPROVE for the returned id over HTTP, repeated the query, and got `EUR 118,450 (Steuernummer 29/481/00912)` back. The threat model names coding and browser agents, and those can run `curl` against localhost.

Fix:
- Don't return `approval_id` to the agent.
- Protect the approval and admin endpoints with a token that only the app backend holds, or serve them on a separate socket.

### 2. `GET /ai/graph` and `GET /ai/audit-events` leak raw facts
`GET /ai/graph` returns every raw `fact_text` with no auth and no filtering (`ai/kg/store.py:285`). It ignores `mcp_enabled`; even with `personal-tax` disabled, the raw IBAN came back. `GET /ai/audit-events` also returns the raw `candidate_fact` of every pending approval (`ai/orchestrator/pipeline.py:239`).

Either endpoint lets an agent skip the Guardian completely. Same fix as #1.

### 3. The Guardian's model output is not checked for leaked secrets
`_SENSITIVE_PATTERNS` is described as "defense-in-depth", but `_parse_and_enforce` never applies it.

Confirmed:
- A model `REDACT` whose `safe_fact` still contains the full IBAN goes out unchanged.
- A `REDACT` on a SECRET fact also goes through, because only `ALLOW` is upgraded to `ASK_USER` (`ai/guardian/client.py:162`).

Fix: run the patterns over every `safe_fact`, and force `ASK_USER`/`DENY` for any SECRET fact.

### 4. If the model returns valid JSON that isn't an object, the query crashes instead of failing closed
For output like `["ALLOW"]`, `parsed.get` raises `AttributeError`. `evaluate()` doesn't catch that, so the whole query fails with a 500 rather than a `DENY` (`ai/guardian/client.py:149`).

### 5. The default falls back to the heuristic, not to DENY
Both the code and `.env.example` default `GUARDIAN_FALLBACK_MODE` to `heuristic`. If `llama-server` crashes, a regex makes the decisions and nothing tells you. That's fine during development, but the demo and the README pitch fail-closed.

Fix: default to `deny` and report the fallback mode loudly in `/health` and the UI.

### 6. File reads are unrestricted when `VAULTGRAPH_VAULT_ROOT` is unset
`allowed_root=None` lets `/ai/ingest` read any `.txt/.md/.json/.yaml/...` file on disk (`ai/kg/extractor.py:62`). Fail closed when the root isn't configured.

### 7. An approval is tied only to the query text
The grant key is just the query string (`ai/orchestrator/pipeline.py:85`). Any client sending the same string, with any `stated_reason`, gets the one-time release. Unused approvals also never expire.

Fix: tie approvals to the request or agent and add a time limit.

## Correctness and design

- **Two processes write one JSON file.** When the MCP server runs in-process (no `VAULTGRAPH_AI_URL`), it keeps its own `KnowledgeGraphStore` and its own pending approvals. Those approvals can't be resolved from the API or GUI, and both processes `save()` the whole of `kg_state.json`, so the last writer wins. Either require proxy mode or document that clearly.
- **Every evaluated fact rewrites the whole graph to disk.** `record_edge_decision` calls `save()`, and that writes the entire KG as JSON, including 384-float vectors for every edge and chunk. With top_k=5 that's five full rewrites per query, which won't fit the <300 ms budget once real files are ingested. Keep `last_decision` in memory, or batch it into one save per query.
- **Facts are evaluated one at a time.** Each evaluation opens a new `httpx.Client`, and each `ASK_USER` can block for 2 s on the app webhook. The architecture diagram shows them running in parallel.
- **Retrieval can drop prose.** A chunk is skipped if any matched edge's text is a substring of it (`ai/kg/store.py:416`). A paragraph that mixes an arrow-triple line with prose loses the prose from chunk retrieval.
- **`score_local.py` only measures leakage by decision.** It never checks whether a `REDACT` `safe_fact` still contains the secret span, which is the leak the README calls critical. One failed HTTP call also stops the whole run.

## Repo and tooling

- `ai/`, `.gitignore` and `.env.example` are still untracked; nothing beyond the docs is committed.
- `database/schema.sql` is empty.
- The README's "Planned structure" lists an `app/` that doesn't exist yet.
- `.devcontainer/post-create.sh` checks for `pyproject.toml` at the repo root, but it lives in `ai/`, so `uv sync` never runs. Change it to `cd ai && uv sync`.
- Tests have to be run from `ai/`, because `pythonpath = [".."]` is relative.
- The `distil-local` extra lists `openai`, which nothing imports.
- Tests only exercise the heuristic path. Adding a fake model that returns malicious, malformed or leaky JSON would have caught #3 and #4.

## What's good

- The orchestrator is plain deterministic code, so a prompt injection can't talk it into skipping the Guardian.
- Every edge and chunk carries its `file_id`, and sensitivity is looked up at query time. The anti-bleed test genuinely checks this.
- Filenames are sanitized, file paths are checked with `is_relative_to`, and the graph is saved via a temp file and rename.
- The Distil dataset follows the "one `case` mutator" rule correctly, and the judge scores a leak as 0.

## Suggested next steps

Issues 1–3 undercut the project's core pitch and are cheap to fix:
1. Add an auth token for the approval and admin endpoints.
2. Stop returning `approval_id` to the agent.
3. Run the sensitive patterns on every `safe_fact`.

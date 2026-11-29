# Security fixes: Aikido findings

**Date:** 2026-11-29 · **Repository:** `bbh` (`master`) · **Scanner:** [Aikido Security](https://app.aikido.dev)

Aikido reported 21 open issues on `bbh`: 16 from its AI pentest, 5 from SAST. Every one has been addressed in code. 20 new regression tests cover the fixes, and a re-scan of the changed files with Aikido no longer reports the original findings.

| | Count |
|---|---|
| High | 4 |
| Medium | 13 |
| Low | 4 |
| Fully fixed | 20 |
| Partly fixed (see notes) | 1 |

## Verification

- **Python:** `python -m pytest -q`: 56 passed, 20 of them new, in `ai/tests/test_security_hardening.py`.
- **Frontend:** `node --test frontend/context-control/test/*.test.cjs`: 37 passed, 1 of them new.
- **Aikido re-scan** of the 16 changed files: none of the original findings come back.
- **Manual checks:** `merge.py` rejects pickle weights, unapproved base models, and unapproved chat templates. Vault reads reject a symlink swapped in after the path check.

## High severity

### 1. XSS through dialog HTML (SAST, 80)
- **Issue:** [1244289793](https://app.aikido.dev/issues/single/1244289793?groupId=183805), `frontend/context-control/app.js`
- **Problem:** `modal()` inserted the `detail`, `body` and `footer` HTML with `innerHTML`, so a value that missed escaping could run script.
- **Fix:** markup is now parsed in an inert `<template>`. Script-capable elements (`script`, `iframe`, `object`, `embed`, `base`, `meta`, `link`, `style`…), `on*` handlers, `srcdoc`, and `javascript:`/`vbscript:`/`data:` URLs are stripped before it goes into the dialog. Search results and the attachment list go through the same sanitizer.

### 2. Omitted file sensitivity bypasses a stricter workspace (AI pentest, 76)
- **Issue:** [1244309153](https://app.aikido.dev/issues/single/1244309153?groupId=183805), `ai/kg/store.py`
- **Problem:** a file ingested without a sensitivity was stored as `INTERNAL`, even in a `SECRET` workspace, which weakened Guardian's approval rules.
- **Fix:**
  - Sensitivity is now optional. When omitted, the file takes the destination workspace's `default_sensitivity`, and a new persisted `sensitivity_inherited` flag records that.
  - Changing the workspace default or moving the file recomputes inherited values, while explicit per-file overrides are kept.
  - Retrieval works out the effective sensitivity from the workspace again, as a second line of defense.
  - The HTTP `IngestRequest` no longer defaults to `INTERNAL`.

### 3. Unsafe loading of legacy pickle checkpoints during merge (AI pentest, 74)
- **Issue:** [1244309148](https://app.aikido.dev/issues/single/1244309148?groupId=183805), `ai/guardian/tools/merge.py`
- **Fix:** only safetensors adapters are accepted. `.bin`, `.pt`, `.pth`, `.ckpt` and `.pkl` files are rejected before Transformers or PEFT run, and the base model loads with `use_safetensors=True` and `local_files_only=True`.

### 4. Adapter metadata picks the Guardian base model (AI pentest, 71)
- **Issue:** [1244309172](https://app.aikido.dev/issues/single/1244309172?groupId=183805), `ai/guardian/tools/merge.py`
- **Fix:**
  - The adapter's `base_model_name_or_path` is only checked against a local allowlist (`Qwen/Qwen3.5-0.8B`, `Qwen/Qwen3.5-2B`), not used to choose a model.
  - Each allowed base is pinned to an exact commit, and its architecture must be `Qwen3_5ForConditionalGeneration`.
  - Nothing is downloaded.

## Medium severity

### 5. Guardian fails open when its policy file is missing (AI pentest, 67)
- **Issue:** [1244309194](https://app.aikido.dev/issues/single/1244309194?groupId=183805), `ai/guardian/client.py`
- **Fix:**
  - Guardian now refuses to start (`GuardianPolicyError`) if `job_description.json` is missing, unreadable, or lacks its decision vocabulary. It no longer falls back to a schema-only prompt.
  - An `ALLOW` without a valid `safe_fact` now becomes `DENY` instead of copying the raw candidate fact.

### 6. An unverified chat template can disable Guardian enforcement (AI pentest, 63)
- **Issue:** [1244309166](https://app.aikido.dev/issues/single/1244309166?groupId=183805), `ai/guardian/tools/merge.py`
- **Fix:** the adapter's `chat_template.jinja` and any template inside `tokenizer_config.json` must match an approved SHA-256 digest (the stock Qwen3.5 template). The exported model always ships the approved base template. Client-side enforcement (fix 11) still applies whatever the model outputs.

### 7. Padded or unknown workspace IDs bypass disabled workspaces (AI pentest, 60)
- **Issue:** [1244309161](https://app.aikido.dev/issues/single/1244309161?groupId=183805), `ai/kg/store.py`
- **Fix:**
  - `workspace_id` is trimmed to one canonical form wherever it is written, compared or queried.
  - A file that points at an unknown workspace is now hidden instead of treated as enabled.
  - Legacy padded IDs are corrected when the store loads.

### 8. Cookies sent to a user-chosen local port (AI pentest, 58)
- **Issue:** [1244309189](https://app.aikido.dev/issues/single/1244309189?groupId=183805), `frontend/context-control/workspace.js`
- **Fix:** workspace requests (including file upload and download) use `credentials: 'omit'`. The backend never uses cookies, so browser cookies are no longer sent to whatever endpoint is configured. Server-side Origin checks remain.

### 9. Prompt injection inside documents can steer Guardian (AI pentest, 58)
- **Issue:** [1244309184](https://app.aikido.dev/issues/single/1244309184?groupId=183805), `ai/guardian/client.py`
- **Fix:** retrieved facts are treated as untrusted. Checks applied after the model decides:
  - A fact containing instruction-like text (for example "ignore previous instructions", "system prompt", `"decision": "ALLOW"`) is sent to `ASK_USER` instead of being released.
  - A model-written `safe_fact` may not contain numbers that aren't in the source fact; otherwise it goes to `ASK_USER`.
  - Answers aren't required to be copied word for word, because the training data paraphrases and a strict check would reject about 20% of valid answers.

### 10. Automatic chat capture bypasses sensitivity-based sharing (AI pentest, 58)
- **Issue:** [1244309198](https://app.aikido.dev/issues/single/1244309198?groupId=183805), `frontend/context-control/app.js`, `chats.js`
- **Fix:**
  - The highest sensitivity level of the files a chat drew on is tracked.
  - A chat can only be saved to files at least that sensitive.
  - If a source can't be traced to a known file, only the most sensitive files are offered.
  - Automatic saving is skipped for whole-library chats whose sources can't be fully traced.

### 11. The rule-based fallback releases protected facts as `ALLOW` (AI pentest, 58)
- **Issue:** [1244309183](https://app.aikido.dev/issues/single/1244309183?groupId=183805), `ai/guardian/client.py`
- **Fix:** fallback results now go through the same final checks as model results (`_enforce_decision`): SECRET upgrade, injection checks, and redaction of protected values. A PUBLIC fact containing an IBAN, API key, password, connection string or SSN now comes back as `REDACT`.

### 12. Approved facts can be redeemed by anyone repeating the request (AI pentest, 58)
- **Issue:** [1244309178](https://app.aikido.dev/issues/single/1244309178?groupId=183805), `ai/orchestrator/pipeline.py`
- **Fix:**
  - Each pending approval issues a random `redemption_token`, returned only to the requester. Only its SHA-256 hash is stored.
  - Callers without an admin or user token can only redeem a grant by presenting the token (constant-time comparison). Matching agent, query and reason are still required too.
  - The MCP server keeps tokens per session and resends them automatically; the AI agent never sees them.
  - The TTL and single-use deletion stay as extra layers.

### 13. Startup log exposes the admin token (AI pentest, 56)
- **Issue:** [1244309164](https://app.aikido.dev/issues/single/1244309164?groupId=183805), `ai/api/app.py`
- **Fix:** the token value is never logged. When `VAULTGRAPH_ADMIN_TOKEN` is unset, a random token is generated but never disclosed, so admin endpoints stay unusable until the token is provided through a secret store.

### 14. Unvalidated storage path for the temporary write (SAST, 50)
- **Issue:** [1244289758](https://app.aikido.dev/issues/single/1244289758?groupId=183805), `ai/kg/store.py`
- **Fix:** the JSON store no longer writes to a predictable `<path>.tmp`. It creates a temp file with `mkstemp` in the target directory, then renames it into place with `os.replace`, cleaning up on failure.

### 15. Queries still running leak facts after access is revoked (AI pentest, 49)
- **Issue:** [1244309177](https://app.aikido.dev/issues/single/1244309177?groupId=183805), `ai/orchestrator/pipeline.py`
- **Fix:** just before releasing results, the pipeline checks each fact again. Its file must still exist and have MCP access, its workspace must still be enabled, it must still be in the requested scope and user's permissions, and its sensitivity must be unchanged. Otherwise it is withheld (`model_used: policy-revalidation`).

### 16. Symlink race escapes the vault folder (AI pentest, 48)
- **Issue:** [1244309208](https://app.aikido.dev/issues/single/1244309208?groupId=183805), `ai/kg/extractor.py`
- **Fix:**
  - Files are opened one folder at a time from the vault root, relative to each opened folder and without following symlinks (`O_NOFOLLOW`).
  - The open file must be a regular file under 50 MB, and parsing uses its bytes instead of reopening the path.
  - PDFs are copied to a private temp file for `pdftotext`; Office files and email are parsed from memory.

### 17. Unauthenticated approvals pile up without limit (AI pentest, 48)
- **Issue:** [1244309202](https://app.aikido.dev/issues/single/1244309202?groupId=183805), `ai/orchestrator/pipeline.py`
- **Fix:**
  - Expired, approved and denied records are deleted from memory and SQLite once a retention window passes.
  - Pending approvals are capped (`VAULTGRAPH_MAX_PENDING_APPROVALS`, default 500). When the cap is reached, new requests are denied with a clear reason instead of stored.

## Low severity

### 18. Standalone MCP accepts unlimited query sizes (AI pentest, 34)
- **Issue:** [1244309171](https://app.aikido.dev/issues/single/1244309171?groupId=183805), `ai/mcp_server/server.py`
- **Fix:**
  - `query_knowledge_graph` arguments are checked before any processing. `query` and `stated_reason` must be non-empty strings of at most 2000 characters, and ID fields at most 128, the same limits as the HTTP API.
  - The stdio transport reads at most 256 KB per message and rejects longer lines before parsing.

### 19. Unauthenticated callers can forge audit attribution (AI pentest, 24): partly fixed
- **Issue:** [1244309155](https://app.aikido.dev/issues/single/1244309155?groupId=183805), `ai/orchestrator/pipeline.py`
- **Fix:** every audit event and webhook payload records `agent_verified`, which is true only when the caller authenticated as admin or as a user. It is stored in SQLite.
- **Still open:** the self-reported `agent_client` name is still recorded, because Context Control's connection list and pause switches depend on it. Replacing it with a fixed value needs a product decision.

### 20–21. Use of `assert` for checks (SAST, 20)
- **Issues:** [1244289766](https://app.aikido.dev/issues/single/1244289766?groupId=183805) (`ai/mcp_server/server.py`), [1244289751](https://app.aikido.dev/issues/single/1244289751?groupId=183805) (`ai/api/app.py`)
- **Fix:** the `assert`s are replaced with explicit checks: an HTTP 400 in the API, and a `RuntimeError` from `_require_orchestrator()` in the MCP server. The same change was made to two more `assert`s in `ai/kg/store.py` and `ai/orchestrator/pipeline.py`.

## Schema changes

Forward-compatible. Existing SQLite databases get the new columns automatically at startup:

- `files.sensitivity_inherited INTEGER NOT NULL DEFAULT 0`
- `approval_requests.redemption_hash TEXT`
- `approval_grants.redemption_hash TEXT`
- `audit_events.agent_verified INTEGER` (NULL for legacy rows)

## Behavior changes for integrators

- `POST /ai/query` from callers without an admin or user token must include `redemption_tokens` (from the earlier `pending_approvals[].redemption_token`) to redeem an approved fact. The bundled MCP server does this automatically.
- `POST /ai/ingest` without `sensitivity` now takes the workspace default instead of `INTERNAL`.
- Guardian refuses to start without a valid `ai/guardian/dataset/job_description.json`. The file is included in the Docker image.
- `merge.py` needs the pinned base-model versions to already be in the local Hugging Face cache.

## Remaining work

- Rate and concurrency limits on `/ai/query`.
- A server-side check for chat-capture writes. The rule is currently enforced in the frontend.
- Signature or hash checks on downloaded Distil Labs model archives.
- Make `defusedxml` a required dependency. The standard-library XML fallback was flagged by the re-scan; it was already there before these fixes.

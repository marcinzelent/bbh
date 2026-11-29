# Context Control

Context Control is a frontend for a shared context library, local AI chat and MCP administration. The built-in workspace starts with fictional Studio Nord documents. Connected mode integrates with a team’s own file storage, context resolution and MCP services.

## Run locally

From the repository root, start the existing local Vaultr AI service. The service also serves the frontend and reuses the offline document parsers for PDF, Office and email files.

```sh
python3 -m ai.api.app
```

Open `http://127.0.0.1:8001/context-control/`. When the local Vaultr service is running on `:8001`, Context Control automatically connects to `/context-control/api/v1` (Workspace, Knowledge Graph & MCP gateway) and `/context-control/api/runtime` (local chat, Markdown organization & chat capture), falling back cleanly to browser-only mode when offline. PDF indexing requires `pdftotext` (Poppler) or the optional `pypdf` dependency. The frontend can also run standalone via `python3 -m http.server 4173 --bind 127.0.0.1` from its source folder. Standalone text files are indexed in the browser. Other supported formats require the Vaultr parser on localhost. Use the same frontend origin and browser profile to reopen your original files.

Use **Workspace settings** to add the local workspace API and local model endpoint. With no workspace endpoint configured, documents and workspace activity are stored in the browser. If a configured workspace fails to connect, the app shows the connection error. Connected document contents are held in memory. Chat history and the automatic capture preference are stored in the local browser profile, scoped to the API, workspace and person.

## Deploy to GCP (Cloud Run)

Pushes to `master` touching `frontend/context-control/` automatically run unit tests, container/CSP smoke checks, and deploy to Cloud Run via `.github/workflows/frontend-ci-cd.yml`.

To deploy manually from source:

```sh
gcloud run deploy context-control \
  --source frontend/context-control \
  --region europe-west3 \
  --port 8080 \
  --allow-unauthenticated
```

## Product flows

- **Home and chat.** The home page opens with a composer scoped to the full context by default. Select a file to limit the chat to that document. Sending the first message moves the composer to the bottom of a conversation. The menu button opens the library, chat history, dashboard and connections. Chat stays local by default (`Local AI · Kept local`); click the model pill in the composer (or open **Settings**) to optionally switch to **Gemini** (`Gemini 4 Hydrogen`, `Gemini 4 Neon`, `Gemini 4 Carbon`, or the backend's configured `GEMINI_MODEL`), which routes selected context excerpts through the local Vaultr backend using server-side `GEMINI_API_KEY` (blocked when `VAULTGRAPH_OFFLINE_MODE=true`). Toggle **Web search** in the composer (or **Settings**) to opt in to **Tavily** public web search (`TAVILY_API_KEY`)—available both as a Gemini function-calling tool (`tavily_search`) and alongside Local AI, with clickable web source citations (disabled by default and blocked in offline mode). Without a model service connected, it displays matching excerpts. Dictation uses an installed English language pack or the local transcription service.
- **Context library.** Select context categories at the top to view their associated original files and open the corresponding Markdown context document (such as `BUSINESS.md` or `CONTEXT.md`) from one unified workspace. Add or drop original files directly into a category, or attach or drop files on Home to save them while chatting. Inbox collects uncategorised originals, and Trash holds removed files whose linked passages are excluded from retrieval until restored. Select any file to inspect its preview, metadata, sensitivity and AI access in the right-hand panel (`MCP + Local AI` syncs the extracted document into the Vaultr Knowledge Graph under its sensitivity level; `Local only` stores it as `VAULT_ONLY` for local chat without MCP exposure; `No AI access` excludes it from both). Originals and their extracts persist in IndexedDB under the current origin, browser profile, workspace and person. Existing Markdown documents retain search, editing, clipboard sharing, download and combined multi-file editing.
- **File chat.** A document’s composer is scoped to that file and its conversation. Questions highlight the selected passages when they can be matched unambiguously in the document. Edit requests use that file’s contents and show a proposal for review before saving.
- **Chat history.** Search and reopen conversations. Save a manual context note or review suggestions from a local model. Optional automatic capture uses the local model to summarize durable information when a conversation is finished and append it to the appropriate Markdown files. A file chat can contribute only to its own file.
- **Source freshness.** See when sources were checked and which documents need review. A source sync can be requested from the library. The file service detects stale information and schedules checks. Suggestions carry the version they were based on and show the original alongside the proposed text. Applying one requires write access.
- **MCP monitoring.** See requests, agents, people, approvals and withheld sections, alongside live Distil Labs Guardian SLM, Knowledge Graph and AES-256-GCM SQLite status. Run live MCP / Guardian / Gemini 4 Untrusted Agent firewall checks directly from **Test MCP request**, adjust automatic sharing policy (`Low`, `Medium`, `High`), and approve or reject `ASK_USER` holds with one click.
- **MCP connections.** The workspace supplies its Streamable HTTP MCP endpoint (`http://127.0.0.1:8001/mcp`), local `stdio` command (`python3 -m ai.mcp_server.server`) and per-client access switches for Claude, ChatGPT, Cursor and Gemini 4 UA.

## Workspace API

When running with Vaultr (`python3 -m ai.api.app`), the built-in endpoint is `http://127.0.0.1:8001/context-control/api/v1` (auto-connected on startup). Paths below are relative to that address. The browser accepts loopback HTTP(S) endpoints. The workspace server authenticates local origin/host headers, enforces CSRF protection on writes, and verifies `If-Match` ETags.

| Method and path | Contract |
| --- | --- |
| `GET /workspace` | Returns `{account, policy, documents, agents, suggestions, activity, checkedAt?}` with authorized activity from the last 30 calendar days. |
| `GET /documents/:id` | Returns the file’s metadata and `content`. |
| `POST /documents` | Creates a file from `{title, description, content, level}` and returns the full file. The server assigns its ID, filename and version. |
| `PUT /documents/:id` | Accepts the same body as creation and the file version in `If-Match`. Returns the saved file. |
| `GET /documents/collection` | Returns all files in the combined export with metadata, versions and `content`, in export order. Requires write and export permissions. |
| `PUT /documents/collection` | Accepts `{changes: [{id, version, content}]}`. Verifies all versions and permissions in one transaction. A conflict returns 412 and saves no changes. |
| `GET /export` | Returns the authorized combined export with `Content-Type: text/markdown`. |
| `POST /search` | Accepts `{query}` and returns metadata for matching files the person can access. |
| `POST /context/resolve` | Accepts `{prompt, docId: string \| null}` and returns authorized excerpts selected for the local chat. |
| `GET /activity/:id` | Returns an activity record plus `shared`, visible `pending`, optional `reason` and `withheldFiles: [{name, total, needsApproval}]`. |
| `POST /activity/:id/decision` | Accepts `{decision: "approved" \| "rejected"}` and the displayed version in `If-Match`. |
| `PUT /policy` | Accepts `{threshold}` and the policy version in `If-Match`. |
| `PATCH /agents/:id` | Accepts `{enabled}` and the client version in `If-Match`. |
| `GET /suggestions/:id` | Returns suggestion metadata with `original`, `proposed` and `documentVersion`. |
| `POST /suggestions/:id/decision` | Accepts `{action: "apply" \| "dismiss", documentVersion}` and the suggestion version in `If-Match`. The server checks the underlying file before applying a suggestion. |
| `POST /sync` | Accepts `{}` to request a source check. Workspace metadata reports progress through `checkedAt`, document freshness and suggestions. |
| `GET /status` | Returns Vaultr AI health, Guardian SLM status, encrypted SQLite status and Knowledge Graph counts. |
| `PUT /library-files/:id` | Syncs an indexed Context Library file, sensitivity and AI access (`mcp`, `local` / `VAULT_ONLY`, `off`) with the Knowledge Graph. |
| `DELETE /library-files/:id` | Removes a trashed or disabled Context Library file from the Knowledge Graph. |
| `POST /test-request` | Executes a live MCP query (or Gemini 4 Untrusted Agent run) through the Orchestrator and Guardian SLM and returns the resulting `activity` record. |

### Fields

- `account` has `id`, `name`, `person: {id, name, role}` and optionally `mcpEndpoint`. Its `permissions` flags are `writeDocuments`, `exportContext`, `viewActivity`, `managePolicy`, `reviewRequests` and `manageConnections`.
- `policy` has `threshold` and `version`. Sensitivity levels are `low`, `medium` and `high`.
- Document metadata contains `id`, `title`, `name`, `description`, `level`, `version`, `updated` and optionally `reviewedAt`, `icon`, `color` and `freshness`. Freshness values are `current`, `review` and `stale`.
- An excerpt has `docId`, `index`, `name`, `heading`, `level` and `text`. Withheld context metadata omits text the role or request is unauthorized to see.
- A client has `id`, `name`, `color`, `enabled`, `version` and optionally `endpoint` and `lastSeenAt`.
- An activity record has `id`, `date`, `agentId`, `agent`, `actor`, the role-visible `prompt`, `status`, `threshold`, `sharedCount`, `withheldCount` and `version`. Status values are `allowed`, `pending`, `blocked`, `approved` and `rejected`.
- Suggestion metadata contains `id`, `docId`, `title`, `instruction` and `version`.

Timestamps use ISO 8601. Versions are opaque strings containing letters, digits and `.`, `_`, `:` or `-`. The frontend sends quoted ETags in `If-Match`. Use HTTP 412 for concurrent changes, 401 for missing authentication and 403 for insufficient permissions. Writes without response objects return a 2xx status. On MCP requests, the workspace server verifies the tenant, client, person and permission before selecting, filtering and releasing context.

## Local model service

When running with Vaultr (`python3 -m ai.api.app`), the built-in local runtime endpoint is `http://127.0.0.1:8001/context-control/api/runtime` (auto-connected on startup, with optional localhost `CONTEXT_CONTROL_LLM_URL` / `CONTEXT_CONTROL_STT_URL` adapters and offline extractive fallbacks). For a separate port, the model service needs CORS configured for the exact frontend origin.

| POST | Request | Success response |
| --- | --- | --- |
| `/chat` | JSON with `prompt`, `messages: [{role, text}]`, `context` containing selected excerpts, optional opt-in `provider: "local" \| "gemini"`, `model`, and `webSearch: boolean` | `{"text":"…", "provider":"local" \| "gemini", "model?":"…", "webSearchUsed?": true, "webSources?": [{title, url, snippet}]}` |
| `/organize` | JSON with `document: {title, name, markdown}` and `instruction` | `{"markdown":"…"}` |
| `/organize-context` | JSON with `documents: [{id, title, name, markdown}]` and `instruction` | `{documents: [{id, markdown}]}` with proposed changes for existing IDs |
| `/capture-chat` | JSON with `messages: [{role, text}]` and authorized `documents: [{id, name, title, description}]`. The model summarizes supported, durable information and assigns it to those IDs. | `{suggestions: [{docId, markdown}]}`. Returns an empty list when nothing qualifies. |
| `/transcribe` | Multipart form with `audio` and `language=en` | `{"text":"…"}` |

## Design references

These ten startup product entry points place the main prompt in the first view. Context Control uses the same placement principle and its own composition with the product name, a sentence describing its purpose and a single composer.

| Product | Observed entry point |
| --- | --- |
| [ChatGPT](https://chatgpt.com/) | Leading question and composer |
| [Perplexity](https://www.perplexity.ai/) | Central search composer with modes |
| [Lovable](https://lovable.dev/) | Product heading above a build prompt |
| [Bolt](https://bolt.new/) | Heading, description and build prompt |
| [v0](https://v0.app/) | Leading question and editable composer |
| [Base44](https://base44.com/) | App prompt with controls underneath |
| [Rork](https://rork.com/) | Broad mobile app prompt below the headline |
| [Kimi](https://www.kimi.com/) | Central composer with chat and task entry points |
| [Genspark](https://www.genspark.ai/) | Visible all-purpose prompt field |
| [MiniMax Code](https://agent.minimax.io/) | Product heading followed by the assistant composer |

The supplied Muse screenshots informed the document covers’ grain, muted tones and directional light. The original contact sheet was generated with the built-in ImageGen tool and is saved as [assets/document-covers.jpg](assets/document-covers.jpg).

<details>
<summary>Cover artwork prompt</summary>

> Use case: productivity-visual. Asset type: one six-panel contact sheet used as the full-bleed artwork for Markdown document covers in Context Control. Create an original macro studio photograph contact sheet of luminous folded translucent drafting vellum, matte book cloth and finely grained paper. Exact grid: three identical-width columns and two identical-height rows, edge to edge with no gutters or frames, all six independent photographic compositions. Upper row from left: muted petroleum blue and pale cyan, cool periwinkle blue with brushed silver, muted cinnamon red with warm stone. Lower row from left: deep sage and jade, rose clay and dark burgundy, ink blue with graphite and a pale crease. In each cell keep the upper-left area darker and calm for a white title added in HTML, place the broad curled paper seam or softly illuminated edge primarily on the right or lower right. Deep, rich colors, tactile matte surfaces, directionally lit and slightly imperfect like an editorial art-book cover. Strong differentiation across the six cells. Landscape, top-down artwork, no perspective on the overall contact sheet. No text, no labels, no numbers, no logos, no watermarks, no foreground objects or UI. Avoid neon, holographic rainbow, gloss blobs, digital particle effects, lens flare, people and animals.

</details>

## Source and tests

`data.js` contains the sample workspace. `services.js` provides browser storage and the local model adapter. `workspace.js` implements the live API client and validates its data contracts. `document.js` renders Markdown, maps context highlights to source text and identifies edit requests. `chats.js` stores conversations and validates chat capture targets. `attachments.js` stores original files and their extracts in IndexedDB. `file-library.js` and `file-library.css` implement the library UI. `app.js` connects the frontend to both modes.

Run the tests with Node.js. No package installation is needed.

```sh
node --test test/*.test.cjs
```

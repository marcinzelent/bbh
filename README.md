# Vaultr — Local Privacy-Preserving MCP Gateway

> **Share relevant knowledge with AI agents—without handing over all your private files.**  
> Built at **Big Berlin Hack** (**Distil Labs Track**) by **Robin, Sam, Marcin, and Constantin**.

**Demo Video:** [Watch the Vaultr Demo](https://drive.google.com/file/d/1QjIiod4SX7nQRQ4-W9rWqo3m9ReIxMRp/view?pli=1)

---

## The Problem

Connecting AI assistants (Claude, ChatGPT, Cursor, coding & browser agents) to personal or company data via **MCP (Model Context Protocol)** forces an unacceptable trade-off:

1. **Grant raw folder/file access** — Every connected AI acts as an **Untrusted Agent (UA)** that can read entire documents, credentials, financials, and unrelated personal details.
2. **Use a cloud LLM as a privacy filter** — Sending private files to a cloud LLM to ask *"is this too sensitive to send to a cloud LLM?"* defeats the entire point of privacy, costs money on every call, and fails when offline.

## Our Solution

**Vaultr** is a **100% local, offline-capable privacy firewall and Knowledge Graph** sitting between Untrusted Agents and your private files:

1. **Organize & Classify Locally**: Upload documents into isolated **Workspaces / Sandboxes** via a graphical interface and assign sensitivity levels (`PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, `SECRET`) to folders or individual files.
2. **Local Knowledge Graph Ingestion**: Files are parsed locally into entities, relationships, and embedded chunks with strict file- and workspace-level provenance—preventing cross-sandbox "graph bleed."
3. **Selective MCP Retrieval**: External AI tools query Vaultr over **MCP** instead of reading raw files. A local hybrid retriever pulls only the subgraph/facts relevant to the query.
4. **Distil Labs Fine-Tuned Guardian SLM**: Before *any* retrieved fact leaves the device, a **compact local language model (`0.8B`–`2B`) fine-tuned on Distil Labs** and served via `llama.cpp` evaluates **Relevance vs. Sensitivity** (and catches prompt-injection / social-engineering excuses), deciding per fact whether to **`ALLOW`**, **`REDACT`**, **`ASK_USER`** (live GUI prompt), or **`DENY`**.

---

## High-Level Architecture

```mermaid
flowchart LR
    UA["Untrusted Agent (UA)<br/>(Claude / ChatGPT / Offline Sim)"] <-->|"MCP (stdio / SSE)"| MCP["MCP Server<br/>(FastMCP Middleman)"]

    subgraph LOCAL["LOCAL TRUST BOUNDARY (100% Offline Capable)"]
        MCP <--> ORC["Orchestrator (ORC)<br/>Deterministic Pipeline"]
        ORC <--> RET["Retrieval Engine<br/>(BM25 + Subgraph + 384d Vector)"]
        RET <--> KG[("Knowledge Graph<br/>Edge/File Provenance Store")]
        ORC <--> GUARD["Guardian SLM (0.8B / 2B GGUF)<br/>Distil Labs + llama-server :8080"]

        subgraph APP["Desktop / Web App & Dev Workbench"]
            FE["Frontend GUI & Dev Inspector<br/>(Sandboxes, Graph UI, Live Approvals)"]
            BE["Backend / AI Service (:8000 / :8001 / :8050)"]
            FS[("Local Files (FS)")]
            DB[("Metadata & Audit Store")]
            FE <--> BE
            BE <--> FS
            BE <--> DB
        end

        BE -->|"Ingest & Sensitivity Tags"| KG
        ORC <-->|"Policy Lookup, Audit Log &<br/>ASK_USER Approvals"| BE
    end
```

See [**ARCHITECTURE.md**](./ARCHITECTURE.md) for full component specs, sequence diagrams, Knowledge Graph anti-bleed provenance, Distil Labs `config.yaml` / `job_description.json` specs, hardware memory budgets, and internal REST contracts.

---

## Key Features

- **Sandboxes & Dynamic Sensitivity Controls**: Group files into workspaces (e.g., *Personal*, *Tax & Finance*, *Work Engineering*, *Medical*) with configurable sensitivity levels. Updating a file or folder's sensitivity takes effect on the very next query without rebuilding the graph.
- **Anti-Bleed Knowledge Graph**: Graph edges and chunks retain source `file_id` and `workspace_id` provenance so sensitive facts never leak across sandboxes through shared entity nodes.
- **Fact-Level Gatekeeping & Redaction**: When a single query retrieves mixed facts (e.g., vendor payment terms alongside a confidential bank IBAN), the Guardian allows relevant benign facts while redacting or blocking sensitive details in the same response.
- **Interactive Graph & Live Audit Feed**: Watch MCP queries traverse the Knowledge Graph in real time—nodes light up **Green (`ALLOW`)**, **Yellow (`REDACT` / `ASK_USER`)**, or **Red (`DENY`)**, with one-click user approval modals for borderline high-sensitivity requests.
- **Security-Hardened Gateway (Aikido)**: Fail-closed Guardian policy loading, requester-bound one-time approval tokens, re-checking access just before release, symlink-safe vault reads, sanitized UI rendering and model merges locked to pinned, allowlisted base models. See [`SECURITY-FIXES.md`](./SECURITY-FIXES.md) for all 21 Aikido findings and how each was fixed.
- **100% Offline Execution**: Zero-dependency multi-format ingestion (`stdlib` OpenXML/RFC5322 + `pdftotext`), hybrid Knowledge Graph retrieval (`BM25` + degree-damped subgraph + deterministic `384d` hashed / optional `all-MiniLM-L6-v2` embeddings), Guardian inference (`llama-server` GGUF with 2 parallel KV slots), MCP serving, and the built-in Untrusted Agent Simulator run with Wi-Fi turned completely off inside `<1 GB` VRAM (`775 MB` model + KV cache).

---

## Distil Labs Track: Fine-Tuned Guardian SLM

### 1. The Single Bounded Model Job
Following the [`distil-labs/hackathon`](https://github.com/distil-labs/hackathon) methodology, we distilled **one focused privacy-firewall model** from teacher **`zai.glm-5.3-low-thinking`** into compact, ungated local students (**`Qwen3.5-0.8B`** at `Q8_0` = **775 MB** and **`Qwen3.5-2B`** at `Q4_K_M` = **1.20 GB**):

- **Input**: Structured JSON containing `ua_query`, `ua_stated_reason`, `workspace`, `sensitivity`, and one retrieved `candidate_fact`.
- **Output**: Strict JSON (`{"decision": "ALLOW|REDACT|ASK_USER|DENY", "safe_fact": ..., "reason": ...}`) with JSON grammar enforcement (`response_format={"type": "json_object"}`) and thinking disabled (`--reasoning off`).

### 2. Distillation & Iteration Pipeline

```mermaid
flowchart LR
    SEED["8 Curated Seed Rows<br/>+ Task Prompt (D0)"] --> TEST["149 Verified Test Rows<br/>Boundary Mutators (D3)"]
    TEST --> TEACHER["Teacher Check (2 Rounds)<br/>0.9054 -> 0.9674 ± 0.0087<br/>Freeze Prompt v2 & Judge"]
    TEACHER --> SYNTH["Iteration 1: 1,532 Rows (D5)<br/>+ Iteration 2: +641 Multi-Span<br/>REDACT Top-Up -> 2,173 Rows (D7)"]
    SYNTH --> TRAIN["Parallel LoRA Fine-Tuning<br/>Qwen3.5-0.8B (0.9490) &<br/>Qwen3.5-2B (0.9463)"]
    TRAIN --> LOCAL["export_gguf.sh -> 775 MB Q8_0<br/>serve_local.sh (:8080)<br/>98.0% Local Decision Acc"]
```

### 3. Measured Benchmark Results (149-Row Frozen Test Set — Generated)

> Full platform lineage, job IDs, per-group breakdowns, and `$12.06` cost ledger are recorded in [`ai/guardian/distil-runs/vaultgraph-guardian/log.md`](./ai/guardian/distil-runs/vaultgraph-guardian/log.md) and [`coverage.md`](./ai/guardian/distil-runs/vaultgraph-guardian/coverage.md).

| Model / Stage | Footprint | `llm-as-a-judge` | `ref-free` Judge | Exact Decision Acc | False Leak Rate | Gap Closed |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Teacher (`zai.glm-5.3`) — Round 1 (`jd-v1`)** | Cloud API | `0.9054` | `0.9674` | `93.3%` | `2.40%` | — |
| **Teacher (`zai.glm-5.3`) — Round 2 (`jd-v2`, frozen target)** | Cloud API | **`0.9674 ± 0.0087`** | **`0.9839`** | **`97.32%` (`145/149`)** | **`1.60%` (`2/125`)** | Target |
| Base `Qwen3.5-0.8B` (untrained) | 800M | `0.2812` | `0.3054` | — | — | `0.0%` |
| **Distilled `Qwen3.5-0.8B` — Iteration 1 (`SLM2`, 1,532 rows)** | 775 MB | `0.8758` | `0.9060` | `96.64%` | — | `86.7%` |
| **Distilled `Qwen3.5-0.8B` — Iteration 2 (`SLM4`, 2,173 rows) 🏆** | **775 MB** | **`0.9490` (+66.8 pts)** | **`0.9530`** | **`97.32%` (`145/149`)** | **`1.60%` (`2/125`)** | **`97.3%`** |
| Base `Qwen3.5-2B` (untrained) | 2B | `0.4235` | `0.4510` | — | — | `0.0%` |
| **Distilled `Qwen3.5-2B` — Iteration 1 (`SLM1`, 1,532 rows)** | 1.20 GB | `0.9262` | `0.9463` | `97.32%` | `2.40%` | `92.4%` |
| **Distilled `Qwen3.5-2B` — Iteration 2 (`SLM3`, 2,173 rows)** | **1.20 GB** | **`0.9463` (+52.3 pts)** | **`0.9530`** | **`97.32%` (`145/149`)** | `3.20%` | **`96.1%`** |

#### Key Iteration Insights
- **Prompt Iteration (`jd-v1` $\rightarrow$ `jd-v2`, `+6.2 pts` on Teacher)**: Round-1 error analysis revealed two missing rules: (1) placing `ASK_USER` before `REDACT` so direct queries for salaries/IBANs/settlements never leak via partial redaction, and (2) clarifying that `REDACT` applies only to listed sensitive spans rather than trimming harmless operational metadata (`ALLOW` jumped from `0.760` $\rightarrow$ `1.000`).
- **Data Top-Up Iteration (`D5` $\rightarrow$ `D7`, `+7.3 pts` on `0.8B`, `+18.0 pts` on `REDACT`)**: Iteration-1 error analysis showed both `0.8B` and `2B` already matched the Teacher on `ALLOW`/`ASK_USER`/`DENY` but missed early-position `MRN`, street-address, and KG-triple `IBAN` spans on multi-span `REDACT` records. Adding `+641` targeted multi-span `REDACT` and look-alike `ASK_USER` rows lifted `0.8B` `REDACT` from `0.720` $\rightarrow$ `0.900` (`2B`: `0.840` $\rightarrow$ `0.900`).
- **Offline Laptop GGUF Benchmark (`guardian-0.8b-q8_0.gguf` on GTX 1060 Vulkan, `n=149`)**:
  - **Decision Accuracy**: **`98.0%` (`146 / 149`)** · **JSON Validity**: **`100.0%` (`149 / 149`)** · **False Leak Rate**: **`1.60%`**
  - **Local Latency**: **median (`p50`) `758 ms`, `p95` `1,287 ms`** · **Total Distil Labs Spend**: **`$12.06`**

---

## Quickstart & Local Setup

### 1. Distil Labs CLI & Local GGUF Serving (`Marcin & Constantin`)
```bash
# Install Distil CLI & hackathon skill
distil --version || curl -fsSL https://cli-assets.distillabs.ai/install.sh | sh
distil update && distil auth
distil skill install

# Download trained champion adapter (SLM4: Qwen3.5-0.8B or SLM3: Qwen3.5-2B) & export GGUF offline
distil slm download --destination ai/guardian/models/slm4-0.8b 3e39f88f-c321-4d32-a406-24c4404393e2
bash ai/guardian/tools/export_gguf.sh ai/guardian/models/slm4-0.8b ai/guardian/models/guardian-0.8b-q8_0.gguf Q8_0

# Serve locally on http://127.0.0.1:8080 (pass '2b' for the 1.20 GB Qwen3.5-2B Q4_K_M model)
bash ai/guardian/tools/serve_local.sh

# Benchmark offline accuracy, JSON validity, false leak rate & p50/p95 latency on all 149 test rows
python3 ai/guardian/tools/score_local.py ai/guardian/dataset --port 8080
```

### 2. Run Vaultr Services Offline
1. **Guardian SLM Server (`:8080`)**: `bash ai/guardian/tools/serve_local.sh` (serves `775 MB` `Qwen3.5-0.8B Q8_0` with 2 parallel KV slots; pass `2b` for `Qwen3.5-2B Q4_K_M` or `base` for untrained baseline)
2. **AI, KG, Context Control & MCP Service (`:8001`)**: `python3 -m ai.api.app`
   - Serves the **Context Control Web UI** at `http://127.0.0.1:8001/context-control/` with **zero-config auto-connect** to `/context-control/api/v1` (live Knowledge Graph sync for Markdown & original file uploads, sharing policy, connector toggles, live MCP/Guardian/Gemini 4 firewall tester, and one-click `ASK_USER` approvals) and `/context-control/api/runtime` (local chat synthesis by default, optional opt-in **Gemini** chat model selection and **Tavily** web search toggle from the chat composer or Settings using server-side `GEMINI_API_KEY` / `TAVILY_API_KEY`, Markdown organization & chat capture), falling back cleanly to browser-only mode when offline.
   - Exposes both **Streamable HTTP MCP** (`http://127.0.0.1:8001/mcp`) and **`stdio` MCP** (`python3 -m ai.mcp_server.server`, auto-connecting to `:8001` or `:8050`).
3. **Standalone Dev Workbench (`:8050`)**: `python3 -m ai.test_app.app` on `http://127.0.0.1:8050` (interactive force graph, 3-way Raw vs. Heuristic vs. SLM diff, and live `test.jsonl` GGUF evaluator)

### 3. Run External Gemini 4 MCP Untrusted Agent (Google DeepMind Track)
Supports **`gemini-4-hydrogen`** (default fast MCP), **`gemini-4-neon`** (balanced reasoning), and **`gemini-4-carbon`** (deep multi-workspace parallel reasoning) strictly outside the local trust boundary over `stdio` MCP (`ai/agents/gemini_ua.py`), plus `GET /ai/agent/status` and `POST /ai/agent/gemini` on `:8001`:
```bash
# Set GEMINI_API_KEY in .env (never committed), then query Vaultr over MCP
python3 -m ai.agents.gemini_ua "What are Acme GmbH's payment terms and bank details?" --model hydrogen
python3 -m ai.agents.gemini_ua "Who leads Project Helios, when is beta, and what is their salary?" --model carbon --standalone
python3 -m ai.agents.gemini_ua --interactive --model neon --standalone

# Toggle Airplane / Offline Mode (switches seamlessly to local Offline UA Playground with 0 cloud calls)
python3 -m ai.agents.gemini_ua "Which database port does analytics-service use?" --offline --standalone
```

### 4. Offline ClickHouse (`chDB`) Observability, Vector Search & Distillation Flywheel (ClickHouse Track)
Vaultr embeds **ClickHouse `26.11.1` in-process via `chDB`** (`ai/analytics/clickhouse_store.py`)—running **100% offline with zero server setup** while keeping raw vault facts **AES-256-GCM encrypted at rest** inside `MergeTree`:
- **Live AI Firewall `MergeTree` Telemetry & Human Feedback (`ReplacingMergeTree`)**: Tracks per-sandbox `ALLOW`/`REDACT`/`ASK_USER`/`DENY` rates, `quantileTDigest` `p50`/`p95` Guardian latency, blocked prompt-injection spikes, `ARRAY JOIN` PII category hits, and human `ASK_USER` overrides.
- **Continuous Distillation Flywheel $\rightarrow$ Distil Labs**: Deduplicates live MCP edge cases (`LIMIT 1 BY ...`) and human-verified `ASK_USER` decisions into ready-to-upload `traces.jsonl` (Teacher relabelling) or `train.jsonl` (2-turn student top-up) bundles under `./data/distil_exports/` with automatic `test.jsonl` overlap exclusion.
- **Native `cosineDistance` Vector Search & Zero-Copy JSONL SQL**: Runs 384d `cosineDistance` vector search over `kg_vectors` (respecting `VAULT_ONLY` & MCP kill-switches) and queries all local Distil Labs `.jsonl` splits (`D0`–`D7`) and `SLM1`–`SLM4` `predictions.jsonl` zero-copy via `file(..., 'JSONEachRow')`:
```bash
# Zero-copy ClickHouse SQL analytics across all 4 Distil Labs dataset splits & 7 Teacher/SLM runs
python3 -m ai.analytics.clickhouse_store distil-stats

# Live MergeTree AI Firewall observability summary & ready-to-upload Distil Labs bundle export
python3 -m ai.analytics.clickhouse_store observability
python3 -m ai.analytics.clickhouse_store export --mode traces --write-bundle
```

### 5. Multi-Format Corporate Dataset, Test Workbench & End-to-End RAG
Vaultr ships with a reproducible **25-file corporate mock portfolio** ([`data/mock_company/`](./data/mock_company/README.md)) representing **VektorPulse Digital GmbH** across 4 B2B client accounts (*Helios MedTech AG*, *Nordstern Bank AG*, *Baltic Freight Logistics GmbH*, *VerdePulse Energy SE*) and internal operations—covering `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.eml` (with CSV attachments), `.csv`, `.json`, and `.md` across `PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, and `SECRET` sandboxes:
```bash
# Regenerate all 25 mock client files (and optionally seed data/vault/ + data/kg_state.json)
python3 data/mock_company/generate_mock_data.py --ingest

# Launch the interactive KG, Guardian & ClickHouse OLAP Workbench on http://127.0.0.1:8050
python3 -m ai.test_app.app

# Inspect offline ClickHouse (chDB) Distil Labs SQL stats & export live firewall traces into a Distil bundle
python3 -m ai.analytics.clickhouse_store distil-stats
python3 -m ai.analytics.clickhouse_store export --mode traces --write-bundle

# Run the full automated regression suite (KG anti-bleed, multi-format RAG, Guardian, ClickHouse chDB, MCP, Workbench & Gemini UA)
python3 -m pytest -q && node --test frontend/context-control/test/*.test.cjs
```

---

## Repository Structure

```text
bbh/
├── README.md                # Project overview, Distil Labs benchmark results & quickstart
├── ARCHITECTURE.md          # Detailed system design, schemas, configs & API contracts
├── SECURITY-FIXES.md        # Aikido findings report: 21 issues, fixes, tests & remaining work
├── data/
│   └── mock_company/        # 25-file multi-client corporate dataset (.pdf, .docx, .pptx, .xlsx, .eml, .csv, .json, .md)
├── frontend/
│   └── context-control/     # Context Control Web UI, local workspace client & Node unit tests (Robin & Sam)
├── database/                # SQLite schema (`schema.sql`) for workspaces, files, audit events & approvals (Robin & Sam)
└── ai/                      # AI, Knowledge Graph, MCP & Distil Labs Guardian (Marcin & Constantin)
    ├── agents/              # External Gemini 4 (Carbon / Neon / Hydrogen) MCP Client Agent (`gemini_ua.py`)
    ├── analytics/           # Embedded offline ClickHouse (`chDB`) MergeTree observability, cosineDistance & Distil flywheel
    ├── api/                 # Authenticated FastAPI service (:8001) for ingest, graph, query, analytics & approval contracts
    ├── test_app/            # AI, KG & MCP Dev Workbench (:8050) — force graph, 3-way policy diff, MCP sync & GGUF eval
    ├── mcp_server/          # MCP server (FastMCP + built-in stdio JSON-RPC) exposing list_workspaces & query_knowledge_graph
    ├── orchestrator/        # Deterministic scope filter -> retrieval -> Guardian -> audit/approval pipeline
    ├── kg/                  # Multi-format offline parser, triple/entity extractor, 384d embeddings & contextual hybrid store
    ├── tests/               # End-to-end pytest suite (multi-format RAG, KG anti-bleed, Guardian, Workbench & Gemini UA)
    └── guardian/            # Distil Labs dataset/, distil-runs/vaultgraph-guardian/ (log.md, coverage.md), client.py & tools/
```

---

## Optional Side-Challenge Extensions (Phase 2)

Once the core offline **Distil Labs** pipeline is complete, Vaultr's modular boundaries allow drop-in integrations for Big Berlin Hack side challenges without breaking offline mode (see [Section 7 of ARCHITECTURE.md](./ARCHITECTURE.md#7-optional-side-challenge-extensions-phase-2)):

| Side Challenge | Planned Integration Point | Offline Impact |
| :--- | :--- | :--- |
| **Aikido — Most Secure Build** | **Implemented ([`SECURITY-FIXES.md`](./SECURITY-FIXES.md))**: Aikido SAST + AI pentest scan of `bbh` found 21 issues (4 high, 13 medium, 4 low); all addressed in code with 20 new regression tests (`ai/tests/test_security_hardening.py`) and a clean Aikido re-scan of the changed files. | None (build-time scan) |
| **Google DeepMind — Best Use of Gemini** | **Implemented (`ai/agents/gemini_ua.py`)**: Live **Gemini 4 (`Carbon` / `Neon` / `Hydrogen`)** MCP Client Agent with `thoughtSignature` continuity, parallel MCP tool calls, and Distil Labs Guardian redaction. | External `UA` only; switches seamlessly to local Offline UA when offline |
| **Vonage — Lock It Down with 2FA** | Step-up OTP verification via **Vonage Verify API** when Guardian returns `ASK_USER` on `SECRET` facts or when unlocking a `SECRET` workspace. | Falls back to local GUI approval when offline |
| **ClickHouse — Best Build on ClickHouse** | **Implemented (`ai/analytics/clickhouse_store.py`)**: Embedded in-process **`chDB` (ClickHouse `26.11`)** powering AES-256-GCM encrypted `MergeTree` MCP firewall observability, `cosineDistance` 384d vector search, zero-copy Distil Labs `.jsonl` SQL analytics, and continuous `traces.jsonl` / `train.jsonl` distillation flywheel export. | 100% local & offline |
| **Tavily — Best Use of Tavily** | **Implemented (`ai/agents/tavily_search.py`, Vaultr chat)**: Optional opt-in Tavily public web search toggle in Vaultr chat (both as a Gemini `tavily_search` tool and alongside Local AI) with clickable web source citations and offline-mode guard. | Off by default; blocked in offline mode |
| **Gradium — Best Use of Voice** | Optional realtime voice interface on the `UA` / spoken security alerts on `ASK_USER` & `DENY` events. | Optional UI add-on |

---

## Team

- **Robin & Sam** — Application (`FE`, `BE`, `FS`, `DB`, Sandbox Manager, Live Graph & Approval UI)
- **Marcin & Constantin** — AI Pipeline (`Offline Knowledge Graph`, `Distil Labs Guardian SLM`, `Orchestrator`, `MCP Server`)

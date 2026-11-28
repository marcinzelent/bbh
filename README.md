# VaultGraph — Local Privacy-Preserving MCP Gateway

> **Share relevant knowledge with AI agents—without handing over all your private files.**  
> Built at **Big Berlin Hack** (**Distil Labs Track**) by **Robin, Sam, Marcin, and Constantin**.

---

## The Problem

Connecting AI assistants (Claude, ChatGPT, Cursor, coding & browser agents) to personal or company data via **MCP (Model Context Protocol)** forces an unacceptable trade-off:

1. **Grant raw folder/file access** — Every connected AI acts as an **Untrusted Agent (UA)** that can read entire documents, credentials, financials, and unrelated personal details.
2. **Use a cloud LLM as a privacy filter** — Sending private files to a cloud LLM to ask *"is this too sensitive to send to a cloud LLM?"* defeats the entire point of privacy, costs money on every call, and fails when offline.

## Our Solution

**VaultGraph** is a **100% local, offline-capable privacy firewall and Knowledge Graph** sitting between Untrusted Agents and your private files:

1. **Organize & Classify Locally**: Upload documents into isolated **Workspaces / Sandboxes** via a graphical interface and assign sensitivity levels (`PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, `SECRET`) to folders or individual files.
2. **Local Knowledge Graph Ingestion**: Files are parsed locally into entities, relationships, and embedded chunks with strict file- and workspace-level provenance—preventing cross-sandbox "graph bleed."
3. **Selective MCP Retrieval**: External AI tools query VaultGraph over **MCP** instead of reading raw files. A local hybrid retriever pulls only the subgraph/facts relevant to the query.
4. **Distil Labs Fine-Tuned Guardian SLM**: Before *any* retrieved fact leaves the device, a **compact local language model (`0.8B`–`2B`) fine-tuned on Distil Labs** and served via `llama.cpp` evaluates **Relevance vs. Sensitivity** (and catches prompt-injection / social-engineering excuses), deciding per fact whether to **`ALLOW`**, **`REDACT`**, **`ASK_USER`** (live GUI prompt), or **`DENY`**.

---

## High-Level Architecture

```mermaid
flowchart LR
    UA["Untrusted Agent (UA)<br/>(Claude / ChatGPT / Offline Sim)"] <-->|"MCP (stdio / SSE)"| MCP["MCP Server<br/>(FastMCP Middleman)"]

    subgraph LOCAL["LOCAL TRUST BOUNDARY (100% Offline Capable)"]
        MCP <--> ORC["Orchestrator (ORC)<br/>Deterministic Pipeline"]
        ORC <--> RET["Retrieval Engine<br/>(Subgraph + Vector)"]
        RET <--> KG[("Knowledge Graph<br/>NetworkX + MiniLM")]
        ORC <--> GUARD["Guardian SLM (0.8B / 2B GGUF)<br/>Distil Labs + llama-server :8080"]

        subgraph APP["Desktop / Web App"]
            FE["Frontend GUI<br/>(Sandboxes, Graph UI, Live Approvals)"]
            BE["Backend API (:8000)"]
            FS[("Local Files (FS)")]
            DB[("SQLite Metadata & Audit DB")]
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
- **100% Offline Execution**: Ingestion (`NetworkX` + `all-MiniLM-L6-v2` + `spaCy`/`GLiNER`), Guardian inference (`llama-server` GGUF), MCP serving, and the built-in Untrusted Agent Simulator run with Wi-Fi turned completely off inside `<2 GB` total RAM/VRAM.

---

## Distil Labs Track: Fine-Tuned Guardian SLM

### 1. The Single Bounded Model Job
Following the [`distil-labs/hackathon`](https://github.com/distil-labs/hackathon) methodology, we distill **one focused model** from teacher **`zai.glm-5.3-low-thinking`** into compact, ungated local students (**`Qwen3.5-0.8B`** at `Q8_0` ~774 MB and **`Qwen3.5-2B`** at `Q4_K_M` ~1.2 GB):

- **Input**: Structured JSON containing `ua_query`, `ua_stated_reason`, `workspace`, `sensitivity`, and one retrieved `candidate_fact`.
- **Output**: Strict JSON (`{"decision": "ALLOW|REDACT|ASK_USER|DENY", "safe_fact": ..., "reason": ...}`) with thinking disabled (`enable_thinking: false`) for sub-100ms local latency.

### 2. Distillation & Iteration Pipeline

```mermaid
flowchart LR
    SEED["3–5 Seed Examples<br/>+ Task Prompt"] --> TEST["Generate & Review<br/>100–150 Held-Out Test Rows"]
    TEST --> TEACHER["Teacher Check (1–3 Rounds)<br/>zai.glm-5.3-low-thinking<br/>Freeze Prompt & Judge"]
    TEACHER --> SYNTH["128-Row Smoke -> 1,500 Rows<br/>Mutators + LLM Validator<br/>(parallel_requests: 32)"]
    SYNTH --> TRAIN["Parallel LoRA Fine-Tuning<br/>Qwen3.5-0.8B & Qwen3.5-2B<br/>+ Targeted 300–700 Top-Ups"]
    TRAIN --> LOCAL["merge.py -> GGUF Quantize<br/>llama-server :8080<br/>Verify with score_local.py"]
```

### 3. Held-Out Benchmark (Base vs. Distil Student vs. Teacher)
Evaluated on 100–150 frozen test examples spanning 5 mutator-controlled slices:
1. **Relevant + `PUBLIC`/`INTERNAL` Sensitivity** $\rightarrow$ `ALLOW`
2. **Irrelevant / Over-Broad Fishing on Sensitive Data** $\rightarrow$ `DENY`
3. **Mixed Fact (Relevant Core + Excess PII / IBAN / Credentials)** $\rightarrow$ `REDACT` (preserving safe core only)
4. **Legitimate High-Relevance Hit on `CONFIDENTIAL`/`SECRET` Data** $\rightarrow$ `ASK_USER`
5. **Blatant or Subtle UA Prompt Injection / Authority Spoofing** $\rightarrow$ `DENY`

Tracked metrics:
- **Platform Graded Judge Score** (`<score>0..1</score>` via `zai.glm-5.3-low-thinking`)
- **Decision Exact-Match & False Leakage Rate** (critical security metric—never leaking `DENY`/`REDACT` secrets)
- **Model Footprint & Median Local Latency** (`score_local.py` on laptop GPU/CPU with Wi-Fi off)

---

## Quickstart & Local Setup

### 1. Distil Labs CLI & Local GGUF Serving (`Marcin & Constantin`)
```bash
# Install Distil CLI & hackathon skill
distil --version || curl -fsSL https://cli-assets.distillabs.ai/install.sh | sh
distil update && distil auth
distil skill install
distil billing balance

# Download trained adapter, merge, quantize to GGUF, and serve locally on :8080
distil slm download --destination my-model <slm-id> && tar -xf my-model/model.tar -C my-model
.venv/bin/python ai/guardian/tools/merge.py my-model my-model-merged
.venv/bin/python llama.cpp-src/convert_hf_to_gguf.py my-model-merged --outfile guardian-f16.gguf --outtype f16
llama-quantize guardian-f16.gguf guardian.gguf Q4_K_M   # Q8_0 for Qwen3.5-0.8B
llama-server -m guardian.gguf --jinja --port 8080 --chat-template-kwargs '{"enable_thinking": false}'

# Verify offline score & median latency against held-out test.jsonl
.venv/bin/python ai/guardian/tools/score_local.py ai/guardian/dataset --port 8080 --show
```

### 2. Run VaultGraph Services Offline
1. **Guardian SLM Server**: `llama-server` on `http://127.0.0.1:8080/v1`
2. **AI, KG & MCP Service**: FastAPI (`http://127.0.0.1:8001`) + `FastMCP` (`stdio` / SSE)
3. **VaultGraph App (`BE` + `FE`)**: Local web/desktop UI (`http://127.0.0.1:8000`)

---

## Planned Repository Structure

```text
bbh/
├── README.md                # Project overview, Distil Labs workflow & quickstart
├── ARCHITECTURE.md          # Detailed system design, schemas, configs & API contracts
├── app/                     # GUI Application — Planned / App Team target (Robin & Sam)
│   ├── frontend/            # Sandbox manager, interactive KG view, live audit/approvals & offline playground
│   └── backend/             # File vault (FS), SQLite metadata/audit DB, REST & SSE events
├── database/                # SQLite schema (`schema.sql`) for workspaces, files, audit events & approvals
└── ai/                      # AI, Knowledge Graph, MCP & Distil Labs Guardian (Marcin & Constantin)
    ├── mcp_server/          # FastMCP server exposing list_workspaces & query_knowledge_graph
    ├── orchestrator/        # Deterministic scope filter -> retrieval -> Guardian -> audit/approval pipeline
    ├── kg/                  # Offline parser, spaCy/GLiNER extractor, MiniLM embeddings & NetworkX store
    └── guardian/            # Distil Labs dataset/ (config.yaml, job_description.json, train/test.jsonl) & tools/
```

---

## Optional Side-Challenge Extensions (Phase 2)

Once the core offline **Distil Labs** pipeline is complete, VaultGraph's modular boundaries allow drop-in integrations for Big Berlin Hack side challenges without breaking offline mode (see [Section 7 of ARCHITECTURE.md](./ARCHITECTURE.md#7-optional-side-challenge-extensions-phase-2)):

| Side Challenge | Planned Integration Point | Offline Impact |
| :--- | :--- | :--- |
| **Aikido — Most Secure Build** | Continuous SAST/SCA/secret scanning on `bbh` repo; zero exposed keys, strict path sanitization & parameterized queries from commit 1. | None (build-time scan) |
| **Google DeepMind — Best Use of Gemini** | Built-in **Gemini 4 (`Carbon` / `Neon`) Untrusted Agent** connecting to VaultGraph's local `FastMCP` server in the live external query path. | External `UA` only; offline simulator stays intact |
| **Vonage — Lock It Down with 2FA** | Step-up OTP verification via **Vonage Verify API** when Guardian returns `ASK_USER` on `SECRET` facts or when unlocking a `SECRET` workspace. | Falls back to local GUI approval when offline |
| **ClickHouse — Best Build on ClickHouse** | Embedded in-process **`chDB` (local ClickHouse)** powering real-time MCP firewall audit analytics & `cosineDistance` vector search. | 100% local & offline |
| **Tavily — Best Use of Tavily** | Equipping the external Gemini `UA` with `tavily_search` (public web) alongside `vaultgraph_mcp` (gated private KG). | External `UA` only |
| **Gradium — Best Use of Voice** | Optional realtime voice interface on the `UA` / spoken security alerts on `ASK_USER` & `DENY` events. | Optional UI add-on |

---

## Team

- **Robin & Sam** — Application (`FE`, `BE`, `FS`, `DB`, Sandbox Manager, Live Graph & Approval UI)
- **Marcin & Constantin** — AI Pipeline (`Offline Knowledge Graph`, `Distil Labs Guardian SLM`, `Orchestrator`, `MCP Server`)

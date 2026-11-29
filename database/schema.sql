-- VaultGraph Unified Local SQLite Schema
-- Covers Workspaces, Files (with Customer/Case scoping & VAULT_ONLY), Encrypted KG Nodes/Edges/Chunks,
-- Persisted Audit Events, Approval Requests/Grants, Session Pseudonyms, and Per-User ACLs.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS vault_meta (
    key                 TEXT PRIMARY KEY,
    value               TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id            TEXT PRIMARY KEY,
    description             TEXT NOT NULL DEFAULT '',
    default_sensitivity     TEXT NOT NULL DEFAULT 'INTERNAL'
                            CHECK (default_sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET', 'VAULT_ONLY')),
    mcp_enabled             INTEGER NOT NULL DEFAULT 1 CHECK (mcp_enabled IN (0, 1)),
    privacy_mode            TEXT NOT NULL DEFAULT 'standard'
                            CHECK (privacy_mode IN ('standard', 'anonymize', 'never_reveal', 'allow')),
    redact_categories_json  TEXT NOT NULL DEFAULT '[]',
    use_pseudonyms          INTEGER NOT NULL DEFAULT 0 CHECK (use_pseudonyms IN (0, 1)),
    require_customer_scope  INTEGER NOT NULL DEFAULT 0 CHECK (require_customer_scope IN (0, 1)),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS files (
    file_id             TEXT PRIMARY KEY,
    workspace_id        TEXT NOT NULL REFERENCES workspaces(workspace_id) ON DELETE CASCADE,
    filename            TEXT NOT NULL,
    storage_path        TEXT NOT NULL DEFAULT '',
    sensitivity         TEXT NOT NULL DEFAULT 'INTERNAL'
                        CHECK (sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET', 'VAULT_ONLY')),
    -- 1 when `sensitivity` follows the workspace's `default_sensitivity` instead of an explicit override
    sensitivity_inherited INTEGER NOT NULL DEFAULT 0 CHECK (sensitivity_inherited IN (0, 1)),
    mcp_enabled         INTEGER NOT NULL DEFAULT 1 CHECK (mcp_enabled IN (0, 1)),
    customer_id         TEXT,
    case_id             TEXT,
    ingestion_status    TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (ingestion_status IN ('PENDING', 'INDEXED', 'FAILED')),
    chunks_count        INTEGER NOT NULL DEFAULT 0,
    entities_count      INTEGER NOT NULL DEFAULT 0,
    edges_count         INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_files_workspace ON files(workspace_id);
CREATE INDEX IF NOT EXISTS idx_files_customer ON files(customer_id);
CREATE INDEX IF NOT EXISTS idx_files_case ON files(case_id);

CREATE TABLE IF NOT EXISTS kg_nodes (
    id                  TEXT PRIMARY KEY,
    label               TEXT NOT NULL,
    entity_type         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kg_edges (
    id                  TEXT PRIMARY KEY,
    source              TEXT NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
    target              TEXT NOT NULL REFERENCES kg_nodes(id) ON DELETE CASCADE,
    relation            TEXT NOT NULL,
    fact_text           TEXT NOT NULL,
    file_id             TEXT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    last_decision       TEXT,
    vector_blob         BLOB
);

CREATE INDEX IF NOT EXISTS idx_kg_edges_file ON kg_edges(file_id);

CREATE TABLE IF NOT EXISTS kg_chunks (
    id                  TEXT PRIMARY KEY,
    text                TEXT NOT NULL,
    file_id             TEXT NOT NULL REFERENCES files(file_id) ON DELETE CASCADE,
    vector_blob         BLOB
);

CREATE INDEX IF NOT EXISTS idx_kg_chunks_file ON kg_chunks(file_id);

CREATE TABLE IF NOT EXISTS audit_events (
    request_id          TEXT PRIMARY KEY,
    timestamp           TEXT NOT NULL,
    agent_client        TEXT NOT NULL,
    user_id             TEXT,
    session_id          TEXT,
    query               TEXT NOT NULL,
    stated_reason       TEXT NOT NULL,
    workspace_id        TEXT,
    customer_id         TEXT,
    case_id             TEXT,
    results_json        TEXT NOT NULL,
    -- 0 when `agent_client` is a self-reported label from an unauthenticated caller; NULL for legacy rows
    agent_verified      INTEGER
);

CREATE INDEX IF NOT EXISTS idx_audit_events_timestamp ON audit_events(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_audit_events_user ON audit_events(user_id);

CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id         TEXT PRIMARY KEY,
    request_id          TEXT NOT NULL,
    fact_id             TEXT NOT NULL,
    agent_client        TEXT NOT NULL,
    user_id             TEXT,
    query               TEXT NOT NULL,
    stated_reason       TEXT NOT NULL,
    workspace_id        TEXT NOT NULL,
    customer_id         TEXT,
    case_id             TEXT,
    file_id             TEXT NOT NULL,
    sensitivity         TEXT NOT NULL
                        CHECK (sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET', 'VAULT_ONLY')),
    candidate_fact      TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING', 'APPROVED', 'DENIED', 'EXPIRED')),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    expires_at          TEXT NOT NULL,
    resolved_at         TEXT,
    -- SHA-256 of the one-time redemption token handed only to the original requester
    redemption_hash     TEXT
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_status ON approval_requests(status, expires_at);

CREATE TABLE IF NOT EXISTS approval_grants (
    approval_id         TEXT PRIMARY KEY,
    fact_id             TEXT NOT NULL,
    agent_client        TEXT NOT NULL,
    user_id             TEXT,
    workspace_id        TEXT NOT NULL,
    customer_id         TEXT,
    case_id             TEXT,
    sensitivity         TEXT NOT NULL,
    query_norm          TEXT NOT NULL,
    reason_norm         TEXT NOT NULL,
    expires_at          REAL NOT NULL,
    redemption_hash     TEXT
);

CREATE INDEX IF NOT EXISTS idx_approval_grants_expires ON approval_grants(expires_at);

CREATE TABLE IF NOT EXISTS pseudonym_mappings (
    session_id          TEXT NOT NULL,
    category            TEXT NOT NULL,
    canonical_key_hmac  TEXT NOT NULL,
    raw_value_enc       TEXT NOT NULL,
    pseudonym           TEXT NOT NULL,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (session_id, category, canonical_key_hmac)
);

CREATE TABLE IF NOT EXISTS users (
    user_id                 TEXT PRIMARY KEY,
    display_name            TEXT NOT NULL DEFAULT '',
    role                    TEXT NOT NULL DEFAULT 'member'
                            CHECK (role IN ('admin', 'member', 'viewer')),
    api_key_hash            TEXT NOT NULL UNIQUE,
    allowed_workspaces_json TEXT NOT NULL DEFAULT '["*"]',
    allowed_customers_json  TEXT NOT NULL DEFAULT '["*"]',
    active                  INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
    created_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS cc_state (
    namespace               TEXT PRIMARY KEY,
    payload_json            TEXT NOT NULL,
    updated_at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

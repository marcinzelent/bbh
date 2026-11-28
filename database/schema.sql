-- VaultGraph Local SQLite Schema (App Layer: Workspaces, Files, Audit Logs & Approvals)
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS workspaces (
    workspace_id        TEXT PRIMARY KEY,
    description         TEXT NOT NULL DEFAULT '',
    default_sensitivity TEXT NOT NULL DEFAULT 'INTERNAL'
                        CHECK (default_sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET')),
    mcp_enabled         INTEGER NOT NULL DEFAULT 1 CHECK (mcp_enabled IN (0, 1)),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS files (
    file_id             TEXT PRIMARY KEY,
    workspace_id        TEXT NOT NULL REFERENCES workspaces(workspace_id) ON DELETE CASCADE,
    filename            TEXT NOT NULL,
    storage_path        TEXT NOT NULL,
    sensitivity         TEXT NOT NULL DEFAULT 'INTERNAL'
                        CHECK (sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET')),
    mcp_enabled         INTEGER NOT NULL DEFAULT 1 CHECK (mcp_enabled IN (0, 1)),
    ingestion_status    TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (ingestion_status IN ('PENDING', 'INDEXED', 'FAILED')),
    chunks_count        INTEGER NOT NULL DEFAULT 0,
    entities_count      INTEGER NOT NULL DEFAULT 0,
    edges_count         INTEGER NOT NULL DEFAULT 0,
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_files_workspace ON files(workspace_id);

CREATE TABLE IF NOT EXISTS audit_events (
    request_id          TEXT PRIMARY KEY,
    timestamp           TEXT NOT NULL,
    agent_client        TEXT NOT NULL,
    query               TEXT NOT NULL,
    stated_reason       TEXT NOT NULL,
    workspace_id        TEXT,
    results_json        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_timestamp ON audit_events(timestamp DESC);

CREATE TABLE IF NOT EXISTS approval_requests (
    approval_id         TEXT PRIMARY KEY,
    request_id          TEXT NOT NULL,
    fact_id             TEXT NOT NULL,
    agent_client        TEXT NOT NULL,
    query               TEXT NOT NULL,
    stated_reason       TEXT NOT NULL,
    workspace_id        TEXT NOT NULL,
    file_id             TEXT NOT NULL,
    sensitivity         TEXT NOT NULL
                        CHECK (sensitivity IN ('PUBLIC', 'INTERNAL', 'CONFIDENTIAL', 'SECRET')),
    candidate_fact      TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'PENDING'
                        CHECK (status IN ('PENDING', 'APPROVED', 'DENIED', 'EXPIRED')),
    created_at          TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    expires_at          TEXT NOT NULL,
    resolved_at         TEXT
);

CREATE INDEX IF NOT EXISTS idx_approval_requests_status ON approval_requests(status, expires_at);

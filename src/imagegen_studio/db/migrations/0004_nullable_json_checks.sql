-- Keep foreign key references on the original names throughout each rebuild.
-- Copy rowids as well as columns to preserve existing ordering of records.
CREATE TABLE new_revisions (
    id TEXT PRIMARY KEY NOT NULL,
    branch_id TEXT NOT NULL REFERENCES branches(id),
    seq INTEGER NOT NULL CHECK (seq > 0),
    parent_id TEXT REFERENCES revisions(id) CHECK (parent_id <> id),
    author TEXT NOT NULL,
    intent TEXT NOT NULL,
    change_note TEXT NOT NULL,
    prompt TEXT NOT NULL,
    base_literal_json TEXT CHECK (base_literal_json IS NULL OR json_valid(base_literal_json)),
    binding_status TEXT NOT NULL DEFAULT 'needs_agent'
        CHECK (binding_status IN ('bound', 'needs_agent')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (branch_id, seq),
    UNIQUE (branch_id, id),
    CHECK (binding_status <> 'bound' OR base_literal_json IS NOT NULL)
);
INSERT INTO new_revisions (
    rowid, id, branch_id, seq, parent_id, author, intent, change_note, prompt,
    base_literal_json, binding_status, created_at
)
SELECT rowid, id, branch_id, seq, parent_id, author, intent, change_note, prompt,
       base_literal_json, binding_status, created_at
FROM revisions;
DROP TABLE revisions;
ALTER TABLE new_revisions RENAME TO revisions;

CREATE TABLE new_attempts (
    run_id TEXT NOT NULL REFERENCES runs(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    request_archive_json TEXT NOT NULL CHECK (json_valid(request_archive_json)),
    response_archive_json TEXT CHECK (response_archive_json IS NULL OR json_valid(response_archive_json)),
    status_code INTEGER CHECK (status_code BETWEEN 100 AND 599),
    elapsed_ms INTEGER CHECK (elapsed_ms >= 0),
    cpa_request_id TEXT,
    usage_json TEXT CHECK (usage_json IS NULL OR json_valid(usage_json)),
    classification TEXT,
    policy_snapshot_json TEXT NOT NULL CHECK (json_valid(policy_snapshot_json)),
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ended_at TEXT,
    PRIMARY KEY (run_id, ordinal)
);
INSERT INTO new_attempts (
    rowid, run_id, ordinal, request_archive_json, response_archive_json, status_code, elapsed_ms,
    cpa_request_id, usage_json, classification, policy_snapshot_json, started_at, ended_at
)
SELECT rowid, run_id, ordinal, request_archive_json, response_archive_json, status_code, elapsed_ms,
       cpa_request_id, usage_json, classification, policy_snapshot_json, started_at, ended_at
FROM attempts;
DROP TABLE attempts;
ALTER TABLE new_attempts RENAME TO attempts;

CREATE TABLE new_operations (
    id TEXT PRIMARY KEY NOT NULL,
    slot_id TEXT REFERENCES slots(id),
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(params_json)),
    tool_name TEXT,
    tool_version TEXT,
    model_name TEXT,
    model_hash TEXT,
    scale_factor REAL CHECK (scale_factor > 0),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'running', 'succeeded', 'failed', 'cancelled')),
    report_json TEXT CHECK (report_json IS NULL OR json_valid(report_json)),
    author TEXT NOT NULL,
    note TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    started_at TEXT,
    finished_at TEXT
);
INSERT INTO new_operations (
    rowid, id, slot_id, kind, params_json, tool_name, tool_version, model_name, model_hash,
    scale_factor, status, report_json, author, note, error, created_at, started_at, finished_at
)
SELECT rowid, id, slot_id, kind, params_json, tool_name, tool_version, model_name, model_hash,
       scale_factor, status, report_json, author, note, error, created_at, started_at, finished_at
FROM operations;
DROP TABLE operations;
ALTER TABLE new_operations RENAME TO operations;

CREATE TABLE new_import_batches (
    id TEXT PRIMARY KEY NOT NULL,
    source TEXT NOT NULL,
    manifest_sha TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    report_json TEXT CHECK (report_json IS NULL OR json_valid(report_json)),
    UNIQUE (source, manifest_sha)
);
INSERT INTO new_import_batches (rowid, id, source, manifest_sha, status, created_at, report_json)
SELECT rowid, id, source, manifest_sha, status, created_at, report_json
FROM import_batches;
DROP TABLE import_batches;
ALTER TABLE new_import_batches RENAME TO import_batches;

CREATE TABLE new_import_records (
    id INTEGER PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES import_batches(id),
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    asset_sha TEXT REFERENCES assets(sha256),
    image_id TEXT REFERENCES images(id),
    evidence_json TEXT CHECK (evidence_json IS NULL OR json_valid(evidence_json)),
    entity_kind TEXT,
    entity_id TEXT,
    UNIQUE (source, source_key)
);
INSERT INTO new_import_records (id, batch_id, source, source_key, asset_sha, image_id, evidence_json, entity_kind, entity_id)
SELECT id, batch_id, source, source_key, asset_sha, image_id, evidence_json, entity_kind, entity_id
FROM import_records;
DROP TABLE import_records;
ALTER TABLE new_import_records RENAME TO import_records;
CREATE INDEX import_records_batch ON import_records(batch_id);

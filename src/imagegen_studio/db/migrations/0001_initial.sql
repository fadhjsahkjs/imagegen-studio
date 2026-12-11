CREATE TABLE projects (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived_at TEXT
);

CREATE TABLE subjects (
    id TEXT PRIMARY KEY NOT NULL,
    project_id TEXT NOT NULL REFERENCES projects(id),
    name TEXT NOT NULL,
    approval_required INTEGER NOT NULL DEFAULT 0 CHECK (approval_required IN (0, 1)),
    batch_approval_threshold INTEGER CHECK (batch_approval_threshold > 0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived_at TEXT
);
CREATE INDEX subjects_project ON subjects(project_id);

CREATE TABLE directions (
    id TEXT PRIMARY KEY NOT NULL,
    subject_id TEXT NOT NULL REFERENCES subjects(id),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'rejected', 'final')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived_at TEXT
);
CREATE INDEX directions_subject ON directions(subject_id);

CREATE TABLE slots (
    id TEXT PRIMARY KEY NOT NULL,
    direction_id TEXT NOT NULL REFERENCES directions(id),
    name TEXT NOT NULL,
    approval_required INTEGER CHECK (approval_required IN (0, 1)),
    batch_approval_threshold INTEGER CHECK (batch_approval_threshold >= 0),
    final_image_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived_at TEXT,
    FOREIGN KEY (id, final_image_id) REFERENCES images(slot_id, id)
);
CREATE INDEX slots_direction ON slots(direction_id);

CREATE TABLE branches (
    id TEXT PRIMARY KEY NOT NULL,
    slot_id TEXT NOT NULL REFERENCES slots(id),
    name TEXT NOT NULL,
    head_revision_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    archived_at TEXT,
    FOREIGN KEY (id, head_revision_id) REFERENCES revisions(branch_id, id)
);
CREATE INDEX branches_slot ON branches(slot_id);

CREATE TABLE revisions (
    id TEXT PRIMARY KEY NOT NULL,
    branch_id TEXT NOT NULL REFERENCES branches(id),
    seq INTEGER NOT NULL CHECK (seq > 0),
    parent_id TEXT REFERENCES revisions(id) CHECK (parent_id <> id),
    author TEXT NOT NULL,
    intent TEXT NOT NULL,
    change_note TEXT NOT NULL,
    prompt TEXT NOT NULL,
    base_literal_json TEXT CHECK (json_valid(base_literal_json)),
    binding_status TEXT NOT NULL DEFAULT 'needs_agent'
        CHECK (binding_status IN ('bound', 'needs_agent')),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (branch_id, seq),
    UNIQUE (branch_id, id),
    CHECK (binding_status <> 'bound' OR base_literal_json IS NOT NULL)
);

CREATE TABLE assets (
    sha256 TEXT PRIMARY KEY NOT NULL CHECK (length(sha256) = 64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
    bytes INTEGER NOT NULL CHECK (bytes >= 0),
    mime TEXT NOT NULL,
    width INTEGER CHECK (width > 0),
    height INTEGER CHECK (height > 0),
    rel_path TEXT NOT NULL UNIQUE,
    ext TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE asset_tags (
    asset_sha TEXT NOT NULL REFERENCES assets(sha256),
    tag TEXT NOT NULL,
    PRIMARY KEY (asset_sha, tag)
);

CREATE TABLE revision_refs (
    revision_id TEXT NOT NULL REFERENCES revisions(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    asset_sha TEXT NOT NULL REFERENCES assets(sha256),
    role TEXT NOT NULL,
    instruction TEXT NOT NULL,
    PRIMARY KEY (revision_id, ordinal)
);
CREATE INDEX revision_refs_asset ON revision_refs(asset_sha);

CREATE TABLE requests (
    id TEXT PRIMARY KEY NOT NULL,
    type TEXT NOT NULL,
    slot_id TEXT NOT NULL REFERENCES slots(id),
    revision_id TEXT REFERENCES revisions(id),
    selected_image_ids_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(selected_image_ids_json)),
    question TEXT,
    blind INTEGER NOT NULL DEFAULT 0 CHECK (blind IN (0, 1)),
    assigned_to TEXT,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'cancelled')),
    result_ref TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    finished_at TEXT
);
CREATE INDEX requests_slot_status ON requests(slot_id, status);

CREATE TABLE runs (
    id TEXT PRIMARY KEY NOT NULL,
    revision_id TEXT NOT NULL REFERENCES revisions(id),
    request_id TEXT UNIQUE REFERENCES requests(id),
    literal_json TEXT NOT NULL CHECK (json_valid(literal_json)),
    literal_hash TEXT NOT NULL CHECK (length(literal_hash) = 64 AND literal_hash NOT GLOB '*[^0-9a-f]*'),
    endpoint TEXT NOT NULL CHECK (endpoint IN ('/v1/images/generations', '/v1/images/edits')),
    model_key TEXT NOT NULL,
    expected_count INTEGER CHECK (expected_count IS NULL OR expected_count > 0),
    status TEXT NOT NULL DEFAULT 'draft'
        CHECK (status IN ('draft', 'pending_approval', 'queued', 'sent', 'succeeded',
                          'failed', 'unknown', 'cancelled')),
    stop_reason TEXT,
    reject_reason TEXT,
    next_attempt_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    submitted_at TEXT,
    sent_at TEXT,
    finished_at TEXT
);
CREATE INDEX runs_queue ON runs(status, next_attempt_at, created_at);
CREATE INDEX runs_revision ON runs(revision_id, created_at);

CREATE TABLE attempts (
    run_id TEXT NOT NULL REFERENCES runs(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    request_archive_json TEXT NOT NULL CHECK (json_valid(request_archive_json)),
    response_archive_json TEXT CHECK (json_valid(response_archive_json)),
    status_code INTEGER CHECK (status_code BETWEEN 100 AND 599),
    elapsed_ms INTEGER CHECK (elapsed_ms >= 0),
    cpa_request_id TEXT,
    usage_json TEXT CHECK (json_valid(usage_json)),
    classification TEXT,
    policy_snapshot_json TEXT NOT NULL CHECK (json_valid(policy_snapshot_json)),
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    ended_at TEXT,
    PRIMARY KEY (run_id, ordinal)
);

CREATE TABLE operations (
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
    report_json TEXT CHECK (json_valid(report_json)),
    author TEXT NOT NULL,
    note TEXT,
    error TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE images (
    id TEXT PRIMARY KEY NOT NULL,
    slot_id TEXT NOT NULL REFERENCES slots(id),
    asset_sha TEXT NOT NULL REFERENCES assets(sha256),
    run_id TEXT REFERENCES runs(id),
    operation_id TEXT REFERENCES operations(id),
    ordinal INTEGER NOT NULL DEFAULT 0 CHECK (ordinal >= 0),
    origin TEXT NOT NULL,
    review_state TEXT NOT NULL DEFAULT 'unreviewed'
        CHECK (review_state IN ('unreviewed', 'shortlisted', 'rejected')),
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (slot_id, id),
    UNIQUE (asset_sha, id),
    CHECK (run_id IS NULL OR operation_id IS NULL)
);
CREATE UNIQUE INDEX images_run_ordinal ON images(run_id, ordinal) WHERE run_id IS NOT NULL;
CREATE INDEX images_slot ON images(slot_id, created_at);
CREATE INDEX images_operation ON images(operation_id);

CREATE TABLE operation_inputs (
    operation_id TEXT NOT NULL REFERENCES operations(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    asset_sha TEXT NOT NULL REFERENCES assets(sha256),
    image_id TEXT,
    role TEXT NOT NULL,
    PRIMARY KEY (operation_id, ordinal),
    FOREIGN KEY (asset_sha, image_id) REFERENCES images(asset_sha, id)
);
CREATE INDEX operation_inputs_asset ON operation_inputs(asset_sha);

CREATE TABLE slot_final_history (
    id INTEGER PRIMARY KEY,
    slot_id TEXT NOT NULL REFERENCES slots(id),
    previous_image_id TEXT,
    image_id TEXT,
    author TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    FOREIGN KEY (slot_id, previous_image_id) REFERENCES images(slot_id, id),
    FOREIGN KEY (slot_id, image_id) REFERENCES images(slot_id, id),
    CHECK (previous_image_id IS NOT image_id)
);
CREATE INDEX slot_final_history_slot ON slot_final_history(slot_id, id);

CREATE TABLE annotations (
    id TEXT PRIMARY KEY NOT NULL,
    image_id TEXT NOT NULL REFERENCES images(id),
    author TEXT NOT NULL,
    actor_kind TEXT NOT NULL CHECK (actor_kind IN ('user', 'agent')),
    kind TEXT NOT NULL CHECK (kind IN ('whole', 'rect', 'point')),
    w3c_json TEXT NOT NULL CHECK (json_valid(w3c_json)),
    reply_to TEXT REFERENCES annotations(id) CHECK (reply_to <> id),
    adopted_from TEXT UNIQUE REFERENCES annotations(id) CHECK (adopted_from <> id),
    disposition TEXT CHECK (disposition IN ('adopted', 'ignored')),
    resolved_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX annotations_image ON annotations(image_id, created_at);

CREATE TABLE review_sets (
    id TEXT PRIMARY KEY NOT NULL,
    slot_id TEXT REFERENCES slots(id),
    question TEXT,
    author TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE review_set_items (
    review_set_id TEXT NOT NULL REFERENCES review_sets(id),
    ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
    image_id TEXT REFERENCES images(id),
    html_asset_sha TEXT REFERENCES assets(sha256),
    PRIMARY KEY (review_set_id, ordinal),
    CHECK ((image_id IS NULL) <> (html_asset_sha IS NULL))
);

CREATE TABLE inbox_reads (
    item_kind TEXT NOT NULL,
    item_id TEXT NOT NULL,
    read_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    PRIMARY KEY (item_kind, item_id)
);

CREATE TABLE import_batches (
    id TEXT PRIMARY KEY NOT NULL,
    source TEXT NOT NULL,
    manifest_sha TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (source, manifest_sha)
);

CREATE TABLE import_records (
    id INTEGER PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES import_batches(id),
    source TEXT NOT NULL,
    source_key TEXT NOT NULL,
    asset_sha TEXT REFERENCES assets(sha256),
    image_id TEXT REFERENCES images(id),
    evidence_json TEXT CHECK (json_valid(evidence_json)),
    UNIQUE (source, source_key)
);
CREATE INDEX import_records_batch ON import_records(batch_id);

CREATE TABLE legacy_index (
    id INTEGER PRIMARY KEY,
    batch_id TEXT REFERENCES import_batches(id),
    source TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    sha256 TEXT,
    asset_sha TEXT REFERENCES assets(sha256),
    preview_sha TEXT REFERENCES assets(sha256),
    note TEXT,
    UNIQUE (source, rel_path)
);

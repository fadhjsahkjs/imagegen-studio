ALTER TABLE revisions ADD COLUMN agent_model TEXT;
ALTER TABLE runs ADD COLUMN submitted_by TEXT;
ALTER TABLE runs ADD COLUMN agent_model TEXT;
ALTER TABLE review_sets ADD COLUMN agent_model TEXT;
ALTER TABLE annotations ADD COLUMN agent_model TEXT;
ALTER TABLE annotations ADD COLUMN note_source TEXT;

CREATE TABLE handoff_notes (
    id TEXT PRIMARY KEY NOT NULL,
    slot_id TEXT NOT NULL REFERENCES slots(id),
    author TEXT NOT NULL,
    agent_model TEXT,
    summary TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX handoff_by_slot ON handoff_notes(slot_id, created_at);

-- A handoff may already be dispatched while its associated run is still waiting.
-- Project the actual delivery state, including older dispatch records and recoveries.
CREATE VIEW request_progress AS
SELECT q.id, q.type, q.slot_id, q.revision_id, q.selected_image_ids_json, q.question,
       q.blind, q.assigned_to, q.result_ref, q.created_at,
       CASE WHEN r.id IS NULL OR r.status = 'draft' THEN q.status
            WHEN r.status = 'succeeded' THEN 'done' ELSE r.status END AS status,
       CASE WHEN r.id IS NULL OR r.status = 'draft' THEN q.finished_at ELSE r.finished_at END AS finished_at,
       r.id AS run_id, r.status AS run_status, r.revision_id AS run_revision_id,
       r.submitted_by, r.agent_model
FROM requests q LEFT JOIN runs r ON r.request_id = q.id;

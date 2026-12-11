ALTER TABLE import_batches ADD COLUMN report_json TEXT CHECK (report_json IS NULL OR json_valid(report_json));

ALTER TABLE import_records ADD COLUMN entity_kind TEXT;
ALTER TABLE import_records ADD COLUMN entity_id TEXT;

ALTER TABLE images ADD COLUMN import_branch_id TEXT REFERENCES branches(id);
ALTER TABLE slot_final_history ADD COLUMN import_batch_id TEXT REFERENCES import_batches(id);
CREATE INDEX slot_final_history_import ON slot_final_history(import_batch_id);

ALTER TABLE assets ADD COLUMN face_roi_json TEXT
    CHECK (face_roi_json IS NULL OR json_valid(face_roi_json));

CREATE INDEX images_asset ON images(asset_sha);

-- Payments keep their own time and what their verdict was computed from.
ALTER TABLE aml_checks ADD COLUMN IF NOT EXISTS occurred_at TIMESTAMPTZ;
ALTER TABLE aml_checks ADD COLUMN IF NOT EXISTS evaluation JSONB;
ALTER TABLE aml_checks ADD COLUMN IF NOT EXISTS screening_details TEXT;
CREATE INDEX IF NOT EXISTS idx_aml_user_time
    ON aml_checks (user_id, (COALESCE(occurred_at, checked_at)));

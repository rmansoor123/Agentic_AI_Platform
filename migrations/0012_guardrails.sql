ALTER TABLE tools ADD COLUMN field_classes jsonb NOT NULL DEFAULT '{}';
-- A document that looks like an attack stays out of search until a person releases it (KNOW-F10).
ALTER TABLE documents ADD COLUMN quarantined boolean NOT NULL DEFAULT false, ADD COLUMN quarantine_findings jsonb,
  ADD COLUMN reviewed_by text;

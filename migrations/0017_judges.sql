ALTER TABLE eval_results ADD COLUMN scores jsonb NOT NULL DEFAULT '{}', ADD COLUMN dialogue jsonb NOT NULL DEFAULT '[]',
  ADD COLUMN state jsonb NOT NULL DEFAULT '{}';
CREATE INDEX eval_results_judged ON eval_results (org_id, created_at DESC) WHERE scores <> '{}';

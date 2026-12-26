-- When the user got the first answer. updated_at moves again when a long wait ends.
ALTER TABLE runs ADD COLUMN answered_at timestamptz;
UPDATE runs SET answered_at = updated_at WHERE status = 'done' AND wake IS NULL;
CREATE INDEX runs_created ON runs (org_id, created_at);
-- Evals spend and trip guardrails too. Neither may use up a live agent's budget or raise a live alarm.
ALTER TABLE cost_records ADD COLUMN dry_run boolean NOT NULL DEFAULT false;
UPDATE cost_records c SET dry_run = true FROM runs r WHERE (r.org_id, r.run_id) = (c.org_id, c.run_id) AND r.dry_run;
CREATE INDEX cost_records_agent ON cost_records (org_id, agent_id, created_at);
ALTER TABLE guardrail_events ADD COLUMN dry_run boolean NOT NULL DEFAULT false;
CREATE INDEX guardrail_events_created ON guardrail_events (org_id, created_at);
CREATE INDEX tool_call_records_created ON tool_call_records (org_id, created_at);
-- The feedback itself is sealed with the merchant's key. A thumb says nothing about anyone and has to be counted.
ALTER TABLE feedback_events ADD COLUMN thumb text CHECK (thumb IN ('up','down'));
CREATE TABLE incidents (
  org_id text NOT NULL, incident_id text NOT NULL, fingerprint text NOT NULL, alert text NOT NULL,
  severity text NOT NULL CHECK (severity IN ('warning','critical')), agent text, summary text NOT NULL,
  started_at timestamptz NOT NULL, ended_at timestamptz, action_taken text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, incident_id), UNIQUE (org_id, fingerprint, started_at)
);
SELECT enable_tenant_rls('incidents');
-- Metrics cover every organization. This reveals their IDs only; everything else is read inside each one.
CREATE FUNCTION all_orgs() RETURNS TABLE (org_id text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
  $$ SELECT org_id FROM organizations ORDER BY org_id $$;
REVOKE ALL ON FUNCTION all_orgs() FROM PUBLIC;

-- A new version is a candidate. It serves nobody until it has passed its evals or someone recorded why it may skip them.
ALTER TABLE agent_versions ADD COLUMN stage text NOT NULL DEFAULT 'candidate' CHECK (stage IN ('candidate','live')),
  ADD COLUMN canary_percent int NOT NULL DEFAULT 0 CHECK (canary_percent BETWEEN 0 AND 99), ADD COLUMN live_at timestamptz;
UPDATE agent_versions SET stage='live', live_at=created_at;
CREATE UNIQUE INDEX one_canary_per_agent ON agent_versions (org_id, agent_id) WHERE canary_percent > 0;
CREATE TABLE scorecards (
  org_id text NOT NULL, scorecard_id text NOT NULL, version_id text NOT NULL, baseline_version_id text,
  decision text NOT NULL CHECK (decision IN ('pass','fail')), report jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, scorecard_id), FOREIGN KEY (org_id, version_id) REFERENCES agent_versions (org_id, version_id)
);
CREATE INDEX scorecards_by_version ON scorecards (org_id, version_id, created_at DESC);
SELECT enable_tenant_rls('scorecards');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON scorecards FOR EACH ROW EXECUTE FUNCTION audit_append('scorecard_id');
ALTER TABLE runs ADD COLUMN dry_run boolean NOT NULL DEFAULT false;

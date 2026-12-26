-- One row for each time a definition was applied, or a difference was put right (DEV-F03, DEV-F04).
CREATE TABLE provisioning_runs (
  org_id text NOT NULL, run_id text NOT NULL, agent text NOT NULL, version_id text, semver text,
  reason text NOT NULL CHECK (reason IN ('apply','drift')),
  status text NOT NULL CHECK (status IN ('running','waiting_for_review','waiting_for_evals','done','failed')),
  steps jsonb NOT NULL DEFAULT '[]', error text, started_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id), FOREIGN KEY (org_id, version_id) REFERENCES agent_versions (org_id, version_id)
);
CREATE INDEX provisioning_by_agent ON provisioning_runs (org_id, agent, created_at DESC);
SELECT enable_tenant_rls('provisioning_runs');

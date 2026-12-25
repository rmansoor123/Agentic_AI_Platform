CREATE TABLE model_catalog (
  org_id text NOT NULL REFERENCES organizations, model_id text NOT NULL, provider text NOT NULL,
  tier text NOT NULL, capabilities text[] NOT NULL, residency text[] NOT NULL, allowed_uses text[] NOT NULL,
  priority int NOT NULL DEFAULT 100, status text NOT NULL DEFAULT 'active',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, model_id)
);
CREATE TABLE cost_records (
  org_id text NOT NULL, record_id text NOT NULL, agent_id text NOT NULL, version_id text NOT NULL,
  team text NOT NULL, run_id text, trace_id text, model text NOT NULL, tokens_in int NOT NULL,
  tokens_out int NOT NULL, cost_usd numeric NOT NULL, latency_ms int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, record_id)
);
CREATE INDEX cost_records_run ON cost_records (org_id, run_id);
CREATE INDEX cost_records_version ON cost_records (org_id, version_id, created_at);
CREATE TABLE prompts (
  org_id text NOT NULL REFERENCES organizations, name text NOT NULL, version text NOT NULL,
  template text NOT NULL, status text NOT NULL DEFAULT 'approved',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, name, version)
);
CREATE TABLE context_snapshots (
  org_id text NOT NULL, snapshot_id text NOT NULL, trace_id text NOT NULL, run_id text, step text NOT NULL,
  version_id text NOT NULL, subtenant_id text, messages jsonb NOT NULL, sections jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, snapshot_id)
);
CREATE INDEX context_snapshots_trace ON context_snapshots (org_id, trace_id, step);
SELECT enable_tenant_rls('model_catalog');
SELECT enable_tenant_rls('cost_records');
SELECT enable_tenant_rls('prompts');
SELECT enable_tenant_rls('context_snapshots');

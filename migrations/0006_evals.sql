CREATE TABLE eval_runs (
  org_id text NOT NULL, run_id text NOT NULL, agent_name text NOT NULL, version_id text NOT NULL,
  dataset text NOT NULL, status text NOT NULL DEFAULT 'running', metrics jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id)
);
CREATE TABLE eval_results (
  org_id text NOT NULL, run_id text NOT NULL, case_id text NOT NULL, passed boolean NOT NULL,
  failures text[] NOT NULL, trace_ids text[] NOT NULL, answer text NOT NULL, tags text[] NOT NULL,
  tool_calls int NOT NULL, invalid_calls int NOT NULL, latency_s numeric NOT NULL, cost_usd numeric NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id, case_id), FOREIGN KEY (org_id, run_id) REFERENCES eval_runs (org_id, run_id)
);
SELECT enable_tenant_rls('eval_runs');
SELECT enable_tenant_rls('eval_results');

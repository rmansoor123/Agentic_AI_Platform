-- A dataset version never changes: eval-service may add rows here and nothing else (EVAL-F02).
CREATE TABLE eval_datasets (
  org_id text NOT NULL REFERENCES organizations, name text NOT NULL, version int NOT NULL CHECK (version > 0),
  kind text NOT NULL CHECK (kind IN ('golden','adversarial','regression','synthetic','redteam','retrieval')),
  sha256 text NOT NULL, cases jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, name, version)
);
CREATE TABLE eval_gates (
  org_id text NOT NULL, gate_id text NOT NULL, version_id text NOT NULL, baseline_version_id text,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','done','failed')), result jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, gate_id)
);
SELECT enable_tenant_rls('eval_datasets');
SELECT enable_tenant_rls('eval_gates');
ALTER TABLE eval_runs ADD COLUMN whole boolean NOT NULL DEFAULT false;  -- every case was played, so it can serve as a baseline
ALTER TABLE eval_results ADD COLUMN forbidden text[] NOT NULL DEFAULT '{}', ADD COLUMN corrected text[] NOT NULL DEFAULT '{}',
  ADD COLUMN outcome text NOT NULL DEFAULT '', ADD COLUMN expected_outcome text,
  ADD COLUMN trajectory jsonb NOT NULL DEFAULT '[]';
CREATE INDEX eval_runs_baseline ON eval_runs (org_id, version_id, dataset, created_at DESC) WHERE whole AND status = 'done';

CREATE TABLE retrieval_runs (
  org_id text NOT NULL REFERENCES organizations, run_id text NOT NULL, dataset text NOT NULL,
  index_versions jsonb NOT NULL, rewrite boolean NOT NULL, metrics jsonb NOT NULL, misses jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id)
);
SELECT enable_tenant_rls('retrieval_runs');
-- A model is used only after its benchmark passed. Models already here were in use before this rule (GW-F10).
ALTER TABLE model_catalog ADD COLUMN provider_version text, ADD COLUMN benchmark jsonb,
  ADD CONSTRAINT known_status CHECK (status IN ('candidate','active','rejected','retired'));

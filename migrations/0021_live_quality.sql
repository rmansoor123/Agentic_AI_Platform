-- Experiments on live traffic (EVAL-F09), daily scores of real conversations (EVAL-F08), and cases proposed from what
-- users corrected (EVAL-F11).
CREATE TABLE experiments (
  org_id text NOT NULL, experiment_id text NOT NULL, mode text NOT NULL CHECK (mode IN ('shadow','canary','ab')),
  agent text NOT NULL, version_id text NOT NULL, baseline_version_id text NOT NULL, percent int NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','promoted','rolled_back','stopped','done')),
  reason text, result jsonb NOT NULL DEFAULT '{}', created_by text NOT NULL, ended_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, experiment_id)
);
CREATE UNIQUE INDEX one_live_experiment ON experiments (org_id, agent) WHERE status='running' AND mode <> 'shadow';
CREATE TABLE online_scores (
  org_id text NOT NULL, trace_id text NOT NULL, agent text NOT NULL, version_id text NOT NULL, day date NOT NULL,
  scores jsonb NOT NULL, points numeric NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, trace_id)
);
CREATE INDEX online_scores_day ON online_scores (org_id, agent, day);
-- Holds trace IDs and numbers, not what people wrote. The text stays sealed where it was.
CREATE TABLE regression_candidates (
  org_id text NOT NULL, candidate_id text NOT NULL, agent text NOT NULL, trace_ids text[] NOT NULL, sources text[] NOT NULL,
  centroid real[] NOT NULL, status text NOT NULL DEFAULT 'proposed' CHECK (status IN ('proposed','accepted','rejected')),
  decided_by text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, candidate_id)
);
SELECT enable_tenant_rls('experiments');
SELECT enable_tenant_rls('online_scores');
SELECT enable_tenant_rls('regression_candidates');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON experiments FOR EACH ROW EXECUTE FUNCTION audit_append('experiment_id');

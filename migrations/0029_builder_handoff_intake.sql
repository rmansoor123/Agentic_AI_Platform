-- Ideas for new agents before anybody builds them (DEV-F08).
CREATE TABLE agent_intakes (
  org_id text NOT NULL REFERENCES organizations, intake_id text NOT NULL, title text NOT NULL, problem text NOT NULL, answers jsonb NOT NULL,
  score numeric NOT NULL, tier text NOT NULL, similar_to jsonb NOT NULL DEFAULT '[]', vector vector(384) NOT NULL,
  status text NOT NULL DEFAULT 'new' CHECK (status IN ('new','accepted','declined')), note text, submitted_by text NOT NULL, decided_by text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (org_id, intake_id)
);
SELECT enable_tenant_rls('agent_intakes');
-- A conversation that a person took over (CHAN-F07). While it is open, the user's messages go to the person, not to the agent.
CREATE TABLE handoffs (
  org_id text NOT NULL, session_id text NOT NULL, status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  taken_by text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, session_id), FOREIGN KEY (org_id, session_id) REFERENCES sessions (org_id, session_id)
);
SELECT enable_tenant_rls('handoffs');
-- A run that works on a task from another agent keeps its narrower rights after a restart (ORCH-F10).
ALTER TABLE runs ADD COLUMN tool_limits text[];
-- What people decided, frozen for evals (TRUST-F12).
ALTER TABLE eval_datasets DROP CONSTRAINT eval_datasets_kind_check;
ALTER TABLE eval_datasets ADD CONSTRAINT eval_datasets_kind_check
  CHECK (kind IN ('golden','adversarial','regression','synthetic','redteam','retrieval','decisions'));

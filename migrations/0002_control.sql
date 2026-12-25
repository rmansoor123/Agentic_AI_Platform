CREATE TABLE agents (
  org_id text NOT NULL REFERENCES organizations, agent_id text NOT NULL, name text NOT NULL,
  owner_team text NOT NULL CHECK (owner_team <> ''), accountable_user text NOT NULL CHECK (accountable_user <> ''),
  cost_center text NOT NULL CHECK (cost_center <> ''), risk_tier text NOT NULL,
  status text NOT NULL DEFAULT 'draft',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, agent_id), UNIQUE (org_id, name)
);
CREATE TABLE agent_versions (
  org_id text NOT NULL, version_id text NOT NULL, agent_id text NOT NULL,
  semver text NOT NULL, definition jsonb NOT NULL, status text NOT NULL DEFAULT 'draft',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, version_id), UNIQUE (org_id, agent_id, semver),
  FOREIGN KEY (org_id, agent_id) REFERENCES agents (org_id, agent_id)
);
CREATE TABLE tools (
  org_id text NOT NULL REFERENCES organizations, name text NOT NULL, server_url text NOT NULL,
  description text NOT NULL, input_schema jsonb NOT NULL, output_fields text[] NOT NULL,
  risk_tier text NOT NULL CHECK (risk_tier IN ('T0','T1','T2','T3','T4')),
  owner_team text NOT NULL CHECK (owner_team <> ''), cost_center text NOT NULL CHECK (cost_center <> ''),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, name)
);
CREATE TABLE tool_grants (
  org_id text NOT NULL, version_id text NOT NULL, tool_name text NOT NULL,
  constraints jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, version_id, tool_name),
  FOREIGN KEY (org_id, version_id) REFERENCES agent_versions (org_id, version_id),
  FOREIGN KEY (org_id, tool_name) REFERENCES tools (org_id, name)
);
CREATE TABLE policy_decisions (
  org_id text NOT NULL, decision_id text NOT NULL, trace_id text, subject jsonb NOT NULL,
  action jsonb NOT NULL, outcome text NOT NULL, reasons text[] NOT NULL, policy_version text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, decision_id)
);
CREATE TABLE approval_requests (
  org_id text NOT NULL, request_id text NOT NULL, subtenant_id text, trace_id text,
  type text NOT NULL CHECK (type IN ('confirm','approve')), user_id text NOT NULL, version_id text NOT NULL,
  tool text NOT NULL, action_hash text NOT NULL, summary text NOT NULL, deadline timestamptz NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')), decided_by text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, request_id)
);
CREATE TABLE tool_call_records (
  org_id text NOT NULL, call_id text NOT NULL, subtenant_id text, trace_id text, idempotency_key text,
  version_id text NOT NULL, on_behalf_of text NOT NULL, tool text NOT NULL, redacted_inputs jsonb NOT NULL,
  policy_decision text, result_status text NOT NULL, latency_ms int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, call_id)
);
SELECT enable_tenant_rls('agents');
SELECT enable_tenant_rls('agent_versions');
SELECT enable_tenant_rls('tools');
SELECT enable_tenant_rls('tool_grants');
SELECT enable_tenant_rls('policy_decisions');
SELECT enable_tenant_rls('approval_requests');
SELECT enable_tenant_rls('tool_call_records');

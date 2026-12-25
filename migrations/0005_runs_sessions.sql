CREATE TABLE sessions (
  org_id text NOT NULL, session_id text NOT NULL, subtenant_id text, user_id text NOT NULL,
  channel text NOT NULL, agent_name text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, session_id)
);
CREATE TABLE messages (
  org_id text NOT NULL, message_id text NOT NULL, session_id text NOT NULL, trace_id text NOT NULL,
  role text NOT NULL, content text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, message_id), FOREIGN KEY (org_id, session_id) REFERENCES sessions (org_id, session_id)
);
CREATE TABLE runs (
  org_id text NOT NULL, run_id text NOT NULL, session_id text NOT NULL, subtenant_id text, user_id text NOT NULL,
  version_id text NOT NULL, trace_id text NOT NULL, envelope jsonb NOT NULL,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running','waiting','done','failed')),
  waiting_for text, outcome text, answer text, error text, attempts jsonb NOT NULL DEFAULT '[]',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id)
);
CREATE INDEX runs_waiting ON runs (org_id, waiting_for);
CREATE TABLE feedback_events (
  org_id text NOT NULL, event_id text NOT NULL, trace_id text NOT NULL, user_id text NOT NULL,
  type text NOT NULL, value text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, event_id)
);
SELECT enable_tenant_rls('sessions');
SELECT enable_tenant_rls('messages');
SELECT enable_tenant_rls('runs');
SELECT enable_tenant_rls('feedback_events');

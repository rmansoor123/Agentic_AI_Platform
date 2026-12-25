CREATE TABLE memories (
  org_id text NOT NULL REFERENCES organizations, memory_id text NOT NULL, subtenant_id text,
  scope text NOT NULL CHECK (scope IN ('session','user','subtenant','agent','org')), scope_id text NOT NULL,
  type text NOT NULL CHECK (type IN ('working','episodic','semantic','procedural')),
  content text NOT NULL, embedding vector(1536) NOT NULL, topics text[] NOT NULL DEFAULT '{}',
  importance real NOT NULL DEFAULT 0.5 CHECK (importance BETWEEN 0 AND 1),
  confidence real NOT NULL DEFAULT 1 CHECK (confidence BETWEEN 0 AND 1),
  sensitivity text NOT NULL DEFAULT 'internal', source_trace text, source_user text, source_version text,
  expires_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, memory_id),
  -- Anything about a merchant names that merchant; shared scopes must not.
  CHECK ((scope IN ('agent','org')) = (subtenant_id IS NULL))
);
CREATE INDEX memories_scope ON memories (org_id, subtenant_id, scope, scope_id);
CREATE TABLE memory_history (
  org_id text NOT NULL, history_id text NOT NULL, memory_id text NOT NULL, old_content text NOT NULL,
  source_trace text, changed_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, history_id),
  FOREIGN KEY (org_id, memory_id) REFERENCES memories (org_id, memory_id) ON DELETE CASCADE
);
-- One row per finished run: makes ingestion idempotent and shows what was kept and why the rest was not.
CREATE TABLE memory_jobs (
  org_id text NOT NULL, run_id text NOT NULL, status text NOT NULL DEFAULT 'running', decisions jsonb NOT NULL DEFAULT '[]',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, run_id)
);
CREATE TABLE session_summaries (
  org_id text NOT NULL, session_id text NOT NULL, upto int NOT NULL, summary text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, session_id), FOREIGN KEY (org_id, session_id) REFERENCES sessions (org_id, session_id)
);
ALTER TABLE cost_records ADD COLUMN cached_tokens int NOT NULL DEFAULT 0;
SELECT enable_tenant_rls('memories');
SELECT enable_tenant_rls('memory_history');
SELECT enable_tenant_rls('memory_jobs');
SELECT enable_tenant_rls('session_summaries');

CREATE TABLE guardrail_events (
  org_id text NOT NULL, event_id text NOT NULL, trace_id text, version_id text NOT NULL,
  checkpoint text NOT NULL, action text NOT NULL, findings jsonb NOT NULL, latency_ms int NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, event_id)
);
SELECT enable_tenant_rls('guardrail_events');

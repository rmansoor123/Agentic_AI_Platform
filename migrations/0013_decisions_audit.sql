-- Reviewer approvals share the table with user confirmations (TRUST-F11).
ALTER TABLE approval_requests ADD COLUMN queue text, ADD COLUMN subject_key text, ADD COLUMN evidence jsonb NOT NULL DEFAULT '{}',
  ADD COLUMN note text, ADD COLUMN step_up boolean NOT NULL DEFAULT false;
CREATE UNIQUE INDEX one_review_per_subject ON approval_requests (org_id, queue, subject_key) WHERE type='approve' AND subject_key IS NOT NULL;
ALTER TABLE policy_decisions ADD COLUMN context jsonb NOT NULL DEFAULT '{}';  -- lets a new policy be tried on old decisions

-- Demo resets start a new count here instead of rewriting history.
CREATE TABLE limit_resets (
  org_id text NOT NULL, subtenant_id text NOT NULL, tool text NOT NULL, reset_at timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, subtenant_id, tool)
);
-- Anything worth auditing that has no table of its own, such as a request to be forgotten.
CREATE TABLE audit_events (
  org_id text NOT NULL, event_id text NOT NULL, kind text NOT NULL, actor text NOT NULL, trace_id text, detail jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, event_id)
);
-- Hash chain, one per organization (TRUST-F25). Triggers write it in the same transaction as the record, so no service
-- can forget to, and the app role can read it but never write it.
CREATE TABLE audit_log (
  org_id text NOT NULL, seq bigint NOT NULL, kind text NOT NULL, record_id text NOT NULL, trace_id text,
  payload jsonb NOT NULL, prev_hash text NOT NULL, hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, seq)
);
CREATE INDEX audit_by_trace ON audit_log (org_id, trace_id);
CREATE INDEX audit_by_record ON audit_log (org_id, kind, record_id, seq DESC);
CREATE FUNCTION audit_append() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public SET timezone = 'UTC' AS $$
DECLARE
  body jsonb := to_jsonb(NEW) - 'updated_at';
  id text := body ->> TG_ARGV[0];
  n bigint; prev text;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtextextended('audit:' || NEW.org_id, 0));  -- one writer per chain
  SELECT seq, hash INTO n, prev FROM audit_log WHERE org_id = NEW.org_id ORDER BY seq DESC LIMIT 1;
  n := coalesce(n, 0) + 1; prev := coalesce(prev, 'start');
  INSERT INTO audit_log (org_id, seq, kind, record_id, trace_id, payload, prev_hash, hash) VALUES (
    NEW.org_id, n, TG_TABLE_NAME, id, body ->> 'trace_id', body, prev,
    encode(sha256(convert_to(concat_ws('|', prev, n, TG_TABLE_NAME, id, body::text), 'UTF8')), 'hex'));
  RETURN NULL;
END $$;
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON policy_decisions FOR EACH ROW EXECUTE FUNCTION audit_append('decision_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON tool_call_records FOR EACH ROW EXECUTE FUNCTION audit_append('call_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON approval_requests FOR EACH ROW EXECUTE FUNCTION audit_append('request_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON guardrail_events FOR EACH ROW EXECUTE FUNCTION audit_append('event_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON kill_switches FOR EACH ROW EXECUTE FUNCTION audit_append('switch_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON agent_identities FOR EACH ROW EXECUTE FUNCTION audit_append('version_id');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON audit_events FOR EACH ROW EXECUTE FUNCTION audit_append('event_id');
SELECT enable_tenant_rls('limit_resets');
SELECT enable_tenant_rls('audit_events');
SELECT enable_tenant_rls('audit_log');
REVOKE INSERT, UPDATE, DELETE ON audit_log, limit_resets FROM platform_app;
REVOKE UPDATE, DELETE ON policy_decisions, tool_call_records, guardrail_events, audit_events FROM platform_app;

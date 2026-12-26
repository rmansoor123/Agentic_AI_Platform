-- Reviews by risk tier and the agent's status (DEV-F11, REG-F03, TRUST-F27).
ALTER TABLE agents ADD CONSTRAINT known_status CHECK (status IN ('draft','pilot','production','retired'));
ALTER TABLE agent_versions ADD COLUMN created_by text, ADD COLUMN submitted_at timestamptz;
ALTER TABLE tool_grants ADD COLUMN revoked_at timestamptz;
CREATE TABLE agent_reviews (
  org_id text NOT NULL, review_id text NOT NULL, version_id text NOT NULL,
  reviewer_role text NOT NULL, reviewer text NOT NULL,
  decision text NOT NULL CHECK (decision IN ('approved','approved_with_conditions','rejected')),
  conditions text, reason text,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, review_id), FOREIGN KEY (org_id, version_id) REFERENCES agent_versions (org_id, version_id),
  CHECK (decision <> 'approved_with_conditions' OR conditions <> ''), CHECK (decision <> 'rejected' OR reason <> '')
);
CREATE INDEX reviews_by_version ON agent_reviews (org_id, version_id, created_at);
SELECT enable_tenant_rls('agent_reviews');
CREATE TRIGGER audit AFTER INSERT OR UPDATE ON agent_reviews FOR EACH ROW EXECUTE FUNCTION audit_append('review_id');
REVOKE UPDATE, DELETE ON agent_reviews FROM platform_app;
-- Versions already in service were never reviewed. Say exactly that, so going back to one of them stays possible.
INSERT INTO agent_reviews (org_id, review_id, version_id, reviewer_role, reviewer, decision, conditions)
  SELECT org_id, 'rev_before_' || version_id, version_id, 'existing', 'migration-0024', 'approved_with_conditions',
         'In service before reviews existed; nobody reviewed it.' FROM agent_versions WHERE live_at IS NOT NULL;
UPDATE agents a SET status='pilot' WHERE EXISTS (
  SELECT 1 FROM agent_versions v WHERE (v.org_id, v.agent_id) = (a.org_id, a.agent_id) AND v.stage='live');

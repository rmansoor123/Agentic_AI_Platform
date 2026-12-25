-- Each agent version has its own identity. Revoking it blocks every call the version makes (TRUST-F01).
CREATE TABLE agent_identities (
  org_id text NOT NULL, version_id text NOT NULL, status text NOT NULL DEFAULT 'active' CHECK (status IN ('active','revoked')),
  revoked_by text, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, version_id), FOREIGN KEY (org_id, version_id) REFERENCES agent_versions (org_id, version_id)
);
INSERT INTO agent_identities (org_id, version_id) SELECT org_id, version_id FROM agent_versions WHERE status='active';
CREATE TABLE kill_switches (
  org_id text NOT NULL, switch_id text NOT NULL, level text NOT NULL CHECK (level IN ('tool','version','agent','model','tenant')),
  target text NOT NULL, reason text NOT NULL, created_by text NOT NULL, reversed_by text, reversed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, switch_id)
);
CREATE UNIQUE INDEX one_active_switch ON kill_switches (org_id, level, target) WHERE reversed_at IS NULL;
SELECT enable_tenant_rls('agent_identities');
SELECT enable_tenant_rls('kill_switches');

-- Two versions of a tool can be in use at once (TOOL-F12). tools holds the newest; each grant names the version it uses.
CREATE TABLE tool_versions (
  org_id text NOT NULL, name text NOT NULL, version text NOT NULL CHECK (version ~ '^\d+\.\d+\.\d+$'),
  server_url text NOT NULL, description text NOT NULL, input_schema jsonb NOT NULL, output_fields text[] NOT NULL,
  field_classes jsonb NOT NULL, risk_tier text NOT NULL CHECK (risk_tier IN ('T0','T1','T2','T3','T4')),
  deprecated_at timestamptz, notice text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, name, version), FOREIGN KEY (org_id, name) REFERENCES tools (org_id, name)
);
SELECT enable_tenant_rls('tool_versions');
ALTER TABLE tools ADD COLUMN version text NOT NULL DEFAULT '1.0.0';
INSERT INTO tool_versions (org_id, name, version, server_url, description, input_schema, output_fields, field_classes, risk_tier)
  SELECT org_id, name, version, server_url, description, input_schema, output_fields, field_classes, risk_tier FROM tools;
ALTER TABLE tool_grants ADD COLUMN tool_version text NOT NULL DEFAULT '1.0.0';
ALTER TABLE tool_grants ADD FOREIGN KEY (org_id, tool_name, tool_version) REFERENCES tool_versions (org_id, name, version);

-- Servers a security reviewer has looked at (TRUST-F32). fingerprints: tool@version to a hash of what the reviewer read.
CREATE TABLE tool_servers (
  org_id text NOT NULL REFERENCES organizations, server_url text NOT NULL, image text NOT NULL,
  fingerprints jsonb NOT NULL, vetted_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, server_url)
);
SELECT enable_tenant_rls('tool_servers');

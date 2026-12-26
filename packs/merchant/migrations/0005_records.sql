-- Sales, CRM, disputes and onboarding of the mock core system. One table, because the platform never reads it: each tool
-- returns a fixed set of fields, and the manifest gives every field a class.
CREATE TABLE mock_records (
  org_id text NOT NULL, subtenant_id text NOT NULL DEFAULT '', kind text NOT NULL, record_id text NOT NULL, data jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, subtenant_id, kind, record_id)
);
SELECT enable_tenant_rls('mock_records');
CREATE TABLE sandbox.mock_records (LIKE mock_records INCLUDING ALL);
SELECT enable_tenant_rls('sandbox.mock_records');

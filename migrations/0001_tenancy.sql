CREATE TABLE organizations (
  org_id text PRIMARY KEY, name text NOT NULL, region text NOT NULL,
  settings jsonb NOT NULL DEFAULT '{}', plan text NOT NULL DEFAULT 'demo',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE subtenants (
  org_id text NOT NULL REFERENCES organizations, subtenant_id text NOT NULL,
  type text NOT NULL, external_ref text, region text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, subtenant_id)
);
CREATE TABLE users (
  org_id text NOT NULL REFERENCES organizations, user_id text NOT NULL, email text NOT NULL,
  roles text[] NOT NULL DEFAULT '{}', subtenant_ids text[] NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id)
);
SELECT enable_tenant_rls('organizations');
SELECT enable_tenant_rls('subtenants');
SELECT enable_tenant_rls('users');

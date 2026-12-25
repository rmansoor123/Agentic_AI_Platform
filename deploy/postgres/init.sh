#!/bin/sh
# First start only: the app role is not the owner, so row-level security always applies to it.
set -eu
psql -v ON_ERROR_STOP=1 -v app_pw="$APP_DB_PASSWORD" -v lf_pw="$LANGFUSE_DB_PASSWORD" -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
CREATE ROLE platform_app LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app_pw';
CREATE ROLE langfuse LOGIN PASSWORD :'lf_pw';
CREATE DATABASE langfuse OWNER langfuse;
GRANT USAGE ON SCHEMA public TO platform_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO platform_app;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE FUNCTION enable_tenant_rls(t regclass) RETURNS void LANGUAGE plpgsql AS $$
BEGIN
  EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', t);
  EXECUTE format('CREATE POLICY tenant ON %s TO platform_app
    USING (org_id = current_setting(''app.org_id''))
    WITH CHECK (org_id = current_setting(''app.org_id''))', t);
END $$;
SQL

ALTER TABLE runs ADD COLUMN lease_until timestamptz, ADD COLUMN recoveries int NOT NULL DEFAULT 0;
CREATE INDEX runs_lease ON runs (lease_until) WHERE status = 'running';
-- Crosses tenants on purpose, so it reveals IDs only. Everything else about a run is read inside its own tenant.
CREATE FUNCTION stale_runs() RETURNS TABLE (org_id text, run_id text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
  $$ SELECT org_id, run_id FROM runs WHERE status = 'running' AND lease_until < now() ORDER BY lease_until LIMIT 20 $$;
REVOKE ALL ON FUNCTION stale_runs() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION stale_runs() TO platform_app;

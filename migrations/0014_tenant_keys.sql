-- One data key per merchant, plus one per organization ('') for shared data. The key itself is encrypted (TRUST-F23).
CREATE TABLE tenant_keys (
  org_id text NOT NULL REFERENCES organizations, key_id text NOT NULL, subtenant_id text NOT NULL,
  wrapped text, destroyed_at timestamptz, destroyed_by text,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, key_id), UNIQUE (org_id, subtenant_id),
  CHECK ((wrapped IS NULL) = (destroyed_at IS NOT NULL))
);
-- Anything said before this moment must not be learned again, even by a job that is still running (MEM-F09).
CREATE TABLE forget_requests (
  org_id text NOT NULL, user_id text NOT NULL, forgotten_at timestamptz NOT NULL DEFAULT now(),
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, user_id)
);
SELECT enable_tenant_rls('tenant_keys');
SELECT enable_tenant_rls('forget_requests');

-- Crosses tenants on purpose; it returns only a count. Embeddings and paused-run state are not sealed with the
-- merchant's key, so for a destroyed key they are deleted.
CREATE FUNCTION purge_expired() RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n bigint; gone bigint; t text;
BEGIN
  DELETE FROM memories WHERE expires_at <= now();
  GET DIAGNOSTICS n = ROW_COUNT;
  DELETE FROM memories m USING tenant_keys k
    WHERE k.destroyed_at IS NOT NULL AND k.org_id = m.org_id AND k.subtenant_id = coalesce(m.subtenant_id, '');
  GET DIAGNOSTICS gone = ROW_COUNT;
  n := n + gone;
  IF EXISTS (SELECT 1 FROM tenant_keys WHERE destroyed_at IS NOT NULL) THEN
    FOREACH t IN ARRAY ARRAY['checkpoint_writes', 'checkpoint_blobs', 'checkpoints'] LOOP
      EXECUTE format('DELETE FROM checkpoints.%I WHERE thread_id IN (SELECT r.org_id || '':'' || r.run_id FROM runs r
        JOIN tenant_keys k ON k.org_id = r.org_id AND k.subtenant_id = coalesce(r.subtenant_id, '''')
        WHERE k.destroyed_at IS NOT NULL)', t);
    END LOOP;
  END IF;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION purge_expired() FROM PUBLIC;

-- platform_app is now only a group: it carries the row-level security policies and no table rights. Each service has
-- its own login with the rights listed in db-access.yaml, which scripts/migrate.py applies on every start (XC-SEC-03).
ALTER ROLE platform_app NOLOGIN;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM platform_app;
REVOKE ALL ON FUNCTION stale_runs() FROM platform_app;

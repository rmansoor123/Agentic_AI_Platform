-- How much work the runtimes have, over all organizations: one number and nothing else (INFRA-F05).
CREATE FUNCTION runs_in_progress() RETURNS bigint
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
  $$ SELECT count(*) FROM runs WHERE status = 'running' $$;
REVOKE ALL ON FUNCTION runs_in_progress() FROM PUBLIC;

-- Agents that start on a schedule (ORCH-F09). Spans tenants, so it returns names only; the run itself is started inside one.
CREATE FUNCTION scheduled_agents() RETURNS TABLE (org_id text, agent text, cron text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
  SELECT a.org_id, a.name, s.cron FROM agents a JOIN agent_versions v USING (org_id, agent_id),
    LATERAL jsonb_array_elements_text(coalesce(v.definition->'triggers'->'schedules', '[]')) AS s(cron)
  WHERE v.stage = 'live' AND a.status <> 'retired' $$;
REVOKE ALL ON FUNCTION scheduled_agents() FROM PUBLIC;
-- A decision above a limit needs two different people. first_approver holds the one who has already agreed.
ALTER TABLE approval_requests ADD COLUMN levels int NOT NULL DEFAULT 1 CHECK (levels IN (1, 2)), ADD COLUMN first_approver text;
-- Which channels exist is decided by channel-gateway and each agent's definition.
ALTER TABLE notifications DROP CONSTRAINT notifications_channel_check;

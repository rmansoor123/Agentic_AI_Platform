-- Events wait here until the bus has them. They are written in the same transaction as what they tell about, so an
-- outage of the bus delays them and loses none (section 13.1, "event bus down").
CREATE TABLE unsent_events (
  org_id text NOT NULL REFERENCES organizations,
  event_id bigint GENERATED ALWAYS AS IDENTITY,
  topic text NOT NULL,
  event jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, event_id)
);
SELECT enable_tenant_rls('unsent_events');
-- Reveals the IDs of organizations only; the events are read inside each one.
CREATE FUNCTION unsent_orgs() RETURNS TABLE (org_id text)
  LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS
  $$ SELECT DISTINCT org_id FROM unsent_events $$;
REVOKE ALL ON FUNCTION unsent_orgs() FROM PUBLIC;

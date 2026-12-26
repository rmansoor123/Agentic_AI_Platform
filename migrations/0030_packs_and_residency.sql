-- Which industry packs an organization uses (PACK-F02). Removing a pack switches its agents and tools off and keeps the data.
CREATE TABLE pack_installs (
  org_id text NOT NULL REFERENCES organizations, pack text NOT NULL, version text NOT NULL,
  status text NOT NULL CHECK (status IN ('waiting','installed','uninstalled')),
  choices jsonb NOT NULL DEFAULT '{}',        -- budgets that differ from the pack's
  switched_off jsonb NOT NULL DEFAULT '[]',   -- the switches that an upgrade or removal set, so that only those are undone
  result jsonb NOT NULL DEFAULT '{}', changed_by text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (org_id, pack)
);
SELECT enable_tenant_rls('pack_installs');

-- Where a row must stay (XC-TEN-05). The database sets the tag itself, so no service can forget it or get it wrong.
CREATE FUNCTION tag_region() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
BEGIN
  NEW.region := coalesce(
    (SELECT region FROM subtenants WHERE org_id = NEW.org_id AND subtenant_id = to_jsonb(NEW) ->> 'subtenant_id'),
    (SELECT region FROM organizations WHERE org_id = NEW.org_id));
  RETURN NEW;
END $$;
DO $$ DECLARE t text; BEGIN
  FOREACH t IN ARRAY ARRAY['memories','documents','sessions','messages'] LOOP
    EXECUTE format('ALTER TABLE %I ADD COLUMN region text', t);
    EXECUTE format('UPDATE %I x SET region = o.region FROM organizations o WHERE o.org_id = x.org_id', t);
    EXECUTE format('ALTER TABLE %I ALTER COLUMN region SET NOT NULL', t);
    EXECUTE format('CREATE TRIGGER region BEFORE INSERT OR UPDATE OF region ON %I FOR EACH ROW EXECUTE FUNCTION tag_region()', t);
  END LOOP;
END $$;
ALTER TABLE provisioning_runs DROP CONSTRAINT provisioning_runs_reason_check;
ALTER TABLE provisioning_runs ADD CONSTRAINT provisioning_runs_reason_check CHECK (reason IN ('apply','drift','pack'));

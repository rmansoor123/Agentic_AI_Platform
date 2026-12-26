-- finops-service may ask for old rows to go, but has no right to delete anything itself. Only the kinds named here can
-- be deleted, and never anything from the last day, whatever the caller sends (TRUST-F24).
CREATE FUNCTION purge_kind(org text, kind text, days int) RETURNS bigint
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $$
DECLARE n bigint := 0; m bigint; t text; before timestamptz := now() - make_interval(days => days);
BEGIN
  IF days IS NULL OR days < 1 THEN RAISE EXCEPTION 'keep at least one day'; END IF;
  CASE kind
  WHEN 'conversation_text' THEN
    DELETE FROM messages WHERE org_id = org AND created_at < before;
    GET DIAGNOSTICS n = ROW_COUNT;
    DELETE FROM session_summaries WHERE org_id = org AND updated_at < before;
    GET DIAGNOSTICS m = ROW_COUNT; n := n + m;
    UPDATE runs SET envelope = '{}', answer = NULL WHERE org_id = org AND status IN ('done','failed')
      AND updated_at < before AND (envelope <> '{}' OR answer IS NOT NULL);
    GET DIAGNOSTICS m = ROW_COUNT; n := n + m;
  WHEN 'run_checkpoints' THEN
    FOREACH t IN ARRAY ARRAY['checkpoint_writes', 'checkpoint_blobs', 'checkpoints'] LOOP
      EXECUTE format('DELETE FROM checkpoints.%I WHERE thread_id IN (SELECT org_id || '':'' || run_id FROM runs
        WHERE org_id = $1 AND status IN (''done'',''failed'') AND updated_at < $2)', t) USING org, before;
      GET DIAGNOSTICS m = ROW_COUNT; n := n + m;
    END LOOP;
  WHEN 'notifications' THEN DELETE FROM notifications WHERE org_id = org AND created_at < before; GET DIAGNOSTICS n = ROW_COUNT;
  WHEN 'feedback' THEN DELETE FROM feedback_events WHERE org_id = org AND created_at < before; GET DIAGNOSTICS n = ROW_COUNT;
  WHEN 'context_snapshots' THEN DELETE FROM context_snapshots WHERE org_id = org AND created_at < before; GET DIAGNOSTICS n = ROW_COUNT;
  WHEN 'eval_results' THEN DELETE FROM eval_results WHERE org_id = org AND created_at < before; GET DIAGNOSTICS n = ROW_COUNT;
  WHEN 'online_scores' THEN DELETE FROM online_scores WHERE org_id = org AND created_at < before; GET DIAGNOSTICS n = ROW_COUNT;
  END CASE;  -- an unknown kind is an error
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION purge_kind(text, text, int) FROM PUBLIC;

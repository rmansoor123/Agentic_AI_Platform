ALTER TABLE runs ADD COLUMN wake jsonb;  -- what a long wait ended with, so a crash after waking loses nothing
CREATE TABLE notifications (
  org_id text NOT NULL, notification_id text NOT NULL, subtenant_id text, user_id text NOT NULL,
  channel text NOT NULL CHECK (channel IN ('sms','email')), body text NOT NULL, run_id text NOT NULL,
  idempotency_key text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, notification_id), UNIQUE (org_id, run_id, idempotency_key)
);
SELECT enable_tenant_rls('notifications');

CREATE TABLE mock_devices (
  org_id text NOT NULL, subtenant_id text NOT NULL, device_id text NOT NULL, location text NOT NULL,
  firmware text NOT NULL, bluetooth_drops_today int NOT NULL, battery_pct int NOT NULL,
  update_fails boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, subtenant_id, device_id)
);
CREATE TABLE mock_deposits (
  org_id text NOT NULL, subtenant_id text NOT NULL, business_date date NOT NULL, amount_usd numeric NOT NULL,
  status text NOT NULL, hold_reason text, internal_risk_score numeric,
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, subtenant_id, business_date)
);
CREATE TABLE mock_cases (
  org_id text NOT NULL, subtenant_id text NOT NULL, case_id text NOT NULL, kind text NOT NULL,
  summary text NOT NULL, status text NOT NULL DEFAULT 'open',
  created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, case_id)
);
SELECT enable_tenant_rls('mock_devices');
SELECT enable_tenant_rls('mock_deposits');
SELECT enable_tenant_rls('mock_cases');

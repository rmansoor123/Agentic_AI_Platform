-- The mock core system again, for evals. Its login can reach these tables only (TOOL-F11).
CREATE SCHEMA sandbox;
CREATE TABLE sandbox.mock_devices (LIKE mock_devices INCLUDING ALL);
CREATE TABLE sandbox.mock_deposits (LIKE mock_deposits INCLUDING ALL);
CREATE TABLE sandbox.mock_cases (LIKE mock_cases INCLUDING ALL);
SELECT enable_tenant_rls('sandbox.mock_devices');
SELECT enable_tenant_rls('sandbox.mock_deposits');
SELECT enable_tenant_rls('sandbox.mock_cases');

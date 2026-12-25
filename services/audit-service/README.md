# audit-service

Reads the audit trail: `GET /v1/verify` proves it is unchanged, `GET /v1/traces/{trace_id}/audit` shows one
conversation in order, `POST /v1/records` adds an entry by hand. Needs the `platform_admin` or `auditor` role.

The entries are written by database triggers (migration 0013). Config: environment variables in `docker-compose.yml`.
Test: `make integration`.

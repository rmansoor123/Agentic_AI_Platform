# identity-service

Issues and describes platform tokens. In M0 it is an auth stub: users come from the database and
tokens are really signed (Ed25519), but sign-in has no password. It holds the only private key.

| Endpoint | Purpose |
| --- | --- |
| POST /v1/dev/token | Token for a seeded user; 404 unless `AUTH_DEV_MODE=true` |
| GET /v1/me | Claims of the presented token |

Config: `DATABASE_URL`, `JWT_PRIVATE_KEY`, `JWT_PUBLIC_KEY`, `AUTH_DEV_MODE`, `OTEL_EXPORTER_OTLP_ENDPOINT`.
Test: `make test`.

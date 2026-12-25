# policy-service

Asks OPA for a decision and records it. If OPA is unavailable it returns an error, never an allow.

API: POST /v1/decide.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

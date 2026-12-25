# eval-service

Plays each case through the real channel API as its own throwaway merchant and scores it with fixed checks.

API: POST /v1/runs, GET /v1/runs/{id}.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

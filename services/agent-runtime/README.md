# agent-runtime

Runs SDK-built agent graphs with encrypted checkpoints. Pauses for confirmations and resumes.

API: POST /v1/runs, POST /v1/runs:resume, GET /v1/runs/{id}.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

# context-service

Assembles the messages for each model step, stores a snapshot, and holds the prompt registry.

API: POST /v1/context:assemble, GET /v1/snapshots, POST /v1/prompts.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

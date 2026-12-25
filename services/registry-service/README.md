# registry-service

System of record for agents, versions, tools and grants. Versions are immutable.

API: PUT /v1/tools, POST /v1/agents/versions, GET /v1/agents, GET /v1/versions/{id}.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

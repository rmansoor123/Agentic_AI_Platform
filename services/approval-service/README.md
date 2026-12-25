# approval-service

User confirmations, each bound to one exact action. Agents cannot answer them.

API: POST /v1/requests, GET /v1/requests/{id}, POST /v1/requests/{id}:decide.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

# model-gateway

One endpoint for every model. Checks policy, budget and rate, masks prompts, picks a model, records cost.

API: POST /v1/chat/completions, GET /v1/catalog/models.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

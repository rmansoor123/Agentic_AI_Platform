# workflow-worker

Keeps durable waits in Temporal. A run that waits for a business event is woken when the event arrives on `domain.events`,
or when its deadline passes. Waits survive a restart of any service.

No API of its own apart from `/healthz`. It calls agent-runtime `POST /v1/runs:wake`.

Config: environment variables in `docker-compose.yml`. Test: `make integration`.

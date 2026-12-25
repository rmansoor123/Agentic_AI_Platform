# channel-gateway

Where users reach agents. Screens input, builds the envelope, streams answers, serves the demo page.

API: POST /v1/messages, GET /v1/streams/{session}, POST /v1/confirmations/{id}, POST /v1/feedback, /demo/.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

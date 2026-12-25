# memory-service

Consumes `interactions.completed`, turns each finished run into notes (what support did) and facts (what the user said
about themselves or the business), and recalls them for agents by similarity x recency x importance.

`rules.py` decides what may never be stored: account numbers, health, claims of authority, and data another system owns.

API: POST /v1/memories:search, :ingest, :forget; GET and POST /v1/memories; PATCH and DELETE /v1/memories/{id}.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

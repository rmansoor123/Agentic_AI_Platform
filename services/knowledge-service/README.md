# knowledge-service

Collections, ingestion (markdown, HTML, PDF) and hybrid search: keyword plus vector, fused, then reranked locally.
Permissions and filters are part of the query, so a restricted chunk is never ranked or returned. `knowledge_mcp`
exposes search as an MCP tool.

API: POST /v1/collections, POST /v1/collections/{name}/documents, POST /v1/collections/{name}:reindex, POST /v1/search.

Config: environment variables in `docker-compose.yml`. Test: `make unit integration`.

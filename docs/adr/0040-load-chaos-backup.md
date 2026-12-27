# ADR-0040: How load, failures and backups are tested

Status: accepted (M9)

- **Load without the model's own queue.** The model on this machine answers two questions at a time, so 50 people would
  measure only its queue. The test asks every question once, and model-gateway then repeats the known answer. All the rest is
  the real path, on made-up customers. The report says how many questions the model answered itself.
- Each service writes how long it needed without the services it waited for (`libs/common/timing.py`), so a target such as
  "added by the gateway" is measured and not estimated.
- **Chaos** stops real containers and checks the behavior that section 13.1 demands. `make chaos-restarts` kills the runtime
  100 times under load; no conversation may be lost and no action done twice.
- **Backups** hold Postgres and MinIO, encrypted with a key from `.env`. The restore drill rebuilds both in throwaway
  containers and compares every table and object. Not included: ClickHouse (traces), Redis and Redpanda. A backup is useless
  without the `.env` of its stack, which must be kept somewhere else.

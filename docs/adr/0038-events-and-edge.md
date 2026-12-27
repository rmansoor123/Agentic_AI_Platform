# ADR-0038: Events wait in the database; one encrypted entrance

Status: accepted (M9)

- **Outbox.** A service writes an event in the same transaction as the change it reports (`unsent_events`), and a background
  sender passes it to the bus. Before, services could not start without the bus and lost events while it was away. An event
  can arrive twice; handlers were already idempotent.
- **Entrance.** Caddy ends TLS (1.2 and 1.3) for the portal, traces and dashboards on ports 18443 to 18445. On this machine
  its own authority signs the certificates, so a browser asks once; with a real host name Caddy gets a public certificate.
- The unencrypted ports stay open on 127.0.0.1 for development only. On Kubernetes only the entrance is reachable.
- Between services, compose is not encrypted. The mesh does that on Kubernetes (ADR-0039).
- The ONNX library reports usage to its maker unless told otherwise. The image sets `ORT_DISABLE_TELEMETRY=1`.

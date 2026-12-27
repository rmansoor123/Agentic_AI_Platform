# ADR-0039: One source for compose and Kubernetes

Status: accepted (M9)

- **`docker-compose.yml` stays the only list of services.** `scripts/chart.py` turns it into the chart's `generated.yaml`;
  `make lint` fails if the two differ. What only Kubernetes has (mesh, scaling, Vault, operator) is written by hand.
- **Argo CD installs what is committed**, from the local repository through a small read-only git server, because the project
  has no remote. A change by hand in the cluster is undone.
- **Linkerd** encrypts traffic between services and refuses callers without a mesh identity. The compose networks became
  network policies, so a tool server still hears only from the gateway's network.
- **Vault** makes and keeps the secrets; its operator gives each service only its own. Kubernetes still stores those copies
  unencrypted in etcd on kind. A real cluster needs encryption at rest, or a volume instead of a Secret.
- **KEDA** adds a runtime for every five runs in progress, up to four, and asks the database through a login that can read
  this one number.
- **Images** are listed (SBOM), signed and used by digest. `make k8s-up` checks the signature before it deploys; the cluster
  itself does not refuse an unsigned image. A real one needs an admission policy.
- One node, one copy of each database, 14 GB. This shows how the platform is run, not that it is highly available.

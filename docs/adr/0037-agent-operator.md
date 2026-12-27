# ADR-0037: The Kubernetes operator brings no rules of its own

Status: accepted (M9)

- `kubectl apply` of an `Agent` sends its definition to provisioning-service, the same call that the portal and the command
  line use. The operator then writes the answer into the resource's status. Reviews and evals decide exactly as before; the
  operator can neither approve a version nor skip its evals.
- **It does not replace the reconciler**, which DEV-F13 suggests. provisioning-service still compares stored rights with
  definitions every minute, because agents also come from the portal, the command line and packs, and exist without Kubernetes.
- Both sign in with `POST /v1/service-token`: five minutes, one organization, administrator without a reviewer role, and
  never counted as a second factor. This replaces the development sign-in that ADR-0031 listed as a limit.
- Deleting the resource leaves the agent in service. `spec.onDelete: Retire` ends it, because retiring is final.
- Prompts and datasets are not part of the resource. They must exist first (draft, pack or `agent deploy`), otherwise the
  status says `Invalid` and names what is missing.

# provisioning-service

Turns an agent definition into a running agent. So far it checks definitions (`POST /v1/definitions:validate`): their shape,
the safety rules in `policies/platform/definitions.rego`, and whether everything they name is registered.

# guardrail-service

`POST /v1/check` screens text at the `input` and `output` checkpoints (tool checkpoints: M3).
It masks card, bank and SSN values, and applies rule packs (`packs/*/guardrails.yaml`) that replace a
sentence. Events store detector, score and position, never the matched value.

Config: `DATABASE_URL`, `JWT_PUBLIC_KEY`, `RULE_PACKS`. Test: `make unit integration`.

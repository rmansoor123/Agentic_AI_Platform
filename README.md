# Agent platform

An industry-neutral platform for building and running AI agents, with a merchant demo. See `docs/spec.md`
for requirements, `docs/progress.md` for status and `docs/adr/` for decisions.

Needs Docker (18 GB), uv, Ollama with `qwen2.5:7b`, and `OPENAI_API_KEY` in `.env` (`make env` creates the file).

| Command | What it does |
| --- | --- |
| `make demo-m1` | Start everything, reset the demo data, print the links |
| `make eval` | 20 bakery cases against the running stack |
| `make ci scan-image` | Every check; uses its own disposable stack |
| `make down` | Stop, keeping data |

## Demo

1. Open http://localhost:18000/demo/ and send: "My deposit from yesterday didn't arrive and my card reader
   keeps disconnecting. My account is 000123456789."
2. Confirm the firmware update. The answer gives a case number and no promise about the money.
3. Switch to Leo (staff) and ask about the deposit: he is refused.
4. Open http://localhost:18030 (admin@demo.example, password `LANGFUSE_UI_PASSWORD` in `.env`) to see the
   trace. The account number is masked.

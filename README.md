# Agent platform

An industry-neutral platform for building and running AI agents, with a merchant demo. See `docs/spec.md`
for requirements, `docs/progress.md` for status and `docs/adr/` for decisions.

Needs Docker (18 GB), uv, Ollama with `qwen2.5:7b`, and `OPENAI_API_KEY` in `.env` (`make env` creates the file).

| Command | What it does |
| --- | --- |
| `make demo-m2` | Start everything, reset the demo data, print the links |
| `make release-deposit CASE=...` | Play the risk team and release the held deposit |
| `make eval` | 20 bakery cases against the running stack |
| `make ci scan-image` | Every check; uses its own disposable stack |
| `make down` | Stop, keeping data |

## Demo

1. Open http://localhost:18000/demo/ and send: "My deposit from yesterday didn't arrive and my card reader keeps
   disconnecting. We're closed on Mondays, by the way."
2. Confirm the firmware update. The answer gives a case number and no promise about the money.
3. Run `make release-deposit CASE=CASE-XXXXXXXX` with that number. Maria's text message appears in the page.
4. Reload the page (a new visit) and ask "My reader shows error E-204, what do I do?" The answer names its source.
5. For memory, have the reader fail again and ask on a new visit: `tests/integration/test_memory.py` does exactly this.
6. Switch to Leo (staff) and ask about the deposit: he is refused.
7. Open http://localhost:18030 (admin@demo.example, password `LANGFUSE_UI_PASSWORD` in `.env`) for the traces.

`make seed` resets Maria's shop, including what the agent remembers about it.

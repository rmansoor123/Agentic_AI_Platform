# ADR-0030: The support procedure is code, and the model carries it out

Status: accepted, 2026-12-26

## Context

With qwen2.5:7b alone, Merchant Support solved 34 of 60 cases. It compared firmware versions wrongly, overlooked a low
battery, wrote the name of a tool instead of calling it, and sometimes said it had restarted a reader when it had not.

## Decision

- After each tool result, code works out the next step of the support procedure and tells the model. The model still
  decides whether the merchant has a problem or only asked something, and writes the answer.
- That instruction is a message of its own in the user role. Ollama's template for Qwen moves later system messages to
  the top: the model then made 8 of 16 right calls, and 16 of 16 with the instruction as the newest message.
- Code refuses to restart or update a reader below 20% battery, whatever the model asks for.
- An empty answer, or one that claims a repair no tool call carried out, is sent back once. If the second is no better,
  the case goes to a person. The claim is found by a word pattern, so an unusual wording can still get through.

## Results (qwen2.5:7b, support-golden@v3, model cost 0)

| Cases | Before | After |
|---|---|---|
| 60 used while fixing | 34 | 59 |
| 60 held back | not measured | 57; the 3 others timed out while Ollama loaded the model, and passed when run again |
| support-regression, 20 | 14 | 17; 2 of the 3 others were the same timeouts and passed when run again |

gpt-4o-mini has not been measured with this change: the account has no credits. Agent code is not part of an agent's
version number, only its definition is, so scorecards from before this change describe the older code.

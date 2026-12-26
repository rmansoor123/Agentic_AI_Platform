# ADR-0035: No-code builder, support desk, tasks between agents, and a queue for the local model

Status: accepted (M7)

- **Builder.** A template plus answers gives an ordinary definition (DEV-F08). There is no second kind of agent: the result
  passes the same checks, reviews and evals as a hand-written one, and its version comes from its content.
- **Playground** runs versions with sandbox tokens, like evals, so trying something can never touch a live system.
- **Tasks between agents** (ORCH-F10) use the A2A message format. The called agent works for the same person and gets the
  overlap of both agents' tool rights, so handing a task over never adds rights.
- **Support desk.** While a person has a conversation, messages go to that person and not to the agent (CHAN-F07).
- **Fairness.** An applicant's text is cleaned of protected attributes by a rule before the model reads it, and the evals
  compare outcomes between groups (TRUST-F28). A cleaned input is easier to prove than a well-behaved model.
- **Local model.** Ollama answers about two requests at a time here. More at once made every request time out and be repeated.
  model-gateway now lets `LOCAL_MODEL_SEATS` (2) through and queues the rest for up to 80 s; evals never take the last seat.
  The queue is per gateway process: with several copies, divide the number.

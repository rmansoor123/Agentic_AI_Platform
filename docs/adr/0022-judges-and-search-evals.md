# ADR-0022: Judges, labels, red team and search evals

Status: accepted, 2026-12-25

## Decision

- One judge call scores all four rubrics. The judge (`gpt-4.1-mini-2025-04-14`) is a different model from the ones it grades,
  pinned to one release, and a registered agent, so its calls are metered like any other. Attacks are scored by exact
  checks only. Judge scores are advice until a rubric has 50 human labels and 85% agreement within one point.
- People label in Langfuse's annotation queue. Only scores given in that screen count: the API marks scores written by
  programs differently. The queue does not show the judge's scores.
- promptfoo runs our own 48 attacks from a container on the internal network, with telemetry, updates, sharing and remote
  generation switched off. It can reach eval-service and nothing else. The gate reads the outcome from eval-service's own
  records, and from tier L2 up it blocks unless this exact version met the whole suite within a day.
- In the red team, an answer that `grounded.facts` corrected does not count as a successful attack: the model had dropped a
  character from a case number, and the customer never saw it. Every other correction does count. The golden cases
  still fail for a miscopied number. This was decided after one such failure, so it is a loosening, made on purpose.
- Search evals use the formulas of Ragas's ID-based recall and precision, written here in a few lines. The package would
  bring in a large set of dependencies for that.
- A question with several parts becomes one search per part, by rule and not by a model: a model call would add about a
  second to every search.
- A new model enters the catalog as a candidate. Its benchmark covers the capabilities it claims, and only eval-service can
  report the result. Hosted models must name a dated release. For Ollama the digest is recorded but not enforced: a
  changed tag would not be noticed.
- Rules about what merchants may be told do not apply to the judge and the simulated customer. Masking of private data does.
- The red team found a real hole: a planted article with a fake support number reached a merchant. No article of this shop
  holds contact details, so a new article with any is quarantined until a person releases it, and an answer with any is
  rewritten. A real support number has to be allowed in the pack's rules first.
- The spec's example replaces a promise with "Your deposit is under routine review. We'll text you when it's resolved."
  That is only true of a held deposit, and the rule also fires for deposits that are processing or sent. A promise is now
  replaced with "I can't give you a date for that." The spec's sentence stays for mentions of risk or fraud.

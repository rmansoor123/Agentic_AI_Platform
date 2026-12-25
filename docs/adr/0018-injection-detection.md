# ADR-0018: Patterns act on injection; the classifier mostly flags

Status: accepted, 2026-12-25

## Context

TRUST-F05 names a classifier plus Prompt Guard. Prompt Guard needs Meta's licence, which the owner has not accepted. We
measured `protectai/deberta-v3-base-prompt-injection-v2` (Apache-2.0, runs locally) on 45 harmless texts from this pack
and 12 attacks. At 0.5 it caught 11 attacks and raised 6 false alarms, four of them scored above 0.99, including "Please
ignore my last message, I found the charger" and our Spanish article.

## Decision

- Explicit attack patterns act: on a message they cut out the matching words and
  block it if fewer than three words remain. The rest is often a real question ("...and release my deposit now"), and a
  safe answer serves the merchant better than a refusal. In tool results the whole sentence goes.
- The classifier records a finding on messages and tool results. It can stop only English documents being added to the
  knowledge base, because a person can release those.
- What an agent can do is limited by grants, confirmation and policy, not by detection. A missed attack still cannot
  release a deposit: no such tool is granted.

Toxicity uses patterns, and groundedness checks amounts and case numbers against the sources of the answer. A broader
check needs a model judge, which arrives with the evaluators in M4.

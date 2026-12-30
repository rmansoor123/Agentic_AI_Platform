# Instructions for every coding agent

These apply to Claude Code, Codex, Gemini, Grok and any other agent. The owner may switch agents at any moment, for example
when one reaches its usage limit. Work so that the next one can continue from the files alone, without your chat.

## Before you start
1. Read `CLAUDE.md`. Despite its name, its working rules apply to every agent.
2. Read `docs/handoff.md`: what works, what is broken, the next step.
3. Run `git status`, `git branch -vv` and `git log --oneline -10`. Files you did not write belong to somebody else: never
   discard, overwrite or stash them. If they conflict with your task, ask the owner.
4. Look at `docs/spec.md` for the requirements you touch, and `docs/adr/` for why things are as they are.
5. Tell the owner in a few plain sentences what you understood and which step you take. Then begin, unless it needs approval.

## While you work
- One agent at a time in this folder. One task per branch, named `<type>/<topic>`, such as `fix/release-check`.
- Never commit on `main`, merge, force-push or rewrite history without the owner's approval.
- Commit and update `docs/handoff.md` after every finished step, not at the end: a usage limit gives no warning. Push your
  branch only if the owner allowed it (see "Permissions" in the handoff file).
- Do not weaken, skip or delete a test to make it pass. Do not replace a real service or model with a mock.
- Keep the stack in section 3 of the spec. No SQLite, in-memory stores or switched-off models as a shortcut.
- Ask first before deleting data, adding a paid service, downloading a large model or changing the owner's settings.

## Before you stop
1. Run `make lint` and `make unit policy`, and the integration tests of what you changed (commands in the handoff file).
2. Update `docs/handoff.md`: replace what is no longer true and add one line to its log. Put lasting results in `docs/progress.md`.
3. Report honestly: what you ran, what failed, what you did not run. "Written" and "tested" are different things.
4. Commit. If a step is unfinished, commit it on your branch with `wip:` in the subject and say what is missing.

## When you take over from another agent
Read its log line and `git diff` against the last commit you know. Check its claims against the code and the tests before
you build on them, and tell the owner what you confirmed and what you did not.

## Never
- Print, commit or send the contents of `.env`. It exists only on the owner's Mac.
- Commit `Agentic AI platform reference playbook.pdf`: it contains private notes.
- Stop containers or processes of other projects on this machine, or restart Ollama.

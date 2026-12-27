# ADR-0041: The tour, and the smallest useful version of the last requirements

Status: accepted (M10)

- **`make demo`** runs the 14 acts of section 18 for real and fails where the platform does not do what it should. It reuses the
  integration tests' steps, so the tour cannot drift away from what is tested. Kubernetes needs the memory of the compose
  stack, so act 14 shows its last report and, if the cluster runs, its agents.
- **Second pack** (`packs/insurance`): one tool server, one agent, one guide, in an organization of its own. The core did not
  change for it, and `make lint` now also forbids insurance words there.
- **Voice** is an interface with its own rules (unclear words start nothing, only a plain yes confirms), without a provider.
  Speech in the browser was left out: Chrome sends the recording to Google.
- **Export** writes the definition, prompts, cases and a `graph.py` that builds the same steps. The command line runs the
  definition; own code runs once it is shipped in a pack, because the runtime loads only installed packages.
- **Accessibility** is checked in Chrome with axe-core on every page at two widths, and the chat by keyboard. A program finds
  only part of all problems; nobody has tried the pages with a screen reader yet.

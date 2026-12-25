"""Generate docs/traceability.csv from the spec and @pytest.mark.req markers; --check fails on gaps.

A P0/P1 requirement needs a test once its first milestone is listed in docs/milestones-done.txt.
"""

import csv
import io
import re
import sys
from pathlib import Path

spec = Path("docs/spec.md").read_text().replace("\\_", "_")
reqs: dict[str, tuple[str, str]] = {}
for line in spec.splitlines():
    if m := re.match(r"\| ((?:XC-[A-Z]+-|[A-Z]+-[FN])\d+) \|", line):
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        reqs[m[1]] = (cells[-2], cells[-1])
tests: dict[str, list[str]] = {}
for path in sorted(Path("tests").rglob("test_*.py")):
    pending: list[str] = []
    for line in path.read_text().splitlines():
        pending += re.findall(r'^@pytest\.mark\.req\("([^"]+)"\)', line)
        if m := re.match(r"(?:async )?def (test_\w+)", line):
            for rid in pending:
                tests.setdefault(rid, []).append(f"{path}::{m[1]}")
            pending = []
done = set(Path("docs/milestones-done.txt").read_text().split())
out = io.StringIO()
w = csv.writer(out, lineterminator="\n")
w.writerow(["id", "priority", "milestone", "status", "tests"])
problems = [f"test names unknown requirement {r}" for r in tests if r not in reqs]
for rid, (milestone, prio) in reqs.items():
    due = re.findall(r"M\d+", milestone)[0] in done
    status = "tested" if rid in tests else ("missing-test" if due else "not-started")
    w.writerow([rid, prio, milestone, status, " ".join(tests.get(rid, []))])
    if due and rid not in tests and prio in ("P0", "P1"):
        problems.append(f"{rid} ({prio}, {milestone}) has no test")
stated = re.search(r"\| Total \| (\d+)", spec)
if not stated or int(stated[1]) != len(reqs):
    problems.append(f"spec states {stated and stated[1]} requirements, tables hold {len(reqs)}")
target = Path("docs/traceability.csv")
if "--check" in sys.argv:
    if not target.exists() or target.read_text() != out.getvalue():
        problems.append("docs/traceability.csv is stale: run make trace")
else:
    target.write_text(out.getvalue())
print("\n".join(problems) or f"traceability ok: {len(reqs)} requirements, {len(tests)} tested")
sys.exit(bool(problems))

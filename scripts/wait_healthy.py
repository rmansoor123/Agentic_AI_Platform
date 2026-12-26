"""Exit 0 once every container is healthy; print the ones that are not on timeout."""

import json
import subprocess
import sys
import time
import urllib.request

compose, otel_port, deadline = sys.argv[2:], sys.argv[1], time.time() + 240
bad: dict[str, str] = {}
restarts: dict[str, int] = {}
while time.time() < deadline:
    raw = subprocess.run(
        [*compose, "ps", "-a", "--format", "json"], capture_output=True, text=True, check=True
    )
    bad, seen = {}, 0
    for line in raw.stdout.splitlines():
        c = json.loads(line)
        seen += 1
        name, state, health = c["Service"], c["State"], c["Health"]
        if name in ("migrate", "seed"):
            ok = state == "exited" and c["ExitCode"] == 0
        elif name == "otel-collector":
            try:
                ok = urllib.request.urlopen(f"http://127.0.0.1:{otel_port}", timeout=2).status == 200
            except OSError:
                ok = False
        elif name == "opa":
            ok = state == "running"  # its real health is part of policy-service's
        else:
            ok = state == "running" and health == "healthy"
        if state == "restarting":
            restarts[name] = restarts.get(name, 0) + 1
            if restarts[name] >= 3:
                subprocess.run([*compose, "logs", "--tail", "25", name])
                sys.exit(f"{name} is crash-looping")
        if state == "running" and not health and name not in ("otel-collector", "opa"):
            sys.exit(f"{name} has no health check, so nobody would notice when it breaks")
        if not ok:
            bad[name] = f"{state} {health}"
    if seen and not bad:
        print(f"all {seen} containers healthy")
        sys.exit(0)
    time.sleep(2)
sys.exit(f"not healthy after 240 s: {bad}")

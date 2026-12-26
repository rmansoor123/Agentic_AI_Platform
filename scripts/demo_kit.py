"""What the milestone demos share: each step happens for real on the running stack and prints one line about the outcome."""

import subprocess
import sys
import time
from collections.abc import Awaitable, Callable

failed = False
Step = Callable[[], Awaitable[object]]


async def show(what: str, step: Step) -> None:
    """step returns what was seen; it raises if the platform did not do what it should."""
    global failed
    started = time.monotonic()
    try:
        seen = await step()
        print(f"ok   {what} ({time.monotonic() - started:.0f} s)\n       {seen}", flush=True)
    except Exception as exc:
        failed = True
        print(f"FAIL {what}\n       {type(exc).__name__}: {str(exc)[:500]}", flush=True)


def cli(*args: object, code: int = 0) -> str:
    out = subprocess.run(
        [sys.executable, "scripts/agent.py", *map(str, args)], capture_output=True, text=True, timeout=400
    )
    if out.returncode != code:
        raise RuntimeError((out.stdout + out.stderr)[-500:])
    return out.stdout


def finish() -> None:
    sys.exit(failed)

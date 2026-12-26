"""A new tool server from the template keeps the contract, and the check notices when it does not (TOOL-F13)."""

import os
import subprocess
import sys

import pytest

ENV = os.environ | {"PYTHONPATH": "libs"}


def run(*args):
    return subprocess.run(
        [sys.executable, *map(str, args)], capture_output=True, text=True, env=ENV, timeout=60
    )


@pytest.mark.req("TOOL-F13")
def test_a_new_server_passes_and_a_careless_change_does_not(tmp_path):
    made = run("scripts/agent.py", "new-server", "my-shop", "--into", tmp_path)
    assert made.returncode == 0, made.stderr
    folder = tmp_path / "my-shop"
    good = run("-m", "mcp_kit.contract", folder)
    assert good.returncode == 0, good.stdout + good.stderr
    code = folder / "main.py"
    code.write_text(code.read_text().replace('"found": args["query"]', '"found": args["query"], "secret": 1'))
    tools = folder / "tools.yaml"
    tools.write_text(tools.read_text().replace("Look up one thing", "Look up two things"))
    bad = run("-m", "mcp_kit.contract", folder)
    assert bad.returncode == 1 and "returns secret" in bad.stdout and "description differs" in bad.stdout, (
        bad.stdout
    )


def test_a_bad_name_is_refused():
    assert run("scripts/agent.py", "new-server", "Bad Name").returncode != 0

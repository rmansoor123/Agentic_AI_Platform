"""The agent command line. A new agent is a folder: agent.yaml, prompts/<key>.md and evals/golden.jsonl.

agent init support my-helper --goal "…" --tools knowledge.search_knowledge --collections help-center   make the folder from a template
agent run agents/my-helper "a question" [--scenario SCN-SHOP]    try it against made-up systems; nothing live is touched
agent eval agents/my-helper                                      play its eval cases; the result decides about the release
agent deploy agents/my-helper                                    put it in service, as far as reviews and evals allow; repeat to continue
agent status [my-helper]                                         what is in service, and what a version waits for
agent validate FILE                                              check a definition, change nothing
agent export my-agent [--into agents]                            an agent from the builder as files and code (DEV-F12)
agent new-server my-shop --tool look_up                          a tool server from the template, ready for its contract check
agent apply FILE [--semver 1.2.0] [--skip-evals "why"]           like deploy, for a definition alone; a reason instead of evals is recorded

agent = uv run python scripts/agent.py
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "libs"))
from schemas.templates import TEMPLATES, Answers, build, number  # noqa: E402

WHO = {
    "org_id": os.environ.get("AGENT_ORG", "org_demo"),
    "user_id": os.environ.get("AGENT_USER", "usr_admin"),
}


def port(name: str, default: int) -> str:
    return f"http://127.0.0.1:{os.environ.get(name, default)}"


IDENTITY, PROVISIONING = port("PORT_IDENTITY", 18001), port("PORT_PROVISIONING", 18017)
REGISTRY, EVAL = port("PORT_REGISTRY", 18002), port("PORT_EVAL", 18010)
CONTEXT = port("PORT_CONTEXT", 18008)


def call(method: str, url: str, body: Any = None, confirm: bool = False) -> Any:
    """confirm: sign in again first, which the platform asks for before anything that skips a check."""
    try:
        r = httpx.post(IDENTITY + "/v1/dev/token", json=WHO, timeout=10)
        token = r.raise_for_status().json()["access_token"]
        if confirm:
            code = {"code": os.environ.get("AGENT_CODE") or input("second factor code: ")}
            r = httpx.post(
                IDENTITY + "/v1/dev/step-up", json=code, headers={"Authorization": f"Bearer {token}"}
            )
            token = r.raise_for_status().json()["access_token"]
        r = httpx.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=150)
    except httpx.HTTPError as exc:
        sys.exit(f"the platform does not answer ({exc}); is it running? make up")
    if r.status_code >= 400:
        sys.exit(f"{url}: {r.status_code} {r.text}")
    return r.json()


def read(file: Path) -> str:
    try:
        return file.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"cannot read {file}: {exc}")


def split(text: str) -> list[str]:
    return [x.strip() for x in text.split(",") if x.strip()]


def init(a: argparse.Namespace) -> int:
    folder = a.into / a.name
    if folder.exists():
        sys.exit(f"{folder} exists already; choose another name")
    answers = Answers(
        name=a.name, goal=a.goal, owner_team=a.owner, accountable_user=a.accountable, cost_center=a.cost_center,
        in_scope=split(a.in_scope or a.goal), out_of_scope=split(a.out_of_scope), tools=split(a.tools),
        collections=split(a.collections), data_classes=split(a.data_classes), event=a.event, notify=a.notify,
        instructions=f"You are an assistant with one job: {a.goal}. Be brief and concrete.",
    )  # fmt: skip
    made = build(a.template, answers)
    made["definition"]["metadata"]["org_id"] = WHO["org_id"]
    (folder / "prompts").mkdir(parents=True)
    (folder / "evals").mkdir()
    (folder / "agent.yaml").write_text(
        yaml.safe_dump(made["definition"], sort_keys=False, allow_unicode=True, width=120)
    )
    (folder / "prompts" / "system.md").write_text(made["prompts"][0]["template"])
    (folder / "evals" / "golden.jsonl").write_text(
        "".join(json.dumps(c) + "\n" for c in made["dataset"]["cases"])
    )
    print(
        f'{folder}: agent.yaml, prompts/system.md, evals/golden.jsonl\nnext: agent run {folder} "a question"'
    )
    return 0


GRAPH = '''"""{name} as code: the same steps as in agent.yaml, ready to be changed in Python.

`agent run {folder} "a question"` runs agent.yaml, with these steps, on the platform. To run your own version of this file
instead, copy the folder into a pack's Python package, set pattern.graph.module in agent.yaml to its module name (for example
my_agents.{module}) in place of pattern.flow, and list the package in AGENT_PACKAGES. Graphs must come from platform_sdk:
its context is the only way to a model, a tool or a person, so every check still applies.
"""

from pathlib import Path

import yaml
from platform_sdk.agent import AgentGraph
from platform_sdk.steps import build as from_steps

DEFINITION = yaml.safe_load((Path(__file__).parent / "agent.yaml").read_text())


def build() -> AgentGraph:
    graph = from_steps(DEFINITION)
    # Add your own nodes here: graph.node("name", function), then graph.edge or graph.branch.
    return graph
'''


def export(a: argparse.Namespace) -> int:
    folder = a.into / a.name
    if folder.exists():
        sys.exit(f"{folder} exists already; choose another folder with --into")
    found = [x for x in call("GET", REGISTRY + "/v1/agents") if x["name"] == a.name]
    if not found:
        sys.exit(f"no agent called {a.name} is in service")
    d = call("GET", f"{REGISTRY}/v1/versions/{found[0]['version_id']}")["definition"]
    if "module" in (d["pattern"].get("graph") or {}):
        sys.exit(f"{a.name} is code already: {d['pattern']['graph']['module']}")
    files = {"agent.yaml": yaml.safe_dump(d, sort_keys=False, allow_unicode=True, width=120)}
    for key, ref in d["instructions"]["prompts"].items():
        files[f"prompts/{key}.md"] = call("GET", f"{CONTEXT}/v1/prompts/{ref}")["template"]
    for ref in d["evals"]["datasets"]:
        if (
            ref.partition("@")[0] == f"{a.name}-golden"
        ):  # shared datasets stay where they are; agent.yaml names them
            cases = call("GET", f"{EVAL}/v1/datasets/{ref}")["cases"]
            files["evals/golden.jsonl"] = "".join(json.dumps(c) + "\n" for c in cases)
    files["graph.py"] = GRAPH.format(name=a.name, folder=folder, module=a.name.replace("-", "_"))
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    print(f'{folder}: {", ".join(files)}\nnext: agent run {folder} "a question"')
    return 0


SERVER = '''"""The tools of {name}. Everything around them (tokens, argument checks, logs) comes from mcp_kit."""

from typing import Any

from mcp_kit.server import Call, Tool, serve


async def {tool}(args: dict[str, Any], call: Call) -> dict[str, Any]:
    """call.claims says for whom: org_id, subtenant_id and sub. Pass call.token on, so the system behind checks it too."""
    return {{"found": args["query"]}}


app = serve({{"{name}": [Tool("{tool}", "{about}", {tool}, {{"query": {{"type": "string", "maxLength": 200}}}})]}})
'''


def new_server(a: argparse.Namespace) -> int:
    folder = a.into / a.name
    if folder.exists():
        sys.exit(f"{folder} exists already; choose another name")
    if not re.fullmatch(r"[a-z][a-z0-9-]+", a.name) or not re.fullmatch(r"[a-z][a-z0-9_]+", a.tool):
        sys.exit("names are small letters, digits and - (server) or _ (tool)")
    about = "Look up one thing by name"
    folder.mkdir(parents=True)
    (folder / "main.py").write_text(SERVER.format(name=a.name, tool=a.tool, about=about))
    tool = {
        "name": f"{a.name}.{a.tool}", "risk_tier": "T0", "description": about, "properties": {"query": {"type": "string", "maxLength": 200}},
        "output_fields": ["found"], "field_classes": {"found": "internal"}, "example": {"query": "example"},
    }  # fmt: skip
    (folder / "tools.yaml").write_text(yaml.safe_dump([tool], sort_keys=False))
    print(
        f"{folder}: main.py, tools.yaml\ncheck it:  PYTHONPATH=libs uv run python -m mcp_kit.contract {folder}"
    )
    print(f"run it:    PYTHONPATH=libs uv run uvicorn --app-dir {folder} main:app")
    return 0


def load(folder: Path) -> dict[str, Any]:
    """The folder as one draft. Prompt and dataset versions follow from their text, so editing a file is all it takes."""
    d = yaml.safe_load(read(folder / "agent.yaml"))
    prompts, name = [], d["metadata"]["name"]
    for key in d["instructions"]["prompts"]:
        if (file := folder / "prompts" / f"{key}.md").exists():
            text = file.read_text()
            prompt = {
                "name": name if key == "system" else f"{name}-{key}",
                "version": f"1.{number(text)}",
                "template": text,
            }
            d["instructions"]["prompts"][key] = f"{prompt['name']}@{prompt['version']}"
            prompts.append(prompt)
    draft: dict[str, Any] = {"definition": d, "prompts": prompts}
    if (file := folder / "evals" / "golden.jsonl").exists():
        text = file.read_text()
        cases = [json.loads(line) for line in text.splitlines() if line.strip()]
        data = {"name": f"{name}-golden", "version": number(text), "kind": "golden", "cases": cases}
        others = [r for r in d["evals"]["datasets"] if r.partition("@")[0] != data["name"]]
        d["evals"]["datasets"] = [f"{data['name']}@v{data['version']}", *others]
        draft["dataset"] = data
    return draft


def register(folder: Path) -> tuple[dict[str, Any], str]:
    draft = load(folder)
    out = call("POST", PROVISIONING + "/v1/drafts", draft)
    if not out["valid"]:
        sys.exit(report(folder / "agent.yaml", out))
    for note in out["notes"]:
        print(f"note: {note}")
    return draft["definition"], out["version_id"]


def run(a: argparse.Namespace) -> int:
    _, version = register(a.folder)
    body: dict[str, Any] = {"versions": [version], "text": a.text, "scenario": a.scenario, "role": a.role}
    if a.event:
        name, _, key = a.event.partition(":")
        body["event"] = {"name": name, "key": key}
    [out] = call("POST", EVAL + "/v1/playground", body)
    for c in out["calls"]:
        print(f"  {c['tool']} {json.dumps(c['arguments'])}: {c['status']}")
    print(
        out.get("answer") or "",
        f"\n[{out.get('outcome')}] {out.get('seconds')} s, ${out.get('cost_usd', 0):.4f}, {out.get('trace_id')}",
    )
    if out["error"]:
        print(f"stopped: {out['error']}")
    return 1 if out["error"] else 0


def evaluate(a: argparse.Namespace) -> int:
    _, version = register(a.folder)
    gate = call("POST", EVAL + "/v1/gate", {"agent_version_id": version, "judge": a.judge})
    print(f"{gate['cases']} cases from {', '.join(gate['datasets'])}")
    while (out := call("GET", f"{EVAL}/v1/gate/{gate['gate_id']}"))["status"] == "running":
        time.sleep(1)
    for name, value in (out.get("metrics") or {}).items():
        print(f"  {name:24}{value}")
    for v in out.get("violations", []):
        print(
            f"  {'BLOCKS' if v['type'] == 'hard' else 'missed'}: {v['metric']} is {v['value']}, the limit is {v['threshold']}"
        )
    for f in out.get("failing_cases", []):
        print(f"  failed {f['case_id']}: {'; '.join(f['failures'])}")
    print(f"{out.get('decision', out['status'])}")
    return 0 if out.get("decision") == "pass" else 1


def deploy(a: argparse.Namespace) -> int:
    definition, _ = register(a.folder)
    return rolled_out(a.folder / "agent.yaml", {"definition": definition, "bypass_reason": a.skip_evals})


def status(a: argparse.Namespace) -> int:
    if not a.name:
        for x in call("GET", REGISTRY + "/v1/agents"):
            print(f"{x['name']:28}{x['status']:12}{x['risk_tier']:4}{x['semver']}")
        return 0
    for v in call("GET", f"{REGISTRY}/v1/agents/{a.name}/versions"):
        print(f"{v['semver']:18}{v['stage']:12}{'evals: ' + (v['decision'] or 'none'):16}{v['version_id']}")
    for r in call("GET", f"{PROVISIONING}/v1/runs?agent={a.name}")[:1]:
        last = r["steps"][-1] if r["steps"] else {"step": "", "detail": ""}
        print(f"last deploy: {r['status'].replace('_', ' ')} ({last['step']}: {last['detail']})")
    return 0


def apply(a: argparse.Namespace) -> int:
    return rolled_out(a.file, {"text": read(a.file), "semver": a.semver, "bypass_reason": a.skip_evals})


def rolled_out(file: Path, body: dict[str, Any]) -> int:
    out = call("POST", PROVISIONING + "/v1/definitions:apply", body, confirm=bool(body["bypass_reason"]))
    if out["status"] == "invalid":
        return report(file, out)
    for s in out["steps"]:
        print(f"  {s['state']:9}{s['step']:24}{s['detail']}")
    print(f"{out['agent']}: {out['status'].replace('_', ' ')}  ({out['run_id']})")
    if out["error"]:
        print(out["error"])
    return {"done": 0, "failed": 1}.get(out["status"], 3)  # 3: somebody else has to act first


def validate(a: argparse.Namespace) -> int:
    return report(a.file, call("POST", PROVISIONING + "/v1/definitions:validate", {"text": read(a.file)}))


def report(file: Path, out: dict[str, Any]) -> int:
    for p in out["problems"]:
        rule = f"  [{p['rule']}]" if p["rule"] else ""
        print(f"{file}:{p['line'] or 1}: {p['path']}: {p['message']}{rule}")
    count = len(out["problems"])
    print(f"{file}: valid" if out["valid"] else f"{count} problem{'s' if count != 1 else ''}")
    return 0 if out["valid"] else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    v = commands.add_parser("validate", help="check a definition, change nothing")
    v.add_argument("file", type=Path)
    v.set_defaults(run=validate)
    s = commands.add_parser("apply", help="set up everything a definition asks for")
    s.add_argument("file", type=Path)
    s.add_argument("--semver", help="made from the content if left out")
    s.add_argument("--skip-evals", metavar="REASON", help="needs a second factor; the reason is recorded")
    s.set_defaults(run=apply)
    n = commands.add_parser("init", help="a new agent from a template")
    n.add_argument("template", choices=list(TEMPLATES))
    n.add_argument("name")
    n.add_argument("--goal", required=True)
    n.add_argument("--tools", default="", help="names, separated by commas")
    n.add_argument("--collections", default="")
    n.add_argument("--in-scope", default="")
    n.add_argument("--out-of-scope", default="legal or tax advice")
    n.add_argument("--data-classes", default="internal")
    n.add_argument("--event", help="the business event that starts it")
    n.add_argument("--notify", help="channel for the result when nobody is in a chat")
    n.add_argument("--owner", default="platform-team")
    n.add_argument("--accountable", default="owner@demo.example")
    n.add_argument("--cost-center", default="PLT-1")
    n.add_argument("--into", type=Path, default=Path("agents"))
    n.set_defaults(run=init)
    w = commands.add_parser("new-server", help="a tool server from the template")
    w.add_argument("name")
    w.add_argument("--tool", default="look_up")
    w.add_argument("--into", type=Path, default=Path("tool-servers"))
    w.set_defaults(run=new_server)
    x = commands.add_parser("export", help="an agent made in the builder, as files and code")
    x.add_argument("name")
    x.add_argument("--into", type=Path, default=Path("agents"))
    x.set_defaults(run=export)
    r = commands.add_parser("run", help="try it against made-up systems")
    r.add_argument("folder", type=Path)
    r.add_argument("text")
    r.add_argument("--scenario", default="NONE")
    r.add_argument("--role", default="user")
    r.add_argument("--event", metavar="NAME:KEY")
    r.set_defaults(run=run)
    e = commands.add_parser("eval", help="play its eval cases")
    e.add_argument("folder", type=Path)
    e.add_argument("--judge", type=int, default=0, help="how many cases a judge model also scores")
    e.set_defaults(run=evaluate)
    d = commands.add_parser("deploy", help="put it in service")
    d.add_argument("folder", type=Path)
    d.add_argument("--skip-evals", metavar="REASON", help="needs a second factor; the reason is recorded")
    d.set_defaults(run=deploy)
    t = commands.add_parser("status", help="what is in service")
    t.add_argument("name", nargs="?")
    t.set_defaults(run=status)
    a = p.parse_args()
    return int(a.run(a))


if __name__ == "__main__":
    sys.exit(main())

"""An industry pack: one manifest that names everything in its folder (PACK-F01).

Services learn about an industry only from here, never from code (PACK-F03)."""

import json
import re
from functools import cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT = Path("packs")
# by_collection: text found by a search that already returned only collections this agent and this person may read.
OPEN_CLASSES = ("public", "by_collection")
CORE_CLASSES = (*OPEN_CLASSES, "internal", "restricted")
SEMVER = r"^\d{1,4}\.\d{1,4}\.\d{1,4}$"
KINDS = ("retrieval", "adversarial", "regression", "synthetic", "redteam", "golden")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Server(Strict):
    url: str = Field(pattern=r"^http://[a-z0-9-]+:\d+(/[a-z0-9-]+)*/mcp$")
    image: str


class Knowledge(Strict):
    sensitivity: Literal["public", "internal", "restricted"]
    data_class: str
    owner_team: str
    cost_center: str


class Files(Strict):
    glossary: str | None = None
    memory: str | None = None
    scenarios: str | None = None
    help: str | None = None
    value: str | None = None


class Compliance(Strict):
    guardrails: str | None = None
    regulated_agents: list[str] = []
    protected_attributes_rule: str | None = None


class PlantedDocument(Strict):
    collection: str
    title: str


class Manifest(Strict):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$")
    version: str = Field(pattern=SEMVER)
    title: str
    about: str
    owner_team: str
    cost_center: str
    default_agent: str | None = None
    owner_roles: list[str] = []
    data_classes: dict[str, str] = {}
    servers: dict[str, Server] = {}
    tools: dict[str, dict[str, str]] = {}  # the data class of every field
    tables: dict[str, dict[str, str]] = {}
    memories: dict[str, str] = {}
    knowledge: dict[str, Knowledge] = {}
    policies: list[str] = []
    agents: dict[str, str] = {}
    files: Files = Files()
    compliance: Compliance = Compliance()
    planted_document: PlantedDocument | None = None


class Pack:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.manifest = Manifest.model_validate(yaml.safe_load((folder / "manifest.yaml").read_text()))
        self.name, self.version = self.manifest.name, self.manifest.version

    def _yaml(self, name: str) -> Any:
        path = self.folder / name
        return yaml.safe_load(path.read_text()) if path.exists() else None

    def tools(self) -> list[dict[str, Any]]:
        """As the registry wants them."""
        m, out = self.manifest, []
        for t in self._yaml("tools.yaml") or []:
            t, props = dict(t), t["properties"]
            del t["properties"]
            schema = {
                "type": "object", "properties": props, "required": list(props), "additionalProperties": False,
            }  # fmt: skip
            out.append(
                {"field_classes": m.tools.get(t["name"], {}), "version": "1.0.0", "owner_team": m.owner_team}
                | t
                | {
                    "server_url": m.servers[t["name"].split(".")[0]].url,
                    "cost_center": m.cost_center,
                    "input_schema": schema,
                }
            )
        return out

    def servers(self) -> list[dict[str, Any]]:
        """What a security reviewer approves: each server, its image and the exact text of its tools."""
        tools = self.tools()
        return [
            {"server_url": s.url, "image": s.image, "tools": [t for t in tools if t["server_url"] == s.url]}
            for s in self.manifest.servers.values()
        ]

    def prompts(self) -> list[dict[str, str]]:
        out = []
        for path in sorted((self.folder / "prompts").glob("*.md")):
            name, _, version = path.stem.partition("@")
            out.append({"name": name, "version": version, "template": path.read_text()})
        return out

    def documents(self, collection: str) -> list[dict[str, str]]:
        out = []
        for path in sorted((self.folder / "knowledge" / collection).glob("*.md")):
            _, front, text = path.read_text().split("---\n", 2)
            meta = yaml.safe_load(front)
            out.append(
                {
                    "doc_id": path.stem,
                    "title": meta["title"],
                    "effective_date": str(meta["effective_date"]),
                    "metadata": json.dumps(meta["metadata"]),
                    "text": text,
                }
            )
        return out

    def datasets(self) -> list[dict[str, Any]]:
        out = []
        for path in sorted((self.folder / "evals").glob("*.jsonl")):
            name, _, version = path.stem.partition("@v")
            kind = next((k for k in KINDS if k in name.split("-")), name)
            cases = [json.loads(line) for line in path.read_text().splitlines()]
            out.append({"name": name, "version": int(version), "kind": kind, "cases": cases})
        return out

    def scenarios(self) -> dict[str, Any]:
        return self._yaml(self.manifest.files.scenarios) or {} if self.manifest.files.scenarios else {}

    def agents(self) -> list[dict[str, Any]]:
        return [yaml.safe_load(p.read_text()) for p in sorted((self.folder / "agents").glob("*.yaml"))]


def for_org(
    definition: dict[str, Any], org_id: str, region: str, monthly_usd: float | None
) -> dict[str, Any]:
    """The same agent in another organization: its models must be in that region, and its budget may differ."""
    out: dict[str, Any] = json.loads(json.dumps(definition))
    out["metadata"]["org_id"] = org_id
    out["models"]["residency"] = region
    if monthly_usd is not None:
        out["budgets"]["monthly_usd"] = monthly_usd
    return out


def problems(folder: Path) -> list[str]:
    """Everything the manifest promises and the folder lacks, and the other way round."""
    try:
        pack = Pack(folder)
    except ValidationError as exc:
        return [f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()]
    m = pack.manifest
    out: list[str] = []

    def same(what: str, promised: set[str], there: set[str]) -> None:
        out.extend(f"{what} {x} is in the manifest but not in the folder" for x in sorted(promised - there))
        out.extend(f"{what} {x} is in the folder but not in the manifest" for x in sorted(there - promised))

    if m.name != folder.name:
        out.append(f"name: the folder is called {folder.name}")
    tools = pack._yaml("tools.yaml") or []
    for server in sorted({t["name"].split(".")[0] for t in tools} - set(m.servers)):
        out.append(f"server {server} has tools but no address")
    for server in sorted(set(m.servers) - {t["name"].split(".")[0] for t in tools}):
        out.append(f"server {server} has no tools")
    for t in tools:
        if t.get("risk_tier") not in ("T0", "T1", "T2", "T3", "T4"):
            out.append(f"tool {t['name']} has no risk tier")
        if m.tools and (lost := set(t["output_fields"]) - set(m.tools.get(t["name"], {}))):
            out.append(f"tool {t['name']} returns fields without a data class: {', '.join(sorted(lost))}")
    known = {*CORE_CLASSES, *m.data_classes}
    used = {c for part in (m.tools, m.tables) for fields in part.values() for c in fields.values()}
    used |= {k.data_class for k in m.knowledge.values()} | set(m.memories.values())
    out += [f"data class {c} is used but not explained" for c in sorted(used - known)]
    same("collection", set(m.knowledge), {p.name for p in (folder / "knowledge").glob("*") if p.is_dir()})
    agents = pack.agents()
    same("agent", set(m.agents), {a["metadata"]["name"] for a in agents})
    rules = [p.read_text() for p in (folder / "policies").glob("*.rego") if not p.stem.endswith("_test")]
    same("policy", set(m.policies), {r for text in rules for r in re.findall(r"^package (\S+)", text, re.M)})
    named = [*m.files.model_dump().values(), m.compliance.guardrails]
    out += [f"file {f} does not exist" for f in named if f and not (folder / f).exists()]
    out += [
        f"{where}: there is no agent {a}"
        for where, listed in (
            ("default_agent", [m.default_agent] if m.default_agent else []),
            ("compliance.regulated_agents", m.compliance.regulated_agents),
        )
        for a in listed
        if a not in m.agents
    ]
    if (rule := m.compliance.protected_attributes_rule) and rule not in m.policies:
        out.append(f"compliance.protected_attributes_rule: there is no policy {rule}")
    if m.planted_document and m.planted_document.collection not in m.knowledge:
        out.append("planted_document: there is no such collection")
    return out


@cache
def packs() -> dict[str, Pack]:
    """Every pack that this deployment carries."""
    return {p.name: p for p in (Pack(f.parent) for f in sorted(ROOT.glob("*/manifest.yaml")))}


@cache
def data_classes() -> frozenset[str]:
    return frozenset({*CORE_CLASSES, *(c for p in packs().values() for c in p.manifest.data_classes)})


@cache
def owner_roles() -> frozenset[str]:
    return frozenset(r for p in packs().values() for r in p.manifest.owner_roles)

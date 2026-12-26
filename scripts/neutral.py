"""No industry in the core (PACK-F03). services/, libs/ and policies/ may not import from a pack or name what a pack brings:
its agents, tools, tool servers, collections, prompts, roles, policies and data classes. The list comes from the manifests, so a new
pack is covered as soon as it exists."""

import ast
import re
import sys
from pathlib import Path

from schemas.pack import Pack, packs

CORE = ("services", "libs", "policies")
# The specification itself names these (sections 6.2 and 9.4), and stored definitions use them.
ALLOWED = {"merchant_dashboard", "clover_device", "max_per_merchant_per_day"}
# Every platform user meets these, whatever pack brings them.
SHARED = {"knowledge", "knowledge.search_knowledge", "restricted_pii"}


def modules(root: Path) -> set[str]:
    return {p.parent.name for p in root.glob("*/*/__init__.py")}


def words(pack: Pack) -> set[str]:
    m = pack.manifest
    named = {
        pack.name,
        m.default_agent or "",
        *m.agents,
        *m.servers,
        *m.knowledge,
        *m.policies,
        *m.data_classes,
        *m.owner_roles,
    }
    named |= {t["name"] for t in pack.tools()} | {t["name"].split(".")[1] for t in pack.tools()}
    named |= {p["name"] for p in pack.prompts()} | set(m.tables) | set(pack.scenarios())
    return {w for w in named if w} - SHARED


def findings(root: Path, forbidden: set[str], inside: set[str]) -> list[str]:
    pattern = re.compile(
        rf"(?<![\w-])({'|'.join(sorted(map(re.escape, forbidden), key=len, reverse=True))})s?(?![\w-])", re.I
    )
    out = []
    for path in sorted(
        p for c in CORE for p in (root / c).rglob("*") if p.suffix in (".py", ".rego", ".yaml", ".md")
    ):
        text = path.read_text()
        for number, line in enumerate(text.splitlines(), 1):
            for allowed in ALLOWED:
                line = line.replace(allowed, "")
            out += [f"{path}:{number}: names {hit[1]}" for hit in pattern.finditer(line)]
        if path.suffix != ".py":
            continue
        for node in ast.walk(ast.parse(text)):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            out += [f"{path}: imports {n}" for n in names if n.split(".")[0] in inside]
    return out


def main() -> None:
    found = findings(
        Path(), {w for n, p in packs().items() if n != "platform" for w in words(p)}, modules(Path("packs"))
    )
    if found:
        sys.exit("Industry knowledge belongs in packs/:\n" + "\n".join(found))
    print("no industry knowledge in the core")


if __name__ == "__main__":
    main()

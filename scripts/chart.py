"""Makes the Helm chart's values and files from docker-compose.yml, so that the cluster and the laptop run the same things.

    make chart             # after a change of docker-compose.yml, deploy/ or policies/
    python scripts/chart.py --check    # part of make lint: fails if the chart is older than what it is made from

Secrets appear by name only. Their values come from Vault (INFRA-F07)."""

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

CHART = Path("deploy/helm/agent-platform")
PLAIN = {"AUTH_DEV_MODE": "true"}  # the demo's sign-in without passwords; false for anything real
NOT_SECRET = re.compile(r"^(PORT_|CONFIG_SHA)")
# Ports that compose does not mention because they are not published. Everything else listens on 8000.
PORTS = {
    "postgres": [5432], "redis": [6379], "otel-collector": [4318, 4317, 8889, 13133], "opa": [8181], "prometheus": [9090],
    "alertmanager": [9093], "grafana": [3000], "litellm": [4000], "edge": [8443, 8444, 8445], "clickhouse": [8123, 9000],
    "minio": [9000], "langfuse-web": [3000], "langfuse-worker": [3030], "redpanda": [9092], "temporal": [7233], "merchant-web": [80],
    "sandbox-runner": [],
}  # fmt: skip
HTTP = {
    "otel-collector": ("/", 13133),
    "opa": ("/health", 8181),
}  # no check in compose, because the images have no shell
DISK = {"pgdata": "8Gi", "chdata": "8Gi", "miniodata": "8Gi", "redpandadata": "4Gi", "promdata": "4Gi", "redisdata": "1Gi",
        "caddydata": "1Gi", "sandbox": "1Gi"}  # fmt: skip
# The proxy of the mesh reads HTTP by itself. These speak something else, and wait for the server to speak first or not at all.
OPAQUE = {"postgres": "5432", "redis": "6379", "redpanda": "9092", "clickhouse": "9000"}
FIRST = {"postgres", "redis", "clickhouse", "minio", "redpanda", "otel-collector", "opa"}
JOBS = {"migrate", "seed"}


def number(memory: str) -> str:
    return memory.replace("m", "Mi").replace("g", "Gi")


def value(text: str, secrets: set[str]) -> str:
    """${NAME} becomes $(NAME), which Kubernetes fills in from the secret of the same pod."""

    def one(m: re.Match[str]) -> str:
        name, default = m[1], m[3] if m[2] == ":-" else ""
        if name in PLAIN:
            return PLAIN[name]
        if NOT_SECRET.match(name):
            return default or ""
        secrets.add(name)
        return f"$({name})"

    return re.sub(r"\$\{(\w+)(?:(:-|:\?)([^}]*))?\}", one, str(text)).replace("$$", "$")


def files_of(source: str) -> dict[str, str]:
    path = Path(source)
    found = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
    return {str(p.relative_to(path)) if path.is_dir() else p.name: p.read_text() for p in found}


def service(name: str, s: dict[str, Any], files: dict[str, dict[str, str]]) -> dict[str, Any]:
    secrets: set[str] = set()
    env = {k: value("" if v is None else ("true" if v is True else "false" if v is False else v), secrets)
           for k, v in (s.get("environment") or {}).items() if k != "CONFIG_SHA"}  # fmt: skip
    plain = {k: v for k, v in env.items() if v != f"$({k})"}
    volumes: list[dict[str, Any]] = []
    for v in s.get("volumes", []):
        source, target, *mode = v.split(":")
        if source.startswith("."):
            source = source.removeprefix("./")
            key = f"{name}-{len([x for x in volumes if x['kind'] == 'config'])}"
            files[key] = files_of(source)
            single = Path(source).is_file()
            volumes.append(
                {"kind": "config", "name": key, "path": target}
                | ({"file": Path(source).name} if single else {})
            )
        else:
            volumes.append({"kind": "disk", "name": source, "path": target, "readOnly": mode == ["ro"]})
    volumes += [
        {"kind": "memory", "name": f"tmp{i}", "path": t.split(":")[0], "size": "128Mi"}
        for i, t in enumerate(s.get("tmpfs", []))
    ]
    for c in s.get("configs", []):
        secret = c["source"].upper()
        secrets.add(secret)
        volumes.append({"kind": "secret", "name": secret, "path": c["target"]})
    test = (s.get("healthcheck") or {}).get("test")
    if name in HTTP:
        path, port = HTTP[name]
        probe: dict[str, Any] | None = {"http": {"path": path, "port": port}}
    elif (
        test
        and (m := re.search(r"https?://127\.0\.0\.1(?::(\d+))?(/[^' ]*)", " ".join(test)))
        and name != "edge"
    ):
        probe = {"http": {"path": m[2], "port": int(m[1] or 80)}}
    elif test:
        run = ["sh", "-c", test[1]] if test[0] == "CMD-SHELL" else test[1:]
        probe = {"exec": [x.replace("$$", "$") for x in run]}
    else:
        probe = None
    networks = s.get("networks") or ["default"]
    out: dict[str, Any] = {
        "image": s.get("image", "agent-platform:dev"),
        "command": s.get("entrypoint"),
        "args": s.get("command"),
        "env": plain,
        "secrets": sorted(secrets),
        "ports": PORTS.get(name, [8000]),
        "probe": probe,
        "memory": number(s["mem_limit"]),
        "volumes": volumes,
        "networks": ["none"] if s.get("network_mode") == "none" else sorted(networks),
        "wave": 0 if name in FIRST else 1 if name in JOBS else 2,
        "opaquePorts": OPAQUE.get(name),
        "dropCapabilities": bool(s.get("cap_drop")),
        "addCapabilities": s.get("cap_add"),
        "readOnlyRoot": s.get("read_only"),
        "runAsRoot": s.get("user") == "root" or None,
        "aliases": (networks.get("web") or {}).get("aliases") if isinstance(networks, dict) else None,
    }
    return {k: v for k, v in out.items() if v not in (None, [], {}, "")}


def make(folder: Path) -> None:
    compose = yaml.safe_load(Path("docker-compose.yml").read_text())
    files: dict[str, dict[str, str]] = {}
    services = {n: service(n, s, files) for n, s in compose["services"].items() if n not in JOBS}
    jobs = {n: service(n, s, files) for n, s in compose["services"].items() if n in JOBS}
    disks = {v: DISK[v] for v in compose["volumes"]}
    head = "# Made by scripts/chart.py from docker-compose.yml. Change that file, then run: make chart\n"
    values = {"services": services, "jobs": jobs, "disks": disks}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "generated.yaml").write_text(head + yaml.safe_dump(values, sort_keys=False, width=140))
    shutil.rmtree(folder / "files", ignore_errors=True)
    (folder / "files").mkdir()
    for key, content in files.items():
        # One JSON file per volume: Helm cannot read a folder tree with names like these any other way.
        (folder / "files" / f"{key}.json").write_text(json.dumps(content, indent=1) + "\n")


def main() -> None:
    if "--check" not in sys.argv:
        return make(CHART)
    with tempfile.TemporaryDirectory() as made:
        make(Path(made))
        for part in ["generated.yaml", *(f"files/{p.name}" for p in (Path(made) / "files").iterdir())]:
            old = CHART / part
            if not old.exists() or old.read_text() != (Path(made) / part).read_text():
                sys.exit(f"{old} is older than docker-compose.yml or the files it uses; run: make chart")


if __name__ == "__main__":
    main()

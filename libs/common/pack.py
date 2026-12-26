"""Pack vocabulary: topics, isolation rules and system-of-record facts, from packs/*/memory.yaml."""

import re
from functools import cache
from pathlib import Path
from typing import Any

import yaml


class Vocabulary:
    def __init__(self, files: list[dict[str, Any]]) -> None:
        def merged(key: str) -> dict[str, Any]:
            return {k: v for f in files for k, v in f.get(key, {}).items()}

        self._topics = {k: re.compile(v, re.I) for k, v in merged("topics").items()}
        self._records = {k: re.compile(v, re.I) for k, v in merged("system_of_record").items()}
        self._isolation, self._tools = merged("isolation"), merged("tool_topics")
        self.names = set(self._topics)
        self.notes = {k: set(v) for k, v in merged("notes").items()}
        self.passing = [t for f in files for t in f.get("passing", [])]
        self.private = {t for f in files for t in f.get("private_topics", [])}

    def topics(self, text: str) -> set[str]:
        return {name for name, pattern in self._topics.items() if pattern.search(text)}

    def system_of_record(self, text: str) -> str | None:
        return next((name for name, pattern in self._records.items() if pattern.search(text)), None)

    def forbidden(self, rules: list[str]) -> set[str]:
        """Topics a branch must not see. An unknown rule is an error, not an empty rule."""
        return {topic for rule in rules for topic in self._isolation[rule]}

    def tool_topic(self, tool: str) -> str | None:
        topic: str | None = self._tools.get(tool.replace("__", ".").split(".")[0])
        return topic

    def without(self, text: str, forbidden: set[str]) -> str:
        """Drop the sentences that touch a forbidden topic."""
        return " ".join(s for s in sentences(text) if not self.topics(s) & forbidden)


def sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]


@cache
def vocabulary() -> Vocabulary:
    return Vocabulary([yaml.safe_load(p.read_text()) for p in sorted(Path("packs").glob("*/memory.yaml"))])


@cache
def glossary() -> dict[str, str]:
    files = [yaml.safe_load(p.read_text()) for p in sorted(Path("packs").glob("*/glossary.yaml"))]
    return {str(term): str(meaning) for f in files for term, meaning in f.items()}

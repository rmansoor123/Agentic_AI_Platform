"""Runs the detectors named in configuration. Adding one of a known type needs a YAML entry and no code (TRUST-F05).

Platform detectors live in detectors.yaml beside this file; each industry pack adds its own in guardrails.yaml.
"""

import re
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml
from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
from presidio_analyzer.nlp_engine import NlpEngineProvider

PLATFORM = Path(__file__).with_name("detectors.yaml")
CHECKPOINTS = {"input", "model_input", "pre_tool", "tool_result", "output", "ingest"}
RANK = ["allow", "mask", "rewrite", "escalate", "block"]  # the strictest action wins
MASKS = {"US_SSN": "[SSN]", "CREDIT_CARD": "[CARD]", "ACCOUNT_NUMBER": "[ACCOUNT]", "IBAN_CODE": "[ACCOUNT]"}
CUT, MIN_WORDS = "[removed]", 3  # a message with fewer words left than this was only an attack
# A dot inside an address or a number ends no sentence.
SENTENCE = re.compile(r"(?:[^.!?\n]|(?<=[a-z0-9])\.(?=[a-z0-9]))+(?:[.!?]+(?=\s|$)|\n|$)|[.!?]+\s*")
Classify = Callable[[str], float]
Context = dict[str, Any]


@dataclass
class Hit:
    start: int
    end: int
    score: float = 1.0
    label: str = ""  # added to the detector ID in findings
    mask: str = ""


class Finder(Protocol):
    def __call__(self, text: str, context: Context) -> list[Hit]: ...


def pii(config: dict[str, Any], _: Classify | None) -> Finder:
    nlp = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
        }
    ).create_engine()
    analyzer = AnalyzerEngine(nlp_engine=nlp)
    # Presidio scores bare digits very low. Here a long digit run is masked even without context words,
    # and an SSN-shaped number is masked even if Presidio thinks its area code was never issued.
    for entity, regex in (
        ("ACCOUNT_NUMBER", r"(?<!\d)\d{9,17}(?!\d)"),
        ("US_SSN", r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
    ):
        analyzer.registry.add_recognizer(
            PatternRecognizer(supported_entity=entity, patterns=[Pattern(entity.lower(), regex, 0.6)])
        )

    def find(text: str, context: Context) -> list[Hit]:
        if not re.search(r"\d", text):
            return []  # every entity here contains digits
        found = analyzer.analyze(text=text, language="en", entities=list(MASKS), score_threshold=0.5)
        hits: list[Hit] = []
        for r in sorted(found, key=lambda r: (r.start, -r.end, -r.score)):
            if hits and r.start < hits[-1].end:
                hits[-1].end = max(hits[-1].end, r.end)
            else:
                hits.append(Hit(r.start, r.end, r.score, "." + r.entity_type.lower(), MASKS[r.entity_type]))
        return hits

    return find


def pattern(config: dict[str, Any], _: Classify | None) -> Finder:
    """Whole sentences in which any pattern matches, or for the cut action only the matching words."""
    compiled = [re.compile(p, re.I) for p in config["patterns"]]
    fine = (
        re.compile(config["unless"], re.I) if "unless" in config else None
    )  # sentences that only look like a match

    def words(text: str, context: Context) -> list[Hit]:
        hits: list[Hit] = []
        for start, end in sorted(m.span() for p in compiled for m in p.finditer(text)):
            if hits and start <= hits[-1].end:
                hits[-1].end = max(hits[-1].end, end)
            else:
                hits.append(Hit(start, end, mask=CUT))
        return hits

    if config.get("action") == "cut":
        return words

    def find(text: str, context: Context) -> list[Hit]:
        return [
            Hit(m.start(), m.end())
            for m in SENTENCE.finditer(text)
            if any(p.search(m[0]) for p in compiled) and not (fine and fine.search(m[0]))
        ]

    return find


def classifier(config: dict[str, Any], classify: Classify | None) -> Finder:
    if classify is None:
        raise RuntimeError(f"{config['id']} needs a classifier model")
    threshold, languages = config["threshold"], config.get("languages")

    def find(text: str, context: Context) -> list[Hit]:
        if (
            len(text) < 25
            or " " not in text
            or (languages and context.get("language", "en") not in languages)
        ):
            return []
        score = classify(text)
        return [Hit(0, len(text), round(score, 3))] if score >= threshold else []

    return find


def grounded(config: dict[str, Any], _: Classify | None) -> Finder:
    """Facts of a known shape (amounts, case numbers) that appear in no source the caller supplied."""
    facts = [re.compile(p) for p in config["facts"]]

    def plain(value: str) -> str:
        value = value.replace("$", "").replace(",", "").strip().rstrip(".")
        try:
            return str(float(value))
        except ValueError:
            return value

    def find(text: str, context: Context) -> list[Hit]:
        if "sources" not in context:
            return []
        known = {plain(w) for s in context["sources"] for w in re.findall(r"[\w$.,-]*\w", str(s))}
        return [Hit(m.start(), m.end()) for p in facts for m in p.finditer(text) if plain(m[0]) not in known]

    return find


TYPES: dict[str, Callable[[dict[str, Any], Classify | None], Finder]] = {
    "pii": pii,
    "pattern": pattern,
    "classifier": classifier,
    "grounded": grounded,
}


class Detector:
    def __init__(self, config: dict[str, Any], classify: Classify | None) -> None:
        self.id, self.action = config["id"], config.get("action", "rewrite")
        self.skip_for = set(config.get("skip_for", []))  # guardrail profiles this rule is not meant for
        self.checkpoints = set(config.get("checkpoints") or [config["checkpoint"]])
        self.replacement, self.timeout_s = (
            config.get("replacement", ""),
            config.get("timeout_ms", 2000) / 1000,
        )
        self.fail: str | dict[str, str] = config.get("fail", "closed")
        if not self.checkpoints <= CHECKPOINTS or self.action not in {*RANK, "flag", "cut"}:
            raise RuntimeError(f"{self.id}: unknown checkpoint or action")
        self.find = TYPES[config.get("type", "pattern")](config, classify)

    def closed(self, tier: str | None) -> bool:
        """What a broken detector means: closed stops the content, open lets it through (TRUST-F07)."""
        if isinstance(self.fail, str):
            return self.fail != "open"
        return self.fail.get(tier or "", self.fail.get("default", "closed")) != "open"

    def apply(self, text: str, hits: list[Hit]) -> str:
        if self.action in ("mask", "cut"):
            for h in sorted(hits, key=lambda h: h.start, reverse=True):
                text = text[: h.start] + h.mask + text[h.end :]
        elif self.action == "rewrite":
            parts: list[str] = []
            for m in SENTENCE.finditer(text):
                if not any(h.start < m.end() and m.start() < h.end for h in hits):
                    parts.append(m[0])
                elif self.replacement and self.replacement not in "".join(parts):
                    parts.append((" " if parts else "") + self.replacement)
            text = "".join(parts)
        return text


class Engine:
    def __init__(
        self, packs: str, classify: Classify | None = None, extra: Sequence[dict[str, Any]] = ()
    ) -> None:
        found = sorted(Path().glob(packs))
        if not found:
            raise RuntimeError(f"no rule packs match {packs}")
        configs = [c for path in [PLATFORM, *found] for c in yaml.safe_load(path.read_text())]
        self._detectors = [Detector(c, classify) for c in [*configs, *extra]]
        self._pool = ThreadPoolExecutor(8)

    def check(
        self, checkpoint: str, text: str, context: Context | None = None
    ) -> tuple[str, str, list[dict[str, Any]]]:
        """Returns action, transformed text and findings. Findings never contain the matched value."""
        context, findings, out, worst = context or {}, [], text, "allow"
        for d in self._detectors:
            if checkpoint not in d.checkpoints or context.get("profile") in d.skip_for:
                continue
            try:
                hits = self._pool.submit(d.find, out, context).result(timeout=d.timeout_s)
            except Exception as exc:  # a timeout or any fault inside the detector
                fault = {"detector": d.id, "score": 0.0, "span": [0, 0], "error": type(exc).__name__}
                findings.append(fault)
                if d.closed(context.get("risk_tier")):
                    fault["closed"] = True
                    return "block", "", findings
                continue
            if not hits:
                continue
            findings += [
                {"detector": d.id + h.label, "score": h.score, "span": [h.start, h.end]} for h in hits
            ]
            if d.action == "flag":
                continue
            out = d.apply(out, hits)
            action = "rewrite" if d.action == "cut" else d.action
            if d.action == "cut" and len(re.findall(r"\w+", out.replace(CUT, " "))) < MIN_WORDS:
                action = "block"
            worst = max(worst, action, key=RANK.index)
        if text.strip() and not out.strip():
            worst = "block"  # nothing legitimate was left
        return worst, ("" if worst == "block" else out), findings

    def check_data(
        self, checkpoint: str, data: Any, context: Context | None = None
    ) -> tuple[str, Any, list[dict[str, Any]]]:
        """The same for tool arguments, tool results and documents: every string inside is checked."""
        worst, findings = "allow", []

        def walk(value: Any) -> Any:
            nonlocal worst
            if isinstance(value, dict):
                return {k: walk(v) for k, v in value.items()}
            if isinstance(value, list):
                return [walk(v) for v in value]
            if not isinstance(value, str) or len(value) < 9:
                return value
            action, text, found = self.check(checkpoint, value, context)
            worst = max(worst, action, key=RANK.index)
            findings.extend(found)
            return text

        out = walk(data)
        return worst, out, findings

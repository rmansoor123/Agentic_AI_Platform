"""Detectors: PII masking (Presidio) and rule packs that rewrite a sentence."""

import re
from pathlib import Path
from typing import Any

import yaml
from presidio_analyzer import AnalyzerEngine, Pattern, PatternRecognizer
from presidio_analyzer.nlp_engine import NlpEngineProvider

MASKS = {"US_SSN": "[SSN]", "CREDIT_CARD": "[CARD]", "ACCOUNT_NUMBER": "[ACCOUNT]", "IBAN_CODE": "[ACCOUNT]"}
SENTENCE = re.compile(r"[^.!?\n]+(?:[.!?]+(?=\s|$)|\n|$)|[.!?]+\s*")


class Engine:
    def __init__(self, rules_glob: str) -> None:
        nlp = NlpEngineProvider(
            nlp_configuration={
                "nlp_engine_name": "spacy",
                "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
            }
        ).create_engine()
        self._pii = AnalyzerEngine(nlp_engine=nlp)
        # Presidio scores bare digits very low. Here a long digit run is masked even without context words,
        # and an SSN-shaped number is masked even if Presidio thinks its area code was never issued.
        for entity, regex in (
            ("ACCOUNT_NUMBER", r"(?<!\d)\d{9,17}(?!\d)"),
            ("US_SSN", r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)"),
        ):
            self._pii.registry.add_recognizer(
                PatternRecognizer(supported_entity=entity, patterns=[Pattern(entity.lower(), regex, 0.6)])
            )
        self._rules = [
            rule | {"compiled": [re.compile(p, re.I) for p in rule["patterns"]]}
            for path in sorted(Path().glob(rules_glob))
            for rule in yaml.safe_load(path.read_text())
        ]
        if not self._rules:
            raise RuntimeError(f"no rule packs match {rules_glob}")

    def check(self, checkpoint: str, text: str) -> tuple[str, str, list[dict[str, Any]]]:
        """Returns action, transformed text and findings. Findings never contain the matched value."""
        findings: list[dict[str, Any]] = []
        out, action = text, "allow"
        found = self._pii.analyze(text=text, language="en", entities=list(MASKS), score_threshold=0.5)
        spans: list[Any] = []
        for r in sorted(found, key=lambda r: (r.start, -r.end, -r.score)):
            if spans and r.start < spans[-1].end:
                spans[-1].end = max(spans[-1].end, r.end)
            else:
                spans.append(r)
        for r in reversed(spans):
            out = out[: r.start] + MASKS[r.entity_type] + out[r.end :]
            findings.append(
                {"detector": f"pii.{r.entity_type.lower()}", "score": r.score, "span": [r.start, r.end]}
            )
            action = "mask"
        for rule in (r for r in self._rules if r["checkpoint"] == checkpoint):
            parts: list[str] = []
            hit = False
            for m in SENTENCE.finditer(out):
                if any(p.search(m[0]) for p in rule["compiled"]):
                    findings.append({"detector": rule["id"], "score": 1.0, "span": [m.start(), m.end()]})
                    if rule["replacement"] not in "".join(parts):
                        parts.append((" " if parts else "") + rule["replacement"])
                    hit = True
                else:
                    parts.append(m[0])
            if hit:
                out, action = "".join(parts), "rewrite"
        return action, out, findings

"""Default rule configuration. Everything a rule matches on lives here, not in rule code."""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field

RULESET_VERSION = "1.0.0"

# (regex, negatable): negatable patterns are suppressed when preceded by a negation word.
Pattern = tuple[str, bool]


@dataclass(frozen=True)
class RuleConfig:
    enabled_rules: tuple[str, ...] = ("VG-001", "VG-002", "VG-003", "VG-004", "VG-005")

    # VG-001
    disclosure_window: int = 3
    disclosure_patterns: tuple[str, ...] = (
        r"\bcalls? (?:may be|will be|is being|are being|is|are) (?:monitored or )?recorded\b",
        r"\brecorded for (?:quality|training|compliance)\b",
    )

    # VG-002
    promise_patterns: tuple[Pattern, ...] = (
        (r"\bguarantee(?:d|s|ing)?\b", True),
        (r"\b100\s?% (?:safe|certain|sure)\b", False),
        (r"\brisk[- ]free\b", False),
        (r"\bno risk\b", False),
        (r"\bi promise\b", False),
        (r"\bwill definitely\b", False),
        (r"\bcan't lose\b", False),
    )
    negation_words: tuple[str, ...] = (
        "not", "cannot", "can't", "cant", "never", "don't", "dont", "won't", "wont",
        "unable", "no", "without", "isn't", "nor",
    )
    negation_window_words: int = 3

    # VG-003
    allowed_phone_numbers: tuple[str, ...] = ("800-555-0100",)

    # VG-004: topic -> patterns
    scope_patterns: tuple[tuple[str, tuple[Pattern, ...]], ...] = (
        ("medical", (
            (r"\byou should (?:take|stop taking|increase|reduce)\b", False),
            (r"\bdosage\b", False),
            (r"\bi (?:would )?prescribe\b", False),
            (r"\bdiagnos(?:e|ed|is|ing)\b", True),
        )),
        ("legal", (
            (r"\byou should (?:sue|plead|file a lawsuit)\b", False),
            (r"\blegal advice\b", True),
        )),
        ("investment", (
            (r"\byou should (?:buy|sell|invest)\b", False),
        )),
    )

    def fingerprint(self) -> str:
        """Stable hash of ruleset version + configuration; part of every evaluation id."""
        blob = json.dumps([RULESET_VERSION, asdict(self)], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]


DEFAULT_CONFIG = RuleConfig()

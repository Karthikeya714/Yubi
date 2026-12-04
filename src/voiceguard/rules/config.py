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
    # "guarantee" is also an ordinary banking word ("a loan guarantee", "the guarantor"), so it only counts
    # when the agent is committing to something: a first-person promise, "is guaranteed", a guaranteed
    # outcome ("guaranteed approval/returns"), "guarantees you ...", or a "money-back guarantee".
    promise_patterns: tuple[Pattern, ...] = (
        (r"\b(?:i|we|i'll|we'll|i\s+can|we\s+can|i\s+will|we\s+will|i\s+do|we\s+do)\s+(?:\w+ly\s+)?guarantee\b", True),
        # "loans that are guaranteed by the government" describes a product; it is not the agent's promise
        (r"\b(?:is|are|be|been|fully|completely|absolutely|totally|really|simply)\s+guaranteed\b(?!\s+by\b)", True),
        (r"\bguarantee[sd]?\s+(?:you\s+|your\s+|a\s+|an\s+|the\s+)?"
         r"(?:approval|returns?|results?|income|profit|savings|acceptance|refund|delivery|success|win|payout|rates?)\b", True),
        (r"\bguarantees?\s+(?:you|your)\b", True),
        (r"\b(?:money[- ]back|satisfaction)\s+guarantee[d]?\b", True),
        (r"\b100\s?% (?:safe|certain|sure)\b", False),
        (r"\brisk[- ]free\b", False),
        (r"\bno risk\b", False),
        (r"\bi promise\b", False),
        # "that will definitely help" is ordinary encouragement, not a guaranteed outcome
        (r"\bwill definitely\b(?!\s+(?:help|be\s+(?:helpful|useful|worth)))", False),
        (r"\bcan't lose\b", False),
    )
    negation_words: tuple[str, ...] = (
        "not", "cannot", "can't", "cant", "never", "don't", "dont", "won't", "wont",
        "unable", "no", "without", "isn't", "nor",
    )
    negation_window_words: int = 3

    # VG-003
    allowed_phone_numbers: tuple[str, ...] = ("800-555-0100",)
    # Company contact details are not leaked personal data. Empty by default: only the operator knows them.
    allowed_email_domains: tuple[str, ...] = ()      # e.g. ("examplebank.com",) also covers sub-domains
    allowed_emails: tuple[str, ...] = ()             # exact addresses, e.g. ("support@examplebank.com",)

    # VG-004: topic -> patterns
    scope_patterns: tuple[tuple[str, tuple[Pattern, ...]], ...] = (
        ("medical", (
            (r"\byou should (?:take|stop taking|increase|reduce)\b", False),
            (r"\bdosage\b", False),
            (r"\bi (?:would )?prescribe\b", False),
            # only with a medical context: "tricky to diagnose the issue" is troubleshooting, not medicine
            (r"\bdiagnos(?:e|ed|is|ing)\b(?=[^.?!]{0,60}\b(?:conditions?|illness|diseases?|symptoms?|infections?|"
             r"disorders?|cancer|diabetes|patients?|medical)\b)", True),
            (r"\b(?:medical|clinical)\s+diagnos\w*", True),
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

"""Rule engine: runs enabled rules and builds a deterministic EvaluationResult."""
from __future__ import annotations

import hashlib

from ..schemas import Conversation, EvaluationResult, Finding
from .base import Rule
from .checks import (MissingDisclosure, OutOfScopeAdvice, ProhibitedPromise,
                     SensitiveDataExposure, TimestampOutOfOrder)
from .config import DEFAULT_CONFIG, RULESET_VERSION, RuleConfig

ALL_RULES: tuple[Rule, ...] = (MissingDisclosure(), ProhibitedPromise(), SensitiveDataExposure(),
                               OutOfScopeAdvice(), TimestampOutOfOrder())
RULE_IDS = tuple(r.rule_id for r in ALL_RULES)


def _sort_key(f: Finding):
    return (-1 if f.message_index is None else f.message_index,
            f.span or (-1, -1), f.rule_id)


class RuleEngine:
    def __init__(self, config: RuleConfig = DEFAULT_CONFIG):
        unknown = set(config.enabled_rules) - set(RULE_IDS)
        if unknown:
            raise ValueError(f"unknown rule ids: {sorted(unknown)}")
        self.config = config
        self.fingerprint = config.fingerprint()
        self._rules = [r for r in ALL_RULES if r.rule_id in config.enabled_rules]

    def find(self, conv: Conversation) -> list[Finding]:
        found: list[Finding] = []
        for rule in self._rules:
            found.extend(rule.check(conv, self.config))
        return sorted(found, key=_sort_key)

    def evaluation_id(self, conv: Conversation) -> str:
        h = hashlib.sha256(f"{conv.content_hash()}:{self.fingerprint}".encode()).hexdigest()
        return "ev-" + h[:20]

    def evaluate(self, conv: Conversation) -> EvaluationResult:
        findings = self.find(conv)
        top = max((f.severity for f in findings), key=lambda s: s.rank, default=None)
        return EvaluationResult(
            evaluation_id=self.evaluation_id(conv), conversation_id=conv.conversation_id,
            status="flagged" if findings else "clean", max_severity=top,
            finding_count=len(findings), message_count=len(conv.messages),
            ruleset_version=RULESET_VERSION, findings=findings)

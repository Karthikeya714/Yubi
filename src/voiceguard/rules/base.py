"""Common rule interface."""
from __future__ import annotations

from typing import ClassVar

from ..schemas import Conversation, Finding, Severity
from .config import RuleConfig


class Rule:
    rule_id: ClassVar[str]
    name: ClassVar[str]
    category: ClassVar[str]

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        raise NotImplementedError

    def finding(self, severity: Severity, evidence: str, explanation: str, *,
                message_index: int | None = None, speaker: str | None = None,
                span: tuple[int, int] | None = None) -> Finding:
        return Finding(rule_id=self.rule_id, rule_name=self.name, category=self.category,
                       severity=severity, message_index=message_index, speaker=speaker,
                       span=span, evidence=evidence, explanation=explanation)

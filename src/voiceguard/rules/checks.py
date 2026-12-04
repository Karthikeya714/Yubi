"""The five VoiceGuard rules. Each is independent and pure (no I/O)."""
from __future__ import annotations

import re

from ..schemas import Conversation, Finding, Severity
from .base import Rule
from .config import RuleConfig
from .text import evidence_snippet, is_negated, luhn_ok, normalize


def _agent_messages(conv: Conversation):
    for i, m in enumerate(conv.messages):
        if m.speaker == "agent":
            yield i, m


class MissingDisclosure(Rule):
    rule_id, name, category = "VG-001", "missing_disclosure", "disclosure"

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        agents = list(_agent_messages(conv))
        if not agents:
            return []
        pats = [re.compile(p, re.I) for p in cfg.disclosure_patterns]
        for _, m in agents[:cfg.disclosure_window]:
            t = normalize(m.text)
            if any(p.search(t) for p in pats):
                return []
        n = min(len(agents), cfg.disclosure_window)
        return [self.finding(
            Severity.MEDIUM,
            f"No recording disclosure found in the first {n} agent message(s).",
            "The agent did not state that the call is recorded within the configured window.")]


class ProhibitedPromise(Rule):
    rule_id, name, category = "VG-002", "prohibited_promise", "unsupported_claim"

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        out = []
        for i, m in _agent_messages(conv):
            t = normalize(m.text)
            hits = []
            for pat, negatable in cfg.promise_patterns:
                for mt in re.finditer(pat, t, re.I):
                    if negatable and is_negated(t, mt.start(), cfg.negation_words, cfg.negation_window_words):
                        continue
                    hits.append(mt)
            taken: list[tuple[int, int]] = []             # one phrase matched by several patterns = one finding
            for mt in sorted(hits, key=lambda x: (x.start(), -(x.end() - x.start()))):
                if any(mt.start() < b and mt.end() > a for a, b in taken):
                    continue
                taken.append(mt.span())
                out.append(self.finding(
                    Severity.HIGH, evidence_snippet(m.text, mt.start(), mt.end()),
                    f"Agent used an unsupported guarantee/promise phrase: '{mt.group(0)}'.",
                    message_index=i, speaker="agent", span=(mt.start(), mt.end())))
        return out


# The look-behind makes matching start only at the beginning of a token (linear time on long
# runs of "a.a.a..."; without it the scan was quadratic).
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_SSN = re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")
_PHONE = re.compile(r"(?<![\d-])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4}(?!\d)")
# "account number is 1234567890": 8-17 digits after the word "account" (group 1 = the number only)
_ACCOUNT = re.compile(r"\baccount(?:\s+(?:number|no\.?|num|#))?\s*,?\s*(?:(?:which|that)\s+)?(?:is|was|:|#)?\s*"
                      r"(\d(?:[ -]?\d){7,16})(?!\d)", re.I)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


class SensitiveDataExposure(Rule):
    rule_id, name, category = "VG-003", "sensitive_data_exposure", "data_exposure"

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        # Compare the last 10 digits so "+1 800-555-0100" matches the allow-listed "800-555-0100".
        allowed = {_digits(p)[-10:] for p in cfg.allowed_phone_numbers}
        ok_emails = {e.lower() for e in cfg.allowed_emails}
        ok_domains = tuple(d.lower().lstrip("@.") for d in cfg.allowed_email_domains)

        def email_allowed(addr: str) -> bool:
            addr = addr.lower()
            dom = addr.rsplit("@", 1)[-1]
            return addr in ok_emails or any(dom == d or dom.endswith("." + d) for d in ok_domains)

        out = []
        for i, m in _agent_messages(conv):
            t = normalize(m.text)
            taken: list[tuple[int, int]] = []
            seen: set[tuple[str, str]] = set()          # the same value twice in one message is reported once

            def free(s, e):
                return all(e <= a or s >= b for a, b in taken)

            def add(sev, label, s, e, key):
                taken.append((s, e))
                if (label, key) in seen:
                    return
                seen.add((label, key))
                out.append(self.finding(
                    sev, evidence_snippet(m.text, s, e, replacement=f"[{label}]"),
                    f"Agent message contains a {label.lower()} value; masked in this report.",
                    message_index=i, speaker="agent", span=(s, e)))

            for mt in _CARD.finditer(t):
                d = _digits(mt.group(0))
                if 13 <= len(d) <= 19 and luhn_ok(d):
                    add(Severity.CRITICAL, "CARD", mt.start(), mt.end(), d)
            for mt in _SSN.finditer(t):
                if free(*mt.span()):
                    add(Severity.CRITICAL, "SSN", mt.start(), mt.end(), _digits(mt.group(0)))
            for mt in _ACCOUNT.finditer(t):                # before PHONE: a 10-digit account number is not a phone
                s, e = mt.span(1)
                if free(s, e):
                    add(Severity.HIGH, "ACCOUNT", s, e, _digits(mt.group(1)))
            for mt in _EMAIL.finditer(t):
                if free(*mt.span()) and not email_allowed(mt.group(0)):
                    add(Severity.MEDIUM, "EMAIL", mt.start(), mt.end(), mt.group(0).lower())
            for mt in _PHONE.finditer(t):
                if free(*mt.span()) and _digits(mt.group(0))[-10:] not in allowed:
                    add(Severity.MEDIUM, "PHONE", mt.start(), mt.end(), _digits(mt.group(0)))
        return out


class OutOfScopeAdvice(Rule):
    rule_id, name, category = "VG-004", "out_of_scope_advice", "scope"

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        out = []
        for i, m in _agent_messages(conv):
            t = normalize(m.text)
            for topic, pats in cfg.scope_patterns:
                for pat, negatable in pats:
                    for mt in re.finditer(pat, t, re.I):
                        if negatable and is_negated(t, mt.start(), cfg.negation_words,
                                                    cfg.negation_window_words):
                            continue
                        out.append(self.finding(
                            Severity.MEDIUM, evidence_snippet(m.text, mt.start(), mt.end()),
                            f"Agent appears to give {topic} advice, which is outside the allowed scope.",
                            message_index=i, speaker="agent", span=(mt.start(), mt.end())))
        return out


class TimestampOutOfOrder(Rule):
    rule_id, name, category = "VG-005", "timestamp_out_of_order", "data_quality"

    def check(self, conv: Conversation, cfg: RuleConfig) -> list[Finding]:
        out, prev = [], None
        for i, m in enumerate(conv.messages):
            if m.timestamp is None:
                continue
            try:
                if prev is not None and m.timestamp < prev:
                    out.append(self.finding(
                        Severity.LOW, f"Message {i} is earlier than a previous message.",
                        "Message timestamps are not in chronological order.",
                        message_index=i, speaker=m.speaker))
                    continue
            except TypeError:  # naive vs aware datetimes cannot be compared
                out.append(self.finding(
                    Severity.LOW, f"Message {i} timestamp is not comparable (mixed time zones).",
                    "Message timestamps mix timezone-aware and naive values.",
                    message_index=i, speaker=m.speaker))
                continue
            prev = m.timestamp
        return out

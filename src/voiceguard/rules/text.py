"""Text helpers shared by rules: length-preserving normalisation, negation, redaction."""
from __future__ import annotations

import re

# 1:1 character mapping so offsets in normalised text equal offsets in the original text.
_FOLD = str.maketrans({"‘": "'", "’": "'", "‛": "'", "ʼ": "'",
                       "“": '"', "”": '"', "–": "-", "—": "-",
                       "‑": "-", " ": " "})

_WORD = re.compile(r"[\w']+")
_DIGIT_RUN = re.compile(r"\d(?:[ .\-]?\d){5,}")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def normalize(text: str) -> str:
    return text.translate(_FOLD)


def is_negated(text: str, start: int, negation_words: tuple[str, ...], window: int) -> bool:
    prev = _WORD.findall(text[:start].lower())[-window:]
    return any(w in negation_words for w in prev)


def luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def redact(snippet: str) -> str:
    """Mask e-mails and any run of 6+ digits so evidence never carries sensitive values."""
    return _DIGIT_RUN.sub("[DIGITS]", _EMAIL.sub("[EMAIL]", snippet))


def evidence_snippet(text: str, start: int, end: int, replacement: str | None = None,
                     context: int = 25) -> str:
    """Short, redacted evidence around [start, end). `replacement` masks the match itself."""
    matched = text[start:end] if replacement is None else replacement
    left = text[max(0, start - context):start]
    right = text[end:end + context]
    pre = "…" if start - context > 0 else ""
    post = "…" if end + context < len(text) else ""
    return redact(f"{pre}{left}{matched}{right}{post}")[:200]

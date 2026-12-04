"""Text helpers shared by rules: length-preserving normalisation, negation, redaction."""
from __future__ import annotations

import re

# 1:1 character mapping so offsets in normalised text equal offsets in the original text.
_FOLD = str.maketrans({"‘": "'", "’": "'", "‛": "'", "ʼ": "'",
                       "“": '"', "”": '"', "–": "-", "—": "-",
                       "‑": "-", " ": " "})

_WORD = re.compile(r"[\w']+")
# Any 6+ digits separated by at most two non-digit characters (covers " ", "-", "/", "_", ", " ...).
_DIGIT_RUN = re.compile(r"\d(?:\D{0,2}\d){5,}")
# Any whitespace-delimited token containing "@": also catches e-mails cut off by the snippet window.
_AT_TOKEN = re.compile(r"\S*@\S*")
_WS = re.compile(r"\s")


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
    return _DIGIT_RUN.sub("[DIGITS]", _AT_TOKEN.sub("[EMAIL]", snippet))


def evidence_snippet(text: str, start: int, end: int, replacement: str | None = None,
                     context: int = 25) -> str:
    """Short, redacted evidence around [start, end). `replacement` masks the match itself.

    Context is trimmed to whole whitespace-delimited words, so a sensitive token (e-mail,
    number) is either fully inside the snippet, where redact() masks it, or fully outside it.
    """
    matched = text[start:end] if replacement is None else replacement
    lo, hi = max(0, start - context), min(len(text), end + context)
    left, right = text[lo:start], text[end:hi]
    if lo > 0 and not text[lo - 1].isspace():                  # window starts mid-word: drop it
        m = _WS.search(left)
        left = left[m.end():] if m else ""
    if hi < len(text) and not text[hi].isspace():              # window ends mid-word: drop it
        ws = list(_WS.finditer(right))
        right = right[:ws[-1].start()] if ws else ""
    pre = "…" if lo > 0 else ""
    post = "…" if hi < len(text) else ""
    return redact(f"{pre}{left}{matched}{right}{post}")[:200]

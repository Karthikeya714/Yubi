"""Turn raw (untrusted) data into validated models with safe, content-free errors."""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from pydantic import ValidationError

from .schemas import MAX_BATCH_SIZE, Conversation, ErrorBody, ErrorDetail

_MAX_LOC = 80


class ValidationFailure(Exception):
    """Raised for invalid input. Carries a safe ErrorBody (never input values)."""

    def __init__(self, error: ErrorBody):
        super().__init__(error.message)
        self.error = error


def _safe_loc(loc: tuple) -> str:
    return ".".join(str(p) for p in loc)[:_MAX_LOC] or "<root>"


def _safe_error(code: str, message: str, details: list[ErrorDetail] | None = None) -> ErrorBody:
    return ErrorBody(code=code, message=message, details=details or [])


def parse_conversation(raw: Any) -> Conversation:
    """Validate one raw conversation. Raises ValidationFailure; never leaks input text."""
    if not isinstance(raw, dict):
        raise ValidationFailure(_safe_error("invalid_record", "Conversation must be a JSON object."))
    try:
        return Conversation.model_validate(raw)
    except ValidationError as exc:
        # Deliberately drop pydantic's `input` and `ctx` fields: they can contain transcript text.
        details = [
            ErrorDetail(loc=_safe_loc(e["loc"]), msg=str(e["msg"])[:200], type=e["type"])
            for e in exc.errors()[:20]
        ]
        raise ValidationFailure(
            _safe_error("validation_error", "Conversation failed validation.", details)
        ) from None


def parse_batch_payload(payload: Any) -> list[Any]:
    """Accept a list of records or {"conversations": [...]}; enforce the batch size limit."""
    items = payload.get("conversations") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise ValidationFailure(_safe_error(
            "invalid_batch", "Batch must be a JSON array or an object with a 'conversations' array."))
    if not items:
        raise ValidationFailure(_safe_error("invalid_batch", "Batch must not be empty."))
    if len(items) > MAX_BATCH_SIZE:
        raise ValidationFailure(_safe_error(
            "batch_too_large", f"Batch exceeds the maximum of {MAX_BATCH_SIZE} conversations."))
    return items


@dataclass
class ParsedLine:
    line_no: int
    raw: Optional[Any] = None
    error: Optional[ErrorBody] = None


def parse_jsonl(lines: Iterable[str]) -> list[ParsedLine]:
    """Parse JSONL; malformed lines become per-line errors, blank lines are skipped."""
    out: list[ParsedLine] = []
    for n, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            out.append(ParsedLine(n, raw=json.loads(line)))
        except (json.JSONDecodeError, RecursionError):
            out.append(ParsedLine(n, error=_safe_error("invalid_json", "Line is not valid JSON.")))
    return out

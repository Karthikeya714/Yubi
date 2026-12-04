"""Pydantic data models: input conversations, findings, results, errors."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---- size limits (documented in docs/requirements.md) ----
MAX_MESSAGES = 500
MAX_TEXT_CHARS = 5_000
MAX_TOTAL_CHARS = 200_000
MAX_BATCH_SIZE = 1_000
CONVERSATION_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,128}$"


class Severity(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @property
    def rank(self) -> int:
        return ("low", "medium", "high", "critical").index(self.value)


def _iso_only(v):
    """Datetimes must be ISO-8601 strings: pydantic would otherwise accept numbers as Unix epochs."""
    if v is None or isinstance(v, (str, datetime)):
        return v
    raise ValueError("must be an ISO-8601 datetime string")


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    speaker: Literal["agent", "customer"]
    text: str = Field(max_length=MAX_TEXT_CHARS)
    timestamp: Optional[datetime] = None

    _ts_iso = field_validator("timestamp", mode="before")(_iso_only)

    @field_validator("text")
    @classmethod
    def _text_not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("text must not be blank")
        if "\x00" in v:
            raise ValueError("text must not contain NUL characters")
        return v


class Conversation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: str = Field(pattern=CONVERSATION_ID_PATTERN)
    started_at: Optional[datetime] = None
    messages: list[Message] = Field(min_length=1, max_length=MAX_MESSAGES)

    _started_iso = field_validator("started_at", mode="before")(_iso_only)

    @model_validator(mode="after")
    def _total_size(self) -> "Conversation":
        if sum(len(m.text) for m in self.messages) > MAX_TOTAL_CHARS:
            raise ValueError(f"total text exceeds {MAX_TOTAL_CHARS} characters")
        return self

    def content_hash(self) -> str:
        """SHA-256 of the canonical JSON form; used for duplicate detection."""
        canon = json.dumps(self.model_dump(mode="json"), sort_keys=True, ensure_ascii=False,
                           separators=(",", ":"))
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()


class BatchRequest(BaseModel):
    """API batch envelope. Items stay raw so each is validated independently."""
    conversations: list[dict[str, Any]] = Field(min_length=1, max_length=MAX_BATCH_SIZE)


class Finding(BaseModel):
    rule_id: str
    rule_name: str
    category: str
    severity: Severity
    message_index: Optional[int] = None  # None for conversation-level findings
    speaker: Optional[str] = None
    span: Optional[tuple[int, int]] = None  # char offsets within the message text
    evidence: str  # short and redacted
    explanation: str


class EvaluationResult(BaseModel):
    evaluation_id: str
    conversation_id: str
    status: Literal["flagged", "clean"]
    max_severity: Optional[Severity] = None
    finding_count: int
    message_count: int
    ruleset_version: str
    findings: list[Finding]


class ErrorDetail(BaseModel):
    loc: str
    msg: str
    type: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] = []


class ErrorResponse(BaseModel):
    error: ErrorBody


OutcomeStatus = Literal["evaluated", "duplicate", "conflict", "rejected", "error"]


class BatchItemOutcome(BaseModel):
    index: int
    conversation_id: Optional[str] = None
    status: OutcomeStatus
    evaluation_id: Optional[str] = None
    result_status: Optional[Literal["flagged", "clean"]] = None
    error: Optional[ErrorBody] = None


class BatchResult(BaseModel):
    total: int
    counts: dict[str, int]
    items: list[BatchItemOutcome]

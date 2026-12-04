"""Orchestration: validate -> dedupe -> evaluate -> persist. No policy logic, no SQL."""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Optional

from .rules import RuleEngine
from .schemas import (MAX_BATCH_SIZE, BatchItemOutcome, BatchResult, Conversation, ErrorBody,
                      EvaluationResult)
from .storage import Storage, StorageError
from .validation import ValidationFailure, parse_conversation

BATCH_STATUSES = ("evaluated", "duplicate", "conflict", "rejected", "error")


class ConflictError(Exception):
    """Same conversation_id already stored with different content."""

    def __init__(self, conversation_id: str):
        super().__init__("conversation_id already exists with different content")
        self.conversation_id = conversation_id


class EvaluationError(Exception):
    """The rule engine failed; nothing was stored."""


@dataclass(frozen=True)
class Outcome:
    status: str  # "evaluated" | "duplicate"
    result: EvaluationResult


class EvaluationService:
    def __init__(self, storage: Storage, engine: Optional[RuleEngine] = None):
        self.storage = storage
        self.engine = engine or RuleEngine()

    def evaluate(self, raw: Any) -> Outcome:  # raw: untrusted dict, or an already-valid Conversation
        """Evaluate and store one conversation.

        Raises ValidationFailure, ConflictError, EvaluationError or StorageError;
        a failure is never reported as success and never leaves a partial record.
        """
        conv = raw if isinstance(raw, Conversation) else parse_conversation(raw)
        chash = conv.content_hash()

        existing = self.storage.find_by_conversation(conv.conversation_id)
        if existing is not None:
            return self._resolve_existing(conv.conversation_id, chash, existing)

        t0 = time.perf_counter()
        try:
            result = self.engine.evaluate(conv)
        except Exception as exc:  # any rule bug must surface as a failure, not a result
            raise EvaluationError("rule engine failed") from exc
        elapsed_ms = (time.perf_counter() - t0) * 1000

        if self.storage.save(result, chash, self.engine.fingerprint, elapsed_ms):
            return Outcome("evaluated", result)
        # Lost a race with a concurrent writer: apply the duplicate policy to the winner.
        existing = self.storage.find_by_conversation(conv.conversation_id)
        if existing is None:
            raise StorageError("record vanished after conflict")
        return self._resolve_existing(conv.conversation_id, chash, existing)

    def _resolve_existing(self, conversation_id, chash, existing) -> Outcome:
        if existing.content_hash != chash:
            raise ConflictError(conversation_id)
        stored = self.storage.get_result(existing.evaluation_id)
        if stored is None:
            raise StorageError("stored result missing")
        return Outcome("duplicate", stored)

    def evaluate_batch(self, raws: list[Any]) -> BatchResult:
        """Evaluate each record independently; every record gets exactly one outcome."""
        if len(raws) > MAX_BATCH_SIZE:
            raise ValidationFailure(ErrorBody(code="batch_too_large",
                                              message=f"Batch exceeds {MAX_BATCH_SIZE} records."))
        counts = {s: 0 for s in BATCH_STATUSES}
        items: list[BatchItemOutcome] = []
        for i, raw in enumerate(raws):
            cid = raw.get("conversation_id") if isinstance(raw, dict) else None
            cid = cid if isinstance(cid, str) and len(cid) <= 128 else None
            try:
                out = self.evaluate(raw)
                item = BatchItemOutcome(index=i, conversation_id=out.result.conversation_id,
                                        status=out.status, evaluation_id=out.result.evaluation_id,
                                        result_status=out.result.status)
            except ValidationFailure as exc:
                item = BatchItemOutcome(index=i, conversation_id=cid, status="rejected",
                                        error=exc.error)
            except ConflictError as exc:
                item = BatchItemOutcome(index=i, conversation_id=exc.conversation_id,
                                        status="conflict",
                                        error=ErrorBody(code="conflict", message=str(exc)))
            except EvaluationError:
                item = BatchItemOutcome(index=i, conversation_id=cid, status="error",
                                        error=ErrorBody(code="evaluation_error",
                                                        message="Evaluation failed."))
            except StorageError:
                item = BatchItemOutcome(index=i, conversation_id=cid, status="error",
                                        error=ErrorBody(code="storage_error",
                                                        message="Result could not be stored."))
            counts[item.status] += 1
            items.append(item)
        return BatchResult(total=len(raws), counts=counts, items=items)

    def close(self) -> None:
        self.storage.close()

    def get_result(self, evaluation_id: str) -> Optional[EvaluationResult]:
        return self.storage.get_result(evaluation_id)

    def summary(self) -> dict:
        return self.storage.summary()

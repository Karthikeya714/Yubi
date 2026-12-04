"""SQLite persistence. Knows nothing about policy rules; stores results only.

Data minimisation: transcripts are NOT stored, only metadata, a content hash and the
(already redacted) findings.
"""
from __future__ import annotations

import sqlite3
import threading
import weakref
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterator, Optional

from .schemas import EvaluationResult, Finding, Severity

SCHEMA = """
CREATE TABLE IF NOT EXISTS evaluations (
    evaluation_id    TEXT PRIMARY KEY,
    conversation_id  TEXT NOT NULL UNIQUE,
    content_hash     TEXT NOT NULL,
    ruleset_version  TEXT NOT NULL,
    ruleset_fingerprint TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('flagged','clean')),
    max_severity     TEXT,
    finding_count    INTEGER NOT NULL,
    message_count    INTEGER NOT NULL,
    processing_ms    REAL NOT NULL,
    created_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS findings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    evaluation_id TEXT NOT NULL REFERENCES evaluations(evaluation_id) ON DELETE CASCADE,
    rule_id       TEXT NOT NULL,
    rule_name     TEXT NOT NULL,
    category      TEXT NOT NULL,
    severity      TEXT NOT NULL,
    message_index INTEGER,
    speaker       TEXT,
    span_start    INTEGER,
    span_end      INTEGER,
    evidence      TEXT NOT NULL,
    explanation   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_findings_eval ON findings(evaluation_id);
CREATE INDEX IF NOT EXISTS idx_findings_rule ON findings(rule_id);
"""


class StorageError(Exception):
    """Any database failure. Message is generic; the original error is chained as __cause__."""


@dataclass(frozen=True)
class StoredRef:
    evaluation_id: str
    content_hash: str


class _Handle:
    """Owns one SQLite connection. Closes it when the owning thread ends (the handle is
    dropped with the thread-local storage) or when Storage.close() is called."""
    __slots__ = ("conn", "__weakref__")

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def close(self) -> None:
        conn, self.conn = self.conn, None
        if conn is not None:
            try:
                conn.close()
            except sqlite3.Error:
                pass

    def __del__(self) -> None:
        self.close()


class Storage:
    """SQLite storage. Each thread keeps ONE persistent connection (opening and closing a
    connection per operation cost ~5 ms each on the benchmark machine, versus ~0.05 ms for a
    commit on an open connection; see docs/scaling-analysis.md)."""

    def __init__(self, path: str):
        self.path = path
        self._local = threading.local()
        self._handles: "weakref.WeakSet[_Handle]" = weakref.WeakSet()
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)

    def close(self) -> None:
        """Close every connection this Storage opened. Call once no operation is in flight
        (e.g. before deleting the database file; Windows cannot delete an open file)."""
        with self._lock:
            handles = list(self._handles)
        for h in handles:
            h.close()
        self._local = threading.local()

    def _handle(self) -> _Handle:
        h = getattr(self._local, "h", None)
        if h is None or h.conn is None:
            try:
                conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.Error as exc:
                raise StorageError("database unavailable") from exc
            h = _Handle(conn)
            self._local.h = h
            with self._lock:
                self._handles.add(h)
        return h

    def _discard(self, h: _Handle) -> None:
        h.close()
        self._local.h = None                      # the next operation opens a fresh connection

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        """Commit on success, roll back on any failure. A connection that hit a database error
        is discarded so a transient failure cannot poison later operations."""
        h = self._handle()
        conn = h.conn
        try:
            yield conn
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            raise
        except sqlite3.Error as exc:
            self._discard(h)
            raise StorageError("database operation failed") from exc
        except BaseException:
            try:
                conn.rollback()
            except sqlite3.Error:
                self._discard(h)
            raise

    def ping(self) -> None:
        with self._conn() as c:
            c.execute("SELECT 1 FROM evaluations LIMIT 1")

    def find_by_conversation(self, conversation_id: str) -> Optional[StoredRef]:
        with self._conn() as c:
            row = c.execute("SELECT evaluation_id, content_hash FROM evaluations "
                            "WHERE conversation_id=?", (conversation_id,)).fetchone()
        return StoredRef(*row) if row else None

    def save(self, result: EvaluationResult, content_hash: str, fingerprint: str,
             processing_ms: float) -> bool:
        """Atomically store evaluation + findings. Returns False if the conversation id
        already exists (nothing is written in that case)."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with self._conn() as c:
                c.execute(
                    "INSERT INTO evaluations VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (result.evaluation_id, result.conversation_id, content_hash,
                     result.ruleset_version, fingerprint, result.status,
                     result.max_severity.value if result.max_severity else None,
                     result.finding_count, result.message_count, processing_ms, now))
                c.executemany(
                    "INSERT INTO findings (evaluation_id, rule_id, rule_name, category, severity,"
                    " message_index, speaker, span_start, span_end, evidence, explanation)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    [(result.evaluation_id, f.rule_id, f.rule_name, f.category, f.severity.value,
                      f.message_index, f.speaker, f.span[0] if f.span else None,
                      f.span[1] if f.span else None, f.evidence, f.explanation)
                     for f in result.findings])
        except sqlite3.IntegrityError:
            # Unique violation = someone stored this conversation first (duplicate / race).
            if self.find_by_conversation(result.conversation_id) is not None:
                return False
            raise StorageError("database integrity error") from None
        return True

    def get_result(self, evaluation_id: str) -> Optional[EvaluationResult]:
        with self._conn() as c:
            e = c.execute("SELECT evaluation_id, conversation_id, status, max_severity,"
                          " finding_count, message_count, ruleset_version FROM evaluations"
                          " WHERE evaluation_id=?", (evaluation_id,)).fetchone()
            if e is None:
                return None
            rows = c.execute("SELECT rule_id, rule_name, category, severity, message_index,"
                             " speaker, span_start, span_end, evidence, explanation"
                             " FROM findings WHERE evaluation_id=? ORDER BY id",
                             (evaluation_id,)).fetchall()
        findings = [Finding(rule_id=r[0], rule_name=r[1], category=r[2], severity=Severity(r[3]),
                            message_index=r[4], speaker=r[5],
                            span=(r[6], r[7]) if r[6] is not None else None,
                            evidence=r[8], explanation=r[9]) for r in rows]
        return EvaluationResult(
            evaluation_id=e[0], conversation_id=e[1], status=e[2],
            max_severity=Severity(e[3]) if e[3] else None, finding_count=e[4],
            message_count=e[5], ruleset_version=e[6], findings=findings)

    def summary(self) -> dict:
        with self._conn() as c:
            total, flagged, avg_ms = c.execute(
                "SELECT COUNT(*), COALESCE(SUM(status='flagged'),0), AVG(processing_ms)"
                " FROM evaluations").fetchone()
            by_sev = dict(c.execute("SELECT max_severity, COUNT(*) FROM evaluations"
                                    " WHERE max_severity IS NOT NULL GROUP BY max_severity"))
            by_rule = {r: {"findings": n, "conversations": k} for r, n, k in c.execute(
                "SELECT rule_id, COUNT(*), COUNT(DISTINCT evaluation_id) FROM findings"
                " GROUP BY rule_id ORDER BY rule_id")}
        return {
            "total_conversations": total, "flagged": flagged, "clean": total - flagged,
            "flagged_percent": round(100 * flagged / total, 2) if total else 0.0,
            "by_max_severity": {s: by_sev.get(s, 0) for s in ("low", "medium", "high", "critical")},
            "by_rule": by_rule,
            "avg_processing_ms": round(avg_ms, 4) if avg_ms is not None else None,
        }

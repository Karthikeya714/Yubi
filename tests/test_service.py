import sqlite3
import threading
from dataclasses import replace

import pytest

from voiceguard.rules import DEFAULT_CONFIG, RuleEngine
from voiceguard.service import ConflictError, EvaluationError, EvaluationService
from voiceguard.storage import Storage, StorageError
from voiceguard.validation import ValidationFailure

DISC = {"speaker": "agent", "text": "Hello, this call may be recorded."}


def conv(cid="c-1", text="Happy to help."):
    return {"conversation_id": cid, "messages": [DISC, {"speaker": "agent", "text": text}]}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "t.db")


@pytest.fixture
def svc(db):
    return EvaluationService(Storage(db))


def count(db, table):
    with sqlite3.connect(db) as c:
        return c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# ---- single evaluation ----
def test_evaluate_and_retrieve(svc):
    out = svc.evaluate(conv(text="I guarantee it, mail a@b.com"))
    assert out.status == "evaluated" and out.result.status == "flagged"
    got = svc.get_result(out.result.evaluation_id)
    assert got == out.result  # full round trip incl. findings, spans, severities
    assert {f.rule_id for f in got.findings} == {"VG-002", "VG-003"}


def test_clean_result_roundtrip(svc):
    out = svc.evaluate(conv())
    assert svc.get_result(out.result.evaluation_id) == out.result
    assert out.result.status == "clean" and out.result.findings == []


def test_unknown_result_is_none(svc):
    assert svc.get_result("ev-nope") is None


def test_invalid_input_not_stored(svc, db):
    with pytest.raises(ValidationFailure):
        svc.evaluate({"conversation_id": "x"})
    assert count(db, "evaluations") == 0


def test_transcript_text_not_stored(svc, db):
    # Only short redacted evidence around a finding is stored, never the full transcript.
    raw = {"conversation_id": "c-priv", "messages": [
        DISC, {"speaker": "customer", "text": "private customer remark zebra-quokka"},
        {"speaker": "agent", "text": "x" * 300 + " card 4111 1111 1111 1111"}]}
    svc.evaluate(raw)
    with sqlite3.connect(db) as c:
        dump = "\n".join(c.iterdump())
    assert "zebra-quokka" not in dump and "4111 1111" not in dump
    assert "x" * 100 not in dump   # evidence is a bounded snippet, not the whole message


def test_repeatability_across_instances(tmp_path):
    a = EvaluationService(Storage(str(tmp_path / "a.db"))).evaluate(conv(text="risk-free"))
    b = EvaluationService(Storage(str(tmp_path / "b.db"))).evaluate(conv(text="risk-free"))
    assert a.result.model_dump_json() == b.result.model_dump_json()


# ---- duplicate policy ----
def test_duplicate_same_content_is_idempotent(svc, db):
    first = svc.evaluate(conv(text="risk-free"))
    second = svc.evaluate(conv(text="risk-free"))
    assert second.status == "duplicate" and second.result == first.result
    assert count(db, "evaluations") == 1 and count(db, "findings") == first.result.finding_count


def test_duplicate_after_config_change_returns_stored_result(db):
    EvaluationService(Storage(db)).evaluate(conv(text="risk-free"))
    other = EvaluationService(Storage(db), RuleEngine(replace(DEFAULT_CONFIG, enabled_rules=("VG-001",))))
    out = other.evaluate(conv(text="risk-free"))
    assert out.status == "duplicate" and out.result.finding_count == 1  # stored result, not re-run


def test_conflict_different_content_same_id(svc, db):
    svc.evaluate(conv(text="hello"))
    with pytest.raises(ConflictError):
        svc.evaluate(conv(text="different"))
    assert count(db, "evaluations") == 1
    assert svc.evaluate(conv(text="hello")).status == "duplicate"  # original untouched


# ---- batch ----
def test_batch_accounting(svc, db):
    raws = [conv("a"), conv("b", "risk-free"), conv("a"), conv("a", "changed"),
            {"conversation_id": "bad"}, "not an object", None, conv("c")]
    res = svc.evaluate_batch(raws)
    assert res.total == 8 and len(res.items) == 8
    assert [i.index for i in res.items] == list(range(8))
    assert [i.status for i in res.items] == ["evaluated", "evaluated", "duplicate", "conflict",
                                             "rejected", "rejected", "rejected", "evaluated"]
    assert sum(res.counts.values()) == 8
    assert res.counts == {"evaluated": 3, "duplicate": 1, "conflict": 1, "rejected": 3, "error": 0}
    assert count(db, "evaluations") == 3
    assert res.items[4].conversation_id == "bad" and res.items[4].error.code == "validation_error"


def test_batch_too_large(svc):
    with pytest.raises(ValidationFailure):
        svc.evaluate_batch([conv()] * 1001)


def test_batch_rejected_error_has_no_content(svc):
    res = svc.evaluate_batch([{"conversation_id": "x", "messages": [{"speaker": "bot", "text": "SECRETX"}]}])
    assert "SECRETX" not in res.model_dump_json()


# ---- failure handling ----
def test_storage_failure_rolls_back_everything(svc, db):
    with sqlite3.connect(db) as c:
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON findings "
                  "BEGIN SELECT RAISE(ABORT, 'boom'); END;")
    with pytest.raises(StorageError):
        svc.evaluate(conv(text="risk-free"))      # has findings -> trigger fires after evaluations insert
    assert count(db, "evaluations") == 0 and count(db, "findings") == 0   # no partial record
    assert svc.evaluate(conv("clean-one")).status == "evaluated"          # no-findings path unaffected


def test_batch_storage_failure_reported_not_success(svc, db):
    with sqlite3.connect(db) as c:
        c.execute("CREATE TRIGGER boom BEFORE INSERT ON findings "
                  "BEGIN SELECT RAISE(ABORT, 'boom'); END;")
    res = svc.evaluate_batch([conv("ok"), conv("bad", "risk-free"), conv("ok2")])
    assert [i.status for i in res.items] == ["evaluated", "error", "evaluated"]
    assert res.items[1].error.code == "storage_error" and res.items[1].evaluation_id is None
    assert res.counts["error"] == 1 and count(db, "evaluations") == 2


def test_database_gone_raises_storage_error(svc, db):
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE findings"); c.execute("DROP TABLE evaluations")
    with pytest.raises(StorageError) as ei:
        svc.evaluate(conv())
    assert "no such table" not in str(ei.value)   # internals not leaked in message


def test_unopenable_database(tmp_path):
    with pytest.raises(StorageError):
        Storage(str(tmp_path))  # a directory, not a file


def test_engine_failure_is_error_not_success(db):
    class Boom(RuleEngine):
        def evaluate(self, conv):
            raise RuntimeError("secret internal detail")
    s = EvaluationService(Storage(db), Boom())
    with pytest.raises(EvaluationError) as ei:
        s.evaluate(conv())
    assert "secret" not in str(ei.value) and count(db, "evaluations") == 0
    res = s.evaluate_batch([conv()])
    assert res.items[0].status == "error" and res.items[0].error.code == "evaluation_error"


# ---- concurrency ----
def run_threads(fn, n):
    results, errs = [None] * n, []
    barrier = threading.Barrier(n)

    def work(i):
        try:
            barrier.wait()
            results[i] = fn(i)
        except Exception as e:  # noqa
            errs.append(e)
    ts = [threading.Thread(target=work, args=(i,)) for i in range(n)]
    [t.start() for t in ts]; [t.join() for t in ts]
    return results, errs


def test_concurrent_identical_submissions_store_once(svc, db):
    results, errs = run_threads(lambda i: svc.evaluate(conv(text="risk-free")).status, 8)
    assert not errs
    assert sorted(results).count("evaluated") == 1 and results.count("duplicate") == 7
    assert count(db, "evaluations") == 1 and count(db, "findings") == 1


def test_concurrent_conflicting_submissions_one_winner(svc, db):
    def go(i):
        try:
            return svc.evaluate(conv(text=f"variant {i}")).status
        except ConflictError:
            return "conflict"
    results, errs = run_threads(go, 6)
    assert not errs and results.count("evaluated") == 1 and results.count("conflict") == 5
    assert count(db, "evaluations") == 1


def test_concurrent_distinct_submissions_all_stored(svc, db):
    results, errs = run_threads(lambda i: svc.evaluate(conv(f"id-{i}", "risk-free")).status, 12)
    assert not errs and results.count("evaluated") == 12
    assert count(db, "evaluations") == 12 and count(db, "findings") == 12


# ---- summary ----
def test_summary_matches_data(svc):
    svc.evaluate_batch([conv("a"), conv("b", "risk-free"), conv("c", "card 4111 1111 1111 1111")])
    s = svc.summary()
    assert s["total_conversations"] == 3 and s["flagged"] == 2 and s["clean"] == 1
    assert s["flagged_percent"] == 66.67
    assert s["by_max_severity"] == {"low": 0, "medium": 0, "high": 1, "critical": 1}
    assert s["by_rule"]["VG-002"] == {"findings": 1, "conversations": 1}


def test_summary_empty(svc):
    s = svc.summary()
    assert s["total_conversations"] == 0 and s["flagged_percent"] == 0.0 and s["avg_processing_ms"] is None

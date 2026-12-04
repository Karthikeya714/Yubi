"""Phase 7: executable invariants. Randomised cases use fixed seeds so runs are repeatable.

Invariants: 1 determinism, 2 traceability, 3 input safety, 4 batch accounting, 5 duplicate
handling, 6 no unsupported success, 7 data minimisation.
"""
import json
import os
import random
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from voiceguard.api import create_app
from voiceguard.rules import DEFAULT_CONFIG, RULE_IDS, RuleEngine
from voiceguard.rules.text import normalize
from voiceguard.service import ConflictError, EvaluationService
from voiceguard.storage import Storage, StorageError
from voiceguard.validation import ValidationFailure, parse_conversation

ROOT = Path(__file__).resolve().parents[1]
ENGINE = RuleEngine()

FRAGMENTS = [
    "Hello", "This call may be recorded.", "I guarantee it", "it is risk-free", "I cannot guarantee that",
    "you should take 5 mg", "you should invest now", "I can't give legal advice", "mail me at a.b@example.com",
    "card 4111 1111 1111 1111", "SSN 123-45-6789", "call +1 415 555 0199", "support 800-555-0100",
    "नमस्ते", "😀", "ｇｕａｒａｎｔｅｅ", "100% safe", "no risk", "order 12345", "2026-01-05", "!!!", "…",
]
SEPS = [" ", "  ", "\n", ", ", " - ", "\t"]


def rand_text(rng):
    return rng.choice(SEPS).join(rng.choice(FRAGMENTS) for _ in range(rng.randint(1, 5)))


def rand_conv(rng, i=0):
    msgs = [{"speaker": rng.choice(["agent", "customer"]), "text": rand_text(rng)}
            for _ in range(rng.randint(1, 8))]
    return {"conversation_id": f"fz-{i}", "messages": msgs}


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "inv.db")


# ============ 1. determinism ============
def test_determinism_repeated_runs_random_conversations():
    rng = random.Random(1234)
    for i in range(300):
        c = parse_conversation(rand_conv(rng, i))
        assert ENGINE.evaluate(c).model_dump_json() == RuleEngine().evaluate(c).model_dump_json()


def test_determinism_across_processes_and_hash_seeds():
    code = ("import json,sys\nfrom voiceguard.rules import RuleEngine\n"
            "from voiceguard.validation import parse_conversation\ne=RuleEngine()\n"
            "for l in open('data/sample_conversations.jsonl',encoding='utf-8'):\n"
            "    print(e.evaluate(parse_conversation(json.loads(l))).model_dump_json())\n")
    outs = []
    for seed in ("1", "2", "random"):
        env = {**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT / "src")}
        outs.append(subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True,
                                   text=True, check=True).stdout)
    assert outs[0] == outs[1] == outs[2] and outs[0].count("\n") == 17


def test_result_independent_of_batch_order(tmp_path):
    rng = random.Random(7)
    rows = [rand_conv(rng, i) for i in range(40)]
    a = EvaluationService(Storage(str(tmp_path / "a.db"))).evaluate_batch(rows)
    b = EvaluationService(Storage(str(tmp_path / "b.db"))).evaluate_batch(list(reversed(rows)))
    ids_a = {i.conversation_id: i.evaluation_id for i in a.items}
    ids_b = {i.conversation_id: i.evaluation_id for i in b.items}
    assert ids_a == ids_b


# ============ 2. traceability ============
def _patterns(cfg):
    pats = [p for p, _ in cfg.promise_patterns]
    for _, group in cfg.scope_patterns:
        pats += [p for p, _ in group]
    return pats


def test_every_finding_traces_to_rule_message_span_and_evidence():
    rng = random.Random(99)
    pats = _patterns(DEFAULT_CONFIG)
    seen = Counter()
    for i in range(300):
        conv = parse_conversation(rand_conv(rng, i))
        for f in ENGINE.find(conv):
            seen[f.rule_id] += 1
            assert f.rule_id in RULE_IDS and f.rule_name and f.category
            assert f.evidence.strip() and f.explanation.strip()
            if f.rule_id == "VG-001":
                assert f.message_index is None
                continue
            m = conv.messages[f.message_index]
            if f.rule_id != "VG-005":
                assert m.speaker == "agent" and f.speaker == "agent"
            if f.span is not None:
                s, e = f.span
                assert 0 <= s < e <= len(m.text)
                if f.rule_id in ("VG-002", "VG-004"):
                    assert any(re.search(p, normalize(m.text)[s:e], re.I) for p in pats)
                if f.rule_id == "VG-003":
                    assert re.search(r"\[(CARD|SSN|EMAIL|PHONE|ACCOUNT)\]", f.evidence)
    assert {"VG-001", "VG-002", "VG-003", "VG-004"} <= set(seen)       # the fuzz really exercised rules


# ============ 3. input safety ============
def junk(rng, depth=0):
    leaves = [None, True, 0, -1, 3.14, "", " ", "agent", "x" * rng.randint(0, 50), "\x00", "\ud800", "😀", 10**30]
    if depth > 3 or rng.random() < 0.35:
        return rng.choice(leaves)
    if rng.random() < 0.5:
        return [junk(rng, depth + 1) for _ in range(rng.randint(0, 4))]
    keys = ["conversation_id", "messages", "speaker", "text", "timestamp", "started_at", "extra", ""]
    return {rng.choice(keys): junk(rng, depth + 1) for _ in range(rng.randint(0, 5))}


def test_random_junk_never_crashes_validation_and_never_echoes():
    rng = random.Random(5)
    ok = bad = 0
    for _ in range(3000):
        raw = junk(rng)
        try:
            parse_conversation(raw)
            ok += 1
        except ValidationFailure as exc:
            bad += 1
            assert exc.error.code in ("validation_error", "invalid_record")
    assert bad > 2900                                                   # fuzz is mostly invalid, as intended


def test_structured_mutations_of_a_valid_record():
    base = {"conversation_id": "ok-1", "started_at": "2026-01-05T10:00:00Z",
            "messages": [{"speaker": "agent", "text": "hi", "timestamp": "2026-01-05T10:00:01Z"}]}
    parse_conversation(base)
    muts = [("conversation_id", None), ("conversation_id", 5), ("conversation_id", "a" * 129),
            ("messages", None), ("messages", {}), ("messages", [None]), ("messages", [[]]),
            ("started_at", 5), ("started_at", 1e10), ("started_at", True), ("started_at", "2026-13-45"),
            ("extra", 1), ("messages", [{"speaker": "agent", "text": "hi", "timestamp": 12345}])]
    for k, v in muts:
        with pytest.raises(ValidationFailure):
            parse_conversation({**base, k: v})


# ============ 4. batch accounting ============
def test_batch_accounting_random_mix(db):
    rng = random.Random(21)
    rows, valid = [], []
    for i in range(300):
        r = rng.random()
        if r < 0.55 or not valid:
            valid.append(rand_conv(rng, i)); rows.append(valid[-1])
        elif r < 0.7:
            rows.append(rng.choice(valid))                                      # exact duplicate
        elif r < 0.8:
            dup = json.loads(json.dumps(rng.choice(valid)))
            dup["messages"].append({"speaker": "agent", "text": "changed"})      # conflict
            rows.append(dup)
        else:
            rows.append(junk(rng))
    svc = EvaluationService(Storage(db))
    res = svc.evaluate_batch(rows)
    assert res.total == len(rows) == len(res.items)
    assert [i.index for i in res.items] == list(range(len(rows)))
    assert res.counts == {**{k: 0 for k in res.counts}, **Counter(i.status for i in res.items)}
    assert sum(res.counts.values()) == res.total
    with sqlite3.connect(db) as c:
        stored = c.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0]
    assert stored == res.counts["evaluated"]
    for it in res.items:
        if it.status in ("evaluated", "duplicate"):
            assert it.evaluation_id and svc.get_result(it.evaluation_id) is not None and it.error is None
        else:
            assert it.error is not None and it.evaluation_id is None
    assert res.counts["duplicate"] > 0 and res.counts["conflict"] > 0 and res.counts["rejected"] > 0


# ============ 5. duplicate handling ============
def test_duplicate_detection_ignores_key_order_and_timestamp_spelling(db):
    a = {"conversation_id": "d1", "started_at": "2026-01-05T10:00:00Z",
         "messages": [{"speaker": "agent", "text": "hi", "timestamp": "2026-01-05T10:00:01Z"}]}
    b = {"messages": [{"timestamp": "2026-01-05T10:00:01+00:00", "text": "hi", "speaker": "agent"}],
         "started_at": "2026-01-05T10:00:00+00:00", "conversation_id": "d1"}
    svc = EvaluationService(Storage(db))
    assert svc.evaluate(a).status == "evaluated" and svc.evaluate(b).status == "duplicate"


def test_whitespace_or_case_change_is_a_conflict_not_a_duplicate(db):
    svc = EvaluationService(Storage(db))
    mk = lambda t: {"conversation_id": "d2", "messages": [{"speaker": "agent", "text": t}]}
    svc.evaluate(mk("Hello"))
    for t in ("hello", "Hello ", " Hello"):
        with pytest.raises(ConflictError):
            svc.evaluate(mk(t))


# ============ 6. no unsupported success ============
class FlakyStorage(Storage):
    def __init__(self, path, fail_on):
        super().__init__(path)
        self.n, self.fail_on = 0, fail_on

    def save(self, *a, **k):
        self.n += 1
        if self.n in self.fail_on:
            raise StorageError("injected")
        return super().save(*a, **k)


def test_failed_item_is_reported_as_error_and_others_succeed(db):
    svc = EvaluationService(FlakyStorage(db, {3}))
    rows = [{"conversation_id": f"f{i}", "messages": [{"speaker": "agent", "text": "I guarantee it"}]}
            for i in range(5)]
    res = svc.evaluate_batch(rows)
    assert [i.status for i in res.items] == ["evaluated", "evaluated", "error", "evaluated", "evaluated"]
    assert res.items[2].evaluation_id is None and res.items[2].result_status is None
    with sqlite3.connect(db) as c:
        assert {r[0] for r in c.execute("SELECT conversation_id FROM evaluations")} == {"f0", "f1", "f3", "f4"}
    assert svc.evaluate(rows[2]).status == "evaluated"                  # a retry after failure succeeds


def test_api_failed_save_is_503_and_result_not_retrievable(db):
    svc = EvaluationService(FlakyStorage(db, {1}))
    cl = TestClient(create_app(svc), raise_server_exceptions=False)
    row = {"conversation_id": "g1", "messages": [{"speaker": "agent", "text": "risk-free"}]}
    assert cl.post("/evaluate", json=row).status_code == 503
    assert cl.get("/metrics/summary").json()["total_conversations"] == 0
    assert cl.post("/evaluate", json=row).status_code == 201            # second attempt works


# ============ 7. data minimisation ============
def card_variants():
    for sep in (" ", "-", ".", "/", "_", ",", ":", "  "):
        yield sep.join(["4111"] * 4)


EMAILS = ["jane.roe@example.org", "x_y+tag@sub.mail-host.co.uk", "kq@mn.io"]
OTHERS = ["my account number is 9876543210", "account no. 1234 5678 90", "123-45-6789", "(415) 555-0199", "+1 415 555 0199", "415.555.0199", "4155550199"]


def digit_windows(s, n=6):
    d = re.sub(r"\D", "", s)
    return {d[i:i + n] for i in range(len(d) - n + 1)}


@pytest.mark.parametrize("seed", [2024, 1, 2])
def test_no_sensitive_value_survives_in_any_stored_or_returned_evidence(db, seed):
    rng = random.Random(seed)
    svc = EvaluationService(Storage(db))
    secrets = list(card_variants()) + EMAILS + OTHERS
    triggers = ["I guarantee it", "you should invest", "it is risk-free", "no risk", "you should take"]
    for i in range(300):
        secret = rng.choice(secrets)
        pad = lambda: "".join(rng.choice("xyz uvw") for _ in range(rng.randint(0, 45)))
        order = [rng.choice(triggers), pad(), secret, pad()] if rng.random() < .5 else [pad(), secret, pad(), rng.choice(triggers)]
        text = " ".join(x for x in order if x).strip() or "x"
        out = svc.evaluate({"conversation_id": f"m{i}", "messages": [
            {"speaker": "agent", "text": "This call may be recorded."}, {"speaker": "agent", "text": text}]})
        blob = " ".join(f.evidence + " " + f.explanation for f in out.result.findings)
        low = blob.lower()
        if "@" in secret:
            local, domain = secret.split("@")
            assert local.lower() not in low and domain.lower() not in low, (secret, blob)
        else:
            assert not (digit_windows(secret) & digit_windows(blob)), (secret, text, blob)
    with sqlite3.connect(db) as c:
        stored = " ".join(r[0] + " " + r[1] for r in c.execute("SELECT evidence, explanation FROM findings"))
    assert "jane.roe" not in stored and "4111 1111" not in stored


def test_storing_transcripts_is_not_done(db):
    svc = EvaluationService(Storage(db))
    svc.evaluate({"conversation_id": "t1", "messages": [{"speaker": "customer", "text": "zebra-quokka secret"},
                                                       {"speaker": "agent", "text": "x" * 400 + " risk-free"}]})
    with sqlite3.connect(db) as c:
        dump = "\n".join(c.iterdump())
    assert "zebra-quokka" not in dump and "x" * 100 not in dump

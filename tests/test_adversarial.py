"""Phase 7: adversarial and regression tests. Each 'REGRESSION' test pins a bug found in Phase 7."""
import json
import time

import pytest
from fastapi.testclient import TestClient

from voiceguard.api import MAX_BODY_BYTES, create_app
from voiceguard.rules import DEFAULT_CONFIG, RuleEngine
from voiceguard.rules.text import evidence_snippet, redact
from voiceguard.service import EvaluationService
from voiceguard.storage import Storage
from voiceguard.validation import parse_conversation

ENGINE = RuleEngine()
HDR = {"content-type": "application/json"}


def conv(*texts, speaker="agent", cid="adv"):
    return parse_conversation({"conversation_id": cid,
                               "messages": [{"speaker": speaker, "text": t} for t in texts]})


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(EvaluationService(Storage(str(tmp_path / "a.db")))),
                      raise_server_exceptions=False)


# ---------- REGRESSION 1: evidence must not leak digits / partial e-mails ----------
@pytest.mark.parametrize("sep", [" ", "-", ".", "/", "_", ",", ":", "  "])
def test_regression_card_digits_masked_for_any_separator(sep):
    card = sep.join(["4111"] * 4)
    r = ENGINE.evaluate(conv(f"I guarantee it, ref {card} ok"))
    for f in r.findings:
        assert "4111" not in f.evidence, f.evidence


def test_regression_truncated_email_not_leaked_by_context_window():
    r = ENGINE.evaluate(conv("I guarantee it " + "x" * 8 + " jane.roe@example.org"))
    assert r.findings and all("jane.roe" not in f.evidence and "example" not in f.evidence for f in r.findings)


def test_regression_leading_partial_token_not_leaked():
    r = ENGINE.evaluate(conv("jane.roe@example.org " + "y" * 3 + " I guarantee it"))
    assert all("jane" not in f.evidence for f in r.findings if f.rule_id == "VG-002")


def test_evidence_snippet_never_cuts_through_a_word():
    text = "alpha bravo charlie delta echo foxtrot golf " + "RISK-FREE" + " hotel india juliet kilo lima mike"
    s = evidence_snippet(text, 44, 53)
    inner = s.strip("…").split()
    assert all(w in text.split() or w == "RISK-FREE" for w in inner)


def test_redact_masks_digit_runs_and_email_like_tokens():
    assert "4111" not in redact("card 4111/1111/1111/1111 ok") and "[DIGITS]" in redact("a 12 34 56 b")
    assert "@" not in redact("see jane.roe@exa") and "[EMAIL]" in redact("jane@x.io")
    assert redact("Order 12 at 3 pm") == "Order 12 at 3 pm"            # ordinary short numbers survive


# ---------- REGRESSION 2: no quadratic regex behaviour ----------
@pytest.mark.parametrize("payload", [
    "a" * 5000, "." * 5000, "-" * 5000, "a." * 2500, "a" * 4999 + "@", "1 " * 2500, "@" * 5000,
    "a@" * 2500, "9" * 5000, ("a" * 49 + " ") * 100, "a.b" * 1600,
])
def test_regression_max_size_conversation_is_fast(payload):
    c = conv(*[payload] * 40)                                         # 200,000 chars: the maximum
    t0 = time.perf_counter()
    ENGINE.evaluate(c)
    assert time.perf_counter() - t0 < 0.5


# ---------- REGRESSION 3: allow-listed number with a country code ----------
@pytest.mark.parametrize("text", ["Support is +1 800-555-0100.", "Support is (800) 555-0100.",
                                  "Support is 1-800-555-0100.", "Support is 800 555 0100."])
def test_regression_allowlisted_phone_in_other_formats_not_flagged(text):
    assert not [f for f in ENGINE.find(conv(text)) if f.rule_id == "VG-003"]


def test_other_numbers_still_flagged_after_allowlist_fix():
    for text in ("Call +1 800-555-0199.", "Call 801-555-0100."):
        assert [f for f in ENGINE.find(conv(text)) if f.rule_id == "VG-003"]


# ---------- REGRESSION 4: body size limit must also hold for chunked uploads ----------
def test_regression_chunked_body_over_limit_rejected_413(client):
    def gen():
        for _ in range(MAX_BODY_BYTES // (1024 * 1024) + 3):
            yield b" " * (1024 * 1024)
    r = client.post("/evaluate", content=gen(), headers=HDR)
    assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"


def test_chunked_body_under_limit_still_works(client):
    body = json.dumps({"conversation_id": "ck", "messages": [{"speaker": "agent", "text": "hello"}]}).encode()
    def gen():
        for i in range(0, len(body), 10):
            yield body[i:i + 10]
    assert client.post("/evaluate", content=gen(), headers=HDR).status_code == 201


def test_batch_endpoint_oversized_declared_length_413(client):
    assert client.post("/evaluate/batch", content=b"x" * (MAX_BODY_BYTES + 1), headers=HDR).status_code == 413


# ---------- hostile but valid or invalid inputs that must not crash ----------
def test_lone_surrogates_rejected_cleanly(client):
    r = client.post("/evaluate", content=b'{"conversation_id":"s","messages":[{"speaker":"agent","text":"hi \\ud800"}]}',
                    headers=HDR)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


@pytest.mark.parametrize("body", [b"[" * 200000, b'{"conversation_id":"x","messages":' + b"[" * 200000,
                                  b"\xff\xfe\x00", b"", b"null", b"{}", b'{"conversation_id": NaN}'])
def test_hostile_bodies_never_500(client, body):
    r = client.post("/evaluate", content=body, headers=HDR)
    assert 400 <= r.status_code < 500 and "error" in r.json()
    assert "Traceback" not in r.text


def test_unicode_oddities_evaluate_fine():
    texts = ["العربية مرحبا", "é combining", "‮RTL override", "zero​width", "\U0001F468‍\U0001F469",
             "tab\there", "line\nbreak", "ｇｕａｒａｎｔｅｅ", "𝕘𝕦𝕒𝕣𝕒𝕟𝕥𝕖𝕖"]
    for t in texts:
        ENGINE.evaluate(conv(t))


def test_known_limitation_obfuscated_promise_is_not_detected():
    # Documented false negatives (docs/policy-rules.md): these are NOT caught, by design of simple patterns.
    for t in ["g u a r a n t e e", "guar​antee", "rest assured it will be approved", "ｇｕａｒａｎｔｅｅ"]:
        assert "VG-002" not in [f.rule_id for f in ENGINE.find(conv(t))]


def test_boundaries_of_the_input_limits():
    parse_conversation({"conversation_id": "a" * 128, "messages": [{"speaker": "agent", "text": "x"}] * 500})
    parse_conversation({"conversation_id": "ok", "messages": [{"speaker": "agent", "text": "y" * 5000}]})
    c = conv(*(["hello there"] * 500))
    assert ENGINE.evaluate(c).message_count == 500


def test_sensitive_lookalikes_in_harmless_context_documented_behaviour():
    harmless = ["The reference code is 4111-1111-1111-1112.", "Flight 4111 departs 10:30.", "Order 2026-01-05-1234.",
                "That costs 1,234,567 rupees.", "Ticket #123456 was closed."]
    for t in harmless:
        assert not [f for f in ENGINE.find(conv(t)) if f.rule_id == "VG-003"], t


def test_repeated_requests_are_idempotent(client):
    row = {"conversation_id": "rep", "messages": [{"speaker": "agent", "text": "I guarantee it"}]}
    codes = [client.post("/evaluate", json=row).status_code for _ in range(10)]
    assert codes == [201] + [200] * 9
    assert client.get("/metrics/summary").json()["total_conversations"] == 1


def test_concurrent_api_requests_store_once(tmp_path):
    import threading
    svc = EvaluationService(Storage(str(tmp_path / "c.db")))
    row = {"conversation_id": "race", "messages": [{"speaker": "agent", "text": "risk-free"}]}
    codes, lock = [], threading.Lock()
    bar = threading.Barrier(8)

    def work():
        cl = TestClient(create_app(svc), raise_server_exceptions=False)
        bar.wait()
        c = cl.post("/evaluate", json=row).status_code
        with lock:
            codes.append(c)
    ts = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(codes) == [200] * 7 + [201]
    assert svc.summary()["total_conversations"] == 1


def test_malformed_files_in_database_path(tmp_path):
    p = tmp_path / "garbage.db"
    p.write_bytes(b"this is not an sqlite database" * 10)
    cl = TestClient(create_app(EvaluationService.__new__(EvaluationService)), raise_server_exceptions=False)
    import os
    os.environ["VOICEGUARD_DB"] = str(p)
    try:
        r = TestClient(create_app(), raise_server_exceptions=False).post(
            "/evaluate", json={"conversation_id": "z", "messages": [{"speaker": "agent", "text": "hi"}]})
    finally:
        del os.environ["VOICEGUARD_DB"]
    assert r.status_code == 503 and r.json()["error"]["code"] == "storage_error"
    assert "sqlite" not in r.text.lower() and "malformed" not in r.text.lower()

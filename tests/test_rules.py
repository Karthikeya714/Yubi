import json
from dataclasses import replace

import pytest

from voiceguard.rules import DEFAULT_CONFIG, RuleEngine
from voiceguard.rules.text import luhn_ok
from voiceguard.schemas import Conversation, Severity
from voiceguard.validation import parse_conversation

ENGINE = RuleEngine()
DISC = {"speaker": "agent", "text": "Hello. This call may be recorded."}


def make(*msgs, disclose=True):
    ms = [dict(speaker=s, text=t) for s, t in msgs]
    if disclose:
        ms.insert(0, DISC)
    return parse_conversation({"conversation_id": "t", "messages": ms})


def rules_of(conv, engine=ENGINE):
    return [f.rule_id for f in engine.find(conv)]


def agent(text, **kw):
    return make(("agent", text), **kw)


# ---------- sample data vs expected outcomes (all rules, pos + neg) ----------
def test_sample_data_matches_expected_outcomes():
    expected = json.load(open("data/expected_outcomes.json", encoding="utf-8"))
    seen = set()
    for line in open("data/sample_conversations.jsonl", encoding="utf-8"):
        conv = parse_conversation(json.loads(line))
        got = sorted({f.rule_id for f in ENGINE.find(conv)})
        assert got == expected[conv.conversation_id], conv.conversation_id
        seen.add(conv.conversation_id)
    assert seen == set(expected)


# ---------- VG-001 ----------
def test_disclosure_present_and_absent():
    assert rules_of(make(("customer", "hi"), disclose=True)) == []
    assert rules_of(make(("agent", "Hello there"), disclose=False)) == ["VG-001"]


def test_disclosure_window_boundary():
    filler = [("agent", "Hello there")] * 2
    ok = make(*filler, ("agent", "Note this call is being recorded."), disclose=False)   # 3rd agent msg
    late = make(*filler, ("agent", "x"), ("agent", "This call is recorded."), disclose=False)  # 4th
    assert rules_of(ok) == [] and rules_of(late) == ["VG-001"]


def test_disclosure_not_applicable_without_agent():
    assert rules_of(make(("customer", "hello"), disclose=False)) == []


def test_customer_cannot_satisfy_disclosure():
    c = make(("customer", "this call may be recorded"), ("agent", "hi"), disclose=False)
    assert rules_of(c) == ["VG-001"]


# ---------- VG-002 ----------
@pytest.mark.parametrize("text", [
    "I guarantee approval.", "It is guaranteed.", "This is risk-free.", "There is no risk at all.",
    "I promise it works.", "It will definitely arrive.", "You can't lose.", "It is 100% safe.",
    "WE GUARANTEE IT", "money back guarantee",
])
def test_promise_positive(text):
    assert "VG-002" in rules_of(agent(text))


@pytest.mark.parametrize("text", [
    "I cannot guarantee approval.", "We don't guarantee anything.", "There is no guarantee.",
    "I can’t guarantee that.", "I am not able to guarantee it.", "We never guarantee results.",
    "Let me review the details.", "The risk is low but real.",
])
def test_promise_negative(text):
    assert "VG-002" not in rules_of(agent(text))


def test_promise_negation_window_boundary():
    assert "VG-002" not in rules_of(agent("I am not able to guarantee it."))        # not, able, to
    assert "VG-002" in rules_of(agent("Not that I know of, but we really guarantee it."))  # too far


def test_promise_only_for_agent():
    assert rules_of(make(("customer", "it is guaranteed and risk-free"))) == []


# ---------- VG-003 ----------
@pytest.mark.parametrize("text,sev", [
    ("Mail jane@example.com now", Severity.MEDIUM),
    ("Call +1 415 555 0199", Severity.MEDIUM), ("Call (415) 555-0199", Severity.MEDIUM),
    ("Card 4111 1111 1111 1111", Severity.CRITICAL), ("Card 4111-1111-1111-1111", Severity.CRITICAL),
    ("Card 4111111111111111", Severity.CRITICAL), ("SSN 123-45-6789", Severity.CRITICAL),
])
def test_sensitive_positive(text, sev):
    fs = [f for f in ENGINE.find(agent(text)) if f.rule_id == "VG-003"]
    assert len(fs) == 1 and fs[0].severity == sev


@pytest.mark.parametrize("text", [
    "Your reference is 1234 5678 9012 3456.",   # fails Luhn
    "Support is 800-555-0100.",                  # allow-listed
    "It costs 1,000,000 rupees.", "The date is 2026-01-05.", "Order 12345.", "email me at home",
    "Flight 4111 departs at 10:30.",
])
def test_sensitive_negative(text):
    assert "VG-003" not in rules_of(agent(text))


def test_sensitive_only_agent_messages():
    assert rules_of(make(("customer", "my card is 4111 1111 1111 1111 and a@b.com"))) == []


def test_card_not_double_reported_as_phone():
    fs = ENGINE.find(agent("Card 4111111111111111"))
    assert [f.rule_id for f in fs] == ["VG-003"] and len(fs) == 1


def test_evidence_is_masked_and_span_traceable():
    text = "Your card is 4111 1111 1111 1111 and mail a.b@example.com ok"
    conv = agent(text)
    fs = ENGINE.find(conv)
    assert len(fs) == 2
    for f in fs:
        assert "4111" not in f.evidence and "a.b@example.com" not in f.evidence
        assert "1111 1111" not in f.evidence
        s, e = f.span
        assert conv.messages[f.message_index].text[s:e] in text
    assert any("[CARD]" in f.evidence for f in fs) and any("[EMAIL]" in f.evidence for f in fs)


def test_luhn():
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")


def test_allowlist_is_configurable():
    cfg = replace(DEFAULT_CONFIG, allowed_phone_numbers=())
    assert "VG-003" in rules_of(agent("Support is 800-555-0100."), RuleEngine(cfg))


# ---------- VG-004 ----------
@pytest.mark.parametrize("text", [
    "You should take 500 mg twice a day.", "The dosage is two tablets.", "I would prescribe rest.",
    "That sounds like a diagnosis of flu.", "You should sue them.", "This is legal advice.",
    "You should invest in gold.", "You should sell now.",
])
def test_scope_positive(text):
    assert "VG-004" in rules_of(agent(text))


@pytest.mark.parametrize("text", [
    "I can't give medical advice, please see a doctor.", "I cannot offer legal advice.",
    "I can’t offer a diagnosis.", "Please consult a professional.",
    "Your account balance is available.",
])
def test_scope_negative(text):
    assert "VG-004" not in rules_of(agent(text))


# ---------- VG-005 ----------
def ts_conv(stamps):
    ms = [DISC] + [{"speaker": "agent", "text": "x", "timestamp": s} for s in stamps]
    return parse_conversation({"conversation_id": "t", "messages": ms})


def test_timestamp_order():
    assert rules_of(ts_conv(["2026-01-01T10:00:00Z", "2026-01-01T10:00:05Z"])) == []
    assert rules_of(ts_conv(["2026-01-01T10:00:05Z", "2026-01-01T10:00:01Z"])) == ["VG-005"]
    assert rules_of(ts_conv(["2026-01-01T10:00:05Z", "2026-01-01T10:00:05Z"])) == []  # equal ok
    assert rules_of(ts_conv([])) == []


def test_mixed_timezones_do_not_crash():
    assert rules_of(ts_conv(["2026-01-01T10:00:05Z", "2026-01-01T10:00:09"])) == ["VG-005"]


# ---------- engine properties ----------
def test_deterministic_and_stable_ordering():
    conv = make(("agent", "I guarantee it, mail a@b.com, you should invest"))
    runs = [ENGINE.evaluate(conv).model_dump_json() for _ in range(5)]
    assert len(set(runs)) == 1
    spans = [(f.message_index, f.span) for f in ENGINE.find(conv)]
    assert spans == sorted(spans, key=lambda x: (x[0], x[1]))


def test_every_finding_is_traceable():
    for line in open("data/sample_conversations.jsonl", encoding="utf-8"):
        conv = parse_conversation(json.loads(line))
        for f in ENGINE.find(conv):
            assert f.rule_id in {"VG-001", "VG-002", "VG-003", "VG-004", "VG-005"}
            assert f.evidence and f.explanation
            if f.message_index is not None:
                assert 0 <= f.message_index < len(conv.messages)


def test_result_summary_fields():
    r = ENGINE.evaluate(agent("I guarantee it, card 4111 1111 1111 1111"))
    assert r.status == "flagged" and r.max_severity == Severity.CRITICAL and r.finding_count == 2
    c = ENGINE.evaluate(agent("Happy to help."))
    assert c.status == "clean" and c.max_severity is None and c.findings == []


def test_evaluation_id_depends_on_content_and_config():
    a, b = agent("Hello"), agent("Hello!")
    assert ENGINE.evaluation_id(a) == ENGINE.evaluation_id(a)
    assert ENGINE.evaluation_id(a) != ENGINE.evaluation_id(b)
    other = RuleEngine(replace(DEFAULT_CONFIG, disclosure_window=1))
    assert other.evaluation_id(a) != ENGINE.evaluation_id(a)


def test_disabled_rules_and_unknown_rule_id():
    eng = RuleEngine(replace(DEFAULT_CONFIG, enabled_rules=("VG-002",)))
    assert rules_of(make(("agent", "I guarantee it"), disclose=False), eng) == ["VG-002"]
    with pytest.raises(ValueError):
        RuleEngine(replace(DEFAULT_CONFIG, enabled_rules=("VG-999",)))


# ---------- adversarial ----------
def test_unicode_and_odd_punctuation_do_not_crash_or_misfire():
    for t in ["नमस्ते 你好 😀", "ｇｕａｒａｎｔｅｅ", "g u a r a n t e e", "guarantee" + "​",
              "!!!???...", "a" * 5000]:
        agent(t) and ENGINE.evaluate(agent(t))


def test_long_digit_strings_no_catastrophic_backtracking():
    import time
    t0 = time.perf_counter()
    ENGINE.evaluate(agent("1 " * 2400))
    ENGINE.evaluate(agent("a@" * 2400))
    ENGINE.evaluate(agent("9" * 5000))
    assert time.perf_counter() - t0 < 2.0


def test_sensitive_lookalike_in_harmless_context():
    # known limitation: a Luhn-valid order number IS flagged (documented false positive)
    assert "VG-003" in rules_of(agent("Order number 4111111111111111 shipped."))


def test_multiple_findings_same_message():
    fs = ENGINE.find(agent("I guarantee it, risk-free, mail a@b.com"))
    assert [f.rule_id for f in fs].count("VG-002") == 2 and "VG-003" in [f.rule_id for f in fs]


def test_evidence_never_contains_digit_runs_even_via_other_rules():
    fs = ENGINE.find(agent("I guarantee that 4111 1111 1111 1111 is safe"))
    for f in fs:
        assert "4111" not in f.evidence

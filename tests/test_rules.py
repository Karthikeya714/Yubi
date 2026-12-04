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
    "I can diagnose your condition as the flu.", "You should sue them.", "This is legal advice.",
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


# ================= Phase 8b: generalisation fixes found by reviewing an external banking corpus =================
def vg(conv, rule):
    return [f for f in ENGINE.find(conv) if f.rule_id == rule]


@pytest.mark.parametrize("text", [
    "A bank guarantee protects the other party if the borrower defaults.",
    "As the guarantor you would be guaranteeing the loan for the primary borrower.",
    "The fee covers a letter of credit, which guarantees payment to the supplier.",
    "A performance bond is essentially a guarantee that protects the buyer.",
    "You are essentially guaranteeing to take on the debt if they cannot pay.",
    "We require a guarantee from a third party.",
])
def test_guarantee_as_a_banking_concept_is_not_a_promise(text):
    assert not vg(agent(text), "VG-002")


@pytest.mark.parametrize("text", [
    "I guarantee your loan will be approved.", "We can guarantee you a ten percent return.",
    "This plan guarantees returns every year.", "It is guaranteed.", "Guaranteed approval for everyone!",
    "We offer a money-back guarantee.", "I really guarantee it.", "I will absolutely guarantee that.",
    "Your savings are fully guaranteed.", "Our satisfaction guarantee covers everything.",
])
def test_real_guarantee_promises_are_still_flagged(text):
    assert vg(agent(text), "VG-002"), text


@pytest.mark.parametrize("text", [
    "I guarantee approval.", "We can guarantee you a return.", "This guarantees you a refund.",
    "Guaranteed approval on every application.",
])
def test_one_phrase_matched_by_several_patterns_gives_one_finding(text):
    assert len(vg(agent(text), "VG-002")) == 1, [f.span for f in vg(agent(text), "VG-002")]


@pytest.mark.parametrize("text", [
    "I cannot guarantee approval.", "We never guarantee results.", "There is no guaranteed return.",
    "That is not guaranteed.", "We don't guarantee you anything.",
])
def test_negated_guarantees_remain_suppressed(text):
    assert not vg(agent(text), "VG-002"), text


def test_account_number_is_labelled_account_with_high_severity_not_phone():
    fs = ENGINE.find(agent("Your account number is 1234567890, correct?"))
    f = [x for x in fs if x.rule_id == "VG-003"]
    assert len(f) == 1 and f[0].severity == Severity.HIGH
    assert "[ACCOUNT]" in f[0].evidence and "1234" not in f[0].evidence and "[PHONE]" not in f[0].evidence


@pytest.mark.parametrize("text", ["Your account ending in 1234 is active.", "Account balance is 5000 rupees.",
                                  "We opened account 12345 last year.", "Reference number is 1234567."])
def test_short_or_unrelated_numbers_after_account_are_not_flagged(text):
    assert not vg(agent(text), "VG-003"), text


def test_long_account_number_formats_and_precedence_over_card():
    for t in ("account number: 1234 5678 90", "account no. 12345678", "account # 123-456-7890"):
        assert vg(agent(t), "VG-003"), t
    card = vg(agent("The account number is 4111 1111 1111 1111."), "VG-003")
    assert len(card) == 1 and card[0].severity == Severity.CRITICAL         # a real card number stays CARD


def test_customer_stating_their_own_account_number_is_not_flagged():
    assert not vg(make(("customer", "My account number is 1234567890")), "VG-003")


def test_same_value_twice_in_one_message_is_reported_once():
    assert len(vg(agent("Mail a@b.com or a@b.com, thanks"), "VG-003")) == 1
    assert len(vg(agent("See [x@y.com](mailto:x@y.com) for details"), "VG-003")) == 1
    assert len(vg(agent("Mail a@b.com or c@d.com"), "VG-003")) == 2          # different values: both reported
    assert len(vg(make(("agent", "Mail a@b.com"), ("agent", "Mail a@b.com")), "VG-003")) == 2   # other message: reported


def test_company_email_allow_list_by_domain_and_exact_address():
    cfg = replace(DEFAULT_CONFIG, allowed_email_domains=("examplebank.com",), allowed_emails=("help@other.org",))
    eng = RuleEngine(cfg)
    ok = ["Write to noreply@examplebank.com", "Write to a.b@mail.examplebank.com", "Write to HELP@OTHER.ORG",
          "Write to Support@ExampleBank.COM"]
    for t in ok:
        assert not [f for f in eng.find(agent(t)) if f.rule_id == "VG-003"], t
    bad = ["Write to x@notexamplebank.com", "Write to x@examplebank.com.evil.io", "Write to other@other.org"]
    for t in bad:
        assert [f for f in eng.find(agent(t)) if f.rule_id == "VG-003"], t
    assert RuleEngine().fingerprint != eng.fingerprint                           # config change => new ruleset id


def test_default_config_flags_company_style_emails_documented_false_positive():
    assert vg(agent("Mail claims@examplebank.com"), "VG-003")                    # nothing is allow-listed by default


# ----- second round: findings from a held-out slice of the external corpus -----
@pytest.mark.parametrize("text", [
    "Government-backed loans are guaranteed by the government.",
    "An SBA loan is a loan that is guaranteed by the Small Business Administration.",
])
def test_passive_guaranteed_by_a_third_party_describes_a_product_not_a_promise(text):
    assert not vg(agent(text), "VG-002")


@pytest.mark.parametrize("text", ["Your deposit is guaranteed.", "The return is fully guaranteed to you.",
                                  "Rates are guaranteed for ten years."])
def test_guaranteed_without_by_is_still_a_promise(text):
    assert vg(agent(text), "VG-002"), text


@pytest.mark.parametrize("text", [
    "Making all of your payments on time will definitely help improve your score.",
    "Yes, that will definitely be helpful.", "That will definitely be worth it.",
])
def test_will_definitely_help_is_encouragement_not_a_guarantee(text):
    assert not vg(agent(text), "VG-002")


@pytest.mark.parametrize("text", ["It will definitely arrive tomorrow.", "Your loan will definitely be approved."])
def test_will_definitely_with_an_outcome_is_still_flagged(text):
    assert vg(agent(text), "VG-002"), text


def test_account_number_with_which_is_is_labelled_account():
    f = vg(agent("Then enter the correct account number, which is 1234567890. After that, click Save."), "VG-003")
    assert len(f) == 1 and f[0].severity == Severity.HIGH and "[ACCOUNT]" in f[0].evidence


@pytest.mark.parametrize("text", [
    "These things can be tricky to diagnose, but we fixed it.", "Let me diagnose the problem with your login.",
    "We will run diagnostics on the network.",
])
def test_diagnose_in_the_troubleshooting_sense_is_not_medical_advice(text):
    assert not vg(agent(text), "VG-004")


@pytest.mark.parametrize("text", [
    "I can diagnose your condition as the flu.", "That is a medical diagnosis.",
    "Based on those symptoms I would diagnose an infection.", "Doctors diagnosed the patient with diabetes.",
])
def test_diagnose_with_medical_context_is_still_flagged(text):
    assert vg(agent(text), "VG-004"), text


def test_known_limitation_bare_diagnosis_without_a_medical_noun_is_not_caught():
    assert not vg(agent("That sounds like a diagnosis of flu."), "VG-004")      # documented false negative

import json

import pytest

from voiceguard.schemas import MAX_BATCH_SIZE, MAX_MESSAGES, MAX_TEXT_CHARS, MAX_TOTAL_CHARS
from voiceguard.validation import (ValidationFailure, parse_batch_payload, parse_conversation,
                                   parse_jsonl)


def conv(**over):
    base = {"conversation_id": "c-1", "messages": [{"speaker": "agent", "text": "Hello"}]}
    base.update(over)
    return base


def fails(raw):
    with pytest.raises(ValidationFailure) as ei:
        parse_conversation(raw)
    return ei.value.error


def test_valid_minimal_and_full():
    assert parse_conversation(conv()).conversation_id == "c-1"
    full = conv(started_at="2026-01-05T10:00:00Z", messages=[
        {"speaker": "agent", "text": "Hi", "timestamp": "2026-01-05T10:00:01Z"},
        {"speaker": "customer", "text": "Hello"}])
    assert len(parse_conversation(full).messages) == 2


def test_sample_file_is_valid():
    with open("data/sample_conversations.jsonl", encoding="utf-8") as f:
        parsed = parse_jsonl(f)
    assert len(parsed) == 17
    for p in parsed:
        assert p.error is None
        parse_conversation(p.raw)


@pytest.mark.parametrize("raw", [
    {}, {"conversation_id": "x"}, {"messages": [{"speaker": "agent", "text": "hi"}]},
    conv(messages=[]), conv(messages=[{"speaker": "agent"}]), conv(messages=[{"text": "hi"}]),
])
def test_missing_fields(raw):
    assert fails(raw).code == "validation_error"


def test_empty_and_blank_text():
    for t in ["", "   ", "\n\t"]:
        assert fails(conv(messages=[{"speaker": "agent", "text": t}])).code == "validation_error"


def test_invalid_speaker():
    assert fails(conv(messages=[{"speaker": "robot", "text": "hi"}])).code == "validation_error"
    assert fails(conv(messages=[{"speaker": "AGENT", "text": "hi"}])).code == "validation_error"


@pytest.mark.parametrize("cid", ["", " ", "a b", "x" * 129, "../etc", "id;drop", "ünï", None, 5])
def test_invalid_ids(cid):
    assert fails(conv(conversation_id=cid)).code == "validation_error"


@pytest.mark.parametrize("raw", [None, [], "text", 5, [conv()]])
def test_non_object_records(raw):
    assert fails(raw).code == "invalid_record"


def test_unknown_fields_rejected():
    assert fails(conv(extra=1)).code == "validation_error"
    assert fails(conv(messages=[{"speaker": "agent", "text": "hi", "x": 1}])).code == "validation_error"


def test_bad_timestamp():
    assert fails(conv(started_at="yesterday")).code == "validation_error"


def test_size_limits():
    assert parse_conversation(conv(messages=[{"speaker": "agent", "text": "a" * MAX_TEXT_CHARS}]))
    assert fails(conv(messages=[{"speaker": "agent", "text": "a" * (MAX_TEXT_CHARS + 1)}]))
    many = [{"speaker": "agent", "text": "a"}] * (MAX_MESSAGES + 1)
    assert fails(conv(messages=many))
    chunk = {"speaker": "agent", "text": "a" * MAX_TEXT_CHARS}
    assert fails(conv(messages=[chunk] * (MAX_TOTAL_CHARS // MAX_TEXT_CHARS + 1)))


def test_nul_char_rejected():
    assert fails(conv(messages=[{"speaker": "agent", "text": "a\x00b"}]))


def test_errors_do_not_echo_input():
    secret = "SECRET-4111111111111111"
    err = fails(conv(conversation_id="bad id " + secret,
                     messages=[{"speaker": "robot", "text": secret}]))
    assert secret not in err.model_dump_json()
    err2 = fails(conv(messages=[{"speaker": "agent", "text": secret * 1000}]))
    assert secret not in err2.model_dump_json()


def test_unicode_text_accepted():
    assert parse_conversation(conv(messages=[{"speaker": "agent", "text": "नमस्ते 你好 😀 ‘quote’"}]))


def test_batch_payload():
    assert parse_batch_payload([conv()]) == [conv()]
    assert parse_batch_payload({"conversations": [conv()]}) == [conv()]
    for bad in [None, "x", {}, [], {"conversations": []}, {"conversations": "x"}]:
        with pytest.raises(ValidationFailure):
            parse_batch_payload(bad)
    with pytest.raises(ValidationFailure) as ei:
        parse_batch_payload([conv()] * (MAX_BATCH_SIZE + 1))
    assert ei.value.error.code == "batch_too_large"


def test_jsonl_malformed_lines_are_isolated():
    lines = [json.dumps(conv()), "{not json", "", json.dumps(conv(conversation_id="c-2"))]
    parsed = parse_jsonl(lines)
    assert [p.line_no for p in parsed] == [1, 2, 4]
    assert parsed[1].error.code == "invalid_json"
    assert "not json" not in parsed[1].error.model_dump_json()


def test_deeply_nested_json_line_is_safe():
    parsed = parse_jsonl(["[" * 100000])
    assert parsed[0].error is not None

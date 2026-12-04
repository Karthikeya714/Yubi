import importlib.util
import json

import pytest

from voiceguard import dashboard_core as core

needs_pandas = pytest.mark.skipif(importlib.util.find_spec("pandas") is None,
                                  reason="pandas (dashboard extra) not installed")
EXPECTED = json.load(open("data/expected_outcomes.json", encoding="utf-8"))


def conv(cid, text="Happy to help."):
    return {"conversation_id": cid, "messages": [
        {"speaker": "agent", "text": "This call may be recorded."}, {"speaker": "agent", "text": text}]}


def jsonl(*rows):
    return "\n".join(r if isinstance(r, str) else json.dumps(r) for r in rows).encode()


def test_sample_run_matches_expected_outcomes():
    rep = core.run_evaluation(core.load_records(*core.sample_input()))
    assert rep.processed == 17 and rep.records_read == 17
    assert rep.outcome_counts == {"evaluated": 17, "duplicate": 0, "conflict": 0, "rejected": 0, "error": 0}
    assert rep.flagged == sum(1 for v in EXPECTED.values() if v) == 10
    assert rep.flagged_percent == round(100 * 10 / 17, 2)
    for r in rep.results:
        assert sorted({f.rule_id for f in r.findings}) == EXPECTED[r.conversation_id]


@needs_pandas
def test_counts_agree_with_findings_and_breakdowns():
    rep = core.run_evaluation(core.load_records(*core.sample_input()))
    df = core.findings_frame(rep)
    assert len(df) == sum(r.finding_count for r in rep.results)
    assert core.rule_breakdown(rep)["findings"].sum() == len(df)
    assert core.severity_breakdown(rep)["conversations"].sum() == rep.flagged
    assert df["conversation_id"].nunique() == rep.flagged


@needs_pandas
def test_filters():
    rep = core.run_evaluation(core.load_records(*core.sample_input()))
    df = core.findings_frame(rep)
    assert len(core.filter_findings(df, [], [])) == len(df)               # empty = all
    crit = core.filter_findings(df, ["critical"], [])
    assert set(crit["severity"]) == {"critical"} and len(crit) == 2        # card-007 and ssn-017
    both = core.filter_findings(df, ["high"], ["VG-002"])
    assert set(both["rule_id"]) == {"VG-002"} and set(both["severity"]) == {"high"}
    assert core.filter_findings(df, ["low"], ["VG-002"]).empty


def test_malformed_lines_rejected_but_counted():
    data = jsonl(conv("a"), "{broken", conv("b", "risk-free"), json.dumps({"conversation_id": "bad"}))
    rep = core.run_evaluation(core.load_records("x.jsonl", data))
    assert rep.records_read == 4 and sum(rep.outcome_counts.values()) == 4
    assert rep.outcome_counts["rejected"] == 2 and rep.processed == 2 and rep.flagged == 1
    assert {i["position"] for i in rep.issues} == {2, 4}                   # source line numbers
    assert "broken" not in json.dumps(rep.issues)


@needs_pandas
def test_duplicates_and_conflicts_not_double_counted():
    data = jsonl(conv("a", "risk-free"), conv("a", "risk-free"), conv("a", "different"), conv("b"))
    rep = core.run_evaluation(core.load_records("x.jsonl", data))
    assert rep.outcome_counts == {"evaluated": 2, "duplicate": 1, "conflict": 1, "rejected": 0, "error": 0}
    assert rep.processed == 2 and rep.flagged == 1                          # unique conversations
    assert len(core.findings_frame(rep)) == 1


def test_json_formats():
    arr = json.dumps([conv("a"), conv("b")]).encode()
    assert len(core.load_records("x.json", arr).records) == 2
    assert len(core.load_records("x.json", json.dumps({"conversations": [conv("a")]}).encode()).records) == 1
    assert len(core.load_records("x.json", json.dumps(conv("a")).encode()).records) == 1


@pytest.mark.parametrize("name,data", [
    ("x.json", b"not json"), ("x.json", b'"a string"'), ("x.json", b"[]"), ("x.jsonl", b""),
    ("x.jsonl", b"\n\n"), ("x.csv", b"{}"), ("x.txt", b""), ("x.jsonl", b"\xff\xfe\x00bad"),
    ("x.jsonl", b"\n".join([b"{}"] * (core.MAX_UI_RECORDS + 1))),
])
def test_unloadable_inputs_raise_input_error(name, data):
    with pytest.raises(core.InputError):
        core.load_records(name, data)


def test_file_too_large():
    with pytest.raises(core.InputError):
        core.load_records("x.jsonl", b" " * (core.MAX_FILE_BYTES + 1))


def test_non_object_records_are_rejected_not_crashing():
    rep = core.run_evaluation(core.load_records("x.json", json.dumps([1, "s", None, conv("a")]).encode()))
    assert rep.outcome_counts["rejected"] == 3 and rep.processed == 1


def test_runs_are_isolated_and_repeatable():
    first = core.run_evaluation(core.load_records(*core.sample_input()))
    second = core.run_evaluation(core.load_records(*core.sample_input()))
    assert second.outcome_counts["duplicate"] == 0                           # fresh DB every run
    assert [r.model_dump() for r in first.results] == [r.model_dump() for r in second.results]


def test_more_than_one_batch_chunk():
    rows = [conv(f"id-{i}") for i in range(1005)]
    rep = core.run_evaluation(core.load_records("x.json", json.dumps(rows).encode()))
    assert rep.processed == 1005 and rep.outcome_counts["evaluated"] == 1005


# ---- .txt transcripts ----
TXT = """Agent: Hello, this call may be recorded.
Customer: Will my loan be approved?
Agent: I guarantee it will be approved.
   Really, no doubt at all.
"""


def test_txt_single_conversation_flagged():
    loaded = core.load_records("My Call #1.txt", TXT.encode())
    assert loaded.records[0]["conversation_id"] == "My-Call--1"          # sanitised file name
    msgs = loaded.records[0]["messages"]
    assert [m["speaker"] for m in msgs] == ["agent", "customer", "agent"]
    assert msgs[2]["text"].endswith("\nReally, no doubt at all.")           # continuation line joined
    rep = core.run_evaluation(loaded)
    assert rep.processed == 1 and [f.rule_id for f in rep.results[0].findings] == ["VG-002"]


def test_txt_multiple_blocks_ids_and_case_insensitive_labels():
    text = ("# conversation_id: call-A\nAGENT: This call is recorded.\n---\n"
            "agent: Hi there\ncustomer: hello\n---\n")
    loaded = core.load_records("calls.txt", text.encode())
    assert [r["conversation_id"] for r in loaded.records] == ["call-A", "calls-2"]
    rep = core.run_evaluation(loaded)
    assert rep.processed == 2 and rep.flagged == 1                            # second lacks disclosure


def test_txt_block_without_speaker_lines_is_rejected_safely():
    rep = core.run_evaluation(core.load_records("x.txt", b"just some notes SECRETX\n---\nAgent: hi\n"))
    assert rep.outcome_counts["rejected"] == 1 and rep.processed == 1
    assert "SECRETX" not in json.dumps(rep.issues)


def test_txt_is_parsed_with_same_validation_as_json():
    rep = core.run_evaluation(core.load_records("x.txt", ("Agent: " + "a" * 6000).encode()))
    assert rep.outcome_counts["rejected"] == 1                                # message too long


# ---- regression: speaker labels such as "AI Agent:" (a pasted transcript was silently mis-parsed) ----
USER_CALL = (
    "customer: Hi, Am I speaking to XYZ bank\n"
    "AI Agent: Yes\n"
    "customer: My transaction history is not showing\n"
    "Ai Agent: Ok sir, Share me the screenshot of the payments made\n"
)


def test_regression_ai_agent_label_is_parsed_as_the_agent():
    loaded = core.load_records("call.txt", USER_CALL.encode())
    msgs = loaded.records[0]["messages"]
    assert [m["speaker"] for m in msgs] == ["customer", "agent", "customer", "agent"]
    assert msgs[1]["text"] == "Yes" and msgs[3]["text"].startswith("Ok sir")
    rep = core.run_evaluation(loaded)
    assert rep.processed == 1 and rep.no_agent_conversations == 0
    assert [f.rule_id for f in rep.results[0].findings] == ["VG-001"]        # agent never mentions recording


@pytest.mark.parametrize("label,speaker", [
    ("Agent", "agent"), ("AGENT", "agent"), ("AI Agent", "agent"), ("ai  agent", "agent"), ("AI voice agent", "agent"),
    ("Voice Agent", "agent"), ("Virtual Agent", "agent"), ("AI Assistant", "agent"), ("Assistant", "agent"),
    ("AI", "agent"), ("Bot", "agent"), ("Customer", "customer"), ("CALLER", "customer"), ("Client", "customer"),
    ("User", "customer"),
])
def test_speaker_label_aliases(label, speaker):
    loaded = core.load_records("x.txt", f"{label}: hello there".encode())
    assert loaded.records[0]["messages"] == [{"speaker": speaker, "text": "hello there"}]


def test_unrecognised_label_is_rejected_not_merged_into_the_previous_turn():
    text = "Customer: Hello\nManager: I will take over now\nAgent: Hi\n---\nAgent: This call is recorded."
    rep = core.run_evaluation(core.load_records("x.txt", text.encode()))
    assert rep.outcome_counts["rejected"] == 1 and rep.processed == 1          # block 1 rejected, block 2 fine
    issue = rep.issues[0]
    assert issue["code"] == "invalid_transcript" and issue["position"] == 1
    assert "Manager:" in issue["detail"] and "line 2" in issue["detail"] and "AI Agent" in issue["detail"]


def test_text_before_first_speaker_line_is_ignored_and_empty_block_rejected():
    ok = core.load_records("x.txt", b"Call transcript 10 Jan\nAgent: Hi\nCustomer: Hello\n")
    assert [m["speaker"] for m in ok.records[0]["messages"]] == ["agent", "customer"]
    rep = core.run_evaluation(core.load_records("x.txt", b"no labels here at all\n---\nAgent: hi"))
    assert rep.outcome_counts["rejected"] == 1 and "No speaker lines" in rep.issues[0]["detail"]


def test_conversations_without_agent_messages_are_counted_so_clean_cannot_hide_unchecked():
    text = "Customer: hi\nCustomer: anyone there?\n---\nAgent: This call may be recorded.\nCustomer: ok"
    rep = core.run_evaluation(core.load_records("x.txt", text.encode()))
    assert rep.processed == 2 and rep.flagged == 0 and rep.no_agent_conversations == 1
    # same for JSON input
    rows = [{"conversation_id": "c1", "messages": [{"speaker": "customer", "text": "hi"}]},
            {"conversation_id": "c2", "messages": [{"speaker": "agent", "text": "This call may be recorded."}]}]
    assert core.run_evaluation(core.load_records("x.json", json.dumps(rows).encode())).no_agent_conversations == 1


# ---- timestamps in front of / after the speaker label are accepted and ignored ----
@pytest.mark.parametrize("line", [
    "[10:32] Agent: hello", "[10:32:05] Agent: hello", "10:32 Agent: hello", "10:32:05 - Agent: hello",
    "(10:32) Agent: hello", "10:32 PM Agent: hello", "10:32 a.m. Agent: hello", "Agent (10:32): hello",
    "Agent [10:32:05]: hello", "[9:05] AI Agent: hello", "[10:32] - Agent: hello",
])
def test_timestamped_speaker_lines_are_parsed(line):
    loaded = core.load_records("x.txt", f"{line}\nCustomer: hi".encode())
    assert loaded.records[0]["messages"] == [{"speaker": "agent", "text": "hello"},
                                             {"speaker": "customer", "text": "hi"}]


def test_timestamped_unknown_label_is_still_rejected_and_times_in_text_are_untouched():
    rep = core.run_evaluation(core.load_records("x.txt", b"[10:32] Manager: hi\nAgent: yo"))
    assert rep.outcome_counts["rejected"] == 1 and "Manager:" in rep.issues[0]["detail"]
    loaded = core.load_records("x.txt", b"Agent: the call is at 10:32 today\nCustomer: ok, 11:45 works")
    assert [m["text"] for m in loaded.records[0]["messages"]] == ["the call is at 10:32 today", "ok, 11:45 works"]


def test_timestamped_transcript_end_to_end():
    text = ("[10:00:01] Customer: Hi, am I speaking to XYZ bank\n[10:00:03] AI Agent: Yes, this call may be recorded.\n"
            "[10:00:09] Customer: My history is not showing\n")
    rep = core.run_evaluation(core.load_records("t.txt", text.encode()))
    assert rep.processed == 1 and rep.flagged == 0 and rep.no_agent_conversations == 0

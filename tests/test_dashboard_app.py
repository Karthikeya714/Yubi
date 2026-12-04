import json
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
pytest.importorskip("pandas")
from streamlit.testing.v1 import AppTest  # noqa: E402

APP = str(Path(__file__).resolve().parents[1] / "src" / "voiceguard" / "dashboard.py")


def fresh():
    return AppTest.from_file(APP, default_timeout=30).run()


def metrics(at):
    return {m.label: m.value for m in at.metric}


def run_sample():
    at = fresh()
    at.button(key="run").click().run()
    assert not at.exception
    return at


def test_initial_state_has_no_results():
    at = fresh()
    assert not at.exception and not at.metric
    assert any("Run evaluation" in i.value for i in at.info)
    assert at.button(key="run").disabled is False            # sample data needs no upload


def test_always_states_findings_are_not_proven_violations():
    at = fresh()
    assert any("not proven" in i.proto.title.lower() or "not a proven" in i.proto.body.lower()
               for i in at.info)


def test_sample_run_shows_real_counts():
    at = run_sample()
    m = metrics(at)
    assert m["Conversations processed"] == "17" and m["Flagged conversations"] == "10"
    assert m["Flagged share"] == "58.8%"
    assert m["Processing time"].endswith(" s")
    assert not at.warning                                     # sample data is fully valid
    assert len(at.dataframe[-1].value) == 12   # 12 findings in the sample (matches expected_outcomes.json)
    assert at.dataframe[-2].value["findings"].sum() == 12


def test_displayed_findings_have_evidence_and_explanation_and_are_masked():
    at = run_sample()
    df = at.dataframe[-1].value
    assert (df["evidence"].str.len() > 0).all() and (df["explanation"].str.len() > 0).all()
    blob = " ".join(df["evidence"])
    assert "4111" not in blob and "john.doe@example.com" not in blob and "123-45-6789" not in blob


def test_severity_and_rule_filters():
    at = run_sample()
    at.pills(key="sev_filter").set_value(["critical"]).run()
    df = at.dataframe[-1].value
    assert set(df["severity"]) == {"critical"} and len(df) == 2
    assert any("Showing 2 of 12" in c.value for c in at.caption)
    at.pills(key="sev_filter").set_value([]).run()
    at.pills(key="rule_filter").set_value(["VG-002"]).run()
    assert set(at.dataframe[-1].value["rule_id"]) == {"VG-002"}
    at.pills(key="sev_filter").set_value(["low"]).run()       # no VG-002 finding is low
    assert not at.exception and len(at.dataframe) == 2   # only the two breakdown tables remain
    assert any("No findings match" in i.value for i in at.info)


def test_upload_flow_with_bad_records_reports_them():
    rows = [{"conversation_id": "ok-1", "messages": [{"speaker": "agent", "text": "I guarantee it"}]},
            {"conversation_id": "bad"}]
    at = fresh()
    at.segmented_control(key="source").set_value("Upload file").run()
    assert at.button(key="run").disabled is True              # nothing uploaded yet
    at.file_uploader(key="upload").upload("t.jsonl", "\n".join(json.dumps(r) for r in rows).encode()).run()
    at.button(key="run").click().run()
    assert not at.exception
    m = metrics(at)
    assert m["Conversations processed"] == "1" and m["Flagged conversations"] == "1"
    assert at.warning and "1 rejected" in at.warning[0].value
    assert len(at.dataframe[0].value) == 1


def test_bad_upload_shows_error_not_traceback():
    at = fresh()
    at.segmented_control(key="source").set_value("Upload file").run()
    at.file_uploader(key="upload").upload("t.json", b"{not json").run()
    at.button(key="run").click().run()
    assert not at.exception and at.error and not at.metric


def test_clean_only_upload_shows_success():
    rows = [{"conversation_id": "c1", "messages": [{"speaker": "agent", "text": "This call may be recorded."}]}]
    at = fresh()
    at.segmented_control(key="source").set_value("Upload file").run()
    at.file_uploader(key="upload").upload("t.json", json.dumps(rows).encode()).run()
    at.button(key="run").click().run()
    assert metrics(at)["Flagged share"] == "0.0%" and at.success


def test_txt_upload_flow():
    at = fresh()
    at.segmented_control(key="source").set_value("Upload file").run()
    at.file_uploader(key="upload").upload(
        "call.txt", b"Agent: This call may be recorded.\nCustomer: Hi\nAgent: I guarantee approval.\n").run()
    at.button(key="run").click().run()
    assert not at.exception
    m = metrics(at)
    assert m["Conversations processed"] == "1" and m["Flagged conversations"] == "1"
    assert set(at.dataframe[-1].value["rule_id"]) == {"VG-002"}


def _upload_and_run(name, data):
    at = fresh()
    at.segmented_control(key="source").set_value("Upload file").run()
    at.file_uploader(key="upload").upload(name, data).run()
    at.button(key="run").click().run()
    assert not at.exception
    return at


def test_regression_pasted_transcript_with_ai_agent_label_is_flagged_not_clean():
    at = _upload_and_run("call.txt", (
        "customer: Hi, Am I speaking to XYZ bank\nAI Agent: Yes\n"
        "customer: My transaction history is not showing\nAi Agent: Ok sir, Share me the screenshot\n").encode())
    m = metrics(at)
    assert m["Conversations processed"] == "1" and m["Flagged conversations"] == "1"
    assert set(at.dataframe[-1].value["rule_id"]) == {"VG-001"}
    assert not at.success                                      # must not claim "no issues"


def test_customer_only_conversation_warns_and_does_not_claim_all_clear():
    at = _upload_and_run("c.txt", b"Customer: hello\nCustomer: is anyone there?\n")
    assert any("could not be checked" in w.proto.title for w in at.warning)
    assert not at.success and any("could not be checked" in i.value for i in at.info)


def test_unrecognised_label_shows_clear_message_in_issues_table():
    at = _upload_and_run("c.txt", b"Customer: hi\nManager: hello\nAgent: yo\n---\nAgent: This call is recorded.\n")
    assert at.warning and "1 rejected" in at.warning[0].value
    detail = at.dataframe[0].value["detail"].iloc[0]
    assert "Manager:" in detail and "Agent:" in detail

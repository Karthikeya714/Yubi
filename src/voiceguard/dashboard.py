"""Streamlit dashboard. Run:  streamlit run src/voiceguard/dashboard.py"""
import streamlit as st

from voiceguard import dashboard_core as core
from voiceguard.rules import RULE_IDS

st.set_page_config(page_title="VoiceGuard audit dashboard", layout="wide")
st.session_state.setdefault("report", None)

st.title("VoiceGuard", icon=":material/shield:", anchor=False)
st.caption("Audit AI voice-agent transcripts against configured policy rules.")
st.info("Findings come from deterministic pattern rules. Each one is a **detected issue for "
        "human review**, not a proven policy violation, and the rules can miss violations "
        "(see docs/policy-rules.md).", title="Detected issues, not proven violations")

# ---------- input ----------
with st.container(border=True):
    st.subheader("Load transcripts", anchor=False)
    source = st.segmented_control("Data source", ["Sample data", "Upload file"],
                                  default="Sample data", required=True, key="source")
    upload = None
    if source == "Upload file":
        upload = st.file_uploader("Transcript file (.txt, .json or .jsonl)", type=["txt", "json", "jsonl"],
                                  help="Text format: lines starting with Agent: or Customer:. Separate several calls with a line of ---.",
                                  key="upload")
    can_run = source == "Sample data" or upload is not None
    if st.button("Run evaluation", icon=":material/play_arrow:", type="primary",
                 disabled=not can_run, key="run"):
        try:
            name, data = core.sample_input() if source == "Sample data" else (upload.name, upload.getvalue())
            with st.spinner("Evaluating conversations..."):
                st.session_state.report = core.run_evaluation(core.load_records(name, data))
        except core.InputError as exc:
            st.session_state.report = None
            st.error(str(exc), title="Could not load the file")

report: core.Report | None = st.session_state.report
if report is None:
    st.info("Choose the sample data or upload a file, then select **Run evaluation**.")
    st.stop()

# ---------- summary ----------
st.subheader("Summary", anchor=False)
st.caption(f"Source: {report.source} · {report.records_read} records read")
with st.container(horizontal=True):
    st.metric("Conversations processed", report.processed, border=True)
    st.metric("Flagged conversations", report.flagged, border=True)
    st.metric("Flagged share", f"{report.flagged_percent:.1f}%", border=True)
    st.metric("Processing time", f"{report.elapsed_s:.2f} s", border=True,
              help="Wall-clock time for validation, rule checks and database writes in this run.")
if report.no_agent_conversations:
    st.warning(f"{report.no_agent_conversations} of {report.processed} conversations contain no agent message, so the "
               "agent-side rules (VG-001 to VG-004) could not be checked for them. If this is unexpected, check the "
               "speaker labels in your file.", title="Some conversations could not be checked")
ms = report.ms_per_conversation
if ms is not None:
    st.caption(f"About {ms:.1f} ms per record on this machine, including validation and SQLite writes.")

c = report.outcome_counts
not_ok = c["rejected"] + c["conflict"] + c["error"] + c["duplicate"]
if not_ok:
    st.warning(f"{c['rejected']} rejected, {c['conflict']} conflicting, {c['error']} failed, "
               f"{c['duplicate']} duplicate. These records are not counted twice and are listed below.",
               title="Some records were not evaluated normally")
    st.dataframe(report.issues, hide_index=True, key="issues_table",
                 alt="Records that were rejected, conflicting, failed or duplicated, with the reason")

left, right = st.columns(2)
with left:
    st.dataframe(core.severity_breakdown(report), hide_index=True, key="severity_table",
                 alt="Number of conversations by their highest finding severity")
with right:
    st.dataframe(core.rule_breakdown(report), hide_index=True, key="rule_table",
                 alt="Number of findings and affected conversations for each rule")

# ---------- findings ----------
st.subheader("Findings", anchor=False)
sev = st.pills("Severity", core.SEVERITIES, selection_mode="multi", key="sev_filter")
rules = st.pills("Rule", RULE_IDS, selection_mode="multi", key="rule_filter")
all_findings = core.findings_frame(report)
shown = core.filter_findings(all_findings, list(sev or []), list(rules or []))
active = [", ".join(sev) if sev else "any severity", ", ".join(rules) if rules else "any rule"]
st.caption(f"Showing {len(shown)} of {len(all_findings)} findings ({active[0]}; {active[1]}).")
if all_findings.empty:
    if report.no_agent_conversations:
        st.info("No issues were detected, but some conversations had no agent message and could not be checked "
                "(see the warning above).")
    else:
        st.success("No issues were detected in the processed conversations.")
elif shown.empty:
    st.info("No findings match the selected filters.")
else:
    st.dataframe(shown, hide_index=True, key="findings_table",
                 column_config={"evidence": st.column_config.TextColumn("Evidence (masked)", width="large"),
                                "explanation": st.column_config.TextColumn("Why it was flagged", width="large"),
                                "message_index": st.column_config.NumberColumn("Message #")},
                 alt="Detected issues with rule, severity, masked evidence and explanation")

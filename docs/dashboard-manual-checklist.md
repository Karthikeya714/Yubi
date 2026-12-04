# Dashboard manual test checklist

Start: `streamlit run src/voiceguard/dashboard.py` → http://localhost:8501
(Automated coverage: `tests/test_dashboard_core.py`, `tests/test_dashboard_app.py`.)

| # | Step | Expected |
|---|---|---|
| 1 | Open the page | Title, the blue "Detected issues, not proven violations" notice, "Sample data" selected, no metrics yet |
| 2 | Click **Run evaluation** | Metrics: 17 processed, 10 flagged, 58.8 %, processing time in seconds; no warning box |
| 3 | Check the two small tables | Severity table sums to 10 conversations; rule table findings sum to 12 |
| 4 | Findings table | 12 rows; each has masked evidence (no card/e-mail/SSN digits) and an explanation |
| 5 | Severity filter → `critical` | Caption "Showing 2 of 12"; rows are `card-007` and `ssn-017` |
| 6 | Add rule filter `VG-002` | "No findings match the selected filters." Clear both → 12 rows again |
| 7 | Switch to **Upload file**; button is disabled until a file is chosen | Disabled button |
| 8 | Upload a `.jsonl` containing one valid line, one `{broken`, and one record missing `messages` | Warning "2 rejected…", issues table lists source line numbers and reasons, no transcript text echoed |
| 9 | Upload a `.json` file with invalid JSON | Red error "Could not load the file", no metrics, no traceback |
| 10 | Upload a file where every conversation is compliant | Green "No issues were detected" and 0.0 % flagged |
| 11 | Upload `data/sample_transcript.txt` | 2 processed, 2 flagged (`txt-demo-1`: VG-002 and VG-003; `txt-demo-2`: VG-001) |
| 12 | Re-run the sample twice | Identical numbers each time (each run uses a fresh temporary database) |

Cross-check: the totals in step 2 equal `data/expected_outcomes.json` (17 entries, 10 with rules).
| 13 | Upload a `.txt` with `customer:` / `AI Agent:` lines, e.g. `customer: Hi, am I speaking to XYZ bank` then `AI Agent: Yes` | 1 processed, 1 flagged, finding `VG-001`; no green "no issues" box |
| 14 | Upload a `.txt` whose lines are all `Customer:` | Yellow "Some conversations could not be checked" warning; no green "no issues" box |
| 15 | Upload a `.txt` containing a line starting `Manager: ...` | That call is rejected; the issues table names `Manager:` and the line number |
| 16 | Upload a `.txt` with timestamps, e.g. `[10:00:03] AI Agent: Yes, this call may be recorded.` | Lines are parsed (timestamps ignored); no rejection |

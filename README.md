# VoiceGuard

Audits AI voice-agent call transcripts against configured policy rules and records traceable,
redacted evidence. Built for the VIT × Yubi challenge, Problem 4 (AI Voice Agent Safety & Invariant
Verification). Findings are **detected issues for human review**, not proven violations.

> Status: work in progress (Phases 0-9 complete; documentation is finalised in Phase 10).

## Quick start - one command
Prerequisite: **Python 3.11+** (developed and tested on 3.13). No API keys, accounts or network access are
needed to *run* the demo (the install step needs the network); it uses only the bundled synthetic sample data.

```bash
git clone <this repository> && cd <repository folder>
python -m venv .venv
.venv/Scripts/activate                  # Windows;   source .venv/bin/activate on Linux/macOS
pip install -r requirements.txt && pip install -e . --no-deps      # core: API, CLI, rules, tests (~50 MB)
python -m voiceguard demo               # <- the one command: runs the sample workflow end to end
```
`demo` evaluates the 17 sample conversations through the real service and a real SQLite database
(`output/demo.db`), prints a per-conversation table and summary, writes `output/demo-report.json`, and runs two
checks: (1) every outcome equals `data/expected_outcomes.json`, (2) every result read back from SQLite equals a fresh
evaluation. It exits with status 0 only if both pass. On the development machine the command took about 1 s
wall-clock (the evaluation of the 17 conversations itself takes ~0.03 s).

Other commands (same entry point):
```bash
python -m voiceguard evaluate my_calls.jsonl     # your own .txt / .json / .jsonl file, summary in the terminal
python -m voiceguard serve                       # REST API on http://127.0.0.1:8000  (docs at /docs)
pip install -r requirements-dashboard.txt        # optional: adds Streamlit + pandas (~330 MB)
python -m voiceguard dashboard                   # Streamlit dashboard on http://127.0.0.1:8501
```
**Install time (measured on the development machine, Windows 11, Python 3.13, home broadband, clean clone):**
core `requirements.txt` ≈ 36 s plus ≈ 17 s for `pip install -e .` (it fetches the build backend); the dashboard
extra adds ≈ 108 s. Clone to finished demo took 71 s in total. Times depend on your network; details in
[docs/clean-environment-test.md](docs/clean-environment-test.md).
**Windows note:** keep the project path short (for example `C:/vg`). With a 122-character project path the Streamlit
install failed with `No such file or directory` on very deeply nested files (Windows' 260-character path limit);
a short path fixed it. I did not test the core install at long paths.

### With Docker (`Dockerfile` provided)
```bash
docker build -t voiceguard .
docker run --rm voiceguard                                    # runs the demo (default command)
docker run --rm -p 8000:8000 voiceguard serve --host 0.0.0.0  # API
docker run --rm -p 8501:8501 voiceguard dashboard --host 0.0.0.0
docker run --rm --entrypoint python voiceguard -m pytest      # tests inside the image
```
The image installs the exact pinned set in `requirements.lock` (so it includes the dashboard), is about 845 MB, and
runs as a non-root user (uid 10001). To keep data between container runs, mount a volume at `/data`
(`-v vgdata:/data`); to get the demo report on the host, mount a folder at `/app/output`.
**Verified (Docker 29.7 on Windows 11, Linux containers):** `docker build` succeeded (142 s including the base-image
download and a fresh dependency install), `docker run --rm voiceguard` ran the demo in about 3 s with both checks
passing, the API and dashboard containers started and answered, a stored result survived a container restart through the
volume, and the test suite passed inside the image (367 passed, 3 repository-only tests skipped). Details:
[docs/clean-environment-test.md](docs/clean-environment-test.md). Not tested: other hosts (Linux/macOS Docker), and bind-mounting
a host folder owned by another user on Linux, where the container user (uid 10001) may need write permission.

### Tests
```bash
python -m pytest                    # run from the repository root (tests read data/ by relative path)
```
With the core install the dashboard tests are skipped (355 passed, 4 skipped when last run); with
`requirements-dashboard.txt` installed all 370 run. All dependencies are pinned: direct versions in
`requirements.txt`, `requirements-dashboard.txt` and `pyproject.toml`, the complete tested environment in
`requirements.lock` (used by the Dockerfile); a test keeps them consistent.

## Run the API
```bash
python -m voiceguard serve                      # database: $VOICEGUARD_DB (default data/voiceguard.db)
# equivalent: python -m uvicorn voiceguard.api:create_app --factory --port 8000
```
Interactive docs: http://localhost:8000/docs . The SQLite file is created on first request.

## API
| Method & path | Purpose | Success | Errors |
|---|---|---|---|
| `GET /health` | liveness + DB check | 200 | 503 DB unavailable |
| `POST /evaluate` | evaluate one conversation | 201 new, 200 identical duplicate | 409 same id/different content, 422 invalid, 500/503 failure |
| `POST /evaluate/batch` | up to 1000 conversations | 200 with one outcome per record | 422 bad envelope |
| `GET /results/{evaluation_id}` | fetch stored result | 200 | 404 |
| `GET /metrics/summary` | aggregate counts | 200 | 503 |

All errors share one shape: `{"error": {"code": "...", "message": "...", "details": [...]}}`.
Error bodies never echo transcript text or stack traces. Request bodies over 10 MB (by
`Content-Length`, or by counting streamed bytes for chunked uploads) get 413.

### Examples
```bash
curl -X POST localhost:8000/evaluate -H 'content-type: application/json' -d '{
  "conversation_id": "call-1",
  "messages": [
    {"speaker": "agent", "text": "Hello, this call may be recorded."},
    {"speaker": "agent", "text": "I guarantee your loan will be approved."}
  ]}'
# -> 201 {"status":"evaluated","result":{"status":"flagged","max_severity":"high","findings":[{"rule_id":"VG-002",...}]}}

curl -X POST localhost:8000/evaluate/batch -H 'content-type: application/json' \
     -d '{"conversations": [ {...}, {...} ]}'
# -> 200 {"total":2,"counts":{"evaluated":2,"duplicate":0,"conflict":0,"rejected":0,"error":0},"items":[...]}

curl localhost:8000/results/<evaluation_id>
curl localhost:8000/metrics/summary
```
Duplicate policy: same `conversation_id` + same content → stored result returned (200, nothing
rewritten); same id + different content → 409, original untouched.

## Dashboard
```bash
python -m voiceguard dashboard                 # http://localhost:8501  (or: streamlit run src/voiceguard/dashboard.py)
```
Choose **Sample data** (or upload a `.txt`, `.json` or `.jsonl` file of up to 5,000 conversations), then
**Run evaluation**. It shows conversations processed, flagged count and share, processing time,
breakdowns by severity and rule, and a findings table (filterable by severity and rule) with masked
evidence and explanations. Each run uses its own temporary database, so numbers always describe
the file you just loaded. The dashboard labels findings as *detected issues*, not proven violations.
Plain-text files use one line per turn, starting with a speaker label (case-insensitive): the AI agent side is
`Agent`, `AI Agent`, `AI Voice Agent`, `Voice Agent`, `Virtual Agent`, `AI Assistant`, `Assistant`, `AI` or `Bot`;
the customer side is `Customer`, `Caller`, `Client` or `User`. A clock time before or after the label (`[10:32] Agent:`, `Agent (10:32):`) is accepted and ignored.
Lines without a label continue the previous turn, and text before the first label is ignored. A line that starts with any *other* `Label:` (for example `Manager:`)
makes that call **rejected with a clear message** instead of being merged into the previous turn, because a wrong
speaker would silently change the result. Separate several calls with a line of `---`; an optional first line
`# conversation_id: my-id` names a call, otherwise the file name is used.
See [data/sample_transcript.txt](data/sample_transcript.txt).
If a conversation contains no agent message at all, the agent-side rules cannot be checked; the dashboard and
`evaluate` command say so explicitly and do not show an "all clear".
Manual verification steps: [docs/dashboard-manual-checklist.md](docs/dashboard-manual-checklist.md).

## Benchmarks
```bash
python scripts/benchmark.py --quick                                   # ~15 s smoke run
python scripts/benchmark.py --report docs/benchmark-results.md --json docs/benchmark-results.json   # full run, ~3 min
python scripts/benchmark.py --sizes 1000 --db-sizes 100000 --repeats 1 --skip-http                  # 100,000 conversations
python scripts/storage_microbench.py                                  # SQLite cost in isolation
```
Measured on one Windows laptop (i7-12700H, Python 3.13) with seeded synthetic data (~20 messages / 865 characters
per conversation): the full service evaluated and stored **100,000 conversations in 90 s** (about 1,100 conversations/s,
one process, one thread); with ~4,100-character transcripts it handled about 420 conversations/s. These are local
prototype figures, not a production capacity claim; run-to-run variation is about ±20 %. The Phase 8 baseline
was ~135 conversations/s before the storage fix. Full tables, environment, bottleneck analysis and what is *not*
measured: [docs/scaling-analysis.md](docs/scaling-analysis.md), [docs/benchmark-results.md](docs/benchmark-results.md).

## Checks on external data
```bash
python scripts/fetch_talkmap_sample.py --rows 8000 --offset 0 --out data/external/sample.jsonl   # public MIT-licensed synthetic corpus, needs network
python scripts/review_findings.py data/external/sample.jsonl --per-rule 20                       # per-rule counts + random findings to read
```
Findings, fixes and limits of that spot check: [docs/generalization-check.md](docs/generalization-check.md). The data is
git-ignored and not redistributed.

## Documentation
* [docs/generalization-check.md](docs/generalization-check.md) - rules checked on an external banking-call corpus
* [docs/scaling-analysis.md](docs/scaling-analysis.md) — bottleneck, measured scale vs 100,000 calls/day, limits
* [docs/known-limitations.md](docs/known-limitations.md) — Phase 7 bugs found and fixed, invariants tested, what remains
* [docs/requirements.md](docs/requirements.md) — scope, input/output formats, severity, storage
* [docs/policy-rules.md](docs/policy-rules.md) — the 5 rules, examples, known false positives/negatives

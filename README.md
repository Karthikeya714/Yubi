# VoiceGuard

Audits AI voice-agent call transcripts against configured policy rules and records traceable,
redacted evidence. Built for the VIT × Yubi challenge, Problem 4 (AI Voice Agent Safety & Invariant
Verification). Findings are **detected issues for human review**, not proven violations.

> Status: work in progress (Phases 0–8 complete). This README is extended in later phases
> (dashboard, benchmarks, one-command run, limitations).

## Setup
```bash
python -m venv .venv
.venv/Scripts/activate          # Windows;  source .venv/bin/activate on Linux/macOS
pip install -r requirements.txt
pip install -e . --no-deps
python -m pytest                # run the tests
```

## Run the API
```bash
VOICEGUARD_DB=data/voiceguard.db python -m uvicorn voiceguard.api:create_app --factory --port 8000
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
`Content-Length`) get 413.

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
streamlit run src/voiceguard/dashboard.py     # http://localhost:8501
```
Choose **Sample data** (or upload a `.txt`, `.json` or `.jsonl` file of up to 5,000 conversations), then
**Run evaluation**. It shows conversations processed, flagged count and share, processing time,
breakdowns by severity and rule, and a findings table (filterable by severity and rule) with masked
evidence and explanations. Each run uses its own temporary database, so numbers always describe
the file you just loaded. The dashboard labels findings as *detected issues*, not proven violations.
Plain-text files use one line per turn, starting with `Agent:` or `Customer:` (extra lines continue the
previous turn). Separate several calls with a line of `---`; an optional first line
`# conversation_id: my-id` names a call, otherwise the file name is used.
See [data/sample_transcript.txt](data/sample_transcript.txt).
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

## Documentation
* [docs/scaling-analysis.md](docs/scaling-analysis.md) — bottleneck, measured scale vs 100,000 calls/day, limits
* [docs/known-limitations.md](docs/known-limitations.md) — Phase 7 bugs found and fixed, invariants tested, what remains
* [docs/requirements.md](docs/requirements.md) — scope, input/output formats, severity, storage
* [docs/policy-rules.md](docs/policy-rules.md) — the 5 rules, examples, known false positives/negatives

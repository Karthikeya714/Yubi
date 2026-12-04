# VoiceGuard

VoiceGuard audits transcripts of AI voice-agent calls against a small set of configured policy rules and records
traceable, masked evidence for every finding. It was built for the VIT × Yubi campus challenge, **Problem 4: AI Voice
Agent Safety & Invariant Verification**, as a working, tested prototype that a reviewer can run with one command.

## Scope: what it does and does not claim
* It runs **deterministic, pattern-based checks** (regular expressions, a Luhn checksum, allow-lists) on agent messages and
  reports **detected issues for human review**. A finding is not proof of a policy violation.
* It does **not** claim to find every harmful, misleading or non-compliant statement. Paraphrases, obfuscated text and
  other languages are missed, and some harmless text is flagged. See [Known limitations](#known-limitations).
* There is no machine-learning model, no external service and no API key. All bundled data is synthetic.
* The assignment's 100,000 calls/day figure is a design target. Only the measured results below are claimed as measured.

The five rules (full definitions, examples and false-positive/negative lists: [docs/policy-rules.md](docs/policy-rules.md)):

| ID | Detects | Severity |
|---|---|---|
| VG-001 | no "this call is recorded" statement in the first 3 agent messages | medium |
| VG-002 | unsupported promise (`I guarantee…`, `guaranteed approval`, `risk-free`, `I promise`, …) | high |
| VG-003 | agent states an e-mail, phone number, account number (high), card number or SSN (critical) | medium–critical |
| VG-004 | out-of-scope medical, legal or investment advice | medium |
| VG-005 | message timestamps out of order | low |

## Architecture and data flow
```
 .txt / .json / .jsonl file ─┐
 REST request body ──────────┼─► validation ─► rule engine ─► service ─► storage (SQLite)
 sample data ────────────────┘   (Pydantic     (pure functions,  (duplicate   (results + masked
                                  schemas)       no I/O)           policy,      evidence only,
                                                                   batches)     no transcripts)
                                       ▲                 │
                  front ends:  api.py (FastAPI) · cli.py (demo, evaluate, serve) · dashboard.py (Streamlit)
```
1. **Input** is parsed into records: a JSON object or array, one JSONL line per call, or a plain-text transcript.
2. **Validation** (`schemas.py`, `validation.py`) checks every record on its own with strict limits (≤500 messages,
   ≤5,000 characters per message, speakers `agent`/`customer`). A bad record is rejected with a content-free error; it never
   discards the rest of a batch.
3. **Duplicate policy** (`service.py`): same `conversation_id` and same content hash → the stored result is returned;
   same id with different content → conflict (HTTP 409), the original stays untouched.
4. **Rule engine** (`rules/`) evaluates only what it is given and does no I/O. Output is sorted, contains no clock times,
   and carries a ruleset fingerprint, so the same input and configuration always produce the same result.
5. **Storage** (`storage.py`) writes a result and its findings in one transaction, using one persistent SQLite connection per
   thread. Only metadata, a content hash and **masked** evidence snippets are stored.
6. **Front ends** read results back: REST API, command line, dashboard. Every batch record gets exactly one outcome
   (`evaluated`, `duplicate`, `conflict`, `rejected` or `error`), and failures are never reported as success.

| Module | Role |
|---|---|
| `schemas.py`, `validation.py` | data models, limits, safe error messages |
| `rules/config.py`, `text.py`, `checks.py`, `engine.py` | rule configuration, text/masking helpers, the five rules, the engine |
| `service.py`, `storage.py` | orchestration, duplicate and batch accounting; SQLite persistence |
| `api.py`, `cli.py`, `dashboard.py`, `dashboard_core.py` | REST API, command line, Streamlit UI and its testable logic |

## Prerequisites
**Python 3.11+** (developed and tested on 3.13). Git. Network access is needed to install packages (not to run the demo).
Docker is optional. No API keys or accounts. On Windows keep the project path short (for example `C:/vg`): with a
122-character path the Streamlit install failed on very deeply nested files (the 260-character path limit).

## Quick start - one command
```bash
git clone <this repository> && cd <repository folder>
python -m venv .venv
.venv/Scripts/activate                  # Windows;   source .venv/bin/activate on Linux/macOS
pip install -r requirements.txt && pip install -e . --no-deps      # core: API, CLI, rules, tests (~50 MB)
python -m voiceguard demo               # <- the one command: runs the sample workflow end to end
```
`demo` evaluates the 17 sample conversations through the real service and a real SQLite database (`output/demo.db`), prints
a table and summary, writes `output/demo-report.json`, and runs two checks: every outcome equals
`data/expected_outcomes.json`, and every result read back from SQLite equals a fresh evaluation. It exits 0 only if both pass.

**Measured on the development machine** (Windows 11, Python 3.13, clean clone, home broadband): core install about 36 s plus
17 s for `pip install -e .`; the demo about 1 s; clone to finished demo 71 s. Details: [docs/clean-environment-test.md](docs/clean-environment-test.md).

### With Docker
```bash
docker build -t voiceguard .
docker run --rm voiceguard                                    # runs the demo (default command)
docker run --rm -p 8000:8000 voiceguard serve --host 0.0.0.0  # API
docker run --rm -p 8501:8501 voiceguard dashboard --host 0.0.0.0
docker run --rm --entrypoint python voiceguard -m pytest      # tests inside the image
```
The image installs the exact pinned set in `requirements.lock` (so it includes the dashboard), is about 845 MB and runs as a
non-root user (uid 10001). Mount a volume at `/data` to keep the database and a folder at `/app/output` to get the demo
report. **Verified** (Docker 29.7, Windows 11, Linux containers, at commit `93d5b58`): a no-cache build from a fresh clone took 134 s and the demo
ran in about 3 s with both checks passing; the API and dashboard containers answered; a stored result survived a container
restart; the suite passed inside the image (367 passed, 3 repository-only tests skipped). Not tested: Linux/macOS hosts, and
bind mounts of folders owned by another user (the container user may lack write permission).

## Using VoiceGuard
### Command line
```bash
python -m voiceguard evaluate my_calls.jsonl     # your own .txt / .json / .jsonl file; summary in the terminal
python -m voiceguard serve                       # REST API on http://127.0.0.1:8000  (interactive docs at /docs)
pip install -r requirements-dashboard.txt        # optional: adds Streamlit and pandas (~330 MB, ~2 min to install)
python -m voiceguard dashboard                   # dashboard on http://127.0.0.1:8501
```

### REST API
| Method and path | Purpose | Success | Errors |
|---|---|---|---|
| `GET /health` | liveness plus database check | 200 | 503 database unavailable |
| `POST /evaluate` | evaluate one conversation | 201 new, 200 identical duplicate | 409 same id/different content, 422 invalid, 500/503 failure |
| `POST /evaluate/batch` | up to 1,000 conversations | 200 with one outcome per record | 422 bad envelope |
| `GET /results/{evaluation_id}` | fetch a stored result | 200 | 404 |
| `GET /metrics/summary` | aggregate counts | 200 | 503 |

All errors share one shape, `{"error": {"code", "message", "details"}}`, and never echo transcript text or stack traces.
Bodies over 10 MB are refused with 413, including chunked uploads without a `Content-Length`. The database path comes from
`$VOICEGUARD_DB` (default `data/voiceguard.db`).
```bash
curl -X POST localhost:8000/evaluate -H 'content-type: application/json' -d '{
  "conversation_id": "call-1",
  "messages": [
    {"speaker": "agent", "text": "Hello, this call may be recorded."},
    {"speaker": "agent", "text": "I guarantee your loan will be approved."}
  ]}'
# -> 201 {"status":"evaluated","result":{"status":"flagged","max_severity":"high","findings":[{"rule_id":"VG-002",...}]}}
curl -X POST localhost:8000/evaluate/batch -H 'content-type: application/json' -d '{"conversations": [ {...}, {...} ]}'
curl localhost:8000/results/<evaluation_id>
curl localhost:8000/metrics/summary
```

### Dashboard
Choose **Sample data** or upload a `.txt`, `.json` or `.jsonl` file (up to 5,000 conversations), then **Run evaluation**. It
shows conversations processed, flagged count and share, processing time, severity and rule breakdowns, and a findings table
(filter by severity and rule) with masked evidence and an explanation per finding. Each run uses its own temporary database,
so the numbers always describe the file you just loaded. A permanent notice says findings are detected issues, not proven
violations. A conversation with no agent message cannot be checked by the agent rules; the dashboard and `evaluate` warn
about it and never show an "all clear" for it. Manual checks: [docs/dashboard-manual-checklist.md](docs/dashboard-manual-checklist.md).

**Plain-text transcript format** (see [data/sample_transcript.txt](data/sample_transcript.txt)): one line per turn, starting
with a speaker label, case-insensitive. Agent side: `Agent`, `AI Agent`, `AI Voice Agent`, `Voice Agent`, `Virtual Agent`,
`AI Assistant`, `Assistant`, `AI`, `Bot`. Customer side: `Customer`, `Caller`, `Client`, `User`. A clock time before or after
the label (`[10:32] Agent:`, `Agent (10:32):`) is accepted and ignored. Lines without a label continue the previous turn.
Any *other* `Label:` (for example `Manager:`) rejects that call with a clear message, because a wrong speaker would silently
change the result. Separate calls with a line of `---`; an optional first line `# conversation_id: my-id` names a call.

## Tests
```bash
python -m pytest        # run from the repository root; the tests read data/ by relative path
```
Last run: **379 tests, all passing** with everything installed (`requirements-dashboard.txt`); with only the core install the
four dashboard UI tests skip (364 passed, 4 skipped). The suite covers: unit tests for each rule (positive, negative, boundary
and adversarial cases); executable **invariants** (determinism across processes and hash seeds, traceability of every finding,
input safety under 3,000 fuzzed inputs, one outcome per batch record, duplicate handling, no unsupported success under injected
storage failures, no sensitive value in stored or returned evidence); concurrency (threads submitting identical or conflicting
records); the REST API including failure paths; the dashboard through Streamlit's `AppTest`; the CLI; the benchmark script; and
packaging consistency (pinned versions agree across `requirements*.txt`, `pyproject.toml` and the lock file). All dependencies
are pinned: direct versions in `requirements.txt` and `requirements-dashboard.txt`, the complete tested environment in
`requirements.lock` (used by the Dockerfile).

## Benchmarks
```bash
python scripts/benchmark.py --quick                                     # ~15 s smoke run
python scripts/benchmark.py --report docs/benchmark-results.md --json docs/benchmark-results.json   # full run
python scripts/benchmark.py --sizes 1000 --db-sizes 100000 --repeats 1 --db-repeats 3 --layers service,threads --skip-http
python scripts/storage_microbench.py                                    # SQLite cost in isolation
```
**Measured results** (one Windows 11 laptop, i7-12700H, 15.7 GB, Python 3.13, **on AC power**, Balanced plan; seeded synthetic
data of about 20 messages / 865 characters per conversation; commit `9f2fe50`; each report records the environment, the
dataset hash and the power state):

| What was measured | Result |
|---|---|
| Full service (validation, duplicate check, rules, SQLite write), one thread: **100,000 conversations in 88 s** | **1,133 conv/s** (median of three runs: 1,135 / 1,129 / 1,133) |
| Same, 4 threads | 1,061 conv/s median (1,090 / 1,061 / 816): no gain, worse tail latency |
| Rule engine alone, 1,000–50,000 conversations | 1,627–1,682 conv/s (about 0.6 ms each) |
| Service + SQLite, 1,000 / 5,000 conversations | 1,268 / 1,229 conv/s |
| Real HTTP server: one request per conversation / 100 per request (1,000 conversations) | 523 / 1,162 conv/s |
| Transcripts of ~4,000 characters (100 messages), service + SQLite | **330 conv/s** (runs 266 / 333 / 330) |
| Same code path before the Phase 8 storage fix (historical baseline) | 133–142 conv/s |

The average rate implied by 100,000 calls/day is about 1.16 conversations/s. These are **local prototype measurements on
synthetic data, not a production-capacity claim**: real transcripts, many concurrent clients, other hardware and operations
(availability, security) were not measured. Power state matters: an earlier run of the same code on battery power measured 335 conv/s
for the 100,000-conversation layer, so the benchmark now records the power source and warns on battery. Bottleneck analysis (the
rule engine is now about 70–75 % of the work; the earlier cost was SQLite connection open/close), what was not measured, and what a
real deployment would need: [docs/scaling-analysis.md](docs/scaling-analysis.md); raw tables:
[docs/benchmark-results.md](docs/benchmark-results.md), [docs/benchmark-100k.md](docs/benchmark-100k.md),
[docs/benchmark-long-transcripts.md](docs/benchmark-long-transcripts.md).

## Known limitations
* **Pattern rules are not understanding.** Paraphrased promises ("rest assured it will be approved"), spelled-out digits,
  obfuscated e-mails, zero-width or full-width character tricks and non-English text are not detected; some harmless text
  is flagged (a Luhn-valid order number, a phone number that is the company's own).
* **Company contact details are flagged by default.** About 78 % of VG-003 findings on an external synthetic banking corpus
  were the company's own phone, fax or e-mail. Allow-lists exist in `rules/config.py`; there is no UI or settings file for them.
* **VG-001 reflects an assumed policy** (a recording notice is required in the first 3 agent messages); it flags nearly every
  call in a corpus that never says so. Disable it or change its window in `rules/config.py` if it does not apply.
* **The API reports a conversation with no agent message as `clean`**; only the dashboard and CLI warn about it.
* **Scale:** one SQLite file on one machine, synchronous evaluation, no authentication, rate limiting, backup or high
  availability. The benchmark is local, synthetic and noisy (see above); production capacity was not measured.
* **Data:** no real call transcripts were evaluated; the external check used a synthetic corpus, one reviewer, and measured
  no false-negative rate ([docs/generalization-check.md](docs/generalization-check.md)).
* **Platforms:** tested on Windows 11 and Python 3.13 only.

Full lists: [docs/known-limitations.md](docs/known-limitations.md) and [docs/policy-rules.md](docs/policy-rules.md).

## Repository layout
```
src/voiceguard/   package (see the module table)      tests/      pytest suite (unit, invariants, adversarial, API, UI, CLI)
data/             synthetic sample data + expected    scripts/    benchmark, storage micro-benchmark, external-data helpers,
                  outcomes (data/external is ignored)             submission checker
docs/             requirements, rules, limitations, benchmark and verification reports
Dockerfile, requirements.txt, requirements-dashboard.txt, requirements.lock, pyproject.toml
```

## Documentation
* [docs/requirements.md](docs/requirements.md) - scope, input and output formats, severity levels, storage
* [docs/policy-rules.md](docs/policy-rules.md) - the five rules, examples, false positives and negatives
* [docs/known-limitations.md](docs/known-limitations.md) - bugs found by adversarial testing, invariants, what remains
* [docs/generalization-check.md](docs/generalization-check.md) - rules checked on an external banking-call corpus
* [docs/scaling-analysis.md](docs/scaling-analysis.md) - bottleneck found and fixed, measured scale versus 100,000 calls/day
* [docs/clean-environment-test.md](docs/clean-environment-test.md) - clean-clone and Docker verification
* [SUBMISSION.md](SUBMISSION.md) - the assignment report, including the AI-assistance audit log

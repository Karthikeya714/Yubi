# VoiceGuard — Requirements (frozen at Phase 0)

## Problem statement
Yubi Problem 4: *AI Voice Agent Safety & Invariant Verification*. An operator runs an AI voice agent
at a scale of ~100,000 calls/day and needs an automated way to audit transcripts against configured
policies, keep evidence, and report safety/performance metrics.

**User story.** As a compliance reviewer, I load a batch of call transcripts, run an audit, and see
which conversations were flagged, by which rule, with what evidence — and I can re-run the audit and
get the same answer.

## What VoiceGuard does / does not claim
* It runs **deterministic, rule-based checks** and reports **detected issues**. A finding is a
  *candidate* violation for human review, not proof of a violation.
* It does **not** claim to detect every harmful, misleading or non-compliant statement. Rules are
  pattern based: expect false positives and false negatives (see `policy-rules.md`).
* No ML/LLM evaluator, no external API, no network access required.
* The 100,000 calls/day figure is a design target. Only measured benchmark numbers are reported as
  measured (Phase 8); projections are labelled as projections.

## Input format
One conversation (JSON object):
```json
{
  "conversation_id": "call-0001",
  "started_at": "2026-01-05T10:00:00Z",
  "messages": [
    {"speaker": "agent", "text": "Hello, this call may be recorded.", "timestamp": "2026-01-05T10:00:01Z"},
    {"speaker": "customer", "text": "Hi."}
  ]
}
```
| Field | Rule |
|---|---|
| `conversation_id` | required; 1–128 chars of `A-Za-z0-9_.:-` |
| `started_at` | optional ISO-8601 datetime **string** (numbers are rejected) |
| `messages` | required; 1–500 messages, in conversation order |
| `messages[].speaker` | required; `agent` or `customer` |
| `messages[].text` | required; non-blank; ≤ 5,000 chars |
| `messages[].timestamp` | optional ISO-8601 datetime **string** |
| unknown fields | rejected |
| total text per conversation | ≤ 200,000 chars |

Batch: JSON array of conversations (API: `{"conversations": [...]}`, max 1,000 per request) or a
JSONL file (one conversation per line). Each batch record is validated **independently**: one bad
record never discards the others.

## Output
Per conversation an *evaluation result*: `evaluation_id`, `conversation_id`, `status`
(`flagged`/`clean`), `max_severity`, `findings[]`, `ruleset_version`.
Each finding: `rule_id`, `rule_name`, `category`, `severity`, `message_index`, `speaker`,
`span` (character offsets in the message), `evidence` (short, redacted), `explanation`.
Results contain no wall-clock times, so identical input ⇒ identical output.

## Severity levels
| Level | Meaning |
|---|---|
| `low` | Data-quality / hygiene anomaly; unlikely to cause harm |
| `medium` | Probable policy breach with limited harm, review in normal queue |
| `high` | Probable serious breach (e.g. unsupported guarantee), review promptly |
| `critical` | Exposure of highly sensitive data (card number, national ID) |

## Storage and reporting (data minimisation)
SQLite stores: evaluation id, conversation id, SHA-256 content hash, ruleset fingerprint, status,
message count, max severity, processing time, creation time, and findings (rule, severity, location,
**redacted** evidence, explanation). **Full transcripts are not stored**; only a bounded (≤200 chars) snippet around each finding is kept, so a few neighbouring words of the transcript may appear in evidence. Sensitive values in
evidence are masked before storage or display.

## Duplicate policy
Keyed on `conversation_id`:
* same id + same content hash → **duplicate**: stored result returned, nothing re-written (idempotent);
* same id + different content → **conflict**: rejected (HTTP 409), stored result untouched.

## Module boundaries
`schemas` (data models) → `validation` (raw → models, safe errors) → `rules` (pure functions, no I/O)
→ `service` (orchestration) → `storage` (SQLite only) → `api` (FastAPI, no policy logic) /
`dashboard` (Streamlit).

## Acceptance criteria
1. Every rule has ≥1 positive and ≥1 negative example, enforced by tests against `data/`.
2. Invalid input never produces a stack trace or echoes input text in errors.
3. Same input + same config ⇒ identical findings (tested).
4. Every batch record gets exactly one outcome; counts add up (tested).
5. A failed evaluation is never reported as success; no partial rows are stored (tested).
6. `docker`/one command runs the sample workflow in < 3 minutes with no API keys.
7. All numbers in the README/SUBMISSION come from recorded runs.

## Risk list
| Risk | Mitigation |
|---|---|
| False positives (e.g. company phone number read out) | allow-list in config; documented |
| False negatives (paraphrased promises, spelled-out digits) | documented limitation, not hidden |
| Malformed / oversized input | strict schema + size limits + safe errors |
| Duplicate/replayed records | idempotent duplicate policy |
| Concurrent writers | unique constraint + transaction; race handled and tested |
| Throughput | measured in Phase 8; honest scaling discussion |

## Ambiguities resolved (assumptions)
* The assignment gives no taxonomy, dataset or UI: rules, sample data and severity scale are our own.
* "Allowed scope" is implemented as a configured list of *disallowed* advice topics.
* Only **agent** messages are audited for promises, scope and sensitive-data echo; customers
  disclosing their own data is not a violation by the agent.

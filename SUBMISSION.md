# VoiceGuard — Submission

- **Problem:** 4 — AI Voice Agent Safety & Invariant Verification
- **Candidate name:** [FILL: candidate name]
- **Institution / roll no.:** [FILL: institution and roll number]
- **GitHub repository:** https://github.com/Karthikeya714/Yubi
- **Target commit:** [FILL: final commit SHA, set at freeze]

## 1. Problem Definition
Operators of AI voice agents (target: 100,000 calls/day) need repeatable, explainable audits of call transcripts against stated policies. The assignment fixes no taxonomy, dataset or stack, so scope was frozen first: five deterministic rules, four severity levels, and one explicit claim: findings are *detected issues for human review*, not proven violations.

## 2. Solution Approach with Use Case
A compliance reviewer loads transcripts (text, JSON, JSONL or API). VoiceGuard validates each record, applies five rules (missing recording notice, unsupported promise, sensitive-data exposure, out-of-scope advice, timestamp order), stores masked evidence, and reports counts, filters and explanations. Example: an agent says "I guarantee approval" and reads out an account number: flagged high, evidence masked.

## 3. User Interface Design
A Streamlit dashboard: choose sample or upload, run, then see processed and flagged counts, processing time, severity and rule tables, and a filterable findings table with evidence and "why flagged". A fixed banner says findings are not proven violations; a conversation with no agent message triggers a warning, never an "all clear". A CLI and REST API cover non-UI use.

## 4. System Architecture and Technical Approach
Python 3.13: Pydantic validation, then a pure rule engine (regex, Luhn, allow-lists; no I/O), a service (duplicate policy, batch accounting), SQLite (one persistent connection per thread), and FastAPI, CLI and Streamlit front ends. Results carry no timestamps, so identical input and configuration give identical output. Evidence is masked before storage; transcripts are not stored. Dependencies are pinned and a Docker image runs the demo by default.

## 5. Invariants, Concurrency and Edge Conditions
379 tests include executable invariants: determinism (across processes and hash seeds), traceability, input safety (3,000 fuzzed inputs), one outcome per batch record, duplicate handling (same id and content returns the stored result; changed content gives 409), no unsupported success (injected storage failures), and no secret in stored or returned evidence. Concurrent identical submissions store exactly once. Adversarial probing found and fixed six defects, including leaking evidence, a quadratic regex and a chunked-upload size bypass.

## 6. Empirical Benchmarks and Performance Metrics
Seeded synthetic data (about 20 messages per call), i7-12700H laptop on AC power, Windows 11. One thread evaluated and stored 100,000 conversations in 88 s (1,133 conv/s, median of three runs); with ~4,000-character transcripts, 330 conv/s. Before the storage fix the same path managed 133–142 conv/s. A first run on battery power measured 335 conv/s, so power state is now recorded. One machine only; no real call corpus.

## 7. Trade-Off Analysis and Scalability Limits
Simple patterns give determinism and explainability but miss paraphrases and over-flag harmless text: about 78% of sensitive-data findings on an external synthetic corpus were the company's own contact details. SQLite keeps setup trivial but is one file on one machine; threads gave no gain (consistent with the GIL and SQLite's single writer). The rule engine is now about 70–75% of the work. 100,000 calls/day averages 1.16 conversations/s, but concurrent clients, real transcripts and availability were not measured. Recommended: worker processes, a queue, a server database.

## 8. AI Assistance Audit Log
**Tools:** Claude Sonnet 5.5 (`claude-sonnet-5-5`) in Claude Code (VS Code) wrote the code, tests and documents under the candidate's phase-by-phase direction. Also used: Python, pytest, Docker Desktop, Hugging Face's public datasets API.

**Flaws found:**
1. The AI's text parser knew only `Agent:`/`Customer:`. The candidate's pasted `AI Agent:` transcript became one customer message and showed "no issues". Fixed with label aliases, rejection of unknown labels, a no-agent-message warning and regression tests.
2. The AI blamed SQLite WAL checkpoints for slow storage. An experiment disproved it; a micro-benchmark showed connection open/close cost; persistent connections gave about 9× throughput.
3. Adversarial tests exposed evidence-masking leaks and a slow regex the AI wrote; fixed with regression tests.

Smaller errors (wrong expected counts, a battery-throttled benchmark) were caught by independent checks and re-measured.

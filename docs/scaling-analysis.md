# VoiceGuard — bottleneck and scaling analysis

Everything numeric here comes from the recorded runs in this folder. **Measured** means a run of
`scripts/benchmark.py` on the machine below. **Assumption** and **not measured** are labelled. Nothing here
proves production-scale capacity.

| Run | File | Code |
|---|---|---|
| Baseline (before storage change) | [benchmark-baseline.md](benchmark-baseline.md) | `b8fbb43` |
| After storage change | [benchmark-results.md](benchmark-results.md) | `10535fd` |
| 100,000 conversations | [benchmark-100k.md](benchmark-100k.md) | `10535fd` |
| 5× longer transcripts | [benchmark-long-transcripts.md](benchmark-long-transcripts.md) | `10535fd` |
| Storage micro-benchmark | `python scripts/storage_microbench.py` | `scripts/storage_microbench.py` |

> **Note on the ruleset:** the recorded runs below were made before the Phase 8b rule refinements
> ([generalization-check.md](generalization-check.md)); their findings counts belong to that earlier ruleset
> (see the ruleset fingerprint and commit in each file). A same-machine A/B afterwards showed the engine about
> 15-25 % slower in the median with the refined rules, so the throughput figures here are somewhat optimistic for
> the current code. The 100,000-conversation run was not repeated.

Machine: Windows 11 laptop, 12th-gen Intel i7-12700H (20 logical cores), 15.7 GB RAM, Python 3.13.1,
SQLite 3.45.3, other applications were running (at least the IDE). Data: seeded synthetic conversations, about 20 messages and
865 characters each (long-transcript run: about 100 messages and 4,100 characters), roughly 23 % of which contain
at least one finding.

## 1. What the benchmark measures
Layers, all on the same dataset, with every layer cross-checked (all conversations evaluated; flagged and finding
counts identical across layers): rule engine only; validation + engine; the full service with SQLite; the same from
4 threads; a real uvicorn process called one request at a time; the same with 100-conversation batch requests.
Per-item latencies are timed around each call; HTTP batch reports per-request latency only.

## 2. Bottleneck found and fixed (before → after)
**Baseline.** The full service handled about **135–140 conversations/s (≈7 ms each)**, although the rule engine needs
only about 0.5 ms. A cProfile run (14 ms/conversation under profiling overhead) put roughly 80 % of the time in
SQLite `close()`, `commit()` and `connect()`: the old `Storage` opened and closed a connection for every operation,
twice per conversation.

**Hypothesis tested and rejected.** I first suspected the WAL checkpoint that happens when the last connection closes.
Holding an extra "anchor" connection open did not help consistently (baseline 140 vs 142 and 94 vs 133 conv/s; after
the fix 1,311 vs 1,301, 1,277 vs 1,159 and 1,363 vs 1,107), so it is within run-to-run noise and the idea is not supported.

**What the micro-benchmark shows.** In isolation, one row per transaction costs several milliseconds with a new
connection per operation (about 4–10 ms/op across three runs) but about 0.05–0.08 ms with one persistent connection;
merely opening, reading and closing costs 1.4–2.6 ms. The cost is connection open/close, not the commit. I have only measured this on
Windows; I did not isolate whether the file system or antivirus scanning causes it, and Linux may differ.

**Fix.** `Storage` keeps one persistent SQLite connection per thread (closed when the thread ends or on `close()`).
All 264 tests pass with it, and the test suite itself got faster (89 s → 24 s).

| Measured (conv/s) | Baseline | After |
|---|---|---|
| Service + SQLite, 1,000 / 5,000 conversations | 142 / 133 | 1,301 / 1,159 |
| HTTP, one request per conversation (1,000) | 72 | 515 |
| HTTP, 100 conversations per request (1,000) | 89 | 1,115 |
| Rule engine only (headline runs, 1,000–50,000) | 1,608–2,047 | 1,590–2,066 (unchanged, as expected) |

## 3. The current bottleneck
Per conversation the engine takes about 0.5–0.65 ms and the full service about 0.77–0.9 ms, so the **Python
rule engine is now roughly 70 % of the work** (CPU-bound regex scanning, one core). Throughput falls with transcript
length: at about 4,100 characters per conversation the service measured **424 conv/s** (engine alone 475/s).

**Threads do not help.** 4 worker threads gave 1,234 vs 1,107 conv/s at 100,000 conversations (within the ±20 %
run-to-run variation) and made tail latency much worse (p99 ≈ 50 ms, maximum 1.2–1.6 s, against p99 ≈ 1.5 ms single-threaded):
the Python GIL serialises the regex work and SQLite allows one writer. Occasional single-request stalls also occur
in the sequential layer (maximum 229 ms at 100,000); I did not isolate the cause.

## 4. Measured scale versus the 100,000 calls/day target
* **Measured:** 100,000 conversations were evaluated and stored in **90.3 s** by one process on one thread
  (1,107 conv/s; 32,079 findings recorded; all validity checks passed), which is about 0.1 % of a day.
* The average rate implied by the target is 100,000 / 86,400 s ≈ **1.16 conversations/s**.
* **Arithmetic from a measured rate (not a separate run):** at the long-transcript rate of 424 conv/s, 100,000
  conversations would take about 236 s.
* **Assumption, not data:** even if a day's calls were squeezed into one hour (≈ 28/s), the measured long-transcript
  rate would still be about 15× higher.

So on this machine and this synthetic data, the prototype's *rule evaluation and storage* are not the limiting
factor for 100,000 calls/day. That is not the same as saying the system is production-ready.

## 5. What is **not** measured or not covered
* **Real transcripts.** Real call text, length distribution, languages and speech-to-text noise are unknown. Measured
  cost grows with length (see the long-transcript run), and the rules were never run on real data.
* **Concurrent clients.** The HTTP layers use one client. Behaviour with many simultaneous API clients, slow clients,
  or large bursts was not load-tested.
* **Network, other hardware, other OS, cold caches, disk type** (the database lived in the OS temp folder).
* **Run-to-run variation is about ±20 %** (engine layers ranged 1,432–2,211 conv/s for identical code), and the
  SQLite layers were run once each; differences smaller than that are not meaningful.
* **Operations:** no authentication, rate limiting, monitoring, retention policy, backups or high availability exist.
  A single SQLite file on one machine is a single point of failure.
* **Ingestion:** transcripts are assumed to arrive as ready text. Audio capture and transcription are out of scope.

## 6. What would be needed for a real 100,000 calls/day deployment (recommendations, not built)
1. Run several worker **processes** (not threads) for the CPU-bound rule engine; measure the speed-up per core.
2. Put a durable queue between ingestion and workers, so bursts are absorbed and failed items are retried.
3. Move storage from one SQLite file to a server database (for example PostgreSQL) for concurrent writers,
   backup, replication and retention; keep the duplicate policy via a unique constraint.
4. Batch commits for bulk ingestion (one transaction for many rows measured 0.012 ms/row in the micro-benchmark, against
   0.08 ms/row for one commit per row, at the cost of the per-record isolation the current design deliberately keeps).
5. Add rate limiting, authentication, metrics and alerting; test with real transcripts, concurrent clients and
   realistic burst shapes; then re-run this benchmark on the target hardware.

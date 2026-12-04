# VoiceGuard — bottleneck and scaling analysis

Everything numeric here comes from the recorded runs in this folder. **Measured** means a run of `scripts/benchmark.py`
on the machine below; **assumption** and **not measured** are labelled. Nothing here proves production-scale capacity.

| Run | File | Code | Power |
|---|---|---|---|
| Final runs (quoted below) | [benchmark-results.md](benchmark-results.md), [benchmark-100k.md](benchmark-100k.md), [benchmark-long-transcripts.md](benchmark-long-transcripts.md) | `9f2fe50`, working tree clean, ruleset `e6e275b1b3e33b24` | AC power at start and end |
| Baseline before the storage fix (historical) | [benchmark-baseline.md](benchmark-baseline.md) | `b8fbb43` | not recorded |
| Storage micro-benchmark | `python scripts/storage_microbench.py` | `scripts/storage_microbench.py` | n/a |

Machine: Windows 11 laptop, 12th-gen Intel i7-12700H (20 logical cores), 15.7 GB RAM, Python 3.13.1, SQLite 3.45.3, Balanced power
plan, other applications open (at least the IDE). Data: seeded synthetic conversations, about 20 messages and 865 characters
each (long-transcript runs: about 100 messages and 4,073 characters), roughly 23 % of which contain at least one finding.

## 1. What the benchmark measures
Layers, all on the same dataset and cross-checked (every conversation evaluated; flagged and finding counts identical across
layers): rule engine only; validation + engine; the full service with SQLite (validation, duplicate lookup, rules, write); the same
from 4 threads; a real uvicorn process called one request per conversation; and with 100-conversation batch requests. Per-item
latencies are timed around each call; HTTP batch reports per-request latency only. The report records whether the machine was on
AC or battery power at the start and the end, and warns when it was not on AC.

## 2. Bottleneck found and fixed (before → after)
**Baseline.** The full service handled about **133–142 conversations/s (≈7 ms each)**, although the rule engine needs only about
0.5 ms. A cProfile run (14 ms/conversation under profiling overhead) put roughly 80 % of the time in SQLite `close()`, `commit()`
and `connect()`: the old `Storage` opened and closed a connection for every operation, twice per conversation.

**Hypothesis tested and rejected.** I first suspected the WAL checkpoint that happens when the last connection closes. Holding an
extra "anchor" connection open did not help consistently (baseline 140 vs 142 and 94 vs 133 conv/s, so within noise); the idea is
not supported.

**What the micro-benchmark shows.** In isolation, one row per transaction costs several milliseconds with a new connection per
operation (about 4–10 ms/op across three runs) but about 0.05–0.08 ms with one persistent connection; merely opening, reading and
closing costs 1.4–2.6 ms. The cost is connection open/close, not the commit. I measured this only on Windows and did not isolate
whether the file system or antivirus scanning causes it; Linux may differ.

**Fix.** `Storage` keeps one persistent SQLite connection per thread (closed when the thread ends or on `close()`), and the test
suite kept passing (it also got faster).

| Measured, conversations/s | Baseline (`b8fbb43`) | Final (`9f2fe50`) |
|---|---|---|
| Service + SQLite, 1,000 / 5,000 conversations | 142 / 133 | 1,268 / 1,229 |
| HTTP, one request per conversation (1,000) | 72 | 523 |
| HTTP, 100 conversations per request (1,000) | 89 | 1,162 |

## 3. The current bottleneck
Per conversation the rule engine takes about **0.60–0.62 ms** (1,627–1,682 conv/s at 1,000–50,000 conversations; three runs within
about 3 % of each other) and the full service about **0.79–0.88 ms**, so the Python rule engine is now roughly 70–75 % of the work
(CPU-bound regex scanning on one core). Throughput falls with transcript length: at about 4,073 characters (100 messages) per
conversation the service measured **330 conv/s** (runs 266, 333, 330).

**Threads do not help.** At 100,000 conversations, 4 worker threads gave a median of **1,061 conv/s** against **1,133** for one
thread, with a much wider spread (1,090 / 1,061 / 816 against 1,135 / 1,129 / 1,133) and far worse tail latency (p99 49.8 ms and a
maximum of 2.76 s, against p99 1.5 ms and a maximum of 244 ms single-threaded). The Python GIL serialises the regex work and SQLite
allows one writer. The single stall of 244 ms in the sequential run was not investigated.

## 4. Measured scale versus the 100,000 calls/day target
* **Measured:** 100,000 conversations were evaluated and stored in **88 s** by one process on one thread (median of three runs,
  1,133 conv/s; 23,229 conversations flagged, 32,029 findings; all validity checks passed). That is about 0.1 % of a day.
* The average rate implied by the target is 100,000 / 86,400 s ≈ **1.16 conversations/s**.
* **Arithmetic from a measured rate (not a separate run):** at the long-transcript rate of 330 conv/s, 100,000 conversations would
  take about 303 s.
* **Assumption, not data:** even if a day's calls were squeezed into one hour (≈ 28/s), the measured long-transcript rate would still
  be about 12× higher.

So on this machine and this synthetic data, rule evaluation and storage are not the limiting factor for 100,000 calls/day. That is
not the same as saying the system is production-ready.

## 5. Power state matters (a measurement error found and corrected)
An earlier full re-run of the same code, made while the laptop was **on battery power**, measured the single-thread 100,000-conversation
layer at **335 conv/s** (and engine throughput that swung about 3× between sizes), while the next layers of that run, and the final run on
AC power, gave about 1,100–1,200. The benchmark did not record the power source at that time. It now records it at the start and
the end of every run and prints a warning in the report when the run was on battery. The battery-powered figures were discarded and the
runs repeated on AC power; on AC the three 100,000-conversation runs agree within 0.5 %. An earlier set of runs at commit `10535fd` (before
the rule refinements described in [generalization-check.md](generalization-check.md)), whose power state was not recorded, gave 1,107 conv/s for
the same layer. A same-machine A/B test had shown the refined rules making the engine itself about 15–25 % slower in the median, yet the
final AC-power figure (1,133) is not lower than that earlier one, so any end-to-end cost of the extra patterns is smaller than the
noise between those two runs; the two sets are not a controlled comparison.

## 6. What is **not** measured or not covered
* **Real transcripts.** Real call text, length distribution, languages and speech-to-text noise are unknown; the rules were never run
  on real calls.
* **Concurrent clients.** The HTTP layers use one client. Behaviour with many simultaneous clients, slow clients or bursts was not
  load-tested.
* **Other hardware, other OS, cold caches, disk type** (the database lived in the OS temp folder), and the Balanced power plan versus a
  high-performance plan.
* **Variation:** on AC power the repeats were tight (engine within about 3 %, 100,000-conversation runs within 0.5 %), but the
  long-transcript service layer varied from 266 to 333 conv/s across three runs, and the SQLite layers at 1,000–5,000 conversations
  were run once each.
* **Operations:** no authentication, rate limiting, monitoring, retention policy, backups or high availability. A single SQLite file on
  one machine is a single point of failure.
* **Ingestion:** transcripts are assumed to arrive as ready text; audio capture and transcription are out of scope.

## 7. What would be needed for a real 100,000 calls/day deployment (recommendations, not built)
1. Run several worker **processes** (not threads) for the CPU-bound rule engine; measure the speed-up per core.
2. Put a durable queue between ingestion and workers, so bursts are absorbed and failed items are retried.
3. Move storage from one SQLite file to a server database (for example PostgreSQL) for concurrent writers, backup, replication and
   retention; keep the duplicate policy via a unique constraint.
4. Batch commits for bulk ingestion (one transaction for many rows measured 0.012 ms/row in the micro-benchmark, against 0.08 ms/row
   for one commit per row, at the cost of the per-record isolation the current design deliberately keeps).
5. Add rate limiting, authentication, metrics and alerting; test with real transcripts, concurrent clients and realistic burst shapes;
   then re-run this benchmark on the target hardware on AC power.

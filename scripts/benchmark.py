#!/usr/bin/env python
"""Reproducible benchmark for VoiceGuard.

    python scripts/benchmark.py                       # default sizes (several minutes)
    python scripts/benchmark.py --quick               # tiny smoke run (seconds)
    python scripts/benchmark.py --report docs/benchmark-results.md --json docs/benchmark-results.json

What is measured (each layer on the *same* seeded synthetic dataset):
  engine            rule engine only, conversations already parsed, no I/O
  validate+engine   raw dict -> validation -> rule engine, no database
  service+sqlite    EvaluationService.evaluate(): validation, duplicate lookup, rules, SQLite write
  service x N thr   the same, from N worker threads against one SQLite file
  service+anchor    EXPERIMENT: same as service+sqlite but the benchmark keeps one extra SQLite
                    connection open (tests the "WAL checkpoint on every close" hypothesis; the
                    shipped Storage does NOT do this)
  http single       real uvicorn process, one POST /evaluate per conversation (keep-alive client)
  http batch        real uvicorn process, POST /evaluate/batch with 100 conversations per request

Latency percentiles are per item for the in-process layers and for http single (each call is timed
individually with perf_counter_ns). For http batch only per-request latency is meaningful, and it is
reported as such. Every layer is checked for correctness (all conversations evaluated, flagged and
finding counts equal across layers); any mismatch makes the script exit non-zero.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import math
import os
import platform
import random
import re
import socket
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voiceguard.rules import RuleEngine  # noqa: E402
from voiceguard.service import EvaluationService  # noqa: E402
from voiceguard.storage import Storage  # noqa: E402
from voiceguard.validation import parse_conversation  # noqa: E402

# ----------------------------------------------------------------------------- dataset
AGENT = [
    "Thank you for calling, how can I help you today?", "I can look into that for you right away.",
    "Could you please confirm the last four digits of your account?", "Let me check the details on my screen.",
    "Your request has been logged and you will receive an update shortly.", "I understand, that must be frustrating.",
    "The next available appointment is on Thursday afternoon.", "You can also manage this from the mobile app.",
    "Is there anything else I can help you with?", "I have updated your preferences as requested.",
    "That fee is explained in your account terms and conditions.", "Thank you for your patience while I checked.",
]
CUSTOMER = [
    "Hi, I have a question about my account.", "Yes, that is correct.", "I was charged twice last month.",
    "Can you tell me when it will be fixed?", "Okay, that works for me.", "I would like to change my address.",
    "No, that is everything, thanks.", "Sorry, could you repeat that please?", "My reference number is 48213.",
    "I called yesterday about the same thing.", "Great, thank you for the help.", "Alright, I will wait.",
]
VIOLATIONS = [
    "I guarantee your application will be approved.", "It is completely risk-free for you.",
    "I have emailed the details to alex.morgan@example.com.", "The card on file is 4111 1111 1111 1111.",
    "You should take two tablets of ibuprofen twice a day.", "You can reach me on +1 415 555 0199.",
    "You should invest in technology stocks.", "Your number is 123-45-6789, correct?",
]
DISCLOSURE = "Hello, this call may be recorded for quality purposes."


def generate_dataset(n: int, seed: int = 42, mean_messages: int = 20, violation_rate: float = 0.15) -> list[dict]:
    """Deterministic synthetic conversations (same seed -> byte-identical dataset)."""
    rng = random.Random(seed)
    out = []
    for i in range(n):
        k = min(500, max(2, round(rng.gauss(mean_messages, mean_messages / 3))))
        msgs = [{"speaker": "agent" if j % 2 == 0 else "customer",
                 "text": rng.choice(AGENT if j % 2 == 0 else CUSTOMER)} for j in range(k)]
        if rng.random() < 0.9:
            msgs[0]["text"] = DISCLOSURE + " " + msgs[0]["text"]
        if rng.random() < violation_rate:
            agent_idx = [j for j in range(k) if j % 2 == 0]
            for _ in range(rng.randint(1, 2)):
                msgs[rng.choice(agent_idx)]["text"] += " " + rng.choice(VIOLATIONS)
        out.append({"conversation_id": f"bench-{seed}-{i}", "messages": msgs})
    return out


def dataset_stats(raws: list[dict]) -> dict:
    blob = "\n".join(json.dumps(r, sort_keys=True) for r in raws).encode()
    msgs = sum(len(r["messages"]) for r in raws)
    chars = sum(len(m["text"]) for r in raws for m in r["messages"])
    return {"conversations": len(raws), "messages": msgs, "characters": chars,
            "avg_messages_per_conversation": round(msgs / len(raws), 2),
            "avg_chars_per_conversation": round(chars / len(raws), 1),
            "sha256": hashlib.sha256(blob).hexdigest()}


# ----------------------------------------------------------------------------- stats helpers
def pct(sorted_ns: list[int], p: float) -> float:
    """Nearest-rank percentile in milliseconds."""
    idx = max(0, math.ceil(p / 100 * len(sorted_ns)) - 1)
    return sorted_ns[idx] / 1e6


def summarize_run(n: int, elapsed: float, lat_ns: list[int] | None, flagged: int, findings: int,
                  evaluated: int) -> dict:
    d = {"n": n, "elapsed_s": round(elapsed, 4), "throughput_per_s": round(n / elapsed, 1),
         "mean_ms": round(1000 * elapsed / n, 4), "evaluated": evaluated, "flagged": flagged, "findings": findings}
    if lat_ns:
        s = sorted(lat_ns)
        d.update(p50_ms=round(pct(s, 50), 4), p95_ms=round(pct(s, 95), 4), p99_ms=round(pct(s, 99), 4),
                 max_ms=round(s[-1] / 1e6, 4))
    return d


def aggregate(runs: list[dict]) -> dict:
    """Headline = the median run by throughput; all runs' throughputs are kept."""
    runs_sorted = sorted(runs, key=lambda r: r["throughput_per_s"])
    head = dict(runs_sorted[len(runs_sorted) // 2])
    head["runs"] = len(runs)
    head["throughput_all_runs_per_s"] = [r["throughput_per_s"] for r in runs]
    return head


# ----------------------------------------------------------------------------- layers
def layer_engine(raws):
    engine = RuleEngine()
    convs = [parse_conversation(r) for r in raws]          # parsing is outside the timed region
    lat, flagged, findings = [], 0, 0
    t0 = time.perf_counter()
    for c in convs:
        a = time.perf_counter_ns()
        res = engine.evaluate(c)
        lat.append(time.perf_counter_ns() - a)
        flagged += res.status == "flagged"
        findings += res.finding_count
    return summarize_run(len(raws), time.perf_counter() - t0, lat, flagged, findings, len(raws))


def layer_validate_engine(raws):
    engine = RuleEngine()
    lat, flagged, findings = [], 0, 0
    t0 = time.perf_counter()
    for r in raws:
        a = time.perf_counter_ns()
        res = engine.evaluate(parse_conversation(r))
        lat.append(time.perf_counter_ns() - a)
        flagged += res.status == "flagged"
        findings += res.finding_count
    return summarize_run(len(raws), time.perf_counter() - t0, lat, flagged, findings, len(raws))


def layer_service(raws, tmp: str, threads: int = 1, anchor: bool = False):
    db = os.path.join(tmp, f"svc-{time.time_ns()}.db")
    svc = EvaluationService(Storage(db))
    held = sqlite3.connect(db) if anchor else None          # experiment: keeps the WAL file alive
    try:
        def one(raw):
            a = time.perf_counter_ns()
            out = svc.evaluate(raw)
            return time.perf_counter_ns() - a, out
        t0 = time.perf_counter()
        if threads == 1:
            results = [one(r) for r in raws]
        else:
            with ThreadPoolExecutor(max_workers=threads) as ex:
                results = list(ex.map(one, raws))
        elapsed = time.perf_counter() - t0
    finally:
        if held:
            held.close()
        svc.close()
    lat = [x[0] for x in results]
    evaluated = sum(o.status == "evaluated" for _, o in results)
    flagged = sum(o.result.status == "flagged" for _, o in results)
    findings = sum(o.result.finding_count for _, o in results)
    return summarize_run(len(raws), elapsed, lat, flagged, findings, evaluated)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """A real uvicorn process on a fresh database; used as a context manager."""

    def __init__(self, tmp: str):
        self.port, self.db = free_port(), os.path.join(tmp, f"http-{time.time_ns()}.db")

    def __enter__(self):
        import httpx
        env = {**os.environ, "VOICEGUARD_DB": self.db, "PYTHONPATH": str(ROOT / "src")}
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "voiceguard.api:create_app", "--factory", "--port", str(self.port),
             "--host", "127.0.0.1", "--log-level", "warning"], env=env, cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.client = httpx.Client(base_url=f"http://127.0.0.1:{self.port}", timeout=60)
        for _ in range(100):
            try:
                if self.client.get("/health").status_code == 200:
                    return self
            except httpx.HTTPError:
                time.sleep(0.2)
        self.__exit__(None, None, None)
        raise RuntimeError("benchmark server did not start")

    def __exit__(self, *exc):
        self.client.close()
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


def layer_http_single(raws, tmp):
    with Server(tmp) as srv:
        lat, evaluated = [], 0
        t0 = time.perf_counter()
        for r in raws:
            a = time.perf_counter_ns()
            resp = srv.client.post("/evaluate", json=r)
            lat.append(time.perf_counter_ns() - a)
            evaluated += resp.status_code == 201
        elapsed = time.perf_counter() - t0
        s = srv.client.get("/metrics/summary").json()
    return summarize_run(len(raws), elapsed, lat, s["flagged"], sum(v["findings"] for v in s["by_rule"].values()),
                         evaluated)


def layer_http_batch(raws, tmp, batch_size=100):
    with Server(tmp) as srv:
        lat, evaluated = [], 0
        t0 = time.perf_counter()
        for i in range(0, len(raws), batch_size):
            a = time.perf_counter_ns()
            resp = srv.client.post("/evaluate/batch", json={"conversations": raws[i:i + batch_size]})
            lat.append(time.perf_counter_ns() - a)
            evaluated += resp.json()["counts"]["evaluated"]
        elapsed = time.perf_counter() - t0
        s = srv.client.get("/metrics/summary").json()
    d = summarize_run(len(raws), elapsed, None, s["flagged"], sum(v["findings"] for v in s["by_rule"].values()),
                      evaluated)
    ls = sorted(lat)
    d.update(batch_size=batch_size, requests=len(lat), request_p50_ms=round(pct(ls, 50), 2),
             request_p95_ms=round(pct(ls, 95), 2), request_max_ms=round(ls[-1] / 1e6, 2))
    return d


# ----------------------------------------------------------------------------- environment
def cpu_name() -> str:
    try:
        if os.name == "nt":
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return winreg.QueryValueEx(k, "ProcessorNameString")[0].strip()
        for line in open("/proc/cpuinfo"):
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except Exception:
        pass
    return platform.processor() or "unknown"


def total_ram_gb() -> float | None:
    try:
        if os.name == "nt":
            class MS(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]
            m = MS(); m.dwLength = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return round(m.ullTotalPhys / 2**30, 1)
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2**30, 1)
    except Exception:
        return None


def git_info() -> dict:
    def run(*a):
        try:
            return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
        except Exception:
            return ""
    return {"commit": run("rev-parse", "HEAD") or None, "dirty": bool(run("status", "--porcelain", "--", "src", "scripts"))}


def power_state() -> dict:
    """Power source and plan. A laptop on battery or a power-saver plan can throttle the CPU and skew timings."""
    ac, plan = None, None
    try:
        if os.name == "nt":
            class SystemPowerStatus(ctypes.Structure):
                _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                            ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                            ("BatteryLifeTime", ctypes.c_ulong), ("BatteryFullLifeTime", ctypes.c_ulong)]
            st = SystemPowerStatus()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
                ac = {0: False, 1: True}.get(st.ACLineStatus)          # 255 = unknown -> None
            out = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, text=True, timeout=10).stdout
            m = re.search(r"\(([^)]+)\)", out)
            plan = m.group(1) if m else None
        else:
            for f in Path("/sys/class/power_supply").glob("A*/online"):
                ac = f.read_text().strip() == "1"
    except Exception:
        pass
    return {"ac_power": ac, "power_plan": plan}


def environment() -> dict:
    pk = {}
    for name in ("fastapi", "uvicorn", "pydantic", "starlette", "httpx", "streamlit"):
        try:
            pk[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            pk[name] = None
    return {"timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "os": platform.platform(), "cpu": cpu_name(), "logical_cores": os.cpu_count(), "ram_gb": total_ram_gb(),
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version, "packages": pk,
            "git": git_info(), "ruleset_fingerprint": RuleEngine().fingerprint,
            "storage_note": "database in the OS temp directory; disk type not detected"}


# ----------------------------------------------------------------------------- orchestration
LAYER_KEYS = ("engine", "validate", "service", "threads", "anchor", "http-single", "http-batch")


def run_benchmark(args) -> dict:
    power_start = power_state()
    want = lambda key: "all" in args.layers or key in args.layers
    results: list[dict] = []
    datasets = {}
    all_sizes = sorted(set(args.sizes) | set(args.db_sizes) | {args.http_size})
    for n in all_sizes:
        datasets[n] = generate_dataset(n, args.seed, args.mean_messages)

    def measure(layer: str, n: int, fn, repeats: int, warm_fn=None):
        print(f"  {layer:34s} n={n:<7d} ", end="", flush=True)
        if warm_fn:
            warm_fn()
        runs = [fn() for _ in range(repeats)]
        agg = aggregate(runs)
        agg.update(layer=layer, dataset_n=n)
        results.append(agg)
        print(f"{agg['throughput_per_s']:>9.1f}/s  mean {agg['mean_ms']:.3f} ms  ({repeats} run(s))", flush=True)

    with tempfile.TemporaryDirectory(prefix="voiceguard-bench-", ignore_cleanup_errors=True) as tmp:
        warm = generate_dataset(min(200, max(args.sizes)), args.seed + 1000, args.mean_messages)
        print("Fast layers (no database)")
        for n in args.sizes:
            raws = datasets[n]
            if want("engine"):
                measure("engine", n, lambda: layer_engine(raws), args.repeats, lambda: layer_engine(warm))
            if want("validate"):
                measure("validate+engine", n, lambda: layer_validate_engine(raws), args.repeats,
                        lambda: layer_validate_engine(warm))
        print("Layers with SQLite")
        for n in args.db_sizes:
            raws = datasets[n]
            wsvc = lambda: layer_service(warm, tmp)
            if want("service"):
                measure("service+sqlite", n, lambda: layer_service(raws, tmp), args.db_repeats, wsvc)
            if want("threads"):
                measure(f"service+sqlite x{args.threads} threads", n,
                        lambda: layer_service(raws, tmp, threads=args.threads), args.db_repeats, wsvc)
            if want("anchor"):
                measure("service+sqlite+anchor (experiment)", n, lambda: layer_service(raws, tmp, anchor=True),
                        args.db_repeats, wsvc)
        if not args.skip_http and (want("http-single") or want("http-batch")):
            print("HTTP (real uvicorn process)")
            n = args.http_size
            if want("http-single"):
                measure("http single (POST /evaluate)", n, lambda: layer_http_single(datasets[n], tmp), 1)
            if want("http-batch"):
                measure("http batch (100 per request)", n, lambda: layer_http_batch(datasets[n], tmp), 1)

    # ---- correctness cross-checks: same dataset => same flagged/finding counts in every layer
    problems = []
    by_n: dict[int, list[dict]] = {}
    for r in results:
        by_n.setdefault(r["dataset_n"], []).append(r)
    for n, rs in by_n.items():
        base = rs[0]
        for r in rs:
            if r["evaluated"] != n:
                problems.append(f"{r['layer']} n={n}: evaluated {r['evaluated']} != {n}")
            if (r["flagged"], r["findings"]) != (base["flagged"], base["findings"]):
                problems.append(f"{r['layer']} n={n}: flagged/findings {(r['flagged'], r['findings'])} "
                                f"!= {(base['flagged'], base['findings'])} of {base['layer']}")
    env = environment()
    env["power_at_start"], env["power_at_end"] = power_start, power_state()
    return {"environment": env,
            "config": {"seed": args.seed, "mean_messages": args.mean_messages, "sizes": args.sizes,
                       "db_sizes": args.db_sizes, "http_size": args.http_size, "threads": args.threads,
                       "repeats": args.repeats, "db_repeats": args.db_repeats, "layers": args.layers,
                       "command": "python scripts/benchmark.py " + " ".join(sys.argv[1:])},
            "datasets": {str(n): dataset_stats(d) for n, d in datasets.items()},
            "results": results, "problems": problems}


def _power_text(env: dict) -> str:
    def one(p):
        src = {True: "AC power", False: "BATTERY", None: "unknown source"}[p.get("ac_power")]
        return f"{src}, plan {p.get('power_plan') or 'unknown'}"
    return f"{one(env['power_at_start'])}; {one(env['power_at_end'])}"


def to_markdown(rep: dict) -> str:
    env, cfg = rep["environment"], rep["config"]
    L = ["# VoiceGuard — benchmark results", "",
         "> **Local prototype measurements on one machine with synthetic data.** They are not a measurement of "
         "production capacity, and nothing here proves the 100,000 calls/day target. See "
         "[scaling-analysis.md](scaling-analysis.md) for interpretation.", "",
         "Generated by `scripts/benchmark.py`. Reproduce with:", "", "```", cfg["command"].strip(), "```", "",
         "## Environment", "", "| Item | Value |", "|---|---|"]
    rows = [("Run time (UTC)", env["timestamp_utc"]), ("OS", env["os"]), ("CPU", env["cpu"]),
            ("Logical cores", env["logical_cores"]), ("RAM (GB)", env["ram_gb"]), ("Python", env["python"]),
            ("SQLite", env["sqlite"]), ("Packages", ", ".join(f"{k} {v}" for k, v in env["packages"].items())),
            ("Git commit", f"{(env['git']['commit'] or 'n/a')[:12]}{' (uncommitted changes in src/scripts)' if env['git']['dirty'] else ''}"),
            ("Ruleset fingerprint", env["ruleset_fingerprint"]), ("Storage", env["storage_note"]),
            ("Seed / mean messages", f"{cfg['seed']} / {cfg['mean_messages']}"),
            ("Repeats (fast / SQLite layers)", f"{cfg['repeats']} / {cfg['db_repeats']}"),
            ("Threads in threaded layer", cfg["threads"]),
            ("Power source / plan (start; end)", _power_text(env))]
    L += [f"| {a} | {b} |" for a, b in rows]
    if env["power_at_start"].get("ac_power") is False or env["power_at_end"].get("ac_power") is False:
        L += ["", "> **Warning: this run was (at least partly) on battery power.** Laptops often throttle the CPU on "
                  "battery, which can make timings several times slower and less repeatable. Treat these figures as "
                  "a lower bound and re-run on AC power with a high-performance plan."]
    L += ["", "## Datasets (synthetic, seeded)", "", "| Conversations | Messages | Avg msgs/conv | Avg chars/conv | SHA-256 of dataset |",
          "|---|---|---|---|---|"]
    for n, d in sorted(rep["datasets"].items(), key=lambda x: int(x[0])):
        L.append(f"| {d['conversations']} | {d['messages']} | {d['avg_messages_per_conversation']} | "
                 f"{d['avg_chars_per_conversation']} | `{d['sha256'][:16]}…` |")
    L += ["", "## Results", "",
          "Headline = median run by throughput. Latency columns are per conversation (per request for HTTP batch, "
          "shown separately). `flagged` = conversations with ≥1 finding.", "",
          "| Layer | Conversations | Throughput (conv/s) | Mean ms | p50 ms | p95 ms | p99 ms | Max ms | Flagged | Findings |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    fmt = lambda r, k: f"{r[k]:.3f}" if k in r else "–"
    for r in rep["results"]:
        L.append(f"| {r['layer']} | {r['dataset_n']} | {r['throughput_per_s']:.1f} | {r['mean_ms']:.3f} | "
                 f"{fmt(r, 'p50_ms')} | {fmt(r, 'p95_ms')} | {fmt(r, 'p99_ms')} | {fmt(r, 'max_ms')} | {r['flagged']} | {r['findings']} |")
    http_b = [r for r in rep["results"] if "request_p50_ms" in r]
    for r in http_b:
        L += ["", f"HTTP batch: {r['requests']} requests of {r['batch_size']} conversations; per-request latency "
                  f"p50 {r['request_p50_ms']} ms, p95 {r['request_p95_ms']} ms, max {r['request_max_ms']} ms."]
    multi = [r for r in rep["results"] if r["runs"] > 1]
    if multi:
        L += ["", "Throughput of every run (conv/s), to show run-to-run variation:", ""]
        L += [f"* {r['layer']} (n={r['dataset_n']}): {r['throughput_all_runs_per_s']}" for r in multi]
    L += ["", "## Validity checks", ""]
    L += ["All layers evaluated every conversation and agree on flagged and finding counts for the same dataset."
          if not rep["problems"] else "**PROBLEMS:** " + "; ".join(rep["problems"])]
    L += ["", "The `anchor` layer is an experiment (the benchmark holds one extra SQLite connection open); the "
              "shipped `Storage` class does not do this."]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ints = lambda s: [int(x) for x in s.split(",") if x]
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sizes", type=ints, default=[1000, 10000, 50000], help="sizes for the no-database layers")
    ap.add_argument("--db-sizes", type=ints, default=[1000, 5000], help="sizes for the SQLite layers")
    ap.add_argument("--http-size", type=int, default=1000)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--repeats", type=int, default=3, help="repeats for no-database layers")
    ap.add_argument("--db-repeats", type=int, default=1, help="repeats for SQLite layers")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--mean-messages", type=int, default=20)
    ap.add_argument("--skip-http", action="store_true")
    ap.add_argument("--layers", default="all", help="comma list of: " + ", ".join(LAYER_KEYS) + " (default: all)")
    ap.add_argument("--quick", action="store_true", help="tiny smoke run")
    ap.add_argument("--json", help="write raw results here")
    ap.add_argument("--report", help="write a markdown report here")
    args = ap.parse_args(argv)
    args.layers = [x.strip() for x in args.layers.split(",") if x.strip()]
    unknown = [x for x in args.layers if x != "all" and x not in LAYER_KEYS]
    if unknown or not args.layers:
        ap.error(f"unknown layer(s) {unknown}; choose from {', '.join(LAYER_KEYS)} or 'all'")
    if args.quick:
        args.sizes, args.db_sizes, args.http_size, args.repeats = [200], [200], 100, 2
    print(f"VoiceGuard benchmark (seed {args.seed}) — python {platform.python_version()}")
    rep = run_benchmark(args)
    if args.json:
        Path(args.json).write_text(json.dumps(rep, indent=2), encoding="utf-8")
    if args.report:
        Path(args.report).write_text(to_markdown(rep), encoding="utf-8")
    if rep["problems"]:
        print("VALIDITY PROBLEMS:\n  " + "\n  ".join(rep["problems"]), file=sys.stderr)
        return 1
    print("All validity checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

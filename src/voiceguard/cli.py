"""Command line entry point:  python -m voiceguard <demo|evaluate|serve|dashboard>

    demo       run the bundled sample data end to end and verify it against the expected outcomes
    evaluate   evaluate your own .txt / .json / .jsonl file and print a summary (no UI)
    serve      start the REST API (uvicorn)
    dashboard  start the Streamlit dashboard
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from . import __version__
from . import dashboard_core as core
from .paths import EXPECTED_FILE, SAMPLE_FILE, data_file
from .rules import RuleEngine
from .service import EvaluationService
from .storage import Storage
from .validation import parse_conversation


def _fmt_rules(result) -> str:
    return ",".join(sorted({f.rule_id for f in result.findings})) or "-"


def cmd_demo(args: argparse.Namespace) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    db = out / "demo.db"
    for suffix in ("", "-wal", "-shm"):                       # every demo run starts from an empty database
        Path(str(db) + suffix).unlink(missing_ok=True)

    sample = data_file(SAMPLE_FILE)
    expected = json.loads(data_file(EXPECTED_FILE).read_text(encoding="utf-8"))
    loaded = core.load_records(sample.name, sample.read_bytes())

    t0 = time.perf_counter()
    service = EvaluationService(Storage(str(db)))
    try:
        batch = service.evaluate_batch(loaded.records)
        elapsed = time.perf_counter() - t0
        results = {}
        for item in batch.items:
            if item.evaluation_id:
                results[item.conversation_id] = service.get_result(item.evaluation_id)   # read back from SQLite
        summary = service.summary()
    finally:
        service.close()

    engine = RuleEngine()
    print(f"VoiceGuard {__version__} demo - {sample.name}: {len(loaded.records)} conversations "
          f"evaluated and stored in {db} ({elapsed:.2f} s)\n")
    print(f"{'conversation':26s}{'status':9s}{'max severity':14s}rules")
    outcome_ok = roundtrip_ok = True
    for raw in loaded.records:
        cid = raw["conversation_id"]
        res = results.get(cid)
        if res is None:
            outcome_ok = roundtrip_ok = False
            print(f"{cid:26s}NOT EVALUATED")
            continue
        print(f"{cid:26s}{res.status:9s}{(res.max_severity.value if res.max_severity else '-'):14s}{_fmt_rules(res)}")
        if sorted({f.rule_id for f in res.findings}) != expected.get(cid):
            outcome_ok = False
        if res != engine.evaluate(parse_conversation(raw)):    # stored result == fresh deterministic result
            roundtrip_ok = False
    ids = {r["conversation_id"] for r in loaded.records}
    outcome_ok = outcome_ok and ids == set(expected) and batch.counts["evaluated"] == len(ids)

    print(f"\nSummary: {summary['total_conversations']} processed, {summary['flagged']} flagged "
          f"({summary['flagged_percent']}%), by severity {summary['by_max_severity']}")
    print("Findings per rule: " + ", ".join(f"{r}={v['findings']}" for r, v in summary["by_rule"].items()))
    print(f"\nCheck 1 - outcomes match data/{EXPECTED_FILE}: {'PASS' if outcome_ok else 'FAIL'}")
    print(f"Check 2 - results read back from SQLite equal a fresh evaluation: {'PASS' if roundtrip_ok else 'FAIL'}")
    report = out / "demo-report.json"
    report.write_text(json.dumps({
        "voiceguard_version": __version__, "source": sample.name, "batch_counts": batch.counts,
        "summary": summary, "checks": {"matches_expected_outcomes": outcome_ok, "roundtrip_equal": roundtrip_ok},
        "results": [r.model_dump(mode="json") for r in results.values()]}, indent=2), encoding="utf-8")
    print(f"\nReport: {report}   Database: {db}")
    print("Findings are detected issues from pattern rules, not proven policy violations.")
    return 0 if outcome_ok and roundtrip_ok else 1


def cmd_evaluate(args: argparse.Namespace) -> int:
    path = Path(args.file)
    try:
        loaded = core.load_records(path.name, path.read_bytes())
    except OSError as exc:
        print(f"error: cannot read {path}: {exc.strerror}", file=sys.stderr)
        return 2
    except core.InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    rep = core.run_evaluation(loaded)
    c = rep.outcome_counts
    print(f"{rep.source}: {rep.records_read} records read -> {rep.processed} conversations evaluated, "
          f"{rep.flagged} flagged ({rep.flagged_percent}%) in {rep.elapsed_s:.2f} s")
    print(f"Outcomes: {c}")
    if rep.no_agent_conversations:
        print(f"WARNING: {rep.no_agent_conversations} of {rep.processed} conversations contain no agent message, so "
              "agent-side rules (VG-001 to VG-004) could not be checked for them; check the speaker labels.")
    for issue in rep.issues[:20]:
        print(f"  record {issue['position']}: {issue['outcome']} ({issue['code']}) {issue['detail']}")
    findings = [(r.conversation_id, f) for r in rep.results for f in r.findings]
    if findings:
        print("\nFindings (evidence is masked):")
        for cid, f in findings:
            print(f"  {cid}  {f.rule_id}  {f.severity.value:8s} {f.evidence}")
    if args.out:
        Path(args.out).write_text(json.dumps([r.model_dump(mode="json") for r in rep.results], indent=2),
                                  encoding="utf-8")
        print(f"\nFull results written to {args.out}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import uvicorn
    uvicorn.run("voiceguard.api:create_app", factory=True, host=args.host, port=args.port)
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("streamlit") is None or importlib.util.find_spec("pandas") is None:
        print("error: the dashboard needs the optional extras: pip install -r requirements-dashboard.txt",
              file=sys.stderr)
        return 2
    app = Path(__file__).with_name("dashboard.py")
    cmd = [sys.executable, "-m", "streamlit", "run", str(app), "--server.address", args.host,
           "--server.port", str(args.port), "--server.headless", "true", "--browser.gatherUsageStats", "false"]
    return subprocess.call(cmd)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m voiceguard", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"voiceguard {__version__}")
    sub = p.add_subparsers(dest="command")
    d = sub.add_parser("demo", help="run the bundled sample end to end and verify it")
    d.add_argument("--out", default="output", help="directory for demo.db and demo-report.json (default: output)")
    d.set_defaults(func=cmd_demo)
    e = sub.add_parser("evaluate", help="evaluate a .txt/.json/.jsonl file")
    e.add_argument("file")
    e.add_argument("--out", help="write full results as JSON here")
    e.set_defaults(func=cmd_evaluate)
    s = sub.add_parser("serve", help="start the REST API (database: $VOICEGUARD_DB)")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.set_defaults(func=cmd_serve)
    b = sub.add_parser("dashboard", help="start the Streamlit dashboard")
    b.add_argument("--host", default="127.0.0.1")
    b.add_argument("--port", type=int, default=8501)
    b.set_defaults(func=cmd_dashboard)
    return p


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())

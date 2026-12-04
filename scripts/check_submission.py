#!/usr/bin/env python
"""Check SUBMISSION.md (and README.md) against the assignment's rules and the recorded evidence.

    python scripts/check_submission.py            # report; exit 0 unless a rule is broken
    python scripts/check_submission.py --strict   # also fail while [FILL: ...] placeholders remain (use at freeze)

Checks:
  * SUBMISSION.md is at most 800 words (the whole file is counted, header included)
  * all eight required sections are present, numbered and in order
  * the required header fields are present
  * no [FILL: ...] placeholder is left (a warning normally, an error with --strict)
  * the benchmark figures quoted in SUBMISSION.md and README.md equal the recorded benchmark JSON files
  * both documents state the number of tests pytest actually collects (run with the dashboard extras installed)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_WORDS = 800
SECTIONS = ["1. Problem Definition", "2. Solution Approach with Use Case", "3. User Interface Design",
            "4. System Architecture and Technical Approach", "5. Invariants, Concurrency and Edge Conditions",
            "6. Empirical Benchmarks and Performance Metrics", "7. Trade-Off Analysis and Scalability Limits",
            "8. AI Assistance Audit Log"]
HEADER_FIELDS = ["Problem", "Candidate name", "Institution / roll no.", "GitHub repository", "Target commit"]


def word_count(text: str) -> int:
    return len(re.findall(r"\S+", text))


def bench(name: str) -> dict:
    return json.loads((ROOT / "docs" / name).read_text(encoding="utf-8"))


def expected_phrases() -> dict[str, str]:
    """Phrases that must appear verbatim in the docs, computed from the recorded benchmark files."""
    k100 = bench("benchmark-100k.json")
    r100 = next(r for r in k100["results"] if r["layer"] == "service+sqlite" and r["dataset_n"] == 100000)
    long = bench("benchmark-long-transcripts.json")
    rlong = next(r for r in long["results"] if r["layer"] == "service+sqlite" and r["dataset_n"] == 2000)
    return {
        "100k run": f"100,000 conversations in {r100['elapsed_s']:.0f} s",
        "100k rate": f"{r100['throughput_per_s']:,.0f} conv/s",
        "long-transcript rate": f"{rlong['throughput_per_s']:,.0f} conv/s",
    }


def collected_test_count() -> int | None:
    """Number of tests pytest collects (needs the dashboard extras installed to count the UI tests)."""
    out = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts=", "-p", "no:cacheprovider"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    m = re.search(r"(\d+) tests? collected", out)
    return int(m.group(1)) if m else None


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strict", action="store_true", help="fail if [FILL: ...] placeholders remain")
    ap.add_argument("--skip-test-count", action="store_true",
                    help="do not compare the documented test count with pytest's collection (used by the unit test)")
    args = ap.parse_args()
    sub = (ROOT / "SUBMISSION.md").read_text(encoding="utf-8")
    errors: list[str] = []
    warnings: list[str] = []

    n = word_count(sub)
    print(f"SUBMISSION.md: {n} words (limit {MAX_WORDS})")
    if n > MAX_WORDS:
        errors.append(f"too long: {n} > {MAX_WORDS} words")

    pos = -1
    for title in SECTIONS:
        m = re.search(r"(?m)^##\s+" + re.escape(title) + r"\b", sub)
        if not m:
            errors.append(f"missing section heading: '## {title}'")
        elif m.start() < pos:
            errors.append(f"section out of order: {title}")
        else:
            pos = m.start()

    for field in HEADER_FIELDS:
        if not re.search(r"(?m)^[-*]?\s*\**" + re.escape(field) + r"\**\s*:", sub):
            errors.append(f"missing header field: {field}")

    placeholders = re.findall(r"\[FILL:[^\]]*\]", sub)
    for p in placeholders:
        (errors if args.strict else warnings).append(f"placeholder still present: {p}")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    try:
        for name, phrase in expected_phrases().items():
            for doc_name, text in (("SUBMISSION.md", sub), ("README.md", readme)):
                if phrase not in text:
                    errors.append(f"{doc_name} does not contain the recorded {name} figure: '{phrase}'")
    except (OSError, KeyError, StopIteration) as exc:
        errors.append(f"could not read the recorded benchmark evidence: {exc!r}")

    n_tests = None if args.skip_test_count else collected_test_count()
    if args.skip_test_count:
        pass
    elif n_tests is None:
        warnings.append("could not count the collected tests")
    else:
        print(f"pytest collects {n_tests} tests")
        for doc_name, text in (("SUBMISSION.md", sub), ("README.md", readme)):
            if f"{n_tests} tests" not in text:
                errors.append(f"{doc_name} does not state the current test count: '{n_tests} tests'")

    for w in warnings:
        print("WARNING:", w)
    for e in errors:
        print("ERROR:  ", e)
    print("RESULT:", "FAIL" if errors else "OK" + (" (with warnings)" if warnings else ""))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python
"""Summarise VoiceGuard findings on a JSONL file and print seeded random samples per rule for manual review.

    python scripts/review_findings.py data/external/talkmap_sample.jsonl --per-rule 12 --seed 1

Prints: how many conversations were flagged per rule, and for each rule N random findings with their (masked)
evidence so a person can judge false positives. It cannot measure false negatives; there are no labels.
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from voiceguard.rules import RuleEngine  # noqa: E402
from voiceguard.validation import ValidationFailure, parse_conversation  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("--per-rule", type=int, default=10)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()
    engine = RuleEngine()
    by_rule: dict[str, list[tuple[str, object]]] = defaultdict(list)
    convs_per_rule: Counter = Counter()
    total = rejected = flagged = no_agent = 0
    for line in open(args.file, encoding="utf-8"):
        if not line.strip():
            continue
        try:
            conv = parse_conversation(json.loads(line))
        except (ValidationFailure, json.JSONDecodeError):
            rejected += 1
            continue
        total += 1
        no_agent += not any(m.speaker == "agent" for m in conv.messages)
        findings = engine.find(conv)
        flagged += bool(findings)
        for rid in {f.rule_id for f in findings}:
            convs_per_rule[rid] += 1
        for f in findings:
            by_rule[f.rule_id].append((conv.conversation_id, f))
    print(f"{args.file}: {total} conversations evaluated, {rejected} rejected, {flagged} flagged "
          f"({100 * flagged / max(total, 1):.1f}%), {no_agent} with no agent message\n")
    print("conversations flagged per rule:", {r: convs_per_rule[r] for r in sorted(convs_per_rule)})
    rng = random.Random(args.seed)
    for rid in sorted(by_rule):
        items = by_rule[rid]
        print(f"\n=== {rid}: {len(items)} findings in {convs_per_rule[rid]} conversations "
              f"(showing {min(args.per_rule, len(items))} random)")
        for cid, f in rng.sample(items, min(args.per_rule, len(items))):
            print(f"  [{f.severity.value}] {cid[:8]}  msg#{f.message_index}  {f.evidence!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

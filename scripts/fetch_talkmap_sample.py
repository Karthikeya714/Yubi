#!/usr/bin/env python
"""Download a sample of the public `talkmap/banking-conversation-corpus` dataset (MIT licence, synthetic
customer-service conversations) via the Hugging Face datasets-server and convert it to VoiceGuard's JSONL
format. Needs network access but no account or API key. The output stays in data/external/ (git-ignored).

    python scripts/fetch_talkmap_sample.py --rows 8000 --out data/external/talkmap_sample.jsonl

The corpus is stored one utterance per row. Rows are grouped by conversation_id in order of appearance and
the last conversation in the window is dropped because it may be cut off. Only `--rows` utterances starting at `--offset`
are used, so the sample is deterministic (not random) and not necessarily representative. The first conversation
in a window can start mid-call when --offset is not 0.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

DATASET = "talkmap/banking-conversation-corpus"
# The corpus calls the caller "client"; VoiceGuard's schema (deliberately strict) only allows agent/customer.
SPEAKER_MAP = {"agent": "agent", "client": "customer", "customer": "customer"}
API = "https://datasets-server.huggingface.co/rows"


def fetch_rows(offset: int, length: int, retries: int = 8) -> list[dict]:
    q = urllib.parse.urlencode({"dataset": DATASET, "config": "default", "split": "train",
                                "offset": offset, "length": length})
    last = "unknown error"
    for attempt in range(retries):
        wait = min(60.0, 2.0 * 2 ** attempt)                  # exponential backoff, capped at 60 s
        try:
            with urllib.request.urlopen(f"{API}?{q}", timeout=60) as r:
                return [x["row"] for x in json.load(r)["rows"]]
        except urllib.error.HTTPError as exc:                 # 429 = rate limited: honour Retry-After
            last = f"HTTP {exc.code}"
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            if retry_after and retry_after.isdigit():
                wait = max(wait, float(retry_after))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last = type(exc).__name__
        print(f"  offset {offset}: {last}, retrying in {wait:.0f}s", file=sys.stderr, flush=True)
        time.sleep(wait)
    raise RuntimeError(f"could not fetch rows at offset {offset} ({last})")


def to_conversations(rows: list[dict]) -> list[dict]:
    order: list[str] = []
    by_id: dict[str, list[dict]] = {}
    for r in rows:
        cid = r["conversation_id"]
        if cid not in by_id:
            order.append(cid)
            by_id[cid] = []
        msg = {"speaker": SPEAKER_MAP[r["speaker"]], "text": r["text"]}   # unknown speaker -> KeyError, not silently kept
        if r.get("date_time"):
            msg["timestamp"] = r["date_time"]
        by_id[cid].append(msg)
    return [{"conversation_id": cid, "messages": by_id[cid]} for cid in order[:-1]]   # drop possibly-cut last one


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rows", type=int, default=8000, help="number of utterances to download")
    ap.add_argument("--offset", type=int, default=0, help="first utterance to download (corpus has ~5.5M)")
    ap.add_argument("--out", default="data/external/talkmap_sample.jsonl")
    args = ap.parse_args()
    rows: list[dict] = []
    for done in range(0, args.rows, 100):
        rows += fetch_rows(args.offset + done, min(100, args.rows - done))
        time.sleep(0.6)                                   # be polite to the public API
    convs = to_conversations(rows)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(json.dumps(c, ensure_ascii=False) for c in convs) + "\n", encoding="utf-8")
    speakers = {m["speaker"] for c in convs for m in c["messages"]}
    print(f"{len(rows)} utterances -> {len(convs)} conversations written to {out}; speakers: {sorted(speakers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Pure (Streamlit-free) logic behind the dashboard, so it can be unit-tested.

A dashboard run uses its own temporary SQLite database, so every number shown comes from
exactly one evaluation run of exactly the records the user loaded.
"""
from __future__ import annotations

import json
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional


from .paths import SAMPLE_FILE, data_file
from .rules import RULE_IDS, RuleEngine
from .schemas import MAX_BATCH_SIZE, EvaluationResult
from .service import EvaluationService
from .storage import Storage
from .validation import parse_jsonl

if TYPE_CHECKING:                       # pandas is an optional (dashboard) dependency, imported lazily
    import pandas as pd

MAX_UI_RECORDS = 5_000
MAX_FILE_BYTES = 20 * 1024 * 1024
SEVERITIES = ("low", "medium", "high", "critical")
OUTCOMES = ("evaluated", "duplicate", "conflict", "rejected", "error")

FINDING_COLUMNS = ["conversation_id", "rule_id", "rule_name", "severity", "message_index",
                   "speaker", "evidence", "explanation"]


class InputError(Exception):
    """User-facing problem with the loaded file (message is safe to display)."""


@dataclass
class LoadedInput:
    name: str
    records: list[Any]
    positions: list[int]                 # 1-based line (JSONL) or index (JSON) of each record
    malformed: list[tuple[int, str]] = field(default_factory=list)  # (line or block number, safe message)
    malformed_code: str = "invalid_json"


@dataclass
class Report:
    source: str
    records_read: int                     # parsed records + malformed lines
    outcome_counts: dict[str, int]        # every record counted exactly once
    results: list[EvaluationResult]       # unique evaluations (duplicates collapsed)
    issues: list[dict]                    # one row per non-evaluated record
    elapsed_s: float
    engine_fingerprint: str
    no_agent_conversations: int = 0       # evaluated conversations with no agent message (agent rules cannot apply)

    @property
    def processed(self) -> int:
        return len(self.results)

    @property
    def flagged(self) -> int:
        return sum(r.status == "flagged" for r in self.results)

    @property
    def flagged_percent(self) -> float:
        return round(100 * self.flagged / self.processed, 2) if self.processed else 0.0

    @property
    def ms_per_conversation(self) -> Optional[float]:
        n = sum(self.outcome_counts[k] for k in OUTCOMES)
        return round(1000 * self.elapsed_s / n, 3) if n else None


def sample_input() -> tuple[str, bytes]:
    path = data_file(SAMPLE_FILE)
    return path.name, path.read_bytes()


# Speaker labels accepted in .txt transcripts (case-insensitive). The agent side is the AI voice agent.
AGENT_LABELS = ("ai voice agent", "ai agent", "voice agent", "virtual agent", "ai assistant", "agent",
                "ai", "bot", "assistant")
CUSTOMER_LABELS = ("customer", "caller", "client", "user")
_label_re = lambda label: r"\s+".join(re.escape(w) for w in label.split())
# An optional clock time before the label ("[10:32] Agent:", "10:32:05 - Agent:", "10:32 PM Agent:") or in
# brackets after it ("Agent (10:32):") is accepted and ignored: it carries no date, so it cannot become a timestamp.
_TS = r"(?:[\[(]?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?[\])]?\s*[-–—]?\s*)?"
_PAREN = r"(?:\s*[\[(][^\])\n]{1,15}[\])])?"
_SPEAKER = re.compile(
    r"^\s*" + _TS + r"(" + "|".join(_label_re(l) for l in sorted(AGENT_LABELS + CUSTOMER_LABELS, key=len, reverse=True))
    + r")" + _PAREN + r"\s*:\s?(.*)$", re.I)
_LABEL_LIKE = re.compile(r"^\s*" + _TS + r"([A-Za-z][A-Za-z0-9 _.\-]{0,29}?)" + _PAREN + r"\s*:(?:\s|$)", re.I)  # "Something: text"
_ID_HEADER = re.compile(r"^\s*#\s*conversation_id\s*:\s*(\S+)\s*$", re.I)
LABEL_HELP = "Start each line with Agent: or Customer: (also AI Agent, Bot, Assistant, Caller, User, Client)."


def parse_text_transcripts(name: str, text: str) -> tuple[list[tuple[int, dict]], list[tuple[int, str]]]:
    """Plain-text format: one speaker label per line, e.g. 'Customer: ...' / 'AI Agent: ...'
    (lines without a label continue the previous message; text before the first label is ignored).
    Calls are separated by a line of '---'; an optional first line '# conversation_id: abc' names a
    call, otherwise the file name is used.

    Returns (records, problems): records are (block_number, record); a block that has no speaker
    lines, or a line that starts with an unrecognised 'Label:' (which would otherwise be merged into
    the previous message and silently change who said what), becomes a problem with a clear message.
    """
    stem = re.sub(r"[^A-Za-z0-9_.:-]", "-", Path(name).stem)[:100] or "upload"
    blocks = re.split(r"(?m)^\s*---+\s*$", text)
    records: list[tuple[int, dict]] = []
    problems: list[tuple[int, str]] = []
    for n, block in enumerate([b for b in blocks if b.strip()], start=1):
        cid = stem if len(blocks) == 1 else f"{stem}-{n}"
        messages: list[dict] = []
        bad: Optional[str] = None
        for lineno, line in enumerate(block.splitlines(), start=1):
            if (h := _ID_HEADER.match(line)) and not messages:
                cid = h.group(1)
            elif (m := _SPEAKER.match(line)):
                label = " ".join(m.group(1).lower().split())
                messages.append({"speaker": "agent" if label in AGENT_LABELS else "customer", "text": m.group(2)})
            elif (lbl := _LABEL_LIKE.match(line)):
                bad = f"Unrecognised speaker label '{lbl.group(1).strip()}:' on line {lineno}. {LABEL_HELP}"
                break
            elif line.strip() and messages:
                messages[-1]["text"] += "\n" + line.strip()
        if bad is None and not messages:
            bad = f"No speaker lines found. {LABEL_HELP}"
        if bad:
            problems.append((n, bad))
        else:
            records.append((n, {"conversation_id": cid, "messages": messages}))
    return records, problems


def load_records(name: str, data: bytes) -> LoadedInput:
    """Parse an uploaded .json / .jsonl file into raw records without validating them."""
    if len(data) > MAX_FILE_BYTES:
        raise InputError(f"File is larger than {MAX_FILE_BYTES // (1024 * 1024)} MB.")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise InputError("File is not valid UTF-8 text.") from None
    lower = name.lower()
    malformed_code = "invalid_json"
    if lower.endswith(".jsonl"):
        parsed = parse_jsonl(text.splitlines())
        records = [p.raw for p in parsed if p.error is None]
        positions = [p.line_no for p in parsed if p.error is None]
        malformed = [(p.line_no, p.error.message) for p in parsed if p.error is not None]
    elif lower.endswith(".txt"):
        pairs, malformed = parse_text_transcripts(name, text)
        records, positions = [r for _, r in pairs], [n for n, _ in pairs]
        malformed_code = "invalid_transcript"
    elif lower.endswith(".json"):
        try:
            payload = json.loads(text)
        except (json.JSONDecodeError, RecursionError):
            raise InputError("File is not valid JSON.") from None
        if isinstance(payload, dict) and isinstance(payload.get("conversations"), list):
            records = payload["conversations"]
        elif isinstance(payload, list):
            records = payload
        elif isinstance(payload, dict):
            records = [payload]
        else:
            raise InputError("JSON must be an array of conversations, a single conversation "
                             "object, or an object with a 'conversations' array.")
        positions, malformed = list(range(1, len(records) + 1)), []
    else:
        raise InputError("Unsupported file type: use .txt, .json or .jsonl.")
    total = len(records) + len(malformed)
    if total == 0:
        raise InputError("The file contains no records.")
    if total > MAX_UI_RECORDS:
        raise InputError(f"The file has {total} records; the dashboard limit is {MAX_UI_RECORDS}. "
                         "Use the API for larger batches.")
    return LoadedInput(name=name, records=records, positions=positions, malformed=malformed,
                       malformed_code=malformed_code)


def run_evaluation(loaded: LoadedInput, engine: Optional[RuleEngine] = None) -> Report:
    """Evaluate every loaded record in an isolated temporary database."""
    engine = engine or RuleEngine()
    counts = {k: 0 for k in OUTCOMES}
    issues: list[dict] = []
    for line, msg in loaded.malformed:
        counts["rejected"] += 1
        issues.append({"position": line, "conversation_id": None, "outcome": "rejected",
                       "code": loaded.malformed_code, "detail": msg})
    no_agent_ids = set()                     # conversations where no agent-side rule could have fired
    for r in loaded.records:
        if isinstance(r, dict) and isinstance(r.get("conversation_id"), str) and isinstance(r.get("messages"), list):
            msgs = [m for m in r["messages"] if isinstance(m, dict)]
            if msgs and not any(m.get("speaker") == "agent" for m in msgs):
                no_agent_ids.add(r["conversation_id"])
    results: dict[str, EvaluationResult] = {}
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="voiceguard-ui-", ignore_cleanup_errors=True) as tmp:
        service = EvaluationService(Storage(str(Path(tmp) / "run.db")), engine)
        try:
            _evaluate_all(service, loaded, counts, issues, results)
        finally:
            service.close()                      # release the file so the temp dir can be deleted
    elapsed = time.perf_counter() - t0
    return Report(source=loaded.name, records_read=len(loaded.records) + len(loaded.malformed),
                  outcome_counts=counts, results=list(results.values()), issues=issues,
                  elapsed_s=elapsed, engine_fingerprint=engine.fingerprint,
                  no_agent_conversations=sum(r.conversation_id in no_agent_ids for r in results.values()))


def _evaluate_all(service, loaded, counts, issues, results) -> None:
    """Evaluate all loaded records in chunks of MAX_BATCH_SIZE, filling counts/issues/results."""
    for start in range(0, len(loaded.records), MAX_BATCH_SIZE):
        chunk = loaded.records[start:start + MAX_BATCH_SIZE]
        batch = service.evaluate_batch(chunk)
        for item in batch.items:
            counts[item.status] += 1
            pos = loaded.positions[start + item.index]
            if item.evaluation_id and item.evaluation_id not in results:
                res = service.get_result(item.evaluation_id)
                if res is not None:
                    results[item.evaluation_id] = res
            if item.status in ("rejected", "conflict", "error", "duplicate"):
                err = item.error
                detail = "; ".join(f"{d.loc}: {d.msg}" for d in err.details[:3]) if err and err.details \
                    else (err.message if err else "Identical to an earlier record in this file.")
                issues.append({"position": pos, "conversation_id": item.conversation_id,
                               "outcome": item.status, "code": err.code if err else "duplicate",
                               "detail": detail})


def findings_frame(report: Report) -> pd.DataFrame:
    import pandas as pd
    rows = [{"conversation_id": r.conversation_id, "rule_id": f.rule_id, "rule_name": f.rule_name,
             "severity": f.severity.value, "message_index": f.message_index, "speaker": f.speaker,
             "evidence": f.evidence, "explanation": f.explanation}
            for r in report.results for f in r.findings]
    df = pd.DataFrame(rows, columns=FINDING_COLUMNS)
    df["message_index"] = df["message_index"].astype("Int64")
    return df


def filter_findings(df: pd.DataFrame, severities: list[str], rules: list[str]) -> pd.DataFrame:
    """Empty selection means 'all'."""
    if severities:
        df = df[df["severity"].isin(severities)]
    if rules:
        df = df[df["rule_id"].isin(rules)]
    return df


def severity_breakdown(report: Report) -> pd.DataFrame:
    """Conversations by their highest-severity finding."""
    import pandas as pd
    counts = {s: 0 for s in SEVERITIES}
    for r in report.results:
        if r.max_severity is not None:
            counts[r.max_severity.value] += 1
    return pd.DataFrame({"highest severity": list(counts), "conversations": list(counts.values())})


def rule_breakdown(report: Report) -> pd.DataFrame:
    import pandas as pd
    findings = {r: 0 for r in RULE_IDS}
    convs = {r: 0 for r in RULE_IDS}
    for res in report.results:
        for rid in {f.rule_id for f in res.findings}:
            convs[rid] += 1
        for f in res.findings:
            findings[f.rule_id] += 1
    return pd.DataFrame({"rule": list(RULE_IDS), "findings": [findings[r] for r in RULE_IDS],
                         "conversations": [convs[r] for r in RULE_IDS]})

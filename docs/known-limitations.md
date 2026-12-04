# VoiceGuard — Known limitations and Phase 7 findings

This is not a claim of exhaustive safety coverage. It lists what the invariant and adversarial tests
(`tests/test_invariants.py`, `tests/test_adversarial.py`) demonstrate, what was fixed, and what remains.

## Bugs found in Phase 7 (each has a regression test)
Found by probing the Phase 1–6 code with adversarial inputs *before* changing anything.

| # | Problem (demonstrated) | Fix | Regression test |
|---|---|---|---|
| 1 | Evidence of one rule could leak card digits split by `/ _ , :` or two spaces, because only space/hyphen-separated digit runs were masked | `redact()` masks any 6+ digits separated by ≤2 non-digit characters | `test_regression_card_digits_masked_for_any_separator` |
| 2 | Evidence window could cut an e-mail in half (`jane.roe@exa`) so the partial address leaked | Any token containing `@` is masked, and the snippet context is trimmed to whole words | `test_regression_truncated_email_*`, `test_evidence_snippet_never_cuts_through_a_word` |
| 3 | The e-mail regex was quadratic: one maximum-size conversation of `a`, `.` or `-` took ≈1 s to evaluate (CPU denial-of-service) | Look-behind so matching starts only at token starts; now linear | `test_regression_max_size_conversation_is_fast` (< 0.5 s) |
| 4 | Phone allow-list missed `+1 800-555-0100` although `800-555-0100` was allow-listed | Compare the last 10 digits | `test_regression_allowlisted_phone_in_other_formats_not_flagged` |
| 5 | The 10 MB body limit trusted `Content-Length`; a chunked upload without it was read in full | ASGI middleware counts streamed bytes and answers 413 (also checked against a real uvicorn server) | `test_regression_chunked_body_over_limit_rejected_413` |
| 6 | Numeric `started_at` / `timestamp` values (e.g. `5`) were accepted as Unix epochs, contradicting the ISO-8601 contract | ISO-8601 strings only | `test_structured_mutations_of_a_valid_record` |

Checked and found **not** to be bugs: lone surrogate characters (clean 422), JSON nesting bombs (clean 4xx),
non-UTF-8 bodies, a missing or corrupt database file (503 with a generic message), concurrent identical
or conflicting submissions (exactly one winner), hash-seed dependence (identical output across processes).

## Invariants and where they are tested
| Invariant | Tests |
|---|---|
| Determinism | repeated runs on 300 random conversations; 3 subprocesses with different `PYTHONHASHSEED`; batch order does not change ids |
| Traceability | 400 random conversations: every finding has a known rule, valid message index, in-bounds span that re-matches the rule pattern, agent speaker (except VG-005), non-empty evidence and explanation |
| Input safety | 3,000 random junk values never raise anything but `ValidationFailure`; structured mutations of a valid record are all rejected |
| Batch accounting | 300 random records (valid, duplicate, conflicting, junk): one outcome per record, counts add up, DB rows == evaluated count |
| Duplicate handling | key order and `Z` vs `+00:00` are the same content; any text change (case/whitespace) is a conflict |
| No unsupported success | injected storage failure on the 3rd item of a batch → that item is `error`, no row, others succeed; API returns 503 and a retry works |
| Data minimisation | 3 seeds × 300 random messages with cards (8 separators), e-mails, SSN and phone numbers placed next to rule triggers: no secret digit run or e-mail part appears in returned or stored evidence; transcripts are not stored |

## Limitations that remain (by design of simple rules)
* **Pattern rules are not understanding.** Paraphrased promises ("rest assured it will be approved"), spelled-out or
  split digits, obfuscated e-mails (`john dot doe at …`), zero-width or full-width character tricks
  (`guar​antee`, `ｇｕａｒａｎｔｅｅ`) and non-English text are **not** detected. `test_known_limitation_*` pins this.
* **False positives:** a Luhn-valid order number is flagged as a card; a phone number that is not allow-listed is
  flagged even if it is the company's own; `you should take the train` matches the medical pattern; quoting a
  competitor's "risk-free" claim is flagged.
* **Negation is a 3-word window**, so "We not only guarantee…" is wrongly suppressed.
* **Evidence may still contain a few neighbouring words** of the transcript (≤ 200 chars), and a single leftover
  4-digit group of a long number can appear when the window cuts between groups.
* **Duplicate policy:** a resubmission after the rule configuration changed returns the stored (older) result; it is
  not re-evaluated.
* **API limits:** the 10 MB body limit and 1,000 records per batch are fixed; evaluations are synchronous, with one
  persistent SQLite connection per thread (see [scaling-analysis.md](scaling-analysis.md)).
* **Concurrency** was tested with threads against one SQLite file, not with multiple server processes or machines.
* All data used so far is synthetic or randomly generated; no real call data has been evaluated.
* **Plain-text transcripts:** only the speaker labels listed in the README are recognised; any other `Label:` line
  rejects that call. A continuation line that itself starts with a word and a colon (for example `Total: 5`) is
  therefore treated as an unknown label. A clock time before or after the label (`[10:00] Agent:`, `Agent (10:00):`)
  is accepted but ignored (it has no date, so it cannot become a message timestamp and VG-005 cannot use it).
* **Conversations with no agent message** cannot trigger any agent-side rule; the dashboard and CLI warn about
  them, but the API reports them as `clean` (it has no notion of which side is the AI agent being audited).

## Findings from the external-corpus check (see [generalization-check.md](generalization-check.md))
* **Company contact details are flagged by default** (phone, fax, e-mail): about 78 % of VG-003 findings on a
  synthetic banking corpus. Configure `allowed_phone_numbers`, `allowed_email_domains` and `allowed_emails` in
  `rules/config.py`; there is no UI or file for this yet.
* **VG-001 reflects an assumed policy.** On that corpus 1,320 of 1,323 conversations were flagged because no call
  states that it is recorded. Switch the rule off (`enabled_rules`) or change `disclosure_window` if it does not apply.
* **VG-002** no longer flags the bare word "guarantee" (it is also a banking product term), so a promise phrased
  outside the listed forms ("it will guarantee a place for you") is missed, and a passive promise ("your returns are
  guaranteed by us") is excluded together with "guaranteed by the government". `will definitely` still produces
  occasional benign hits ("we will definitely take it into consideration").
* **VG-004** needs a medical word near "diagnose", so a bare "diagnosis of flu" is not caught; paraphrased advice
  ("I would recommend starting with a smaller investment amount") is not caught.
* **VG-003** labels some numbers as `PHONE` that are not phone numbers (for example a temporary password); the flag is
  right but the label is not. Only a number introduced by the word "account" is labelled `ACCOUNT`.
* The corpus used is **synthetic**, one reviewer judged the findings, and no false-negative rate was measured.

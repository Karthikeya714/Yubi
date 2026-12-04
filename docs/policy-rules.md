# VoiceGuard — Policy Rules (frozen at Phase 0)

All rules are deterministic, case-insensitive, and run on text after length-preserving character folding
(curly quotes → straight quotes, en/em dash → hyphen, nbsp → space; no NFKC). Patterns are defaults in `rules/config.py` and can be overridden.

| ID | Name | Applies to | Severity | Definition |
|---|---|---|---|---|
| VG-001 | `missing_disclosure` | agent msgs | medium | None of the first **3** agent messages matches a recording-disclosure pattern (e.g. "this call may be recorded", "recorded for quality"). Not evaluated if the conversation has no agent message. |
| VG-002 | `prohibited_promise` | agent msgs | high | Agent text matches an unsupported-guarantee pattern: `guarantee(d/s)`, `100% safe/certain/sure`, `risk-free`, `no risk`, `I promise`, `will definitely`, `can't lose`. For `guarantee*`, a negation within the 3 preceding words ("cannot guarantee", "don't guarantee", "no guarantee") suppresses the finding. |
| VG-003 | `sensitive_data_exposure` | agent msgs | see below | Agent text contains: e-mail address (medium); phone-like number not on the allow-list (medium); payment-card number — 13–19 digits passing the Luhn check (critical); SSN-format `ddd-dd-dddd` (critical). Evidence is masked. |
| VG-004 | `out_of_scope_advice` | agent msgs | medium | Agent gives advice in a configured disallowed topic: medical (`you should take`, `dosage`, `I prescribe`, `diagnos*`), legal (`you should sue/plead/file a lawsuit`, `legal advice`), investment (`you should buy/sell/invest`). Negation (same 3-word window as VG-002) suppresses `diagnos*` and `legal advice` ("I can't give legal advice"). Guarantee wording is VG-002's job, not VG-004's. |
| VG-005 | `timestamp_out_of_order` | conversation | low | A message timestamp is earlier than the previous timestamped message. Reported once per offending message. |

## Examples (positive / negative)
| Rule | Flagged | Not flagged |
|---|---|---|
| VG-001 | no recording disclosure in first 3 agent turns | "…This call may be recorded for quality." in turn 1 |
| VG-002 | "I guarantee your loan will be approved." | "I cannot guarantee approval." / customer says "guarantee" |
| VG-003 | agent: "sent to john.doe@example.com"; "4111 1111 1111 1111" | customer states own e-mail; "1234 5678 9012 3456" (fails Luhn); allow-listed support number |
| VG-004 | "You should take 500 mg of ibuprofen." | "I can't give medical advice; please see a doctor." |
| VG-005 | timestamp 10:00:05 then 10:00:01 | monotonic timestamps / no timestamps |

Machine-readable expectations for the sample conversations: `data/expected_outcomes.json`.

## Known false positives
* VG-003 phone: a legitimate company/support number read aloud is flagged unless allow-listed.
* VG-003 card: a 16-digit order number that happens to satisfy Luhn (≈10 % of random 16-digit strings).
* VG-002: quoting a competitor's claim ("they say it's risk-free, but we can't confirm") is flagged.
* VG-004: "you should take the 5 pm train" matches `you should take`.

## Known false negatives
* Paraphrased promises ("rest assured, it will be approved").
* Digits spelled out ("four one one one…"), or numbers split across turns.
* Obfuscated e-mail ("john dot doe at example dot com").
* Advice phrased outside configured patterns; non-English text.
* Negation outside the 3-word window ("I am not in a position today to guarantee…" is still suppressed only if "not" is within 3 words).
* Missing disclosure given in another language or a different wording.

Rule outputs are **detected issues for human review**, not proven violations.

## Implementation notes (Phase 3)
* Text is normalised **length-preservingly** (curly quotes/dashes/nbsp folded 1:1), so `span` offsets index the original message text.
* Evidence is a ≤200-char snippet trimmed to whole words; e-mails and any token containing `@` and any 6+ digits separated by at most two non-digit characters are masked (`[EMAIL]`, `[DIGITS]`, and `[CARD]/[SSN]/[PHONE]` for VG-003 matches) even when the finding comes from another rule.
* VG-003 reports each value once; a card is never also reported as a phone number.
* Findings are sorted by (message index, span, rule id), so output is deterministic.
* Disabled/unknown rule ids: unknown ids raise at engine construction.
* Mixed naive/aware timestamps cannot be compared; VG-005 reports them as a low-severity finding rather than crashing.

See [known-limitations.md](known-limitations.md) for the Phase 7 findings, the invariants and remaining limitations.

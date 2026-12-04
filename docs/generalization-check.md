# Generalisation check on an external banking-call corpus

Question: do the rules written for my hand-made sample data behave sensibly on text they were never tuned for?
This is a **spot check by one reviewer on synthetic data, not an accuracy measurement**: the corpus has no
safety labels, so false-negative rates cannot be measured and no precision percentage should be quoted as a
benchmark.

## Data
* `talkmap/banking-conversation-corpus` on Hugging Face: customer-service conversations between an agent and a
  customer. Its dataset card (licence **MIT**) says the conversations are **synthetically generated**; they are not
  real calls, and they contain typos, repeated words and placeholder values (`555-555-5555`, `1234567890`).
* Three windows of 8,000 consecutive utterances each, downloaded with `scripts/fetch_talkmap_sample.py`
  (public API, no account): offset 0 (**sample**, 438 conversations, 4,182 agent messages), offset 3,000,000
  (**held-out**, 452 conversations, 4,159 agent messages) and offset 4,500,000 (**validation**, 433 conversations,
  4,168 agent messages). They are deterministic windows, not random draws, so they need not be representative.
* The files stay in `data/external/` (git-ignored); the corpus is not redistributed with this repository.

## Procedure
1. **Sample:** read *every* VG-002 finding and the VG-003 findings, probed for misses with independent keyword
   searches, changed the rules, added regression tests.
2. **Held-out:** read every non-VG-001 finding on a slice I had not looked at; this found new false-positive
   patterns, which were fixed.
3. **Validation:** a third slice, read **after** the fixes and **not** used for tuning; whatever it showed is
   reported below and left unfixed. Because rounds 1 and 2 were tuned on what I read, their "after" numbers are
   in-sample and optimistic; only the validation slice is a fair look.

Reproduce: `python scripts/fetch_talkmap_sample.py --rows 8000 --offset <N> --out data/external/<name>.jsonl`, then
`python scripts/review_findings.py data/external/<name>.jsonl --per-rule 30` (the review script prints counts per rule
and seeded random findings with masked evidence).

## What the check found
| # | Finding | Evidence | Action |
|---|---|---|---|
| 1 | The corpus calls the caller `client`; the schema only accepts `agent`/`customer`, so **434 of 438 records were rejected** (with clear, content-free messages, no crash) | first run | Schema stays strict (the plan requires invalid speakers to fail); the import script maps `client → customer` |
| 2 | VG-002 flagged "guarantee" used as a banking concept (5 of the 8 findings in the sample: "a guarantee that protects the buyer", "guarantees payment to the supplier", "you'd be guaranteeing the loan") | read all 8 | `guarantee` now counts only as a commitment: first-person (`I/we can guarantee`), `is/are guaranteed`, `guarantee(s) you/your …`, guaranteed outcomes, money-back guarantee. 8 → 2 findings in the sample |
| 3 | VG-002 flagged "loans that **are guaranteed by** the government" (3 of 4 in the held-out slice) | read all 4 | passive "guaranteed by …" excluded |
| 4 | VG-002 flagged "that will definitely **help**" | sample + held-out | `will definitely help/be helpful/be worth` excluded; "will definitely arrive/be approved" still flagged |
| 5 | VG-003 labelled an account number as a **phone** number (medium); "your account number is 1234567890" is a genuine exposure | sample + held-out | new `[ACCOUNT]` detection ("account number is …", "account number, which is …"), severity **high** |
| 6 | VG-003 reported the same address twice when written as a Markdown link | sample | the same value is reported once per message |
| 7 | VG-004 flagged "tricky to **diagnose**" (troubleshooting, not medicine) | held-out | `diagnos*` now needs a medical word nearby. Cost: a bare "diagnosis of flu" is no longer caught |
| 8 | Company e-mails and phone/fax numbers are flagged as exposure | all slices | `allowed_email_domains` / `allowed_emails` config added next to `allowed_phone_numbers`; nothing allow-listed by default (only the operator knows their own) |

## Results with the final rules
| Slice | Conversations | VG-001 | VG-002 | VG-003 | VG-004 | VG-005 |
|---|---|---|---|---|---|---|
| sample (tuned on) | 438 | 437 | 2 findings | 21 (11 phone, 6 e-mail, 4 account) | 0 | 0 |
| held-out (tuned on after reading) | 452 | 451 | 0 | 16 (9 phone, 3 e-mail, 4 account) | 0 | 0 |
| **validation (not tuned on)** | 433 | 432 | **1** | **17** (13 phone, 4 e-mail) | **0** | 0 |

My reading of the findings (one reviewer, placeholder-filled synthetic text):
* **VG-001:** 1,320 of 1,323 conversations are flagged (the three that are not have no agent message). The corpus
  never states that calls are recorded, so this reflects my assumed policy, not a defect in the calls. It shows
  VG-001 is only meaningful if the operator's policy actually requires the disclosure.
* **VG-002 (3 findings in total):** two are "I promise …" (plausible hits); the validation slice's single finding,
  "we will definitely take it into consideration", is **benign** and was left unfixed on purpose.
* **VG-003 (54 findings in total):** about 42 (78 %) are the company's own phone, fax or e-mail details, false
  positives by intent; 8 are agents reading out an account number (plausible true exposures, placeholder values);
  3 involve a third party's phone/e-mail or a temporary password announced as a number (plausible); 1 is unclear.
  The validation slice alone: 16 of 17 are company contact details, 1 is a temporary password equal to the account
  number (flagged, but labelled `PHONE`).
* **VG-004 / VG-005:** no findings on any slice. On the sample, 148 agent messages contained words such as
  "investigate" or "investment" and none was flagged (correct). One clear miss was found by keyword search
  ("I would recommend starting with a smaller investment amount") and is documented, not patched, because a broader
  "I recommend …" pattern would also flag harmless sentences ("I recommend trying to log in again").

## What this does not show
* Real calls, speech-to-text errors, other languages, other industries, or any recall (false-negative) figure.
* Anything about rules on text the reviewer did not read: only flagged items and a few keyword probes were examined.
* That the fixes generalise beyond this corpus: they were derived from it. The validation slice is one 433-conversation
  window of one synthetic corpus.

## Cost
The extra patterns make the rule engine somewhat slower. A same-machine A/B (alternating old and new rules on the same
3,000 benchmark conversations) gave a median engine throughput about 15–25 % lower with the new rules. The machine was
noisy during that test (absolute throughput about 3× below the earlier recorded runs for *both* rule sets), so treat the
ratio, not the absolute numbers, as the result. The recorded benchmark documents describe the earlier ruleset (see the
ruleset fingerprint in each).

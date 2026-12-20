# Muse QA intake and hosted repair trace (2026-12-18)

## Evidence provenance
Independent Muse audit of PR #4431 pinned at
`2082823b8563f3c81d583720814fbfba6037d91b`.
Owner-uploaded archive `pr4431-scheduler-qa-evidence-20261218.zip`
was read in full. SHA-256 verified:
`7566a9f08f5a35d8d5153bf3c0ad2933022c31c64c57c940fa714d2dbd76f9a4`.
Original external ZIP expires on 2026-12-20; the user uploaded
a second copy into the ChatGPT conversation. Do not assume
external URL longevity.

Muse report:
- F01 VERIFIED, 22/22 claim-persistence checks.
- F02 PARTIALLY VERIFIED: 13 operational writers clean; constructor lock leak.
- F03 PARTIALLY VERIFIED: abort primitive works; owner-authorized caller
  missing, generic release/extra-key stranding.
- F04 PARTIALLY VERIFIED: reservation after cancellation fenced, guidance
  launch after cancellation still admitted at pinned head.
- F05 PARTIALLY VERIFIED: original guard fixed, sibling row reads unconverted.
- F06 PARTIALLY VERIFIED: 83 authority probes; 57/59 equivalent candidates,
  2 indeterminate without raw diffs.
- F07 PARTIALLY VERIFIED: atomic on canonical SQLite + logger; mismatch
  and subclass paths can complete without atomic audit.

## Exact source and CI evidence
- Draft PR #4433 is stacked on untouched PR #4431. Existing
  source (F02, F03, F04) and focused hosted regression suite passed at
  `34bd7860458a1134964254cae646faaeec3641db`.
- Additional F05 sibling exact-name guard and source test suite passed
  at `58ca09740bb5d0905a4df76d4b2349eba705bf6e`.
- Narrow F07 canonical logger misbinding guard and ValueError-to-blocked
  result passed hosted tests at
  `5fd8e5b447b586ea670cef14df0dfd116881124f`.
- F07 repository subclasses and non-completion settlements remain
  potentially non-atomic. No claim of full F07 resolution.
- F03 protected caller and additional payload recovery are unimplemented.
- F06 strict mutation zero-raw-survivor gate and F08 CKR6 gate remain
  independent blockers; no scope bypass or waivers authorized.

## F06 previously ambiguous mutation diffs — now observed
The actual positive-lane mutmut `finding-diffs.txt` and `summary.json`
were opened from the previously downloaded hosted campaign archive
at source commit `8e0e361f77e05045491b38e8095e3a6c4d481aaa`.
The following two exact changes confirm that the `and` binds
only the final request/state pair, rather than altering the outer
dict type/shape checks:

```diff
# reserve_coding_worker_launch__mutmut_32
- or payload.get("coding_worker_request_id") != request_id
- or payload.get("external_execution_state") != "unconfirmed"):
+ or payload.get("coding_worker_request_id") != request_id and payload.get("external_execution_state") != "unconfirmed"):

# record_coding_worker_guidance_launch__mutmut_66
- or payload["coding_worker_request_id"] != request_id
- or payload["external_execution_state"] != "dispatch_reserved"):
+ or payload["coding_worker_request_id"] != request_id and payload["external_execution_state"] != "dispatch_reserved"):
```

The exact code's SQL CAS independently refuses wrong persisted request
and wrong external state in the original transaction. Thus these two are
**behavioral equivalence candidates**, not test kills. The owner-supplied
Muse report independently classified the other 57 with no material
survivor found. Historical authoritative positive-lane CI reported 215
target results (178 killed/37 survived), while Muse reconstructed
216; this enumeration mismatch has NOT been independently resolved.
Historical negative CI: 177 (155 killed/22 survived).
Archive SHA-256: positive
`ccfbf3869f567062263a6423f20b2508ec362fd29f7c045a6245edd7818334d8`;
negative
`60f6758646aa9b917911f03ea687c4a3ae4ff34950ed44104dc0e41f60afe684`.
The full raw finding diffs remain in the hosted CI artifacts and in
the downloadable archive from the original conversation, not committed
as complete files to GitHub. No mutation lane target or strict CI gate changed.

## Remaining blockers
Independent QA on this new exact candidate head; owner-authenticated
prelaunch abort caller; F03 extra-payload stranded claims; F07 custom
composition and noncompletion events; F06 equivalence policy;
F08 CKR6 failed gate; shared, atomic GitHub-native cross-run state.
No merge or live agent deployment, no Google Cloud.

## F03 protected readback compatibility

The attempted idempotency-decoupling query was reverted after checking Muse's original negative cases. `read_unconfirmed_coding_worker_claim` remains strictly bound to the task's idempotency key and persisted coding-worker request ID. This preserves the original protected-token disclosure boundary; mismatched identities remain fail-closed. Supporting different request and idempotency values for recovery requires an independently authorized contract change, not an implicit policy relaxation.

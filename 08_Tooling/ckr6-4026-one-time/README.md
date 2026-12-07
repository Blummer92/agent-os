# One-time #4026 capture + frozen replay (read-only, owner-gated, private)
 
**Status: Draft. No hosted rehearsal or capture is implied by local tests.**

**Do not expand this directory. Delete it with the workflow at retirement.**

This directory holds the code and synthetic fixture for the single approved
one-time Actions run that finishes the blind 500-PR CKR lesson-selection
investigation (#4026). Revised 2026-12-05 after owner correction: **no
frozen input is committed to public main.** The frozen requests, the five
wording arms, the cohort index, and the 14 draft proposals are staged
through an approved private input path (owner-supplied private repo + token)
and hash-verified in-run before any use. The only files committed here are
code, a synthetic fixture, a validation test, and the workflow itself.

| File | What it is | SHA-256 |
|---|---|---|
| `capture_snapshot.py` | Canonical capture (pinned selector) | `072bf22dca2c05f86a53a17dff48d7ebfefadc87aecf0a1454b38da6b082e96d` |
| `replay.py` | Blind replay harness (pinned selector `cd068fc9…`) | `2ca9f0a472ad037866c3f6db7472eaf08cd70782b85ec81b7b829f0886ee2ff8` |
| `validate_export.py` | Capture and prediction/diagnostic integrity checks | `d94544d62c932e9138778b4958d22c5f0b337deafea192f8866921db788f28a7` |
| `dry-run-fixture/` | Synthetic one-case request + synthetic snapshot (no real data) | — |
| `test_package.py` | Pytest package validation (use pytest --collect-only for the count) | — |

Private inputs (NOT in this repo; fetched at run time, hash-verified):

| File | SHA-256 |
|---|---|
| `inputs/requests.jsonl` (500 frozen requests) | `31705f53…9a41` |
| `inputs/LL122_WORDING_ARMS.json` (5 arms) | `6e83415e…01f` |
| `inputs/COHORT_500_SOURCE_INDEX.csv` (500 PRs; provenance only, not replay input) | `5b722510…637` |
| `inputs/NEW_PROPOSALS_OFFLINE_ONLY.json` (14 drafts) | `1aa45393…fcf1` |

How the run works (workflow `.github/workflows/agent-os-ckr6-4026-capture-replay.yml`):

1. **Verify the private destination.** Full mode verifies the frozen input
   hashes above. Dry mode checks out only `dry-run-inputs/` and `runs/dry-run/`,
   with no frozen input or Notion credential. Stage the two committed
   `synthetic-*.json` fixtures byte-for-byte under `dry-run-inputs/`.
2. **Preflight before capture.** `dry-run` mode proves both private transfer
   paths with one fake case and no Notion token: the job fetches the inputs,
   runs the pinned selector on the synthetic fixture, and exports the
   one-case output only after verifying the expected synthetic selection and
   diagnostics. Each checkout gets its own immutable
   `runs/dry-run/<checkout-sha>/` receipt. A main advance needs a new rehearsal
   for the new SHA; it does not overwrite the prior receipt. Obtain the hash
   from the private readback. Full mode verifies that receipt, its exported
   bytes, exact checkout, workflow SHA and ref, and stable private repository
   ID before reserving capture.
3. **Capture** the canonical catalog once (existing read-only Notion binding).
   A non-force push reserves the sole capture before Notion is accessed.
   The marker stays even if capture fails or is interrupted. The raw snapshot
   never leaves the runner.
4. **Replay** the frozen retrospective + draft views in a separate step
   without the Notion token. Predictions are exported with arm names intact;
   **ZIP B and the arm key are out of this job** — the coordinator masks the
   predictions after receipt, before any reviewer sees them. The full export
   contains 5,000 prediction/diagnostic pairs (500 cases × 2 views × 5 arms),
   including unscorable cases. Before export it verifies the snapshot page
   chain and totals, the full matrix, frozen request and selector identity,
   and that completed rows have agreeing selections and read diagnostics.
   This checks evidence consistency, not the relevance labels. Historical
   eligibility is not tested: no verified
   run-time snapshots exist. The dry run still checks unavailable vs abstention.
5. **Publish only a sanitized completion receipt** (step summary: counts,
   hashes, run ID), only after reading back every exported file from the
   exact private commit and checking its hash. Full export stays on the
   reservation commit; a rejected push or missing readback is not success.
   Do not reset a consumed reservation after interruption. No artifact
   export. Retire the workflow and this directory after verification.

Private route (owner to confirm): `vars.CKR6_4026_PRIVATE_REPO` (the private
repo; inputs under `inputs/`, exports under `runs/`) and
`secrets.CKR6_4026_PRIVATE_TOKEN` (a fine-grained PAT with contents
read+write on that repo). Reviewer retrieval: the owner grants the Muse
GitHub App read access to the private repo, or downloads the export and
hands it to Muse.

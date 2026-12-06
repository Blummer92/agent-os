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
| `capture_snapshot.py` | Canonical capture (pinned selector) | `fd564330…1532` |
| `replay.py` | Blind replay harness (pinned selector `cd068fc9…`) | `30c815f6…17a0` |
| `dry-run-fixture/` | Synthetic one-case request + synthetic snapshot (no real data) | — |
| `test_package.py` | Pytest validation (9 tests) | — |

Private inputs (NOT in this repo; fetched at run time, hash-verified):

| File | SHA-256 |
|---|---|
| `inputs/requests.jsonl` (500 frozen requests) | `31705f53…9a41` |
| `inputs/LL122_WORDING_ARMS.json` (5 arms) | `6e83415e…01f` |
| `inputs/COHORT_500_SOURCE_INDEX.csv` (500 PRs) | `5b722510…637` |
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
   diagnostics. The workflow reads back each export at the pushed commit and
   checks its hash. The reviewer independently retrieves and verifies those bytes. `full` mode first verifies the owner-approved
   dry-run receipt (hash supplied at dispatch) and stops before the capture
   if it is absent or mismatched.
3. **Capture** the canonical catalog once (existing read-only Notion binding).
   The raw snapshot never leaves the runner.
4. **Replay** the frozen retrospective + draft views in a separate step
   without the Notion token. Predictions are exported with arm names intact;
   **ZIP B and the arm key are out of this job** — the coordinator masks the
   predictions after receipt, before any reviewer sees them.
5. **Publish only a sanitized completion receipt** (step summary: counts,
   hashes, run ID). No artifact export. Retire the workflow and this
   directory after the run is verified.

Private route (owner to confirm): `vars.CKR6_4026_PRIVATE_REPO` (the private
repo; inputs under `inputs/`, exports under `runs/`) and
`secrets.CKR6_4026_PRIVATE_TOKEN` (a fine-grained PAT with contents
read+write on that repo). Reviewer retrieval: the owner grants the Muse
GitHub App read access to the private repo, or downloads the export and
hands it to Muse.

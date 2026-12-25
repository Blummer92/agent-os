# Patch manifest

| Item | Repository baseline | Integration |
| --- | --- | --- |
| Main-based remediation | `858c64b1be73594c9f54e07150355af7bfbdd5c6` | Draft branch `fix/ckr6-evidence-remediation-20261225`. Review and validate the exact committed head. |
| Draft follow-up | `c8d0f79469a631a85a21f5b78096f279cfc4e555` | Branch `fix/ckr6-remediation-followup-20261225`. Includes the CI test-ID correction and RC-039/040/043/053/054. Kept off the draft’s active head to avoid another automatic Phase 5 campaign. |
| #4470 mutation reporter | `392dea2bd839f878887c464b0cdc92775f31cedb` | Separate patch for `scripts/quality_ci/pr4470_refactor_mutmut.py`. Apply with `git apply --check` against a checkout of that head. Keep separate until #4470’s campaign can run. |
| #4478 | `0cc2aa869155635c18ddc08b115096ede5cfac98` | Private delivery implementation remains on its original PR. Requalify independently. |
| #4486 | `6ad60458891c229c722076c6fe5035b4d3267cf5` | Reconcile the Validation Gate workflow before final trusted-publisher qualification. |
| Merged #4477 | `17a4aef6f05e743b84b17bc780f4aa08b873a85d` | Historical head. Preserve the existing one-use Scheduler claim contract. |

#4470 also changes the autonomous integration tests. Resolve shared test-file changes against the exact current PR head. The reporter patch is specific to #4470 and should not be applied to main before the reporter exists there.

Evidence inputs and SHA-256 hashes

- `ckr6-evidence-20261225T164840Z (1).tar.gz` · `675e7ec77b5f1265779a3b6c16d4bd6f14ae6031007ceb299314eadfebbe1da2`. Internal checksum manifest verified.
- `CKR6_RECOVERY_EVIDENCE(2).zip` · `c988d2a26f4697be6730da64f1fa97e5c0618a4508c31dbb94d421f31db33e5e`. The reporter replay used `ci/17831883146.zip`.

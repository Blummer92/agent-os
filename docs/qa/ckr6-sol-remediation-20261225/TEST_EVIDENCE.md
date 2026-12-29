# Test evidence

The local checkout was materialized from GitHub’s exact tree for main `858c64b1be73594c9f54e07150355af7bfbdd5c6`. Reused source files were matched against their canonical Git blob hashes. Tests used Python 3.12.16, pytest 8.4.2 or 9.0.2 for the focused checks, and the existing compatible isolated dependency environment. Set the three tooling package source directories on `PYTHONPATH` with the repository root and use the execution-service’s normal pytest preflight.

| Scope | Command from repository root | Result |
| --- | --- | --- |
| Selector | `python -m pytest -q 08_Tooling/agent-memory-context-manager/tests/{test_ckr2_negation_hints,test_ckr2_applicability_evidence,test_lesson_applicability_invariance}.py` | Exit 0, 217 passed. The six new specificity, exclusion and success cases failed on the baseline. The exclusion-restatement case also failed before its fix. |
| Gateway, consumption and classification | `python -m pytest -q 08_Tooling/agent-os-execution-service/tests/{test_ckr6_model_gateway,test_ckr6_result_consumption,test_ckr6_classification_contract_regression}.py -k 'not uid_cannot_be_claimed and not supervisor_allows_only and not supervisor_post_spawn and not supervisor_missing_readiness and not isolated_worker_one_shot_guidance_pilot'` | Exit 0, 305 passed, six deselected. Five cases require local Unix sockets. One native worker test remains for host QA. The staged boundary check failed in three cases on the baseline and correctly refused a future timestamp. |
| Synthetic autonomous composition | `python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_autonomous_e2e.py` | Exit 0, 102 passed. The two new blocked-state expectations reproduced the baseline idle result. Uses the real scheduler and durable dispatch state with synthetic providers. |
| Host preflight | `(umask 002; python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_host_preflight.py)` | Exit 0, 26 passed. Baseline exit 1, 25 failed and one passed. |
| Trusted publisher | `python -m pytest -q tests/test_agent_os_trusted_status_publisher{,_negative_controls}.py` | Exit 0, 113 passed. New comparison job was previously rejected as unknown. Negative controls reject its failed job and missing comparison step. |
| Protected learning recovery | `python -m pytest -q tests/agent_os_notion_lessons_write/test_protected_publisher_repair.py -k 'recovery_settles_only or malformed_record or late_arrivals'` | Exit 0, five focused tests passed. The full publisher-repair file also passed all 43 tests. No provider reads or writes for explicit no-publication outcomes. |
| #4470 exact-head reporter | Offline replay of `ci/17831883146.zip` from the recovery archive and a synthetic mixed-state inventory. | Replay exit 0. The expected reporting/gate exceptions remain enforced. No mutation subprocess or campaign ran. |

The results above establish local and synthetic behavior. Provider delivery, physical host execution, Notion publication, and protected status App rollout require their own verification.


## Follow-up checkpoint

- Restored `test_execute_envelope_projects_attempt_id_through_serialize_and_parse` as a standalone test and added `test_execute_envelope_refuses_activation_for_different_attempt`. Both pass in the focused run.
- `python -m pytest -q tests/test_agent_os_command_reconciliation.py tests/test_agent_os_command_reconciliation_live.py tests/test_3689_pyan3_advisory.py 08_Tooling/agent-os-execution-service/tests/test_failed_repair_admission.py` exited 0 with 73 passing tests. The two scope regressions reproduced on their baseline before the fixes. The workflow-scope shell replay also passed in both applicable and not-applicable cases.
- `python -m pytest -q tests/quality_ci/test_mutmut_campaign.py -k 'production_selector or unverified_target_state or generated_mutant_inventory or real_kills_and_survivors or incomplete_mutation_triage'` exited 0 with 12 passing tests. The production selector campaign prepared two positive and five negative function targets through the real harness. The selector retrieval/preflight baseline ran 171 tests successfully. One legacy MCP compatibility test could not import `httpx2.EventSource` in this environment.
- The tagged Pyan3 2.9.0 source scan used the 325 committed Python inputs from the pinned repository subset and the two published runtime changes within that scope. It exported 5,317 nodes and 12,196 edges without truncation. The linked graph builder completed with 9,051 nodes, 13,350 edges and 89 Scheduler source files.
- Draft #4488 exact-head CI executed all eight baseline and eight candidate shard jobs. The comparison reported zero new test failures, one preexisting failure and one missing baseline test ID. The follow-up repairs that missing ID locally. The CKR6 mutation boundary gate reported a separate failure. Opening the draft automatically started the pre-existing Phase 5 shadow workflow. No full campaign was manually started or rerun.

## Architecture integration checkpoint

Tested source b10bac3a0e1748e8c590be98ddc3348eee8acab8.

- **362 passed.** `python -m pytest -q 08_Tooling/agent-memory-context-manager/tests/{test_ckr2_negation_hints,test_ckr2_applicability_evidence,test_lesson_applicability_invariance,test_lesson_retrieval_orchestrator}.py`. The new approved-group tests first failed on baseline. Negative controls cover cross-criterion stitching, overstuffing, mismatched group text and global exclusion precedence.
- **470 passed.** `python -m pytest -q 08_Tooling/agent-os-execution-service/tests/{test_ckr6_autonomous_e2e,test_ckr6_result_consumption,test_ckr6_github_bridge,test_ckr6_autonomous_run_evidence}.py tests/test_agent_os_architecture_receipts.py`. The synthetic owner-approved task reaches a sufficient signed receipt from one retrieval read. A verified producer result with failed downstream revalidation is accepted. Failed producer jobs, unrelated failures and forged evidence are refused.
- Both Pyan3 projections completed at the exact source SHA and produced untruncated raw node and edge exports. The Draw.io XML was parsed and every connector endpoint validated against its page. The historical reconciliation includes 168 distinct rows.
- Hosted LikeC4 1.61.1 validation and public snapshot readback passed for the canonical projection at the source checkpoint. The expanded projection and Draw.io views contain source evidence only. [Hosted architecture run](https://github.com/Blummer92/agent-os/actions/runs/51826558823)
- No mutation campaign was launched locally. Draft synchronization can start the repository’s existing CI and Phase 5 workflow. Preserve their exact head identity and interpret all results separately from the opt-in production selector mutation inventory.


## Hosted fixture correction

The first exact-head focused job found positive tests whose test doubles did not accept the verifier’s exact-attempt API. The GitHub simulator reproduced the same mismatch in protected debugging tests, and an earlier long-criterion test still imported the former helper name. The follow-up changes only these tests and fixtures plus this documentation. It leaves the original test identities and assertions on refusal boundaries intact.

The canonical preview snapshot was 92df9e6b582a707fc4b3c34f9f5ee6382ed6d792. Its compiler-validated LikeC4 file has SHA-256 b062dd3a1ec4911ede3f27684f4ee780a6d37d7589f725312c0039877f3fd78e. The expanded local snapshot manifest verified 266 files including 89 Scheduler source-file query shards.

The fixture checkpoint passed 544 focused admission, runtime and receipt tests; 431 adjacent protected-host, Gateway, CI-failure-source and debugging tests; and four Stage 1 production-connection tests. The selector group remained at 362 passing. The first hosted comparison found zero missing baseline test IDs and 114 new failures before fixture correction. The next hosted comparison is required to confirm the complete regression effect.


At sanitized checkpoint 7c7a9d5bdb8e86305d85324264729dfda4c1e163, all four hosted focused suites passed (834, 161, 1,148 and 284 tests). The hosted comparison collected 10,354 baseline and 10,373 candidate cases. It reported zero missing baseline IDs, two new failures and one preexisting failure. The two remaining failures shared an obsolete private-delivery simulator job-read signature. The fixture correction passes all three resolver-composition cases locally. The preexisting isolated-worker guidance failure remains for separate qualification. [Focused and comparison run](https://github.com/Blummer92/agent-os/actions/runs/51828176968)

The separate CKR6 admission boundary reported ckr6-issue-link-missing at that head. The PR needs a verified canonical issue link and normal owner admission. [Exact-head boundary job](https://github.com/Blummer92/agent-os/actions/runs/51828176968/job/160230577722)

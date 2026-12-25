# Test evidence

The local checkout was materialized from GitHub’s exact tree for main `858c64b1be73594c9f54e07150355af7bfbdd5c6`. Reused source files were matched against their canonical Git blob hashes. Tests used Python 3.12.16, pytest 9.0.2 for the runtime checks, and the existing compatible isolated dependency environment. Set the three tooling package source directories on `PYTHONPATH` with the repository root and use the execution-service’s normal pytest preflight.

| Scope | Command from repository root | Result |
| --- | --- | --- |
| Selector | `python -m pytest -q 08_Tooling/agent-memory-context-manager/tests/{test_ckr2_negation_hints,test_ckr2_applicability_evidence,test_lesson_applicability_invariance}.py` | Exit 0, 217 passed. The six new specificity, exclusion and success cases failed on the baseline. The exclusion-restatement case also failed before its fix. |
| Gateway, consumption and classification | `python -m pytest -q 08_Tooling/agent-os-execution-service/tests/{test_ckr6_model_gateway,test_ckr6_result_consumption,test_ckr6_classification_contract_regression}.py -k 'not uid_cannot_be_claimed and not supervisor_allows_only and not supervisor_post_spawn and not supervisor_missing_readiness and not isolated_worker_one_shot_guidance_pilot'` | Exit 0, 305 passed, six deselected. Five cases require local Unix sockets. One native worker test remains for host QA. The staged boundary check failed in three cases on the baseline and correctly refused a future timestamp. |
| Synthetic autonomous composition | `python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_autonomous_e2e.py` | Exit 0, 102 passed. The two new blocked-state expectations reproduced the baseline idle result. Uses the real scheduler and durable dispatch state with synthetic providers. |
| Host preflight | `(umask 002; python -m pytest -q 08_Tooling/agent-os-execution-service/tests/test_ckr6_host_preflight.py)` | Exit 0, 26 passed. Baseline exit 1, 25 failed and one passed. |
| Trusted publisher | `python -m pytest -q tests/test_agent_os_trusted_status_publisher{,_negative_controls}.py` | Exit 0, 113 passed. New comparison job was previously rejected as unknown. Negative controls reject its failed job and missing comparison step. |
| Protected learning recovery | `python -m pytest -q tests/agent_os_notion_lessons_write/test_protected_publisher_repair.py -k 'recovery_settles_only or malformed_record or late_arrivals'` | Exit 0, five passed. No provider reads or writes for explicit no-publication outcomes. |
| #4470 exact-head reporter | Offline replay of `ci/17831883146.zip` from the recovery archive and a synthetic mixed-state inventory. | Replay exit 0. The expected reporting/gate exceptions remain enforced. No mutation subprocess or campaign ran. |

The results above establish local and synthetic behavior. Provider delivery, physical host execution, Notion publication, and protected status App rollout require their own verification.

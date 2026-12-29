# F-06: exact-head raw-survivor inventory and equivalence probes

Source: [PR #4431](https://github.com/Blummer92/agent-os/pull/4431) at `8e0e361f77e05045491b38e8095e3a6c4d481aaa`.
Original [positive/negative hosted mutmut run](https://github.com/Blummer92/agent-os/actions/runs/50396971121):
positive 178 killed / 37 raw survived; negative 155 killed / 22 raw survived.
**All 59 remain RAW SURVIVORS under the unchanged strict zero-survivor gate.**

This is not a kill list. It is a testable **equivalence proposal** for external
review. Do not change target methods, select fewer tests, count import errors as
kills, or exempt entries automatically.

The read-only SQLite/Python runtime probes in
`tests/test_scheduler_f06_equivalence_probes.py` check the relevant
preconditions (case folding, row-key lookup, conditional SQL CAS with both
request/state values, the JSON path exception, falsey JSON serialization,
required-key pop and same-task owner inference). They do NOT prove all code
paths, replace the actual mutation campaign or authorize worker dispatch.

## Exhaustive ID inventory

| Lane | Exact mutant suffix | Provisional category | Why no legal behavioral distinction has yet been demonstrated |
|---|---|---|---|
| positive | `reserve_coding_worker_launch__mutmut_10` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_17` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_18` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_20` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_21` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_31` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_32` | CAS_REDUNDANT_GUARD | OR-to-AND in request/state preflight; matching SQL CAS checks both independently. |
| positive | `reserve_coding_worker_launch__mutmut_65` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_66` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_68` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_69` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_71` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_72` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_74` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_77` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_80` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_81` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_83` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_84` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `reserve_coding_worker_launch__mutmut_86` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_44` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_51` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_52` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_54` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_55` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_65` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_66` | CAS_REDUNDANT_GUARD | OR-to-AND in request/state preflight; matching SQL CAS checks both independently. |
| positive | `record_coding_worker_guidance_launch__mutmut_96` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_97` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_99` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_100` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_102` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_103` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_105` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_108` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| positive | `record_coding_worker_guidance_launch__mutmut_109` | JSON_PATH_PRECONDITION | Uppercase JSON key differs generally; existing exact two-key preflight excludes a previous guidance key. |
| positive | `record_coding_worker_guidance_launch__mutmut_111` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_29` | OVERWRITTEN_INITIAL_VALUE | Initial payload_output overwritten on successful output, otherwise value unused. |
| negative | `settle_unconfirmed_execution__mutmut_34` | FALSEY_JSON_FLAG | allow_nan=None and False both reject nonfinite floats. |
| negative | `settle_unconfirmed_execution__mutmut_44` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_51` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_52` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_54` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_55` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_65` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_85` | REQUIRED_KEY_DEFAULT | Exact state check requires external_execution_state before pop; missing default has no effect. |
| negative | `settle_unconfirmed_execution__mutmut_107` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_108` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_110` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_111` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_113` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_114` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_116` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_117` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_119` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_123` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_149` | SAME_TASK_AUDIT_INFERENCE | Null workflow argument inferred from the same locked tasks row in _insert_event. |
| negative | `settle_unconfirmed_execution__mutmut_157` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |
| negative | `settle_unconfirmed_execution__mutmut_170` | SQLITE_CASE_EQUIVALENCE | SQLite SQL keyword/identifier spelling or sqlite3.Row case-insensitive lookup; unchanged JSON literal or parameter values. |

## Qualification before any acceptance change

- Independent reviewer must validate **each of the 59 full diffs**, not just the seven category labels, including changed SQL predicates and audit data.
- Case-folded SQL and `sqlite3.Row` identifiers are NOT evidence that case changes inside JSON path expressions are equivalent. The JSON-path case is justified only by the existing exact two-key preflight.
- The two changed OR/AND guards are redundant ONLY while the original request ID and external state remain independently protected by the guarded SQL UPDATE, within the same original-claim transaction.
- Audit workflow inference requires an existing original task under an immediate transaction and `_insert_event` ownership checks; this is not a general license for null workflow IDs.
- The untouched real mutmut gate continues to FAIL if any survivor remains. Formal independent review and owner-approved equivalence policy would be required before changing any acceptance rule. No policy change is in this PR.
- Multi-host Scheduler deployment remains BLOCKED, independent of F-06, pending a durable GitHub-native single-winner store and protected caller verification.

Evidence is reproducible with `python -m pytest -q 08_Tooling/workflow-scheduler/tests/test_scheduler_f06_equivalence_probes.py` and the original linked GitHub Actions artifacts.

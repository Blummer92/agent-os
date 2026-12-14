# AST-grep structural context for CKR lesson selection

Bounded contract: verified ast-grep definition observations may supplement
CKR lesson selection as a relevance hypothesis. They never attest lesson
applicability in the `lesson_applicability.py` verified-observation sense,
currentness, provenance, or write authority, and they never activate that
contract. The verified-observation contract stays deliberately unactivated;
activating it remains an owner decision.

## Pieces

- `StructuralFinding`
  (`agent_memory_context_manager/coding_knowledge_selection.py`): a frozen
  dataclass carrying one observed definition: `source_path`, `kind`
  (`function_definition` or `class_definition`), `name`, `line_start`,
  `line_end`, `column_start`, `column_end`, `blob_sha1`, `head_sha`,
  optional `base_sha`, and `support`, which must be `"verified"`. Every
  field is validated on construction; anything else raises, so unsupported
  or ambiguous observations can never enter a request.
- `CodingKnowledgeRequest.structural_findings`: a tuple of at most
  `MAX_STRUCTURAL_FINDINGS = 100` findings. Empty (the default) means
  today's behavior, byte-identical: definition cases abstain and the
  existing matcher decides exactly as before.
- Producer mapper
  (`agent_memory_context_manager/structural_context.py`):
  `structural_findings_from_report` translates one advisory report
  (`agent-os-ast-grep-advisory/1`) into findings, or raises
  `StructuralContextRefused`. It is pure mapping: no subprocess, no git,
  no network. The MCP ast-grep tool remains the single engine route.
  `parse_structural_findings` strictly parses the MCP tool's
  list-of-mappings parameter and raises `ValueError` on any malformation
  or oversize.

## Report validation (fail-closed)

`structural_findings_from_report` accepts `definitions`,
`changed-definitions`, and `sync-function-pattern` reports under the same
validation, and refuses — never returning partial findings — on any of:

- report not a mapping, or schema other than
  `agent-os-ast-grep-advisory/1`;
- status other than `observed` (a refusal payload's own `reason_code` is
  carried through when present);
- operation outside the three accepted values;
- `advisory_only` not `True`, `merge_authority` not `False`, or
  `ckr_integration` not `False`;
- engine other than `{name: "ast-grep-py", version: "0.51.3"}`;
- `head_sha` (or `base_sha`/`tree_sha`, when present) not 40 lowercase hex;
- `files` not a list, a file record without a valid path/blob SHA-1, a
  `finding_count` that does not equal its findings, or any finding that
  fails `StructuralFinding` validation;
- more than 100 findings in total.

A refusal means "no structural context": the caller proceeds with a
request without findings, and selection falls back to today's behavior.
Findings from a `changed-definitions` report carry `base_sha` from the
file's `base_git_blob_sha1`; other operations carry no `base_sha`.

## Definition cases

A lesson's source-owned applicability cases may include definition cases
alongside positive, path, and exclusion cases:

```text
definition:<path>:<kind>:<name>:<line_start>:<line_end>:<blob_sha1>
```

Strict-shape-or-fall-through: a case is kind `definition` only when all six
fields validate exactly (path, kind, name, line span, and 40-hex blob, as a
`StructuralFinding` would require). Anything else — including prose
starting with `definition:` — falls through to the existing positive/path
classification, preserving today's behavior for all existing cases.

Matching requires exact equality on all six fields against one request
finding. No semantic relationship is invented: a method and a module
function with the same name in the same file are distinguished by span and
blob.

Evaluator rules (`evaluate_applicability`):

- Definition cases abstain when the request carries no findings: they are
  excluded from satisfied/unsatisfied, recorded in the `abstained` field
  of `ApplicabilityEvaluation` (also present in `to_dict` and mentioned in
  the explanation), and neither block nor promote.
- When findings are present, a definition case must match exactly or it is
  unsatisfied and blocks, like a path case.
- If all cases abstain (a definition-only lesson, no findings), the lesson
  does not match, with reason
  `applicability-definition-cases-abstained`.
- A definition case alone never promotes: the existing
  `applicability-positive-case-missing` rule still applies when findings
  are present. Definition cases supplement positive cases; they do not
  replace them.
- Exclusions fire and contradicted guidance wins exactly as today;
  definition cases participate in neither beyond the above (they are not
  positives).
- `_match_candidate` changes no score. When applicability matched and at
  least one satisfied index is a definition case, the fallback reasons
  become `("applicability-evidence-text-match", "definition-case-matched")`.
  The path-match substring heuristic is untouched and never consumes
  findings.

## Wiring (one caller)

Only the issue-start path is wired:

- `activate_issue_start_lesson_preflight` accepts
  `structural_findings: tuple[StructuralFinding, ...] = ()` and forwards it
  into the request.
- The MCP tool `activate_agent_os_issue_start_lessons_tool` accepts
  `structural_findings: list[dict[str, object]] | None = None`, parses it
  with `parse_structural_findings`, and forwards it (precedent: the
  `lesson_rows` parameter of the same shape).

Explicitly not wired (follow-ups, each needing its own authorization):

- the failed-repair facade/tool, the GitHub comment envelope, and the
  Scheduler;
- the `lesson_applicability.py` verified-observation contract (not
  activated);
- the default MCP profile: the ast-grep tool stays in the opt-in
  `local-ast-grep` profile only, so the profile separation remains the
  security boundary and the bridge carries data — findings — not tool
  access.

## Worked example (frozen change)

The frozen change under review is head `02cd142d` against base `a1dc84be`.
The advisory `changed-definitions` report for
`scripts/agent_os_issue_acceptance/readiness.py` observes the changed
definition `_dependencies_check` spanning lines 971–1034, bound to the
file's blob SHA-1 (40 hex; the mission brief records its prefix
`c1e63f8b` — the full value comes from the report itself, never from
memory). The mapper turns that one finding into:

```python
StructuralFinding(
    source_path="scripts/agent_os_issue_acceptance/readiness.py",
    kind="function_definition",
    name="_dependencies_check",
    line_start=971,
    line_end=1034,
    column_start=<from the report>,
    column_end=<from the report>,
    blob_sha1=<40-hex blob SHA-1 from the report>,
    head_sha=<40-hex head SHA from the report, beginning 02cd142d>,
    base_sha=<40-hex base blob SHA-1 from the report, when present>,
)
```

A lesson whose Supporting Cases include a positive case evidenced by the
task's capability hints plus the definition case

```text
definition:scripts/agent_os_issue_acceptance/readiness.py:function_definition:_dependencies_check:971:1034:<40-hex blob SHA-1>
```

matches when the request carries that finding: the positive case and the
definition case are both satisfied, and the fallback reasons name
`definition-case-matched`. The same lesson with an empty-findings request
abstains on the definition case and is decided by its positive case alone.
A lesson whose definition case names an untouched definition (different
span or blob) does not match on this evidence.

## Limitations

- Structural context is a relevance hypothesis, like a path case. It does
  not prove a lesson applies, is current, or is authoritative.
- Only definitions the pinned engine observes, in files the advisory is
  allowed to read, can be named; anything else refuses or abstains rather
  than guessing.
- Findings are bound to one (head, base, blob) triple. A finding from one
  revision never matches a definition case naming another revision's blob.
- The 100-finding cap is per request; larger reports refuse outright
  instead of truncating.

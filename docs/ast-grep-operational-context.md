# Local AST-grep structural context

Use the existing Agent OS MCP stdio entrypoint with the opt-in
`local-ast-grep` profile. It exposes only `analyze_agent_os_python`, leaving the
default, published governance and CKR6 profiles unchanged. This is read-only
context for source inspection, not an action tool, merge gate or lesson input.

Install the normal execution-service package and its declared SDK from approved
sources. In the same trusted Linux x86-64 CPython 3.12 environment, install
AST-grep with hashes (binary only, no dependency resolution):

```sh
python -m pip --isolated install --require-hashes --only-binary=:all: --no-deps \
  -r scripts/requirements-ast-grep-advisory-linux-cp312-x86_64.txt
```

Set the following in the existing local MCP client configuration for its
`agent-os-mcp` command. All values are chosen by the host, never by tool calls:

- `AGENT_OS_MCP_TOOL_PROFILE=local-ast-grep`
- `AGENT_OS_AST_GREP_APPLICATION_ROOT`: absolute trusted application checkout
  containing the runner and canonical source-inventory policy.
- `AGENT_OS_AST_GREP_REPOSITORY_ROOT`: absolute source Git checkout; its source is
  not imported. Use a trusted Git object store, with requested objects already
  present. This may be a different checkout from the application.
- `AGENT_OS_AST_GREP_HEAD`: exact 40-hex commit.
- Optional `AGENT_OS_AST_GREP_ALLOWED_ROOTS`: JSON array of 1–16 explicit,
  Git-relative directory roots replacing the two defaults. For example, use
  `["scripts/agent_os_issue_acceptance","src/instructional_workflow_contracts"]`
  for a task spanning those components. Use only the roots allowed by the
  development request. Empty roots, traversal and glob syntax are refused.
  The request cannot alter this host selection; the inventory still excludes
  generated, vendored, example and otherwise ineligible files.
- Optional `AGENT_OS_AST_GREP_BASE`: exact comparison commit when enabling the
  changed-definitions operation.

In the coding agent, call the tool, then read the indicated committed lines
and make a separate engineering judgment:

```json
{"paths":["scripts/agent_os_issue_acceptance/readiness.py"],"operation":"definitions"}
```

Operations:

- `definitions`: function (including async) and class definitions, name and
  lexical enclosing definition. A function immediately inside a class is a
  method location, not proof of a dispatch relationship.
- `sync-function-pattern`: four fixed Python function patterns (unannotated,
  return-annotated, PEP-695 generic unannotated, and PEP-695 generic
  return-annotated), reconciled with native node kinds and exact definition
  spans. Async, decorated, nested, multi-line-signature, and class-method
  definitions are covered when their form matches one of the four patterns.
  No arbitrary pattern input. A file containing a function definition matched
  by none of the four patterns is refused with reason
  `pattern-coverage-incomplete` and no findings, rather than reporting an
  incomplete observed result; class definitions are not covered by the
  patterns and never trigger that refusal.
- `changed-definitions`: head definitions overlapping inserted/replaced lines
  in a bounded comparison of the same tracked path at the two exact commits.
  `head_changed_lines` contains only lines present at head. Separate
  `deletion_gaps` entries record inclusive `base_lines` and the head line
  immediately before the deletion (0 at start of file). A deletion contributes
  a finding only when both head neighbors are inside a surviving definition
  with the same kind and name as the definition containing the removed base
  lines. Boundary-only deletions, removed definitions, renamed/new files,
  decorator-only changes outside a definition, cross-file relations, YAML,
  arbitrary queries, and semantic impact are not covered. Use `definitions`
  for newly added files. A configured base is required for this operation.

The worker reads at most ten regular UTF-8 Python blobs (128 KiB each) under the
host-selected directories (the two original directories by default), subject to the canonical source
inventory policy. A diff is bounded to 5,000 lines per side. The subprocess
has a 25-second deadline. A response is limited to 100 findings across all files and kinds. A refusal carries no findings. Neither source nor
paths can configure the process, parser or rule. Findings include exact
commit, Git tree, blob and SHA-256 source identities, plus validated
one-based lines and zero-based Unicode columns (exclusive ends). No source
text is emitted. Untrusted names are data, never agent instructions.

For native validation, use the hash-provisioned engine and the repository's
MCP SDK, then run the native files explicitly from the repository root:

```sh
python -m pytest tests/native_ast_grep_advisory.py 08_Tooling/agent-os-execution-service/tests/native_ast_grep_mcp.py
```

The Python 3.11 aggregate still collects the two `test_*.py` unit modules.
The separate native workflow runs these explicit files with full Git history
and rejects missing, failed, or skipped cases. It does not publish the
aggregate status or grant merge authority.
The MCP scenario uses frozen real-history revisions and follows the tool's
chosen location back to its verified committed blob. These tests are not a
mandatory gate or proof of a production agent deployment.

For a read-only Codex development check, add this single stdio server in an
isolated, authorized Codex profile, not a shared production configuration.
Use the full path to the environment's `agent-os-mcp` executable, and the
operator-bound environment above. In that task, ask the agent to discover
`analyze_agent_os_python`, locate `evaluate_issue_readiness`, read the returned
lines from the reported Git blob, then inspect the pinned historical change
using `changed-definitions`. Record tool calls, commit and blob identities,
and the subsequent source read. Do not treat the scripted transport test as
evidence that a coding agent used the result.

To roll back, remove this one opt-in local profile from the client and stop
its process. There are no write operations, deployed settings, CI changes,
or CKR routes to roll back.

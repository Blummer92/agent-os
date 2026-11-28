# ast-grep: next qualification target, not a validated primary

## What was verified

- Published version [ast-grep 0.51.3](https://github.com/ast-grep/ast-grep/releases/tag/0.51.3), exact upstream commit `22d84c44939dd93a128d2b29fd860563d86d4d92`, MIT [license](https://github.com/ast-grep/ast-grep/blob/0.51.3/LICENSE), 16 November 2026 published release. [PyPI metadata and wheel hashes](https://pypi.org/project/ast-grep-py/0.51.3/#files) record matching CPython 3.12 wheels for Linux x86-64/ARM64 (manylinux glibc 2.28+) and macOS ARM64 (11+)/x86-64 (10.12+). Compressed wheels ~5.7–5.8 MB. Confirm distribution separately on each intended CPU/ABI. Published binaries do not prove runtime compatibility.
- [Python API](https://ast-grep.github.io/guide/api-usage/py-api): `SgRoot(source, language)`, rule/config matches, named captures, parent/ancestor constraints, exact substrings and ranges. [Relational rules](https://ast-grep.github.io/guide/rule-config/relational-rule) support `inside`, `has`, `precedes`, `follows` over syntax, not evaluated runtime paths. Rule testing and [CLI JSON](https://ast-grep.github.io/guide/tools/json) avoid owning general pattern traversal or a custom pattern language. [Language list](https://ast-grep.github.io/reference/languages) includes Python and YAML; YAML parsing does not authenticate workflow meaning.
- [CLI outline](https://ast-grep.github.io/guide/outline-code) is more relevant than previously discussed: symbol signatures, imports, members and ranges in JSON; docs say alpha since 0.44.0 and 0.51.3 release explicitly notes built-in outline rules. This could replace custom syntax inventory for supported languages. It is **local syntax**, not a reference resolver, module call graph, name/type binding or a before/after mechanism differencer. Treat outline as experimental and verify CLI release behavior instead of assuming it in the Python wheel.
- [Custom parser support](https://ast-grep.github.io/advanced/custom-language) loads native parsers subject to explicit policy. Do not use PR-supplied grammar binaries, config, scripts, autofixes, or project rules. For the prototype use Python in-memory reads with reviewed trusted patterns. For CLI compare approved explicit config and exact inputs in a clean isolated environment, with rewrites disabled by usage.
- [Official WASM route](https://ast-grep.github.io/guide/api-usage/wasm-api.html) needs separate web-tree-sitter runtime and language grammar artifacts and has different configuration. It was not an available, comparable native experiment here. No external AI needed.

## Installation record and scope

Authorized host is Debian glibc 2.41, Linux x86-64, CPython 3.12.14. `sg` resolves to the group utility, not ast-grep. No `ast-grep`, `rustc` or `cargo` executable was found; no approved matching wheel artifact was found. The fresh isolated `pip download --only-binary=:all: --no-deps --require-hashes` exited 1 before a wheel could be checked/downloaded; the index returned no versions here. Earlier configured shell PyPI index/direct wheel and GitHub binary reads timed out. Fresh browsable PyPI metadata independently proves the matching published wheel exists; the browsing service did not supply the binary. No approved alternative mirror was evidenced and no new host/remote job was modified. This is an **acquisition/environment blocker**. Neither an ABI incompatibility nor an analytical capability failure was observed. Native execution, heap, latency and detection accuracy are null. Don't claim a result based on local reference predicates.

## Fresh measured controls

`extra-reference.json` is a fresh **CPython syntax reference** experiment, not output from ast-grep. Seven reference/integrity tests passed, one native test skipped. The paired prototype emits source-anchored syntax observations from six new benign references and three pinned file pairs; `native-status.json` preserves the blocked branch. No lesson selection was scored.

| Reference control | Checked fact | Why a naive detector fails |
|---|---|---|
| equivalent guard refactor | `if` guard pattern disappears; equivalent conditional expression remains | Removal of pattern is not disappearance of validation |
| conditionally reordered calls | call line order flips; branches change | lexical order cannot prove events occur on the same path |
| display fallback added | typed exception handler and default caption each appear | evidence can locate fallback, not decide when it is unsafe/appropriate |
| display-state label changed | `queued` call replaced by `done` call | not a state-machine reachability or transition-validity proof |
| handler widened | named catch class switches locally | measure semantics only after verifying actual class binding and affected paths |
| report-revision comparison withdrawn | literal local `!=` guard no longer present | cannot attest global absence of checks or which revision ran |

Pinned supplementary evidence (full object IDs and hunk ranges in `extra-pins.json` / `extra-reference.json`):

- [#4114 selector](https://github.com/Blummer92/agent-os/blob/4903ae9e915515e3476ab0d0ef19682bbef6f287/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py#L580) introduces a relevant reason-name declaration/reference at lines 580/705; [bridge source](https://github.com/Blummer92/agent-os/blob/4903ae9e915515e3476ab0d0ef19682bbef6f287/08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/lesson_activation_bridge.py#L552) mentions it at lines 36/552. Pins use compare merge base `0d3d4a42113dba4ed18a85019e4c5de4fa5d97ab` and head `4903ae9e915515e3476ab0d0ef19682bbef6f287`. Bridge bytes fetched independently and verified against returned Git blob IDs. These coordinated cross-file source edits are not a verified interfile binding/execution or lesson applicability claim. The previous benchmark's intended LL-98 positive remained missed. Fix the selection evidence contract; don't reward presence of a matching identifier.
- [#4144 Markdown advisory test](https://github.com/Blummer92/agent-os/blob/be9c71ec2d51051fb02e01bdc5efec1c45e4b2cd/tests/test_markdown_line_limit_advisory.py#L31) is a narrow comparison file, not single-purpose whole PR. Its prior no-target negative remains distinct; no shared reason witness. Findings scoped to the chosen file only.
- Previous [#4097](https://github.com/Blummer92/agent-os/pull/4097) ordering, [#4167](https://github.com/Blummer92/agent-os/pull/4167) interpretation and [#4102](https://github.com/Blummer92/agent-os/pull/4102) workflow files remain frozen beforehand. The precedent's 6/7 reference mechanism-instance positives and five omissions cannot be upgraded to native ast-grep accuracy. Pattern proposals alone are not CKR results.

## Cost of custom ownership

Same earlier trial, same task, mechanical count of non-blank and non-comment lines within function ranges: native adapter `native` 41; CPython/YAML `reference` 57; declarative `RULES` 19 lines / 11 entries as written; shared `verify` 6, `projection` 28, `fixtures` 19, `real` 24. Not a boilerplate-free simultaneous branch comparison: native adapter still uses standard-library syntax validation and we have not validated its shape/features at runtime. Counting rule definitions as maintained artifacts, the narrow sample does **not** establish a material total line-count reduction. However rule matching and symbol outline are general capabilities the Python adapter otherwise owns. Favor a fixed trusted rule bundle + one thin evidence normalizer over inventing another parser/query DSL. Important residual test burden: alternate equivalent syntax, partial parse, injected/anonymous code, moved scopes, duplicate names, temporal matching paths, stale controls, grammar upgrades, no dependency installs during scanning, and normalized contrast behavior across backends.

CKR still must independently own exact repository/base/merge-base/head binding, project-config trust, supported-key/state semantics, object/transition identity, the digest/range/coverage contract, optional path analysis from actual run evidence, applicability condition/exclusion policy, and authority. Ast-grep rules should describe **scoped facts with before and after witnesses**, not conclusions derived from a mere failed match. Semgrep CE can be separately justified on tested local flows with same contracts if a hosted package later qualifies. Do not implement generic inter-file dataflow to preserve an artificial code-count win.

## Reproduce native evidence on a qualified runner

Acquire a matching wheel only from the approved source and match official SHA-256 using `wheel-pins.tsv`. Pin official release binaries separately before benchmarking CLI outline. Use a disposable venv and local approved wheelhouse; do not use insecure validation flags. Linux x86-64 CPython 3.12 example, from the extracted workspace root (companion reports stay separate):

```sh
python3.12 -m venv qa-astgrep-venv
qa-astgrep-venv/bin/python -m pip install --no-index --find-links /approved/wheelhouse --require-hashes --only-binary=:all: --no-deps -r ckr-analyzer-review/astgrep/requirements-linux-cp312-x86_64.txt
qa-astgrep-venv/bin/python ckr-analyzer-review/astgrep/adversary.py --backend ast-grep --git-repo /path/to/authorized/AgentOS > astgrep-native.json
```

Check zero-exit native output contains `observed_prs`; blocked output provides `native_engine_invocations: 0` and exit 2, not simply installation exit zero. Run native detectors separately against the existing shared fixtures, first exact PR set and later independently frozen holdouts; compare loss in emitted findings vs promotion to lessons. No provider or imports of target code. SDK/native process measured RAM+wall only for qualified native runs, same runner/corpus against Python. CI should use one isolated observe-only manual or scheduled CPU job with a path/source-byte/time budget, not create an always-on host or an unqualified main blocker. Source and configuration never from PR execution. Skips are missing evidence.

**Track disposition:** prefer native ast-grep for the first controlled trial; no validated primary, no automatic fallback assertions, no production/lesson changes and no claim of selected lesson guidance delivery.

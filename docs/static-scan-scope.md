# Committed Python scope for expanded advisory scans

Pyan3 and Vulture use `scripts.agent_os_static_scan_scope.tracked_python` for
their opt-in production and production-with-tests profiles. This is input
qualification, not an analysis result or a required status. The original small
pilot has separate scope and is not changed by this helper.

## Input and manifest

The helper first resolves the checkout root to its absolute canonical directory.
It checks Git HEAD and Git's top-level directory before obtaining the shared
committed inventory and after reading the selected bodies. Its Git identity
queries use an absolute directory, no pager, a stable locale, and no inherited
Git overrides. Invalid inventory metadata, duplicate or case-folded path
collisions, non-canonical relative paths, missing selected source, symlinked selected paths, unsupported
encoding, oversized reads, and blob mismatches refuse scope qualification.

Only exact lower-case `.py` files are qualified for these expanded analyzer
profiles. `.pyi` type stubs, `.pyw` entry points, and case variants such as
`.PY` are explicitly not analyzed here; the shared inventory may classify them
as Python for other tools. Cython `.pyx` and `.pxd` are also not analyzed and
are counted separately. Fixture body locations named `fixtures`, `fixture`
or `testdata` are not code-analysis inputs. An empty or oversized selected
profile is a refusal.

Expanded profiles use the shared inventory's source/test policy, including
case-sensitive path and filenames. A bare `test.py` or `tests.py` in a source
folder does not match a test filename pattern by itself. The separate Pyan3
pilot heuristic is case-insensitive and recognizes bare `test.py` and
`tests.py`. It treats `testing/` and `e2e/` differently from expanded profiles;
expanded profiles use the committed inventory, not this heuristic.

The result remains `(sorted_relative_names, sha256)`. Callers that need
exclusion counts can pass a fresh `skipped_counts={}` mapping; a successful
call replaces the mapping with nonzero counts, one reason per unselected file.
The optional `selected_sources={}` output exposes the same verified inventory
rows keyed by normalized path. Pyan3 uses those rows for its source blobs and
test caller labels, not a redundant tree read. It still re-checks the selected
manifest after analysis; neither optional output changes the digest.
The manifest digest covers the requested profile, committed Git mode, committed
blob, and normalized name for every included row, with NUL field delimiters and a
line feed after each row, ordered by the path. Prior digests should not be reused
under that changed framing. The digest does not change the advisory meaning of
a report, nor qualify concurrent working-tree modifications after this function
returns.

# Agent OS linked architecture explorer (read-only)

This tool is a **generated, source-linked architecture model** and a **live public GitHub Actions observer**, not a manually drawn map or a real Coder execution tracer. It discovers current symbols and static relationships from the existing pinned `scripts.pyan3_advisory` scanner and independently reads committed workflow declarations. A source-defined edge is **never** labeled a provider invocation or runtime trace.

## Single-command local usage

From a full, trusted Agent OS checkout with Python 3.11 and the already-approved pinned `pyan3==2.9.0` installed:

```bash
python -m scripts.agent_os_architecture_live --root . --output tmp/linked-architecture \
  --watch-run 49608637366 --watch-run 49609853163
```

The command reuses `scripts.pyan3_advisory.scan`, requires an **untruncated successful raw graph** for the exact `git rev-parse HEAD`, and reads Python and Actions YAML **from the same immutable Git commit** with `git show`. The tool refuses a missing scanner, stale graph, incomplete or oversized payload. The viewer embeds escaped JSON for offline browsing and doesn't depend on an unauthenticated external CDN.

To reuse an existing exact-head Pyan3 artifact without rescanning:

```bash
python -m scripts.agent_os_architecture_live --root . \
  --pyan-graph tmp/pyan3-advisory/raw/pyan3-graph.json \
  --output tmp/linked-architecture
```

Files under `tmp/linked-architecture/`:

- `graph.json`: full bounded evidence graph, labels, source permalinks, typed relationships, explicit scope and limitations.
- `architecture.c4`: **LikeC4-compatible DSL projection** containing a bounded overview of source elements and relationships. Full graph data remain in JSON. Validate with a locally installed official CLI: `likec4 validate tmp/linked-architecture`; then use `likec4 start tmp/linked-architecture` or `likec4 build -o <output> tmp/linked-architecture`. The repository's CI job intentionally does **not** install an unpinned Node package or pretend to validate a LikeC4 CLI it has not run.
- `index.html`: standalone, self-contained explorer. Open directly in a browser. Search class/function/method/parameter/field/job/condition, inspect real links, follow static edges, and examine workflow prerequisites. Its live panel calls only GitHub public REST endpoints. An API failure is marked unavailable, never pass.

## Read-only GitHub Actions producer

`.github/workflows/agent-os-architecture-live.yml` produces the same read-only artifact on approved `main` changes, daily, or through an explicit `workflow_dispatch`. It uses `contents: read`, uploads an ephemeral artifact, and does **not** deploy a site, enable host variables, write Notion, read private guidance, call a model, start Coder, grant an approval, or merge a PR.

Until the workflow is merged and runs, that scheduled artifact does **not** exist. A Draft PR's checks are not equivalent to production deployment.

## Provenance and observed status

- **Pyan3 static-use edges**: approximate source call/use matches, never executions. The existing scanner's unresolved edges, dynamic plugin entrypoints and external callers are not represented as verified calls.
- **AST parameters/fields**: names only, extracted from method definitions/`self` assignments in committed bytes. Default values and secrets are never exported. The graph is scoped to CKR6-related Python symbols plus one-hop static dependencies, not repository-wide completeness.
- **Workflow jobs and `needs`/`if`**: source declarations. `vars.AGENT_OS_CKR6_PROTECTED_HOST_ENABLED` appears because it is referenced; the explorer **cannot know its live value** without a trusted deployment source.
- **Workflow-to-module entrypoints**: inferred only from actual `python -m` command text linked to a normalized Pyan3 symbol. Such an edge is a declaration, not an observed command execution.
- **GitHub live evidence**: the browser queries `GET /repos/Blummer92/agent-os/actions/runs/{id}` and `/jobs`; checks `GET /branches/main` to indicate source freshness. The viewer can discover recent CKR6 workflow runs. It shows skipped, failed, pending and successful jobs separately, never derives provider delivery from a green run. GitHub REST CORS/rate limits may require hosting the HTML on a same-origin/proxied authenticated service; failures are explicit.
- **Trusted Coder/ModelGateway**: the existing `TrustedCoderHost`, `ModelGateway`, source verification and provider delivery methods are visible as code, but no live receipt is connected in this read-only version. A real host must expose allow-listed, authenticated, privacy-preserving correlated delivery evidence before this status can change.

## Test and security constraints

```bash
python -m unittest discover -s tests -p test_agent_os_architecture_live.py -v
```

Tests cover current-head links, actual AST symbol types, workflow dependencies and guarded variables, missing/stale/truncated input refusal, path traversal, duplicate IDs, no runtime inference, committed rather than dirty checkout bytes, and HTML embedding safety. The generator enforces bounded node/edge, file and run-list caps. It does not accept raw arbitrary trace events as proof of Coder execution. No runtime settings or governance controls are modified.

## Next integration (not implemented)

For genuine runtime-call overlays, add an **authenticated, host-owned evidence exporter** that emits only: trusted task ID, request-comment ID, exact PR head, producer run/attempt, selected revision+digest, provider request ID/body digest and independently corroborated QA evidence. Bind events using the existing CKR6 `ModelGateway` and `Ckr6Observer`; do not make GitHub comments or caller-supplied JSON authoritative runtime evidence. The source graph can then display verified runtime edges *separately* from static edges.
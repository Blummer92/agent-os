# Agent OS Bounded GitHub-Controlled Notion Read Request (#2283)

This package implements the GitHub-side admission, request vocabulary, and
sanitized public result projection for the #2283 read path.

## Architecture

```text
ChatGPT
-> GitHub MCP
-> `/agent-os notion-read <request-id>` issue comment
-> existing governed issue_comment ingress admission
-> GitHub Actions standard hosted runner
-> existing #936 read-only Notion adapter
-> sanitized bounded result on the public GitHub evidence surface
-> ChatGPT reads the result through GitHub MCP
```

GitHub stays the Agent OS governance/control surface. Notion stays the working
curriculum and Visual Asset Library source. The public result is a
request-scoped projection, never a curriculum or asset source of truth.

## Boundary

This package adds no Notion client, curriculum context engine, current-state
model, asset registry, cache, queue, scheduler, retry loop, proxy, or source of
truth. It composes existing capabilities only:

| Capability | Owner |
| --- | --- |
| read-only Notion adapter and `NOTION_TOKEN` contract | #936 |
| request-sensitive curriculum read planning | #980 |
| relation-first Visual Asset Library retrieval | #971 |
| provider-neutral evidence assembly | #975 |
| currentness, conflict, and authority resolution | #973 |
| execution-surface routing and read-only action bound | #2282 |
| low-trust issue-comment transport admission | governed ingress |

Routine reads never require GCE. An accepted notion-read envelope is explicitly
refused by the GCE control path so it cannot acquire that dependency by
falling through.

## Request vocabulary

The executable comment carries only a finite repository-owned slug. It never
carries a Notion id, URL, property name, filter, API path, HTTP method, shell
fragment, or free-form teacher text.

```text
/agent-os notion-read photography-foundations-visual-assets
```

`notion_read_catalog.json` is the only place a slug becomes a source identity.
It declares the finite request classes (`canonical-unit`, `current-curriculum`,
`visual-assets`, `teacher-modeling`, `packet-materials`), the canonical unit
identity bindings, and the source allowlist.

## What the catalog may and may not own

The catalog is **binding and policy configuration only**. It carries request
ids, provider identity bindings, the finite request-class vocabulary, the
publication content class, and the operator-controlled verification state.

It must never carry curriculum semantic truth. In particular it may not declare
a canonical unit's status: #973 decides disposition from that status, and
`_disposition` returns `needs-decision` for any non-active unit. A
repository-declared status would make that protection unreachable and would
drift from Notion the moment a unit is archived, split, or merged. Loading
therefore rejects a catalog that declares `unit_status` or `status`.

Unit status is instead resolved from the live canonical-unit page through the
canonical `SchedulerNotionEvidenceAdapter` / `NotionContractAdapter` pair, so
archived and human-review detection stay owned upstream. This path only maps
those canonical booleans onto the existing #973 status vocabulary.

## Activation state

The shared Canonical Digital Media Unit Registry and Visual Asset Library
bindings are verified-current, and the existing Photography Foundations
requests remain dispatchable. Additional units may be staged in the finite
catalog with `provider_page_id=null` and `verification_state=unverified`;
those request ids are known but fail closed with `canonical-unit-unverified`.

#2816 stages additional units this way and reuses the existing bounded workflow
for finite binding-verification requests derived only from repository-owned
canonical-unit records. Each staged unit carries its exact verification title in
the catalog and must have exactly one finite `canonical-unit` request. The
verifier derives `verify-<canonical-unit-key>-binding` from those records rather
than maintaining one verifier implementation per unit.

Before querying, the verifier reads the already-bound canonical-registry
data-source schema and requires exactly one title-typed property; the exact
repository-owned unit title filter is then built against that verified property
name. The caller cannot supply a title, filter, page id, data-source id, property
name, or arbitrary query surface. Unknown units, already-verified units,
missing/ambiguous canonical requests, zero/multiple title matches, archived
records, and trashed records all fail closed.

Candy Branding and Motion Typography are staged as unverified #2816 units.
Their finite `current-curriculum` request records are also staged, but ordinary
dispatch remains blocked until exact live unit binding succeeds and every
logical source required by the existing #980 current-curriculum plan is
verified/allowlisted. Staging a request therefore never bypasses source coverage
or makes a unit executable.

A verification result is evidence only. It does not mutate the catalog or make
the unit dispatchable. A later separately authorized repository change must
deliberately bind the freshly verified page id before that unit's ordinary
curriculum/asset requests can execute.

Historical/exported page ids remain planning evidence only and are never copied
into the executable catalog as verified-current identity.

## Reviewed Lessons Learned current-revision inspection (#3418)

The existing binding-verification ingress permits only the explicit
`verify-ll-87-current-revision` and `verify-ll-93-current-revision` read requests.
Adding a reviewed writer-catalog entry does **not** expand this allowlist;
a new read capability requires separately authorized code and test changes.
Owner-authored, first-attempt requests may originate on an ordinary non-PR
repository issue. Unapproved IDs are rejected before credential access.

The canonical Lessons Learned anchor verifies the current destination; a
unique bounded Lesson ID query finds the target, then an exact page read and
schema read verify identity, parent, archive state, protected fields and the
minimal inspected Source Link and Surface Before Work? types, plus a
writer-compatible current revision. Unrelated optional writer fields do not
become inspection prerequisites. Surface Before Work? is observed, never an
inspection eligibility gate. The result contains bounded identity, revision,
state and verification fields only; no narrative, raw properties, or write
operation. Source Link presence and writer-approved GitHub URL format are
reported separately; format is not proof of live provenance or CKR6 eligibility.
The canonical source schema is fetched once per inspection. No Notion write
or activation authority is created.

## Fixed destination verification

Issue #2871 adds one finite governance read for #249:

```text
/agent-os notion-read rc6-operator-planning-destination
```

The catalog binds that slug to the already-approved RC6 operator-planning page.
The caller cannot supply or override a page id, URL, property, filter, or method.
The projection publishes only identity/title-match, reachability, archived/trash
state, last-edited evidence, and whether Notion reports a public URL. It never
publishes the page URL, public URL value, page body, unrestricted properties, or
credentials.

The sharing evidence is deliberately labeled `public-url-only`. A successful
read can prove integration reachability and whether Notion reports a public URL;
it cannot enumerate every private user/workspace permission. #249 must preserve
that limitation rather than treating this projection as a complete permissions
audit.

## Public API

```python
from scripts.agent_os_notion_read_request import (
    admit_notion_read_request,
    load_catalog,
    run_notion_read_request,
)

evidence = run_notion_read_request(
    transport_payload,                       # governed ingress transport.json
    expected_repository="Blummer92/agent-os",
    expected_actor="Blummer92",
    generated_at="2026-09-11T18:00:00Z",     # caller-supplied; no system clock
)
```

CLI form, matching the existing ingress evidence convention:

```bash
PYTHONPATH=src:. python -m scripts.agent_os_notion_read_request.runner \
  --transport "$RUNNER_TEMP/agent-os-ingress/transport.json" \
  --repository "$GITHUB_REPOSITORY" \
  --allowed-actor Blummer92 \
  --generated-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
  --output "$RUNNER_TEMP/agent-os-notion-read/result.json"
```

## Sensitive-data boundary

The boundary is structural, not a natural-language phrase list:

1. Projection inputs are the repository-owned catalog and the #973 validated
   state record only. A raw Notion response is never an input.
2. Every projected object is rebuilt from a fixed key allowlist, so an unknown
   upstream field is dropped rather than published.
3. Evidence references keep `system`/`stable_id` but drop `exact_location` and
   `verification_evidence`, which can disclose private page locations.
4. A source whose declared `content_class` is not public-projectable cannot be
   registered in the catalog at all.
5. A final guard refuses any credential-class key carrying anything but a
   boolean state flag.

## Validation

```bash
PYTHONPATH=src:. python -m pytest tests/agent_os_notion_read_request -q
cd 08_Tooling/workflow-scheduler && PYTHONPATH=src python -m pytest \
  tests/test_2283_notion_read_ingress.py -q
bash 07_Agent_Tests/validate-repo-structure.sh
./scripts/validate-all.sh
```

## Rollback

Remove this package, its focused tests, its validation-profile rule, and the
`notion-read` branches in the governed ingress and the GCE adapter. No external
cleanup is required: no credential, workflow, Notion permission, or live read
is created by this package.

## Teacher OS read seam (#2801)

`teacher_os.py` lets an already-admitted caller list approved units (live `canonical-unit` source, Canonical Status = Active and Human Review Required a checkbox explicitly set to `false` — a missing, malformed, or wrongly typed review property is never approval) and read one unit's lessons without a per-unit catalog entry. It reuses the #2282 action bound and `execution.query_unit_lesson_records` (relation filter, completeness proof, per-record unit identity) and the 7-field lesson projection. A unit id from a caller is only used if the live verified source lists it. Failures return a closed `reason_code` (`admission-required`, `not-configured`, `source-unverified`, `unit-not-approved`, `invalid-request`, `read-failed`) and never any provider text. Read-only.

Admission is mandatory and scope-bound, not local-process folklore: `read_units`/`read_unit_lessons` require a `NotionReadAdmission` with `secret_dispatch_authorized is True`, no single-unit binding, and required sources covering both `canonical-unit` and `daily-generation-packet`, and refuse before any executor factory is called. A flag alone is not enough — an admission minted for another class (destination verification, single-unit lesson content, unit-scoped curriculum) never authorizes unbounded discovery. This module never constructs a credential-bearing adapter and has no CLI entry point; the former unauthenticated Vite bridge that invoked `python -m` was removed. **Missing operation (owner decision required):** there is currently no catalog request class, catalog request record, or transport/actor envelope that admits arbitrary-unit Teacher OS discovery, so no live Teacher OS read can dispatch today through this seam. Do not manufacture one; the live path stays closed until the owner admits such a class or separately decides that a local-operator boundary counts as admission.

Consumer: `08_Tooling/teacher-os-web/server/teacher_os_api.py` is the authenticated loopback HTTP boundary the Teacher OS React app uses. It lives outside this package (which stays transport-free), calls `read_units`/`read_unit_lessons` in-process, and obtains its admission only from `canonical_teacher_os_admission()`, which returns nothing today, so it answers `admission-required`. Its local session secret is authentication, not admission.

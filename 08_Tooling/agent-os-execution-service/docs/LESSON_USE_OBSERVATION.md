# Observed lesson use (offline)

This module correlates two independently authenticated records. It registers
no reader and changes neither CKR6 selection and guidance delivery nor
the existing owner-reported `applied` receipts (#3973, #4122).
Observed use is not a claim that the lesson caused an outcome or saved compute.

## Trusted host boundary

Configure distinct trusted delivery and independent action issuers outside the
evidence being checked. The trusted readers must authenticate the source and
immutable artifact, verify identity and completeness, and return no evidence
if they cannot establish them. The verifier does not accept caller assertions
of trust, raw logs, or comment bodies.

Both readers must bind repository, PR, exact head, run and attempt, invocation,
the CKR6 result comment, lesson ID and source revision, guidance digest, and
approved action fingerprint. Fix the action predicate before the run. The
independent reader must observe and verify an actual run action that satisfied
the predicate and explicitly consumed that same guidance delivery. A passing
check, similar code, or the model saying it used the lesson is not sufficient.
The action reader verifies two custody-bound snapshots of the predeclared
predicate and the delivery reader verifies the real provider receipt. Their
authenticated per-invocation ordering must be before snapshot < delivery <
after snapshot; timestamps from separate systems do not prove this order.
All artifacts must be distinct. Only a verified change from absent to present
qualifies. An action already present before delivery stays delivery-only.
Selection or a composer output is not a delivery receipt. Both readers may return no result; signal any inability
to authenticate instead of substituting a different result.

## Projection and qualification

The projection returns one status: `unavailable`, `invalid-evidence`,
`delivery-only`, or `observed-use`. It returns only the applicable artifact
digests, not raw evidence. An incomplete or conflicting snapshot must not be
presented as an affirmative use or as evidence that no use occurred. Do not
change admission, merge authority, provider dispatch, workflow settings, or
Notion counters using this output.

This module has no default live observer, transport, CLI, or MCP endpoint. A
future separately authorized integration must prove both readers are bound to
their actual trusted sources and scopes; synthetic fixtures do not qualify
production use. Run the focused suite in the canonical repository runtime:

```bash
python -m pytest 08_Tooling/agent-os-execution-service/tests/test_lesson_use_observation.py
```

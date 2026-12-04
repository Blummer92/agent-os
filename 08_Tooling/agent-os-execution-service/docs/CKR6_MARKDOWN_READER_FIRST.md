# CKR6 Markdown postback: reader-first checkpoint

No live producer, workflow, permission or PR was changed. This proof was run against the current-main CKR6 bridge and result-consumption tests (main eae532b948caebee392dc4bd5ce1621ac1af9e94, bridge blob a81e041f335f977a1e5bc18bd7d20a36e8047981). #4100 at bc5d6db2ed3c5db6b17bf99135d8f8e9685cb496 already renders the posted evidence offline.

The trial presentation frame keeps the unmodified, canonical receipt in a non-rendered machine record and puts the Markdown card below it. The proof only removes that framing and hands the same bytes back to the existing parser and consumer. This is presentation, not confidentiality: the original sanitized machine record would still be visible via raw GitHub comment access. Old readers reject the candidate frame by design. Do not use this proof as the shipping decoder.

## Rollout

1. Keep all writers on v1. Land compatible readers in the trusted bridge (including discovery and result identity handling), gate revalidation, lesson learning metrics and the standalone failure-postback deduplicator. Preserve the latter's ability to run with only the standard library; it must still recognize the normal reply during recovery. Confirm the complete consumer inventory before enabling the writer.
2. Prove both formats resolve to the same canonical result under unchanged producer-ID, timestamps, request/thread/head and attempt binding. Prove discovery, dedup, conflicting results, metrics, execution denial and revalidation parity. Retain the existing byte cap and reject malformed frames. No extra permissions or reader routes.
3. Separately authorize the existing postback job to render #4100's bounded Markdown from the same result, and emit one comment. Keep v1 available for rollback, and do not switch any flow that cannot meet its size bound. Verify hosted results in both old and new readers on a single exact-head canary before enabling wider traffic. Retain a readable representation for fallback errors only after its independent readback is qualified.

The request command remains machine input; changing the human-visible reply does not change CKR6's invocation grammar. Never replace the visible JSON in just the writer.

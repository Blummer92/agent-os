# CKR6 architecture investigation

Source commit b10bac3a0e1748e8c590be98ddc3348eee8acab8. The source checkout was recreated with the exact Git commit object, tree, and hash-verified scanner inputs. The original snapshot at 858c64b1be73594c9f54e07150355af7bfbdd5c6 remains the historical comparison.

| Projection | Inputs | Nodes | Relationships | Export status |
| --- | ---: | ---: | ---: | --- |
| Canonical Pyan3 | 325 Python files | 5,318 | 12,197 | Raw node and edge exports complete within scope |
| Canonical linked graph | Same Python inputs plus declared workflow/source projections | 9,058 | 13,357 | 89 Scheduler source-file query shards |
| Focused admission Pyan3 | 356 Python files including the memory-context package | 5,798 | 13,249 | Raw node and edge exports complete within scope |
| Focused linked graph | Same expanded inputs plus declared workflow/source projections | 9,725 | 14,442 | Four editable, bounded investigation views |

The advisory summary samples unresolved references. The raw candidate export contains all 436 candidates emitted by the expanded scope, with its truncation flag false. That count uses a different scan scope from the 168 historical candidates.

## Disconnected candidate review

All 168 historical IDs were reconciled against the expanded graph. All 168 still appear. Two now have incoming static or declared relationships. Ten candidates were independently traced to source callers and classified **B** because those links are missing in the graph. The other 158 remain **F**, including the two static relationships pending production-path confirmation. There were zero verified redundancies removed and zero deletions. The CSV preserves the original URL, exact current definition, inspected call site where available and missing evidence for each candidate. [Candidate reconciliation](architecture/DISCONNECTED_RECONCILIATION.csv)

The verified source-level relationships cover dispatcher-to-transport, exact-attempt producer verification, independent issue-comment readback, worker claim cleanup, Scheduler-host startup and the QA callback. Exported diagrams use the canonical graph relationships only. Reviewed dynamic callers stay in the CSV. The ten unresolved path hops remain explicitly recorded. [Diagram source mapping](architecture/SOURCE_LINKS.csv) · [Unresolved path hops](architecture/UNKNOWN_HOPS.csv)

## Findings by path

| Path | Verified finding | Remaining proof |
| --- | --- | --- |
| A · Admission | **RC-003 repaired.** The protected producer carries approved criterion boundaries through the existing bridge and single canonical retrieval. A relevant criterion can rescue an assessment diluted by unrelated approved criteria. The audited RC-006 exclusion restatement remains covered by existing tests. | Verify held-out owner tasks with mixed criteria on the installed host. Other natural-language exclusion forms remain open. |
| B · Protected execution | The dispatcher and host are connected through the durable Scheduler claim. The integrated prior fix reports a failed or uncertain producer attempt as blocked. In a failure before durable producer evidence exists, the queue lacks proof that the earlier attempt never executed. | RC-023/024 recovery requires verified terminal attempt identity and a bounded retry policy. The tests cover the existing fence and blocked outcome. |
| C · Guidance delivery | The installed production factory binds the selected-lesson reader. Private delivery rereads the public request. GatewayClient has source consumers inside the worker/bootstrap paths. | PR #4478 retains its own signed-receipt changes. Ubuntu readback, provider acknowledgement, worker consumption and evidenced application each remain separately unverified here. |
| D · Results and governance | **RC-016 repaired.** The completed producer’s exact-attempt job and attestation remain verifiable when only the canonical postback revalidation job failed. The architecture receipt collector uses that same verifier. The assignment completion callback and CI-completion bridge are source-connected. | RC-019’s private handoff ordering overlaps #4478. RC-050 still needs protected end-to-end CI-failure repair proof. Scoped publication’s owner-comment entrypoint has no confirmed installed production caller in this review. Owner-only rollout and ruleset work are still pending. |

## Reproduction

1. Check out b10bac3a0e1748e8c590be98ddc3348eee8acab8. Install the repository-pinned Pyan3 2.9.0.
2. Run `python -m scripts.pyan3_advisory --root . --output /absolute/path/pyan` for the canonical scope. For the admission projection, call `scan(root, output, scope=(*SCOPE, "08_Tooling/agent-memory-context-manager/src"))` from the same runner.
3. Run `python -m scripts.agent_os_architecture_live --root . --pyan-graph /absolute/path/pyan/raw/pyan3-graph.json --output /absolute/path/linked`. Point at the expanded Pyan output for the delivered Draw.io views.
4. Run `python project_ckr6_investigation.py <linked> <expanded-raw-candidates-json> <historical-candidates-csv> REVIEWED_CALLERS.json <exact-checkout> <output>`. Keep the Draw.io projection and reconciled CSVs beside the generated LikeC4 source.
5. Run the official LikeC4 1.61.1 validator on the generated C4 directory. The hosted compiler validated the canonical projection and GitHub readback verified the published snapshot. The canonical C4 copy here is hash-matched to that snapshot. The expanded admission projection is a separate local artifact. [Compiler and readback](https://github.com/Blummer92/agent-os/actions/runs/51826558823)

These artifacts describe source-defined relationships. Runtime receipts are separate evidence. No live provider delivery or protected host execution was performed during this review.

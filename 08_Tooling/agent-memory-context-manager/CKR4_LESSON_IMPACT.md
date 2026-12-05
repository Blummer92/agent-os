# CKR4 matched lesson impact

This offline comparator is scoped to a single, already collected pair under #1146. It does not run a model, contact a service, alter lesson selection or admissibility, collect telemetry, or claim a causal or generalized improvement. #520 still owns CI/build compute measurement.

The independent collector must freeze the task/input, starting commit, setup (model revision, effort, allowed tools and budgets), rubric and exact lesson revision/guidance digest. Use fresh isolated runs; vary only exposure to the designated lesson, counterbalance order across repeats, and conceal the arm from the independent grader. A control showing no lesson must be positively observed, not inferred from a missing receipt. Never suppress required guidance in production. Selection, owner-reported use, delivery and independently observed use remain different facts.

The comparator checks projected identity consistency and requires distinct run/isolation IDs, independently established exposure/no exposure, graded correctness, and a passing safety result on both arms. It cannot authenticate observations, verify the isolation runtime, confirm actual application, or rule out contamination. Preserve raw evidence privately under its owning access policy and admit only authenticated metadata to the comparator. Caller-supplied booleans are not attestation.

The frozen plan chooses the same counter basis for both arms:
- `disjoint-agent-and-retrieval`: add the two separately measured components; an absent component makes total tokens unknown.
- `end-to-end-total`: use an independently measured total with no component counters attached.

Mixing a total and a component, even a zero component, is refused. Elapsed time covers end to end, including retrieval; retries use the same definition for both arms, and include attempts that did not reach a successful outcome. Zero means observed zero. As #1146 shows, loading fewer candidates can mean extra retrieval calls and does not fill missing token or agent-step observations. Lower token use without quality regression is a descriptive result for one pair, not a claim of causal benefit, saved compute, lower bills, or increased agent capability. Report repeated independent pairs and uncertainty before drawing a broader conclusion. End-to-end measurement and a content-only comparison with matched retrieval are separate experiment setups.

Run locally with the existing package test setup:

```sh
cd 08_Tooling/agent-memory-context-manager
PYTHONPATH=src python -m unittest discover -s tests -p 'test_lesson_impact.py'
```

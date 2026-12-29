# Phase 5 semantic shadow: experimental governance and QA status

Status: **HOLD — research-only; no production activation or merge authorization**.

This file documents restrictions and outstanding decisions. It does **not**
constitute owner approval or supersede issue #4054. The #4054 scope is not
an authorization to change or activate this Phase 5 experiment.

## Scope

The semantic shadow compares only synthetic, non-sensitive diagnostic hints
using an injected trusted callback. It does not provide CKR2 lesson selection,
CKR6 admission, applicability, a deployed embedding runtime, a private-data
custody model, or an approved vector store. `enabled=True` only enables an
isolated experiment, not production use.

A Python callback can read files, make network requests, or manipulate rankings.
The module does not sandbox or attest the callback. The `SYN-` identity prefix
and input grammar are **not** proof that supplied strings are non-sensitive.
Do not pass unreviewed callbacks, private lesson text, or credentials.

## Required governance before activation

1. Obtain an explicit owner-approved governing decision authorizing Phase 5
   scope, data custody, execution environment, and permissible file changes.
2. Define a blinded, reproducible paraphrase-only recall evaluation, baseline,
   acceptance threshold, and evidence requirements. Do not infer this approval
   from issue #4054.
3. Demonstrate a measurable baseline deficit with independent evidence.
4. Approve and verify a genuinely isolated local embedding runtime and
   private-data handling controls, if private data will ever be considered.
5. Obtain independent positive and negative mutation QA on the **final** head,
   with zero surviving or unverified scoped mutants and complete CI artifacts.
6. Complete independent architecture/security review and required CKR gates.

## Evidence handling

The original independent Muse QA for head
`e168e507db688cc599e36f5763e6dd24bbdbaae2` was HOLD.
Its 120 positive kills and 56 negative kills plus one equivalent survivor
are historical, head-bound observations, not qualification of later commits.
Each changed head requires fresh evidence. GitHub Actions green checks alone
do not prove this research experiment is safe or approved.

No activation, runtime integration, or merge is authorized by this document.

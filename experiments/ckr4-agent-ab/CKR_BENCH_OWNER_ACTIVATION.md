# CKR-Bench: owner-only private inbox and Ubuntu Qwen activation

Status: **NOT ACTIVATED**. This is a safe, auditable operator procedure, not
approval to run arbitrary public-PR code with secrets. The exact PR head must
be reviewed and pinned before use. Original campaign no-new-dispatch cutoff:
**2026-12-29 17:49:17 UTC**. Do not silently reset it.

## Checked facts

- Source: `Blummer92/agent-os`; Draft PR #4529, stacked on Draft #4528.
- Existing private destination: `Blummer92/agent-os-ckr6-lessons` (verified
  GitHub **private**, unarchived, owner-administered). Root currently contains
  README only; no `ckr6/` published record was visible on inspection.
- Existing canonical producer is default-branch
  `.github/workflows/agent-os-ckr6.yml`. It **never** uses the draft code
  as its own producer implementation.
- In the last live CKR6 producer run, private inbox token and delivery were
  **skipped**. Retrieval/selection success did not imply private delivery.
- The existing default-off Actions writer uses a **short-lived GitHub App
  installation token** scoped to Contents:write in the destination, and a
  separately owner-installed **Ed25519 signing secret** for the receipt.
  The host uses separate read-only credentials and verifies a signed
  immutable source-bound receipt with the existing CLI.
- The sealed Qwen receiver is in
  `experiments/ckr4-agent-ab/ckr_bench_qwen_receiver.py`. It does not
  self-install, qualify a lesson, implement independent hidden grading or
  prove a receiving-model provider receipt.

## A. Owner repository-side activation (NOT a public PR job)

First approve the private destination's retention/deletion policy and access
list. Ensure the writer GitHub App is installed **only** on the approved
private repository and has Contents:write. The public workflow's
`actions/create-github-app-token` step must be able to mint that token.

From a trusted operator terminal with GitHub CLI authenticated for the
owner (or use GitHub Settings UI, not a chat message):

```sh
gh auth status
gh api repos/Blummer92/agent-os-ckr6-lessons \
  --jq '{name:.full_name,private:.private,archived:.archived}'
gh variable list -R Blummer92/agent-os
gh secret list -R Blummer92/agent-os
```

The last two commands list variable values or **secret names only**; neither
can prove that a configured secret is valid. Do not paste either listing,
private keys, GitHub tokens or lesson records into public PR comments.

The required **nonsecret** repository variables are:

| Variable | Value |
|---|---|
| `AGENT_OS_CKR6_PRIVATE_REPOSITORY` | `Blummer92/agent-os-ckr6-lessons` |
| `AGENT_OS_CKR6_INBOX_APP_CLIENT_ID` | The existing owner-approved GitHub App's real client ID |
| `AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED` | `enabled` **only after** writer credentials, signer and retention are validated |

The required **Actions secrets** are
`AGENT_OS_CKR6_INBOX_APP_PRIVATE_KEY` (that App's PEM, private-repository
scope) and `AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY` (64 lowercase hex
characters corresponding to the separately installed host public verifier).
The repository already has `NOTION_TOKEN` and
`AGENT_OS_LESSONS_LEARNED_DATA_SOURCE_ID` for read-only selection;
confirm they are configured without revealing their contents.

The existing variable can be set from a trusted terminal:

```sh
gh variable set AGENT_OS_CKR6_PRIVATE_REPOSITORY \
  -R Blummer92/agent-os --body 'Blummer92/agent-os-ckr6-lessons'
```

To create a fresh signing key on an **owner-controlled** trusted host, install
`cryptography` in a trusted local Python virtualenv, set `umask 077`,
and generate the private/public keys into a directory with mode 0700:

```sh
umask 077
mkdir -p "$HOME/.config/agent-os-ckr6"
chmod 700 "$HOME/.config/agent-os-ckr6"
python3 - <<'PY'
from pathlib import Path
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization
d=Path.home()/".config"/"agent-os-ckr6"
private=Ed25519PrivateKey.generate()
key=private.private_bytes(
  encoding=serialization.Encoding.Raw,
  format=serialization.PrivateFormat.Raw,
  encryption_algorithm=serialization.NoEncryption())
public=private.public_key().public_bytes(
  encoding=serialization.Encoding.Raw,
  format=serialization.PublicFormat.Raw)
(d/"receipt-signing-key.hex").write_text(key.hex(),encoding="ascii")
(d/"receipt-verification-key.hex").write_text(public.hex(),encoding="ascii")
(d/"receipt-signing-key.hex").chmod(0o600)
(d/"receipt-verification-key.hex").chmod(0o600)
print("Owner keys generated locally; values not printed.")
PY
gh secret set AGENT_OS_CKR6_PRIVATE_RECEIPT_SIGNING_KEY \
  -R Blummer92/agent-os < "$HOME/.config/agent-os-ckr6/receipt-signing-key.hex"
```

The App private key is a **different** secret. Obtain its actual PEM from
the existing owner-approved GitHub App. Store its file securely and set:

```sh
gh secret set AGENT_OS_CKR6_INBOX_APP_PRIVATE_KEY \
  -R Blummer92/agent-os < /absolute/private/path/to/approved-app-key.pem
gh variable set AGENT_OS_CKR6_INBOX_APP_CLIENT_ID \
  -R Blummer92/agent-os --body '<ACTUAL_APP_CLIENT_ID>'
```

Do **not** run with the placeholder ID. Review the App's installation
repository and permissions in GitHub's UI before setting the enable flag.

Then, and only then, the **owner** may enable just the selected-guidance
handoff (do not turn on the broader CKR2 native exchange by accident):

```sh
gh variable set AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED \
  -R Blummer92/agent-os --body enabled
```

Rollback switch (no data deletion; existing immutable records remain):

```sh
gh variable set AGENT_OS_CKR6_PRIVATE_HANDOFF_ENABLED \
  -R Blummer92/agent-os --body disabled
```

## B. New exact-head producer request after activation

The previously completed PR #4529 requests selected LL-38, but their
private-delivery steps were **skipped**. A public result is not sufficient
for the reader, and prior request contents cannot be republished as though
the private handoff succeeded.

1. Freeze/review PR #4529 at an **exact SHA** and do not modify it during
   the receiving session.
2. Create a fresh owner-authenticated
   `/agent-os ckr6 {"operation":"issue-start",...}` comment in that
   Draft PR, naming the exact PR number/head and a genuinely applicable
   coding task. Do not simply replay the old comment.
3. Verify the default-branch CKR6 producer result, signature/proof
   artifact, selected lesson provenance and its exact revision/digest.
   Independently judge lesson relevance to the **actual** coding bug.
4. Verify `Mint private CKR6 inbox App token`,
   `Deliver selected CKR6 guidance to private GitHub connector inbox`,
   and the signed-receipt publish step all **succeeded**. Verify the
   create-only private paths exist:
   `ckr6/v1/issues/<PR>/requests/<REQUEST_ID>.json` and
   `ckr6/v1/receipts/issues/<PR>/requests/<REQUEST_ID>.json`.
5. If selected lesson isn't applicable, handoff failed or receipt is absent,
   STOP. Do not create placeholder lessons, paste private text in public
   CI, or treat a public result as provider delivery.

## C. Separate protected Ubuntu host

Review and install one immutable, tested release of Agent OS (including
PR #4529's experimental receiver) on the owner-controlled Ubuntu machine;
do **not** feed credentials into an unreviewed PR checkout or the public
pull_request CI. Use a private service account with an isolated worktree,
local Ollama, no untrusted agent tools, and durable protected state.
The protected host needs Python packages in its virtualenv:

```sh
python -m pip install -e . -e src \
  -e 08_Tooling/reusable-capability-registry \
  -e 08_Tooling/agent-memory-context-manager \
  -e 08_Tooling/workflow-scheduler \
  -e 08_Tooling/agent-os-execution-service
```

Install the following into trusted **service configuration**, never shell
history, public logs or an agent prompt:

| Host variable | Purpose |
|---|---|
| `GITHUB_TOKEN` | Public GitHub provenance reads (read-only) |
| `AGENT_OS_CKR6_PRIVATE_REPOSITORY` | Approved private inbox |
| `AGENT_OS_CKR6_PRIVATE_GITHUB_READ_TOKEN` | Separate Contents:read token to private inbox |
| `AGENT_OS_CKR6_PRIVATE_RECEIPT_VERIFY_KEY` | Owner-generated Ed25519 public verifier (hex) |
| `AGENT_OS_CKR6_PRIVATE_ATTESTATION_FILE` | Mode-0600 owner-installed exact receipt file |
| `AGENT_OS_CKR6_DISPATCH_FENCE_DIR` | **Stable**, owner/service-owned 0700 directory |
| `AGENT_OS_CKR_BENCH_APPROVED_MANIFEST_SHA256` | Exact independently frozen canonical per-task spec SHA256 |
| `AGENT_OS_CKR_BENCH_QWEN_TRIAL_ENABLED` | `enabled` only after other checks |

The fenced directory must be permanent across retries and reboots (not
`/tmp`, a per-run directory, or a new directory on retry). The host's
local Ollama `qwen3.5:9b` must have the **exact expected model digest**.

From a trusted environment with its read credentials and the correct
receipt verification key, **after a fresh private receipt is published**:

```sh
python -m agent_os_execution_service.ckr6_signed_receipt_transport install \
  --thread 4529 --request-id <NEW_REQUEST_COMMENT_ID> \
  --destination /absolute/private/ckr-bench/owner-attestation.json
python -m agent_os_execution_service.ckr6_signed_receipt_transport verify-installed \
  --thread 4529 --request-id <NEW_REQUEST_COMMENT_ID> \
  --destination /absolute/private/ckr-bench/owner-attestation.json
```

Never copy a public GitHub comment or self-signed receipt into that path.
The signed installer independently verifies Ed25519 and exact private
repo/blob/request identity before installing the file.

Once the **fresh** task's private manifest/spec and pristine source are
frozen by independent review, run the adapter's read-only host gate:

```sh
python experiments/ckr4-agent-ab/ckr_bench_host_preflight.py \
  --spec /absolute/private/ckr-bench/frozen-task.json \
  --source /absolute/private/ckr-bench/pristine-mutant.py
```

It checks configured credentials, an owner-pinned manifest, real model
digest, the existing fence directory, signed record pin and canonical
verified private guidance against PR/head/request. It returns only reason
codes, never guidance text. It makes **zero** model calls and claims **no**
fence. `READY_FOR_SEPARATE_OWNER_DISPATCH` is still only a preflight
verdict, not a measured CKR improvement.

## D. Actually measure the effect (still requires independent acceptance)

The protected host must then run `run_private_three_arm_attempt` in a
separate owner-authorized isolated process, on the same frozen mutant,
identical request budget/model/seed and predeclared randomized arm order:
no lesson, unrelated placebo, authentic applicable CKR guidance.
Never run in a public `pull_request` job with private credentials.
Retain local candidate source, private prompt/model responses and text-free
model usage/identity evidence privately. Independent observer must confirm
the provider actually saw the intended lesson and absence in controls.
A **different** no-credential grader checks full hidden regressions, no
source leakage, exact hashes and compute accounting (including retrieval
overhead). Only then calculate verified uplift and compute per correct
repair. Ten tasks remain a development pilot, **not sales-grade proof**.

**Do not claim that successful preflight, lexical lesson selection or
contract tests prove Qwen became more capable.**

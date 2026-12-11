# Standalone CKR6 qualification for test-ckr (disabled in Agent OS builds)

Use only in a reviewed, disposable sandbox build. In its own worktree change
the one `ALLOWED_REPOSITORY` binding in `ckr6_github_reader.py` to
`Blummer92/test-ckr` and the receipt MAC domain in `autonomous_producer.py` to
`b"agent-os.ckr6.sandbox-local-receipt.v1\0"`. Never apply those substitutions
to the Agent OS branch or installation. The standalone CLI refuses to run
unless both sandbox bindings are present, and then only runs under the
dedicated unprivileged `ckr6-test-ckr` user.

- Build from trusted code and install into a service-read-only prefix. The
  systemd templates here are inert and must not be installed or enabled until
  their exact build and machine policy have been reviewed.
- Use independent 32-byte `approval.key` and `receipt.key` files with mode
  0600 inside the private `/var/lib/ckr6-test-ckr` state directory. Provide
  only a sandbox-restricted read token as `CKR6_SANDBOX_READ_TOKEN` in a
  root-owned 0600 environment file. Never use production credentials.
- Authenticate one genuine sandbox owner assignment. The module's
  `bootstrap` and `register` commands initialize protected state and register
  the existing authorization, not create one. `produce` and `verify-next`
  poll the same PR in separate invocations. `inspect <pr> <head>` rechecks
  the latest completed head. None of these commands publishes a status.
- A local queue sequence is not a GitHub Actions run ID. These receipts are
  in a separate domain, cannot be sent to the production gate, and grant
  neither execution nor merge authority.
- Producer and verifier share the private trust boundary of one service
  machine. A local test does not qualify the production publisher or the
  GitHub admission path. Do not activate production based on sandbox results.

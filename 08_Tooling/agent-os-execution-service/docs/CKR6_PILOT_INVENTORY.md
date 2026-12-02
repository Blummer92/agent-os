# CKR6 pilot inventory (baseline `dbd31e5c`)

Every pilot, opt-in, unwired or fixture-in-production marker in CKR6 scope at
the starting commit, and what replaced it. Found with case-insensitive
`git grep` over `src/agent_os_execution_service/ckr6_*`, `ckr_guidance_delivery.py`,
`lesson_reader_composition.py`, `CKR6_GITHUB_BRIDGE.md`,
`docs/CKR6_MODEL_GATEWAY.md` and `.github/workflows/agent-os-ckr6*.yml` for:
pilot, disabled by default, observe-only, observational-only, observation only,
production adapter, call site, install this, stage a, opt-in, one-shot,
explicitly enabled, not proof of, remains optional, mandatory native,
not yet wired, for now, TODO, FIXME, stub, placeholder, fixture only,
"is a protocol".

| # | Marker | file:line @ dbd31e5c | What it blocked | Replacement |
|---|---|---|---|---|
| 1 | "explicitly enabled one-shot pilot, NOT a default production policy" | `ckr6_model_gateway/gateway.py:66` | gateway had no production composition; guidance policy was a manual opt-in | `ckr6_production/factory.py` always configures the guidance policy, kill-switch gate and observer; policy errors are startup failures; comment replaced |
| 2 | "Finite host-side Stage A … Install this at the trusted task start" | `ckr6_task_start.py:1-5` | no caller; registration was a docstring instruction | `ckr6_production/host.py` `TrustedCoderHost.start_task` (registered caller, ordering enforced by `TaskNotStarted`); docstring replaced |
| 3 | "disabled by default … Observe-only task startup … records a CKR observation only … not proof of native host registration, provider delivery, or production activation" | `CKR6_GITHUB_BRIDGE.md:195-213` | no host seam, no durable request state, no delivery | section rewritten as the enforced production policy; host, journal, transport, gateway and CI check implemented. Default stays off by owner instruction |
| 4 | `TaskRequestJournal` Protocol only ("The host owns persistence") | `ckr6_task_start.py:36-47` | no durable journal existed | `ckr6_production/journal.py` `FileTaskRequestJournal` |
| 5 | "No production adapter or call site is registered by this module." | `ckr6_lesson_fulfillment.py:5-6` | landing check unreachable | `ckr6_fulfillment_ci.py` adapters + `agent-os-ckr6-lesson-fulfillment.yml`; docstring points at the call site |
| 6 | "does not create mandatory native ChatGPT pre-model enforcement … opt-in MCP profile remains optional" | `CKR6_GITHUB_BRIDGE.md:189-193` | "optional" answer for enforcement | Decision recorded: Coder host = enforced policy with kill-switch (`docs/CKR6_PRODUCTION.md`). The ChatGPT MCP route is a different host outside #4190 and is left unchanged |
| 7 | "Observational-only retrieval diagnostics … never influence admission" | `ckr6_github_bridge.py:432-433` | no production observability | non-influence invariant kept; comment now points at the exported artifact; production metrics/alerts/audit in `ckr6_production/observability.py` |
| 8 | "No real transport (GitHub I/O) is shipped; `GitHubTransport` is a protocol" | `docs/CKR6_MODEL_GATEWAY.md:107` | gateway only worked with `FakeGitHub` | `ckr6_production/github_transport.py` `GitHubRestTransport` over `ckr6_production/http.py` |
| 9 | "Fixture ONLY: a local fake model provider" shipped in the production package | `ckr6_model_gateway/fake_provider.py:1` | fake in production code | moved to `tests/ckr6_fake_provider_process.py` |
| 10 | Test module named `test_ckr6_guidance_gateway_pilot.py` | `tests/` | pilot naming of the guidance policy tests | renamed `test_ckr6_guidance_gateway.py` (content unchanged) |
| 11 | RPC exposes only session methods, which the guidance gateway refuses | `ckr6_model_gateway/rpc.py:20-26` | no worker route to an enforced gateway | bounded `invoke` frame (fresh admission per call) |
| 12 | Plain-HTTP provider client, unbounded body, exception text in errors | `ckr6_model_gateway/provider.py` | not a production provider client | hardened `HttpProviderBackend` (TLS, bounds, finite codes, Messages API wire) |

Fakes: `FakeGitHub`, `PagedNotion`, `RecordingProvider`, `FakeClock` remain in
`tests/ckr_v2_fixtures.py` only. `git grep -n "Fake" -- src/` returns no CKR6
production import.

Out of scope (different host, unchanged): `ckr6_github_reader.py`
"Until one is installed, the MCP wrapper returns HOST_READ_PATH_UNAVAILABLE"
(ChatGPT MCP read path).

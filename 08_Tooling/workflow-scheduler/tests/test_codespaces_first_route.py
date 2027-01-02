from __future__ import annotations

import json
import pytest

from workflow_scheduler.governance.codespaces_first_route import (
    resolve_ingress_route,
)


def _transport(reason: str, status: str = "accepted") -> dict:
    return {
        "schema_version": "1.0",
        "status": status,
        "reason": reason,
        "repository": "Blummer92/agent-os",
        "issue_number": 2931,
        "operation": "discover",
    }


def test_discovery_uses_codespaces_without_gce_fallback() -> None:
    route = resolve_ingress_route(_transport("accepted-discovery-envelope"))
    assert route["preferred"] == "codespaces"
    assert route["gce_fallback_allowed"] is False
    assert route["reason_codes"] == ["codespaces-first-ordinary-operation"]


def test_dev_validation_and_diagnostic_prefer_codespaces() -> None:
    for reason in (
        "accepted-dev-validation-envelope",
        "accepted-codespaces-diagnostic-envelope",
    ):
        route = resolve_ingress_route(_transport(reason))
        assert route["preferred"] == "codespaces"
        assert route["gce_fallback_allowed"] is False


def test_governed_resume_routes_to_codespaces_without_gce_fallback() -> None:
    route = resolve_ingress_route(_transport("accepted-envelope"))
    assert route["preferred"] == "codespaces"
    assert route["gce_fallback_allowed"] is False
    assert route["reason_codes"] == ["codespaces-first-ordinary-operation"]


def test_legacy_gce_envelopes_fail_closed_without_implicit_codespaces_execution() -> None:
    # A Codespace can run code, but these operations lack a qualified
    # consumer for their host-specific identity and lease contracts.
    cases = {
        "accepted-runtime-inspection-envelope": "vm-runtime-inspection-retired",
        "accepted-ruleset-admin-envelope": "ruleset-admin-gce-route-retired",
        "accepted-first-publication-activation-envelope": "publication-activation-gce-route-retired",
        "accepted-ppux-projection-envelope": "ppux-projection-codespaces-unqualified",
        "accepted-notion-read-envelope": "notion-read-separate-hosted-workflow",
    }
    for reason, expected_code in cases.items():
        route = resolve_ingress_route(_transport(reason))
        assert route["preferred"] == "none", reason
        assert route["gce_fallback_allowed"] is False, reason
        assert route["reason_codes"] == [expected_code], reason


def test_legacy_gce_envelope_never_acquires_a_route_by_changing_status() -> None:
    for reason in ("accepted-ppux-projection-envelope", "accepted-runtime-inspection-envelope"):
        for status in ("blocked", "ignored", "rejected"):
            route = resolve_ingress_route(_transport(reason, status))
            assert route["preferred"] == "none"
            assert route["reason_codes"] == ["route-no-accepted-envelope"]


def test_retired_first_run_validation_envelope_resolves_to_none() -> None:
    # #3101/PR #3233 retired first-run validation: no transport can perform it,
    # so the envelope must fail closed instead of routing to GCE.
    route = resolve_ingress_route(_transport("accepted-first-run-validation-envelope"))
    assert route["preferred"] == "none"
    assert route["gce_fallback_allowed"] is False
    assert route["reason_codes"] == ["route-unknown-envelope"]


def test_non_accepted_envelope_resolves_to_none() -> None:
    for status in ("blocked", "ignored"):
        route = resolve_ingress_route(_transport("accepted-discovery-envelope", status=status))
        assert route["preferred"] == "none"
        assert route["gce_fallback_allowed"] is False
        assert route["reason_codes"] == ["route-no-accepted-envelope"]


def test_unknown_envelope_resolves_to_none() -> None:
    route = resolve_ingress_route(_transport("accepted-something-new-envelope"))
    assert route["preferred"] == "none"
    assert route["gce_fallback_allowed"] is False
    assert route["reason_codes"] == ["route-unknown-envelope"]


def test_route_schema_version() -> None:
    route = resolve_ingress_route(_transport("accepted-discovery-envelope"))
    assert route["schema_version"] == "1.0"


def test_main_writes_route_output(tmp_path) -> None:
    from workflow_scheduler.governance.codespaces_first_route import main

    transport_path = tmp_path / "transport.json"
    route_path = tmp_path / "route.json"
    transport_path.write_text(json.dumps(_transport("accepted-discovery-envelope")), encoding="utf-8")
    assert main(["--transport", str(transport_path), "--route-output", str(route_path)]) == 0
    route = json.loads(route_path.read_text(encoding="utf-8"))
    assert route["preferred"] == "codespaces"


def test_all_codespaces_entrypoints_reuse_one_main_implementation(tmp_path):
    """The existing workflow module paths remain callable without four CLI parsers."""
    from workflow_scheduler.governance import (
        codespaces_diagnostic,
        dev_validation_codespaces,
        discovery_codespaces,
        governed_resume_codespaces,
    )
    from workflow_scheduler.governance.codespaces_first_route import (
        CodespacesOperation, main, write_codespaces_json,
    )

    from workflow_scheduler.governance import codespaces_first_route

    modules = (
        codespaces_diagnostic, dev_validation_codespaces,
        discovery_codespaces, governed_resume_codespaces,
    )
    operations = (codespaces_first_route.ROUTE_OPERATION,) + tuple(
        module.OPERATION for module in modules
    )
    assert all(type(operation) is CodespacesOperation for operation in operations)
    assert {operation.outputs for operation in operations} == {
        ("route-output",), ("result-output",), ("route-output", "result-output")
    }
    assert all("main" not in vars(module) for module in modules)
    assert callable(main) and main.__module__ == codespaces_first_route.__name__

    output = tmp_path / "nested" / "receipt.json"
    write_codespaces_json(output, {"status": "blocked", "reason": "fixture"})
    assert output.read_text(encoding="utf-8") == (
        '{"reason":"fixture","status":"blocked"}\n'
    )


def test_shared_entrypoint_refuses_missing_workflow_inputs(tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import CodespacesOperation, main

    called = []
    command = CodespacesOperation("fixture", ("route-output", "result-output"), called.append)
    with pytest.raises(SystemExit) as err:
        main(["--transport", str(tmp_path / "request.json")], operation=command)
    assert err.value.code == 2
    assert called == []


@pytest.mark.parametrize("module_name", (
    "codespaces_first_route",
    "dev_validation_codespaces",
    "discovery_codespaces",
    "codespaces_diagnostic",
    "governed_resume_codespaces",
))
def test_all_workflow_modules_launch_shared_main(module_name):
    """Exercise each real python -m entry without contacting a remote host."""
    import subprocess
    import sys

    completed = subprocess.run(
        [sys.executable, "-m", f"workflow_scheduler.governance.{module_name}", "--help"],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--transport" in completed.stdout
    expected = "--result-output" if module_name == "governed_resume_codespaces" else "--route-output"
    assert expected in completed.stdout

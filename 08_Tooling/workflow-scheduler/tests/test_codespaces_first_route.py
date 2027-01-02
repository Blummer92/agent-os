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


def test_main_writes_route_output(tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import main
    transport = tmp_path / "transport.json"
    route = tmp_path / "route.json"
    transport.write_text(json.dumps(_transport("accepted-discovery-envelope")), encoding="utf-8")
    assert main(["route", "--transport", str(transport), "--route-output", str(route)]) == 0
    assert json.loads(route.read_text(encoding="utf-8"))["preferred"] == "codespaces"


def test_only_one_executable():
    from workflow_scheduler.governance import (
        codespaces_first_route, codespaces_diagnostic, dev_validation_codespaces,
        discovery_codespaces, governed_resume_codespaces,
    )
    assert set(codespaces_first_route.OPERATIONS) == {
        "route", "diagnostic", "dev-validation", "discovery", "resume",
    }
    for module in (codespaces_diagnostic, dev_validation_codespaces,
                   discovery_codespaces, governed_resume_codespaces):
        assert "main" not in vars(module)
        assert "OPERATION" not in vars(module)
        assert "CodespacesOperation" not in vars(module)


def test_shared_json_encoding(tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import write_codespaces_json
    output = tmp_path / "nested" / "receipt.json"
    write_codespaces_json(output, {"status": "blocked", "reason": "fixture"})
    assert json.loads(output.read_text(encoding="utf-8")) == {"reason": "fixture", "status": "blocked"}


@pytest.mark.parametrize("operation", ("route", "diagnostic", "dev-validation", "discovery", "resume"))
def test_missing_required_output_refuses(operation, tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import main
    with pytest.raises(SystemExit) as exc:
        main([operation, "--transport", str(tmp_path / "transport.json")])
    assert exc.value.code == 2


@pytest.mark.parametrize("operation", ("route", "diagnostic", "dev-validation", "discovery", "resume"))
def test_one_real_python_module_entrypoint(operation):
    import subprocess
    import sys
    completed = subprocess.run(
        [sys.executable, "-m", "workflow_scheduler.governance.codespaces_first_route", operation, "--help"],
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--transport" in completed.stdout
    assert ("--result-output" if operation == "resume" else "--route-output") in completed.stdout


def test_unknown_operation_refused():
    from workflow_scheduler.governance.codespaces_first_route import main
    with pytest.raises(SystemExit) as exc:
        main(["unqualified-operation"])
    assert exc.value.code == 2

def test_route_selects_one_handler_and_never_falls_back():
    for reason, operation in (
        ("accepted-envelope", "resume"),
        ("accepted-discovery-envelope", "discovery"),
        ("accepted-dev-validation-envelope", "dev-validation"),
        ("accepted-codespaces-diagnostic-envelope", "diagnostic"),
    ):
        route = resolve_ingress_route(_transport(reason))
        assert route["selected_operation"] == operation
        assert route["gce_fallback_allowed"] is False
    assert resolve_ingress_route(_transport("unqualified"))["selected_operation"] is None
    assert resolve_ingress_route(_transport("accepted-envelope", "blocked"))["selected_operation"] is None


def test_malformed_transport_writes_bounded_failing_evidence(tmp_path, capsys):
    from workflow_scheduler.governance.codespaces_first_route import main
    transport = tmp_path / "broken.json"
    transport.write_text("{malformed", encoding="utf-8")
    receipt = tmp_path / "evidence" / "result.json"
    assert main(["resume", "--transport", str(transport), "--result-output", str(receipt)]) == 2
    result = json.loads(receipt.read_text(encoding="utf-8"))
    assert result["dispatch_status"] == "needs-decision"
    assert result["execution_authorized"] is False
    assert result["outcome_uncertain"] is True
    assert "malformed" not in receipt.read_text(encoding="utf-8")


def test_json_writer_preserves_original_byte_contract(tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import write_codespaces_json
    from workflow_scheduler.governance._validation_dispatch import write_json as _write_json
    first = tmp_path / "nested" / "first.json"
    second = tmp_path / "other" / "second.json"
    value = {"z": 1, "a": "é"}
    write_codespaces_json(first, value)
    _write_json(second, value)
    assert first.read_bytes() == second.read_bytes()
    assert first.read_bytes().endswith(b"\n")

def test_cli_transport_required_and_route_evidence_bytes(tmp_path, capsys):
    from workflow_scheduler.governance.codespaces_first_route import main
    output = tmp_path / "deep" / "nested" / "route.json"
    with pytest.raises(SystemExit) as missing:
        main(["route", "--route-output", str(output)])
    assert missing.value.code == 2
    with pytest.raises(SystemExit) as no_operation:
        main([])
    assert no_operation.value.code == 2
    transport = tmp_path / "transport.json"
    value = _transport("accepted-envelope")
    value["operation"] = "resume"
    transport.write_text(json.dumps(value), encoding="utf-8")
    assert main(["route", "--transport", str(transport), "--route-output", str(output)]) == 0
    route = resolve_ingress_route(value)
    assert route["operation"] == "resume"
    assert route["selected_operation"] == "resume"
    assert output.read_bytes() == (json.dumps(route, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    assert capsys.readouterr().out.strip() == json.dumps(route, sort_keys=True)


def test_cli_error_contract_has_full_keys_and_route_fallback(tmp_path, capsys):
    from workflow_scheduler.governance.codespaces_first_route import main
    bad = tmp_path / "invalid.json"
    bad.write_text("{invalid", encoding="utf-8")
    for operation, output_flag in (
        ("route", "--route-output"),
        ("resume", "--result-output"),
    ):
        capsys.readouterr()
        evidence = tmp_path / operation / "nested" / "evidence.json"
        assert main([operation, "--transport", str(bad), output_flag, str(evidence)]) == 2
        expected = {
            "schema_version": "1.0",
            "dispatch_status": "needs-decision",
            "dispatch_reason": "codespaces-cli-operation-failed",
            "outcome_uncertain": True,
            "scheduler_invoked": None,
            "execution_authorized": False,
            "github_writes_authorized": False,
        }
        assert json.loads(evidence.read_text(encoding="utf-8")) == expected
        assert capsys.readouterr().out.strip() == json.dumps(expected, sort_keys=True)


def test_json_writer_canonical_deep_parent_and_sorted_bytes(tmp_path):
    from workflow_scheduler.governance.codespaces_first_route import write_codespaces_json
    path = tmp_path / "missing" / "nested" / "deeper" / "record.json"
    write_codespaces_json(path, {"z": "é", "a": 1})
    assert path.read_bytes() == b'{"a":1,"z":"\\u00e9"}\n'


@pytest.mark.parametrize(
    ("operation", "module_name", "handler_name", "outputs"),
    [
        ("route", "codespaces_first_route", "_execute_route_cli", ("route_output",)),
        ("diagnostic", "codespaces_diagnostic", "_execute_diagnostic_cli", ("route_output", "result_output")),
        ("dev-validation", "dev_validation_codespaces", "_execute_dev_validation_cli", ("route_output", "result_output")),
        ("discovery", "discovery_codespaces", "_execute_discovery_cli", ("route_output", "result_output")),
        ("resume", "governed_resume_codespaces", "_execute_resume_cli", ("result_output",)),
    ],
)
def test_cli_exact_fixed_operation_handler_binding(
    operation, module_name, handler_name, outputs, tmp_path, monkeypatch
):
    """Verify dynamic import and getattr invoke only the fixed operation once."""
    from importlib import import_module
    from workflow_scheduler.governance.codespaces_first_route import main
    target = import_module("workflow_scheduler.governance." + module_name)
    calls = []
    transport = tmp_path / "ingress.json"
    argv = [operation, "--transport", str(transport)]
    expected = {}
    for key in outputs:
        expected[key] = tmp_path / (key + ".json")
        argv.extend(["--" + key.replace("_", "-"), str(expected[key])])

    def selected(args):
        calls.append(args)
        assert args.operation == operation
        assert args.transport == transport
        assert {key: getattr(args, key) for key in outputs} == expected

    monkeypatch.setattr(target, handler_name, selected)
    assert main(argv) == 0
    assert len(calls) == 1


@pytest.mark.parametrize("exception_type", [OSError, ValueError, TypeError, UnicodeError])
def test_cli_handler_error_emits_bounded_uncertain_evidence(
    exception_type, tmp_path, monkeypatch, capsys
):
    """An unexpected operation error must not leak details or claim no effects."""
    from workflow_scheduler.governance import codespaces_first_route as module
    target = tmp_path / "nested" / "result.json"

    def fail(_):
        raise exception_type("secret-error-details")

    monkeypatch.setattr(module, "_execute_route_cli", fail)
    assert module.main([
        "route", "--transport", str(tmp_path / "ingress.json"),
        "--route-output", str(target),
    ]) == 2
    value = json.loads(target.read_text(encoding="utf-8"))
    assert value == {
        "schema_version": "1.0",
        "dispatch_status": "needs-decision",
        "dispatch_reason": "codespaces-cli-operation-failed",
        "outcome_uncertain": True,
        "scheduler_invoked": None,
        "execution_authorized": False,
        "github_writes_authorized": False,
    }
    assert capsys.readouterr().out.strip() == json.dumps(value, sort_keys=True)
    assert "secret-error-details" not in target.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("operation", "module_name", "handler_name", "outputs", "failure_output"),
    [
        ("route", "codespaces_first_route", "_execute_route_cli",
         ("route_output",), "route_output"),
        ("diagnostic", "codespaces_diagnostic", "_execute_diagnostic_cli",
         ("route_output", "result_output"), "result_output"),
        ("dev-validation", "dev_validation_codespaces", "_execute_dev_validation_cli",
         ("route_output", "result_output"), "result_output"),
        ("discovery", "discovery_codespaces", "_execute_discovery_cli",
         ("route_output", "result_output"), "result_output"),
        ("resume", "governed_resume_codespaces", "_execute_resume_cli",
         ("result_output",), "result_output"),
    ],
)
def test_cli_handler_failure_writes_only_to_result_or_route_evidence(
    operation, module_name, handler_name, outputs, failure_output,
    tmp_path, monkeypatch, capsys,
):
    """Failure evidence lands in the result output, else the route output."""
    from importlib import import_module
    from workflow_scheduler.governance.codespaces_first_route import main
    target = import_module("workflow_scheduler.governance." + module_name)

    def fail(_):
        raise ValueError("secret-error-details")

    monkeypatch.setattr(target, handler_name, fail)
    paths = {key: tmp_path / (key + ".json") for key in outputs}
    argv = [operation, "--transport", str(tmp_path / "ingress.json")]
    for key in outputs:
        argv.extend(["--" + key.replace("_", "-"), str(paths[key])])
    assert main(argv) == 2
    value = json.loads(paths[failure_output].read_text(encoding="utf-8"))
    assert value["dispatch_status"] == "needs-decision"
    assert value["outcome_uncertain"] is True
    for key, path in paths.items():
        if key != failure_output:
            assert not path.exists()
    assert "secret-error-details" not in capsys.readouterr().out


def test_explicit_canonical_writer_arguments_are_not_locale_dependent():
    """Preserve the existing exact UTF-8 evidence writer contract."""
    from unittest.mock import Mock
    from workflow_scheduler.governance._json_evidence import write_json
    path = Mock()
    write_json(path, {"z": "é", "a": 1})
    path.parent.mkdir.assert_called_once_with(parents=True, exist_ok=True)
    path.write_text.assert_called_once_with(
        '{"a":1,"z":"\\u00e9"}\n', encoding="utf-8"
    )


def test_route_transport_uses_explicit_utf8_and_sorted_stdout(tmp_path, capsys):
    """Verify the existing source-owned transport bytes and stdout contract."""
    from argparse import Namespace
    from unittest.mock import Mock
    from workflow_scheduler.governance.codespaces_first_route import (
        _execute_route_cli, resolve_ingress_route
    )
    transport = _transport("accepted-envelope")
    source = Mock()
    source.read_text.return_value = json.dumps(transport)
    output = tmp_path / "route" / "result.json"
    _execute_route_cli(Namespace(transport=source, route_output=output))
    source.read_text.assert_called_once_with(encoding="utf-8")
    expected = resolve_ingress_route(transport)
    assert output.read_text(encoding="utf-8") == (
        json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n"
    )
    assert capsys.readouterr().out == json.dumps(expected, sort_keys=True) + "\n"


def test_cli_help_explains_non_gce_governed_route(capsys):
    from workflow_scheduler.governance.codespaces_first_route import main
    with pytest.raises(SystemExit) as stopped:
        main(["--help"])
    assert stopped.value.code == 0
    assert "Resolve governed invocation without a GCE execution route" in capsys.readouterr().out


@pytest.mark.parametrize("payload", ["[]", '"accepted"', "1", "null", "true"])
def test_non_object_transport_writes_bounded_failing_evidence(tmp_path, payload):
    from workflow_scheduler.governance.codespaces_first_route import main
    transport = tmp_path / "transport.json"
    transport.write_text(payload, encoding="utf-8")
    route = tmp_path / "route.json"
    assert main(["route", "--transport", str(transport),
                 "--route-output", str(route)]) == 2
    result = json.loads(route.read_text(encoding="utf-8"))
    assert result["dispatch_status"] == "needs-decision"
    assert result["dispatch_reason"] == "codespaces-cli-operation-failed"
    assert result["execution_authorized"] is False


def test_non_object_transport_refusal_reason_is_exact(tmp_path):
    from types import SimpleNamespace

    from workflow_scheduler.governance.codespaces_first_route import _execute_route_cli
    transport = tmp_path / "transport.json"
    transport.write_text("[]", encoding="utf-8")
    args = SimpleNamespace(transport=transport, route_output=tmp_path / "route.json")
    with pytest.raises(ValueError, match="^transport-not-object$"):
        _execute_route_cli(args)
    assert not args.route_output.exists()

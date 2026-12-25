
from workflow_scheduler.governance.cloud_identity_inspection import (
    collect_cloud_identity,
)


def test_missing_gcloud_fails_closed():
    calls = []

    def missing_binary(argv, *, timeout=60):
        calls.append(tuple(argv))
        raise FileNotFoundError("gcloud unavailable")

    result = collect_cloud_identity(missing_binary)

    assert len(calls) == 1
    assert result["status"] == "needs-decision"
    assert result["reason_codes"] == [
        "instance-service-account-read-failed"
    ]
    assert result["external_write_performed"] is False
    assert result["credential_token_operation_performed"] is False
    assert result["google_workspace_operation_performed"] is False

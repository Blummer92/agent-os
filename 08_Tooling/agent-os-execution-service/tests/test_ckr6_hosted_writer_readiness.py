"""Advisory readiness must not claim execution."""
import pytest
from agent_os_execution_service.ckr6_actions_hosted_writer import hosted_writer_readiness

@pytest.mark.parametrize("enabled,anthropic,openai,protected,reason,eligible", [
    (False, False, False, False, "hosted-writer-disabled", False),
    (True, False, False, False, "hosted-writer-provider-credential-missing", False),
    (True, True, False, False, "hosted-writer-preflight-required", True),
    (True, False, True, False, "hosted-writer-preflight-required", True),
    (True, True, False, True, "hosted-writer-protected-lane-selected", False),
])
def test_readiness(enabled, anthropic, openai, protected, reason, eligible):
    result = hosted_writer_readiness(enabled=enabled, anthropic_present=anthropic,
                                     openai_present=openai, protected_host_enabled=protected)
    assert result["status"] == reason
    assert result["eligible_for_preflight"] is eligible
    assert not any(result[key] for key in (
        "claim_reserved", "worker_executed", "publication_authorized", "merge_authorized"))

@pytest.mark.parametrize("bad", [None, "true", 1, [], {}])
def test_bad_flags_fail_closed(bad):
    with pytest.raises(ValueError, match="hosted-writer-readiness-input-invalid"):
        hosted_writer_readiness(enabled=bad, anthropic_present=False, openai_present=False)

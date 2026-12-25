"""CKR6 mandatory model-execution gate (T13). See ``docs/CKR6_MODEL_GATEWAY.md``."""
from importlib import import_module
from typing import TYPE_CHECKING, Any

from .contract import (
    AdmissionProof, AdmissionReceipt, GatewayConfig, InvocationOutcome, InvocationRequest, StopBoundary,
)

if TYPE_CHECKING:
    from .admission import Ckr6Admitter, GitHubTransport
    from .gateway import ModelGateway, ProviderBackend

__all__ = [
    "AdmissionProof", "AdmissionReceipt", "Ckr6Admitter", "GatewayConfig", "GitHubTransport",
    "InvocationOutcome", "InvocationRequest", "ModelGateway", "ProviderBackend", "StopBoundary",
]


_HOST_EXPORTS = {
    "Ckr6Admitter": ".admission",
    "GitHubTransport": ".admission",
    "ModelGateway": ".gateway",
    "ProviderBackend": ".gateway",
}


def __getattr__(name: str) -> Any:
    # A worker importing the RPC client must not load the trusted host stack.
    module = _HOST_EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(module, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | _HOST_EXPORTS.keys())

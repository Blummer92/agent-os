"""Shared fail-closed exception for external effects whose outcome is unknown."""


class ExternalExecutionOutcomeUncertain(RuntimeError):
    """External effects may have occurred; do not fail, retry, or release a claim.

    Raise only when the external operation cannot be confirmed settled.
    An authenticated independent reconciler must inspect the same attempt.
    """

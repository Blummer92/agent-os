"""Single ownership of shared issueplan/approval reason dispositions.

This module intentionally does *not* union the distinct allowed-reason sets
or change the approval-invalidated and issueplan-currentness contracts.
"""
NEEDS_DECISION = frozenset(
    {
        "source.partial",
        "source.inaccessible",
        "source.unknown-pagination",
        "scanner.unknown-governed-field",
        "projection.incomplete",
        "projection.lookup-failed",
    }
)
BLOCKED = frozenset(
    {
        "source.unsupported",
        "scanner.multiple-identical",
        "scanner.multiple-conflicting",
        "scanner.malformed-candidate",
        "identity.quarantined",
    }
)


"""Reference-set arithmetic shared by CKR5 producers and CKR7 proposals.

Callers own input validation and their individual reference budgets. This
helper neither changes evidence provenance nor grants publication authority.
"""

from __future__ import annotations


def bounded_reference_union(
    *groups: tuple[str, ...], max_items: int
) -> tuple[str, ...] | None:
    """Return sorted unique references, or None when the limit is exceeded."""
    result = tuple(sorted({item for group in groups for item in group}))
    return result if len(result) <= max_items else None

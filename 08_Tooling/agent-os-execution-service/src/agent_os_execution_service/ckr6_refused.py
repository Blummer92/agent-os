"""Common base for CKR6 bounded refusals.

A refusal is a ``ValueError`` whose ``args[0]`` is a finite reason code,
never free text: callers may log or report the code without leaking task,
lesson, prompt, or model text. Subclasses name the refusing layer
(``StartupRefused`` and friends); this base lets a caller catch every
CKR6 refusal at once without widening what any layer may raise.
"""
from __future__ import annotations


class Ckr6Refused(ValueError):
    """A CKR6 layer refused to proceed. ``args[0]`` is a reason code."""

    @property
    def reason(self) -> str:
        return str(self.args[0]) if self.args else "ckr6-refused"

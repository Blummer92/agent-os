"""Shared, bounded evidence contract for governed-resume host and SSH transport.

This is data schema only. It grants no dispatch, credential, retry, or
completion authority. Both the host serializer and the SSH consumer import
these values so a previously admitted host result cannot become invalid
solely because the two processes disagree on field bounds.
"""

HOST_EVIDENCE_SCHEMA = "agent-os-governed-resume-host-evidence/v1"
MAX_HOST_EVIDENCE_IDENTIFIER_LENGTH = 256

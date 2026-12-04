"""Offline framing proof. Does not fetch, publish, or admit a result."""
import base64
import re

from agent_os_execution_service.ckr6_github_bridge import (
    MAX_RESULT_COMMENT_BYTES,
    parse_ckr6_result_comment,
)

_HEADER = re.compile(r"<!-- agent-os-ckr6-result:v2 ([A-Za-z0-9+/]+={0,2}) -->")


def unwrap_receipt(body: str) -> str:
    """Return the exact v1 receipt; trust/authorization checks remain separate."""
    if not body.startswith("<!-- agent-os-ckr6-result:v2"):
        return body
    if len(body.encode("utf-8")) > MAX_RESULT_COMMENT_BYTES:
        raise ValueError("v2 result exceeds the existing comment bound")
    header, sep, presentation = body.partition("\n\n")
    match = _HEADER.fullmatch(header)
    if not sep or not match or not presentation.startswith("## CKR6 review summary\n"):
        raise ValueError("invalid v2 result framing")
    encoded = match[1]
    try:
        raw = base64.b64decode(encoded, validate=True)
        receipt = raw.decode("utf-8")
    except ValueError:
        raise ValueError("invalid v2 machine record") from None
    if base64.b64encode(raw).decode("ascii") != encoded:
        raise ValueError("noncanonical v2 machine record")
    parse_ckr6_result_comment(receipt)
    return receipt

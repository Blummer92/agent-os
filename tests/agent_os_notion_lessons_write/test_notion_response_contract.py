from io import BytesIO
from urllib.error import HTTPError
from workflow_scheduler.adapters import notion_readonly_adapter as read

class RecordedResponse(BytesIO):
    def __init__(self, data):
        super().__init__(data)
        self.requested = []
    def read(self, n=-1):
        self.requested.append(n)
        return super().read(n)


def test_success_response_reads_only_fixed_budget():
    raw = RecordedResponse(b'{"object":"page"}')
    assert read._decode_json_response(raw) == {"object": "page"}
    assert raw.requested == [8 * 1024 * 1024 + 1]


def test_error_response_reads_only_fixed_budget():
    raw = RecordedResponse(b'{"code":"rate_limited"}')
    error = HTTPError("https://api.notion.com/v1/pages/p", 429, "rate limited", {}, raw)
    assert "rate_limited" in read._notion_http_error_detail(error)
    assert raw.requested == [16 * 1024 + 1]


def test_exact_byte_limit_accepts_a_complete_json_object():
    from agent_os_notion_binding import read_notion_json_object

    raw = RecordedResponse(b' {"lesson":"ok"} ')
    assert read_notion_json_object(raw, max_bytes=17) == {"lesson": "ok"}
    assert raw.requested == [18]


def test_response_contract_rejects_nonobjects_malformed_and_oversized():
    import pytest
    from agent_os_notion_binding import read_notion_json_object

    for body, budget, reason in [
        (b'{} ', 2, 'body-limit-exceeded'),
        (b'[]', 2, 'non-object-json'),
        (b'no', 2, 'invalid-json'),
        (b'\xff', 2, 'invalid-json'),
        (b'{}', True, 'invalid-response-budget'),
    ]:
        with pytest.raises(ValueError, match=f"^{reason}$"):
            read_notion_json_object(BytesIO(body), max_bytes=budget)


def test_read_adapter_refuses_oversize_without_retry_or_partial_json(monkeypatch):
    import pytest

    monkeypatch.setattr(read, "_MAX_READ_RESPONSE_BYTES", 2)
    with pytest.raises(read.NotionReadOnlyAdapterError, match="byte budget") as error:
        read._decode_json_response(RecordedResponse(b"{} "))
    assert error.value.is_transient is False


def test_oversize_http_diagnostic_does_not_change_retry_after(monkeypatch):
    import pytest

    monkeypatch.setattr(read, "_MAX_ERROR_RESPONSE_BYTES", 2)
    body = RecordedResponse(b'{"message":"private fixture value"}')
    error = HTTPError("https://api.notion.com/v1/pages/p", 429, "rate limited",
                      {"Retry-After": "7"}, body)
    with pytest.raises(read.NotionReadOnlyAdapterError, match="returned HTTP 429") as outcome:
        read._raise_for_http_error(error, "Notion API")
    assert outcome.value.is_transient and outcome.value.retry_after == 7
    assert "private fixture value" not in str(outcome.value)
    assert body.requested == [3]

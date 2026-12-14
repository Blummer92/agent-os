"""A proven pre-POST failure is retryable; an attempted write is not."""
import json

import pytest

from agent_os_execution_service.ckr6_mutation_gate import DEFAULT_ALLOWED_ACTOR, DEFAULT_ALLOWED_ACTOR_ID
from agent_os_execution_service.ckr6_production.github_transport import GitHubRestTransport
from agent_os_execution_service.ckr6_production.http import HttpResponse, HttpTransportError
from agent_os_execution_service.ckr6_production.journal import FileTaskRequestJournal
from agent_os_execution_service.ckr6_task_start import observe_task_start

REPO = "Blummer92/agent-os"
ISSUE = 4026
REQUEST = dict(operation="issue-start", repository=REPO, issue_number=ISSUE, task_reference="Fix test output")


@pytest.mark.parametrize("fault", ["owner-read", "currentness-read", "post-timeout"])
def test_retry_is_limited_to_proven_prewrite_failures(tmp_path, fault):
    writes = []
    phase = fault

    class Http:
        def request(self, method, url, **_):
            if method == "GET":
                assert url.endswith("/user")
                if phase == "owner-read":
                    raise HttpTransportError("http-timeout")
                identity = dict(id=DEFAULT_ALLOWED_ACTOR_ID, login=DEFAULT_ALLOWED_ACTOR)
                return HttpResponse(200, {}, json.dumps(identity).encode())
            assert method == "POST"
            writes.append(url)
            if phase == "post-timeout":
                raise HttpTransportError("http-timeout")
            return HttpResponse(201, {}, b'{"id":17}')

    def verify_current():
        if phase == "currentness-read":
            raise ValueError("pr-write-no-longer-eligible")

    transport = GitHubRestTransport(Http(), repository=REPO, token_source=lambda: "local-test-token")
    path = str(tmp_path / "journal")

    def observe():
        journal = FileTaskRequestJournal(path, task_id="retry")
        post = transport.post_comment
        if fault == "currentness-read":
            def post(issue, body):
                return transport.post_pr_request(issue, body, verify_current=verify_current)
        return observe_task_start(
            enabled=True, verified_linked_issues=(ISSUE,), request=REQUEST,
            read_issue=lambda _: dict(number=ISSUE, state="open", comments=0, updated_at="date",
                                      url=f"https://api.github.com/repos/{REPO}/issues/{ISSUE}",
                                      html_url=f"https://github.com/{REPO}/issues/{ISSUE}"),
            post_comment=post, read_comment=lambda _: {}, read_comment_page=lambda *_: [],
            request_journal=journal, release_unposted=journal.release_unposted,
        )

    first = observe()
    phase = "clean"
    if fault == "post-timeout":
        assert first.reason == "request-post-unconfirmed" and len(writes) == 1
        assert observe().reason == "request-state-unconfirmed" and len(writes) == 1
    else:
        assert first.reason == "request-post-not-attempted" and not writes
        assert observe().request_comment_id == 17 and len(writes) == 1
        assert observe().request_comment_id == 17 and len(writes) == 1


def test_only_live_claim_owner_can_release_and_recorded_claim_stays(tmp_path):
    path = str(tmp_path / "journal")
    owner = FileTaskRequestJournal(path, task_id="task")
    observer = FileTaskRequestJournal(path, task_id="task")
    assert owner.claim(ISSUE, "body") == 0
    assert observer.claim(ISSUE, "body") is None
    assert not observer.release_unposted(ISSUE, "body")
    assert owner.release_unposted(ISSUE, "body")
    assert observer.claim(ISSUE, "body") == 0
    assert not owner.release_unposted(ISSUE, "body")
    observer.record(ISSUE, "body", 17)
    assert not observer.release_unposted(ISSUE, "body")
    assert owner.claim(ISSUE, "body") == 17

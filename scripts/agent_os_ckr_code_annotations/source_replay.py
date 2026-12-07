"""Source-level behavior witnesses. Only local doubles; no GitHub/Notion calls."""
from io import BytesIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
import urllib.request


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def writer(mode):
    from scripts.agent_os_notion_lessons_write.writer import _text
    from scripts.agent_os_notion_lessons_write.admission import WriteBlocked
    def prop(a, b):
        return {"type": "text", "plain_text": a, "text": {"content": b}}
    require(_text([prop("same", "same")]) == "same", "agreeing representations changed")
    require(_text([{"type": "text", "plain_text": "single"}]) == "single",
            "single representation changed")
    if mode == "base":
        # This must FAIL on baseline for the actual behavioral reason.
        outcome = _text([prop("plain", "nested")])
        require(outcome is None, "RED: base accepted conflicting representations")
    else:
        try:
            _text([prop("plain", "nested")])
        except WriteBlocked as err:
            require(str(err) == "inconsistent-page-text", "head refusal was not for inconsistent page text")
        else:
            raise AssertionError("head accepted conflicting representations")
        print("GREEN: head refused divergence; agreeing and single representations preserved")


def history():
    from scripts.agent_os_notion_lessons_write import qa_readiness as q
    run_id, repo, head = 1001, {"id": q.REPOSITORY_ID}, "a" * 40
    event = {"action":"completed", "repository":repo,
             "workflow_run":{"id":run_id, "run_attempt":1, "head_sha":head}}
    run = {"id":run_id, "run_attempt":1, "head_sha":head, "status":"completed",
           "workflow_id":q.VALIDATION_WORKFLOW_ID,"path":q.VALIDATION_PATH,
           "event":"pull_request","repository":repo,"head_repository":repo,
           "pull_requests":[{"number":4192}]}
    pr = {"number":4192,"state":"open","base":{"ref":"main","repo":repo},
          "head":{"repo":repo,"sha":head}}
    host = "https://api.github.com/repos/Blummer92/agent-os"
    responses = {host+"/actions/runs/1001":run, host+"/pulls/4192":pr}
    for mode in ("present", "absent", "denied"):
        calls = []
        token = "offline-test-value"
        class Opener:
            def open(self, request, timeout):
                calls.append((request.full_url, request.get_method(),
                              request.get_header("Authorization") == f"Bearer {token}"))
                if mode == "denied":
                    raise OSError("offline-denied")
                return BytesIO(json.dumps(responses[request.full_url]).encode())
        with TemporaryDirectory() as directory:
            p = Path(directory)
            (p/"event").write_text(json.dumps(event))
            env = {"GITHUB_EVENT_NAME":"workflow_run","GITHUB_WORKFLOW_REF":q.WORKFLOW_REF,
                   "GITHUB_EVENT_PATH":str(p/"event"),"GITHUB_STEP_SUMMARY":str(p/"result")}
            if mode != "absent":
                env["GITHUB_TOKEN"] = token
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(urllib.request, "build_opener", lambda _: Opener()):
                q.main()
            urls = (list(responses) if mode == "present" else
                    [next(iter(responses))] if mode == "denied" else [])
            require(calls == [(u, "GET", True) for u in urls], f"historical {mode}: unexpected read calls")
            expected = ("independent-lesson-finding-unavailable" if mode == "present"
                        else "github-evidence-unavailable")
            require(expected in (p / "result").read_text(), f"historical {mode}: expected result missing")
            print(f"historical {mode}: {len(calls)} authenticated double calls; {expected}")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "history":
        history()
    else:
        writer(mode)

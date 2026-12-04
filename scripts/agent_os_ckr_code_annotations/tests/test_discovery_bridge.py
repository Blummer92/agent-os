from dataclasses import replace
import json
import unittest

from scripts.agent_os_ckr_code_annotations.discovery_bridge import proposal_keys, restrict_bindings, STATUS
from scripts.agent_os_ckr_code_annotations.observations import Subject
from scripts.agent_os_ckr_code_annotations.replay import REF, REV

S = Subject("Blummer92/agent-os", 1289370915, 4210, "a" * 40, "b" * 40)

def report(*, coverage="complete-within-snapshot", source_ref=REF, omitted=0, extra=None):
    proposal = {"lesson_id":"LL-900001", "revision":REV, "source_ref":source_ref,
                "selection_status":STATUS, "code_refs":[{"malicious_prose":"never copy this"}]}
    return {"subject":{"repo":S.repository,"base":S.base,"head":S.head,"trust":"synthetic-fixture"},
            "combined":{"coverage":coverage,"omitted_by_budget":omitted,
                        "proposals":[proposal] + (extra or [])}}

def parse(value, current=S):
    return proposal_keys(json.dumps(value).encode(), acquired_subject=current, expected=S)


class BridgeTests(unittest.TestCase):
    def test_only_identity_revision_source_survive(self):
        self.assertEqual(parse(report()), (("LL-900001", REV, REF),))
        self.assertEqual(restrict_bindings((), parse(report())), ())

    def test_wrong_pr_head_or_base_rejected(self):
        self.assertIsNone(parse(report(), replace(S, pr=4204)))
        self.assertIsNone(parse(report(), replace(S, head="e"*40)))
        z = report()
        z["subject"]["base"] = "b" * 40
        self.assertIsNone(parse(z))

    def test_incomplete_foreign_duplicate_or_unauthorized_shapes_rejected(self):
        for z in (report(coverage="incomplete"), report(omitted=1),
                  report(source_ref="https://other.example/a"),
                  report(extra=report()["combined"]["proposals"]),
                  {"schema_version":"unrelated-review-metadata/v1"}):
            self.assertIsNone(parse(z))
        self.assertIsNone(proposal_keys(b"x" * 32769, acquired_subject=S, expected=S))

    def test_duplicate_json_fields_are_not_reinterpreted(self):
        body = json.dumps(report()).replace('"omitted_by_budget": 0',
                                           '"omitted_by_budget": 1, "omitted_by_budget": 0')
        self.assertIsNone(proposal_keys(body.encode(), acquired_subject=S, expected=S))

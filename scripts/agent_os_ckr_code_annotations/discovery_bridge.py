"""Optional externally supplied offline hint report; no imports or dependency on a discovery runner."""
import json

from .annotations import ID, public_ref, revision_stamp

BYTE_CAP = 32 * 1024
STATUS = "proposal-requires-independent-ckr2-and-review"


def proposal_keys(report_bytes, *, acquired_subject, expected):
    """Accept a serialized offline pilot Report. Return hint keys only.

    A Report cannot authenticate a PR. The caller must provide a separately
    acquired exact subject, and the same repo/base/head must be in the report.
    Hint keys are an optional subtractive advisory filter, never eligibility.
    """
    if (acquired_subject != expected or type(report_bytes) is not bytes
            or not 0 < len(report_bytes) <= BYTE_CAP):
        return None
    def unique(pairs):
        output = dict(pairs)
        if len(output) != len(pairs):
            raise ValueError("duplicate-key")
        return output
    try:
        report = json.loads(report_bytes, object_pairs_hook=unique)
        sub, lane = report["subject"], report["combined"]
        if ((sub["repo"], sub["base"], sub["head"]) !=
                (expected.repository, expected.base, expected.head)
                or sub["trust"] not in ("synthetic-fixture", "pinned-pr-bytes-only", "pinned-default-branch")
                or lane["coverage"] != "complete-within-snapshot"
                or type(lane["omitted_by_budget"]) is not int or lane["omitted_by_budget"] != 0):
            return None
        proposals = lane["proposals"]
        if type(proposals) is not list or len(proposals) > 5:
            return None
        ids = set()
        keys = []
        for p in proposals:
            identity, revision, ref = p["lesson_id"], p["revision"], p["source_ref"]
            if (p["selection_status"] != STATUS or not ID.fullmatch(identity)
                    or identity in ids or revision_stamp(revision) is None or not public_ref(ref)):
                return None
            ids.add(identity)
            keys.append((identity, revision, ref))
        return tuple(sorted(keys))
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        return None


def restrict_bindings(bindings, keys):
    """Intersection only. Neither proposals nor unverified keys make a binding."""
    if keys is None:
        return ()
    return tuple(b for b in bindings
                 if (b.lesson_id, b.lesson_revision, b.lesson_ref) in keys)

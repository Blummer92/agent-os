"""Remediation for the manual-campaign mutants that the original manual run left invalid or unobserved.

M14 (journal symlink trust) was malformed in the original manual run (its trailing comment swallowed a closing
parenthesis, so the mutated file did not parse). The corrected mutant drops ``O_NOFOLLOW`` from the journal's
entry read; it survives every pre-existing journal test, so this file adds the missing behavioral test.
"""
from __future__ import annotations

import os

from test_ckr6_survivors_core import BODY, ISSUE, _journal, _plant

from agent_os_execution_service.ckr6_production import journal as journal_mod


def _entry_path(tmp_path):
    return tmp_path / "j" / (journal_mod._entry_key(ISSUE, BODY) + ".json")


def test_journal_never_reads_an_entry_through_a_symlink(tmp_path):  # M14 (corrected mutant)
    j = _journal(tmp_path)
    _plant(tmp_path, j)
    path = _entry_path(tmp_path)
    assert j.state(ISSUE, BODY) == "pending"  # control: as a regular file these bytes are a valid entry
    elsewhere = tmp_path / "elsewhere.json"
    os.rename(path, elsewhere)
    os.symlink(elsewhere, path)  # identical bytes, now reachable only through a link
    assert j.state(ISSUE, BODY) == "corrupt"
    assert j.claim(ISSUE, BODY) is None  # an uncertain entry is never a licence to post again


def test_a_dangling_entry_symlink_is_untrustworthy_not_absent(tmp_path):  # M14 (adjacent: absent must stay absent)
    j = _journal(tmp_path)
    assert j.state(ISSUE, BODY) == "absent"  # control: nothing there
    os.symlink(tmp_path / "nowhere.json", _entry_path(tmp_path))
    assert j.state(ISSUE, BODY) == "corrupt"
    assert j.claim(ISSUE, BODY) is None

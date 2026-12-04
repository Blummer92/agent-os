"""Synthetic-only tests: no workflow dispatch, network or GitHub state."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing import get_context
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from scripts.agent_os_remote_validation.main_recovery_custody import (
    DecisionCode as Code,
    EvidenceState as Evidence,
    MainCheckObservation as Observation,
    RecoveryKey,
    SQLiteRecoveryCustody,
    SubmissionOutcome as Outcome,
    SubmissionReceipt as Receipt,
)

KEY = RecoveryKey("Owner/Repo", "a" * 40)
OTHER_SHA = RecoveryKey("Owner/Repo", "b" * 40)
OTHER_REPO = RecoveryKey("Owner/Other", "a" * 40)
ABSENT = Observation(KEY, Evidence.ABSENT)


def _reserve_from_another_process(path_and_attempt):
    path, attempt = path_and_attempt
    return SQLiteRecoveryCustody(path).reserve(KEY, ABSENT, attempt).code


class CustodyTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "local-state.sqlite3"
        self.custody = SQLiteRecoveryCustody(self.path)

    def reserve(self, attempt="attempt:1"):
        return self.custody.reserve(KEY, ABSENT, attempt)

    def record(self, outcome=Outcome.ACKNOWLEDGED, run_id=None, attempt="attempt:1", key=KEY):
        return self.custody.record_receipt(Receipt(key, attempt, outcome, run_id))

    def test_first_reservation_and_same_or_different_attempt_replay(self):
        decision = self.reserve()
        self.assertEqual(decision.code, Code.RESERVATION_ACQUIRED)
        self.assertEqual(decision.key, KEY)
        self.assertEqual(decision.attempt_id, "attempt:1")
        for attempt in ("attempt:1", "attempt:2"):
            again = self.reserve(attempt)
            self.assertEqual(again.code, Code.RESERVATION_HELD)
            self.assertEqual(again.attempt_id, "attempt:1")

    def test_restart_with_reserved_but_unobserved_submission_has_no_takeover(self):
        self.assertEqual(self.reserve().code, Code.RESERVATION_ACQUIRED)
        for candidate in ("after:timeout", "after:restart"):
            fresh = SQLiteRecoveryCustody(self.path)
            self.assertEqual(fresh.reserve(KEY, ABSENT, candidate).code, Code.RESERVATION_HELD)

    def test_normalized_repository_identity_deduplicates(self):
        self.assertEqual(self.reserve().code, Code.RESERVATION_ACQUIRED)
        key = RecoveryKey("OWNER/rePO", KEY.main_sha)
        self.assertEqual(key.repository, "owner/repo")
        decision = self.custody.reserve(key, Observation(key, Evidence.ABSENT), "case")
        self.assertEqual(decision.code, Code.RESERVATION_HELD)

    def test_different_current_main_and_different_repository_have_distinct_keys(self):
        self.assertEqual(self.reserve().code, Code.RESERVATION_ACQUIRED)
        for key in (OTHER_SHA, OTHER_REPO):
            with self.subTest(key=key):
                result = self.custody.reserve(key, Observation(key, Evidence.ABSENT), "attempt:1")
                self.assertEqual(result.code, Code.RESERVATION_ACQUIRED)
        self.assertEqual(self.reserve().code, Code.RESERVATION_HELD)

    def test_no_reservation_on_stale_sha_wrong_repository_or_wrong_observation_type(self):
        for key in (OTHER_SHA, OTHER_REPO):
            for state in (Evidence.ABSENT, Evidence.SUCCESS):
                wrong = Observation(key, state)
                with self.subTest(key=key, state=state):
                    self.assertEqual(
                        self.custody.reserve(KEY, wrong, "a").code, Code.EVIDENCE_KEY_MISMATCH
                    )
        self.assertEqual(self.custody.reserve(KEY, "absent", "a").code, Code.INVALID_INPUT)
        self.assertEqual(self.custody.reserve(KEY, ABSENT, True).code, Code.INVALID_INPUT)
        self.assertFalse(self.path.exists())

    def test_nonabsence_outcomes_are_distinct_and_never_reserve_or_touch_storage(self):
        cases = {
            Evidence.RUN_PENDING: Code.MAIN_RUN_PENDING,
            Evidence.TERMINAL_NO_CHECK: Code.MAIN_RUN_TERMINAL_NO_CHECK,
            Evidence.PENDING: Code.CHECK_PENDING,
            Evidence.SUCCESS: Code.CHECK_SUCCESS_OBSERVED,
            Evidence.FAILED: Code.CHECK_FAILED,
            Evidence.CANCELLED: Code.CHECK_CANCELLED,
            Evidence.REJECTED_PROVENANCE: Code.CHECK_PROVENANCE_UNPROVEN,
            Evidence.UNAVAILABLE: Code.CHECK_EVIDENCE_UNAVAILABLE,
        }
        self.assertEqual(set(cases) | {Evidence.ABSENT}, set(Evidence))
        for state, expected in cases.items():
            with self.subTest(state=state):
                result = self.custody.reserve(KEY, Observation(KEY, state), "a")
                self.assertEqual(result.code, expected)
                self.assertIsNone(result.attempt_id)
        self.assertFalse(self.path.exists())

    def test_indeterminate_and_rejected_receipts_never_unlock_or_green(self):
        cases = {
            Outcome.PERMISSION_DENIED: Code.SUBMISSION_PERMISSION_DENIED,
            Outcome.REJECTED: Code.SUBMISSION_REJECTED,
            Outcome.INDETERMINATE: Code.SUBMISSION_INDETERMINATE,
        }
        for outcome, expected in cases.items():
            with self.subTest(outcome=outcome), TemporaryDirectory() as directory:
                path = Path(directory) / "store.sqlite3"
                first = SQLiteRecoveryCustody(path)
                self.assertEqual(first.reserve(KEY, ABSENT, "a").code, Code.RESERVATION_ACQUIRED)
                decision = first.record_receipt(Receipt(KEY, "a", outcome))
                self.assertEqual(decision.code, expected)
                self.assertIsNone(decision.receipt.run_id)
                reopened = SQLiteRecoveryCustody(path)
                self.assertEqual(reopened.reserve(KEY, ABSENT, "later"), decision)
                self.assertEqual(
                    reopened.reserve(KEY, Observation(KEY, Evidence.PENDING), "later").code,
                    Code.CHECK_PENDING,
                )

    def test_ack_without_provider_run_id_stays_non_authoritative(self):
        self.reserve()
        decision = self.record()
        self.assertEqual(decision.code, Code.SUBMISSION_ACKNOWLEDGED)
        self.assertIsNone(decision.receipt.run_id)
        fresh = SQLiteRecoveryCustody(self.path)
        self.assertEqual(fresh.reserve(KEY, ABSENT, "later"), decision)

    def test_ack_with_run_id_and_failed_or_cancelled_read_never_substitutes_evidence(self):
        self.reserve()
        receipt = self.record(run_id=6478)
        self.assertEqual(receipt.code, Code.SUBMISSION_ACKNOWLEDGED)
        self.assertEqual(receipt.receipt.run_id, 6478)
        cases = {
            Evidence.FAILED: Code.CHECK_FAILED,
            Evidence.CANCELLED: Code.CHECK_CANCELLED,
            Evidence.PENDING: Code.CHECK_PENDING,
            Evidence.SUCCESS: Code.CHECK_SUCCESS_OBSERVED,
        }
        for status, expected in cases.items():
            with self.subTest(status=status):
                result = self.custody.reserve(KEY, Observation(KEY, status), "later")
                self.assertEqual(result.code, expected)
                self.assertIsNone(result.receipt)
        self.assertEqual(self.reserve("later"), receipt)

    def test_misbound_receipt_and_conflicting_replay_are_rejected(self):
        self.assertEqual(self.record().code, Code.RECEIPT_NO_RESERVATION)
        self.assertEqual(self.reserve().code, Code.RESERVATION_ACQUIRED)
        for key in (OTHER_SHA, OTHER_REPO):
            self.assertEqual(self.record(key=key).code, Code.RECEIPT_NO_RESERVATION)
        self.assertEqual(self.record(attempt="wrong").code, Code.RECEIPT_ATTEMPT_MISMATCH)
        ack = self.record(run_id=17)
        self.assertEqual(ack.code, Code.SUBMISSION_ACKNOWLEDGED)
        self.assertEqual(self.record(run_id=17), ack)
        self.assertEqual(self.record(run_id=18).code, Code.RECEIPT_CONFLICT)
        self.assertEqual(self.record(outcome=Outcome.REJECTED).code, Code.RECEIPT_CONFLICT)
        self.assertEqual(self.record(attempt="wrong").code, Code.RECEIPT_ATTEMPT_MISMATCH)
        self.assertEqual(self.reserve("later"), ack)

    def test_malformed_submission_does_not_become_custody(self):
        for kwargs in (
            {"run_id": True}, {"run_id": "7"}, {"run_id": 0}, {"run_id": 2**63},
            {"run_id": 7, "outcome": Outcome.INDETERMINATE},
            {"attempt_id": "other\nattempt"}, {"attempt_id": "x" * 129},
            {"outcome": "acknowledged"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Receipt(**({"key": KEY, "attempt_id": "a", "outcome": Outcome.ACKNOWLEDGED} | kwargs))
        self.assertEqual(self.custody.record_receipt({}).code, Code.INVALID_INPUT)
        self.assertFalse(self.path.exists())

    def test_malformed_identity_or_evidence_is_rejected_at_boundary(self):
        for repo, sha in [("owner/repo", "main"), ("owner/repo", "A"*40),
                          ("owner/../repo", KEY.main_sha), ("../repo", KEY.main_sha),
                          ("o/.", KEY.main_sha), ("o/r\n", KEY.main_sha)]:
            with self.subTest(repo=repo, sha=sha), self.assertRaises(ValueError):
                RecoveryKey(repo,sha)
        with self.assertRaises(ValueError):
            Observation(KEY, "absent")

    def test_parallel_separate_processes_have_one_committed_reservation(self):
        inputs = [(self.path, f"proc:{i}") for i in range(12)]
        with ProcessPoolExecutor(max_workers=4, mp_context=get_context("spawn")) as pool:
            decisions = list(pool.map(_reserve_from_another_process, inputs))
        self.assertEqual(decisions.count(Code.RESERVATION_ACQUIRED), 1)
        self.assertEqual(decisions.count(Code.RESERVATION_HELD), 11)
        self.assertEqual(self.reserve("new-process"), self.reserve("another-process"))

    def test_parallel_incompatible_receipts_do_not_overwrite_winner(self):
        self.reserve()
        with ThreadPoolExecutor(max_workers=8) as pool:
            decisions = list(pool.map(lambda n: self.record(run_id=n), range(1, 13)))
        persisted = [d for d in decisions if d.code is Code.SUBMISSION_ACKNOWLEDGED]
        self.assertEqual(len(persisted), 1)
        self.assertEqual(sum(d.code is Code.RECEIPT_CONFLICT for d in decisions), 11)
        self.assertEqual(self.reserve("later"), persisted[0])

    def test_storage_error_fails_closed_and_does_not_echo_paths(self):
        broken = SQLiteRecoveryCustody(self.path / "absent-parent.sqlite3")
        result = broken.reserve(KEY, ABSENT, "a")
        self.assertEqual(result.code, Code.CUSTODY_UNAVAILABLE)
        self.assertNotIn(str(self.path), repr(result))
        self.assertEqual(
            broken.record_receipt(Receipt(KEY, "a", Outcome.ACKNOWLEDGED)).code,
            Code.CUSTODY_UNAVAILABLE,
        )

    def test_ambiguous_reservation_commit_result_is_not_a_second_reservation(self):
        class LostCommitResponse(SQLiteRecoveryCustody):
            @contextmanager
            def _transaction(self):
                with super()._transaction() as db:
                    yield db
                raise sqlite3.OperationalError("simulated lost commit response")

        possibly_committed = LostCommitResponse(self.path).reserve(KEY, ABSENT, "first")
        self.assertEqual(possibly_committed.code, Code.CUSTODY_UNAVAILABLE)
        refetched = self.reserve("second")
        self.assertEqual(refetched.code, Code.RESERVATION_HELD)
        self.assertEqual(refetched.attempt_id, "first")

    def test_ignored_insert_or_update_cannot_return_success(self):
        self.assertEqual(self.reserve().code, Code.RESERVATION_ACQUIRED)
        with sqlite3.connect(self.path) as db:
            db.execute("""CREATE TRIGGER ignore_update BEFORE UPDATE ON main_recovery_custody_v1
                          BEGIN SELECT RAISE(IGNORE); END""")
            db.execute("""CREATE TRIGGER ignore_insert BEFORE INSERT ON main_recovery_custody_v1
                          BEGIN SELECT RAISE(IGNORE); END""")
        self.assertEqual(self.record(run_id=1).code, Code.CUSTODY_UNAVAILABLE)
        self.assertEqual(self.reserve().code, Code.RESERVATION_HELD)
        decision = self.custody.reserve(OTHER_SHA, Observation(OTHER_SHA, Evidence.ABSENT), "b")
        self.assertEqual(decision.code, Code.CUSTODY_UNAVAILABLE)


if __name__ == "__main__":
    unittest.main()

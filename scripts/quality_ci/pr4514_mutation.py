"""PR4514 advisory mutation lanes: reuse canonical mutmut campaign engine.

The source branch remains untouched.  Mutants live only in CI scratch trees.
Survivors are findings to investigate, never evidence that code is deletable.
"""
from scripts.quality_ci import mutmut_campaign as engine

S = "08_Tooling/agent-os-execution-service/tests/"
P = "agent_os_execution_service."

CAMPAIGNS = {
    "pr4514-delivery": {
        "positive": {
            "targets": {P + "coding_worker_lesson_session":
                        ["LessonSession.prepared", "LessonSession.assessed",
                         "LessonSession.verify_stream"]},
            "tests": [S + "test_coding_worker_lesson_session.py"],
            "intent": "same-session preparation, assessment, and stream verification",
        },
        "negative": {
            "targets": {P + "coding_worker_lesson_session":
                        ["LessonSession.on_hook", "LessonSession._require_current",
                         "LessonSession.refused"]},
            "tests": [S + "test_coding_worker_lesson_session.py"],
            "intent": "no editing before trusted assessment; stale or refused sessions",
        },
    },
    "pr4514-review": {
        "positive": {
            "targets": {P + "ckr6_production.lesson_review":
                        ["reviewed_candidate", "regression_ref"]},
            "tests": [S + "test_ckr6_lesson_review.py"],
            "intent": "verified review and reference lineage preserve evidence",
        },
        "negative": {
            "targets": {P + "ckr6_production.lesson_review":
                        ["_different_models", "load_reviewer"]},
            "tests": [S + "test_ckr6_lesson_review.py"],
            "intent": "reviewer independence, absence versus failure, identity aliases",
        },
    },
    "pr4514-activation": {
        "positive": {
            "targets": {P + "lesson_activation_barrier":
                        ["lesson_content_sha256", "_witnessed"]},
            "tests": [S + "test_lesson_activation_barrier.py"],
            "intent": "valid activation witness recognizes the exact lesson revision",
        },
        "negative": {
            "targets": {P + "lesson_activation_barrier":
                        ["hold_unwitnessed_lessons", "_records"]},
            "tests": [S + "test_lesson_activation_barrier.py"],
            "intent": "missing, stale, revoked or forged activation stays blocked",
        },
    },
    "pr4514-journal": {
        "positive": {
            "targets": {P + "ckr6_production.journal":
                        ["FileTaskRequestJournal.read_worker_output",
                         "FileTaskRequestJournal.read_ci_repair"]},
            "tests": [S + "test_ckr6_production_journal.py",
                      S + "test_ckr6_ci_failure_source.py",
                      S + "test_coding_worker_workspace.py"],
            "intent": "worker and repair replay retain separate typed keys, states and payload rules",
        },
        "negative": {
            "targets": {P + "ckr6_production.journal":
                        ["FileTaskRequestJournal._read_state_payload"]},
            "tests": [S + "test_ckr6_production_journal.py",
                      S + "test_ckr6_ci_failure_source.py",
                      S + "test_coding_worker_workspace.py"],
            "intent": "new shared canonical read helper refuses tampered, wrong-state and untrusted records",
        },
    },
    "pr4514-reuse": {
        "positive": {
            "targets": {P + "ckr6_production.learning_acceptance":
                        ["_publication_matches", "_activation_matches"]},
            "tests": [S + "test_ckr6_learning_acceptance.py"],
            "intent": "publication and activation provenance for later lesson reuse",
        },
        "negative": {
            "targets": {P + "ckr6_production.learning_acceptance":
                        ["_future_execution_matches", "verify_published_lesson_reuse"]},
            "tests": [S + "test_ckr6_learning_acceptance.py"],
            "intent": "future execution and evidence lineage fail closed on mismatch",
        },
    },
}

engine.CAMPAIGNS.update(CAMPAIGNS)

if __name__ == "__main__":
    engine.main()

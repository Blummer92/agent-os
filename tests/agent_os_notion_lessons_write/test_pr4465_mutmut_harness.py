"""Harness regression tests for pr4465_mutmut (QA C-1/C-2/C-3/C-5/C-6/C-7).

Fast, provider-free, tmp_path/monkeypatch only; never invokes mutmut.
Synthetic inventories are injected so these pass identically in canonical,
isolated, and per-mutant environments.
"""
import json
from types import SimpleNamespace

import pytest

from scripts.quality_ci import pr4465_mutmut as h

HEAD, BASE = "a" * 40, "b" * 40
DIFF = ("=== m.x_f__mutmut_1 [survived] ===\n# m.x_f__mutmut_1: survived\n"
        "--- a.py\n+++ a.py\n@@ -1 +1 @@\n # context comment\n-x = 1\n+x = 2\n")


def selection(lane="positive", **overrides):
    data = {"head": HEAD, "lane": lane, "surface": "writer",
            "targets": h.TARGETS[lane], "tests": h.expected_selection_tests(lane)}
    data.update(overrides)
    return data


def scope(lane="positive", **overrides):
    data = {"head": HEAD, "lane": lane, "mutmut": "3.10.0",
            "top_level_source_functions": h._top_level_functions(),
            "selected_targets": h.TARGETS[lane],
            "scope_exclusions": h.SCOPE_EXCLUSIONS,
            "scope_inventory": h._scope_inventory()}
    data.update(overrides)
    return data


def key_for(label, index=1):
    module, function = label.rsplit(".", 1)
    return f"{module}.x_{function}__mutmut_{index}"


def campaign(lane="positive", states=None):
    """(results_text, meta, expected) with 1 mutant per target function."""
    states = states or {}
    expected = {label: 1 for label in h._lane_labels(lane)}
    lines, meta = [], {}
    for i, label in enumerate(sorted(expected)):
        key, state = key_for(label), states.get(label, "killed")
        lines.append(f"    {key}: {state}")
        meta[key] = {"exit_code": 0 if state == "survived" else
                     None if state == "not checked" else 1,
                     "source_span": [10 + i, 0, 10 + i, 5]}
    for label in sorted(h._lane_labels(h._other_lane(lane))):
        key = key_for(label)
        lines.append(f"    {key}: not checked")
        meta[key] = {"exit_code": None, "source_span": [1, 0, 1, 5]}
    return "\n".join(lines) + "\n", meta, expected


def validate(results, meta, expected, lane="positive", **kwargs):
    kwargs.setdefault("diff_provider", lambda key: DIFF)
    other = {label: 1 for label in h._lane_labels(h._other_lane(lane))}
    return h.validate_report(results, meta, selection(lane), scope(lane),
                             HEAD + "\n", BASE + "\n",
                             expected_mutants={lane: expected,
                                               h._other_lane(lane): other},
                             exemptions=kwargs.pop("exemptions", ()), **kwargs)


def first_label(lane="positive"):
    return sorted(h._lane_labels(lane))[0]


# --- placeholders / registration -------------------------------------------

def test_expected_inventories_cover_exactly_lane_targets():
    for lane, total in (("positive", 635), ("negative", 1076)):
        assert set(h.EXPECTED_MUTANTS[lane]) == h._lane_labels(lane)
        assert sum(h.EXPECTED_MUTANTS[lane].values()) == total
    assert all(set(e) == {"lane", "function", "source_span", "diff_sha256", "proof"}
               for e in h.EXEMPTIONS)
    assert set(h.EXPECTED_BASELINE_TESTCASES) == {"positive", "negative"}
    assert not (h._lane_labels("positive") & h._lane_labels("negative"))


def test_lane_tests_include_harness_and_register(monkeypatch):
    for lane in h.TARGETS:
        assert "test_pr4465_mutmut_harness.py" in h.LANE_TESTS[lane]
        monkeypatch.setitem(h.shared.CAMPAIGNS, (lane, "writer"), None)
    h.register_campaigns()
    for lane in h.TARGETS:
        config = h.shared.CAMPAIGNS[(lane, "writer")]
        assert config["targets"] == h.TARGETS[lane]
        assert config["tests"] == h.LANE_TESTS[lane]


# --- C-1/C-6 report accounting ----------------------------------------------

def test_report_happy_all_killed_other_lane_not_checked():
    results, meta, expected = campaign()
    summary = validate(results, meta, expected)
    assert summary["passed"] is True and summary["complete"] is True
    assert summary["total"] == len(expected)
    assert summary["counts"] == {"killed": len(expected)}
    assert summary["non_killed"] == [] and summary["exempted_count"] == 0
    assert summary["inventory"]["expected_total"] == len(expected)
    assert summary["head"] == HEAD and summary["base_sha"] == BASE


def test_report_subset_results_fails_r1():
    results, meta, expected = campaign()
    lines = results.splitlines()
    with pytest.raises(h.ReportValidationError, match="results keys != meta"):
        validate("\n".join(lines[1:]) + "\n", meta, expected)


def test_report_subset_meta_and_results_fails_count():
    results, meta, expected = campaign()
    dropped = key_for(first_label())
    meta = {k: v for k, v in meta.items() if k != dropped}
    results = "\n".join(l for l in results.splitlines()
                        if dropped not in l) + "\n"
    with pytest.raises(h.ReportValidationError, match="mutant count"):
        validate(results, meta, expected)


def test_report_orig_only_fails_r11():
    _, meta, expected = campaign()
    lines = [f"{key.rsplit('_', 1)[0]}_orig: killed" for key in meta]
    with pytest.raises(h.ReportValidationError, match="__mutmut_orig"):
        validate("\n".join(lines) + "\n", meta, expected)


@pytest.mark.parametrize("bad", [
    "garbage __mutmut_1 line",
    "scripts.agent_os_notion_lessons_write.runner.x_main__mutmut_zz: killed",
    "not a result at all",
])
def test_report_garbage_line_fails(bad):
    results, meta, expected = campaign()
    with pytest.raises(h.ReportValidationError, match="garbage"):
        validate(results + bad + "\n", meta, expected)


def test_report_duplicate_line_fails():
    results, meta, expected = campaign()
    with pytest.raises(h.ReportValidationError, match="duplicate"):
        validate(results + results.splitlines()[0] + "\n", meta, expected)


def test_report_extra_target_key_not_in_meta_fails():
    results, meta, expected = campaign()
    extra = key_for(first_label(), 99)
    with pytest.raises(h.ReportValidationError, match="extra_in_results"):
        validate(results + f"{extra}: killed\n", meta, expected)


def test_report_foreign_survived_fails_r7():
    results, meta, expected = campaign()
    foreign = h.PKG + ".writer.x_execute__mutmut_1"
    meta[foreign] = {"exit_code": 0, "source_span": [1, 0, 1, 2]}
    with pytest.raises(h.ReportValidationError, match="foreign"):
        validate(results + f"{foreign}: survived\n", meta, expected)


def test_report_other_lane_checked_fails():
    results, meta, expected = campaign()
    other = key_for(sorted(h._lane_labels("negative"))[0])
    results = results.replace(f"{other}: not checked", f"{other}: survived")
    with pytest.raises(h.ReportValidationError, match="other-lane"):
        validate(results, meta, expected)


@pytest.mark.parametrize("state", ["skipped", "timeout", "suspicious",
                                   "not checked", "unknown", "Killed"])
def test_report_nonterminal_or_unknown_state_fails(state):
    label = first_label()
    results, meta, expected = campaign(states={label: state})
    meta[key_for(label)]["exit_code"] = 1
    with pytest.raises(h.ReportValidationError):
        validate(results, meta, expected)


def test_report_unlisted_survivor_fails():
    results, meta, expected = campaign(states={first_label(): "survived"})
    with pytest.raises(h.ReportValidationError, match="unlisted survived") as exc:
        validate(results, meta, expected)
    assert exc.value.summary["passed"] is False
    assert exc.value.summary["complete"] is True


# --- exemptions --------------------------------------------------------------

def exemption_for(label, meta, lane="positive", **overrides):
    entry = {"lane": lane, "function": label,
             "source_span": meta[key_for(label)]["source_span"],
             "diff_sha256": h.diff_sha256(DIFF),
             "proof": "equivalent: reviewer proof"}
    entry.update(overrides)
    return entry


def test_exemption_happy_counted_separately_not_killed():
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    summary = validate(results, meta, expected,
                       exemptions=(exemption_for(label, meta),))
    assert summary["passed"] is True
    assert summary["counts"] == {"killed": len(expected) - 1, "survived": 1}
    assert summary["exempted"] == [key_for(label)]
    assert summary["unexempted_non_killed"] == []


def test_exemption_hash_mismatch_fails_and_is_stale():
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    entry = exemption_for(label, meta, diff_sha256="0" * 64)
    with pytest.raises(h.ReportValidationError, match="hash mismatch"):
        validate(results, meta, expected, exemptions=(entry,))


def test_exemption_stale_when_mutant_killed_fails():
    label = first_label()
    results, meta, expected = campaign()
    with pytest.raises(h.ReportValidationError, match="stale exemption"):
        validate(results, meta, expected,
                 exemptions=(exemption_for(label, meta),))


def test_exemption_duplicate_and_empty_proof_fail():
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    entry = exemption_for(label, meta)
    with pytest.raises(h.ReportValidationError, match="duplicate exemption"):
        validate(results, meta, expected, exemptions=(entry, dict(entry)))
    with pytest.raises(h.ReportValidationError, match="proof is empty"):
        validate(results, meta, expected,
                 exemptions=(exemption_for(label, meta, proof=" "),))


def test_normalize_diff_strips_headers_only():
    text = ("=== m.x_f__mutmut_1 [survived] ===\n# m.x_f__mutmut_1: survived\n"
            "--- a\n+++ b\n@@ -1 +1 @@  \n # keep me\n-x\n+x\n\n")
    body = "--- a\n+++ b\n@@ -1 +1 @@\n # keep me\n-x\n+x\n"
    assert h.normalize_diff(text) == body
    assert h.diff_sha256(text) == h.diff_sha256(body)
    # Comment context is part of the binding: changing it changes the hash.
    assert h.diff_sha256(text) != h.diff_sha256(text.replace("# keep me", "# other"))


def test_exemption_entry_cannot_exempt_two_survivors():
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    # Second survivor of same function/span/diff, count pin updated to 2.
    key2 = key_for(label, 2)
    results += f"    {key2}: survived\n"
    meta[key2] = {"exit_code": 0,
                  "source_span": meta[key_for(label)]["source_span"]}
    expected = {**expected, label: 2}
    with pytest.raises(h.ReportValidationError, match="reused"):
        validate(results, meta, expected,
                 exemptions=(exemption_for(label, meta),))


def test_report_index_substitution_and_other_lane_deletion_fail():
    results, meta, expected = campaign()
    key = key_for(first_label())
    renamed = key.replace("__mutmut_1", "__mutmut_999")
    meta2 = {renamed if k == key else k: v for k, v in meta.items()}
    with pytest.raises(h.ReportValidationError, match="index set"):
        validate(results.replace(key, renamed), meta2, expected)
    other_keys = [k for k in meta if h._key_label(k)
                  in h._lane_labels(h._other_lane("positive"))]
    meta3 = {k: v for k, v in meta.items() if k not in other_keys}
    results3 = "\n".join(l for l in results.splitlines()
                          if not any(k in l for k in other_keys)) + "\n"
    with pytest.raises(h.ReportValidationError, match="index set"):
        validate(results3, meta3, expected)


def test_report_exit_code_type_confusion_fails():
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    meta[key_for(label)]["exit_code"] = False
    with pytest.raises(h.ReportValidationError, match="exit_code inconsistent"):
        validate(results, meta, expected)
    results, meta, expected = campaign()
    meta[key_for(label)]["exit_code"] = "killed-ish"
    with pytest.raises(h.ReportValidationError, match="exit_code inconsistent"):
        validate(results, meta, expected)


# --- C-2 binding -------------------------------------------------------------

@pytest.mark.parametrize("sel,scp,source,base", [
    (selection(head="c" * 40), scope(), HEAD, BASE),          # forged head R10
    (selection(head="not-hex"), scope(head="not-hex"), "not-hex", BASE),
    (selection(), scope(), HEAD, None),                        # missing base
    (selection(), scope(), HEAD, "xyz"),                       # bad base
    (selection(targets={h.PKG + ".runner": ["_save_receipt"]}),
     scope(), HEAD, BASE),                                     # reduced scope R9
    (selection(tests=h.expected_selection_tests("positive")[:1]),
     scope(), HEAD, BASE),                                     # reduced tests
    (selection(surface="qualification"), scope(), HEAD, BASE),
    (selection(), scope(selected_targets={}), HEAD, BASE),
    (selection(), scope(top_level_source_functions=[]), HEAD, BASE),
])
def test_binding_rejects_forged_or_reduced_evidence(sel, scp, source, base):
    with pytest.raises(ValueError):
        h.validate_binding(sel, scp, source, base)


def test_prepare_rejects_non_hex_head(tmp_path):
    with pytest.raises(ValueError, match="40-hex"):
        h._prepare(tmp_path, tmp_path / "ev", "forged", "positive")


# --- C-5 baselines -----------------------------------------------------------

def junit(rows):
    body = "".join(
        f'<testcase classname="{c}" name="{n}">'
        + (f"<{v}/>" if v else "") + "</testcase>" for c, n, v in rows)
    return f"<testsuites><testsuite>{body}</testsuite></testsuites>"


ROWS = [("mod", "test_a", ""), ("mod", "test_b", ""), ("mod", "test_c", "")]


def baselines(canonical, isolated, expected_count=3):
    return h.validate_baselines(canonical, isolated, selection(), scope(),
                                HEAD, BASE, expected_count=expected_count)


def test_baselines_happy():
    summary = baselines(junit(ROWS), junit(list(reversed(ROWS))))
    assert summary["testcases"] == 3 and summary["skipped"] == 0


@pytest.mark.parametrize("canonical,isolated,match", [
    (junit(ROWS + [ROWS[0]]), junit(ROWS + [ROWS[0]]), "duplicate"),
    (junit(ROWS[:1]), junit(ROWS[:1]), "count 1 != expected 3"),
    (junit([ROWS[0], ROWS[1], ("mod", "test_c", "skipped")]),
     junit([ROWS[0], ROWS[1], ("mod", "test_c", "skipped")]), "non-passing"),
    (junit([ROWS[0], ROWS[1], ("mod", "test_c", "failure")]),
     junit([ROWS[0], ROWS[1], ("mod", "test_c", "failure")]), "non-passing"),
    (junit(ROWS), junit([ROWS[0], ROWS[1], ("mod", "test_z", "")]), "differ"),
])
def test_baselines_reject_duplicate_truncated_bad_mismatched(
        canonical, isolated, match):
    with pytest.raises(ValueError, match=match):
        baselines(canonical, isolated)


# --- C-3 verify_scope (synthetic files, monkeypatched pins) ------------------

def synthetic_scope(tmp_path, monkeypatch, sanitize="X = 1\n\ndef f():\n    return 1\n"):
    monkeypatch.setattr(h, "TARGETS", {
        "positive": {h.PKG + ".sanitize_receipt": ["f"]},
        "negative": {h.PKG + ".reconcile": ["g"], h.PKG + ".runner": ["h"]}})
    monkeypatch.setattr(h, "EXPECTED_NESTED_FUNCTIONS", {})
    monkeypatch.setattr(h, "EXPECTED_CLASSES", {})
    monkeypatch.setattr(h, "EXPECTED_MODULE_LAMBDAS", {})
    monkeypatch.setattr(h, "EXPECTED_LAMBDAS_IN_FUNCTIONS", {})
    monkeypatch.setattr(h, "EXPECTED_MODULE_ASSIGNMENTS", {
        h.PKG + ".sanitize_receipt": ["X"],
        h.PKG + ".reconcile": [], h.PKG + ".runner": []})
    pkg = tmp_path / "scripts/agent_os_notion_lessons_write"
    pkg.mkdir(parents=True)
    (pkg / "sanitize_receipt.py").write_text(sanitize)
    (pkg / "reconcile.py").write_text("def g():\n    return 2\n")
    (pkg / "runner.py").write_text("def h():\n    return 3\n")
    return tmp_path


def test_verify_scope_synthetic_happy(tmp_path, monkeypatch):
    h.verify_scope(synthetic_scope(tmp_path, monkeypatch))


@pytest.mark.parametrize("sanitize", [
    "X = 1\n\ndef f():\n    def inner():\n        return 1\n    return inner()\n",
    "X = 1\n\nclass C:\n    pass\n\ndef f():\n    return 1\n",
    "X = 1\nY = 2\n\ndef f():\n    return 1\n",
    "X = 1\nZ = lambda: 1\n\ndef f():\n    return 1\n",
    "X = 1\n\ndef f():\n    return (lambda: 1)()\n",
    "X = 1\n\ndef f():\n    return 1\n\ndef extra():\n    return 2\n",
])
def test_verify_scope_rejects_unpinned_additions(tmp_path, monkeypatch, sanitize):
    scratch = synthetic_scope(tmp_path, monkeypatch, sanitize)
    with pytest.raises(ValueError):
        h.verify_scope(scratch)


def test_scope_pins_document_current_blind_spots():
    assert h.EXPECTED_NESTED_FUNCTIONS == {h.PKG + ".runner.main": ["live_client"]}
    assert h.EXPECTED_CLASSES == {} and h.EXPECTED_MODULE_LAMBDAS == {}
    assert h.EXPECTED_LAMBDAS_IN_FUNCTIONS == {h.PKG + ".runner.main": 1}
    assert "REASONS" in h.EXPECTED_MODULE_ASSIGNMENTS[h.PKG + ".sanitize_receipt"]


# --- C-7 guard ---------------------------------------------------------------

def test_install_guard_edits_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        '[tool.mutmut]\npytest_add_cli_args = ["-q", "-p", "ckr6_pr4401_mutmut_guard"]\n')
    h.install_guard(tmp_path)
    h.install_guard(tmp_path)  # idempotent
    text = (tmp_path / "pyproject.toml").read_text()
    assert text.count("pr4465_guard") == 1
    assert (tmp_path / "src/pr4465_guard.py").read_text() == h.GUARD_4465


def test_install_guard_missing_settings_fails(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[tool.mutmut]\n")
    with pytest.raises(ValueError, match="pytest_add_cli_args"):
        h.install_guard(tmp_path)


def test_guard_rejects_empty_targets_and_canonical_module(tmp_path, monkeypatch):
    namespace = {}
    exec(h.GUARD_4465, namespace)
    monkeypatch.setenv("QA_MUTMUT_TARGETS_JSON", "{}")
    with pytest.raises(Exception, match="empty"):
        namespace["_targets"]()
    root = tmp_path / "mutants/src/scripts/agent_os_notion_lessons_write"
    root.mkdir(parents=True)
    good = SimpleNamespace(__file__=str(root / "writer.py"))
    namespace["_check_loaded"]({h.PKG + ".writer": good}, root)
    bad = SimpleNamespace(__file__="/canonical/scripts/"
                                   "agent_os_notion_lessons_write/writer.py")
    with pytest.raises(Exception, match="Mutation bypass"):
        namespace["_check_loaded"]({h.PKG + ".writer": bad}, root)


def test_guard_check_targets_requires_trampoline(tmp_path, monkeypatch):
    import sys
    src = tmp_path / "mutants/src"
    pkg = src / "fakepkg4465"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("")
    (pkg / "mod.py").write_text("def x_f__mutmut_orig():\n    return 1\n")
    monkeypatch.syspath_prepend(str(src))
    namespace = {}
    exec(h.GUARD_4465, namespace)
    root = src / "scripts/agent_os_notion_lessons_write"
    try:
        namespace["_check_targets"]({"fakepkg4465.mod": ["f"]}, root)
        with pytest.raises(Exception, match="trampoline missing"):
            namespace["_check_targets"]({"fakepkg4465.mod": ["nope"]}, root)
    finally:
        sys.modules.pop("fakepkg4465.mod", None)
        sys.modules.pop("fakepkg4465", None)


# --- meta loading + report CLI evidence on failure ---------------------------

def test_load_meta_merges_and_rejects_duplicates(tmp_path):
    mutants = tmp_path / "mutants/src/pkg"
    mutants.mkdir(parents=True)
    payload = {"exit_code_by_key": {"a.x_f__mutmut_1": 1},
               "source_span_by_key": {"a.x_f__mutmut_1": [1, 0, 1, 2]}}
    (mutants / "a.py.meta").write_text(json.dumps(payload))
    assert h.load_meta(tmp_path)["a.x_f__mutmut_1"]["exit_code"] == 1
    (mutants / "b.py.meta").write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="Duplicate meta"):
        h.load_meta(tmp_path)


def test_report_cli_writes_evidence_on_failure(tmp_path, monkeypatch):
    label = first_label()
    results, meta, expected = campaign(states={label: "survived"})
    scratch, evidence = tmp_path / "scratch", tmp_path / "evidence"
    meta_dir = scratch / "mutants/src/scripts/agent_os_notion_lessons_write"
    meta_dir.mkdir(parents=True)
    (meta_dir / "all.py.meta").write_text(json.dumps({
        "exit_code_by_key": {k: v["exit_code"] for k, v in meta.items()},
        "source_span_by_key": {k: v["source_span"] for k, v in meta.items()}}))
    evidence.mkdir()
    (evidence / "selection.json").write_text(json.dumps(selection()))
    (evidence / "scope.json").write_text(json.dumps(scope()))
    (evidence / "source-sha.txt").write_text(HEAD + "\n")
    (evidence / "base-sha.txt").write_text(BASE + "\n")
    monkeypatch.setattr(h, "EXPECTED_MUTANTS", {"positive": expected})
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def fake_run(argv, **kwargs):
        stdout = results if argv[1] == "results" else DIFF
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(h.subprocess, "run", fake_run)
    with pytest.raises(h.ReportValidationError, match="unlisted survived"):
        h._report(scratch, evidence)
    summary = json.loads((evidence / "summary.json").read_text())
    assert summary["passed"] is False and summary["complete"] is True
    assert key_for(label) in json.loads((evidence / "all-mutants.json").read_text())
    assert key_for(label) in (evidence / "non-killed-diffs.txt").read_text()
    assert (evidence / "results.txt").read_text() == results

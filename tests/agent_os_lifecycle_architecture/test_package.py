"""Self-consistency of the committed architecture package.

These tests deliberately do not parse the real source tree: a package that
fails because an unrelated PR moved a line would block that PR for nothing.
Source-level verification is the CLI run (``python -m
scripts.agent_os_lifecycle_architecture.check``), whose output is recorded as
LOCAL_REPLAY evidence. What is checked here is that the committed files agree
with each other and cannot overstate what they prove.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from scripts.agent_os_lifecycle_architecture.check import (
    DEFAULT_PACKAGE,
    MODEL_FILE,
    PROVENANCE,
    VIEW_IDS,
    VIEWS_FILE,
    Checker,
)

REPO = Path(__file__).resolve().parents[2]
PACKAGE = REPO / DEFAULT_PACKAGE
SECRET_PATTERNS = [
    r"ghp_[A-Za-z0-9]{20,}",
    r"github_pat_[A-Za-z0-9_]{20,}",
    r"sk-[A-Za-z0-9]{20,}",
    r"AKIA[0-9A-Z]{16}",
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    r"(?i)authorization:\s*bearer\s+\S+",
    r"xox[baprs]-[A-Za-z0-9-]{10,}",
]


@pytest.fixture(scope="module")
def checker() -> Checker:
    c = Checker(REPO, PACKAGE)
    assert c.load()
    return c


def test_package_files_exist():
    for name in (
        "evidence-manifest.json",
        "specification.c4",
        MODEL_FILE,
        VIEWS_FILE,
        "README.md",
        "evidence/evidence-index.json",
    ):
        assert (PACKAGE / name).is_file(), name


def test_structure_index_and_render_are_consistent(checker):
    checker.check_structure()
    checker.check_index()
    checker.check_rendered()
    assert [str(f) for f in checker.findings if f.severity == "error"] == []


def test_every_declared_view_is_present_exactly_once():
    text = (PACKAGE / VIEWS_FILE).read_text()
    declared = re.findall(
        r"^\s*(?:dynamic view|deployment view|view)\s+([A-Za-z_][\w-]*)", text, re.M
    )
    assert sorted(declared) == sorted(VIEW_IDS)


def test_every_evidence_record_a_claim_cites_exists(checker):
    manifest = checker.manifest
    cited = set()

    def walk(item):
        cited.update(
            ev["evidence_id"] for ev in item.get("evidence", []) if "evidence_id" in ev
        )

    for collection in (manifest["nodes"], manifest["edges"], manifest["deployment"]):
        for item in collection:
            walk(item)
    for env in manifest["deployment"]:
        for inst in env["instances"]:
            walk(inst)
    assert cited and cited <= set(checker.records)


def test_no_unverified_claim_is_dressed_as_verified(checker):
    for rid, record in checker.records.items():
        if record["provenance"] == "NOT_VERIFIED":
            assert record["verification_status"] == "NOT_VERIFIED", rid
            assert record["execution_id"] == "NOT_EXECUTED", rid
        assert record["provenance"] in PROVENANCE, rid


def test_provider_receipt_record_never_carries_a_fabricated_receipt(checker):
    record = checker.records["EV-CKR6-002"]
    payload = json.loads((PACKAGE / "evidence" / record["artifact"]).read_text())
    assert record["provenance"] == "NOT_VERIFIED" and "provider_receipt" not in record
    assert payload["provider_receipt"] is None and payload["observed"] is None


def test_every_missing_edge_names_an_owner_and_a_next_action(checker):
    missing = [e for e in checker.manifest["edges"] if e["classification"] == "MISSING"]
    assert missing
    for e in missing:
        assert e.get("owner") and e.get("next_action"), e["id"]


def test_no_deployment_is_claimed_without_a_real_record(checker):
    for env in checker.manifest["deployment"]:
        for item in (env, *env["instances"]):
            if item["status"] == "VERIFIED_RUNTIME":
                ids = [
                    ev["evidence_id"]
                    for ev in item["evidence"]
                    if ev["type"] == "runtime_record"
                ]
                assert ids and all(
                    checker.records[i]["provenance"].startswith("REAL_") for i in ids
                ), item["id"]


def test_protected_runner_and_owner_host_are_not_claimed_deployed(checker):
    status = {env["id"]: env["status"] for env in checker.manifest["deployment"]}
    assert status["protected_runner"] != "VERIFIED_RUNTIME"
    assert status["owner_host"] != "VERIFIED_RUNTIME"
    assert status["provider_boundary"] != "VERIFIED_RUNTIME"


def test_package_contains_no_credentials():
    for path in PACKAGE.rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="replace")
            for pattern in SECRET_PATTERNS:
                assert not re.search(pattern, text), f"{path.name} matches {pattern}"


def test_no_mermaid_is_used_for_the_diagrams():
    for path in PACKAGE.rglob("*"):
        if path.suffix in {".c4", ".json"}:
            assert "mermaid" not in path.read_text(encoding="utf-8").lower(), path.name


@pytest.mark.parametrize("name", [MODEL_FILE, VIEWS_FILE, "specification.c4"])
def test_generated_c4_is_structurally_balanced(name):
    text = (PACKAGE / name).read_text()
    assert "\t" not in text
    code = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("//")
    )
    stripped = re.sub(r"'[^'\n]*'", "''", code)
    assert stripped.count("{") == stripped.count("}")
    assert all(line.count("'") % 2 == 0 for line in code.splitlines())


def test_pinned_links_use_the_baseline_sha(checker):
    sha = checker.manifest["baseline"]["commit_sha"]
    links = re.findall(
        r"link (https://github\.com/\S+)", (PACKAGE / MODEL_FILE).read_text()
    )
    assert links and all(f"/blob/{sha}/" in link for link in links)


def test_evidence_directory_matches_the_required_layout():
    for sub in ("architecture", "ckr6", "debugging", "github", "qa"):
        assert (PACKAGE / "evidence" / sub).is_dir(), sub

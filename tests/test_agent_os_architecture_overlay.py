"""LikeC4 overlay regression tests (architecture overlay PR).

Status: written 2026-12-20 alongside views 09-10 (CKR2). NOT executed:
running repo tests was not authorized in the drafting slice. Only
``python3 -m py_compile`` syntax-check was performed on this file.

Exact command to run later (from the agent-os repo root, after copying this
file into ``tests/`` and pointing the overlay env var at the overlay tree):

    AGENT_OS_ARCHITECTURE_OVERLAY_DIR=<path-to-phase2> \\
        python -m unittest tests.test_agent_os_architecture_overlay -v

or, matching the existing architecture-suite discovery convention
(57 methods / 5 files: test_agent_os_architecture_{live,snapshot,
scheduler_internals,storage_options,receipts}.py):

    python -m unittest discover -s tests -p 'test_agent_os_architecture_*.py'

Design: pure parsing of overlay ``.c4`` fragments + ledger markdown + a pins
manifest (dict). No network in unit tests; the one network check class is
skipped unless AGENT_OS_ARCHITECTURE_NETWORK_CHECKS=1 is set by an authorized
executor. Fixture snippets below are synthetic and self-contained so the
validators can be exercised without the overlay tree; file-backed tests skip
cleanly when the overlay directory is not provided.
"""

from __future__ import annotations

import os
import re
import unittest
from dataclasses import dataclass, field
from pathlib import Path

# ---------------------------------------------------------------------------
# Data structures: parsed overlay model, ledger rows, pins manifest
# ---------------------------------------------------------------------------

EVIDENCE_CLASSES = {
    "SOURCE-DEFINED",
    "WORKFLOW-OBSERVED",
    "RUNTIME-VERIFIED",
    "PROPOSED",
    "MISSING",
    "UNKNOWN",
    "EXTERNAL",
}
# Tags that may never be presented as production/runtime proof.
NON_PRODUCTION_TAGS = {"proposed", "missing", "unknown", "candidate", "illustrative"}
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
BLOB_LINK = re.compile(
    r"https://github\.com/[^/]+/[^/]+/blob/([0-9a-f]{40})/([^#\s\"]+)(?:#L(\d+))?"
)
PR_LINK = re.compile(r"https://github\.com/[^/]+/[^/]+/pull/(\d+)")


@dataclass(frozen=True)
class Element:
    element_id: str
    kind: str
    title: str
    tags: tuple[str, ...]
    description: str
    links: tuple[str, ...]


@dataclass(frozen=True)
class Relation:
    source: str
    target: str
    label: str
    tags: tuple[str, ...]
    links: tuple[str, ...]

    @property
    def evidence_class(self) -> str:
        head = self.label.split(":", 1)[0].strip().upper()
        # Allow qualifiers: "SOURCE-DEFINED (PR #4115 only): ..." -> SOURCE-DEFINED
        return head.split(" (")[0].strip()


@dataclass
class OverlayModel:
    elements: dict[str, Element] = field(default_factory=dict)
    relations: list[Relation] = field(default_factory=list)
    views: dict[str, tuple[str, ...]] = field(default_factory=dict)
    duplicate_ids: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Finding:
    rule: str
    subject: str
    detail: str


# Pins manifest shape (mirrors phase2/pins-step0.json, trimmed):
#   {"main": "<40sha>", "prs": {"4414": {"head": {"sha": "<40sha>"}, ...}}}
def manifest_shas(manifest: dict) -> dict[str, str]:
    """Map every admissible link SHA to its binding name (main / PR number)."""
    shas: dict[str, str] = {}
    if manifest.get("main"):
        shas[manifest["main"]] = "main"
    for number, pr in (manifest.get("prs") or {}).items():
        raw_head = pr.get("head") or {}
        head = raw_head.get("sha") if isinstance(raw_head, dict) else raw_head
        if head:
            shas[head] = f"#{number}"
    return shas


# ---------------------------------------------------------------------------
# Pure parsers (no I/O beyond the strings handed in)
# ---------------------------------------------------------------------------

_ELEMENT_RE = re.compile(
    r'^\s*(\w+)\s*=\s*(\w+)\s+"([^"]*)"\s*\{(.*?)^\s*\}',
    re.MULTILINE | re.DOTALL,
)
_RELATION_RE = re.compile(
    r'^\s*(\w+)\s*->\s*(\w+)\s+"([^"]*)"\s*\{(.*?)^\s*\}',
    re.MULTILINE | re.DOTALL,
)
_VIEW_RE = re.compile(r"view\s+(\w+)\s*\{(.*?)^\s*\}", re.MULTILINE | re.DOTALL)


def _tags_and_links(body: str) -> tuple[tuple[str, ...], tuple[str, ...], str]:
    tags = tuple(re.findall(r"#(\w+)", body))
    links = tuple(re.findall(r"link\s+(\S+)", body))
    desc = re.search(r'description\s+"([^"]*)"', body)
    return tags, links, (desc.group(1) if desc else "")


def parse_c4(text: str) -> OverlayModel:
    """Parse the restricted overlay .c4 dialect (model + views blocks)."""
    model = OverlayModel()
    for eid, kind, title, body in _ELEMENT_RE.findall(text):
        if eid in model.elements:
            model.duplicate_ids.append(eid)
            continue
        tags, links, desc = _tags_and_links(body)
        model.elements[eid] = Element(eid, kind, title, tags, desc, links)
    for src, dst, label, body in _RELATION_RE.findall(text):
        tags, links, _ = _tags_and_links(body)
        model.relations.append(Relation(src, dst, label, tags, links))
    for view_id, body in _VIEW_RE.findall(text):
        model.views[view_id] = tuple(re.findall(r"include\s+(\w+)", body))
    return model


def parse_ledger_edges(markdown: str) -> list[tuple[str, str]]:
    """Ledger edge rows look like: | `v09_a` -> `v09_b` -- label | ... |"""
    return re.findall(r"\|\s*`(\w+)`\s*(?:→|->)\s*`(\w+)`", markdown)


# ---------------------------------------------------------------------------
# Validators: each returns findings; empty list means the rule holds
# ---------------------------------------------------------------------------

def check_link_commits(model: OverlayModel, manifest: dict) -> list[Finding]:
    """Every blob link must pin a full SHA present in the pins manifest."""
    admissible = manifest_shas(manifest)
    findings = []
    subjects = [(e.element_id, e.links) for e in model.elements.values()]
    subjects += [(f"{r.source}->{r.target}", r.links) for r in model.relations]
    for subject, links in subjects:
        for link in links:
            blob = BLOB_LINK.search(link)
            if blob and blob.group(1) not in admissible:
                findings.append(Finding(
                    "wrong-commit-link", subject,
                    f"link pins {blob.group(1)[:8]}, not in pins manifest"))
            elif "/blob/" in link and not blob:
                findings.append(Finding(
                    "unpinned-link", subject,
                    "blob link without a full 40-char commit SHA"))
    return findings


def check_symbol_mentions(model: OverlayModel, symbol_index: dict[str, set[str]]) -> list[Finding]:
    """Method elements must name a symbol that exists in the linked file.

    ``symbol_index`` maps repo path -> symbols known at the pinned SHA
    (built by an authorized executor from source, never from the overlay).
    """
    findings = []
    for element in model.elements.values():
        if element.kind != "method":
            continue
        symbol = element.title.split(" ")[0].strip()
        for link in element.links:
            blob = BLOB_LINK.search(link)
            if blob and symbol not in symbol_index.get(blob.group(2), set()):
                findings.append(Finding(
                    "nonexistent-symbol", element.element_id,
                    f"{symbol} not in {blob.group(2)} at pinned SHA"))
    return findings


def check_relations_grounded(model: OverlayModel, ledger_markdown: str) -> list[Finding]:
    """No invented relationships: endpoints exist, class known, ledger row present."""
    findings = []
    ledger_edges = set(parse_ledger_edges(ledger_markdown))
    for rel in model.relations:
        for endpoint in (rel.source, rel.target):
            if endpoint not in model.elements:
                findings.append(Finding(
                    "invented-relationship", f"{rel.source}->{rel.target}",
                    f"endpoint {endpoint} is not a declared element"))
        if rel.evidence_class not in EVIDENCE_CLASSES:
            findings.append(Finding(
                "invented-relationship", f"{rel.source}->{rel.target}",
                f"label lacks a known evidence class: {rel.label!r}"))
        if ledger_markdown and (rel.source, rel.target) not in ledger_edges:
            findings.append(Finding(
                "unledgered-relationship", f"{rel.source}->{rel.target}",
                "relation has no ledger row"))
        if not rel.links:
            findings.append(Finding(
                "invented-relationship", f"{rel.source}->{rel.target}",
                "relation carries no source link"))
    return findings


def check_duplicate_identities(model: OverlayModel) -> list[Finding]:
    findings = [Finding("duplicate-element-id", eid, "element id declared twice")
                for eid in model.duplicate_ids]
    by_title: dict[str, str] = {}
    for element in model.elements.values():
        prior = by_title.setdefault(element.title, element.element_id)
        if prior != element.element_id:
            findings.append(Finding(
                "duplicate-component-identity", element.element_id,
                f"same title as {prior}: {element.title!r}"))
    for view_id, included in model.views.items():
        if len(set(included)) != len(included):
            findings.append(Finding(
                "duplicate-view-include", view_id, "view includes an element twice"))
    return findings


def check_pr_head_bindings(model: OverlayModel, manifest: dict) -> list[Finding]:
    """Elements claiming a PR must link that PR's current manifest head SHA."""
    findings = []
    pr_heads = {}
    for n, pr in (manifest.get("prs") or {}).items():
        raw_head = pr.get("head") or {}
        pr_heads[f"#{n}"] = raw_head.get("sha") if isinstance(raw_head, dict) else raw_head
    for element in model.elements.values():
        claimed = set(re.findall(r"#(\d{3,5})\b", element.title + " " + element.description))
        claimed_heads = {pr_heads[f"#{n}"] for n in claimed if pr_heads.get(f"#{n}")}
        if not claimed_heads:
            continue
        linked = {m.group(1) for link in element.links
                  if (m := BLOB_LINK.search(link))}
        # Title claims are binding claims: each must pin that PR head.
        # Description mentions are context (e.g. main component a PR hardens);
        # their links must still be main or a claimed head (checked below).
        for number in set(re.findall(r"#(\d{3,5})\b", element.title)):
            head = pr_heads.get(f"#{number}")
            pr_linked = any(f"/pull/{number}" in link for link in element.links)
            if head and head not in linked and not pr_linked:
                findings.append(Finding(
                    "stale-pr-head-binding", element.element_id,
                    f"title claims #{number} but no link pins manifest head {head[:8]}"))
        for sha in linked - claimed_heads - {manifest.get("main")}:
            findings.append(Finding(
                "stale-pr-head-binding", element.element_id,
                f"links {sha[:8]}, neither main nor a claimed PR head"))
    return findings


_PRODUCTION_CLAIM = re.compile(
    r"\b(production[- ]verified|runtime[- ]verified|deployed|live in production)\b",
    re.IGNORECASE,
)


def check_proposed_not_production(model: OverlayModel) -> list[Finding]:
    """PROPOSED/MISSING/UNKNOWN/candidate items must not claim production proof."""
    findings = []
    for element in model.elements.values():
        if NON_PRODUCTION_TAGS & set(element.tags):
            text = element.title + " " + element.description
            if _PRODUCTION_CLAIM.search(text):
                findings.append(Finding(
                    "proposed-as-production", element.element_id,
                    f"tags {element.tags} but claims production verification"))
    for rel in model.relations:
        if rel.evidence_class in {"PROPOSED", "MISSING", "UNKNOWN"} and \
                _PRODUCTION_CLAIM.search(rel.label):
            findings.append(Finding(
                "proposed-as-production", f"{rel.source}->{rel.target}",
                "non-production relation claims production verification"))
    return findings


def check_runtime_evidence_authority(model: OverlayModel, runtime_receipts: set[str]) -> list[Finding]:
    """RUNTIME-VERIFIED / #runtime_verified requires a named execution receipt.

    ``runtime_receipts`` holds element/relation subjects backed by a real
    receipt (run id + digest). Phase 1/2 finding: this set is empty, so any
    runtime-verified claim is a promotion of unverified evidence.
    """
    findings = []
    for element in model.elements.values():
        if "runtime_verified" in element.tags and element.element_id not in runtime_receipts:
            findings.append(Finding(
                "unverified-runtime-authority", element.element_id,
                "#runtime_verified without an execution receipt"))
    for rel in model.relations:
        subject = f"{rel.source}->{rel.target}"
        if (rel.evidence_class == "RUNTIME-VERIFIED"
                or "runtime_verified" in rel.tags) and subject not in runtime_receipts:
            findings.append(Finding(
                "unverified-runtime-authority", subject,
                "RUNTIME-VERIFIED without an execution receipt"))
        if rel.evidence_class == "WORKFLOW-OBSERVED" and \
                re.search(r"\b(authorizes|grants|publication|activation)\b", rel.label, re.I):
            findings.append(Finding(
                "workflow-promoted-to-authority", subject,
                "workflow-observed CI presented as granting authority"))
    return findings


def check_source_to_pr_comparisons(model: OverlayModel, manifest: dict) -> list[Finding]:
    """PR-vs-main comparisons must bind both sides to manifest SHAs.

    A relation from a PR-bound element to a main-bound element (or vice versa)
    is a comparison claim; it breaks if either side's link SHA is absent from
    the manifest, or if the label asserts merged/on-main state for a PR the
    manifest still records as open/unmerged.
    """
    findings = []
    admissible = manifest_shas(manifest)
    open_prs = {f"#{n}" for n, pr in (manifest.get("prs") or {}).items()
                if pr.get("state") == "open" and not pr.get("merged")}

    def binding(element_id: str) -> str | None:
        element = model.elements.get(element_id)
        if element is None:
            return None
        for link in element.links:
            blob = BLOB_LINK.search(link)
            if blob:
                return admissible.get(blob.group(1), "unbound")
        return None

    for rel in model.relations:
        src, dst = binding(rel.source), binding(rel.target)
        if src and dst and src != dst and "unbound" in (src, dst):
            findings.append(Finding(
                "broken-source-pr-comparison", f"{rel.source}->{rel.target}",
                f"comparison binds {src} to {dst}; one side is unpinned"))
        for pr in open_prs:
            if pr in rel.label and re.search(r"\b(merged|on main|landed)\b", rel.label, re.I):
                findings.append(Finding(
                    "broken-source-pr-comparison", f"{rel.source}->{rel.target}",
                    f"label asserts merged state for open {pr}"))
    return findings


# Trust-boundary endpoints: crossing one in a diff must be called out.
TRUST_BOUNDARY_PREFIXES = ("MISSING:", "PROPOSED:", "UNKNOWN:", "EXTERNAL:")


def trust_boundary_elements(model: OverlayModel) -> set[str]:
    return {e.element_id for e in model.elements.values()
            if e.title.startswith(TRUST_BOUNDARY_PREFIXES)
            or {"missing", "proposed", "unknown"} & set(e.tags)}


def check_trust_boundary_diff(before: OverlayModel, after: OverlayModel,
                              diff_note: str) -> list[Finding]:
    """Added/removed trust-boundary elements or new arrows into them must be
    identified in the architecture diff note; silent changes fail."""
    findings = []
    changed = trust_boundary_elements(before) ^ trust_boundary_elements(after)
    before_edges = {(r.source, r.target) for r in before.relations}
    boundary = trust_boundary_elements(after)
    for rel in after.relations:
        if (rel.source, rel.target) not in before_edges and \
                (rel.source in boundary or rel.target in boundary):
            changed.add(rel.target if rel.target in boundary else rel.source)
    for element_id in sorted(changed):
        if element_id not in diff_note:
            findings.append(Finding(
                "trust-boundary-change-unidentified", element_id,
                "trust-boundary change absent from architecture diff note"))
    return findings


# ---------------------------------------------------------------------------
# Synthetic fixtures (self-contained; SHAs are manifest-shaped test values)
# ---------------------------------------------------------------------------

MAIN_SHA = "b" * 40
PR_SHA = "c" * 40
STALE_SHA = "d" * 40
MANIFEST = {
    "main": MAIN_SHA,
    "prs": {"4414": {"state": "open", "merged": False,
                      "head": {"sha": PR_SHA}}},
}
SYMBOLS = {"scripts/pkg/selector.py": {"_match_candidate", "_select"}}


def snippet(body: str) -> OverlayModel:
    return parse_c4("model {\n" + body + "\n}\n")


GOOD = snippet(f'''
  v09_match = method "_match_candidate" {{
    #source_defined
    description "Main selector matcher."
    link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
  }}
  v09_abstain = state "Abstention" {{
    #source_defined
    description "No ranked candidate abstains."
    link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L20 "src"
  }}
  v09_match -> v09_abstain "SOURCE-DEFINED: no match abstains" {{
    #source_defined
    link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
  }}
''')
GOOD_LEDGER = "| `v09_match` → `v09_abstain` — SOURCE-DEFINED | x | y | z |\n"


# ---------------------------------------------------------------------------
# 1. Wrong-commit / nonexistent-symbol source links
# ---------------------------------------------------------------------------

class TestWrongCommitOrNonexistentSymbolLinks(unittest.TestCase):
    def test_good_links_pass(self):
        self.assertEqual(check_link_commits(GOOD, MANIFEST), [])
        self.assertEqual(check_symbol_mentions(GOOD, SYMBOLS), [])

    def test_link_to_unmanifested_commit_fails(self):
        bad = snippet(f'''
          v09_match = method "_match_candidate" {{
            #source_defined
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/{STALE_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_link_commits(bad, MANIFEST)}
        self.assertIn("wrong-commit-link", rules)

    def test_unpinned_blob_link_fails(self):
        bad = snippet('''
          v09_match = method "_match_candidate" {
            #source_defined
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/main/scripts/pkg/selector.py#L10 "src"
          }''')
        rules = {f.rule for f in check_link_commits(bad, MANIFEST)}
        self.assertIn("unpinned-link", rules)

    def test_nonexistent_symbol_fails(self):
        bad = snippet(f'''
          v09_ghost = method "_invented_matcher" {{
            #source_defined
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_symbol_mentions(bad, SYMBOLS)}
        self.assertIn("nonexistent-symbol", rules)


# ---------------------------------------------------------------------------
# 2. Invented relationships
# ---------------------------------------------------------------------------

class TestInventedRelationships(unittest.TestCase):
    def test_grounded_relation_passes(self):
        self.assertEqual(check_relations_grounded(GOOD, GOOD_LEDGER), [])

    def test_relation_to_undeclared_endpoint_fails(self):
        bad = snippet(f'''
          v09_match = method "_match_candidate" {{
            #source_defined
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          v09_match -> v09_nowhere "SOURCE-DEFINED: calls ghost" {{
            #source_defined
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_relations_grounded(bad, "")}
        self.assertIn("invented-relationship", rules)

    def test_relation_without_evidence_class_or_ledger_row_fails(self):
        bad = snippet(f'''
          a_one = state "One" {{
            #source_defined
            description "x"
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          a_two = state "Two" {{
            #source_defined
            description "x"
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          a_one -> a_two "calls somehow" {{
            #source_defined
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_relations_grounded(bad, GOOD_LEDGER)}
        self.assertIn("invented-relationship", rules)
        self.assertIn("unledgered-relationship", rules)


# ---------------------------------------------------------------------------
# 3. Duplicate component identities
# ---------------------------------------------------------------------------

class TestDuplicateComponentIdentities(unittest.TestCase):
    def test_unique_identities_pass(self):
        self.assertEqual(check_duplicate_identities(GOOD), [])

    def test_duplicate_element_id_fails(self):
        bad = snippet(f'''
          v09_match = method "_match_candidate" {{
            #source_defined
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          v09_match = method "_match_candidate" {{
            #candidate
            description "PR copy."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_duplicate_identities(bad)}
        self.assertIn("duplicate-element-id", rules)

    def test_same_title_two_ids_fails(self):
        bad = snippet(f'''
          v09_a = state "Abstention" {{
            #source_defined
            description "x"
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          v10_a = state "Abstention" {{
            #source_defined
            description "x"
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_duplicate_identities(bad)}
        self.assertIn("duplicate-component-identity", rules)


# ---------------------------------------------------------------------------
# 4. Stale PR-head bindings
# ---------------------------------------------------------------------------

class TestStalePrHeadBindings(unittest.TestCase):
    def test_current_head_binding_passes(self):
        good = snippet(f'''
          v10_entry = object "Catalog entry (#4414)" {{
            #candidate
            description "PR #4414 only."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}''')
        self.assertEqual(check_pr_head_bindings(good, MANIFEST), [])

    def test_superseded_head_binding_fails(self):
        bad = snippet(f'''
          v10_entry = object "Catalog entry (#4414)" {{
            #candidate
            description "PR #4414 only."
            link https://github.com/Blummer92/agent-os/blob/{STALE_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}''')
        rules = {f.rule for f in check_pr_head_bindings(bad, MANIFEST)}
        self.assertIn("stale-pr-head-binding", rules)

    def test_multi_pr_element_linking_each_claimed_head_passes(self):
        manifest = {"main": MAIN_SHA, "prs": {
            "4414": {"state": "open", "merged": False, "head": {"sha": PR_SHA}},
            "4115": {"state": "open", "merged": False, "head": {"sha": "e" * 40}},
        }}
        good = snippet(f'''
          v10_reviewed = scenario "Reviewed entries (#4115, #4414)" {{
            #candidate
            description "Entries across #4115 and #4414; none on main."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
            link https://github.com/Blummer92/agent-os/blob/{"e" * 40}/scripts/pkg/catalog.py#L9 "src"
          }}''')
        self.assertEqual(check_pr_head_bindings(good, manifest), [])
        missing_one = snippet(f'''
          v10_reviewed = scenario "Reviewed entries (#4115, #4414)" {{
            #candidate
            description "Entries across #4115 and #4414; none on main."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}''')
        rules = {f.rule for f in check_pr_head_bindings(missing_one, manifest)}
        self.assertIn("stale-pr-head-binding", rules)


# ---------------------------------------------------------------------------
# 5. PROPOSED presented as production-verified
# ---------------------------------------------------------------------------

class TestProposedPresentedAsProductionVerified(unittest.TestCase):
    def test_proposed_labelled_as_proposed_passes(self):
        good = snippet(f'''
          v09_f2 = scenario "PROPOSED: mechanism qualification" {{
            #proposed
            description "Not ratified; authorizes nothing."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/docs/proposal.md#L1 "src"
          }}''')
        self.assertEqual(check_proposed_not_production(good), [])

    def test_proposed_claiming_production_fails(self):
        bad = snippet(f'''
          v09_f2 = scenario "PROPOSED: mechanism qualification" {{
            #proposed
            description "Production-verified relevance decision."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/docs/proposal.md#L1 "src"
          }}''')
        rules = {f.rule for f in check_proposed_not_production(bad)}
        self.assertIn("proposed-as-production", rules)


# ---------------------------------------------------------------------------
# 6. Unverified runtime evidence promoted to authority
# ---------------------------------------------------------------------------

class TestUnverifiedRuntimeEvidencePromoted(unittest.TestCase):
    def test_no_runtime_claims_passes_with_zero_receipts(self):
        self.assertEqual(check_runtime_evidence_authority(GOOD, set()), [])

    def test_runtime_verified_without_receipt_fails(self):
        bad = snippet(f'''
          v09_match = method "_match_candidate" {{
            #runtime_verified
            description "Main."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_runtime_evidence_authority(bad, set())}
        self.assertIn("unverified-runtime-authority", rules)
        # The same claim passes only with a named receipt subject.
        self.assertEqual(
            check_runtime_evidence_authority(bad, {"v09_match"}), [])

    def test_workflow_observed_ci_granting_authority_fails(self):
        bad = snippet(f'''
          v10_entry = object "Catalog entry (#4414)" {{
            #candidate
            description "PR #4414 only."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}
          v10_ci = checkpoint "CI" {{
            #workflow_observed
            description "Checks."
            link https://github.com/Blummer92/agent-os/pull/4414 "PR"
          }}
          v10_entry -> v10_ci "WORKFLOW-OBSERVED: green CI grants publication" {{
            #workflow_observed
            link https://github.com/Blummer92/agent-os/pull/4414 "PR"
          }}''')
        rules = {f.rule for f in check_runtime_evidence_authority(bad, set())}
        self.assertIn("workflow-promoted-to-authority", rules)


# ---------------------------------------------------------------------------
# 7. Broken source-to-PR comparisons
# ---------------------------------------------------------------------------

class TestBrokenSourceToPrComparisons(unittest.TestCase):
    def test_bound_comparison_passes(self):
        self.assertEqual(check_source_to_pr_comparisons(GOOD, MANIFEST), [])

    def test_open_pr_asserted_merged_fails(self):
        bad = snippet(f'''
          v10_entry = object "Catalog entry (#4414)" {{
            #candidate
            description "PR #4414."
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}
          v10_main = code "catalog.py (main)" {{
            #source_defined
            description "Main catalog."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/catalog.py#L1 "src"
          }}
          v10_entry -> v10_main "SOURCE-DEFINED: #4414 merged on main" {{
            #source_defined
            link https://github.com/Blummer92/agent-os/blob/{PR_SHA}/scripts/pkg/catalog.py#L5 "src"
          }}''')
        rules = {f.rule for f in check_source_to_pr_comparisons(bad, MANIFEST)}
        self.assertIn("broken-source-pr-comparison", rules)


# ---------------------------------------------------------------------------
# 8. Changed trust boundaries not identified in architecture diff
# ---------------------------------------------------------------------------

class TestChangedTrustBoundariesNotInDiff(unittest.TestCase):
    BEFORE = snippet(f'''
      v10_writer = method "_select" {{
        #source_defined
        description "Writer."
        link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
      }}
      v10_missing_authority = checkpoint "MISSING: merge grants NO authority" {{
        #missing
        description "Disconnected by design."
        link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/docs/route.md#L54 "src"
      }}''')

    def test_unchanged_boundary_passes(self):
        self.assertEqual(
            check_trust_boundary_diff(self.BEFORE, self.BEFORE, ""), [])

    def test_removed_missing_endpoint_without_diff_note_fails(self):
        after = snippet(f'''
          v10_writer = method "_select" {{
            #source_defined
            description "Writer."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}''')
        rules = {f.rule for f in check_trust_boundary_diff(self.BEFORE, after, "")}
        self.assertIn("trust-boundary-change-unidentified", rules)
        # Naming the change in the diff note satisfies the rule.
        self.assertEqual(check_trust_boundary_diff(
            self.BEFORE, after,
            "Removed v10_missing_authority: owner command now modelled."), [])

    def test_new_arrow_into_missing_endpoint_without_diff_note_fails(self):
        after = snippet(f'''
          v10_writer = method "_select" {{
            #source_defined
            description "Writer."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/scripts/pkg/selector.py#L10 "src"
          }}
          v10_missing_authority = checkpoint "MISSING: merge grants NO authority" {{
            #missing
            description "Disconnected by design."
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/docs/route.md#L54 "src"
          }}
          v10_writer -> v10_missing_authority "SOURCE-DEFINED: merge authorizes write" {{
            #source_defined
            link https://github.com/Blummer92/agent-os/blob/{MAIN_SHA}/docs/route.md#L54 "src"
          }}''')
        rules = {f.rule for f in check_trust_boundary_diff(self.BEFORE, after, "")}
        self.assertIn("trust-boundary-change-unidentified", rules)


# ---------------------------------------------------------------------------
# File-backed overlay checks (skip unless overlay dir is provided) and
# network checks (skip unless explicitly enabled by an authorized executor)
# ---------------------------------------------------------------------------

OVERLAY_DIR = os.environ.get(
    "AGENT_OS_ARCHITECTURE_OVERLAY_DIR",
    str(Path(__file__).resolve().parent.parent / "docs" / "architecture" / "overlay"),
)


@unittest.skipUnless(Path(OVERLAY_DIR).is_dir(), "overlay tree not present")
class TestOverlayFilesOnDisk(unittest.TestCase):
    """Run the validators over the real overlay fragments + pins manifest."""

    def test_overlay_fragments_satisfy_offline_rules(self):
        import json

        root = Path(OVERLAY_DIR)
        manifest = json.loads((root / "pins.json").read_text())
        combined = OverlayModel()
        for fragment in sorted((root / "model").glob("views-*.c4")):
            parsed = parse_c4(fragment.read_text())
            combined.duplicate_ids.extend(parsed.duplicate_ids)
            combined.duplicate_ids.extend(
                eid for eid in parsed.elements if eid in combined.elements)
            combined.elements.update(parsed.elements)
            combined.relations.extend(parsed.relations)
            combined.views.update(parsed.views)
        ledger = (root / "EVIDENCE-LEDGER.md").read_text()
        findings = (
            check_link_commits(combined, manifest)
            + check_relations_grounded(combined, ledger)
            + check_duplicate_identities(combined)
            + check_pr_head_bindings(combined, manifest)
            + check_proposed_not_production(combined)
            + check_runtime_evidence_authority(combined, set())
            + check_source_to_pr_comparisons(combined, manifest)
        )
        self.assertEqual(findings, [])


@unittest.skipUnless(
    os.environ.get("AGENT_OS_ARCHITECTURE_NETWORK_CHECKS") == "1",
    "network checks disabled; enable only with explicit authorization",
)
class TestOverlayNetworkChecks(unittest.TestCase):
    def test_blob_links_resolve_at_pinned_shas(self):
        self.skipTest("implement via GitHub MCP read tools, not raw HTTP, "
                      "when an authorized executor enables network checks")


if __name__ == "__main__":
    unittest.main()

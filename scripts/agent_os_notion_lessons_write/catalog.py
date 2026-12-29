"""Reviewed public working knowledge, never an authorization source.

Additional lessons require a deliberate repository change (a reviewed catalog
PR). Low-trust comments cannot supply content, properties, destinations, targets
or authorization booleans; they may only name a reviewed request id and, for an
update entry, bind the exact current revision of its reviewed target lesson.
"""
from collections.abc import Mapping
from types import MappingProxyType
import re

REQUEST_ID = "ckr6-execution-path-2026-10-05"
LL93_METADATA_REQUEST_ID = "ll-93-descriptive-metadata-2026-10-08"
LL87_GUARDRAIL_REQUEST_ID = "ll-87-guardrail-refinement-2026-10-10"
TEST_DETECTION_REQUEST_ID = "ll-new-test-detection-proof-2026-10-29"
MERGE_ACCEPTANCE_REQUEST_ID = "ll-new-merge-is-not-acceptance-2026-10-29"
LL10_FIXTURE_REQUEST_ID = "ll-10-single-fault-fixtures-2026-10-29"
LL18_METRIC_REQUEST_ID = "ll-18-metric-integrity-2026-10-29"
CONTINUATION_CONSUMER_REQUEST_ID = "continuation-live-consumer-2026-10-30"
CKR6_SELECTION_SUFFICIENCY_REQUEST_ID = "ckr6-selection-sufficiency-2026-11-18"
FIXTURE_RETIREMENT_PROOF_REQUEST_ID = "fixture-retirement-proof-2026-11-27"
SCANNER_FINDINGS_EXACT_SOURCE_REQUEST_ID = "scanner-findings-exact-source-2026-11-29"

# Narrative fields are required on every reviewed entry.
NARRATIVE_TYPES = MappingProxyType({
    "Lesson Learned": "title",
    "What Happened": "rich_text",
    "What To Do Next Time": "rich_text",
    "Guardrail": "rich_text",
})
# Owner decision D1 (#3417): reviewed entries MAY carry descriptive metadata.
# Descriptive metadata never activates a lesson.
# #3973: "Supporting Source Links" is a bounded curated corroborating-ref
# field (rich_text, one canonical ref per item, max five). It is writable
# ONLY through a reviewed catalog entry + the existing guarded writer with
# exact-revision binding; it never activates a lesson, never substitutes
# for the primary Source Link, and never changes Status / Surface Before
# Work? (both stay in PROTECTED_FIELDS).
SUPPORTING_CASES = "Supporting Cases"
SUPPORTING_SOURCE_LINKS = "Supporting Source Links"
MAX_SUPPORTING_REFS = 5
DESCRIPTIVE_TYPES = MappingProxyType({
    "Area": "select",
    "Learning Type": "select",
    "Applies To": "multi_select",
    "Source Link": "url",
    SUPPORTING_SOURCE_LINKS: "rich_text",
    SUPPORTING_CASES: "rich_text",
})
WRITABLE_TYPES = MappingProxyType({**NARRATIVE_TYPES, **DESCRIPTIVE_TYPES})
# Activation/readiness fields stay separately governed, per-action approved.
# No catalog entry may name them, and the writer never sends them.
PROTECTED_FIELDS = frozenset({"Status", "Surface Before Work?"})

MAX_TEXT = 512
MAX_APPLIES_TO = 8
SOURCE_LINK = re.compile(r"https://github\.com/Blummer92/agent-os/(?:issues|pull)/[1-9][0-9]{0,6}")
GOVERNANCE_PREFIXES = (
    "00_Governance/",
    "01_Shared_Standards/",
    "02_Agent_Overlays/",
    "04_Registry/",
    "08_Tooling/",
)
LESSON_ID = re.compile(r"LL-([1-9][0-9]{0,8})")


def _valid_supporting_ref(value: str) -> bool:
    """One canonical supporting ref: this repo's issue/PR, or a governance path."""
    return len(value) <= MAX_TEXT and (
        SOURCE_LINK.fullmatch(value) is not None or value.startswith(GOVERNANCE_PREFIXES)
    )

# No readiness, approval, audit, owner, provenance-authority, relation or schema
# field is admitted, even if the existing integration could technically write it.
# An update entry names its reviewed target Lesson ID; a create entry has none.
LESSONS = MappingProxyType({
    REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "CKR6 must run in the actual execution path",
            "What Happened": (
                "On 2026-10-05, the repository owner requested that the CKR6 lesson "
                "be saved. The GitHub-controlled Notion route could read working "
                "knowledge but had no authorized Lessons Learned write executor. "
                "Documenting CKR6 alone did not prove that live execution consumed it."
            ),
            "What To Do Next Time": (
                "Before substantial Agent OS work, follow request -> CKR6 materiality "
                "-> relevant Lessons Learned -> execution decision. After a failed "
                "repair, re-enter the canonical retry-specific CKR6 contract before "
                "forming another repair hypothesis. Verify the actual execution path."
            ),
            "Guardrail": (
                "Lessons remain advisory working knowledge. Current GitHub governance, "
                "authorization, code, tests and exact-head evidence remain authoritative. "
                "Never claim a lesson was persisted without canonical Notion readback."
            ),
        }),
    }),
    # #3418 Test G: reviewed narrative-only LL-87 update from CKR6 receipt 6096274166.
    # The owner must separately bind the live last_edited_time at execution.
    LL87_GUARDRAIL_REQUEST_ID: MappingProxyType({
        "target_lesson_id": "LL-87",
        "properties": MappingProxyType({
            "Guardrail": "If a PR description contains a GitHub closing keyword referencing an issue, merging may close that issue. When live acceptance remains, use a non-closing Part of reference and verify the PR description before merge.",
        }),
    }),
    # #3417/#3418 D1: descriptive classification for the existing LL-93 page.
    # Narrative is byte-identical to the canary entry; Status and Surface Before
    # Work? are deliberately absent, so executing this never activates LL-93.
    LL93_METADATA_REQUEST_ID: MappingProxyType({
        "target_lesson_id": "LL-93",
        "properties": MappingProxyType({
            "Area": "Governance",
            "Learning Type": "Mistake",
            "Applies To": ("Notion",),
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3305",
        }),
    }),
    # #3690: reviewed continuation integration lesson, proposal only until
    # an owner-issued one-time #3417 command and exact Notion readback.
    CONTINUATION_CONSUMER_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Connect continuation decisions to an actual host consumer before claiming automatic execution",
            "What Happened": (
                "Agent OS repaired continuation boundaries in merged PRs #2175 (Claude Stop hook), "
                "#2213 (MCP reachability), #2263 (false stall), #2494 (batch cursor), and "
                "#3670 (missing MCP payloads). Owner-reported Cloud Shell runs on "
                "2026-10-30 at main bb43fc08: 109 focused, 12 reconstructed, and "
                "30 MCP tests passed; QA did not independently reproduce those runs. "
                "Native host next-dispatch remains unverified. The approved five-tool "
                "chatgpt-governance profile excludes all continuation-named tools."
            ),
            "What To Do Next Time": (
                "Trace producer -> canonical payload -> registered MCP tool -> approved "
                "publication allowlist -> live host consumer -> next admitted dispatch -> "
                "exact receipt. Reuse existing driver, hooks and governed ingress; repair "
                "only the first proven disconnected boundary. Evaluate same-turn continuation "
                "and asynchronous post-stop re-entry as separate acceptance cases."
            ),
            "Guardrail": (
                "Registration, a green test, emitted agent_os_continuation or a successful "
                "same-turn read does not prove automatic host dispatch. Do not widen the "
                "five-tool allowlist without a separate owner decision or treat a Notion "
                "lesson as execution authority. Keep source/head, issue/PR lineage, "
                "currentness, bounded stops and no-duplicate-mutation checks explicit."
            ),
            "Area": "Governance",
            "Learning Type": "Mistake",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3690",
        }),
    }),
    # Full-database repair 2026-11-14: 61 reviewed update entries.
    # Each entry carries the verified Source Link + Supporting Source
    # Links (0-5 distinct canonical refs) from WRITE_BATCH_61.csv.
    # Execution requires, per row, the owner command
    # `/agent-os notion-write <request-id> <LL-n> <exact-last-edited-time>`
    # on an ordinary GitHub issue (#3417 route). No entry names Status,
    # Surface Before Work?, Usage Count, or Recurrence Count.
    "ll-4-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-4",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/361",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/372",),
        }),
    }),
    "ll-5-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-5",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1325",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1328",),
        }),
    }),
    "ll-6-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-6",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/370",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/662",),
        }),
    }),
    "ll-9-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-9",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/358",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/414",),
        }),
    }),
    "ll-10-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-10",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/1366",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1364",),
        }),
    }),
    "ll-12-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-12",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1365",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1395", "https://github.com/Blummer92/agent-os/pull/1400"),
        }),
    }),
    "ll-13-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-13",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/903",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1220", "https://github.com/Blummer92/agent-os/pull/1225"),
        }),
    }),
    "ll-14-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-14",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1331",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/2005",),
        }),
    }),
    "ll-15-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-15",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/1366",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1364",),
        }),
    }),
    "ll-16-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-16",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/1366",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1364",),
        }),
    }),
    "ll-17-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-17",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/254",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/492", "https://github.com/Blummer92/agent-os/pull/495"),
        }),
    }),
    "ll-18-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-18",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/376",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/688", "https://github.com/Blummer92/agent-os/pull/558"),
        }),
    }),
    "ll-19-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-19",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1274",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1277",),
        }),
    }),
    "ll-23-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-23",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1365",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1395", "https://github.com/Blummer92/agent-os/pull/1400"),
        }),
    }),
    "ll-24-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-24",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1201",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1339",),
        }),
    }),
    "ll-25-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-25",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/723",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/728",),
        }),
    }),
    "ll-27-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-27",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/332",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/225",),
        }),
    }),
    "ll-30-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-30",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/307",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/316",),
        }),
    }),
    "ll-31-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-31",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1718",
        }),
    }),
    "ll-32-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-32",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1269",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1290",),
        }),
    }),
    "ll-33-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-33",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/358",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/414",),
        }),
    }),
    "ll-34-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-34",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1269",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1290", "https://github.com/Blummer92/agent-os/pull/2961"),
        }),
    }),
    "ll-35-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-35",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1269",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1290",),
        }),
    }),
    "ll-36-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-36",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1364",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1366",),
        }),
    }),
    "ll-37-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-37",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1364",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1366",),
        }),
    }),
    "ll-38-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-38",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1364",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1366",),
        }),
    }),
    "ll-40-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-40",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1364",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1366",),
        }),
    }),
    "ll-42-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-42",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1232",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1250",),
        }),
    }),
    "ll-45-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-45",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1232",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1250",),
        }),
    }),
    "ll-46-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-46",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/804",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/812",),
        }),
    }),
    "ll-47-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-47",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/357",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/405", "https://github.com/Blummer92/agent-os/pull/408"),
        }),
    }),
    "ll-48-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-48",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/357",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/405", "https://github.com/Blummer92/agent-os/pull/408"),
        }),
    }),
    "ll-49-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-49",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/538",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/539", "https://github.com/Blummer92/agent-os/pull/540"),
        }),
    }),
    "ll-50-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-50",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1138",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1350",),
        }),
    }),
    "ll-51-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-51",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1362",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1526", "https://github.com/Blummer92/agent-os/pull/1989"),
        }),
    }),
    "ll-52-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-52",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1614",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1615", "https://github.com/Blummer92/agent-os/pull/2409"),
        }),
    }),
    "ll-54-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-54",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1614",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1615", "https://github.com/Blummer92/agent-os/pull/2409"),
        }),
    }),
    "ll-55-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-55",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1602",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1635", "https://github.com/Blummer92/agent-os/pull/1725"),
        }),
    }),
    "ll-56-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-56",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1621",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1623",),
        }),
    }),
    "ll-57-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-57",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1608",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1609", "https://github.com/Blummer92/agent-os/pull/1633", "https://github.com/Blummer92/agent-os/pull/1662"),
        }),
    }),
    "ll-58-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-58",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1872",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1873",),
        }),
    }),
    "ll-61-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-61",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1865",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1866",),
        }),
    }),
    "ll-63-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-63",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1362",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1526", "https://github.com/Blummer92/agent-os/pull/1989"),
        }),
    }),
    "ll-64-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-64",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/2067",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/2080",),
        }),
    }),
    "ll-65-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-65",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1904",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1905",),
        }),
    }),
    "ll-66-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-66",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/229",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/230", "https://github.com/Blummer92/agent-os/pull/2961"),
        }),
    }),
    "ll-68-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-68",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1602",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1635", "https://github.com/Blummer92/agent-os/pull/1725"),
        }),
    }),
    "ll-69-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-69",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1985",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/2121", "https://github.com/Blummer92/agent-os/pull/2125", "https://github.com/Blummer92/agent-os/pull/2311"),
        }),
    }),
    "ll-72-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-72",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/2005",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1331",),
        }),
    }),
    "ll-73-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-73",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/2064",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/2077",),
        }),
    }),
    "ll-74-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-74",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/2220",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/2137", "https://github.com/Blummer92/agent-os/issues/2006"),
        }),
    }),
    "ll-75-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-75",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1362",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1526", "https://github.com/Blummer92/agent-os/pull/1989"),
        }),
    }),
    "ll-76-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-76",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1904",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1905",),
        }),
    }),
    "ll-79-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-79",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/229",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/230",),
        }),
    }),
    "ll-80-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-80",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1865",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/1866",),
        }),
    }),
    "ll-86-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-86",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3085",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/3312",),
        }),
    }),
    "ll-87-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-87",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3157",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/3164", "https://github.com/Blummer92/agent-os/pull/3161"),
        }),
    }),
    "ll-88-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-88",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3270",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/3271", "https://github.com/Blummer92/agent-os/pull/3267"),
        }),
    }),
    "ll-90-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-90",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/3303",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/3298",),
        }),
    }),
    "ll-91-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-91",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/3312",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/3085",),
        }),
    }),
    "ll-93-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-93",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3305",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/3358",),
        }),
    }),
    # Audit new repairs 2026-11-14 (D-A1--D-A4, NOT in the 61-row batch):
    # LL-21 primary #223; LL-62 primary #1251 + supporting #1873;
    # LL-82 primary #2220 + supporting #2230, #2093; LL-71 primary PR #1858
    # (D-A4 owner judgement call: candidate-grade primary) + supporting #1200.
    # LL-71's entry carries provenance only; the #3418 receipt recording
    # (D-A5/D-R1) is NOT included here and remains held out.
    "ll-21-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-21",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/223",
        }),
    }),
    "ll-62-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-62",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/1251",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1873",),
        }),
    }),
    "ll-82-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-82",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/issues/2220",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/2230", "https://github.com/Blummer92/agent-os/issues/2093"),
        }),
    }),
    "ll-71-source-and-supporting-2026-11-14": MappingProxyType({
        "target_lesson_id": "LL-71",
        "properties": MappingProxyType({
            "Source Link": "https://github.com/Blummer92/agent-os/pull/1858",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1200",),
        }),
    }),
    # #4026: reviewed CKR6 relevance finding, proposal only until an
    # owner-issued one-time #3417 command and exact Notion readback.
    # Status and Surface Before Work? are deliberately absent from this
    # entry, and the writer never sends fields the entry does not name.
    CKR6_SELECTION_SUFFICIENCY_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "A sufficient CKR6 result is not evidence of correct lesson selection",
            "What Happened": (
                "In a 2026-11-18 local controlled experiment against the current general discovery "
                "path on main 6fdb6be0, requests with exact capability 'testing' (142 and 472 "
                "characters) selected LL-10/18/21 while eligible LL-65 fell outside the five-identity "
                "bound among 35 tied generic matches; the same keyword also selected LL-65 for an "
                "unrelated packaging task inside the closed adversarial fixture. The general matcher "
                "never reads task_reference."
            ),
            "What To Do Next Time": (
                "Treat a sufficient CKR6 result as unverified selection: compare the selected lesson "
                "identities against the task's expectation before relying on them. If a known-relevant "
                "lesson is absent, prepare a controlled capability-keyword or known-reference "
                "comparison; run it hosted only with separate authorization. Do not force a capability "
                "keyword as a standing fix."
            ),
            "Guardrail": (
                "Never infer correct selection from a sufficient status. Repair requires reviewed CKR2 "
                "contextual relevance ahead of the ranking bound, not global keyword injection, forced "
                "lesson selection, or larger budgets."
            ),
            "Area": "Governance",
            "Learning Type": "Mistake",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/4026",
            "Supporting Source Links": (
                "https://github.com/Blummer92/agent-os/issues/520",
                "08_Tooling/agent-memory-context-manager/src/agent_memory_context_manager/coding_knowledge_selection.py",
            ),
        }),
    }),
    # #4026: reviewed tie-coverage candidate; creation requires a separate owner command.
    "ckr2-explicit-library-tie-coverage": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "Never promote a lower relevance bucket or bypass provenance to gain coverage. Keep the existing candidate and selection limits. If reordering changes which lesson IDs make the cutoff, replay the original shortlist in its original order. Keep any prior refusal unless missing required-library coverage was the only reason.",
            "Learning Type": "Testing lesson",
            "Lesson Learned": "Preserve explicitly requested library coverage within lesson-ranking ties",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/4026",
            "What Happened": "Several tied lessons for one requested library can fill a bounded shortlist and displace the only equally relevant lesson for another requested library. Diagnosis: Selecting by tie order alone ignores distinct explicit-library coverage before the shortlist is cut.",
            "What To Do Next Time": "Within the same relevance bucket, preserve the widest coverage of explicitly requested libraries before truncating. Keep the existing deterministic order when coverage is equal.",
            "Area": "Governance",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/pull/4097",),
        }),
    }),
    # #4026: reviewed reversed-instruction matcher-test candidate; creation requires a separate owner command.
    "ckr2-reversed-instruction-lexical-match": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "A keyword hit is not evidence that guidance recommends the right action. Keep provenance, eligibility and write authority separate from relevance.",
            "Learning Type": "QA feedback",
            "Lesson Learned": "Test the opposite instruction when qualifying lexical lesson matches",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4114",
            "What Happened": "The Notion executor matcher accepted guidance that marked dispatch complete despite an error, or handled the error after completion. Three native selector cases and one writer-qualification case failed with the old predicate. The repaired predicate passed focused CI. Diagnosis: Independent failure and completion keywords showed topic overlap but did not establish the direction or order of the recommended action.",
            "What To Do Next Time": "Pair a real positive with hard negatives that keep the same topic words but reverse the action or ordering. Assert that the reversed advice does not earn a contextual match or pass writer qualification.",
            "Area": "Governance",
            "Supporting Source Links": (
                "https://github.com/Blummer92/agent-os/issues/4026",
                "https://github.com/Blummer92/agent-os/pull/4115",
            ),
        }),
    }),
    # Draft from PR #4144; Instinct checked the live catalog for duplicates.
    FIXTURE_RETIREMENT_PROOF_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "Never treat a green mutant as retirement evidence if the transform was not applied, the dependency remains importable, or the selected tests changed.",
            "Learning Type": "QA feedback",
            "Lesson Learned": "Prove fixture removal before counting a green deletion test",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4144",
            "What Happened": "A deletion test passed because one edit missed its target and PYTHONPATH could still supply omitted helpers. In isolation, all five verified removals failed. Diagnosis: The removal and import isolation were not verified.",
            "What To Do Next Time": "Read back the intended removal, run in disposable isolated imports without the original checkout on PYTHONPATH, compare exact collected test IDs and run a control that must fail.",
            "Area": "Testing",
        }),
    }),
    # #4174: reviewed CKR6 candidate; creation requires a separate owner command.
    SCANNER_FINDINGS_EXACT_SOURCE_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "Keep rejected rows with their reason and verified coordinates. Never treat an incomplete scanner report as clean, and never use a green aggregate as proof that an advisory report is valid.",
            "Learning Type": "QA feedback",
            "Lesson Learned": "Verify scanner findings against exact source, even when the tool completes",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4174",
            "What Happened": "jscpd 4.0.5 scanned the same 165 committed files in mild and strict modes. The validator rejected 16 of 55 mild rows and 25 of 111 strict rows. Rejected rows included unequal in-range spans, not just impossible coordinates. Both advisory reports were incomplete despite a passing aggregate.",
            "What To Do Next Time": "Compare scanner modes or versions on identical pinned inputs. Verify both spans against the exact source blobs, interpret reported lengths according to the scanner version's convention, and count impossible coordinates separately from unequal but in-range spans.",
            "Area": "Testing",
        }),
    }),
    # CKR result https://github.com/Blummer92/agent-os/pull/4202#issuecomment-7369127101.
    # Catalog review covers these exact fields. The writer checks live duplicates.
    "ckr-4202-copy-versus-rename-scope": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Test copies separately from renames when comparing changed-file scope",
            "What Happened": "Review on PR #4202 found that projecting both paths for a copied file counted an unchanged source. Git without rename detection counts only the copy destination. The pinned copy and rename tests distinguish the cases.",
            "What To Do Next Time": "When comparing provider file rows with Git’s changed-path set, test a rename and a copy whose source is unchanged. Include both rename endpoints, but only the copy destination. Reuse the existing rename-only rule.",
            "Guardrail": "Keep exact-set comparison; never widen approved scope to hide a projection mismatch. This does not apply to display-only file history.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4202",
            SUPPORTING_CASES: "Compare provider copy and rename rows with Git changed paths; Do not apply to display-only file history",
            SUPPORTING_SOURCE_LINKS: ("https://github.com/Blummer92/agent-os/issues/4056",),
        }),
    }),
    # V5.7 (#4026): reviewed applicability entries, 2026-12-09/10.
    # Each entry names only fields verified against live Notion rows,
    # canonical GitHub source evidence, and production
    # evaluate_applicability probes. Catalog entries authorize content
    # only; a Notion write still needs a separate owner
    # `/agent-os notion-write` command binding the fresh revision.
    # Excluded from this batch (see QA report): LL-39, LL-65
    # (cannot select as worded), LL-70, LL-78, LL-85 (cross-draft
    # false-positive family, owner adjudication required), LL-124
    # (selection contradicted by unchanged What To Do), LL-111,
    # LL-114 (writer-invalid over-limit fields).
    "v57-ll-004-20261209": MappingProxyType({
        "target_lesson_id": "LL-4",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a merge conclusion depends on validation evidence for an exact head; Do not apply to a green historical run, an earlier commit, or a partially accessible validation result",
        }),
    }),
    "v57-ll-005-20261209": MappingProxyType({
        "target_lesson_id": "LL-5",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when GitHub merge readiness is claimed from Cloud Build or other runtime validation success; Do not apply to Cloud Build success used only as supplemental validation",
        }),
    }),
    "v57-ll-006-20261209": MappingProxyType({
        "target_lesson_id": "LL-6",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deterministic focused tests can be selected for changed paths before aggregate validation; Do not apply when focused selection is ambiguous and canonical policy requires aggregate fallback",
        }),
    }),
    "v57-ll-015-20261209": MappingProxyType({
        "target_lesson_id": "LL-15",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when new issue work could duplicate an existing parser, validator, adapter, retrieval path, or orchestration model; Do not apply when a genuinely independent capability is proven",
        }),
    }),
    "v57-ll-024-20261209": MappingProxyType({
        "target_lesson_id": "LL-24",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a historical blocker remains after its prerequisite has merged or closed; Do not apply when the prerequisite is still open and the blocker text remains current",
        }),
    }),
    "v57-ll-025-20261209": MappingProxyType({
        "target_lesson_id": "LL-25",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a package or module registry change requires a version bump under version policy; Do not apply to an additive change where the version deliberately stays unchanged",
        }),
    }),
    "v57-ll-027-20261209": MappingProxyType({
        "target_lesson_id": "LL-27",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when several issues are sequenced together for concurrent execution; Do not apply to a single active implementation package with no composed batch",
        }),
    }),
    "v57-ll-031-20261209": MappingProxyType({
        "target_lesson_id": "LL-31",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an execution surface is selected before its checkout, local Git, authentication, network access, dependency installation, tests, and runtime inspection are verified; Do not apply to deciding whether the repository issue itself is defective",
        }),
    }),
    "v57-ll-032-20261209": MappingProxyType({
        "target_lesson_id": "LL-32",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when parsing an explicit owner/repository#number reference or a cross-repository URL target; Do not apply to a reference naming only the local repository with no cross-repository target",
        }),
    }),
    "v57-ll-034-20261209": MappingProxyType({
        "target_lesson_id": "LL-34",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when issue-shaped text appears in code blocks, quotations, copied checklists, release notes, or template examples; Do not apply to an actual supported closing instruction in the PR body",
        }),
    }),
    "v57-ll-035-20261209": MappingProxyType({
        "target_lesson_id": "LL-35",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an authoritative-looking phrase uses vocabulary, a location, or a reference form outside the owning external contract; Do not apply to a linkage form GitHub really honors as authoritative",
        }),
    }),
    "v57-ll-036-20261209": MappingProxyType({
        "target_lesson_id": "LL-36",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether secondary working knowledge or lesson prose may supply authority for coding behavior that GitHub contracts govern",
        }),
    }),
    "v57-ll-037-20261209": MappingProxyType({
        "target_lesson_id": "LL-37",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when retrieved or enriched coding knowledge must preserve source provenance, authority class, freshness, access constraints, and revision history",
        }),
    }),
    "v57-ll-038-20261209": MappingProxyType({
        "target_lesson_id": "LL-38",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when retrieved secondary guidance is stale or conflicts with another record during retrieval or lesson maintenance; Do not apply to consolidating guidance when bounded evidence proves compatibility",
        }),
    }),
    "v57-ll-040-20261209": MappingProxyType({
        "target_lesson_id": "LL-40",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when choosing how much secondary coding guidance to load into a task context packet or a lesson maintenance operation under fixed evidence budgets",
        }),
    }),
    "v57-ll-041-20261209": MappingProxyType({
        "target_lesson_id": "LL-41",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether to remove or thin authoritative coding documentation from the default context in favour of retrieval; Do not apply after a measured no-regression retrieval-quality gate has passed",
        }),
    }),
    "v57-ll-042-20261209": MappingProxyType({
        "target_lesson_id": "LL-42",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether an older in-flight validation build may be cancelled after a newer head became observable; Do not apply to cancelling a build only because it is old or a newer build exists",
        }),
    }),
    "v57-ll-043-20261209": MappingProxyType({
        "target_lesson_id": "LL-43",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply before spending implementation or CI work on any refactor whose main payoff is less code or less repetition, such as folding scheduler test callers into a shared helper; for shortening names or methods, also apply LL-60",
        }),
    }),
    "v57-ll-044-20261209": MappingProxyType({
        "target_lesson_id": "LL-44",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an immutable baseline validation is red before a planned refactor branch or feature change; Do not apply when the baseline is green and a failure first appears after the planned change",
        }),
    }),
    "v57-ll-045-20261209": MappingProxyType({
        "target_lesson_id": "LL-45",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a cancellation request has been made and execution authority or leases must be held until canonical termination evidence is observed",
        }),
    }),
    "v57-ll-046-20261209": MappingProxyType({
        "target_lesson_id": "LL-46",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a provider invocation returns too little evidence to prove whether an external side effect occurred",
        }),
    }),
    "v57-ll-047-20261209": MappingProxyType({
        "target_lesson_id": "LL-47",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a compatibility or migration layer handles governed fields, relationship types, or provenance it cannot interpret",
        }),
    }),
    "v57-ll-048-20261209": MappingProxyType({
        "target_lesson_id": "LL-48",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when versioned Agent OS contracts arrive with a missing, malformed, newer, or unsupported version; Do not apply to a contract version inside an explicitly supported compatibility range",
        }),
    }),
    "v57-ll-049-20261209": MappingProxyType({
        "target_lesson_id": "LL-49",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an evidence-backed compatibility fix fails to resolve a live failure or exposes a new integration gap; Do not apply when the first evidence-backed fix resolves the live failure",
        }),
    }),
    "v57-ll-050-20261209": MappingProxyType({
        "target_lesson_id": "LL-50",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a Python task materially needs property-based invariant generation, strategy design, shrinking, or Hypothesis-specific debugging; Do not apply to exact deterministic regression checks, package or version assertions, or questions current code and tests already answer",
        }),
    }),
    "v57-ll-052-20261209": MappingProxyType({
        "target_lesson_id": "LL-52",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when one diagnostic surface returns insufficient output during red CI diagnosis and alternate canonical evidence routes remain; Do not apply after bounded authorized alternatives are exhausted and a blocker is proven",
        }),
    }),
    "v57-ll-053-20261209": MappingProxyType({
        "target_lesson_id": "LL-53",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when exact-head red CI status, run identity, and failed job identity are known but the first actionable failing assertion or error has not yet been extracted; Do not apply once the first actionable failing assertion or error has been obtained",
        }),
    }),
    "v57-ll-054-20261209": MappingProxyType({
        "target_lesson_id": "LL-54",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a diagnostic read is insufficient and the agent is considering asking the repository owner to supply evidence; Do not apply when the required evidence is not internally discoverable through any authorized route",
        }),
    }),
    "v57-ll-055-20261209": MappingProxyType({
        "target_lesson_id": "LL-55",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when aggregate validation is red and the provenance of the failure relative to the PR diff and current main has not yet been classified",
        }),
    }),
    "v57-ll-056-20261209": MappingProxyType({
        "target_lesson_id": "LL-56",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a newly observed side defect is recorded or hardened during an unfinished authorized mission; Do not apply when a genuine blocker stops the original mission",
        }),
    }),
    "v57-ll-057-20261209": MappingProxyType({
        "target_lesson_id": "LL-57",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a tool, schema, runner, or execution route is successfully discovered during an unfinished authorized mission; Do not apply when no capable authorized route exists and an explicit blocker is returned",
        }),
    }),
    "v57-ll-058-20261209": MappingProxyType({
        "target_lesson_id": "LL-58",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an in-scope failure has been diagnosed and the authorized issue or PR work is still repairable in the same run; Do not apply to a failure outside the authorized issue or PR scope",
        }),
    }),
    "v57-ll-059-20261209": MappingProxyType({
        "target_lesson_id": "LL-59",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a numbered reference must be resolved before implementation, refresh, review, or merge work; Do not apply to resolving a number from cached summaries or prior chat wording",
        }),
    }),
    "v57-ll-060-20261209": MappingProxyType({
        "target_lesson_id": "LL-60",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when shortening long function or method names, decomposing long methods, or extracting a shared shorthand for repeated verbose call patterns; run LL-43's value gate first, then use these naming and method-size measures",
        }),
    }),
    "v57-ll-061-20261209": MappingProxyType({
        "target_lesson_id": "LL-61",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a stale or diverged PR reports mergeable as false and refresh safety has not yet been proven; Do not apply when deterministic reconciliation proves a genuine git conflict",
        }),
    }),
    "v57-ll-062-20261209": MappingProxyType({
        "target_lesson_id": "LL-62",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a repair attempt fails or pauses and the existing issue or PR branch, head, and validation evidence remain; Do not apply when the existing lineage is proven unusable or a restart is explicitly requested",
        }),
    }),
    "v57-ll-063-20261209": MappingProxyType({
        "target_lesson_id": "LL-63",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply before forming the first implementation or repair hypothesis, when relevant Lessons Learned have not yet been consulted; after a failed attempt, use LL-51 instead",
        }),
    }),
    "v57-ll-064-20261209": MappingProxyType({
        "target_lesson_id": "LL-64",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when the user asks to complete a handoff or finish a task and the next authorized state transition has not yet been executed",
        }),
    }),
    "v57-ll-066-20261209": MappingProxyType({
        "target_lesson_id": "LL-66",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when resolving the linked issue for a PR from explicit GitHub closing keywords; Do not apply to bare issue references without an explicit closing keyword",
        }),
    }),
    "v57-ll-067-20261209": MappingProxyType({
        "target_lesson_id": "LL-67",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when the user says work on a ready issue and the run must proceed within the governed scope without redundant approval",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/1872",),
        }),
    }),
    "v57-ll-068-20261209": MappingProxyType({
        "target_lesson_id": "LL-68",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when aggregate validation fails in a package outside a PR diff; Do not apply to a failing check inside the PR diff",
        }),
    }),
    "v57-ll-069-20261209": MappingProxyType({
        "target_lesson_id": "LL-69",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when finishing an implementation or review run, including a run that ends at a tooling failure or partial diagnosis",
        }),
    }),
    "v57-ll-071-20261209": MappingProxyType({
        "target_lesson_id": "LL-71",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when an unintended GitHub review or comment was posted and the platform offers no supported dismissal or reversal for that artifact; Do not apply to an accidental write that has a clearly supported and authorized reversal",
        }),
    }),
    "v57-ll-073-20261209": MappingProxyType({
        "target_lesson_id": "LL-73",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a bounded request asks for work on a fixed number of existing bugs and the live open bug backlog has not yet been reconciled; Do not apply when the user explicitly asks for new bug discovery or the reconciled eligible pool is insufficient",
        }),
    }),
    "v57-ll-076-20261209": MappingProxyType({
        "target_lesson_id": "LL-76",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether to reuse validation evidence for the current PR head or rerun validation after the head changed; Do not apply to validation evidence from an older head or to a rerun with no reason when exact-head evidence is still valid",
        }),
    }),
    "v57-ll-077-20261209": MappingProxyType({
        "target_lesson_id": "LL-77",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when CI failures appear after migration and stale branch-protection check names or missing Cloud Build status reporting may explain them; Do not apply when evidence identifies a defect in the workflow code itself",
        }),
    }),
    "v57-ll-079-20261209": MappingProxyType({
        "target_lesson_id": "LL-79",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when automatically resolving a linked issue from PR prose that contains bare issue references alongside explicit closing keywords; Do not apply when exactly one unique target is introduced by a documented explicit closing keyword",
        }),
    }),
    "v57-ll-080-20261209": MappingProxyType({
        "target_lesson_id": "LL-80",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a stale or diverged PR reports mergeable=false during refresh or reconciliation before any genuine conflict is shown; Do not apply when deterministic reconciliation shows a genuine merge conflict",
        }),
    }),
    "v57-ll-081-20261209": MappingProxyType({
        "target_lesson_id": "LL-81",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply at the end of a mission when incrementing Usage Count for Lessons Learned records materially applied under verified deduplicated execution receipts; Do not apply to search-only candidates or repeated references to the same lesson within one mission",
        }),
    }),
    "v57-ll-082-20261209": MappingProxyType({
        "target_lesson_id": "LL-82",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when validating mission continuation across the native execution host boundary after a subordinate GitHub mutation; Do not apply when the only evidence is repository-side continuation metadata or a successful subordinate mutation",
        }),
    }),
    "v57-ll-084-20261209": MappingProxyType({
        "target_lesson_id": "LL-84",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a local environment cannot reach GitHub or run a required exact-head check and another governed reachable validation lane can run the same check; Do not apply to substituting stale evidence or Cloud Build evidence for fresh exact-final-head GitHub Actions aggregate validation",
        }),
    }),
    "v57-ll-086-20261209": MappingProxyType({
        "target_lesson_id": "LL-86",
        "properties": MappingProxyType({
            "Guardrail": "Do not delete legacy code on zero production consumers alone and do not retire code before each required behavior is mapped to a canonical live owner with regression evidence",
            "Supporting Cases": "Apply when retiring redundant architecture after mapping each required behavior to a canonical live owner; Do not apply when a required behavior has no canonical live owner or regression evidence",
        }),
    }),
    "v57-ll-087-20261209": MappingProxyType({
        "target_lesson_id": "LL-87",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when drafting PR prose that mentions closing an issue, including prose that negates closure; Do not apply when closure is intended and authorized and the closing reference is deliberate",
        }),
    }),
    "v57-ll-088-20261209": MappingProxyType({
        "target_lesson_id": "LL-88",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when designing admission for a main-health recovery lane for a new main regression with a bounded repair PR; Do not apply to recovery admission that would itself authorize merge, revert, closure, or workflow mutation",
        }),
    }),
    "v57-ll-089-20261209": MappingProxyType({
        "target_lesson_id": "LL-89",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when posting a trigger-command comment to dispatch an Agent OS run; Apply when an expected dispatched run never appears and the trigger comment contained extra prose",
        }),
    }),
    "v57-ll-090-20261209": MappingProxyType({
        "target_lesson_id": "LL-90",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a check fails shortly after another PR merges to main and current main may have advanced since the branch refresh; Do not apply when reproduction on current main is also unhealthy",
        }),
    }),
    "v57-ll-091-20261209": MappingProxyType({
        "target_lesson_id": "LL-91",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when the repository owner opens the primary PR for a change and an equivalent agent branch or duplicate PR would compete with it",
        }),
    }),
    "v57-ll-092-20261209": MappingProxyType({
        "target_lesson_id": "LL-92",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when resolving multiple independent campaign questions through read-only investigations with no code changes; Do not apply to a multi-part decision that requires code changes before the decision is recorded",
        }),
    }),
    "v57-ll-093-20261209": MappingProxyType({
        "target_lesson_id": "LL-93",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply before substantial Agent OS work when the execution path must follow request, CKR6 materiality, relevant Lessons Learned, then execution decision; Do not apply to documenting CKR6 alone as proof that live execution consumed a lesson",
        }),
    }),
    "v57-ll-094-20261209": MappingProxyType({
        "target_lesson_id": "LL-94",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a CKR6 result is sufficient and the selected lesson identities must be compared against the task expectation before being relied on; Do not apply to inferring correct selection from a sufficient CKR6 status alone",
        }),
    }),
    "v57-ll-095-20261209": MappingProxyType({
        "target_lesson_id": "LL-95",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when tied lessons for one requested library would fill a bounded shortlist and displace the only equally relevant lesson for another requested library; Do not apply when reordering would promote a lower relevance bucket or bypass provenance to gain coverage",
        }),
    }),
    "v57-ll-097-20261209": MappingProxyType({
        "target_lesson_id": "LL-97",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when qualifying lexical lesson matches for guidance that marks dispatch complete despite an error or handles the error after completion; Do not apply when failure and completion keywords merely overlap in topic without establishing action direction or order",
        }),
    }),
    "v57-ll-098-20261209": MappingProxyType({
        "target_lesson_id": "LL-98",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a CKR6 issue-comment result for an unmerged CKR2 relevance fix was produced by main code rather than the exact PR head; Do not apply to a CKR6 result produced by the exact PR head under test",
        }),
    }),
    "v57-ll-099-20261209": MappingProxyType({
        "target_lesson_id": "LL-99",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a pytest JUnit report declares more tests than serialized testcase records because unittest subtest outcomes were counted without distinct testcase records; Apply when pytest exits zero but a hosted gate refuses the JUnit report over a count mismatch",
        }),
    }),
    "v57-ll-100-20261209": MappingProxyType({
        "target_lesson_id": "LL-100",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a deletion or retirement test passes green but the removal and import isolation have not been verified by readback; Do not apply when isolated imports without the original checkout on PYTHONPATH prove each removal fails",
        }),
    }),
    "v57-ll-101-20261209": MappingProxyType({
        "target_lesson_id": "LL-101",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when the same pytest cases pass in both processes but pytest IDs differ because automatic ID labels used randomized fixture values; Apply when comparing exact JUnit IDs and outcomes across two fresh processes for cases with process-generated inputs",
        }),
    }),
    "v57-ll-103-20261209": MappingProxyType({
        "target_lesson_id": "LL-103",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when comparing file paths for lesson applicability and either path may be malformed, absolute, or outside repository-relative scope; Do not apply when both paths are already validated as repository-relative",
        }),
    }),
    "v57-ll-104-20261209": MappingProxyType({
        "target_lesson_id": "LL-104",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when disabled lesson identities fill a bounded shortlist and hide the only eligible lesson in either provider order; Do not apply to rescoring the pool or expanding the shortlist cap to surface an eligible lesson",
        }),
    }),
    "v57-ll-105-20261209": MappingProxyType({
        "target_lesson_id": "LL-105",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a synthetic MCP page result must be kept separate from live admission and authorization decisions; Do not apply to treating a successful synthetic result as proof of a live read or an authorization decision",
        }),
    }),
    "v57-ll-106-20261209": MappingProxyType({
        "target_lesson_id": "LL-106",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when testing whether a scanner exit code alone changes the result for a valid diagnostic payload; Do not apply to checking diagnostic message wording when the scanner exit code is unchanged",
        }),
    }),
    "v57-ll-107-20261209": MappingProxyType({
        "target_lesson_id": "LL-107",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when code reads a version-specific Python AST field on the oldest and newest supported Python versions; Do not apply to AST fields present with the same meaning on every supported Python version",
        }),
    }),
    "v57-ll-108-20261209": MappingProxyType({
        "target_lesson_id": "LL-108",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when splitting CI lanes changes how pytest collects tests in the real package layout; Do not apply to a passing sibling suite offered as proof that moved tests collected and ran",
        }),
    }),
    "v57-ll-109-20261209": MappingProxyType({
        "target_lesson_id": "LL-109",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when testing that a reviewed catalog entry still exists with its intended target and source; Do not apply to a generic suite pass that only proves entries still present are well formed",
        }),
    }),
    "v57-ll-118-20261209": MappingProxyType({
        "target_lesson_id": "LL-118",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when qualifying an advisory scanner by requiring a known match across verified inputs with a near miss control; Do not apply to accepting a complete empty report as proof of detection",
        }),
    }),
    "v57-ll-119-20261209": MappingProxyType({
        "target_lesson_id": "LL-119",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether to delete or consolidate a boundary fixture at an exact minimum input; Do not apply to deleting a boundary fixture when no mutant changes behavior only at that boundary",
        }),
    }),
    "v57-ll-123-20261209": MappingProxyType({
        "target_lesson_id": "LL-123",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when a validator changes a boundary for a specific outcome and distinguishes failure classifications; Don't apply to wording-only changes or checks that have no distinct structured failure outcomes.",
        }),
    }),
    "v57-ll-135-20261209": MappingProxyType({
        "target_lesson_id": "LL-135",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when deciding whether to skip work on the strength of a digest and a caller-supplied criterion verdict; Do not apply to treating a digest as proof of coverage or freshness when lineage and criterion evidence were not independently verified",
        }),
    }),
    "v57-ll-137-20261209": MappingProxyType({
        "target_lesson_id": "LL-137",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when verifying a CKR result read from the selected repository conversation for a request; Do not apply to satisfying a PR thread result with a result found only on the linked issue",
        }),
    }),
    # #3418 October 29 evidence campaign; reviewed proposals, inert until owner write.
    TEST_DETECTION_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "A passing or mapped test is not proof it detects the protected regression",
            "What Happened": "Oct 28-29 2026 mutation runs: M07 and M10 in parse_pr.py survived the 76-test #3506 file that exercised both functions; PR #3742 added 7 cases that kill each (3 failures). On main bb43fc08, removing timed_out, cancelled and action_required from validation-currentness failure conclusions, or letting the oldest duplicate check run win in merge applicability, still passed every collected test in tests/agent_os_issue_acceptance and tests/agent_os_remote_validation.",
            "What To Do Next Time": "For each guard you add or change, write a single-fault case that asserts its exact reason code. Then remove the guard and confirm that named test fails at the exact SHA; record mutant, SHA and killing test. Classify each mutant: killed, survived, downstream-guarded, or unverified. Treat coverage, static links and duplicate-looking tests as candidates; never delete one without comparing unique detection.",
            "Guardrail": "Test execution, coverage, static test links and green CI never prove detection. Call a guard protected only when a recorded test fails for its mutant at the exact SHA. A downstream safeguard does not close a gap at the producer boundary.",
            "Area": "Testing",
            "Learning Type": "Testing lesson",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3506",
        }),
    }),
    # #3418 October 29 evidence campaign; reviewed proposals, inert until owner write.
    MERGE_ACCEPTANCE_REQUEST_ID: MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "A merged PR with green CI is delivery evidence, not acceptance",
            "What Happened": "Oct 2026: PRs #3693, #3742, #3728, #3739, #3737, #3738 and #3723 merged with exact-head aggregate PASS while their issues stayed open for a live receipt, post-merge mutant rerun, closure canary or acceptance admission. Before PR #3708 (57cedc86, merged 2026-10-22), report-only Issue Acceptance jobs, e.g. on #3511, #3703, #3671 and #3658, logged 'Overall result: fail' then exited 0, so the check showed green while its verdict was FAIL.",
            "What To Do Next Time": "Track each acceptance criterion with its own evidence: code merged, exact-head CI, independent QA at the final head, post-merge or live execution, and authorized closure. Read the checker verdict, not the job colour; WARN and MANUAL_REVIEW exit 0 by design. Keep the issue open and name the missing evidence. An open issue alone does not mean the fix failed.",
            "Guardrail": "Never report an issue accepted or fixed because its PR merged or a report-only job is green. Each criterion without its own evidence stays NOT_VERIFIED.",
            "Area": "Governance",
            "Learning Type": "Mistake",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/3691",
        }),
    }),
    # #3418 October 29 evidence campaign; reviewed proposals, inert until owner write.
    LL10_FIXTURE_REQUEST_ID: MappingProxyType({
        "target_lesson_id": "LL-10",
        "properties": MappingProxyType({
            "What To Do Next Time": "Define the adversarial matrix before implementation and make ambiguity, contradictions, malformed or oversized inputs, distinct-but-similar cases, and no-change outcomes first-class fixtures. Treat the happy path as only one case in the contract. Give every guard one single-fault case that asserts its exact reason code, and cover each terminal value the code branches on, such as timed_out, cancelled and action_required.",
            "Guardrail": "Characterize current behavior and protect failure, ambiguity, boundedness, and no-side-effect paths with deterministic fixtures before changing automation behavior. Multi-fault cases and prefix-only assertions cannot show which guard fired, so they hide guard removal.",
        }),
    }),
    # #3418 October 29 evidence campaign; reviewed proposals, inert until owner write.
    LL18_METRIC_REQUEST_ID: MappingProxyType({
        "target_lesson_id": "LL-18",
        "properties": MappingProxyType({
            "What To Do Next Time": "Bind completeness to the requested scope, pagination state, repository identity, and exact revision. Require positive terminal pagination proof; incomplete, unknown, moved, or partial retrieval must remain explicit and fail closed/manual review. Before using a count or rate, check that the stated total equals its listed parts under one population definition and that the sample is representative.",
            "Guardrail": "One valid page is not a complete scan. Never promote partial or unknown pagination evidence to complete repository state. A total that disagrees with its parts, or mixes event types under one label, stays manual review and is not decision evidence.",
        }),
    }),
    # Reviewed, non-authorizing lesson candidates from consolidated #4115/#4117.
    "ckr2-selection-reason-caller-basis": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "Selection reporting is observational evidence, never admission, eligibility, or write authority. Missing reason registration must fail loudly in tests, not silently in handoff envelopes.",
            "Learning Type": "Testing lesson",
            "Lesson Learned": "When you add a lesson-matching rule, test what the caller actually sees",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4114",
            "What Happened": "PR #4114 added a verified contextual match reason to the lesson selector, but the basis classifier in the reporting layer was not updated, so a successful match was diagnosed as no-relevant-signal with relevance-miss counters attached. Independent QA caught the contradiction pre-merge; the fix registered the reason in the existing basis fallback and added selector-to-caller assertions in the same change.",
            "What To Do Next Time": "When adding or renaming a selection reason, register it in every diagnostics/reporting consumer in the same PR and extend the selector-to-caller regression test: a true match reports the right basis, an unrelated task still reports no signal, and an incomplete read stays not-evaluated.",
            "Area": "Governance",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/4026",),
        }),
    }),
    "ckr6-mutation-identity-executed-code": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Guardrail": "Do not credit a green mutant run as evidence of test adequacy unless the mutated code actually executed. Absent or mismatched import proof is INVALID, not PASS. Never mistake this local QA evidence for full mutation coverage or CKR6 admission.",
            "Learning Type": "QA feedback",
            "Lesson Learned": "Verify the executed code identity before trusting mutation-test results",
            "Source Link": "https://github.com/Blummer92/agent-os/issues/4026",
            "What Happened": "PR #4114 QA v1 ran three deliberately defective selector variants; all reported 58 passing tests. Its import check ran in a separate process, so the results did not prove which code pytest executed. QA v2 verified the mutant module path and SHA-256 inside pytest; all three mutants were caught (3, 7, and 6 failures). Diagnosis: A preflight import in one process does not bind a later pytest run to the same mutated source.",
            "What To Do Next Time": "In the actual pytest process, verify the loaded module path, source hash, and module identity before and after the test run. Include a known-fault control, preserve per-mutant logs, and distinguish killed, survived, and invalid outcomes.",
            "Area": "Testing",
            "Supporting Source Links": (
                "https://github.com/Blummer92/agent-os/pull/4114",
            ),
        }),
    }),

    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-workflow-owner-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Verify CI workflow ownership independently from its verifier checkout",
            "What Happened": "PR #4189 used a PR-defined workflow with a verifier checked out from main; the checkout did not prove the workflow itself was trusted.",
            "What To Do Next Time": "Verify the trigger and protected workflow revision separately from verifier/policy provenance, then authenticate the evidence-producing job.",
            "Guardrail": "A trusted checkout or green check alone cannot establish workflow or producer authority.",
            "Supporting Cases": "Applies to CI checks that claim protected authority; Do not apply to purely advisory checks.",
            "Area": "Governance",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-ca-by-descriptor-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Load custom TLS CA bytes from the trusted verified descriptor",
            "What Happened": "PR #4189 exposed unusable CA paths and replacement races. Validation and TLS construction could otherwise observe different files.",
            "What To Do Next Time": "Open and validate a private regular CA file once, construct TLS from its verified bytes, and test invalid and valid controls.",
            "Guardrail": "Path existence is not trust; keep hostname and certificate validation enabled.",
            "Supporting Cases": "Applies to custom operator-supplied TLS CA files; Do not apply to ordinary system CA trust.",
            "Area": "Governance",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-default-off-complete-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Keep default-off startup inert and validate complete mode-file contents",
            "What Happened": "The disabled gateway initially performed audit-related I/O, and a valid mode-file prefix with trailing bytes could be accepted.",
            "What To Do Next Time": "Prove startup with missing opt-in creates no transport or audit I/O; read past maximum mode-file length to reject trailing bytes.",
            "Guardrail": "A file-based switch may lower but never raise the authorized enforcement ceiling.",
            "Supporting Cases": "Applies to optional enforcement mode files; Do not apply to unrelated unprivileged feature flags.",
            "Area": "Governance",
            "Learning Type": "Mistake",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-journal-time-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Preserve uncertain journal claims with invalid recovery timestamps",
            "What Happened": "Missing, naive or future-dated journal and remote timestamps could crash reconciliation or adopt invalid receipts.",
            "What To Do Next Time": "Reject untrustworthy timestamps, preserve pending state, and prove a valid matching receipt is adopted only once after restart.",
            "Guardrail": "An invalid timestamp never grants permission to retry the write.",
            "Supporting Cases": "Applies to durable remote receipt reconciliation; Do not apply to memory-only tasks.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-journal-write-all-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Persist every byte of a journal or audit record before fsync",
            "What Happened": "A short os.write could leave truncated journal JSON or a partial audit line while the process treated fsync and atomic replacement as a successful claim.",
            "What To Do Next Time": "Loop until all bytes are written or fail; inject short writes and verify complete, parseable records from a fresh reader instance.",
            "Guardrail": "One successful low-level write call does not prove the record is complete.",
            "Supporting Cases": "Applies to low-level journal and audit persistence; Do not apply to storage interfaces with verified complete-write guarantees.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-fifo-before-check-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Open untrusted files nonblockingly before checking their type",
            "What Happened": "Opening substituted FIFO entries could hang journal recovery or the audit sink before the regular-file check ran.",
            "What To Do Next Time": "Use no-follow and nonblocking opens, then verify descriptor type, permissions and ownership. Exercise FIFO and link replacements.",
            "Guardrail": "A security check after a blocking open cannot protect against hostile special files.",
            "Supporting Cases": "Applies to private state directories with replaceable entries; Do not apply to immutable packaged resources.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-observer-nonblocking-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Keep diagnostic sinks outside gateway decision locks",
            "What Happened": "Independent QA reproduced slow or blocked logging delaying model invocations and unrelated callers through shared locks.",
            "What To Do Next Time": "Count decisions inline; enqueue bounded sanitized diagnostic records asynchronously and test a blocked sink.",
            "Guardrail": "Observability must not change the admission decision or indefinitely delay unrelated calls.",
            "Supporting Cases": "Applies to logging and metrics on an execution gateway; Do not apply to mandatory authorization logging.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-rpc-frame-size-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Enforce RPC frame limits even when a newline is already present",
            "What Happened": "The gateway RPC size check originally rejected oversized reads only if the line lacked a newline; a newline-terminated frame one byte over the limit passed parsing.",
            "What To Do Next Time": "Reject bytes above the bound regardless of the terminator; test exact-limit and over-limit newline-terminated controls.",
            "Guardrail": "Framing completeness must not override a worker trust-boundary byte limit.",
            "Supporting Cases": "Applies to line-delimited worker RPC; Do not apply to externally size-enforced framed protocols.",
            "Area": "Testing",
            "Learning Type": "Testing lesson",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-real-isolated-worker-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Exercise the real production worker isolation boundary",
            "What Happened": "End-to-end coverage used a plain test spawner and privileged tests used helpers, leaving the actual trusted host composition less directly tested.",
            "What To Do Next Time": "Drive TrustedCoderHost.spawn_worker on a capable host; record UID, forbidden network and filesystem access, and the single bound invoke.",
            "Guardrail": "Fake provider tests or skipped isolation witnesses cannot prove runtime isolation.",
            "Supporting Cases": "Applies to sandboxed coding-worker claims; Do not apply to ordinary test-only subprocesses.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Proposed from PR #4189. Not enrolled; Notion publication requires separate review.
    "ckr4189-recursive-input-20261217": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Convert recursive structured evidence into explicit finite refusals",
            "What Happened": "Recursive JSON and Mapping inputs escaped from config, journal, GitHub and guidance verification boundaries despite size limits.",
            "What To Do Next Time": "Map recursion at every independent reader to stable refusal codes; cover deeply nested bytes and recursive in-memory mappings.",
            "Guardrail": "Byte limits alone do not bound depth, and handling recursion in one reader does not protect another.",
            "Supporting Cases": "Applies to nested external or structured evidence; Do not apply to flat prevalidated scalar records.",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4189",
        }),
    }),
    # Dec 18 evidence intake (Test 6): LL-39 is Applied + Surface YES with
    # empty Supporting Cases, so it selects through the legacy generic
    # keyword fallback. These cases make applicability authoritative.
    "ckr6-ll39-supporting-cases-20261218": MappingProxyType({
        "target_lesson_id": "LL-39",
        "properties": MappingProxyType({
            "Supporting Cases": "Apply when retrieval returns no qualified lesson or fails and replacement guidance must not be invented; Do not apply when a verified record is present and only ranking order is disputed",
        }),
    }),
    # QA PR #4514 proposal; reviewed catalogue only. No publication or activation authority.
    "qa4514-optional-review-retirement-20261228": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "A missing optional lesson reviewer must not hold a completed coding assignment",
            "What Happened": "Independent QA on PR #4514 reproduced a finished, QA-attested assignment stuck in learning-pending when no lesson reviewer was configured. The unfinished assignment blocked the next authorized Scheduler task.",
            "What To Do Next Time": "Separate reviewer absent, reviewer configured and working, and reviewer configured but failing. If optional review is absent, stage a truthful held/no-publication outcome and retire the completed coding assignment. Keep configured failures held until fixed.",
            "Guardrail": "Never treat a missing optional reviewer as approval to publish. Never make a configured but broken reviewer silently optional. Assert both assignment retirement and admission of the next authorized task.",
            "Supporting Cases": "Apply when optional lesson review is not configured and a completed QA-attested assignment must retire; Do not apply when review is required by an owner policy or a configured reviewer is unavailable",
            "Area": "Governance",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4514",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/4516",),
        }),
    }),
    # QA PR #4514 proposal; reviewed catalogue only. No publication or activation authority.
    "qa4514-pr-evidence-provenance-20261228": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Pull-request-produced regression results cannot certify independently proven evidence",
            "What Happened": "Independent QA of PR #4514 planted and later rewrote a regression evidence directory under control of PR code. The suite accepted that evidence; a marker-only test was also accepted as proof.",
            "What To Do Next Time": "Keep automatic proof-to-publication disabled until a trusted recorder outside PR execution establishes exact task/head, test identity, collector success, observed base failure and head repair using an independently approved assertion. Test before- and after-collection forgery.",
            "Guardrail": "A marker, green test, checked folder, nominal collector call or artifact name is not independent evidence. Deny publication when evidence origin is mutable, incomplete or unverified; do not weaken the reviewer to improve throughput.",
            "Supporting Cases": "Apply when candidate learning is being justified by regression results collected in a PR-controlled job; Do not apply to independently authenticated trusted QA with complete source and runner provenance",
            "Area": "Testing",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4514",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/4516", "https://github.com/Blummer92/agent-os/pull/4515"),
        }),
    }),
    # QA PR #4514 proposal; reviewed catalogue only. No publication or activation authority.
    "qa4514-reviewer-identity-alias-20261228": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "Lesson reviewer independence requires canonical provider-model identity",
            "What Happened": "QA found that model aliases, capitalization, provider prefixes and whitespace could make a coding worker's own model appear to be an independent lesson reviewer.",
            "What To Do Next Time": "Normalize, validate and compare complete provider/model identifiers, backed by owner-controlled configuration. Test aliases, versions, capitalization and whitespace with positive and negative controls. When identity is ambiguous, do not certify review independence.",
            "Guardrail": "Display-name differences, stripped punctuation or separate credential strings alone do not prove different model identity. Never let reviewer identity normalization grant publishing or coding authority.",
            "Supporting Cases": "Apply when a lesson reviewer is required to be independent of the coding model; Do not apply to plain model display names with no reviewer independence requirement",
            "Area": "Governance",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4514",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/4516",),
        }),
    }),
    # QA PR #4514 proposal; reviewed catalogue only. No publication or activation authority.
    "qa4514-repair-explicit-disabled-gate-20261228": MappingProxyType({
        "target_lesson_id": None,
        "properties": MappingProxyType({
            "Lesson Learned": "An unconnected repair path needs an explicit deny guard, not presumed safety",
            "What Happened": "QA found CI REPAIR was unreachable through the shipped host but had no explicit safe-off switch or verified lesson lock. Later repair code added a refusal pending Slice 4 qualification.",
            "What To Do Next Time": "Install a direct fail-closed guard at each unfinished repair entry point and test direct invocation, not just absence of callers. Enable REPAIR only after exact CKR2/CKR6 admission, protected host isolation and a verified lesson lock.",
            "Guardrail": "Missing wiring is an implementation accident, not a security boundary. Do not start a worker, mutate files or issue an admitted repair receipt before the required protections are qualified.",
            "Supporting Cases": "Apply when repair or other high-authority execution is present in source but not fully qualified; Do not apply to a proven safe read-only diagnostic with no executable side effect",
            "Area": "Governance",
            "Learning Type": "QA feedback",
            "Source Link": "https://github.com/Blummer92/agent-os/pull/4514",
            "Supporting Source Links": ("https://github.com/Blummer92/agent-os/issues/4516",),
        }),
    }),
})


_CASE_EXCLUSION = re.compile(
    r"^(?:(?:do|must|should|shall) not|don't|never|not applicable|does not apply|excludes)\b",
    re.IGNORECASE,
)


def valid_supporting_cases(value: object) -> bool:
    """Bounded authored clauses, not links, notes, or property instructions."""
    if (type(value) is not str or not value or len(value) > MAX_TEXT
            or any(not ch.isprintable() for ch in value) or "://" in value):
        return False
    cases = tuple(case.strip() for case in value.split(";"))
    return (1 <= len(cases) <= 8 and all(re.search(r"[A-Za-z]", case) for case in cases)
            and len(set(map(str.casefold, cases))) == len(cases)
            and any(not _CASE_EXCLUSION.match(case) and ":" not in case for case in cases))


def _valid_value(name: str, value: object) -> bool:
    kind = WRITABLE_TYPES[name]
    if name == SUPPORTING_CASES:
        return valid_supporting_cases(value)
    if kind == "multi_select":
        # Validate element types before hashing to make even unhashable values
        # a finite reviewed-entry refusal rather than an unexpected TypeError.
        return (type(value) is tuple and 0 < len(value) <= MAX_APPLIES_TO
                and all(type(item) is str and item.strip() == item and 0 < len(item) <= 100
                        for item in value)
                and len(set(value)) == len(value))
    if name == SUPPORTING_SOURCE_LINKS:
        return (type(value) is tuple and 0 < len(value) <= MAX_SUPPORTING_REFS
                and all(type(item) is str and _valid_supporting_ref(item) for item in value)
                and len(set(value)) == len(value))
    if type(value) is not str or not value.strip() or len(value) > MAX_TEXT:
        return False
    if kind == "url":
        return SOURCE_LINK.fullmatch(value) is not None
    if kind == "select":
        return value.strip() == value and len(value) <= 100
    return True


def entry_values(properties: Mapping) -> dict:
    """JSON has no tuples: give each list field the type ``validate_entry`` requires."""
    return {name: tuple(value) if type(value) is list and (
                name == SUPPORTING_SOURCE_LINKS or WRITABLE_TYPES.get(name) == "multi_select") else value
            for name, value in properties.items()}


def validate_entry(entry: object) -> MappingProxyType:
    """Fail closed unless the entry is a finite reviewed narrative (+ metadata)."""
    if not hasattr(entry, "keys") or set(entry) != {"target_lesson_id", "properties"}:
        raise ValueError("reviewed-entry-shape-required")
    target = entry["target_lesson_id"]
    if target is not None and (type(target) is not str or not LESSON_ID.fullmatch(target)):
        raise ValueError("reviewed-target-lesson-id-invalid")
    values = entry["properties"]
    if not hasattr(values, "keys"):
        raise ValueError("reviewed-narrative-fields-required")
    names = set(values)
    if names & PROTECTED_FIELDS:
        raise ValueError("protected-activation-field-refused")
    # A create entry carries the full narrative; a reviewed update entry may
    # change any nonempty subset of writable fields of its target lesson.
    required = set(NARRATIVE_TYPES) if target is None else set()
    if not names or not required <= names or not names <= set(WRITABLE_TYPES):
        raise ValueError("reviewed-narrative-fields-required")
    if any(not _valid_value(name, value) for name, value in values.items()):
        raise ValueError("reviewed-field-value-invalid")
    return entry


def entry_for(request_id: str) -> MappingProxyType:
    entry = LESSONS.get(request_id)
    if entry is None:
        raise ValueError("reviewed-request-unknown")
    return validate_entry(entry)


def lesson_for(request_id: str):
    """Select reviewed public fields only; catalog edits require review."""
    return entry_for(request_id)["properties"]


def target_for(request_id: str) -> str | None:
    return entry_for(request_id)["target_lesson_id"]

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import LinkedIssueCandidate, LinkedIssueParseResult, LinkedIssueParseStatus

_SUPPORTED_KEYWORDS = r"close[sd]?|fix(?:e[sd])?|resolve[sd]?"
_CANONICAL_REPOSITORY = "blummer92/agent-os"
_REPOSITORY = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
_SHORT_TARGET = rf"(?:(?P<repository>{_REPOSITORY}))?#(?P<number>\d+)"
_URL_TARGET = rf"https://github\.com/(?P<url_repository>{_REPOSITORY})/issues/(?P<url_number>\d+)"
_TARGET = rf"(?P<target>(?:{_URL_TARGET}|{_SHORT_TARGET}))"

# Authoritative closing syntax is a standalone body directive, not a keyword
# substring embedded in prose. This keeps negation/examples/history from being
# promoted into issue authority while preserving GitHub closing-keyword forms.
EXPLICIT_LINK_RE = re.compile(rf"^[ \t]*(?P<keyword>{_SUPPORTED_KEYWORDS})(?:\s*:\s*|\s+){_TARGET}\b", re.IGNORECASE | re.MULTILINE)
UNSUPPORTED_LINK_RE = re.compile(rf"\b(?P<keyword>address(?:es|ed)?)(?:\s*:\s*|\s+){_TARGET}\b", re.IGNORECASE)
ISSUE_REFERENCE_RE = re.compile(rf"(?<![A-Za-z0-9_.-]){_TARGET}\b")
_AUTHORITATIVE_PREFIX_RE = re.compile(rf"\b(?P<keyword>{_SUPPORTED_KEYWORDS}|address(?:es|ed)?)\b[^#\n]{{0,80}}$", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`+[^`\n]*?`+")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
# Explicit non-closing linkage declaration (#3506). A standalone body line such as
# `Non-closing: #3372, #3281` declares that every bare issue reference in the PR is
# intentionally non-closing. It is only honored when no closing reference exists
# anywhere (the #3157 GitHub-effective detector still runs); it never resolves an
# issue_number and therefore cannot grant closure authority.
_NON_CLOSING_DIRECTIVE_RE = re.compile(
    r"^[ \t]*non-closing[ \t]*:[ \t]*(?P<targets>#?\d+(?:[ \t]*,[ \t]*#?\d+)*)[ \t]*\.?[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)
_NON_CLOSING_TARGET_RE = re.compile(r"#?(\d+)")

REQUIRED_PR_FIELDS = ["linked issue", "summary", "files changed", "tests run", "docs updated", "unresolved blockers", "handoff recommendations", "remaining risks"]


def _extract_non_closing_directive(
    pr_body: str,
) -> tuple[str, list[int]]:
    """Find standalone `Non-closing:` directive lines and mask them.

    Detection runs on the markdown-masked body so a directive shown inside a
    code fence, quote, or HTML comment is not honored. Returns the masked body
    (directive lines blanked, positions otherwise stable) and the declared
    issue numbers in declaration order.
    """
    declared: list[int] = []

    def _blank(match: re.Match[str]) -> str:
        declared.extend(int(number) for number in _NON_CLOSING_TARGET_RE.findall(match.group("targets")))
        return " " * len(match.group(0))

    masked = _NON_CLOSING_DIRECTIVE_RE.sub(_blank, _mask_non_authoritative_markdown(pr_body or ""))
    return masked, declared


def _evaluate_non_closing_directive(
    pr_body: str,
    pr_title: str,
    declared_targets: list[int],
    bare: list[LinkedIssueCandidate],
) -> tuple[LinkedIssueParseResult | None, str | None]:
    """Decide whether a `Non-closing:` directive qualifies as INFORMATIONAL.

    Returns (informational_result, None) on success, or (None, rejection_reason)
    when the directive is present but invalid. Callers must treat any rejection
    as MANUAL_REVIEW (fail-closed): a directive that fails validation is a
    linkage claim, not silence.
    """
    declared = set(declared_targets)
    bare_numbers = {candidate.issue_number for candidate in bare}
    if declared - bare_numbers:
        dangling = ", ".join(f"#{number}" for number in sorted(declared - bare_numbers))
        return None, (
            f"Non-closing directive names issues with no detected reference: {dangling}."
        )
    if bare_numbers - declared:
        uncovered = ", ".join(f"#{number}" for number in sorted(bare_numbers - declared))
        return None, (
            f"Non-closing directive does not cover every detected reference: {uncovered}."
        )
    closing = detect_github_effective_closing_references(pr_body, pr_title)
    if closing:
        names = ", ".join(f"{reference.keyword} {reference.target}" for reference in closing)
        return None, (
            f"Non-closing directive contradicted by GitHub-effective closing references: {names}."
        )
    targets = ", ".join(f"#{number}" for number in sorted(declared))
    return (
        LinkedIssueParseResult(
            status=LinkedIssueParseStatus.INFORMATIONAL,
            bare_references=bare,
            reasons=[
                f"Declared non-closing linkage covers every detected reference: {targets}. "
                "No GitHub-effective closing reference detected; no closure authority granted."
            ],
        ),
        None,
    )


def parse_linked_issue_result(pr_body: str, pr_title: str = "") -> LinkedIssueParseResult:
    """Parse GitHub-authoritative body linkage while retaining title evidence."""
    explicit: list[LinkedIssueCandidate] = []
    bare: list[LinkedIssueCandidate] = []
    masked_body, declared_targets = _extract_non_closing_directive(pr_body or "")
    for source, text in (("title", pr_title or ""), ("body", masked_body)):
        source_explicit, source_bare = _extract_candidates(text, source)
        explicit.extend(source_explicit)
        bare.extend(source_bare)
    explicit = _deduplicate_candidates(explicit)
    bare = _deduplicate_candidates(bare)
    if declared_targets:
        # A directive that names an issue which also carries an explicit
        # closing directive is a contradiction: GitHub will close that issue
        # on merge regardless of the directive, so the author's intent is
        # ambiguous and must fail closed to human review.
        contradicted = sorted(
            {candidate.issue_number for candidate in explicit} & set(declared_targets)
        )
        if contradicted:
            names = ", ".join(f"#{number}" for number in contradicted)
            return LinkedIssueParseResult(
                status=LinkedIssueParseStatus.MANUAL_REVIEW,
                explicit_candidates=explicit,
                bare_references=bare,
                reasons=[
                    f"Non-closing directive contradicts explicit closing directives for: {names}."
                ],
            )
    unique_explicit = {(candidate.repository.lower() if candidate.repository else None, candidate.issue_number) for candidate in explicit}
    if len(unique_explicit) == 1:
        repository, issue_number = next(iter(unique_explicit))
        if repository is not None:
            return LinkedIssueParseResult(status=LinkedIssueParseStatus.MANUAL_REVIEW, repository=repository, explicit_candidates=explicit, bare_references=bare, reasons=["Repository-qualified linked issues are not supported end-to-end; manual review is required."])
        return LinkedIssueParseResult(status=LinkedIssueParseStatus.RESOLVED, issue_number=issue_number, explicit_candidates=explicit, bare_references=bare, reasons=[f"Exactly one authoritative closing target was detected: #{issue_number}."])
    if len(unique_explicit) > 1:
        targets = ", ".join(_format_target(repository, number) for repository, number in sorted(unique_explicit, key=_target_sort_key))
        return LinkedIssueParseResult(status=LinkedIssueParseStatus.MANUAL_REVIEW, explicit_candidates=explicit, bare_references=bare, reasons=[f"Multiple unique explicit closing targets were detected: {targets}."])
    if not unique_explicit and declared_targets:
        # No explicit closing references, but the author declared non-closing
        # linkage. A qualifying directive yields INFORMATIONAL; any invalid
        # directive fails closed to MANUAL_REVIEW (it is a linkage claim, not
        # silence). With explicit closing references present, the existing
        # branches above already govern and the directive is ignored.
        informational, rejection = _evaluate_non_closing_directive(
            pr_body or "", pr_title or "", declared_targets, bare
        )
        if informational is not None:
            return informational
        return LinkedIssueParseResult(
            status=LinkedIssueParseStatus.MANUAL_REVIEW,
            bare_references=bare,
            reasons=[rejection or "Non-closing directive did not qualify."],
        )
    if bare:
        authoritative_looking = [candidate for candidate in bare if candidate.keyword]
        if authoritative_looking:
            details = ", ".join(f"{candidate.keyword} {candidate.normalized_target}" for candidate in authoritative_looking)
            reason = f"Unsupported or non-authoritative closing-looking issue references were detected: {details}."
        else:
            targets = ", ".join(candidate.normalized_target for candidate in bare)
            reason = f"Only non-authoritative issue references were detected: {targets}."
        return LinkedIssueParseResult(status=LinkedIssueParseStatus.MANUAL_REVIEW, bare_references=bare, reasons=[reason])
    return LinkedIssueParseResult(status=LinkedIssueParseStatus.NONE)


def parse_linked_issue(pr_body: str, pr_title: str = "") -> int | None:
    result = parse_linked_issue_result(pr_body, pr_title)
    return result.issue_number if result.status == LinkedIssueParseStatus.RESOLVED else None


def _extract_candidates(text: str, source: str) -> tuple[list[LinkedIssueCandidate], list[LinkedIssueCandidate]]:
    masked = _mask_non_authoritative_markdown(text)
    explicit: list[LinkedIssueCandidate] = []
    bare: list[LinkedIssueCandidate] = []
    occupied_target_spans: list[tuple[int, int]] = []
    for match in EXPLICIT_LINK_RE.finditer(masked):
        candidate = _candidate_from_match(match, source, explicit=source == "body")
        (explicit if source == "body" else bare).append(candidate)
        occupied_target_spans.append(match.span("target"))
    for match in UNSUPPORTED_LINK_RE.finditer(masked):
        bare.append(_candidate_from_match(match, source, explicit=False))
        occupied_target_spans.append(match.span("target"))
    for match in ISSUE_REFERENCE_RE.finditer(masked):
        if _overlaps(match.span("target"), occupied_target_spans):
            continue
        line_start = masked.rfind("\n", 0, match.start("target")) + 1
        prefix = masked[max(line_start, match.start("target") - 90):match.start("target")]
        prefix_match = _AUTHORITATIVE_PREFIX_RE.search(prefix)
        keyword = prefix_match.group("keyword").lower() if prefix_match else None
        repository, issue_number = _target_identity(match)
        bare.append(LinkedIssueCandidate(issue_number=issue_number, repository=repository, keyword=keyword, source=source, position=match.start("target"), raw_target=match.group("target"), explicit=False))
    return explicit, bare


def _candidate_from_match(match: re.Match[str], source: str, explicit: bool) -> LinkedIssueCandidate:
    repository, issue_number = _target_identity(match)
    return LinkedIssueCandidate(issue_number=issue_number, repository=repository, keyword=match.group("keyword").lower(), source=source, position=match.start("target"), raw_target=match.group("target"), explicit=explicit)


def _target_identity(match: re.Match[str]) -> tuple[str | None, int]:
    url_repository = match.group("url_repository")
    repository = url_repository or match.group("repository")
    if url_repository and url_repository.lower() == _CANONICAL_REPOSITORY:
        repository = None
    number = match.group("url_number") or match.group("number")
    return repository, int(number)


def _mask_non_authoritative_markdown(text: str) -> str:
    masked = _HTML_COMMENT_RE.sub(lambda match: _mask_text(match.group(0)), text or "")
    output: list[str] = []
    fence_marker: str | None = None
    for line in masked.splitlines(keepends=True):
        if line.startswith(("    ", "\t")):
            output.append(_mask_text(line)); continue
        stripped = line.lstrip()
        fence = re.match(r"(`{3,}|~{3,})(.*)$", stripped.rstrip("\r\n"))
        if fence_marker is not None:
            if (
                fence is not None
                and fence.group(1)[0] == fence_marker[0]
                and len(fence.group(1)) >= len(fence_marker)
                and not fence.group(2).strip(" \t")
            ):
                fence_marker = None
            output.append(_mask_text(line)); continue
        if fence is not None:
            fence_marker = fence.group(1)
            output.append(_mask_text(line)); continue
        if stripped.startswith(">"):
            output.append(_mask_text(line)); continue
        output.append(_INLINE_CODE_RE.sub(lambda match: _mask_text(match.group(0)), line))
    return "".join(output)


def _mask_text(text: str) -> str:
    return "".join("\n" if character == "\n" else "\r" if character == "\r" else " " for character in text)


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    return any(span[0] < other[1] and other[0] < span[1] for other in occupied)


def _deduplicate_candidates(candidates: list[LinkedIssueCandidate]) -> list[LinkedIssueCandidate]:
    seen: set[tuple[str | None, int, str | None, str, bool]] = set()
    result: list[LinkedIssueCandidate] = []
    for candidate in sorted(candidates, key=lambda item: (0 if item.source == "title" else 1, item.position)):
        key = (candidate.repository.lower() if candidate.repository else None, candidate.issue_number, candidate.keyword, candidate.source, candidate.explicit)
        if key not in seen:
            seen.add(key); result.append(candidate)
    return result


def _format_target(repository: str | None, issue_number: int) -> str:
    return f"{repository}#{issue_number}" if repository else f"#{issue_number}"


def _target_sort_key(target: tuple[str | None, int]) -> tuple[str, int]:
    repository, issue_number = target
    return repository or "", issue_number


# GitHub-effective closing-reference detection (#3157). This is deliberately
# separate from parse_linked_issue_result: the authoritative parser answers
# "which issue does this PR implement" with stricter-than-GitHub routing
# semantics (#2160), while this detector answers "which issues would GitHub
# close if this PR merged", mirroring GitHub's broader closing semantics.
# GitHub matches a closing keyword anywhere in the PR title or body,
# case-insensitively, and ignores negation — PR #3156's prose "does **not**
# close #2772" closed #2772 at merge. Nothing is masked, so uncertain prose
# (including keywords inside code spans) fails closed: no special-case
# masking is added without reproduced GitHub behavior proving the parser
# ignores it.
_GITHUB_EFFECTIVE_CLOSING_RE = re.compile(
    rf"\b(?P<keyword>{_SUPPORTED_KEYWORDS})(?:\s*:\s*|\s+){_TARGET}\b",
    re.IGNORECASE,
)
_CANONICAL_CLOSING_KEYWORD = {
    "close": "close", "closes": "close", "closed": "close",
    "fix": "fix", "fixes": "fix", "fixed": "fix",
    "resolve": "resolve", "resolves": "resolve", "resolved": "resolve",
}
_NORMALIZED_TARGET_RE = re.compile(
    rf"^(?:(?P<repository>{_REPOSITORY})#(?P<number>\d+)|#(?P<short_number>\d+))$"
)
_FULL_URL_TARGET_RE = re.compile(rf"^{_URL_TARGET}$")


@dataclass(frozen=True, slots=True)
class GitHubEffectiveClosingReference:
    """One issue reference GitHub would treat as a merge-time closing reference."""

    keyword: str  # canonical base verb: "close", "fix", or "resolve"
    target: str  # normalized target: "#123" or "owner/repo#123"
    source: str  # "title" or "body"

    def __post_init__(self) -> None:
        if self.keyword not in _CANONICAL_CLOSING_KEYWORD.values():
            raise ValueError("GitHub-effective closing keyword is unsupported")
        if self.source not in {"title", "body"}:
            raise ValueError("GitHub-effective closing source is unsupported")
        if normalize_issue_target(self.target) != self.target:
            raise ValueError("GitHub-effective closing target is not normalized")


def normalize_issue_target(raw_target: str) -> str:
    """Return the canonical `#123` / `owner/repo#123` form of one issue target."""
    text = (raw_target or "").strip()
    url_match = _FULL_URL_TARGET_RE.match(text)
    if url_match is not None:
        repository: str | None = url_match.group("url_repository")
        number = int(url_match.group("url_number"))
    else:
        short_match = _NORMALIZED_TARGET_RE.match(text)
        if short_match is None:
            raise ValueError("issue target must use '#123' or 'owner/repo#123' form")
        repository = short_match.group("repository")
        number = int(short_match.group("number") or short_match.group("short_number"))
    if repository is not None and repository.lower() == _CANONICAL_REPOSITORY:
        repository = None
    return f"{repository.lower()}#{number}" if repository else f"#{number}"


def detect_github_effective_closing_references(
    pr_body: str, pr_title: str = ""
) -> tuple[GitHubEffectiveClosingReference, ...]:
    """Detect every GitHub-effective closing reference in the PR title/body.

    This is the single canonical GitHub-closing-semantics parser: closing
    keyword plus issue target anywhere in the title or body, negation ignored.
    It must not be duplicated elsewhere; merge admission and the linked-issue
    check both consume this function.
    """
    found: list[GitHubEffectiveClosingReference] = []
    for source, text in (("title", pr_title or ""), ("body", pr_body or "")):
        for match in _GITHUB_EFFECTIVE_CLOSING_RE.finditer(text or ""):
            keyword = _CANONICAL_CLOSING_KEYWORD[match.group("keyword").lower()]
            repository, issue_number = _target_identity(match)
            # Lowercase first (the case-insensitive pattern also matches
            # non-ASCII case variants such as the Kelvin sign, which lowercase
            # to ASCII), then normalize_issue_target folds the canonical
            # repository to "#N" for short "owner/repo#N" targets too (#3590).
            target = normalize_issue_target(
                f"{repository.lower()}#{issue_number}" if repository else f"#{issue_number}"
            )
            found.append(
                GitHubEffectiveClosingReference(keyword=keyword, target=target, source=source)
            )
    seen: set[tuple[str, str, str]] = set()
    unique: list[GitHubEffectiveClosingReference] = []
    for reference in sorted(
        found, key=lambda item: (0 if item.source == "title" else 1, item.target, item.keyword)
    ):
        key = (reference.keyword, reference.target, reference.source)
        if key not in seen:
            seen.add(key)
            unique.append(reference)
    return tuple(unique)


def unauthorized_closing_targets(
    detected: tuple[GitHubEffectiveClosingReference, ...],
    authorized_targets: tuple[str, ...],
) -> tuple[str, ...]:
    """Return detected closing targets minus canonically authorized targets.

    This is the single comparison both Ready-for-Review and merge admission
    use: any detected GitHub-effective closing target not covered by
    canonical close-issue lifecycle authorization evidence is a blocker.
    """
    authorized = {normalize_issue_target(target) for target in authorized_targets}
    blockers = sorted({reference.target for reference in detected} - authorized)
    return tuple(blockers)


def dual_implemented_issue_claims(
    detected: tuple[GitHubEffectiveClosingReference, ...],
) -> tuple[str, ...]:
    """Return the distinct same-repo closing targets when a PR title/body claims to implement more than one issue (#2991).

    A primary implementation PR implements exactly one issue: a second distinct
    GitHub-effective closing target is a second *implemented* claim, not
    dependency/consumer linkage. This is the #2854/#2989 regression fixture —
    merging the prerequisite bug's fix must not carry closing semantics for
    the parent task, which stays linked as dependency/consumer evidence
    ("Part of #2854", "Refs #2854") instead of a second closing keyword.
    Cross-repository targets are excluded from this dual-claim projection
    only; GitHub can merge-close them when the merger has permission, so
    closing-reference admission (``closing_reference_conflicts``) refuses
    them, and the authoritative parser routes them to manual review.
    """
    targets = sorted(
        {reference.target for reference in detected if reference.target.startswith("#")}
    )
    return tuple(targets) if len(targets) > 1 else ()


# Primary-issue linkage (#3722): "which single issue is this PR for". Unlike
# parse_linked_issue_result it accepts the shipped non-closing "Part of #N"
# template default, and it never grants closing authority. Only a line-anchored
# claim counts; generic mentions and "Non-closing" lists do not select an issue.
ISSUE_LINK_MISSING = "ckr6-issue-link-missing"
ISSUE_LINK_AMBIGUOUS = "ckr6-issue-link-ambiguous"
_LOCAL_TARGET = (
    rf"(?:{_URL_TARGET}|{_CANONICAL_REPOSITORY}#(?P<qualified_number>\d+)"
    rf"|#(?P<number>\d+))\b"
)
_CLOSING_CLAIM_RE = re.compile(
    rf"^[ \t]*(?:[-*][ \t]+)?(?:\*\*)?(?:{_SUPPORTED_KEYWORDS})"
    rf"(?:\s*:\s*|\s+){_LOCAL_TARGET}",
    re.IGNORECASE | re.MULTILINE,
)
_PART_OF_CLAIM_RE = re.compile(
    rf"^[ \t]*(?:[-*][ \t]+)?Part[ \t]+of(?:[ \t]*:[ \t]*|[ \t]+){_LOCAL_TARGET}",
    re.IGNORECASE | re.MULTILINE,
)
_LOCAL_REFERENCE_RE = re.compile(rf"(?<![A-Za-z0-9_.-]){_LOCAL_TARGET}")


def _this_repo_number(match: re.Match[str]) -> int | None:
    url_number = match.group("url_number")
    if url_number is not None:
        if match.group("url_repository").lower() != _CANONICAL_REPOSITORY:
            return None  # a reference into another tracker binds nothing here
        return int(url_number)
    return int(match.group("qualified_number") or match.group("number"))


def _linkage_claims(
    masked: str,
) -> tuple[set[int], set[int], set[int], list[tuple[int, int]]]:
    """Line-anchored claims in masked body text, with closing-claim spans.

    Returns (explicit closing claims, ``Part of`` claims, closing-looking
    references, spans of the explicit closing claims). Positions are stable
    under masking, so spans also address the unmasked body.
    """
    explicit: set[int] = set()
    occupied: list[tuple[int, int]] = []
    for match in _CLOSING_CLAIM_RE.finditer(masked):
        number = _this_repo_number(match)
        if number is not None:
            explicit.add(number)
        occupied.append(match.span())
    part_of: set[int] = set()
    for match in _PART_OF_CLAIM_RE.finditer(masked):
        number = _this_repo_number(match)
        if number is not None:
            part_of.add(number)
    closing_looking: set[int] = set()
    for match in _LOCAL_REFERENCE_RE.finditer(masked):
        if _overlaps(match.span(), occupied):
            continue
        line_start = masked.rfind("\n", 0, match.start()) + 1
        prefix = masked[max(line_start, match.start() - 90):match.start()]
        if not _AUTHORITATIVE_PREFIX_RE.search(prefix):
            continue  # an informational mention, not a linkage claim
        number = _this_repo_number(match)
        if number is not None:
            closing_looking.add(number)
    return explicit, part_of, closing_looking, occupied


def linked_issue_from_pr_body(body: object) -> int:
    """Return one unambiguous linked issue from closing OR non-closing claims.

    Agent OS uses line-anchored ``Part of #N`` to avoid automatic closure.
    Generic references, ``Non-closing`` lists, code, quotes, and cross-repo
    URLs are not issue-selection authority. Conflicting claims fail closed.
    """
    if type(body) is not str:
        raise ValueError(ISSUE_LINK_MISSING)
    explicit, part_of, closing_looking, _spans = _linkage_claims(
        _mask_non_authoritative_markdown(body)
    )
    linked = explicit | part_of
    if len(linked) == 1 and closing_looking <= linked:
        return next(iter(linked))
    if linked or closing_looking:
        # Several directives, or closing-looking references with no
        # standalone directive: not decidable here, fail closed.
        raise ValueError(ISSUE_LINK_AMBIGUOUS)
    raise ValueError(ISSUE_LINK_MISSING)


def closing_reference_conflicts(title: object, body: object, issue: int) -> bool:
    """Whether GitHub would close an issue this PR text does not declare closing.

    GitHub closes on any closing keyword plus issue number in the title or
    body, negation ignored (#3156, #4550: ``Part of #N`` prose saying the PR
    does not close ``#N`` still closed it at merge). The one allowed form is
    the explicit standalone closing directive for the linked issue in the
    body, with no ``Part of`` or ``Non-closing:`` claim for that issue
    contradicting it, and no other closing reference anywhere: every raw
    closing match in the unmasked body must be that directive, so negated,
    mid-sentence, quoted, commented, or code-span closing wording fails
    closed. Cross-repository targets are conflicts too: GitHub merge-closes
    ``owner/repo#N`` when the merger has permission there, so no closing
    reference to another repository may ride along. The directive line must
    also end at its target (one optional period aside): trailing prose such
    as ``Closes #N? No, this is partial`` is a contradiction, not a directive.
    """
    text = body if type(body) is str else ""
    detected = detect_github_effective_closing_references(
        text, title if type(title) is str else ""
    )
    if any(ref.target != f"#{issue}" for ref in detected):
        return True
    if not detected:
        return False
    if any(ref.source == "title" for ref in detected):
        return True  # a title cannot carry the standalone body directive
    masked = _mask_non_authoritative_markdown(text)
    explicit, part_of, _looking, spans = _linkage_claims(masked)
    _masked, declared_non_closing = _extract_non_closing_directive(text)
    if explicit != {issue} or issue in part_of or issue in declared_non_closing:
        return True
    for _start, end in spans:
        line_end = masked.find("\n", end)
        trailing = masked[end:] if line_end == -1 else masked[end:line_end]
        if not re.fullmatch(r"(?:\*\*)?[ \t]*\.?[ \t]*\r?", trailing):
            return True
    return any(
        not _overlaps(match.span(), spans)
        for match in _GITHUB_EFFECTIVE_CLOSING_RE.finditer(text)
        if normalize_issue_target(match.group("target")) == f"#{issue}"
    )


def has_markdown_heading(text: str, heading: str) -> bool:
    return bool(re.compile(rf"^#+\s+{re.escape(heading)}\s*$", re.IGNORECASE | re.MULTILINE).search(text or ""))


def missing_final_report_fields(pr_body: str) -> list[str]:
    return [field for field in REQUIRED_PR_FIELDS if not has_markdown_heading(pr_body, field)]


_VALIDATION_COMMAND_RE = re.compile(
    r"^(?:"
    r"(?P<script>(?:\./)?scripts/validate-all\.sh|(?:\./)?scripts/validate-repo-structure\.sh|validate-all\.sh|validate-repo-structure\.sh)"
    r"|(?P<pytest>(?:python\d*(?:\.\d+)?[ \t]+-m[ \t]+)?pytest)"
    r"|(?P<gcloud>gcloud[ \t]+builds?)"
    r"|(?P<cloudbuild>cloudbuild)"
    r")(?P<rest>(?:[ \t].*)?)$"
)
# Phrasings that describe a run that did not happen (or has not happened
# yet), wherever they appear on the line: negations, perfect-tense and
# contracted negations, "skipped", and future/modal plans. A line
# carrying any of these never counts as validation evidence, even when
# it starts with a command token (independent QA bypass set, 2026-10-22).
_VALIDATION_NEGATION_RE = re.compile(
    r"\b(?:skipped|pending|omitted|deferred|cancelled|canceled|postponed|scheduled|tomorrow|won't|aren't|wasn't|weren't|isn't|doesn't|don't|not[ \t]+run|not[ \t]+performed|not[ \t]+executed|not[ \t]+yet|not[ \t]+actually|has[ \t]+not|have[ \t]+not|had[ \t]+not|hasn't|haven't|didn't|did[ \t]+not|was[ \t]+not|were[ \t]+not|never[ \t]+(?:run|ran)|will[ \t]+(?:be[ \t]+)?run|to[ \t]+be[ \t]+run|should[ \t]+be[ \t]+run|must[ \t]+be[ \t]+run|needs?[ \t]+to[ \t]+be[ \t]+run|run[ \t]+later)\b"
)
# Negation / non-performance stems, checked per token part (tokens are
# split on "-" and "_") so hyphenated forms such as "not-run" cannot
# smuggle a negation past the line scan, while real flags (tokens
# starting with "-") are exempt. Re-QA bypass set RB-3, 2026-10-22.
# M02 (mutation-escape repair, 2026-10-22) adds the non-execution stems
# abandoned / dropped / ignored / waived / unrun / aborted / blocked /
# incomplete, which the earlier sets did not name at all.
_NEGATION_TOKEN_PARTS = frozenset({
    "not", "non", "never", "skip", "skipped", "pending", "omitted", "deferred",
    "cancelled", "canceled", "postponed", "scheduled", "tomorrow",
    "wont", "will", "should", "must", "yet", "later",
    "abandoned", "aborted", "blocked", "dropped", "ignored", "incomplete",
    "unrun", "waived",
})


def _token_is_argument(token: str) -> bool:
    """One remainder token is argument-shaped: a flag, a path, a
    file/node target, a key=value pair, or a bare number. A plain
    English word is prose, never an argument."""
    token = token.strip("`'\".,;:()[]")
    if not token:
        return False
    if token.isdigit():
        return True
    return any(ch in token for ch in "/.:=-")


def _token_carries_negation(token: str) -> bool:
    if token.startswith("-"):
        return False  # a flag, e.g. --no-cov, is not a negation statement
    cleaned = token.strip("`'\".,;:()[]")
    if "/" in cleaned or "." in cleaned:
        # Path / file target (M02 repair). The v3 blanket exemption for
        # path tokens let a non-execution claim be encoded purely as
        # path segments: "pytest tests/waived/ok",
        # "pytest abandoned/dropped/ignored/waived" and
        # "pytest tests/never executed/ok" all counted as validation.
        # Balance: an extensionless path *segment* (a directory name or
        # a bare segment such as "waived") carrying a negation /
        # non-execution stem as one of its "-"/"_"-separated parts is a
        # negation claim, not a plausible test collection -- real
        # collections are tests/, tests/unit/,
        # tests/agent_os_issue_acceptance/ and similar. A segment with
        # a "." in it is a filename and stays exempt, so legitimate
        # file targets whose *topic* is negation still count:
        # tests/test_non_run.py, tests/test_skipped_case.py,
        # tests/test_waived_flag.py. The node-id part after "::" is a
        # test-function name on a filename and is likewise not scanned.
        for segment in cleaned.split("/"):
            filename = segment.split("::")[0]
            if "." in filename:
                continue  # a filename target, e.g. test_non_run.py
            parts = re.split(r"[-_]", filename.lower())
            if any(part in _NEGATION_TOKEN_PARTS for part in parts):
                return True
        return False
    parts = re.split(r"[-_]", cleaned)
    return any(part in _NEGATION_TOKEN_PARTS for part in parts)


def _is_command_remainder(rest: str, *, is_gcloud: bool = False) -> bool:
    """Fail-closed remainder grammar (re-QA RB-1/RB-2, 2026-10-22).

    Every remainder token must be argument-shaped; any plain prose word
    anywhere in the remainder rejects the line, and so does any token
    carrying a negation stem. The only plain-word exceptions are the
    test-collection shorthand ``tests``/``test`` as the first token and,
    for ``gcloud builds``, the ``submit`` subcommand. A bare command
    with no remainder is a complete invocation claim and counts.
    """
    rest = rest.strip()
    if not rest:
        return True  # bare command line (e.g. "- ./scripts/validate-all.sh")
    tokens = [token.strip("`'\".,;:()[]") for token in rest.split()]
    if any(_token_carries_negation(token) for token in tokens):
        return False
    if is_gcloud:
        if tokens[0] != "submit":
            return False
        tokens = tokens[1:]
        return all(_token_is_argument(token) for token in tokens)
    for index, token in enumerate(tokens):
        if _token_is_argument(token):
            continue
        if index == 0 and token in {"tests", "test"}:
            continue
        return False
    return True


def has_validation_command(pr_body: str) -> bool:
    """True only for a command-shaped validation invocation (E2, #3506).

    A bare substring mention of ``pytest`` (or a validator name) in prose
    is not execution evidence; a negated, skipped, future, or otherwise
    non-performed statement ("no pytest run was performed", "pytest was
    skipped", "pytest has not been run", "pytest documentation was
    reviewed") must never satisfy this check. A line counts only when,
    after stripping list markers / code-fence markers, it *starts* with
    the validation command (optionally after a ``run:`` style label),
    carries no non-performance phrasing, and its remainder is
    command-shaped rather than a prose sentence.
    """
    for raw_line in (pr_body or "").splitlines():
        line = raw_line.strip().lower().replace("’", "'")
        # Strip markdown list / quote / checkbox markers and code fences.
        line = re.sub(r"^(?:[-*+>]\s+|\[[ x]\]\s*)+", "", line)
        line = line.strip("` ")
        # Allow a short imperative label such as "run:" / "ran:".
        line = re.sub(r"^(?:run|ran|command|validation)[ \t]*:[ \t]*", "", line)
        if not line:
            continue
        if _VALIDATION_NEGATION_RE.search(line):
            continue
        match = _VALIDATION_COMMAND_RE.match(line)
        if match and _is_command_remainder(
            match.group("rest") or "",
            is_gcloud=match.group("gcloud") is not None,
        ):
            return True
    return False


def report_only_issue_number(result: LinkedIssueParseResult) -> int | None:
    """Issue number a report-only evaluation may fetch, or None (E4, #3506).

    RESOLVED already carries its single authoritative issue. An
    INFORMATIONAL (declared non-closing) result may be evaluated
    report-only only when its association is unambiguous: exactly one
    distinct bare target, in this repository. It never resolves an
    issue for closure -- ``parse_linked_issue_result`` still returns
    ``issue_number=None`` for INFORMATIONAL -- this helper exists solely
    so a workflow / CLI consumer can fetch that one issue's body for
    evaluation. Ambiguous (multiple distinct targets) or
    repository-qualified associations return None and remain
    manual-review.
    """
    if result.status == LinkedIssueParseStatus.RESOLVED:
        return result.issue_number
    if result.status != LinkedIssueParseStatus.INFORMATIONAL:
        return None
    if any(candidate.repository is not None for candidate in result.bare_references):
        return None
    targets = {candidate.issue_number for candidate in result.bare_references}
    if len(targets) != 1:
        return None
    return next(iter(targets))

"""Pinned CKR6 criterion verifier: one named JUnit testcase passed.

Trusted default-branch code, executed by ckr6_fulfillment_ci only after its
sha256 matches the protected policy. Input is the exact artifact zip bytes.
Returns True only when the policy-named JUnit member exists exactly once,
parses without any DOCTYPE/ENTITY declaration or namespaced element (a
``{urn}failure`` child is invisible to the plain tag check), and contains exactly one
testcase whose ``classname::name`` equals the policy-named testcase with no
failure, error or skipped child. Anything else is False (never an exception
the caller could mistake for success).

Arguments: ``junit_member`` (path inside the zip), ``testcase``
(``classname::name``). Stdlib only.
"""
import io
import xml.etree.ElementTree as ET
import zipfile

MAX_MEMBER_BYTES = 4 * 1024 * 1024
MAX_MEMBERS = 256


def verify(artifact_zip, criterion_id, arguments):
    try:
        member, testcase = arguments["junit_member"], arguments["testcase"]
        if set(arguments) != {"junit_member", "testcase"} or "::" not in testcase:
            return False
        with zipfile.ZipFile(io.BytesIO(artifact_zip)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_MEMBERS:
                return False
            named = [info for info in infos if info.filename == member]
            if len(named) != 1 or named[0].file_size > MAX_MEMBER_BYTES or named[0].is_dir():
                return False
            with archive.open(named[0]) as handle:
                data = handle.read(MAX_MEMBER_BYTES + 1)
        # XML parsers also accept UTF-16 and other encodings. A byte scan for
        # ASCII <!DOCTYPE can miss encoded entity declarations, so parse only
        # bounded UTF-8 text after checking for DTD/ENTITY declarations.
        if len(data) > MAX_MEMBER_BYTES or b"\x00" in data:
            return False
        text = data.decode("utf-8-sig")
        if "<!DOCTYPE" in text.upper() or "<!ENTITY" in text.upper():
            return False
        root = ET.fromstring(text)
        if any(type(element.tag) is not str or element.tag.startswith("{") for element in root.iter()):
            return False  # only the unqualified JUnit vocabulary is evidence
        if root.tag == "testsuite":
            cases = root.findall("testcase")
        elif root.tag == "testsuites" and all(suite.tag == "testsuite" for suite in root):
            cases = root.findall("testsuite/testcase")
        else:
            return False
        if len(cases) != sum(1 for _ in root.iter("testcase")):
            return False  # every testcase must belong directly to a supported suite
        classname, name = testcase.split("::", 1)
        matches = [case for case in cases
                   if case.get("classname") == classname and case.get("name") == name]
        if len(matches) != 1:
            return False
        return not any(child.tag in ("failure", "error", "skipped") for child in matches[0])
    except Exception:  # noqa: BLE001 - malformed evidence is never a pass
        return False

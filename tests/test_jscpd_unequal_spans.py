"""Fail-closed an independently checkable subset of native v4 clone claims."""


import pytest

from scripts import jscpd_advisory as scanner


def _report(stage, left, right, fmt="python", second_start=1, second_end=None,
            declared=None):
    stage.mkdir()
    suffix = "py" if fmt == "python" else "js"
    names = [f"source-{i:06}.{suffix}" for i in range(2)]
    files, covered = {}, {}
    for name, lines in zip(names, (left, right), strict=True):
        data = b"\n".join(lines) + b"\n"
        (stage / name).write_bytes(data)
        files[name] = {
            "path": f"src/{name}",
            "blob": scanner._blob(data),
            "physical_lines": len(lines),
        }
        covered[name] = {"lines": len(lines), "tokens": 100}
    row = {
        "format": fmt,
        "lines": len(left) if declared is None else declared,
        "firstFile": {"name": names[0], "start": 1, "end": len(left)},
        "secondFile": {"name": names[1], "start": second_start,
                       "end": len(right) if second_end is None else second_end},
        "fragment": "untrusted and not used to prove correspondence",
    }
    native = {
        "duplicates": [row],
        "statistics": {
            "formats": {fmt: {"sources": covered}},
            "total": {"sources": 2, "clones": 1, "lines": len(left)+len(right),
                      "tokens": 200, "duplicatedLines": len(left),
                      "duplicatedTokens": 75},
        },
    }
    return native, files


def _code():
    return [f"value_{n} = item + {n}".encode() for n in range(45)]


def _blank_spacing(lines):
    return [line for i, item in enumerate(lines)
            for line in ((b"  ", item) if i % 3 == 0 else (item,))]


@pytest.mark.parametrize("different", [False, True])
def test_accepts_equal_or_independently_verified_python_spans(tmp_path, different):
    stage = tmp_path / "inputs"
    left = _code()
    right = _blank_spacing(left) if different else left
    report, files = _report(stage, left, right)
    clones, _, _, quarantine = scanner._normalized(report, files, stage, quarantine=True)
    assert len(clones) == 1 and not quarantine
    assert clones[0]["lines"] == clones[0]["firstFile"]["end"] == 45
    assert clones[0]["secondFile"]["end"] == (60 if different else 45)
    assert clones[0]["secondFile"]["blob_sha"] == files["source-000001.py"]["blob"]
    for side in ("firstFile", "secondFile"):
        assert len(clones[0][side]["span_sha256"]) == 64


@pytest.mark.parametrize(("case", "reason"), [
    ("literal", "clone-span-length-mismatch"),
    ("nonblank", "clone-span-length-mismatch"),
    ("indentation", "clone-span-length-mismatch"),
    ("disconnected", "clone-span-length-mismatch"),
    ("reversed", "out-of-range-clone-location"),
    ("eof", "out-of-range-clone-location"),
    ("non-python", "clone-span-length-mismatch"),
    ("forged-first-length", "clone-span-length-mismatch"),
    ("unbound", "unbound-native-path"),
    ("large-fragment", "clone-span-length-mismatch"),
])
def test_unproven_or_invalid_spans_are_still_quarantined(tmp_path, case, reason):
    stage = tmp_path / "inputs"
    left = _code()
    right = _blank_spacing(left)
    fmt = "python"
    kwargs = {}
    if case == "literal":
        left[:3] = [b'x = """alpha', b'', b'omega"""']
        right = left[:2] + [b""] + left[2:]
    elif case == "nonblank":
        right[-1] = b"value_44 = item - 44"
    elif case == "indentation":
        right[-1] = b"    value_44 = item + 44"
    elif case == "disconnected":
        right = right[:20] + [b'unrelated = "block"'] * 100 + right[20:]
    elif case == "reversed":
        kwargs.update(second_start=48, second_end=11)
    elif case == "eof":
        kwargs.update(second_end=len(right)+1)
    elif case == "non-python":
        fmt = "javascript"
    elif case == "forged-first-length":
        kwargs.update(declared=len(right))
    elif case == "large-fragment":
        right.insert(0, b" " * (65 * 1024))
    report, files = _report(stage, left, right, fmt=fmt, **kwargs)
    if case == "unbound":
        report["duplicates"][0]["secondFile"]["name"] = "/unexpected/source-000001.py"
    clones, _, _, quarantine = scanner._normalized(report, files, stage, quarantine=True)
    assert not clones
    assert [row["reason"] for row in quarantine] == [reason]


def test_identical_pasted_text_inside_a_multiline_literal_is_not_python_code(tmp_path):
    stage = tmp_path / "inputs"
    lines = _code()
    text = _blank_spacing(lines)
    report, files = _report(
        stage, lines, [b'doc = """', *text, b'"""'], second_start=2, second_end=61,
    )
    clones, _, _, rejected = scanner._normalized(report, files, stage, quarantine=True)
    assert not clones
    assert [row["reason"] for row in rejected] == ["clone-span-length-mismatch"]


def test_zero_span_token_map_counts_toward_coverage_not_clone_proof(tmp_path):
    stage = tmp_path / "inputs"
    report, files = _report(stage, _code(), _code())
    stats = report["statistics"]
    source = stats["formats"]["python"]["sources"]["source-000001.py"]
    source.update(lines=0, tokens=0)
    stats["total"].update(lines=45, tokens=100)
    clones, _, scopes, rejected = scanner._normalized(report, files, stage, quarantine=True)
    assert scopes == {("python", "source-000000.py"): 45, ("python", "source-000001.py"): 0}
    assert not clones
    assert [row["reason"] for row in rejected] == ["unbound-clone-format"]
    report["duplicates"].clear()
    stats["total"].update(clones=0, duplicatedLines=0, duplicatedTokens=0)
    assert scanner._normalized(report, files, stage, quarantine=True)[-1] == []
    del stats["formats"]["python"]["sources"]["source-000001.py"]
    stats["total"]["sources"] = 1
    with pytest.raises(scanner.ScanError, match="^incomplete-native-coverage$"):
        scanner._normalized(report, files, stage, quarantine=True)


@pytest.mark.parametrize("field", ["lines", "tokens"])
def test_negative_extent_is_not_a_native_source_map(tmp_path, field):
    stage = tmp_path / "inputs"
    report, files = _report(stage, _code(), _code())
    report["statistics"]["formats"]["python"]["sources"]["source-000001.py"][field] = -1
    with pytest.raises(scanner.ScanError, match="^bad-native-coverage$"):
        scanner._normalized(report, files, stage, quarantine=True)



def test_cutting_through_a_multiline_token_cannot_verify_source_context():
    source = b'doc = """a\n\nbody\n"""\nactual = 1\n'
    assert scanner._python_span_tokens(source, 1, 5)
    assert scanner._python_span_tokens(source, 2, 5) is None


def test_staged_candidate_bytes_must_match_the_recorded_git_blob(tmp_path):
    stage = tmp_path / "inputs"
    report, files = _report(stage, _code(), _blank_spacing(_code()))
    target = stage / "source-000001.py"
    target.write_bytes(target.read_bytes().replace(b"  \n", b" \t\n", 1))
    clones, _, _, rejected = scanner._normalized(report, files, stage, quarantine=True)
    assert not clones
    assert [row["reason"] for row in rejected] == ["staged-clone-blob-mismatch"]


def _jsx_report(stage, left, right, host="tsx", covered=True, second_end=None):
    report, files = _report(stage, left, right, fmt="javascript", second_end=second_end)
    names = {name: name.replace(".js", f".{host}") for name in files}
    for old, new in names.items():
        (stage / old).rename(stage / new)
        files[new] = files.pop(old)
    sides = [report["duplicates"][0][side] for side in ("firstFile", "secondFile")]
    for side in sides:
        side["name"] = names[side["name"]]
    formats, total = report["statistics"]["formats"], report["statistics"]["total"]
    formats["javascript"]["sources"] = {names[k]: v for k, v in formats["javascript"]["sources"].items()}
    if covered:
        formats[host] = {"sources": {k: dict(v) for k, v in formats["javascript"]["sources"].items()}}
        total.update(sources=4, lines=total["lines"] * 2, tokens=400)
    return report, files


@pytest.mark.parametrize("host", ["tsx", "jsx"])
@pytest.mark.parametrize("extra", [0, 3])
def test_embedded_expressions_across_different_markup_are_listed_apart(tmp_path, host, extra):
    left = [b"<div>{call(%d)}</div>" % n for n in range(8)]
    right = [b"<p>{call(%d)}</p>" % n for n in range(8)] + [b"<hr />"] * extra
    stage = tmp_path / "inputs"
    report, files = _jsx_report(stage, left, right, host)
    embedded = []
    clones, _, _, rejected = scanner._normalized(report, files, stage, quarantine=True, embedded_matches=embedded)
    assert (clones, rejected, len(embedded)) == ([], [], 1)
    assert embedded[0]["secondFile"]["end"] == 8 + extra
    # Without the separate list (the mild advisory) the row stays quarantined.
    assert scanner._normalized(report, files, stage, quarantine=True)[-1][0]["reason"] == "unbound-clone-format"


def test_copied_handler_inside_jsx_is_still_a_clone(tmp_path):
    body = [b"  step(%d);" % n for n in range(8)]
    stage = tmp_path / "inputs"
    report, files = _jsx_report(stage, [b"<a onClick={() => {", *body, b"}}>"], [b"<b onBlur={() => {", *body, b"}}/>"])
    embedded = []
    clones, _, _, rejected = scanner._normalized(report, files, stage, quarantine=True, embedded_matches=embedded)
    assert (len(clones), rejected, embedded) == (1, [], [])


@pytest.mark.parametrize("change,reason", [
    ({"covered": False}, "unbound-clone-format"),
    ({"host": "ts"}, "unbound-clone-format"),
    ({"second_end": 900}, "out-of-range-clone-location"),
])
def test_embedded_rows_need_a_covered_jsx_host_and_real_coordinates(tmp_path, change, reason):
    stage = tmp_path / "inputs"
    report, files = _jsx_report(stage, [b"<i>{f(%d)}</i>" % n for n in range(8)], [b"<b>{f(%d)}</b>" % n for n in range(8)], **change)
    embedded = []
    clones, _, _, rejected = scanner._normalized(report, files, stage, quarantine=True, embedded_matches=embedded)
    assert not clones and not embedded and [row["reason"] for row in rejected] == [reason]

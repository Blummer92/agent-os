"""Quality campaign safety tests."""
import xml.etree.ElementTree as ET
import pytest
from scripts.quality_ci import mutmut_campaign as c

def test_lanes_have_independent_real_targets():
    assert set(c.LANES) == {"positive", "negative"}
    assert c.LANES["positive"]["source"] != c.LANES["negative"]["source"]
    for cohort in c.LANES.values():
        assert cohort["tests"] and cohort["functions"] and c.patterns(cohort)

def test_real_kills_and_survivors_only_in_target():
    result, survived = c.classify_results([
        "m.x_a__mutmut_1: killed", "m.x_a__mutmut_2: survived",
        "other.x_a__mutmut_1: killed"], ["m.x_a__mutmut_*"])
    assert result == {"killed": 1, "survived": 1}
    assert survived == ["m.x_a__mutmut_2"]

@pytest.mark.parametrize("data", [
    [], ["m.x_a__mutmut_1: survived"],
    ["m.x_a__mutmut_1: killed", "m.x_a__mutmut_2: not checked"],
])
def test_incomplete_or_not_killed_campaign_fails_closed(data):
    with pytest.raises(ValueError):
        c.classify_results(data, ["m.x_a__mutmut_*"])

def test_junit_inventory_must_be_identical(tmp_path):
    root = ET.Element("testsuite")
    ET.SubElement(root, "testcase", classname="example", name="test_me")
    ET.ElementTree(root).write(tmp_path / "canonical.xml")
    ET.ElementTree(root).write(tmp_path / "isolated.xml")
    assert c.verify_baselines(tmp_path) == 1
    ET.SubElement(next(root.iter("testcase")), "skipped")
    ET.ElementTree(root).write(tmp_path / "isolated.xml")
    with pytest.raises(ValueError):
        c.verify_baselines(tmp_path)

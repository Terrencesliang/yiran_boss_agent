"""教育目录名单、别名和原文边界回归。"""

import json

import pytest

from boss_agent.resume_model import with_recognized_resume
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.school_catalog import CATALOG, describe_school, normalize_school
from boss_agent.task_parser import parse_recruitment_task


def test_directory_integrity():
    selected = CATALOG["universities"]
    other = [name for group in CATALOG["other_schools"].values() for name in group]
    assert len(selected) == 147
    assert len(other) == 2952 + 3 - 147
    assert len({normalize_school(name) for name in [*selected, *other]}) == 2955
    for name, region in selected.items():
        row = describe_school(name)
        assert row["included"] and row["region"] == region and row["listed_as"]
    for alias, name in CATALOG["aliases"].items():
        assert describe_school(alias)["name"] == name
        assert describe_school(alias)["method"] == "alias"


@pytest.mark.parametrize("name,expected", [
    ("深圳大学", False), ("重庆移通学院", False), ("重庆邮电大学移通学院", False),
    ("南方科技大学", True), ("北大", True), ("哈工大", True), ("上海体育学院", True),
    ("中国石油大学 (北京)", True), ("深大", False), ("北京大学附属学院", None),
    ("交大", None), ("北京大學", None), ("", None), (None, None),
])
def test_no_fuzzy_match(name, expected):
    assert describe_school(name)["included"] is expected


@pytest.mark.parametrize("school,extracted,expected", [
    ("南科大", "南科大", "PASS"), ("深圳大学", "深圳大学", "FAIL"),
    ("重庆邮电大学移通学院", "重庆邮电大学移通学院", "FAIL"),
    ("北京大学附属学院", "北京大学", "UNKNOWN"),
    ("北京大学 珠海学院", "北京大学", "UNKNOWN"),
    ("深圳大学", "北京大学", "UNKNOWN"), ("交大", "交大", "UNKNOWN"),
])
def test_school_only_uses_full_source_name(school, extracted, expected):
    task = parse_recruitment_task("岗位：测试，双一流院校")
    text = f"{school} 本科"

    def recognize(payload):
        assert not payload["requirements"]
        return json.dumps({"education": [{"source": "dom", "quote": text,
                            "fields": {"school": extracted, "education_level": "本科"}}],
                           "work": [], "decisions": [{"id": 0, "status": "PASS"}]})

    resume, findings, status = with_recognized_resume(extract_resume_evidence({"dom": text}), "sample",
                                                     recognize, task.hard_filters)
    assert status == "completed" and not findings
    result = evaluate_condition(task.hard_filters[0], resume, model_findings=findings)
    assert result.status == expected and result.method == "school_catalog"
    if expected != "UNKNOWN":
        assert result.evidence[0].taxonomy_version == CATALOG["version"]

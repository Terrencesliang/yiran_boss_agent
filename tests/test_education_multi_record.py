from datetime import date

from boss_agent.candidate_evidence import evidence_report
from boss_agent.recommendation import rank_recruitment_preview
from boss_agent.rule_engine import (
    Criterion,
    evaluate_condition,
    extract_resume_evidence,
    scope_education_evidence,
)
from boss_agent.shadow_rule_engine import evaluate_shadow
from boss_agent.task_parser import parse_recruitment_task
from boss_agent.task_schema import ConditionGroup


def test_merged_education_fragments_terminate_in_and_group():
    resume = extract_resume_evidence({"ocr": (
        "教育经历\n数据科学与大数据技术 | 数据科学与大数据技术 | 本科 2022 - 2026\n"
        "主修课程：数据结构\n西南林业大学 | 数据科学与大数据技术 | 本科 2022 - 2026\n"
    )}, candidate_id="merged", capture_status="complete")
    assert len({f.evidence.record_id for f in resume.facts["education_level"]}) == 2
    group = ConditionGroup("AND", [
        Criterion("education_level", "equals", "bachelor", "本科"),
        Criterion("school", "verify", "双一流院校", "双一流院校"),
    ])
    result = evaluate_condition(group, resume)
    assert [child.status for child in result.children] == ["PASS", "FAIL"]
    assert result.status == "FAIL"


def test_part_time_associate_fails_full_time_associate_requirement():
    # 显式非全日制大专不符合“全日制大专及以上”
    task = parse_recruitment_task("岗位：天猫店长，全日制大专及以上")
    sources = {
        "dom": "教育经历\n湖南航空工业职工工学院\n2020 - 2022\n电子商务技术 • 大专",
        "ocr": "教育经历\n湖南航空工业职工工学院 2020 - 2022\n电子商务技术 | 大专·非全日制",
    }
    result = rank_recruitment_preview(task, [{"candidate_id": "xiaoqiu", "sources": sources}])
    assert result["summary"]["qualified"] == 0
    assert len(result["rejected_candidates"]) == 1
    rejected = result["rejected_candidates"][0]
    mode_finding = next(item for item in rejected["hard_filters"] if item["field"] == "education_mode")
    assert mode_finding["status"] == "FAIL"


def test_full_time_associate_plus_part_time_bachelor_passes_associate_requirement():
    # 全日制大专（3年跨度未显式标注）+ 非全日制本科，应满足“全日制大专及以上”
    task = parse_recruitment_task("岗位：天猫店长，全日制大专及以上")
    sources = {
        "ocr": (
            "教育经历\n"
            "湖南农业大学 2023 - 2026\n"
            "电子商务 | 本科 · 非全日制\n"
            "湖南水利水电职业技术学院 2017 - 2020\n"
            "会计 | 大专"
        ),
    }
    result = rank_recruitment_preview(task, [{"candidate_id": "multi_edu_ok", "sources": sources}])
    assert result["summary"]["qualified"] == 1
    assert len(result["rejected_candidates"]) == 0

    # 直接调用独立规则判定与影子引擎时，也应按段识别出大专3年全日制
    resume = extract_resume_evidence(sources, candidate_id="multi_edu_ok", capture_status="complete")
    assert evaluate_condition(Criterion("education_mode", "equals", "full_time", "全日制"), resume).status == "PASS"

    candidate = {
        "candidate_id": "multi_edu_ok",
        "sources": sources,
        "structured_evidence": resume,
        "capture_warnings": [],
        "capture_status": "complete",
        "identity_status": "VERIFIED",
    }
    report = evidence_report(candidate, "batch-1", date(2026, 4, 15), task=task)
    shadow = evaluate_shadow(task, report, candidate, [])
    assert shadow["status"] == "PASS"


def test_full_time_associate_plus_part_time_bachelor_fails_full_time_bachelor():
    # 全日制大专 + 非全日制本科 不得串段通过“全日制本科及以上”
    task = parse_recruitment_task("岗位：电商经理，全日制本科及以上")
    sources = {
        "ocr": (
            "教育经历\n"
            "湖南农业大学 2023 - 2026\n"
            "电子商务 | 本科 · 非全日制\n"
            "湖南水利水电职业技术学院 2017 - 2020\n"
            "会计 | 大专"
        ),
    }
    resume = extract_resume_evidence(sources, candidate_id="multi_edu_no_cross", capture_status="complete")
    scoped = scope_education_evidence(resume, task.hard_filters)
    statuses = [evaluate_condition(rule, scoped).status for rule in task.hard_filters]
    assert "FAIL" in statuses

    result = rank_recruitment_preview(task, [{"candidate_id": "multi_edu_no_cross", "sources": sources}])
    assert result["summary"]["qualified"] == 0
    assert len(result["rejected_candidates"]) == 1


def test_school_waiver_must_belong_to_the_same_bachelor_record():
    task = parse_recruitment_task("岗位：测试，全日制本科及计算机相关专业或双一流院校无专业要求")
    for later in ["北京大学\n2024 - 2026\n英语 • 硕士", "南方科技大学\n2017 - 2020\n工商管理 • 大专"]:
        sources = {"dom": "教育经历\n深圳大学\n2020 - 2024\n英语 • 本科\n" + later}
        result = rank_recruitment_preview(task, [{"candidate_id": "demo", "sources": sources}])
        assert result["rejected_candidates"] and not result["contact_preview"]


def test_school_alias_and_parentheses_survive_offline_extraction():
    task = parse_recruitment_task("岗位：测试，全日制本科及计算机相关专业或双一流院校无专业要求")
    for name in ["北大", "中国地质大学（武汉）", "上海体育学院"]:
        sources = {"dom": f"教育经历\n{name}\n2020 - 2024\n英语 • 本科"}
        result = evaluate_condition(task.hard_filters[0], extract_resume_evidence(sources))
        assert result.status == "PASS"
        assert result.children[-1].children[-1].evidence[0].quote == name

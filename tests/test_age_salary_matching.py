"""年龄与期望薪资的结构化解析、简历提取、确定性匹配与链路回归测试。"""

import importlib.util
import json
from pathlib import Path
import sys
from unittest.mock import Mock

import pytest

from boss_agent.candidate_adapter import adapt_recommend_candidate
from boss_agent.job_profile import load_condition
from boss_agent.recommendation import rank_recruitment_preview
from boss_agent.resume_model import with_recognized_resume_for_task
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.semantic_task_parser import execution_matches, parse_task_with_metadata
from boss_agent.task_parser import parse_recruitment_task
from boss_agent.task_schema import Criterion, RecruitmentTask
from boss_agent.task_validator import task_blockers


def _load_workbench_class():
    workbench_dir = Path(__file__).resolve().parents[1] / "recruitment-workbench"
    if str(workbench_dir) not in sys.path:
        sys.path.insert(0, str(workbench_dir))
    spec = importlib.util.spec_from_file_location("workbench_integration_test", workbench_dir / "integration.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.Workbench


@pytest.mark.parametrize(
    ("text", "operator", "value"),
    [
        ("25-35岁", "between", [25, 35]),
        ("年龄25到35", "between", [25, 35]),
        ("年龄：25~35岁", "between", [25, 35]),
        ("35岁以下", "lte", 35),
        ("35岁以内", "lte", 35),
        ("不超过35岁", "lte", 35),
        ("不要超过35岁", "lte", 35),
        ("三十五岁以下", "lte", 35),
        ("低于35岁", "lte", 34),
        ("22岁以上", "gte", 22),
        ("至少22岁", "gte", 22),
        ("超过25岁", "gt", 25),
        ("年龄25岁", "equals", 25),
        ("年龄：28", "equals", 28),
    ],
)
def test_parse_age_variants_and_semantic_parity(text, operator, value):
    task = parse_recruitment_task(f"岗位：运营，{text}")
    assert not task.ambiguous_fields
    assert not task.unsupported_conditions
    assert [(rule.field, rule.operator, rule.value) for rule in task.hard_filters] == [
        ("age", operator, value)
    ]
    parsed = parse_task_with_metadata(f"岗位：运营，{text}", enabled=False)
    assert execution_matches(parsed)


def test_parse_age_bounds_and_conflict():
    unbounded = parse_recruitment_task("岗位：运营，本科，年龄不限")
    assert [rule.field for rule in unbounded.hard_filters] == ["education_level"]

    invalid = parse_recruitment_task("岗位：运营，10-15岁")
    assert not invalid.hard_filters
    assert invalid.ambiguous_fields

    conflict = parse_recruitment_task("岗位：运营，超过30岁，不超过25岁")
    assert "conflicting_age" in task_blockers(conflict)


@pytest.mark.parametrize(
    ("text", "operator", "value"),
    [
        ("期望薪资10-15K", "between", [10000, 15000]),
        ("薪资要求：10-15k·13薪", "between", [10000, 15000]),
        ("期望薪资：1-1.5万", "between", [10000, 15000]),
        ("期望月薪8000-12000元", "between", [8000, 12000]),
        ("10-15K", "between", [10000, 15000]),
        ("15K以下", "lte", 15000),
        ("期望薪资不超过15K", "lte", 15000),
        ("期望薪资不要超过15K", "lte", 15000),
        ("期望薪资低于15K", "lte", 14999),
        ("期望薪资8K以上", "gte", 8000),
        ("期望薪资高于10K", "gt", 10000),
        ("期望薪资：12K", "equals", 12000),
    ],
)
def test_parse_salary_variants_and_semantic_parity(text, operator, value):
    task = parse_recruitment_task(f"岗位：运营，{text}")
    assert not task.ambiguous_fields
    assert not task.unsupported_conditions
    assert [(rule.field, rule.operator, rule.value) for rule in task.hard_filters] == [
        ("expected_salary", operator, value)
    ]
    parsed = parse_task_with_metadata(f"岗位：运营，{text}", enabled=False)
    assert execution_matches(parsed)


def test_parse_salary_conflict_and_non_salary_safety():
    conflict = parse_recruitment_task("岗位：运营，期望薪资20K以上，期望薪资不超过15K")
    assert "conflicting_expected_salary" in task_blockers(conflict)

    # 无薪资前缀的“万”字业务指标不应被解析为期望薪资
    biz = parse_recruitment_task("岗位：运营，熟悉月销50W店铺")
    assert all(rule.field != "expected_salary" for rule in biz.hard_filters)


def test_load_condition_validates_age_and_salary():
    assert load_condition({"field": "age", "operator": "between", "value": [25, 35], "source": "25-35岁"})
    assert load_condition({"field": "expected_salary", "operator": "lte", "value": 15000, "source": "不超过15K"})
    with pytest.raises(ValueError, match="invalid_age"):
        load_condition({"field": "age", "operator": "equals", "value": 120, "source": "120岁"})
    with pytest.raises(ValueError, match="invalid_expected_salary"):
        load_condition({"field": "expected_salary", "operator": "between", "value": [0, 10000], "source": "0-10K"})


def test_age_extraction_avoids_noise_and_keeps_labeled_line():
    standard = adapt_recommend_candidate(
        {"candidateId": "cand-1", "candidateName": "张三"},
        {"opened": True, "candidateId": "cand-1"},
        {
            "detailCandidateId": "cand-1",
            "detailOpen": True,
            "captureStatus": "ready",
            "fullDomText": "姓名：张三\n年龄：28\n工作经历\n负责0-3岁母婴类目，面向25-35岁宝妈用户\n",
        },
    )
    assert [fact.value for fact in standard.structured_evidence.facts.get("age", [])] == [28]

    noisy_only = extract_resume_evidence(
        {"dom": "工作经历\n负责母婴产品运营，服务30岁宝妈群体与0-3岁婴幼儿家长\n"}
    )
    assert "age" not in noisy_only.facts


def test_salary_extraction_avoids_business_metrics_and_handles_negotiable():
    resume = extract_resume_evidence(
        {
            "dom": (
                "个人优势\n曾打造月销50W爆款，预算20W投放\n"
                "求职期望\n电商运营 | 广州 | 12-18K·13薪\n"
                "工作经历\n负责年营收100万项目\n"
            )
        }
    )
    assert [fact.value for fact in resume.facts.get("expected_salary", [])] == [(12000, 18000)]

    negotiable = extract_resume_evidence({"dom": "求职期望\n运营专员 | 面议\n"})
    rule = Criterion("expected_salary", "lte", 15000, "期望薪资不超过15K")
    finding = evaluate_condition(rule, negotiable)
    assert finding.status == "UNKNOWN"
    assert "面议" in finding.reason


def test_default_salary_overlap_and_evidence_verification():
    task = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("age", "between", [25, 35], "25-35岁"),
            Criterion("expected_salary", "lte", 15000, "期望薪资不超过15K"),
        ],
        soft_preferences=[],
        max_checks=10,
        target_success_count=None,
        action="screen",
    )
    pass_sources = {"ocr": "28岁 | 本科 | 3年经验\n求职期望\n运营 | 12-18K\n"}
    fail_sources = {"ocr": "28岁 | 本科 | 3年经验\n求职期望\n运营 | 16-20K\n"}
    ranked = rank_recruitment_preview(
        task,
        [
            {"candidate_id": "c-pass", "sources": pass_sources, "capture_status": "complete"},
            {"candidate_id": "c-fail", "sources": fail_sources, "capture_status": "complete"},
        ],
    )
    assert len(ranked["ranked_candidates"]) == 1
    row_pass = ranked["ranked_candidates"][0]
    assert row_pass["candidate_id"] == "c-pass"
    assert row_pass["eligibility_status"] == "PASS"
    assert row_pass["contact_evidence_verified"] is True

    assert len(ranked["rejected_candidates"]) == 1
    row_fail = ranked["rejected_candidates"][0]
    assert row_fail["candidate_id"] == "c-fail"
    assert row_fail["hard_filters"][1]["status"] == "FAIL"
    assert row_fail["hard_filters"][1]["short_reason"] == "期望薪资偏高"


def test_multiple_expected_salaries_pass_if_any_matches():
    resume = extract_resume_evidence(
        {"dom": "求职期望\n运营经理 | 20-30K\n运营专员 | 11-14K\n"}
    )
    rule = Criterion("expected_salary", "lte", 15000, "期望薪资不超过15K")
    finding = evaluate_condition(rule, resume)
    assert finding.status == "PASS"
    assert "11K-14K" in finding.reason


def test_age_and_salary_skip_llm_and_keep_mask_for_other_rules():
    task = parse_recruitment_task("岗位：运营，25-35岁，期望薪资不超过15K，本科")
    sample = extract_resume_evidence({"ocr": "28岁 | 本科\n求职期望\n运营 | 12-15K"})
    ref = {"source": "ocr", "quote": "███ | 本科"}
    model = Mock(
        return_value=json.dumps(
            {
                "education": [{**ref, "fields": {"education_level": "本科"}}],
                "work": [],
                "decisions": [{"id": 0, "status": "PASS", "evidence": [ref]}],
            }
        )
    )
    resume, findings, status = with_recognized_resume_for_task(sample, "s1", model, task)
    assert status == "completed"
    payload = model.call_args.args[0]
    assert [req["field"] for req in payload["requirements"]] == ["education_level"]
    assert "28岁" not in payload["resume"]["ocr"]

    # 即使传入 model_findings，年龄与期望薪资也必须走本地确定性规则
    assert evaluate_condition(task.hard_filters[0], resume, model_findings=findings).status == "PASS"
    assert evaluate_condition(task.hard_filters[1], resume, model_findings=findings).status == "PASS"


def test_new_greeting_end_to_end_age_and_salary(tmp_path):
    Workbench = _load_workbench_class()
    desk = Workbench(tmp_path / "state", Path(__file__).resolve().parents[1], "http://127.0.0.1:9445", demo=False)
    desk.recognize_resume = Mock(
        return_value=json.dumps({"education": [], "work": [], "decisions": []})
    )
    task = desk.new_greeting_task(
        {"job": "电商运营", "criteria": "25-35岁\n期望薪资不超过15K", "preferences": ""}
    )
    result = desk.evaluate_new_greeting(
        task, "cand-greet", "28岁 | 本科 | 3年经验\n求职期望\n电商运营 | 12-16K"
    )
    assert result["meetsCriteria"] is True
    assert result["decision"]["eligibility_status"] == "PASS"
    assert [item["status"] for item in result["decision"]["conditions"]] == ["PASS", "PASS"]

    rejected = desk.evaluate_new_greeting(
        task, "cand-greet-2", "38岁 | 本科 | 8年经验\n求职期望\n电商运营 | 12-16K"
    )
    assert rejected["meetsCriteria"] is False
    assert rejected["decision"]["eligibility_status"] == "FAIL"
    assert [item["status"] for item in rejected["decision"]["conditions"]] == ["FAIL", "PASS"]


def test_deterministic_age_or_salary_fail_short_circuits_llm():
    # 1. strict_core：年龄确定性 FAIL 直接跳过大模型，并保留准确短因
    strict_task = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("age", "between", [25, 35], "25-35岁"),
            Criterion("job_related_requirement", "verify", "熟悉电商运营", "熟悉电商运营"),
        ],
        soft_preferences=[Criterion("job_related_preference", "verify", "有美妆经验", "有美妆经验")],
        max_checks=10,
        target_success_count=None,
        action="screen",
        decision_mode="strict_core",
    )
    fail_sources = {"ocr": "38岁 | 本科 | 5年经验\n求职期望\n运营 | 12-15K"}
    fail_resume = extract_resume_evidence(fail_sources, candidate_id="c-age-fail")
    model = Mock(return_value=json.dumps({"education": [], "work": [], "decisions": []}))
    updated, findings, status = with_recognized_resume_for_task(fail_resume, "c-age-fail", model, strict_task)
    assert status == "completed"
    assert model.call_count == 0
    report = rank_recruitment_preview(strict_task, [{
        "candidate_id": "c-age-fail",
        "sources": fail_sources,
        "capture_status": "complete",
        "structured_evidence": updated,
        "model_findings": findings,
    }])
    assert len(report["rejected_candidates"]) == 1
    assert report["rejected_candidates"][0]["hard_filters"][0]["status"] == "FAIL"
    assert report["rejected_candidates"][0]["hard_filters"][0]["short_reason"]

    # 2. matrix：必选项年龄 FAIL 直接一票否决跳过 LLM
    must_matrix = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("age", "between", [25, 35], "25-35岁", must_pass=True),
            Criterion("job_related_requirement", "verify", "熟悉电商运营", "熟悉电商运营", weight=8),
        ],
        soft_preferences=[Criterion("job_related_preference", "verify", "有美妆经验", "有美妆经验")],
        max_checks=10,
        target_success_count=None,
        action="screen",
        decision_mode="matrix",
        min_core_percent=60,
    )
    _, _, status = with_recognized_resume_for_task(fail_resume, "c-age-fail", model, must_matrix)
    assert status == "completed"
    assert model.call_count == 0

    # 3. matrix：非必选高权期望薪资 FAIL 导致核心最大占比不足熔断线，跳过 LLM
    weighted_matrix = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("expected_salary", "lte", 15000, "期望薪资不超过15K", weight=6),
            Criterion("job_related_requirement", "verify", "熟悉电商运营", "熟悉电商运营", weight=4),
        ],
        soft_preferences=[],
        max_checks=10,
        target_success_count=None,
        action="screen",
        decision_mode="matrix",
        min_core_percent=70,
    )
    salary_fail = extract_resume_evidence({"ocr": "28岁\n求职期望\n运营 | 20-25K"}, candidate_id="c-sal-fail")
    _, _, status = with_recognized_resume_for_task(salary_fail, "c-sal-fail", model, weighted_matrix)
    assert status == "completed"
    assert model.call_count == 0

    # 4. weighted：核心最大满足率低于阈值跳过 LLM
    weighted_task = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("age", "between", [25, 35], "25-35岁"),
            Criterion("job_related_requirement", "verify", "熟悉电商运营", "熟悉电商运营"),
        ],
        soft_preferences=[],
        max_checks=10,
        target_success_count=None,
        action="screen",
        decision_mode="weighted",
        min_core_percent=70,
    )
    _, _, status = with_recognized_resume_for_task(fail_resume, "c-age-fail", model, weighted_task)
    assert status == "completed"
    assert model.call_count == 0

    # 5. 纯确定性任务（即使全部 PASS）也无需调用 LLM
    pure_task = RecruitmentTask(
        job="运营",
        hard_filters=[
            Criterion("age", "between", [25, 35], "25-35岁"),
            Criterion("expected_salary", "lte", 15000, "期望薪资不超过15K"),
        ],
        soft_preferences=[],
        max_checks=10,
        target_success_count=None,
        action="screen",
        decision_mode="strict_core",
    )
    pass_resume = extract_resume_evidence({"ocr": "28岁\n求职期望\n运营 | 12-15K"}, candidate_id="c-pass")
    _, _, status = with_recognized_resume_for_task(pass_resume, "c-pass", model, pure_task)
    assert status == "completed"
    assert model.call_count == 0

    # 6. 年龄为 UNKNOWN 或 PASS 时，仍需正常调用 LLM 判断语义条件
    for text in ("本科 | 5年经验", "28岁 | 本科 | 5年经验"):
        resume = extract_resume_evidence({"ocr": text}, candidate_id="c-need-llm")
        model.reset_mock()
        _, _, status = with_recognized_resume_for_task(resume, "c-need-llm", model, strict_task)
        assert status == "completed"
        assert model.call_count == 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("优先考虑：25-35岁", [("age", "between", [25, 35])]),
        ("优先考虑：期望薪资不超过15K", [("expected_salary", "lte", 15000)]),
        ("最好25-35岁", [("age", "between", [25, 35])]),
        ("期望薪资不超过15K优先", [("expected_salary", "lte", 15000)]),
    ],
)
def test_preference_prefix_colon_age_and_salary(text, expected):
    task = parse_recruitment_task(f"岗位：运营，本科，{text}")
    assert not task.ambiguous_fields
    assert not task.unsupported_conditions
    assert [(rule.field, rule.operator, rule.value) for rule in task.soft_preferences] == expected
    parsed = parse_task_with_metadata(f"岗位：运营，本科，{text}", enabled=False)
    assert execution_matches(parsed)


def test_new_greeting_preference_age_and_salary(tmp_path):
    Workbench = _load_workbench_class()
    desk = Workbench(tmp_path / "state", Path(__file__).resolve().parents[1], "http://127.0.0.1:9445", demo=False)
    task = desk.new_greeting_task(
        {"job": "电商运营", "criteria": "本科", "preferences": "25-35岁\n期望薪资不超过15K"}
    )
    assert [(rule.field, rule.operator, rule.value) for rule in task.soft_preferences] == [
        ("age", "between", [25, 35]),
        ("expected_salary", "lte", 15000),
    ]

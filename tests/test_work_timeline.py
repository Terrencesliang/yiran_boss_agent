from dataclasses import replace
from datetime import date
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from boss_agent.recommendation import rank_recruitment_preview
from boss_agent.resume_model import with_recognized_resume, with_recognized_resume_for_task
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.task_parser import parse_recruitment_task
from boss_agent.task_schema import Criterion
from boss_agent.work_timeline import extract_work_records, measure_work_months


def test_month_union_scope_and_ongoing_date():
    sources = {"dom": ("工作经历\n2024-01 至 2024-06 岗位：招聘专员｜行业：咨询\n"
                       "2024/04 至 2024/09 岗位：招聘助理，实习\n"
                       "2024年09月 至今 岗位：开发工程师，兼职").replace("｜", "|")}
    as_of = date(2024, 11, 20)
    records = extract_work_records(sources)
    assert [item.kind for item in records] == ["work_unspecified", "internship", "part_time"]
    total = measure_work_months(records, as_of)
    assert (total.minimum, total.maximum) == (11, 11)
    relevant = measure_work_months(records, as_of, category="role", term="招聘")
    assert (relevant.minimum, relevant.maximum) == (9, 9)
    evidence = extract_resume_evidence(sources, as_of=as_of)
    rule = Criterion("experience_months:role:招聘", "between", [0, 12], "招聘经验不超过一年")
    assert evaluate_condition(rule, evidence).status == "PASS"


def test_year_only_and_missing_intervals_do_not_invent_duration():
    records = extract_work_records({"dom": "工作经历\n2023年至2024年 岗位：招聘专员"})
    bounds = measure_work_months(records, date(2026, 1, 1))
    assert (bounds.minimum, bounds.maximum) == (2, 24)
    sources = {"dom": "工作经历\n2023年至2024年 岗位：招聘专员\n曾担任招聘经理"}
    evidence = extract_resume_evidence(sources, as_of=date(2026, 1, 1))
    rule = Criterion("experience_months:role:招聘", "lte", 12, "经验上限")
    assert evaluate_condition(rule, evidence).status == "UNKNOWN"

def test_multiline_role_uses_one_source_span():
    text = "工作经历\n2024-01 至 2024-12\n岗位：人力资源专员"
    records = extract_work_records({"dom": text})
    assert len(records) == 1
    record = records[0]
    assert text[record.evidence.start:record.evidence.end] == record.evidence.quote
    bounds = measure_work_months(records, date(2026, 1, 1), category="role", term="人力资源")
    assert (bounds.minimum, bounds.maximum) == (12, 12)


def period(index, *quotes, related="yes"):
    return {"period_id": index, "related": related, "quotes": list(quotes)}


def response(matches, work=()):
    return json.dumps({"education": [], "work": work, "decisions": [
        {"id": index, "status": "PASS", "evidence": [{"source": "dom", "quote": "不存在的汇总引文"}],
         "periods": rows} for index, rows in enumerate(matches)
    ]})


def duration(sources, rows, *, field="experience_months:客服", op="gte", target=36, work=()):
    rule = Criterion(field, op, target, "经验要求")
    sample = extract_resume_evidence(sources, as_of=date(2026, 12, 17))
    model = Mock(return_value=response([rows], work))
    resume, findings, status = with_recognized_resume(sample, "sample", model, [rule])
    assert status == "completed"
    return evaluate_condition(rule, resume, model_findings=findings)


def test_multiplatform_work_uses_verified_fragments_despite_unlocatable_summary(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "recruitment-workbench"))
    import integration
    from reviews import legacy_criteria

    task = parse_recruitment_task("岗位：电商经理，3年以上天猫店铺运营经验，联系1人")
    first = "甲公司 电商经理 2024.07 - 2026.02\n天猫旗舰店、京东自营旗舰店、抖音多店铺\n负责三平台预算和运营"
    second = "乙公司 国内电商运营 2022.04 - 2024.05\n天猫旗舰店（年GMV1.2亿）\n负责平台店铺的日常基础运营"
    sources = {"ocr": f"28岁\n工作经历\n{first}\n{second}\n教育经历\n2015-2019 本科"}
    work = [{"source": "ocr", "quote": quote, "hr": "unclear"} for quote in (first, second)]
    rows = [period(0, "天猫旗舰店", "负责三平台预算和运营"), period(1, "天猫旗舰店", "负责平台店铺的日常基础运营")]
    request = Mock(return_value=response([rows], work))
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "mock")
    monkeypatch.setattr(integration, "_request_json_completion", request)
    desk = integration.Workbench(tmp_path / "data", tmp_path, "mock://test", mock_dir=tmp_path)
    sample = extract_resume_evidence(sources, as_of=date(2026, 12, 17))
    resume, findings, status = with_recognized_resume_for_task(sample, "sample", desk.recognize_resume, task)
    assert status == "completed"
    prompt, raw, _ = request.call_args.args
    assert "period_id" in prompt and "28岁" not in raw
    assert [part["date"] for part in json.loads(raw)["work_periods"]] == ["2024.07 - 2026.02", "2022.04 - 2024.05"]
    result = rank_recruitment_preview(task, [{"candidate_id": "sample", "sources": sources, "structured_evidence": resume,
                                             "capture_status": "complete", "model_findings": findings}])
    assert result["contact_preview"] == ["sample"]
    candidate = result["ranked_candidates"][0]
    assert candidate["contact_evidence_verified"]
    evidence = {}
    item = legacy_criteria(candidate["hard_filters"], evidence)[0]
    assert item["status"] == "PASS" and item["duration"]["months"] == 46
    assert [part["counted"] for part in item["duration"]["segments"]] == [20, 26]
    assert sum(part["evidence_count"] for part in item["duration"]["segments"]) == len(item["evidence_ids"]) == 6
    for ref in evidence.values():
        assert sources["ocr"][ref["start"]:ref["end"]] == ref["quote"]
    desk.recognize_resume({"resume": sources, "requirements": [{"id": 0, "field": "education_mode"}]})
    assert "period_id" not in request.call_args.args[0]


@pytest.mark.parametrize("op,target,status", [
    ("gte", 36, "PASS"), ("gte", 37, "FAIL"), ("gt", 36, "FAIL"), ("lte", 35, "FAIL"),
    ("equals", 36, "PASS"), ("between", [24, 36], "PASS"),
])
def test_overlapping_and_duplicate_work_counts_each_month_once(op, target, status):
    sources = {"dom": "工作经历\n甲公司 客服 2022.01-2023.12\n乙公司 客服 2023.07-2024.12",
               "ocr": "甲公司 客服 2022.01-2023.12"}
    result = duration(sources, [period(i, "客服") for i in range(3)], op=op, target=target)
    assert result.status == status
    assert result.duration["months"] == result.duration["maximum"] == 36
    assert [part["counted"] for part in result.duration["segments"]] == [24, 12, 0]


@pytest.mark.parametrize("dates,status", [
    ("2024年01月至今", "PASS"), ("2024.02 - 至今", "FAIL"), ("2023-2026", "UNKNOWN"),
    ("2024.02.31-2026.12", "UNKNOWN"), ("2024.01-2026.13", "UNKNOWN"), ("2026.09-2024.01", "UNKNOWN"),
    ("2027.01-2030.12", "UNKNOWN"), ("未提供日期", "UNKNOWN"),
])
def test_dates_use_resume_reference_date_and_uncertainty(dates, status):
    result = duration({"dom": f"工作经历\n甲公司 客服 {dates}"}, [period(0, "客服")], field="experience_months")
    assert result.status == status


@pytest.mark.parametrize("rows", [
    [], None, [period(0, "客服专员")], [period(0, "客服主管")], [period(0, "甲公司")],
    [period(0, "财务"), period(0, "财务")], [period(0, "财务", related="unclear")],
    [period(0, "2020.01-2023.12")], [period(0, "负责客服")], [period(1, "财务")],
])
def test_summary_pass_cannot_replace_same_job_evidence(rows):
    text = ("工作经历\n甲公司 财务 2020.01-2023.12\n未负责客服\n乙公司 客服专员 2024.01-2024.12\n"
            "求职意向\n客服主管\n项目经历\n2020.01-2024.12 财务\n教育经历\n2010-2014 财务")
    result = duration({"dom": text}, rows)
    assert result.status == "UNKNOWN" and not result.evidence


def test_conflicting_dates_across_sources_are_not_added_together():
    result = duration({"dom": "甲公司 客服 2020.01-2021.12", "ocr": "甲公司 客服 2022.01-2023.12"},
                      [period(0, "客服"), period(1, "客服")])
    assert result.status == "UNKNOWN" and "日期冲突" in result.reason


@pytest.mark.parametrize("reported", [True, False])
def test_undated_work_keeps_upper_bound_unknown(reported):
    text = "工作经历\n甲公司 客服 2024.01-2024.12\n曾担任客服主管"
    work = [{"source": "dom", "quote": "曾担任客服主管", "hr": "unclear"}] if reported else []
    result = duration({"dom": text}, [period(0, "客服")], work=work)
    assert result.status == "UNKNOWN"
    assert result.duration["months"] == 12 and result.duration["maximum"] is None


def test_education_industry_work_and_multiline_role_stay_in_the_correct_period():
    text = ("工作经历\n甲教育科技公司 2021.01-2023.12\n岗位：客服\n2024.01-2024.12\n岗位：财务\n"
            "教育经历\n2010.01-2014.12 客服")
    result = duration({"dom": text}, [period(0, "岗位：客服"), period(1, "岗位：财务", related="no")])
    assert result.status == "PASS" and result.duration["maximum"] == 36
    assert duration({"dom": text}, [period(1, "岗位：客服")], target=12).status == "UNKNOWN"


def test_date_fragment_alone_cannot_prove_work():
    result = duration({"dom": "工作经历\n甲公司 2022年01月至今"}, [period(0, "至今")])
    assert result.status == "UNKNOWN"


@pytest.mark.parametrize("mode", ["strict_all", "matrix"])
def test_core_and_bonus_duration_are_independent(mode):
    task = replace(parse_recruitment_task("岗位：客服，3年以上客服经验"), decision_mode=mode,
                   soft_preferences=[Criterion("experience_months:duty:财务", "gte", 36, "财务经验至少三年")])
    sources = {"dom": "工作经历\n甲公司 客服 2024.01-至今\n乙公司 财务 2022.01-2023.12"}
    sample = extract_resume_evidence(sources, as_of=date(2026, 12, 17))
    core = [period(0, "客服"), period(1, "财务", related="no")]
    bonus = [period(0, "客服", related="no"), period(1, "财务")]
    replies = [response([core]), response([bonus])] if mode == "matrix" else [response([core, bonus])]
    model = Mock(side_effect=replies)
    resume, findings, status = with_recognized_resume_for_task(sample, "sample", model, task)
    assert status == "completed" and model.call_count == len(replies)
    results = [evaluate_condition(rule, resume, model_findings=findings) for rule in task.hard_filters + task.soft_preferences]
    assert [(r.status, r.duration["months"]) for r in results] == [("PASS", 36), ("FAIL", 24)]

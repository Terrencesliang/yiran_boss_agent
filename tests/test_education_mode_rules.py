"""学历学习形式（是否全日制）与专升本归类判定规则测试。"""

from datetime import date
import json

import pytest

from boss_agent.candidate_adapter import adapt_recommend_candidate
from boss_agent.candidate_evidence import evidence_report
from boss_agent.recommendation import _scoring_dimensions, rank_recruitment_preview
from boss_agent.resume_model import requirement_key, with_recognized_resume
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.shadow_rule_engine import evaluate_shadow
from boss_agent.task_parser import parse_recruitment_task
from boss_agent.task_schema import Criterion
from test_browser_recruitment_preview import detail


FULL_TIME_RULE = Criterion("education_mode", "equals", "full_time", "学习形式：全日制")
PART_TIME_RULE = Criterion("education_mode", "equals", "part_time", "学习形式：非全日制")


@pytest.mark.parametrize("text,expected_full_time", [
    # 规则 1：显式非全日制与包含式关键词优先于起止年限
    ("教育经历\n某大学 软件工程 非全日制本科 2020 - 2024", "FAIL"),
    ("教育经历\n某学院 市场营销 非全日制大专 2020 - 2023", "FAIL"),
    ("教育经历\n湖南某某开放大学\n2020-2024\n软件工程 · 本科", "FAIL"),
    ("教育经历\n湖南某某开放大学\n软件工程\n本科 2020 - 2024", "FAIL"),
    ("教育经历\n国家开放大学 市场营销 大专 2020 - 2023", "FAIL"),
    ("教育经历\n某大学 会计学 自考本科 2020 - 2024", "FAIL"),
    ("教育经历\n某大学 工商管理 函授大专 2020 - 2023", "FAIL"),
    # 避免“邮电大学”等正常校名误命中“电大”
    ("教育经历\n北京邮电大学 计算机科学与技术 本科 2020 - 2024", "PASS"),
    # 显式全日制优先
    ("教育经历\n某大学 全日制本科", "PASS"),
    ("教育经历\n某大学 全日制硕士 2024 - 2026", "PASS"),
    # 规则 2：大专起止满 3 年默认全日制，不足 3 年保持 UNKNOWN
    ("教育经历\n某职业技术学院 市场营销 大专 2020 - 2023", "PASS"),
    ("教育经历\n某职业技术学院 市场营销 大专 2021 - 2023", "UNKNOWN"),
    # 规则 3：本科起止满 4 年默认全日制，不足 4 年保持 UNKNOWN
    ("教育经历\n某大学 计算机科学与技术 本科 2020 - 2024", "PASS"),
    ("教育经历\n某医科大学 临床医学 本科 2019 - 2024", "PASS"),
    ("教育经历\n某大学 市场营销 本科 2022 - 2024", "UNKNOWN"),
])
def test_education_mode_rules_local_engine(text, expected_full_time):
    resume = extract_resume_evidence({"dom": text})
    finding = evaluate_condition(FULL_TIME_RULE, resume)
    assert finding.status == expected_full_time
    if expected_full_time != "UNKNOWN":
        assert finding.evidence
        for item in finding.evidence:
            assert text[item.start:item.end] == item.quote


def test_explicit_mode_wins_over_year_conflict_on_same_record():
    sources = {
        "dom": "教育经历\n样例大学 软件工程 全日制本科 2020 - 2024",
        "ocr": "教育经历\n样例大学 软件工程 本科 2020 - 2025",
    }
    resume = extract_resume_evidence(sources)
    assert evaluate_condition(FULL_TIME_RULE, resume).status == "PASS"

    non_full_sources = {
        "dom": "教育经历\n湖南某某开放大学 软件工程 本科 2020 - 2024",
        "ocr": "教育经历\n湖南某某开放大学 软件工程 本科 2020 - 2025",
    }
    resume_non_full = extract_resume_evidence(non_full_sources)
    assert evaluate_condition(FULL_TIME_RULE, resume_non_full).status == "FAIL"
    assert evaluate_condition(PART_TIME_RULE, resume_non_full).status == "PASS"


def test_upgrade_to_bachelor_is_treated_as_associate_and_separate_records():
    # 单段专升本按大专处理，不满足本科/全日制本科
    for line in (
        "教育经历\n某大学 软件工程 专升本 2022 - 2024",
        "教育经历\n某大学 软件工程 本科（专升本） 2022 - 2024",
    ):
        resume = extract_resume_evidence({"dom": line})
        assert evaluate_condition(Criterion("education_level", "equals", "associate", "大专"), resume).status == "PASS"
        assert evaluate_condition(Criterion("education_level", "gte", "bachelor", "本科及以上"), resume).status == "FAIL"

    # 双段经历（3年大专 + 2年专升本）：专是专，本是本，不合并年限
    both = (
        "教育经历\n"
        "甲职业学院 市场营销 大专 2019 - 2022\n"
        "乙大学 市场营销 本科（专升本） 2022 - 2024"
    )
    associate_task = parse_recruitment_task("岗位：运营专员，全日制大专及以上")
    associate_result = rank_recruitment_preview(associate_task, [{"candidate_id": "c1", "sources": {"dom": both}}])
    assert associate_result["summary"]["qualified"] == 1
    assert associate_result["ranked_candidates"][0]["contact_evidence_verified"] is True

    bachelor_task = parse_recruitment_task("岗位：运营专员，全日制本科")
    bachelor_result = rank_recruitment_preview(bachelor_task, [{"candidate_id": "c1", "sources": {"dom": both}}])
    assert bachelor_result["summary"]["qualified"] == 0
    assert len(bachelor_result["rejected_candidates"]) == 1


def test_rank_preview_verifies_source_support_for_inferred_full_time():
    associate_task = parse_recruitment_task("岗位：运营专员，全日制大专及以上")
    res_assoc = rank_recruitment_preview(
        associate_task,
        [{"candidate_id": "c-assoc", "sources": {"dom": "教育经历\n某职业学院 电商运营 大专 2020 - 2023"}}],
    )
    assert res_assoc["summary"]["qualified"] == 1
    assert res_assoc["ranked_candidates"][0]["contact_evidence_verified"] is True

    bachelor_task = parse_recruitment_task("岗位：研发助理，全日制本科")
    res_bach = rank_recruitment_preview(
        bachelor_task,
        [{"candidate_id": "c-bach", "sources": {"dom": "教育经历\n某大学 计算机科学与技术 本科 2020 - 2024"}}],
    )
    assert res_bach["summary"]["qualified"] == 1
    assert res_bach["ranked_candidates"][0]["contact_evidence_verified"] is True


@pytest.mark.parametrize("dom,task_text,expected_status", [
    ("教育经历\n某职业学院 市场营销 大专 2020 - 2023", "岗位：运营，全日制大专及以上", "PASS"),
    ("教育经历\n某大学 软件工程 本科 2020 - 2024", "岗位：开发，全日制本科", "PASS"),
    ("教育经历\n湖南某某开放大学\n2020-2024\n软件工程 · 本科", "岗位：开发，全日制本科", "FAIL"),
    ("教育经历\n某大学 软件工程 本科（专升本） 2022 - 2024", "岗位：开发，全日制本科", "FAIL"),
])
def test_shadow_engine_matches_education_mode_rules(dom, task_text, expected_status):
    task = parse_recruitment_task(task_text)
    record = detail("s1", dom)
    candidate = adapt_recommend_candidate({"candidateId": "s1"}, {"opened": True, "candidateId": "s1"}, record).to_ranking_input()
    report = evidence_report(candidate, "batch-edu", date(2026, 1, 1), task=task)
    shadow = evaluate_shadow(task, report, candidate, _scoring_dimensions(task, []))
    assert shadow["status"] == expected_status
    for item in shadow["criteria"]:
        if item["status"] in {"PASS", "FAIL"}:
            assert item["evidence_ids"]


def test_model_findings_unknown_falls_back_on_single_education_record():
    quote = "某职业学院 市场营销 大专 2020 - 2023"
    sources = {"ocr_text": f"教育经历\n{quote}"}
    resume = extract_resume_evidence(sources, candidate_id="m1", capture_status="complete")
    rule = FULL_TIME_RULE

    def fake_model(_payload):
        return json.dumps({
            "education": [{
                "source": "ocr_text",
                "quote": quote,
                "fields": {
                    "education_level": "大专",
                    "education_start_year": "2020",
                    "graduation_year": "2023",
                },
            }],
            "work": [],
            "decisions": [{
                "id": 0,
                "status": "UNKNOWN",
                "reason": "简历未写明是否全日制",
                "evidence": [],
            }],
        }, ensure_ascii=False)

    updated, findings, status = with_recognized_resume(resume, "m1", fake_model, [rule])
    assert status == "completed"
    assert findings[requirement_key(rule)].status == "UNKNOWN"
    evaluated = evaluate_condition(rule, updated, model_findings=findings)
    assert evaluated.status == "PASS"
    assert "默认判定为全日制" in evaluated.reason

    # 包含式非全日制学校名（湖南某某开放大学）在 AI 返回 UNKNOWN 时兜底判 FAIL
    open_univ_quote = "湖南某某开放大学 软件工程 本科 2020 - 2024"
    open_resume = extract_resume_evidence({"ocr_text": f"教育经历\n{open_univ_quote}"}, candidate_id="m2", capture_status="complete")

    def fake_open_univ_model(_payload):
        return json.dumps({
            "education": [{
                "source": "ocr_text",
                "quote": open_univ_quote,
                "fields": {
                    "school": "湖南某某开放大学",
                    "education_level": "本科",
                    "education_start_year": "2020",
                    "graduation_year": "2024",
                },
            }],
            "work": [],
            "decisions": [{
                "id": 0,
                "status": "UNKNOWN",
                "reason": "未明确写学习形式",
                "evidence": [],
            }],
        }, ensure_ascii=False)

    updated_open, open_findings, open_status = with_recognized_resume(open_resume, "m2", fake_open_univ_model, [rule])
    assert open_status == "completed"
    evaluated_open = evaluate_condition(rule, updated_open, model_findings=open_findings)
    assert evaluated_open.status == "FAIL"


def test_workbench_recognize_resume_prompt_includes_new_education_rules(tmp_path, monkeypatch):
    import integration

    captured = {}

    def fake_completion(prompt, user_content, model, **_kwargs):
        captured["prompt"] = prompt
        return json.dumps({"education": [], "work": [], "decisions": []})

    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "demo-model")
    monkeypatch.setattr(integration, "_request_json_completion", fake_completion)
    wb = integration.Workbench(tmp_path / "data", tmp_path, "http://127.0.0.1:9222")
    wb.recognize_resume({"resume": {"ocr_text": "教育经历\n某职业学院 大专 2020-2023"}, "requirements": []})
    prompt = captured["prompt"]
    assert "大专学历起止满 3 年" in prompt
    assert "本科学历起止满 4 年" in prompt
    assert "湖南某某开放大学" in prompt
    assert "专升本按专科处理" in prompt
    assert "有显式以显式为准" in prompt

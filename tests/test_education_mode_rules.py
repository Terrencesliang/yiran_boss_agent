"""学历学习形式（是否全日制）与专升本归类判定规则测试。"""

from dataclasses import replace
from datetime import date
import json
from pathlib import Path

import pytest

from boss_agent.candidate_adapter import adapt_recommend_candidate
from boss_agent.candidate_evidence import evidence_report
from boss_agent.recommendation import _scoring_dimensions, rank_recruitment_preview
from boss_agent.resume_model import recognize_resume, requirement_key, with_recognized_resume
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.shadow_rule_engine import evaluate_shadow
from boss_agent.task_parser import education_requirement, parse_recruitment_task
from boss_agent.semantic_task_parser import parse_task_with_metadata
from boss_agent.task_schema import ConditionGroup, Criterion, iter_criteria
from boss_agent.task_snapshot import anchors_complete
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
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "recruitment-workbench"))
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
    assert "复合岗位要求" in prompt
    assert "社团经历" in prompt


COMPOUND = "全日制本科及计算机相关专业或双一流院校无专业限制"


@pytest.mark.parametrize("enabled", [False, True])
def test_compound_degree_keeps_one_core_condition_and_uses_verified_years(enabled):
    parsed = parse_task_with_metadata(COMPOUND, enabled=enabled, select=True,
                                      client=lambda *args, **kwargs: '{"accepted_ids":[0]}')
    task = replace(parsed.task, job="测试岗位", decision_mode="strict_core")
    assert len(task.hard_filters) == 1 and anchors_complete(task, parsed.metadata)
    rules = list(iter_criteria(task.hard_filters[0]))
    assert [rule.field for rule in rules] == ["education_mode", "education_level", "major_group", "school"]
    dom = "示例大学\n2022 - 2026\n\n计算机科学与技术 • 本科"
    sources = {"dom": dom, "ocr": "22岁 | 本科 | 26年应届生"}
    response = {"education": [{"source": "dom", "quote": dom, "fields": {
        "school": "示例大学", "education_level": "本科", "major": "计算机科学与技术",
    }}], "work": [], "decisions": [{"id": i, "status": "UNKNOWN", "evidence": []} for i in range(4)]}
    resume, findings, _ = with_recognized_resume(extract_resume_evidence(sources), "s",
                                                lambda _: json.dumps(response), rules)
    report = rank_recruitment_preview(task, [{"candidate_id": "s", "sources": sources, "capture_status": "complete",
                                              "structured_evidence": resume, "model_findings": findings}])
    row = report["ranked_candidates"][0]
    assert row["contact_evidence_verified"]
    assert "满4年" in row["hard_filters"][0]["children"][0]["reason"]
    legacy = Criterion("job_related_requirement", "verify", COMPOUND, COMPOUND)
    assert evaluate_condition(legacy, resume, model_findings={}).status == "PASS"


@pytest.mark.parametrize("level,period,mode,proposal,expected", [
    ("本科", "", "全日制", "FAIL", "PASS"),
    ("本科", "2022-2026", "", "UNKNOWN", "PASS"),
    ("大专", "2023-2026", "", "FAIL", "PASS"),
    ("本科", "2022-2026", "非全日制", "PASS", "FAIL"),
    ("本科", "2022-2026", "函授", "PASS", "FAIL"),
    ("本科", "2023-2026", "", "PASS", "UNKNOWN"),
    ("大专", "", "", "PASS", "UNKNOWN"),
])
def test_verified_record_checks_model_mode_and_masked_ocr(level, period, mode, proposal, expected):
    text = f"22岁 | 示例大学 {mode}{level} {period}"
    sources = {"ocr": text}

    def model(payload):
        quote = payload["resume"]["ocr"]
        assert "22岁" not in quote
        ref = {"source": "ocr", "quote": quote}
        return json.dumps({"education": [{**ref, "fields": {"education_level": level, "school": "示例大学"}}],
                           "work": [], "decisions": [{"id": 0, "status": proposal, "evidence": [ref]}]})

    resume, findings, _ = with_recognized_resume(extract_resume_evidence(sources), "s", model, [FULL_TIME_RULE])
    original = findings[requirement_key(FULL_TIME_RULE)]
    assert original.status == proposal and original.evidence
    checked = evaluate_condition(FULL_TIME_RULE, resume, model_findings=findings)
    assert checked.status == expected
    for ref in [*original.evidence, *checked.evidence, *resume.observations]:
        assert text[ref.start:ref.end] == ref.quote and "22岁" not in ref.quote


def test_degree_and_study_mode_cannot_come_from_different_records():
    task = parse_recruitment_task("岗位：开发，全日制本科")
    records = [("甲职业学院", "大专", "2019-2022"), ("乙大学", "本科", "非全日制 2022-2026")]
    sources = {"dom": "\n".join(" ".join(record) for record in records)}
    response = {"education": [{"source": "dom", "quote": " ".join(row),
                               "fields": {"school": row[0], "education_level": row[1]}} for row in records],
                "work": [], "decisions": [{"id": i, "status": "PASS", "evidence": [
                    {"source": "dom", "quote": " ".join(records[i])}]} for i in range(2)]}
    resume, findings, _ = with_recognized_resume(extract_resume_evidence(sources), "s",
                                                lambda _: json.dumps(response), task.hard_filters)
    report = rank_recruitment_preview(task, [{"candidate_id": "s", "sources": sources, "capture_status": "complete",
                                              "structured_evidence": resume, "model_findings": findings}])
    assert report["summary"]["unqualified"] == 1


@pytest.mark.parametrize("quote", ["███", "不存在的硕士学位"])
def test_mask_only_or_fabricated_references_are_not_evidence(quote):
    response = {"education": [], "work": [], "decisions": [{"id": 0, "status": "PASS",
                 "evidence": [{"source": "ocr", "quote": quote}]}]}
    _, findings, _ = with_recognized_resume(extract_resume_evidence({"ocr": "22岁 | 本科"}), "s",
                                           lambda _: json.dumps(response), [FULL_TIME_RULE])
    assert findings[requirement_key(FULL_TIME_RULE)].status == "UNKNOWN"


@pytest.mark.parametrize("level,mode,expected", [
    ("本科", "全日制", "PASS"),
    ("本科", "非全日制", "FAIL"),
    ("大专", "全日制", "FAIL"),
])
def test_school_exception_only_waives_major(level, mode, expected):
    condition = parse_recruitment_task(COMPOUND).hard_filters[0]
    rules = list(iter_criteria(condition))
    fields = {"school": "南方科技大学", "education_level": level, "education_mode": mode, "major": "会计学"}
    quote = " ".join(fields.values())
    response = {"education": [{"source": "dom", "quote": quote, "fields": fields}], "work": [],
                "decisions": [{"id": 3, "status": "FAIL", "evidence": [{"source": "dom", "quote": "南方科技大学"}]}]}
    resume, findings, _ = with_recognized_resume(extract_resume_evidence({"dom": quote}), "s",
                                                lambda _: json.dumps(response), rules)
    assert evaluate_condition(condition, resume, model_findings=findings).status == expected


@pytest.mark.parametrize("suffix", ["无专业要求", "无专业限制", "专业不限", "不限专业", "不限制专业"])
@pytest.mark.parametrize("enabled", [True, False])
def test_school_waiver_phrases_share_one_rule(suffix, enabled, monkeypatch):
    monkeypatch.setenv("BOSS_TASK_AI_MODEL", "test")
    raw = "全日制本科及计算机相关专业或双一流院校" + suffix
    parsed = parse_task_with_metadata(raw, enabled=enabled, select=True,
                                      client=lambda *args, **kwargs: '{"accepted_ids":[0]}')
    assert parsed.metadata["mode"] == ("ai" if enabled else "rule")
    assert anchors_complete(parsed.task, parsed.metadata)
    rule, = parsed.task.hard_filters
    assert [leaf.field for leaf in iter_criteria(rule)] == ["education_mode", "education_level", "major_group", "school"]
    assert rule.operator == "AND" and rule.conditions[-1].operator == "OR"


@pytest.mark.parametrize("school,major,expected", [
    ("深圳大学", "英语", "FAIL"), ("重庆移通学院", "工商管理", "FAIL"),
    ("南方科技大学", "英语", "PASS"), ("深圳大学", "计算机科学与技术", "PASS"),
    ("未收录大学", "工商管理", "UNKNOWN"), ("深圳大学", "未收录专业", "UNKNOWN"),
])
def test_catalog_overrides_model_and_old_snapshot(school, major, expected):
    raw = "全日制本科及计算机相关专业或双一流院校无专业要求"
    task = replace(parse_recruitment_task("岗位：销售，" + raw + "\n有销售经验"), decision_mode="strict_core", action="greet", target_success_count=1)
    education = f"{school}\n2021 - 2025\n{major} • 本科"
    sources = {"dom": education + "\n销售专员 10个月"}
    rules = [rule for condition in task.hard_filters for rule in iter_criteria(condition)]

    def model(payload):
        decisions = []
        for item in payload["requirements"]:
            if item["field"] == "major_group":
                if major == "未收录专业":
                    status, reason, evidence = "UNKNOWN", "专业未收录，待人工核实", []
                elif major == "计算机科学与技术":
                    status, reason, evidence = "PASS", "计算机科学与技术属于计算机类", [{"source": "dom", "quote": education}]
                else:
                    status, reason, evidence = "FAIL", f"{major}与计算机类无关", [{"source": "dom", "quote": education}]
            else:
                status, reason = "PASS", "应判FAIL"
                evidence = [{"source": "dom", "quote": "销售专员" if item["field"] == "job_related_requirement"
                             else education}]
            decisions.append({"id": item["id"], "status": status, "reason": reason, "evidence": evidence})
        return json.dumps({"education": [{"source": "dom", "quote": education,
                            "fields": {"school": school, "education_level": "本科", "major": major}}],
                           "work": [], "decisions": decisions})

    resume, findings, _ = with_recognized_resume(extract_resume_evidence(sources), "s", model, rules)
    legacy = Criterion("job_related_requirement", "verify", raw, raw)
    assert evaluate_condition(legacy, resume, model_findings=findings).status == expected
    candidate = {"candidate_id": "s", "sources": sources, "capture_status": "complete",
                 "structured_evidence": resume, "model_findings": findings}
    result = rank_recruitment_preview(task, [candidate])
    row, = result["ranked_candidates"] + result["review_candidates"] + result["rejected_candidates"]
    assert row["eligibility_status"] == expected
    assert bool(result["contact_preview"]) == (expected == "PASS")
    assert "应判FAIL" not in row["hard_filters"][0]["reason"]


def test_comma_separated_computer_major_or_double_first_class_matches_software_engineering():
    # 「计算机专业」在目录中无同名具体专业，应解析为专业大类「计算机类」，避免把软件工程误判为不符合
    task = parse_recruitment_task("岗位：AI电商运营助理，全日制本科，计算机专业或双一流院校")
    or_group = next(item for item in task.hard_filters if isinstance(item, ConditionGroup) and item.operator == "OR")
    assert or_group.conditions[0].field == "major_group"
    assert or_group.conditions[0].value == "计算机类"
    assert or_group.conditions[1].field == "school" and or_group.conditions[1].value == "双一流院校"

    dom = "教育经历\n河南开封科技传媒学院\n2022 - 2026\n\n软件工程 • 本科\n本科"
    result = rank_recruitment_preview(task, [{"candidate_id": "c1", "sources": {"dom": dom}}])
    assert result["summary"]["qualified"] == 1
    assert not result["rejected_candidates"]

    waiver_task = parse_recruitment_task("岗位：AI电商运营助理，全日制本科，计算机相关专业或双一流院校无专业要求")
    waiver_or = next(item for item in waiver_task.hard_filters if isinstance(item, ConditionGroup) and item.operator == "OR")
    assert waiver_or.conditions[0].field == "major_group" and waiver_or.conditions[0].value == "计算机类"
    assert waiver_or.conditions[1].field == "school" and waiver_or.conditions[1].value == "双一流院校"


def test_ai_major_judgment_receives_catalog_reference_and_survives_school_or_group():
    # 即使条件为非目录简称的 major 与双一流院校的 OR 组合，AI 也应收到目录参考且其 major 判定不被丢弃
    dom = "教育经历\n河南开封科技传媒学院\n2022 - 2026\n\n软件工程 • 本科\n本科"
    major_rule = Criterion("major", "equals", "计算机", "计算机专业或双一流院校")
    school_rule = Criterion("school", "verify", "双一流院校", "计算机专业或双一流院校")
    group = ConditionGroup("OR", [major_rule, school_rule])
    captured = {}

    def model(payload):
        captured.update(payload)
        return json.dumps({
            "education": [{"source": "dom", "quote": "河南开封科技传媒学院\n2022 - 2026\n\n软件工程 • 本科\n本科",
                           "fields": {"school": "河南开封科技传媒学院", "major": "软件工程", "education_level": "本科"}}],
            "work": [],
            "decisions": [{"id": 0, "status": "PASS", "reason": "软件工程归属计算机类，满足要求",
                           "evidence": [{"source": "dom", "quote": "软件工程 • 本科"}]}],
        })

    resume, findings, status = with_recognized_resume(
        extract_resume_evidence({"dom": dom}), "c1", model, [major_rule, school_rule]
    )
    assert status == "completed"
    ref = captured.get("catalog_reference") or {}
    assert any(item["raw"] == "软件工程" and item["major_group"] == "计算机类" for item in ref.get("majors", []))
    assert any(item["school"] == "河南开封科技传媒学院" and item["double_first_class"] is False
               for item in ref.get("schools", []))
    finding = evaluate_condition(group, resume, model_findings=findings)
    assert finding.status == "PASS"
    assert finding.children[0].status == "PASS" and finding.children[1].status == "FAIL"


def test_ai_can_pass_adjacent_major_like_artificial_intelligence_under_computer_group():
    # 教育部目录将「人工智能」划在电子信息类，但 AI 参考目录后判定其满足计算机类要求时，规则层不得硬覆盖为 FAIL
    task = parse_recruitment_task("岗位：AI电商运营助理，全日制本科，计算机专业或双一流院校")
    dom = "教育经历\n广东石油化工学院\n2022 - 2026\n\n人工智能 • 本科"
    rules = [rule for condition in task.hard_filters for rule in iter_criteria(condition)]
    captured = {}

    def model(payload):
        captured.update(payload)
        decisions = []
        for item in payload["requirements"]:
            if item["field"] == "major_group":
                decisions.append({
                    "id": item["id"], "status": "PASS",
                    "reason": "人工智能在招聘业务上属于计算机相关专业，满足要求",
                    "evidence": [{"source": "dom", "quote": "人工智能 • 本科"}],
                })
            else:
                decisions.append({
                    "id": item["id"], "status": "PASS", "reason": "满足条件",
                    "evidence": [{"source": "dom", "quote": "广东石油化工学院\n2022 - 2026\n\n人工智能 • 本科"}],
                })
        return json.dumps({
            "education": [{"source": "dom", "quote": "广东石油化工学院\n2022 - 2026\n\n人工智能 • 本科",
                           "fields": {"school": "广东石油化工学院", "major": "人工智能", "education_level": "本科"}}],
            "work": [], "decisions": decisions,
        })

    resume, findings, status = with_recognized_resume(extract_resume_evidence({"dom": dom}), "wjh", model, rules)
    assert status == "completed"
    ref = captured.get("catalog_reference") or {}
    assert any(item["raw"] == "人工智能" and item["major_group"] == "电子信息类" for item in ref.get("majors", []))
    result = rank_recruitment_preview(task, [{"candidate_id": "wjh", "sources": {"dom": dom},
                                              "capture_status": "complete", "structured_evidence": resume,
                                              "model_findings": findings}])
    assert result["summary"]["qualified"] == 1
    or_finding = next(item for item in result["ranked_candidates"][0]["hard_filters"] if item["field"] == "OR")
    assert or_finding["status"] == "PASS"
    assert "人工智能" in or_finding["reason"]
    assert or_finding["children"][0]["status"] == "PASS" and or_finding["children"][1]["status"] == "FAIL"


def test_model_evidence_cross_source_partial_and_ellipsis_recovery():
    dom = "经历概览\n智能客服差评自动回复与补救 Agent\n南昌职业大学 2022 - 2026 软件工程技术 • 本科"
    ocr = (
        "1、RPA 自动化开发：熟练使用影刀 RPA 进行流程设计、元素定位与控件识别，具备跨平台电商后台自动化的实际落地经验。\n"
        "个人职责：\n"
        "1. 搭建影刀 RPA 多平台差评自动抓取流程，每 2 小时自动登录天猫/京东评价管理后台，筛选差评/中评列表。"
    )
    rule = Criterion("hands_on_tools", "has_any", ["具备电商AI自动化"], "具备电商AI自动化实操经验")
    sources = {"dom": dom, "ocr": ocr}

    # 模型把 ocr 里的句子误标成 dom，并附带一条省略号句和一条不可定位句，应跨来源定位并保留有效证据
    response = {
        "education": [], "work": [],
        "decisions": [{
            "id": 0, "status": "PASS", "reason": "具备影刀 RPA 与天猫/京东电商自动化落地经验",
            "evidence": [
                {"source": "dom", "quote": "搭建影刀 RPA 多平台差评自动抓取流程，每 2 小时自动登录天猫/京东评价管理后台"},
                {"source": "dom", "quote": "熟练使用影刀 RPA 进行流程设计...具备跨平台电商后台自动化的实际落地经验"},
                {"source": "dom", "quote": "这是一段完全不存在的编造总结"},
            ],
        }],
    }
    resume, findings, status = with_recognized_resume(extract_resume_evidence(sources), "ctm",
                                                      lambda _: json.dumps(response), [rule])
    assert status == "completed"
    finding = evaluate_condition(rule, resume, model_findings=findings)
    assert finding.status == "PASS"
    assert len(finding.evidence) == 2
    assert all(ref.source == "ocr" for ref in finding.evidence)
    assert all(ocr[ref.start:ref.end] == ref.quote for ref in finding.evidence)

    # 若全部证据均为编造文字，仍必须拦截为 UNKNOWN
    fabricated = {
        "education": [], "work": [],
        "decisions": [{"id": 0, "status": "PASS", "reason": "编造通过",
                       "evidence": [{"source": "dom", "quote": "完全不存在于任何来源的编造证据"}]}],
    }
    resume2, findings2, _ = with_recognized_resume(extract_resume_evidence(sources), "ctm",
                                                   lambda _: json.dumps(fabricated), [rule])
    assert evaluate_condition(rule, resume2, model_findings=findings2).status == "UNKNOWN"


def test_human_readable_concise_and_numbered_group_reasons():
    # 1. 专业已通过但本科未满4年：只展示卡住项，不混入已通过的学历/专业或无关的双一流分支
    rule = education_requirement("全日制本科及计算机相关专业或双一流院校无专业限制", "核心学历要求")
    short_cs = extract_resume_evidence({"dom": "教育经历\n中山大学新华学院\n2023 - 2025\n数字媒体技术 | 本科"})
    finding = evaluate_condition(rule, short_cs)
    assert finding.status == "UNKNOWN"
    assert finding.reason == "本科未满4年（2年），待核实是否全日制"

    # 2. 多项卡住（本科未满4年 + 专业不符 + 院校未查到）：按编号分点列出
    short_non_cs = extract_resume_evidence({"dom": "教育经历\n中山大学新华学院\n2023 - 2025\n英语 | 本科"})
    multi = evaluate_condition(rule, short_non_cs)
    assert multi.status == "UNKNOWN"
    assert multi.reason == (
        "1. 本科未满4年（2年），待核实是否全日制\n"
        "2. 专业归属外国语言文学类\n"
        "3. 未查到院校「中山大学新华学院」"
    )

    # 3. 缺省单字段提示带具体中文名，不再出现“观测值”术语
    missing_level = evaluate_condition(Criterion("education_level", "gte", "bachelor", "本科及以上"),
                                       extract_resume_evidence({"dom": "工作经历\n运营专员"}))
    assert missing_level.status == "UNKNOWN" and missing_level.reason == "未写明学历"


def test_club_activity_dates_never_pollute_education_start_year():
    from datetime import date
    from boss_agent.candidate_evidence import evidence_report

    # 覆盖“教育经历 + 社团经历 + 经历概览”典型 BOSS 简历（多行与 OCR 同行两种排版）
    dom = (
        "期望职位\n深圳 跨境电商运营\n"
        "工作经历\n深圳朝闻道智能科技有限公司 产品运营 2026.07 - 至今\n"
        "项目经验\n掌上大学校园商城 校内运营 2026.02 - 2026.05\n"
        "教育经历\n广西民族大学\n2022 - 2026\n人工智能 • 本科\n省部共建\n"
        "社团经历\n校园动物保护协会线下义卖 负责人\n2023.03 - 2025.09\n"
        "经历概览\n广西民族大学\n2022 - 2026\n人工智能 • 本科\n本科"
    )
    ocr = (
        "教育经历\n广西民族大学 | 人工智能 | 本科 2022 - 2026\n省部共建\n"
        "社团经历 校园动物保护协会线下义卖 | 负责人 2023.03 - 2025.09"
    )
    sources = {"dom": dom, "ocr": ocr}

    # 1. 本地结构化提取不得把社团经历 2023.03 - 2025.09 识别为入学/毕业年份
    resume = extract_resume_evidence(sources, candidate_id="chenyujia", capture_status="complete")
    assert {fact.value for fact in resume.facts["education_start_year"]} == {"2022"}
    assert {fact.value for fact in resume.facts["graduation_year"]} == {2026}
    assert evaluate_condition(FULL_TIME_RULE, resume).status == "PASS"

    # 2. AI 识别若错把社团经历单独输出、跨段引用或填错入学年份，后端校验均应拦断并保持唯一入学年份 2022
    cross_quote = (
        "广西民族大学 | 人工智能 | 本科 2022 - 2026\n省部共建\n"
        "社团经历 校园动物保护协会线下义卖 | 负责人 2023.03 - 2025.09"
    )
    ai_payload = {
        "education": [
            {
                "source": "dom",
                "quote": "广西民族大学\n2022 - 2026\n人工智能 • 本科\n本科",
                "fields": {
                    "school": "广西民族大学",
                    "major": "人工智能",
                    "education_level": "本科",
                    "education_start_year": "2022",
                    "graduation_year": "2026",
                },
            },
            {
                "source": "ocr",
                "quote": cross_quote,
                "fields": {
                    "school": "广西民族大学",
                    "major": "人工智能",
                    "education_level": "本科",
                    "education_start_year": "2023",
                    "graduation_year": "2026",
                },
            },
            {
                "source": "dom",
                "quote": "校园动物保护协会线下义卖 负责人\n2023.03 - 2025.09",
                "fields": {
                    "education_start_year": "2023",
                    "graduation_year": "2025",
                },
            },
        ],
        "work": [],
        "decisions": [{"id": 0, "status": "UNKNOWN", "evidence": []}],
    }
    recognized, findings, status = with_recognized_resume(
        resume, "chenyujia", lambda _: json.dumps(ai_payload, ensure_ascii=False), [FULL_TIME_RULE]
    )
    assert status == "completed"
    assert {fact.value for fact in recognized.facts["education_start_year"]} == {"2022"}
    assert {fact.value for fact in recognized.facts["graduation_year"]} == {2026}
    assert evaluate_condition(FULL_TIME_RULE, recognized, model_findings=findings).status == "PASS"

    candidate = {
        "candidate_id": "chenyujia",
        "sources": sources,
        "structured_evidence": recognized,
        "capture_status": "complete",
        "capture_warnings": [],
        "resume_model_status": status,
    }
    report = evidence_report(candidate, "batch-chen", date(2026, 12, 22))
    assert len(report["education_records"]) == 1
    fields = report["education_records"][0]["fields"]
    assert fields["education_start_year"]["value"] == "2022"
    assert fields["education_start_year"]["status"] == "confirmed"
    assert fields["graduation_year"]["value"] == "2026"


def test_recognize_resume_keeps_concise_short_reason_and_filters_templates():
    sources = {"dom": "本科 工商管理\n曾在传统零售门店负责收银与排班"}
    rules = [
        Criterion("job_related_requirement", "verify", "有电商AI自动化实习经验或电商运营经验", "有电商AI自动化实习经验或电商运营经验"),
        Criterion("job_related_requirement", "verify", "熟练使用金蝶云或吉客云等ERP系统", "熟练使用金蝶云或吉客云等ERP系统"),
        Criterion("job_related_requirement", "verify", "熟悉电商数据分析与竞品监控流程", "熟悉电商数据分析与竞品监控流程"),
        Criterion("education_level", "equals", "bachelor", "本科"),
    ]
    payload = {
        "education": [],
        "work": [],
        "decisions": [
            {
                "id": 0,
                "status": "FAIL",
                "reason": "仅提及传统零售门店收银与排班，未体现AI自动化或电商运营。",
                "short_reason": "自动化要求不匹配。",
                "evidence": [{"source": "dom", "quote": "曾在传统零售门店负责收银与排班"}],
            },
            {
                "id": 1,
                "status": "UNKNOWN",
                "reason": "简历未提及ERP系统经验。",
                "short_reason": "招聘条件不符合要求",
                "evidence": [],
            },
            {
                "id": 2,
                "status": "FAIL",
                "reason": "缺少数据分析经历。",
                "short_reason": "熟悉电商数据分析与竞品监控流程不匹配",
                "evidence": [{"source": "dom", "quote": "曾在传统零售门店负责收银与排班"}],
            },
            {
                "id": 3,
                "status": "PASS",
                "reason": "学历为本科。",
                "short_reason": "学历符合",
                "evidence": [{"source": "dom", "quote": "本科 工商管理"}],
            },
        ],
    }
    _, _, decisions, status = recognize_resume(
        sources, lambda _: json.dumps(payload, ensure_ascii=False), rules
    )
    assert status == "completed"
    f0 = decisions[requirement_key(rules[0])]
    f1 = decisions[requirement_key(rules[1])]
    f2 = decisions[requirement_key(rules[2])]
    f3 = decisions[requirement_key(rules[3])]
    assert f0.short_reason == "自动化要求不匹配"
    assert f0.to_dict()["short_reason"] == "自动化要求不匹配"
    assert f1.short_reason is None and "short_reason" not in f1.to_dict()
    assert f2.short_reason is None and "short_reason" not in f2.to_dict()
    assert f3.short_reason is None and "short_reason" not in f3.to_dict()


def test_second_education_entry_after_campus_activities_is_preserved_and_merged():
    import sys

    workbench_dir = str(Path(__file__).resolve().parents[1] / "recruitment-workbench")
    if workbench_dir not in sys.path:
        sys.path.insert(0, workbench_dir)
    from reviews import latest_education_summary

    # 还原 BOSS 常见错填：第一条教育经历校名栏误填成专业并附带大段“在校经历”，下方第二条才写真正学校
    ocr = (
        "教育经历\n"
        "数据科学与大数据技术 | 数据科学与大数据技术 | 本科 2022 - 2026\n"
        "专业排名：\n专业前5%\n"
        "主修课程：\n数据结构、机器学习、Python、深度学习\n"
        "在校经历：\n"
        "西南林业大学标本馆-讲解员\n"
        "昆明机器人大赛 2023.04 - 2024.06\n"
        "毕设/论文：\n基于深度学习的单株遮阳网智能识别算法设计与开发\n"
        "西南林业大学 | 数据科学与大数据技术 | 本科 2022 - 2026\n"
        "省部共建\n"
        "主修课程：\n数据结构、机器学习、数据库\n"
    )
    dom = (
        "经历概览\n"
        "昆明宇辰科技有限公司\n2025.12 - 2026.08\n产品经理\n8个月\n\n"
        "数据科学与大数据技术\n2022 - 2026\n\n数据科学与大数据技术...\n本科\n\n"
        "西南林业大学\n2022 - 2026\n\n数据科学与大数据技术...\n本科"
    )
    sources = {"dom": dom, "ocr": ocr}

    # 1. 本地提取能够重入 education 并解析右侧概览，不把活动年份混入入学年份
    resume = extract_resume_evidence(sources, candidate_id="swfu-1", capture_status="complete")
    assert {fact.value for fact in resume.facts.get("school", [])} == {"西南林业大学"}
    assert {fact.value for fact in resume.facts.get("education_start_year", [])} == {"2022"}
    assert {fact.value for fact in resume.facts.get("graduation_year", [])} == {2026}
    assert evaluate_condition(FULL_TIME_RULE, resume).status == "PASS"

    # 2. 双一流核验必须基于真实学校判 FAIL，而不是被无校名第一条拖成 UNKNOWN
    school_rule = Criterion("school", "verify", "双一流院校", "双一流院校")
    school_finding = evaluate_condition(school_rule, resume)
    assert school_finding.status == "FAIL"
    assert "西南林业大学" in school_finding.reason

    # 3. 组合条件（全日制本科 + 计算机相关专业或双一流院校）应正常 PASS
    task = parse_recruitment_task("岗位：AI产品助理，全日制本科，计算机相关专业或双一流院校")
    preview = rank_recruitment_preview(task, [{"candidate_id": "swfu-1", "sources": sources}])
    assert preview["summary"]["qualified"] == 1

    # 4. AI 同时返回无校名第一条和下方真实学校第二条时，后校验不误杀第二条，且双一流核验与证据融合均保留真实学校
    ai_payload = {
        "education": [
            {
                "source": "ocr",
                "quote": "数据科学与大数据技术 | 数据科学与大数据技术 | 本科 2022 - 2026",
                "fields": {
                    "major": "数据科学与大数据技术",
                    "education_level": "本科",
                    "education_start_year": "2022",
                    "graduation_year": "2026",
                },
            },
            {
                "source": "ocr",
                "quote": "西南林业大学 | 数据科学与大数据技术 | 本科 2022 - 2026",
                "fields": {
                    "school": "西南林业大学",
                    "major": "数据科学与大数据技术",
                    "education_level": "本科",
                    "education_start_year": "2022",
                    "graduation_year": "2026",
                },
            },
        ],
        "work": [],
        "decisions": [],
    }
    recognized, findings, status = with_recognized_resume(
        resume, "swfu-1", lambda _: json.dumps(ai_payload, ensure_ascii=False), [FULL_TIME_RULE, school_rule]
    )
    assert status == "completed"
    assert {fact.value for fact in recognized.facts.get("school", [])} == {"西南林业大学"}
    assert evaluate_condition(school_rule, recognized, model_findings=findings).status == "FAIL"

    candidate = {
        "candidate_id": "swfu-1",
        "sources": sources,
        "structured_evidence": recognized,
        "capture_status": "complete",
        "capture_warnings": [],
        "resume_model_status": status,
    }
    report = evidence_report(candidate, "batch-swfu", date(2026, 12, 22))
    assert len(report["education_records"]) == 1
    assert report["education_records"][0]["school"] == "西南林业大学"
    assert latest_education_summary(report)["school"] == ["西南林业大学"]

    # 5. 工作台列表摘要遇到同年份无校名与有校名两条记录时，优先展示真实院校
    raw_summary = latest_education_summary({
        "facts": [
            {"record_id": "ocr:1", "field": "education_level", "raw_value": "本科", "evidence_ids": ["e1"]},
            {"record_id": "ocr:1", "field": "graduation_year", "raw_value": "2026", "evidence_ids": ["e1"]},
            {"record_id": "ocr:1", "field": "education_start_year", "raw_value": "2022", "evidence_ids": ["e1"]},
            {"record_id": "ocr:2", "field": "school", "raw_value": "西南林业大学", "evidence_ids": ["e2"]},
            {"record_id": "ocr:2", "field": "education_level", "raw_value": "本科", "evidence_ids": ["e2"]},
            {"record_id": "ocr:2", "field": "graduation_year", "raw_value": "2026", "evidence_ids": ["e2"]},
            {"record_id": "ocr:2", "field": "education_start_year", "raw_value": "2022", "evidence_ids": ["e2"]},
        ],
        "evidence": {
            "e1": {"source_type": "OCR"},
            "e2": {"source_type": "OCR"},
        },
    })
    assert raw_summary["school"] == ["西南林业大学"]


def test_overview_dom_truncated_major_avoids_false_conflict_with_ocr():
    # 右侧经历概览专业名被省略号截断且非完整标准名时，不与左侧完整专业名制造冲突，同时保留学校与起止年份
    sources = {
        "dom": "经历概览\n西南林业大学 2022 - 2026\n机械设计制造及其自动...\n本科",
        "ocr": "教育经历\n西南林业大学 | 机械设计制造及其自动化 | 本科 2022 - 2026",
    }
    resume = extract_resume_evidence(sources, candidate_id="trunc-1", capture_status="complete")
    assert {fact.value for fact in resume.facts.get("school", [])} == {"西南林业大学"}
    majors = resume.facts.get("major", [])
    assert majors and all(not fact.evidence.conflict for fact in majors)
    assert {fact.value for fact in majors} == {"机械设计制造及其自动化"}

from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.task_schema import Criterion
from boss_agent.resume_structure import extract_resume_observations


def test_natural_resume_extracts_evidence_without_guessing():
    text = ("教育背景\n2024年毕业于某大学，获本科学位，主修会计学。\n"
            "工作经历\n使用 Excel 进行关账，仅了解 Python。\n"
            "项目经历\n交付月结改进方案。\n持有初级会计资格证书。")
    sources = {"dom": text}
    observations = extract_resume_observations(sources)
    assert all(text[item.start:item.end] == item.quote for item in observations)
    assert any(item.field == "achievement" for item in observations)
    assert any(item.field == "certificates" for item in observations)
    resume = extract_resume_evidence(sources)
    for field, value, expected in [
        ("education_level", "bachelor", "PASS"), ("education_mode", "full_time", "UNKNOWN"),
        ("graduate_status", "fresh_graduate", "UNKNOWN"), ("hands_on_tools", "Excel", "PASS"),
        ("hands_on_tools", "Python", "UNKNOWN"),
    ]:
        assert evaluate_condition(Criterion(field, "equals", value, field), resume).status == expected


def test_inline_work_heading_with_first_record_still_extracts_work_records():
    """OCR 把「工作经历」与首条任职压在同一行时，仍应识别成工作经历段落并抽出工作记录。"""
    text = ("期望职位 深圳 | 大客户代表 | 10-15K\n"
            "工作经历 莱阳东鑫食品有限公司 | ka · 销售部 2025.06 - 至今\n"
            "1. 负责大客户开发与签约。\n"
            "北京龙腾精英传媒有限公司 | mcn运营 2019.10 - 2022.10\n"
            "- 负责品牌商务拓展。\n"
            "项目经验 代码少年 | 校园合伙人 2022.06 - 2023.07\n"
            "- 负责路演宣讲。\n"
            "教育经历\n华南农业大学 | 广告表演 | 本科\n2020 - 2025")
    sources = {"ocr": text}
    observations = extract_resume_observations(sources)
    work_quotes = [item.quote for item in observations if item.field == "work_record"]
    assert any("莱阳东鑫食品有限公司" in quote for quote in work_quotes)
    assert any("北京龙腾精英传媒有限公司" in quote for quote in work_quotes)
    # 项目经验不能被误算进工作经历
    assert not any("代码少年" in quote for quote in work_quotes)

    from boss_agent.work_timeline import extract_work_records

    records = extract_work_records(sources)
    assert [(record.start, record.end) for record in records] == [
        ("2025.06", "至今"), ("2019.10", "2022.10")]

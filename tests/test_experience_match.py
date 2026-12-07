"""experience_match 单字否定边界与跨来源冲突聚合测试。"""

from boss_agent.experience_match import (
    CONFLICT,
    MATCH,
    NOT_MATCH,
    evaluate_experience,
)


def test_positive_phrases_with_negation_char_are_not_false_negatives() -> None:
    # 含“非/不/未/无”字样但表达正向语义的词组不应触发否定误杀
    for text in (
        "工作经历\n非常精通电商平台运营，独立负责店铺增长。",
        "工作经历\n不断优化天猫与淘宝店铺转化率，年 GMV 增长 40%。",
        "项目经历\n主导搭建企业级 RAG 知识库，无缝对接现有业务系统。",
    ):
        keywords = ["RAG"] if "RAG" in text else ["电商"]
        verdict = evaluate_experience(keywords, {"ocr": text})
        assert verdict.state == MATCH, text


def test_explicit_negations_remain_not_match() -> None:
    for text, keywords in (
        ("工作经历\n此前在传统制造业，无电商经验。", ["电商"]),
        ("项目经历\n仅负责前端页面，未参与 RAG 检索模块开发。", ["RAG"]),
        ("工作经历\n非电商行业背景，主要负责线下门店管理。", ["电商"]),
    ):
        verdict = evaluate_experience(keywords, {"ocr": text})
        assert verdict.state == NOT_MATCH, text


def test_single_source_mixed_mentions_do_not_report_cross_source_conflict() -> None:
    # 同一来源同时包含“了解”与实际主导落地时，应聚合为 MATCH 而非跨来源 CONFLICT
    resume = (
        "工作经历\n"
        "2023-2024 初步了解 RAG 原理。\n"
        "项目经历\n"
        "2024-2025 主导搭建公司 RAG 知识库问答系统并上线。"
    )
    verdict = evaluate_experience(["RAG"], {"resume": resume})
    assert verdict.state == MATCH


def test_different_sources_with_opposite_verdicts_report_conflict() -> None:
    verdict = evaluate_experience(
        ["RAG"],
        {
            "dom": "工作经历\n主导搭建企业级 RAG 系统。",
            "ocr": "工作经历\n此前未参与 RAG 项目开发。",
        },
    )
    assert verdict.state == CONFLICT

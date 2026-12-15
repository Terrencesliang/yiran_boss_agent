import json
from pathlib import Path
import unicodedata

import pytest

from boss_agent.category_catalog import (
    category_for_term, expand_category_terms, list_category_names, load_category_catalog, normalize_category_name,
)
from boss_agent.semantic_task_parser import Source, _verified_clause, execution_matches, parse_task_with_metadata
from boss_agent.task_parser import parse_recruitment_task
from boss_agent.task_schema import MULTI_VALUE_FIELDS, ConditionGroup, Criterion


def test_category_catalog_and_brand_seeds():
    catalog = load_category_catalog()
    assert catalog["version"] == "v1"
    assert list_category_names() == ["美妆个护", "服饰鞋包", "食品饮料", "母婴", "3C数码", "家居百货", "大健康"]
    for item in catalog["categories"]:
        assert item["aliases"] and item["keywords"] and item["brands"]
        assert all(normalize_category_name(alias) == item["name"] for alias in item["aliases"])
        assert all(category_for_term(word) == item["name"] for word in expand_category_terms([item["name"]]))

    path = Path(__file__).resolve().parents[1] / "knowledge" / "brand_category_cache.json"
    cache = json.loads(path.read_text(encoding="utf-8"))
    assert cache["version"] == "v1"
    assert cache["brands"]["unove"] == {
        "brand": "UNOVE", "category": "美妆个护", "sub_category": "护发/个护",
        "source": "seed", "confidence": "high", "note": "韩国护发个护品牌",
    }
    for key, seed in cache["brands"].items():
        assert key == "".join(seed["brand"].lower().split())
        assert category_for_term(key) == seed["category"]


def test_category_expansion_includes_brands_and_preserves_custom_names():
    assert normalize_category_name(" 3c 数码 ") == "3C数码"
    assert normalize_category_name(" 宠 物 ") == "宠物"
    assert category_for_term(" U NoVe ") == "美妆个护"
    assert category_for_term("宠物") is None
    terms = expand_category_terms(["美妆", "护肤", "个护", " 宠物 "])
    assert terms == expand_category_terms(["美妆个护"]) + ["宠物"]
    assert len(terms) == len(set(terms))
    assert {"美妆个护", "美妆", "个护", "护肤", "彩妆", "化妆品", "面护", "香氛", "美容仪", "护发",
            "洗护", "日化", "快消", "面膜", "精华", "口红", "防晒", "欧莱雅", "珀莱雅", "花西子",
            "薇诺娜", "雅诗兰黛", "兰蔻", "UNOVE", "卡诗", "Spes", "自然堂"} <= set(terms)


@pytest.mark.parametrize(("phrase", "names", "kind"), [
    ("类目：美妆", ["美妆个护"], "hard"),
    ("筛选类目：美妆、服饰", ["美妆个护", "服饰鞋包"], "hard"),
    ("类目 ： 3c / 数码、家居", ["3C数码", "家居百货"], "hard"),
    ("品类：护肤、彩妆/服饰或个护、宠物", ["美妆个护", "服饰鞋包", "宠物"], "hard"),
    ("有美妆类目经验", ["美妆个护"], "hard"),
    ("做过美妆/个护类目", ["美妆个护"], "hard"),
    ("美妆类目", ["美妆个护"], "hard"),
    ("有宠物类目经验", ["宠物"], "hard"),
    ("有 美妆 或 母婴 类目 经验", ["美妆个护", "母婴"], "hard"),
    ("优先有美妆类目经验", ["美妆个护"], "preference"),
    ("最好做过美妆或母婴类目", ["美妆个护", "母婴"], "preference"),
    ("有宠物类目经验（优先）", ["宠物"], "preference"),
    ("偏好品类：服饰、宠物、服装", ["服饰鞋包", "宠物"], "preference"),
])
def test_product_category_in_both_parsers(phrase, names, kind):
    assert "product_category" in MULTI_VALUE_FIELDS
    task = parse_recruitment_task(phrase)
    expected = Criterion("product_category", "has_any", names, unicodedata.normalize("NFKC", phrase))
    assert task.hard_filters == ([expected] if kind == "hard" else [])
    assert task.soft_preferences == ([expected] if kind == "preference" else [])
    assert not task.ambiguous_fields and not task.unsupported_conditions
    source = Source(0, len(phrase), phrase)
    assert _verified_clause(source, False) == [(kind, Criterion("product_category", "has_any", names, phrase))]


@pytest.mark.parametrize("enabled", [False, True])
def test_category_metadata_preserves_original_clauses(monkeypatch, enabled):
    monkeypatch.setenv("BOSS_TASK_AI_MODEL", "fixture-model")
    raw = "本科，筛选类目：美妆、个护，最好做过服饰或母婴类目"

    def confirm(_system, prompt, _model, **_kwargs):
        return json.dumps({"accepted_ids": [choice["id"] for choice in json.loads(prompt)["choices"]]})

    result = parse_task_with_metadata(raw, enabled=enabled, client=confirm, select=True)
    assert result.metadata["mode"] == ("ai" if enabled else "rule")
    assert execution_matches(result)
    assert not result.metadata["unresolved_requirements"]
    assert [rule.field for rule in result.task.hard_filters] == ["education_level", "product_category"]
    entries = [item for item in result.metadata["criteria_sources"] if item["field"] == "product_category"]
    assert [(item["category"], item["value"]) for item in entries] == [
        ("hard", ["美妆个护"]), ("preference", ["服饰鞋包", "母婴"]),
    ]
    for item, phrase in zip(entries, raw.split("，")[1:], strict=True):
        source, = item["sources"]
        assert raw[source["start"]:source["end"]] == source["source_text"] == phrase


def test_category_does_not_absorb_degree_duration_or_negation():
    group, = parse_recruitment_task("本科或美妆类目").hard_filters
    assert isinstance(group, ConditionGroup) and group.operator == "OR"
    assert [rule.field for rule in group.conditions] == ["education_level", "product_category"]
    duration, = parse_recruitment_task("有2年美妆类目经验").hard_filters
    assert (duration.field, duration.operator, duration.value) == ("experience_months:美妆类目", "gte", 24)
    for phrase in ["不要求有美妆类目经验", "无需美妆类目经验", "有类目经验", "类目：不限"]:
        task = parse_recruitment_task(phrase)
        assert not task.hard_filters and not task.soft_preferences

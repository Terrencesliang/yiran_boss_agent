from boss_agent import experience_policy as xp
from boss_agent.condition_policy import evaluate_presence
from boss_agent.recommendation import rank_recruitment_preview
from boss_agent.task_schema import Criterion, RecruitmentTask
from boss_agent.condition_policy import settings
import pytest


POLICY = dict(kind="experience_presence", enabled=True, mode="standard", description="有实际参与",
              dimensions=[dict(name="职责", requirement="required", concepts=["投放"], aliases=["投流"])],
              excluded_keywords=[], adjacent_keywords=[])
TEXT = "有投放经验"
SOURCES = {"resume": "项目职责：负责投流"}


def test_undated_core_and_bonus(monkeypatch):
    monkeypatch.setattr(xp, "request", lambda *a: dict(status="PASS", matched=["职责"],
                        quotes=["负责投流"], reason="参与投流"))
    core = Criterion("keyword", "verify", TEXT, TEXT, condition_id="c")
    bonus = Criterion("keyword", "verify", TEXT, TEXT, condition_id="b")
    task = RecruitmentTask("运营", [core], [bonus], None, None, "screen")
    result = rank_recruitment_preview(task, [dict(candidate_id="fixture", sources=SOURCES,
                                      capture_status="complete")], experience_model="fixture",
                                      experience_policy={"conditions": {"c": POLICY, "b": POLICY}})
    row = result["ranked_candidates"][0]
    for finding in row["hard_filters"] + row["soft_preferences"]:
        assert finding["status"] == "PASS"
        assert finding["evidence"][0]["quote"] == "负责投流"
        assert "duration" not in finding


def test_missing_or_unverified_evidence(monkeypatch):
    def check(policy=POLICY, model="fixture", capture="complete"):
        return evaluate_presence(SOURCES, policy, TEXT, model, capture=capture).status

    assert check(model=None) == "UNKNOWN"
    answer = dict(status="PASS", matched=["职责"], quotes=["虚构引文"], reason="测试")
    monkeypatch.setattr(xp, "request", lambda *a: answer)
    assert check() == "UNKNOWN"
    answer.update(quotes=["负责投流"])
    assert check(dict(POLICY, mode="strict")) == "UNKNOWN"
    answer.update(matched=[])
    assert check() == "UNKNOWN"
    answer.update(status="FAIL")
    assert check(capture="partial") == "UNKNOWN"


def industry_policy(mode="standard"):
    desc = "有快消品行业经验或者大客户/TOB销售经验，行业差距过大的不予考虑"
    return dict(POLICY, **settings({"kind": "experience_presence", "desc": desc}),
                description=desc, mode=mode, excluded_keywords=["房地产销售"],
                dimensions=[dict(name="经历类型", requirement="required", concepts=["快消品", "大客户销售"], aliases=[])])


@pytest.mark.parametrize("relation,expected", [
    ("DIRECT", ["PASS", "PASS", "PASS"]), ("RELATED", ["FAIL", "PASS", "PASS"]),
    ("TRANSFER", ["FAIL", "FAIL", "PASS"]), ("DISTANT", ["FAIL"] * 3),
    ("EXCLUDED", ["FAIL"] * 3), ("UNKNOWN", ["UNKNOWN"] * 3),
])
def test_industry_thresholds(monkeypatch, relation, expected):
    record = dict(relation=relation, matched=["经历类型"], reason="按渠道和客户核验", quote="负责食品企业客户开发",
                  product="食品", customer="企业客户", duty="客户开发")
    monkeypatch.setattr(xp, "request", lambda *a: dict(complete=True, records=[record]))
    assert [evaluate_presence({"resume": record["quote"]}, industry_policy(mode), TEXT, "fixture").status
            for mode in ("strict", "standard", "loose")] == expected


def test_industry_evidence_and_exclusions(monkeypatch):
    sources = {"resume": "房地产销售负责企业客户开发。\n负责食品渠道大客户销售。"}
    records = [dict(relation="DIRECT", matched=["大客户销售"], reason="核验", quote="房地产销售负责企业客户开发")]
    monkeypatch.setattr(xp, "request", lambda *a: dict(complete=True, records=records))
    policy = industry_policy("loose")
    assert evaluate_presence(sources, policy, TEXT, "fixture").status == "FAIL"
    assert evaluate_presence(sources, policy, TEXT, "fixture", capture="partial").status == "UNKNOWN"
    records.append(dict(records[0], quote="负责食品渠道大客户销售", product="食品", duty="大客户销售"))
    result = evaluate_presence(sources, policy, TEXT, "fixture")
    assert result.status == "PASS" and result.evidence[0].quote == records[1]["quote"]
    records[1]["quote"] = "虚构引文"
    assert evaluate_presence(sources, policy, TEXT, "fixture").status == "UNKNOWN"
    assert evaluate_presence(sources, policy, TEXT, None).status == "UNKNOWN"


@pytest.mark.parametrize("quote,relation", [
    ("某乳业有限公司 负责渠道销售", "DIRECT"),
    ("某乳业 | 渠道销售 2023.01 - 2024.02", "DIRECT"),
    ("负责乳业渠道销售", "RELATED"),
    ("期望职位：乳业渠道销售", "DIRECT"),
])
def test_industry_requires_actual_product_and_channel(monkeypatch, quote, relation):
    record = dict(relation=relation, matched=["经历类型"], reason="核验", quote=quote,
                  product="乳业", duty="渠道销售", customer="商超")
    monkeypatch.setattr(xp, "request", lambda *a: dict(complete=True, records=[record]))
    assert evaluate_presence({"resume": quote}, industry_policy(), TEXT, "fixture").status == "UNKNOWN"


@pytest.mark.parametrize("product,verified,expected", [
    ("商品页面", False, "UNKNOWN"), ("宠物冻干粮", True, "PASS"),
])
def test_unlisted_product_needs_independent_quote(monkeypatch, product, verified, expected):
    quote = "负责店铺运营，管理" + product
    record = dict(relation="DIRECT", matched=["经历类型"], reason="核验", quote=quote,
                  product=product, duty="店铺运营")
    answers = iter([dict(complete=True, records=[record]), dict(confirmed=verified, product=product)])
    monkeypatch.setattr(xp, "request", lambda *args: next(answers))
    assert evaluate_presence({"resume": quote}, industry_policy(), TEXT, "fixture").status == expected

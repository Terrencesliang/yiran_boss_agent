from boss_agent import experience_policy as xp
from boss_agent.condition_policy import evaluate_presence
from boss_agent.recommendation import rank_recruitment_preview
from boss_agent.task_schema import Criterion, RecruitmentTask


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

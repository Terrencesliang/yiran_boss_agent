
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from copy import deepcopy

import pytest

from boss_agent import experience_policy as xp
from boss_agent.task_snapshot import TaskSnapshots

TODAY = date(2026, 12, 15)
P = dict(target_experience="研发", description="实际研发", strictness="standard",
         dimensions=[dict(name="职责", requirement="required", concepts=["研发"], aliases=["开发"])],
         exclusions=[], related_concepts=[])
RULE = dict(field="experience_months:研发", operator="gte", value=24)
TEXT = "工作经历\n甲公司 工程师 2022.01-2023.12\n全程负责研发"
SNAP = dict(enabled=True, version=2, policies=[P])


def rows(text=TEXT):
    return xp.recognize(xp.jobs({"dom": text}), P, 1, None)[0]


def test_overlap_uncertainty_and_open_ended():
    records = rows(TEXT + "\n乙公司 工程师 2023.01-2024.12\n全程负责研发\n丙公司 销售 2025.01-至今")
    result = xp.total(records, RULE, TODAY)
    assert (result["confirmed_months"], result["possible_months"], result["status"]) == (36, 60, "PASS")
    assert [r["counted"] for r in records] == [24, 12, 0]
    assert xp.total(records, dict(RULE, value=37), TODAY)["status"] == "UNKNOWN"
    assert xp.total(records, dict(RULE, value=61), TODAY)["status"] == "FAIL"
    assert xp.total(records, dict(RULE, value=61), TODAY, True)["status"] == "UNKNOWN"
    assert xp.total([], RULE, TODAY)["unknown_duration"]


@pytest.mark.parametrize("op,v,lo,hi,expected", [
    ("between", [12, 24], 14, 25, "UNKNOWN"), ("between", [12, 24], 12, 24, "PASS"),
    ("lte", 12, 13, None, "FAIL"), ("lte", 14, 13, None, "UNKNOWN"),
    ("gt", 12, 12, 12, "FAIL"), ("equals", 24, 24, 24, "PASS")])
def test_bounds(op, v, lo, hi, expected):
    assert xp.status(dict(operator=op, value=v), lo, hi) == expected


def test_partial_and_conflict():
    r = rows()[0]
    r.update(duration_scope="PARTIAL", partial="最后6个月")
    assert xp.total([r], RULE, TODAY)["confirmed_months"] == 6
    r["partial"] = "2021.01-2022.02"
    assert xp.total([r], RULE, TODAY)["status"] == "UNKNOWN"
    both = xp.jobs({"dom": TEXT, "ocr": TEXT.replace("2022", "2021")})
    result = xp.total(xp.recognize(both, P, 1, None)[0], RULE, TODAY)
    assert result["status"] == "UNKNOWN" and all(r["decision"] == "CONFLICT" for r in result["segments"])


def test_excluded_sources_and_invalid_evidence(monkeypatch):
    samples = xp.jobs({"dom": "工作经历\n甲公司 职员 2021.01-2024.01\n全局技能标签：研发\n求职意向：研发"})
    assert "研发" not in samples[0]["text"]
    def model(*args):
        return {"rows": [dict(xp.direct(rows()[0], P), quotes=["全程负责研发"])]}
    monkeypatch.setattr(xp, "request", model)
    assert xp.recognize(samples, P, 1, "mock")[0][0]["decision"] == "UNKNOWN"
    monkeypatch.setattr(xp, "request", lambda *a: 1/0)
    out, metrics = xp.recognize(samples, P, 2, "mock")
    assert metrics["calls"] == 2 and out[0]["decision"] == "UNKNOWN"


def test_snapshot_tree_and_legacy():
    task = {"hard_filters": [dict(operator="OR", conditions=[
        dict(operator="NOT", conditions=[RULE]), dict(RULE, field="experience_months:管理")])]}
    c = dict(candidate_profile={"resume_sources": {"dom": TEXT}}, candidate_evidence=dict(capture_status="complete"),
             hard_filters=[dict(status="UNKNOWN")])
    report = dict(task=task, ranked_candidates=[c])
    original = deepcopy(report)
    xp.attach(report, None, None)
    assert report == original
    xp.attach(report, dict(SNAP, policies=[P, dict(P, target_experience="管理")]), None)
    shadow = c.pop("experience_shadow")
    assert shadow["machine_hard_status"] == "UNKNOWN"
    assert [r["status"] for r in shadow["results"]] == ["PASS", "UNKNOWN"]
    assert c == original["ranked_candidates"][0]


def test_storage_concurrency_and_review(tmp_path):
    store = TaskSnapshots(tmp_path/"s.db")
    a,b = [r["job_id"] for r in store.sync_jobs([dict(text="同岗", jobId=k) for k in ("A","B")])]
    save = dict(SNAP, action="save", version=0)
    assert xp.config(store,a,save)["version"] == 1
    assert not xp.config(store,b,{})["enabled"]
    with pytest.raises(ValueError):
        xp.config(store,a,save)
    data = dict(as_of=TODAY.isoformat(), results=[xp.total(rows(), RULE, TODAY)])
    def submit(_):
        try:
            return xp.corrections(store, "r", "c", deepcopy(data), dict(version=0, decision="NO_MATCH",
                                  reason="职责不符", result=0, segment=0))["results"][0]["status"]
        except ValueError:
            return "stale"
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, range(2))) == ["FAIL","stale"]
    assert xp.corrections(store, "r", "other", deepcopy(data))["events"] == []
    assert xp.corrections(store, "r", "c", deepcopy(data))["results"][0]["segments"][0]["machine"]["decision"] == "MATCH"


def test_subperiod_and_keyword_guard():
    source = {"dom": "工作经历\n甲公司 工程师 2020.01-2024.12\n其中2023.01-2023.06负责研发"}
    records = xp.jobs(source)
    assert len(records) == 1
    row = dict(records[0], recognition_source="AI_SEMANTIC", decision="MATCH", duration_scope="PARTIAL", partial="其中2023.01-2023.06负责研发")
    assert xp.total([row], RULE, TODAY)["confirmed_months"] == 6
    row["partial"] = "仅任职最后6个月负责研发"
    assert xp.total([row], RULE, TODAY)["confirmed_months"] == 6
    assert not xp.direct(records[0], P)


@pytest.mark.parametrize("name", ["抖音运营", "跨境电商运营", "电商设计", "人力资源", "Python开发", "AI应用开发"])
def test_direct_needs_more_than_tag(name):
    item = dict(P, target_experience=name, dimensions=[dict(name="职责",requirement="required",concepts=[name],aliases=[])])
    record = xp.jobs({"dom":"工作经历\n合成公司 职员 2022.01-2023.12\n岗位标签："+name})[0]
    assert not xp.direct(record, item)
    record["text"] += "\n全程负责"+name
    assert xp.direct(record, item)["decision"] == "MATCH"


def test_model_partial_confidence_and_alias_guards():
    job = xp.jobs({"dom":"工作经历\n甲公司 工程师 2020.01-2024.12\n仅任职最后6个月负责开发"})[0]
    row = dict(id=0, decision="MATCH", semantic_relation="ALIAS", quotes=["仅任职最后6个月负责开发"],
               matched_dimensions=["职责"], missing_dimensions=[], reason="任职", confidence=1,
               duration_scope="PARTIAL", partial="仅任职最后6个月负责开发", business="", platform="", duties="", participation="")
    result = xp.verify(job, row, P)
    assert result["recognition_source"] == "ALIAS"
    assert xp.total([result], RULE, TODAY)["confirmed_months"] == 6
    assert xp.verify(job, dict(row, duration_scope="FULL"), P)["decision"] == "UNKNOWN"
    assert xp.verify(job, dict(row, matched_dimensions=[]), P)["decision"] == "UNKNOWN"
    assert xp.verify(job, dict(row, semantic_relation="RELATED"), P)["decision"] == "UNKNOWN"
    with pytest.raises(ValueError):
        xp.verify(job, dict(row, quotes=["全程负责研发"]), P)


def test_unattached_employer_and_tag_never_prove_work():
    sample = {"dom": "工作经历\n甲公司 专员 2020.01-2022.01\n岗位标签：研发\n乙公司 技术员\n全程负责研发"}
    first = xp.jobs(sample)[0]
    assert "乙公司" not in first["text"]
    raw = dict(id=0, decision="MATCH", semantic_relation="EXACT", quotes=["岗位标签：研发"],
               matched_dimensions=["职责"], missing_dimensions=[], reason="任职", confidence=1,
               duration_scope="FULL", business="", platform="", duties="", participation="")
    with pytest.raises(ValueError):
        xp.verify(first, raw, P)


def test_policy_history_and_generation(tmp_path, monkeypatch):
    store = TaskSnapshots(tmp_path/"s.db")
    a = store.sync_jobs([dict(text="岗位", jobId="A")])[0]["job_id"]
    monkeypatch.setattr(xp, "request", lambda *args: {"policies":[P]})
    draft = xp.config(store, a, dict(action="generate", text="研发经验"))
    assert not xp.config(store, a, {})["enabled"]
    first = xp.config(store, a, dict(**draft, action="save", version=0, enabled=True))
    xp.config(store, a, dict(action="save", version=1, enabled=False, policies=[]))
    old = xp.config(store, a, dict(action="history"))["history"][-1]
    assert old == first
    new = xp.config(store, a, dict(old, action="save", version=2))
    assert new["version"] == 3 and new["policies"] == first["policies"]
    with pytest.raises(ValueError):
        xp.validate([P, dict(P, target_experience="研发经验")])


@pytest.mark.parametrize("period,maximum,expected",[
    ("2024-02-01 至 2025-02-01",12,"PASS"),
    ("2024-02-01 至 2025-02-02",12,"FAIL"),
    ("2024-01-31 至 2024-02-29",1,"PASS"),
    ("2024-01-31 至 2024-03-01",1,"FAIL"),
    ("2024.01 至 2025.01",12,"UNKNOWN"),
])
def test_calendar_anniversary_boundaries(period,maximum,expected):
    rr = rows(TEXT.replace("2022.01-2023.12",period))
    result = xp.total(rr,dict(field="hr_experience_months",operator="lte",value=maximum),TODAY)
    assert result["status"] == expected


def test_explicit_zero_needs_complete_declaration():
    task = dict(hard_filters=[dict(RULE, operator="lte")])
    c = dict(candidate_profile=dict(resume_sources={"dom":"无研发经验"}), candidate_evidence=dict(capture_status="complete"),
             hard_filters=[])
    assert xp.shadow(c,task,SNAP,None,TODAY)["results"][0]["status"] == "UNKNOWN"
    c["candidate_profile"]["resume_sources"]["dom"] = "工作及实习经历完整\n无研发经验"
    assert xp.shadow(c,task,SNAP,None,TODAY)["results"][0]["status"] == "PASS"


def test_mixed_activity_list_cannot_prove_full_duration():
    record = xp.jobs({"dom":"工作经历\n甲公司 销售专员 2022.01-2023.12\n职责：产品销售；需求研发"})[0]
    row = dict(decision="MATCH", semantic_relation="EXACT", duration_scope="FULL", confidence=1,
               reason="职责包括研发", matched_dimensions=["职责"], missing_dimensions=[], quotes=["需求研发"],
               business="",platform="",duties="需求研发",participation="")
    assert xp.verify(record, row, P)["decision"] == "UNKNOWN"


# ---------- 条件级高级认定规则（按 condition_id 绑定，不影响岗位级标准） ----------

def _cond_rule():
    return {
        "cond_tmall": {
            "enabled": True, "mode": "standard", "description": "负责天猫店铺运营",
            "dimensions": [{"name": "平台", "requirement": "required", "concepts": ["天猫"], "aliases": ["天猫店铺"]}],
            "excluded_keywords": ["客服"], "adjacent_keywords": ["京东"], "version": 1,
        }
    }


def test_condition_rules_parse_and_require_condition_id():
    snap = {"enabled": True, "version": 3, "policies": [], "conditions": _cond_rule()}
    from boss_agent.task_schema import Criterion
    rule = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_tmall")
    parsed = xp.condition_rules(snap)
    assert list(parsed) == ["cond_tmall"]
    assert parsed["cond_tmall"]["strictness"] == "standard"
    assert parsed["cond_tmall"]["dimensions"][0]["concepts"] == ["天猫"]
    # 不匹配 condition_id 的规则不会生效
    other = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_other")
    assert xp.evaluate_rule_for_condition({"ocr_text": TEXT}, "complete", other, snap, None, TODAY) is None


def test_condition_rule_uses_model_and_keeps_fallback(monkeypatch):
    snap = {"enabled": True, "version": 3, "policies": [], "conditions": _cond_rule()}
    from boss_agent import experience_policy as xp2
    from boss_agent.task_schema import Criterion
    rule = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_tmall")
    text = "工作经历\n天猫运营 某电商 2022.03-2024.06\n负责天猫店铺日常运营"
    sources = {"ocr": text}
    fake = lambda model, version, prompt, data: [{
        "id": 0, "decision": "MATCH", "semantic_relation": "EXACT", "matched_dimensions": ["平台"],
        "missing_dimensions": [], "reason": "平台为天猫", "business": "电商", "platform": "天猫",
        "duties": "运营", "participation": "主导", "confidence": 0.9, "duration_scope": "FULL",
        "quotes": ["负责天猫店铺日常运营"], "partial": ""}]
    fake.cache_info = lambda: type("I", (), {"hits": 0})()
    monkeypatch.setattr(xp2, "cached", fake)
    finding = xp2.evaluate_rule_for_condition(sources, "complete", rule, snap, "fake-model", TODAY)
    assert finding is not None and finding.status == "PASS"
    assert finding.duration["months"] > 0
    # 模型不可用 / 调用失败：回退到 None（由调用方走官方判定），不误判成不符合
    assert xp2.evaluate_rule_for_condition(sources, "complete", rule, snap, None, TODAY) is None


def test_condition_rule_exclusions_and_modes():
    parsed = xp.condition_rules({"enabled": True, "version": 1, "policies": [], "conditions": _cond_rule()})["cond_tmall"]
    # 放宽模式只接受明确允许的相近业务，不默认放宽
    assert parsed["related_concepts"] == ["京东"]
    assert parsed["exclusions"] == ["客服"]
    # 脏数据（没有维度）整条忽略
    assert xp.condition_rules({"enabled": True, "conditions": {"bad": {"enabled": True, "dimensions": []}}}) == {}
    assert xp.condition_rules({"enabled": True, "conditions": {"off": {"enabled": False, "dimensions": [{"name": "x", "concepts": ["a"]}]}}}) == {}


# ---------- 条件级高级认定规则（按 condition_id 绑定，不影响岗位级标准） ----------

def _cond_rule():
    return {
        "cond_tmall": {
            "enabled": True, "mode": "standard", "description": "负责天猫店铺运营",
            "dimensions": [{"name": "平台", "requirement": "required", "concepts": ["天猫"], "aliases": ["天猫店铺"]}],
            "excluded_keywords": ["客服"], "adjacent_keywords": ["京东"], "version": 1,
        }
    }


def test_condition_rules_parse_and_require_condition_id():
    snap = {"enabled": True, "version": 3, "policies": [], "conditions": _cond_rule()}
    from boss_agent.task_schema import Criterion
    rule = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_tmall")
    parsed = xp.condition_rules(snap)
    assert list(parsed) == ["cond_tmall"]
    assert parsed["cond_tmall"]["strictness"] == "standard"
    assert parsed["cond_tmall"]["dimensions"][0]["concepts"] == ["天猫"]
    # 不匹配 condition_id 的规则不会生效
    other = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_other")
    assert xp.evaluate_rule_for_condition({"ocr_text": TEXT}, "complete", other, snap, None, TODAY) is None


def test_condition_rule_uses_model_and_keeps_fallback(monkeypatch):
    snap = {"enabled": True, "version": 3, "policies": [], "conditions": _cond_rule()}
    from boss_agent import experience_policy as xp2
    from boss_agent.task_schema import Criterion
    rule = Criterion("experience_months:天猫运营", "gte", 24, "天猫运营经验2年", condition_id="cond_tmall")
    text = "工作经历\n天猫运营 某电商 2022.03-2024.06\n负责天猫店铺日常运营"
    sources = {"ocr": text}
    fake = lambda model, version, prompt, data: [{
        "id": 0, "decision": "MATCH", "semantic_relation": "EXACT", "matched_dimensions": ["平台"],
        "missing_dimensions": [], "reason": "平台为天猫", "business": "电商", "platform": "天猫",
        "duties": "运营", "participation": "主导", "confidence": 0.9, "duration_scope": "FULL",
        "quotes": ["负责天猫店铺日常运营"], "partial": ""}]
    fake.cache_info = lambda: type("I", (), {"hits": 0})()
    monkeypatch.setattr(xp2, "cached", fake)
    finding = xp2.evaluate_rule_for_condition(sources, "complete", rule, snap, "fake-model", TODAY)
    assert finding is not None and finding.status == "PASS"
    assert finding.duration["months"] > 0
    # 模型不可用 / 调用失败：回退到 None（由调用方走官方判定），不误判成不符合
    assert xp2.evaluate_rule_for_condition(sources, "complete", rule, snap, None, TODAY) is None


def test_condition_rule_exclusions_and_modes():
    parsed = xp.condition_rules({"enabled": True, "version": 1, "policies": [], "conditions": _cond_rule()})["cond_tmall"]
    # 放宽模式只接受明确允许的相近业务，不默认放宽
    assert parsed["related_concepts"] == ["京东"]
    assert parsed["exclusions"] == ["客服"]
    # 脏数据（没有维度）整条忽略
    assert xp.condition_rules({"enabled": True, "conditions": {"bad": {"enabled": True, "dimensions": []}}}) == {}
    assert xp.condition_rules({"enabled": True, "conditions": {"off": {"enabled": False, "dimensions": [{"name": "x", "concepts": ["a"]}]}}}) == {}

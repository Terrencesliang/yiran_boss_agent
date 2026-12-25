from datetime import date
import json
from unittest.mock import Mock

import pytest

from boss_agent import brand_resolver as brands
from boss_agent import resume_agent
from boss_agent.candidate_evidence import evidence_report
from boss_agent.rule_engine import evaluate_condition, extract_resume_evidence
from boss_agent.shadow_rule_engine import evaluate_shadow
from boss_agent.task_schema import ConditionGroup, Criterion, RecruitmentTask


RULE = Criterion("product_category", "has_any", ["美妆个护"], "筛选类目：美妆")


@pytest.fixture(autouse=True)
def cache_path(tmp_path, monkeypatch):
    for key in ("BOSS_AGENT_LLM_API_KEY", "OPENAI_API_KEY", "BOSS_AGENT_LLM_MODEL", "BOSS_TASK_AI_MODEL"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / "brands.json"
    path.write_bytes(brands.CACHE_PATH.read_bytes())
    monkeypatch.setattr(brands, "CACHE_PATH", path)
    return path


def evaluate(text, **kwargs):
    resume = extract_resume_evidence({"dom": text}, candidate_id="demo", capture_status="complete")
    result = evaluate_condition(RULE, resume, **kwargs)
    if result.status != "UNKNOWN":
        evidence, = result.evidence
        assert evidence.quote == text[evidence.start:evidence.end]
        assert evidence.source == "dom" and evidence.field == RULE.field
        assert evidence.anonymous_candidate_id == resume.anonymous_candidate_id
    return result


@pytest.mark.parametrize(("text", "expected"), [
    ("工作经历：负责护肤品牌运营", "PASS"),
    ("项目经验\n主导彩妆新品上市", "PASS"),
    ("运营快消日化旗舰店", "PASS"),
    ("工作经历：快消品推广", "PASS"),
    ("没有做过彩妆，负责护肤运营", "PASS"),
    ("了解男装，负责美妆", "PASS"),
    ("工作经历：依然电商，未参与护肤项目", "FAIL"),
    ("工作经验：从未参与美妆运营", "FAIL"),
    ("无美妆个护经验", "FAIL"),
    ("实习经历：仅了解护肤", "PARTIAL"),
    ("对美妆感兴趣", "PARTIAL"),
    ("求职意向：美妆运营", "FAIL"),
    ("期望行业：日化\n工作经历：某科技公司 店长", "FAIL"),
    ("工作经历\n负责男装", "FAIL"),
    ("项目经历：经营3C数码店", "FAIL"),
    ("工作经历：没做过男装", "UNKNOWN"),
    ("工作经历：仅了解数码", "UNKNOWN"),
    ("技能：护肤\n教育经历：美妆", "UNKNOWN"),
    ("工作经历：某电子商务有限公司 运营专员", "UNKNOWN"),
    ("", "UNKNOWN"),
    ("  \n  ", "UNKNOWN"),
    ("运营XUNOVE、UNOVE2、unove_store", "UNKNOWN"),
    ("没有做过UNOVE运营", "FAIL"),
    ("了解依然电商", "PARTIAL"),
])
def test_rules_and_scope(text, expected):
    finding = evaluate(text, model_findings={})
    assert finding.status == expected
    assert finding.method == "rule"


def test_evidence_tracks_repeated_lines_and_multiple_sources():
    text = "求职意向：彩妆运营\r\n\r\n  项目经历： 彩妆运营  \r\n"
    resume = extract_resume_evidence({"ocr": "未参与美妆运营", "dom": text})
    result = evaluate_condition(RULE, resume)
    evidence, = result.evidence
    assert result.status == "PASS" and evidence.source == "dom"
    assert evidence.start == text.rindex("彩妆运营")
    assert text[evidence.start:evidence.end] == evidence.quote


@pytest.mark.parametrize(("text", "details"), [
    ("工作经历：负责unove运营", ["UNOVE", "护发/个护", "美妆个护", "本地品牌库"]),
    ("项目经历：依然电商 店长", ["依然电商", "美妆个护", "公司知识库"]),
    ("深圳市依然电商科技有限公司 运营", ["深圳市依然电商科技有限公司", "公司知识库"]),
])
def test_local_lookup_precedes_models(text, details):
    client, judge = Mock(), Mock()
    result = evaluate(text, llm_client=client, judge=judge)
    assert result.status == "PASS"
    assert all(detail in result.reason for detail in details)
    client.assert_not_called()
    judge.assert_not_called()


def test_custom_cache_crud_and_boundaries(tmp_path):
    path = tmp_path / "knowledge" / "test.json"
    assert brands.load_brand_cache(path) == {"version": "v1", "brands": {}}
    assert brands.lookup_brand("UNOVE", path) is None
    entry = brands.upsert_brand_entry(" NOVA ", "彩妆", note="新品牌", cache_path=path)
    assert entry["category"] == "美妆个护" and entry["source"] == "manual"
    assert brands.lookup_brand("n o Va", path) == entry
    text = "运营Nova和NOVA，XNOVA、NOVA2、nova_x"
    hits = brands.find_cached_brands_in_text(text, path)
    assert [text[start:end] for _, start, end in hits] == ["Nova", "NOVA"]
    assert evaluate(text, cache_path=path).status == "PASS"
    brands.upsert_brand_entry("nova", "食品", cache_path=path)
    assert brands.load_brand_cache(path)["brands"]["nova"]["category"] == "食品饮料"
    assert brands.delete_brand_entry("NOVA", path)
    assert not brands.delete_brand_entry("nova", path)
    assert brands.lookup_brand("nova", path) is None


def test_model_configuration_and_b2_cache(monkeypatch, cache_path):
    client = Mock(return_value=json.dumps({"category": "个护", "sub_category": "洗护", "confidence": "high"}))
    monkeypatch.setattr(resume_agent, "_request_json_completion", client)
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "fixture")
    monkeypatch.setenv("BOSS_TASK_AI_MODEL", "task-model")
    search = Mock()
    entry = brands.resolve_brand_category("新锐甲", web_search=search, cache_path=cache_path)
    assert client.call_args.args[2] == "task-model"
    assert client.call_args.kwargs.get("disable_deepseek_thinking") is True
    assert entry["source"] == "llm" and entry["category"] == "美妆个护"
    assert entry == brands.lookup_brand("新锐甲", cache_path)
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "agent-model")
    transient = brands.resolve_brand_category("新锐乙", web_search=search, persist=False)
    assert client.call_args.args[2] == "agent-model"
    assert transient["category"] == "美妆个护" and not brands.lookup_brand("新锐乙")
    search.assert_not_called()


@pytest.mark.parametrize(("category", "expected"), [("护肤", "PASS"), ("服饰鞋包", "FAIL")])
def test_work_inference(category, expected):
    quote = "主导凝露系列上新"
    client = Mock(return_value=json.dumps({"items": [
        {"product": "凝露", "quote": quote, "category": category, "confidence": "high", "note": "系列归类"},
    ]}))
    result = evaluate(f"教育经历：某大学\n项目经历：  {quote}\n技能：数据分析", llm_client=client)
    assert (result.status, result.method) == (expected, "llm")
    assert "凝露" in result.reason and "系列归类" in result.reason
    assert result.evidence[0].quote == quote
    assert json.loads(client.call_args.args[1])["work_text"] == quote


def test_group_inference_prefers_positive_product_and_verifies_quote():
    quote = "运营星尘和月露旗舰店"
    client = Mock(return_value={"items": [
        {"shop": "虚构店", "quote": "运营虚构店", "category": "母婴", "confidence": "high"},
        {"brand": "星尘", "quote": quote, "category": "服饰", "confidence": "high"},
        {"brand": "月露", "quote": quote, "category": "美妆", "confidence": "high"},
    ]})
    group = ConditionGroup("AND", [RULE])
    result = evaluate_condition(group, extract_resume_evidence({"dom": quote}), llm_client=client)
    assert result.status == "PASS" and "月露" in result.children[0].reason


def test_legacy_judge_receives_only_work_and_project_lines():
    judge = Mock(return_value=json.dumps({"status": "PASS", "evidence": [{"source": "dom", "quote": "运营月露"}]}))
    result = evaluate("技能：数据分析\n项目经历：运营月露", judge=judge)
    assert (result.status, result.method) == ("PASS", "llm")
    judge.assert_called_once_with(RULE, {"dom": "运营月露"})


def test_configured_model_without_judge(monkeypatch):
    quote = "负责星尘系列销售"
    client = Mock(return_value={"items": [{"product": "星尘", "category": "彩妆", "quote": quote, "confidence": "high"}]})
    monkeypatch.setattr(resume_agent, "_request_json_completion", client)
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    assert evaluate(quote).status == "PASS"
    assert evaluate("求职意向：护肤").status == "FAIL"
    assert evaluate("工作经历：护肤").status == "PASS"
    assert evaluate("").status == "UNKNOWN"
    client.assert_called_once()


def test_unknown_brand_web_confirmation_then_b1(cache_path):
    quote = "负责新锐星芒旗舰店运营"
    client = Mock(side_effect=[
        {"items": [{"brand": "新锐星芒", "category": "", "confidence": "low", "quote": quote}]},
        {"category": "服饰", "confidence": "medium"},
        {"category": "护肤", "sub_category": "精华", "confidence": "high", "note": "主营精华液"},
    ])
    search = Mock(return_value=["新锐星芒主营精华液"])
    finding = evaluate(f"工作经历：{quote}", llm_client=client, web_search=search, cache_path=cache_path)
    assert (finding.status, finding.method) == ("PASS", "llm")
    assert "联网核验" in finding.reason and finding.evidence[0].quote == quote
    search.assert_called_once_with("新锐星芒")
    assert json.loads(client.call_args.args[1])["snippets"] == search.return_value
    saved = json.loads(cache_path.read_text(encoding="utf-8"))["brands"]["新锐星芒"]
    assert (saved["category"], saved["source"]) == ("美妆个护", "web_search")
    assert brands.resolve_brand_category("新锐星芒", llm_client=client, web_search=search, cache_path=cache_path) == saved
    again = evaluate(quote, llm_client=client, web_search=search, cache_path=cache_path)
    assert again.status == "PASS" and "本地品牌库" in again.reason
    assert client.call_count == 3 and search.call_count == 1


@pytest.mark.parametrize("allow_web", [False, True])
def test_uncertain_brand_does_not_persist(allow_web):
    client = Mock(side_effect=[{"confidence": "high", "category": "未知"}, {"confidence": "low", "category": "美妆"}])
    search = Mock(return_value=["无法确认主营业务"])
    assert brands.resolve_brand_category("新锐丙", llm_client=client, web_search=search, allow_web=allow_web) is None
    assert search.call_count == int(allow_web)
    assert brands.lookup_brand("新锐丙") is None


def test_default_search_timeout_and_snippets(monkeypatch):
    request = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(brands, "urlopen", request)
    assert brands._web_search("示例") == []
    assert request.call_args.kwargs["timeout"] == 2.5
    response = Mock()
    response.read.return_value = '<a class="result__snippet">主营<b>面膜</b>&amp;精华</a>'.encode()
    request.side_effect = None
    request.return_value.__enter__ = Mock(return_value=response)
    request.return_value.__exit__ = Mock(return_value=False)
    assert brands._web_search("示例") == ["主营面膜&精华"]


def test_unverified_quote_never_triggers_web_or_pass():
    search = Mock()
    client = Mock(return_value={"items": [
        {"brand": "新锐丁", "quote": "运营其他店铺", "confidence": "low"},
        {"category": "美妆", "quote": "不存在的引文", "confidence": "high"},
    ]})
    assert evaluate("运营其他店铺", llm_client=client, web_search=search).status == "UNKNOWN"
    search.assert_not_called()
    assert evaluate("运营男装店铺", llm_client=Mock(return_value="invalid json")).status == "FAIL"


def test_low_confidence_brand_without_web_results_remains_unknown():
    quote = "运营新锐乙"
    client = Mock(side_effect=[{"items": [{"brand": "新锐乙", "quote": quote, "confidence": "low"}]}, {}])
    search = Mock(return_value=[])
    assert evaluate(quote, llm_client=client, web_search=search).status == "UNKNOWN"
    search.assert_called_once_with("新锐乙")
    assert brands.lookup_brand("新锐乙") is None


@pytest.mark.parametrize(("text", "status"), [
    ("工作经历：UNOVE运营", "PASS"), ("工作经历：只了解彩妆", "PARTIAL"),
    ("工作经历：男装店长", "FAIL"), ("工作经历：运营专员", "UNKNOWN"),
])
def test_shadow_with_verified_evidence(text, status):
    task = RecruitmentTask("运营", [RULE], [], None, None, "screen")
    sources = {"dom": text}
    candidate = dict(candidate_id="demo", capture_status="complete", capture_warnings=[], sources=sources,
                     structured_evidence=extract_resume_evidence(sources))
    report = evidence_report(candidate, "batch", date(2026, 1, 1), task=task)
    shadow = evaluate_shadow(task, report, candidate, [])
    criterion, = shadow["criteria"]
    assert shadow["status"] == criterion["status"] == status
    assert "RULE_SCOPE_UNCLEAR" not in criterion["reason_codes"]
    if status != "UNKNOWN":
        key, = criterion["evidence_ids"]
        ref = shadow["evidence"][key]
        assert text[ref["start"]:ref["end"]] == ref["quote"]

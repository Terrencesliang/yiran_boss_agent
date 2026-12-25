import json
import argparse
from datetime import date
from pathlib import Path

from boss_agent.chrome_debug import ChromeDebugClient
from boss_agent.chrome_debug import build_attachment_preview_probe_expression
from boss_agent.chrome_debug import build_apply_recommend_filters_expression
from boss_agent.chrome_debug import build_capture_recommend_candidates_expression_v2
from boss_agent.chrome_debug import build_click_recommend_card_greet_expression
from boss_agent.chrome_debug import build_capture_conversation_expression
from boss_agent.chrome_debug import build_dismiss_recommend_popup_cards_expression
from boss_agent.chrome_debug import build_download_click_probe_expression
from boss_agent.chrome_debug import build_chrome_launch_command
from boss_agent.chrome_debug import build_capture_job_search_detail_expression
from boss_agent.chrome_debug import build_job_search_layout_expression
from boss_agent.chrome_debug import build_job_search_immediate_communication_expression
from boss_agent.chrome_debug import build_job_search_expectation_expression
from boss_agent.chrome_debug import build_job_search_navigation_probe_expression
from boss_agent.chrome_debug import build_return_to_job_search_expression
from boss_agent.chrome_debug import build_scroll_job_search_list_expression
from boss_agent.chrome_debug import classify_page
from boss_agent.chrome_debug import match_job_description_for_ai_work
from boss_agent.cli import _load_screen_recommend_detail_config
from boss_agent.cli import _format_keyword_evidence
from boss_agent.cli import _analyze_candidate_precheck
from boss_agent.cli import _reply_unread_with_knowledge
from boss_agent.cli import _request_resume_new_greetings
from boss_agent.cli import _screen_recommend_detail
from boss_agent.drafting import draft_reply
from boss_agent.knowledge_base import answer_question_from_knowledge
from boss_agent.knowledge_base import answer_question_from_knowledge_detailed
from boss_agent.knowledge_base import load_knowledge_base
from boss_agent.knowledge_base import suggest_follow_up_question
from boss_agent.knowledge_base import summarize_job_from_knowledge
from boss_agent.recommendation import score_recommendation
from boss_agent.scoring import score_conversation


FIXTURES = Path(__file__).parent / "fixtures"


def test_format_keyword_evidence_includes_summary_and_source_text() -> None:
    analysis = {
        "keywordMatch": {
            "matches": [
                {
                    "keyword": "天猫",
                    "matchedTerm": "淘宝",
                    "evidenceSummary": "命中淘宝：曾负责淘宝店铺运营",
                    "evidenceText": "曾负责淘宝店铺运营，包含商品上下架、活动策划和店铺日常数据分析。",
                }
            ]
        }
    }

    result = _format_keyword_evidence(analysis)

    assert "天猫 -> 淘宝" in result
    assert "命中淘宝" in result
    assert "淘宝店铺运营" in result


def test_list_pages_uses_json_list_payload() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    pages = client.list_pages()

    assert len(pages) == 2
    assert pages[0]["title"] == "Boss直聘"
    assert pages[0]["type"] == "page"


def test_version_returns_browser_metadata() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    version = client.version()

    assert version["Browser"] == "Chrome/136.0.0.0"
    assert version["Protocol-Version"] == "1.3"


def test_build_chrome_launch_command_uses_remote_debugging_flags() -> None:
    command = build_chrome_launch_command(
        chrome_path=Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        user_data_dir=Path(r"D:\BOSS直聘\boss-agent\.chrome-profile"),
        port=9222,
    )

    assert command[0].endswith("chrome.exe")
    assert "--remote-debugging-port=9222" in command
    assert "--remote-allow-origins=*" not in command
    assert "--user-data-dir=D:\\BOSS直聘\\boss-agent\\.chrome-profile" in command


def test_connect_cdp_suppresses_origin_header(monkeypatch) -> None:
    captured = {}

    def fake_create_connection(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", fake_create_connection)
    ChromeDebugClient._connect_cdp("ws://127.0.0.1:9445/devtools/page/1", timeout=7)

    assert captured["url"] == "ws://127.0.0.1:9445/devtools/page/1"
    assert captured["kwargs"] == {"timeout": 7, "suppress_origin": True}


def test_classify_page_detects_boss_chat_page() -> None:
    page = {
        "title": "Boss直聘",
        "url": "https://www.zhipin.com/web/geek/chat",
        "type": "page",
    }

    classified = classify_page(page)

    assert classified["platform"] == "boss"
    assert classified["pageType"] == "chat"


def test_capture_text_from_mock_page_returns_visible_text() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    captured = client.capture_visible_text(url_contains="/web/geek/chat")

    assert captured["title"] == "BOSS直聘"
    assert "您好" in captured["text"]
    assert captured["url"].startswith("https://www.zhipin.com/web/geek/chat")


def test_capture_structured_conversation_from_mock_page_returns_chat_fields() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    captured = client.capture_conversation(url_contains="/web/geek/chat")

    assert captured["candidateName"] == "徐先生"
    assert captured["company"] == "欧琳集团有限公司"
    assert captured["role"] == "招聘专员"
    assert captured["jobTitle"] == "AI 产品落地经理"
    assert captured["messages"][0]["text"].startswith("占用您百忙之中")


def test_capture_structured_hr_conversation_from_mock_page_returns_hr_fields() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    captured = client.capture_conversation(url_contains="/web/chat/index")

    assert captured["candidateName"] == "兰先生"
    assert captured["jobTitle"] == "电商运营经理"
    assert captured["salary"] == "15-20K"
    assert captured["city"] == "深圳"
    assert captured["messages"][2]["direction"] == "outbound"
    assert captured["messages"][3]["direction"] == "inbound"


def test_score_conversation_marks_intro_message_as_medium_priority() -> None:
    conversation = json.loads((FIXTURES / "conversation_structured.json").read_text(encoding="utf-8"))

    score = score_conversation(conversation)

    assert score["match_score"] == 70
    assert score["reply_priority"] == "medium"
    assert score["risk_level"] == "low"
    assert "已识别岗位信息" in score["reasons"][0]


def test_score_conversation_marks_not_fit_message_as_close_conversation() -> None:
    conversation = {
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "抱歉应该是投错了，我更适合做直播运营这一块"},
        ],
    }

    score = score_conversation(conversation)

    assert score["recommended_action"] == "close_conversation"


def test_draft_reply_generates_resume_request_message() -> None:
    conversation = json.loads((FIXTURES / "conversation_structured.json").read_text(encoding="utf-8"))
    score = score_conversation(conversation)

    draft = draft_reply(conversation, score)

    assert draft["tone"] == "professional"
    assert draft["intent"] == "continue_conversation"
    assert "您好" in draft["body"]
    assert draft["body"]


def test_draft_reply_for_hr_resume_flow_does_not_request_resume_again() -> None:
    conversation = json.loads((FIXTURES / "hr_conversation_structured.json").read_text(encoding="utf-8"))
    score = score_conversation(conversation)

    draft = draft_reply(conversation, score)

    assert draft["tone"] == "professional"
    assert draft["body"].startswith("您好，")
    assert "简历我这边先看一下" in draft["body"]
    assert draft["follow_up_questions"] == []


def test_draft_reply_for_not_fit_message_does_not_request_resume() -> None:
    conversation = {
        "candidateName": "邬先生",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "抱歉应该是投错了，我更适合做直播运营这一块"},
        ],
    }
    score = score_conversation(conversation)

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "不继续推进这个岗位" in draft["body"]
    assert "简历" not in draft["body"]


def test_draft_reply_answers_candidate_question_before_requesting_resume() -> None:
    conversation = {
        "candidateName": "周先生",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "outbound", "text": "你好，你主要是做什么品类呢？"},
            {"direction": "inbound", "text": "主要做美妆和个护，请问这个岗位目前还在招聘吗？"},
        ],
    }
    score = {
        "recommended_action": "review_and_reply",
    }

    draft = draft_reply(conversation, score)

    assert "岗位目前还在招聘" in draft["body"]
    assert "简历" not in draft["body"]
    assert draft["follow_up_questions"] == []


def test_draft_reply_for_job_interest_message_requests_resume_or_experience() -> None:
    conversation = {
        "candidateName": "油条",
        "jobTitle": "高级天猫运营（美妆）",
        "messages": [
            {"direction": "inbound", "text": "我想应聘贵公司的高级天猫运营（美妆），盼望回复，谢谢！"},
        ],
    }
    score = {
        "recommended_action": "review",
    }

    draft = draft_reply(conversation, score)

    assert "感谢关注 高级天猫运营（美妆）" in draft["body"]
    assert "简历" in draft["body"] or "经验" in draft["body"]
    assert "我先看一下当前沟通内容" not in draft["body"]
    assert "油条" not in draft["body"]


def test_draft_reply_uses_latest_inbound_message_even_if_last_message_is_system() -> None:
    conversation = {
        "candidateName": "油条",
        "jobTitle": "高级天猫运营（美妆）",
        "messages": [
            {"direction": "inbound", "text": "我想应聘贵公司的高级天猫运营（美妆），盼望回复，谢谢！"},
            {"direction": "system", "text": "你撤回了一条消息 重新编辑"},
        ],
    }
    score = {
        "recommended_action": "review",
    }

    draft = draft_reply(conversation, score)

    assert "感谢关注 高级天猫运营（美妆）" in draft["body"]
    assert "我先看一下当前沟通内容" not in draft["body"]
    assert "油条" not in draft["body"]


def test_load_knowledge_base_reads_job_and_company_txt_files() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")

    assert "电商运营经理" in knowledge["jobs"]
    assert knowledge["jobs"]["电商运营经理"]["faq"][0]["question"] == "这个岗位还在招聘吗？"
    assert knowledge["company"]["faq"][0]["question"] == "公司是做什么的？"


def test_answer_question_from_knowledge_matches_job_faq() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")
    conversation = {
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "请问这个岗位还在招聘吗？"},
        ],
    }

    answer = answer_question_from_knowledge(conversation, knowledge)

    assert answer == "这个岗位目前还在招聘。"


def test_answer_question_from_knowledge_matches_exact_file_name_before_aliases() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")
    conversation = {
        "jobTitle": "电商运营经理（美妆）",
        "messages": [
            {"direction": "inbound", "text": "请问这个岗位还在招聘吗？"},
        ],
    }

    answer = answer_question_from_knowledge(conversation, knowledge)

    assert answer == "这个岗位目前还在招聘。"


def _write_routed_knowledge(tmp_path: Path) -> Path:
    base = tmp_path / "knowledge"
    job_root = base / "jobs" / "电商运营经理"
    (base / "global" / "company").mkdir(parents=True)
    for category in ("company", "job", "compensation", "department"):
        (job_root / category).mkdir(parents=True)

    (base / "global" / "company" / "company.txt").write_text(
        "[常见问答]\n"
        "Q: 公司是做什么的？\n"
        "A: 公司主要做美妆电商业务。\n"
        "Q: 公司氛围怎么样？\n"
        "A: 公司整体氛围年轻直接。\n",
        encoding="utf-8",
    )
    (job_root / "company" / "company.txt").write_text(
        "[常见问答]\n"
        "Q: 公司氛围怎么样？\n"
        "A: 这个岗位所在团队节奏清晰，协作比较直接。\n",
        encoding="utf-8",
    )
    (job_root / "job" / "job.txt").write_text(
        "[岗位名称]\n电商运营经理\n\n"
        "[岗位职责]\n1、统筹天猫、京东、小红书等平台运营。\n\n"
        "[常见问答]\n"
        "Q: 这个岗位还在招吗？\n"
        "A: 这个岗位目前还在招聘。\n",
        encoding="utf-8",
    )
    (job_root / "compensation" / "salary.txt").write_text(
        "[常见问答]\n"
        "Q: 薪资范围是多少？\n"
        "A: 薪资范围是 20k-28k，具体结合经验评估。\n",
        encoding="utf-8",
    )
    (job_root / "department" / "org.txt").write_text(
        "[常见问答]\n"
        "Q: 部门架构是怎样的？\n"
        "A: 部门分为运营、投放和内容协作小组。\n",
        encoding="utf-8",
    )
    return base


def test_routed_knowledge_answers_compensation_and_department(tmp_path: Path) -> None:
    knowledge = load_knowledge_base(_write_routed_knowledge(tmp_path))
    conversation = {
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "这个岗位薪资范围是多少，部门架构是怎样的？"},
        ],
    }

    result = answer_question_from_knowledge_detailed(conversation, knowledge)

    assert result["reason"] == "matched"
    assert set(result["intents"]) == {"compensation", "department"}
    assert result["jobFolder"] == "电商运营经理"
    assert "20k-28k" in result["answer"]
    assert "运营、投放和内容协作小组" in result["answer"]


def test_routed_knowledge_company_prefers_job_folder_then_global(tmp_path: Path) -> None:
    knowledge = load_knowledge_base(_write_routed_knowledge(tmp_path))
    job_company = {
        "jobTitle": "电商运营经理",
        "messages": [{"direction": "inbound", "text": "公司氛围怎么样？"}],
    }
    global_company = {
        "jobTitle": "电商运营经理",
        "messages": [{"direction": "inbound", "text": "公司是做什么的？"}],
    }

    assert answer_question_from_knowledge(job_company, knowledge) == "这个岗位所在团队节奏清晰，协作比较直接。"
    assert answer_question_from_knowledge(global_company, knowledge) == "公司主要做美妆电商业务。"


def test_routed_knowledge_does_not_cross_job_for_salary(tmp_path: Path) -> None:
    base = _write_routed_knowledge(tmp_path)
    knowledge = load_knowledge_base(base)
    conversation = {
        "jobTitle": "不存在岗位",
        "messages": [{"direction": "inbound", "text": "薪资范围是多少？"}],
    }

    result = answer_question_from_knowledge_detailed(conversation, knowledge)

    assert result["answer"] is None
    assert result["reason"] == "job_not_matched"


def test_routed_knowledge_ambiguous_fuzzy_job_does_not_answer(tmp_path: Path) -> None:
    base = tmp_path / "knowledge"
    for folder in ("电商运营经理（美妆）", "电商运营经理（家电）"):
        job_dir = base / "jobs" / folder / "compensation"
        job_dir.mkdir(parents=True)
        (job_dir / "salary.txt").write_text(
            "[常见问答]\nQ: 薪资范围是多少？\nA: 薪资需要按具体岗位确认。\n",
            encoding="utf-8",
        )
    knowledge = load_knowledge_base(base)
    conversation = {
        "jobTitle": "电商运营经理",
        "messages": [{"direction": "inbound", "text": "薪资范围是多少？"}],
    }

    result = answer_question_from_knowledge_detailed(conversation, knowledge)

    assert result["answer"] is None
    assert result["reason"] == "job_not_matched"


def test_answer_question_from_knowledge_matches_company_faq() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")
    conversation = {
        "company": "欧琳集团有限公司",
        "messages": [
            {"direction": "inbound", "text": "请问公司是做什么的？"},
        ],
    }

    answer = answer_question_from_knowledge(conversation, knowledge)

    assert answer == "公司目前重点布局电商相关业务，团队在持续扩张。"


def test_answer_question_from_knowledge_matches_company_location_faq() -> None:
    knowledge = load_knowledge_base(Path(r"D:\BOSS直聘\boss-agent\knowledge"))
    conversation = {
        "company": "深圳市依然电商科技有限公司",
        "messages": [
            {"direction": "inbound", "text": "请问公司在哪里？"},
        ],
    }

    answer = answer_question_from_knowledge(conversation, knowledge)

    assert answer == "公司办公地点在深圳南山。"


def test_answer_question_from_knowledge_matches_job_location_faq() -> None:
    knowledge = load_knowledge_base(Path(r"D:\BOSS直聘\boss-agent\knowledge"))
    conversation = {
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "这个岗位工作地点在哪里？"},
        ],
    }

    answer = answer_question_from_knowledge(conversation, knowledge)

    assert answer == "这个岗位工作地点在深圳南山。"


def test_summarize_job_from_knowledge_extracts_first_job_line() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")
    conversation = {
        "jobTitle": "电商运营经理",
    }

    summary = summarize_job_from_knowledge(conversation, knowledge)

    assert summary is not None
    assert "统筹与电商平台" in summary


def test_draft_reply_uses_txt_knowledge_for_job_question() -> None:
    conversation = {
        "candidateName": "周先生",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "请问这个岗位还在招聘吗？"},
        ],
    }
    score = {"recommended_action": "review_and_reply"}

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "这个岗位目前还在招聘" in draft["body"]
    assert draft["follow_up_questions"] == []


def test_draft_reply_uses_job_knowledge_for_interest_message() -> None:
    conversation = {
        "candidateName": "张先生",
        "jobTitle": "线上分销（美妆）",
        "messages": [
            {"direction": "inbound", "text": "您好，我对这个岗位很感兴趣，想进一步了解一下。"},
        ],
    }
    score = {"recommended_action": "request_resume_or_experience"}

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "这个岗位目前主要是" in draft["body"]
    assert "负责公司美妆产品" in draft["body"]
    assert "分销渠道" in draft["body"] or "客户类型" in draft["body"]


def test_draft_reply_for_experience_message_reuses_candidate_details() -> None:
    conversation = {
        "candidateName": "邬先生",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "做过达播账号徐嘿嘿，0-1孵化起来的"},
        ],
    }
    score = {"recommended_action": "continue_conversation"}

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "看到您提到做过达播账号徐嘿嘿，0-1孵化起来的" in draft["body"]
    assert "您提到的相关经历和" not in draft["body"]
    assert "平台" in draft["body"] or "类目" in draft["body"]


def test_draft_reply_for_long_experience_message_shortens_summary() -> None:
    conversation = {
        "candidateName": "孙蔚",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "12年电商全链路实战经验，现任电商运营总监，操盘随身WiFi品类京东天猫拼多多抖音全平台业务，带领团队从0到1实现年销超5000万元"},
        ],
    }
    score = {"recommended_action": "continue_conversation"}

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "看到您提到12年电商全链路实战经验" in draft["body"]
    assert "等经历" in draft["body"]
    assert "平台" in draft["body"] or "类目" in draft["body"]


def test_suggest_follow_up_question_prefers_job_gap_from_knowledge() -> None:
    knowledge = load_knowledge_base(FIXTURES / "knowledge")
    conversation = {
        "jobTitle": "线上分销（美妆）",
        "messages": [
            {"direction": "inbound", "text": "您好，我对这个岗位很感兴趣，想进一步了解一下。"},
        ],
    }

    question = suggest_follow_up_question(conversation, knowledge)

    assert question is not None
    assert "分销渠道" in question or "客户类型" in question


def test_draft_reply_for_job_question_can_answer_then_follow_up_with_knowledge_gap() -> None:
    conversation = {
        "candidateName": "周先生",
        "jobTitle": "电商运营经理",
        "messages": [
            {"direction": "inbound", "text": "请问这个岗位还在招聘吗？"},
        ],
    }
    score = {"recommended_action": "answer_question"}

    draft = draft_reply(conversation, score, knowledge_dir=FIXTURES / "knowledge")

    assert "这个岗位目前还在招聘" in draft["body"]
    assert "平台" in draft["body"] or "类目" in draft["body"] or "渠道" in draft["body"]


def test_fill_chat_input_mock_returns_selector_and_body() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.fill_chat_input(
        body="测试消息",
        url_contains="/web/geek/chat",
    )

    assert result["filled"] is True
    assert result["selector"] == ".chat-input"
    assert result["body"] == "测试消息"


def test_click_resume_consent_mock_returns_click_result() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.click_resume_consent(url_contains="/web/chat/index")

    assert result["clicked"] is True
    assert result["selector"] == ".op a.btn"
    assert result["text"] == "同意"


def test_detect_resume_consent_prompt_from_mock_returns_visible_prompt() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.detect_resume_consent_prompt(url_contains="/web/chat/index")

    assert result["visible"] is True
    assert result["hasAgreeButton"] is True
    assert result["hasRejectButton"] is True


def test_click_resume_consent_does_not_dispatch_escape_key(monkeypatch) -> None:
    class DummySocket:
        def close(self) -> None:
            pass

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        client,
        "list_pages",
        lambda: [{"type": "page", "url": "https://www.zhipin.com/web/chat/index", "webSocketDebuggerUrl": "ws://mock"}],
    )
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", lambda *args, **kwargs: DummySocket())
    monkeypatch.setattr(
        client,
        "_send_cdp_command",
        lambda ws, method, params: {
            "result": {"result": {"value": json.dumps({"clicked": True, "selector": ".op a.btn", "text": "同意"})}}
        },
    )
    # 同意简历按钮只执行点击，绝不能触发关闭弹窗的 Esc 兜底
    monkeypatch.setattr(
        client,
        "_dispatch_escape_key",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("click_resume_consent must not press Escape")),
    )

    result = client.click_resume_consent(url_contains="/web/chat/index")

    assert result == {"clicked": True, "selector": ".op a.btn", "text": "同意"}
    assert "closed" not in result
    assert "escapeFallback" not in result


def test_chat_input_and_consent_methods_return_matching_schema_when_cdp_has_no_value(monkeypatch) -> None:
    class DummySocket:
        def close(self) -> None:
            pass

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(
        client,
        "list_pages",
        lambda: [{"type": "page", "url": "https://www.zhipin.com/web/chat/index", "webSocketDebuggerUrl": "ws://mock"}],
    )
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", lambda *args, **kwargs: DummySocket())
    monkeypatch.setattr(client, "_send_cdp_command", lambda ws, method, params: {"result": {"result": {}}})

    fill_res = client.fill_chat_input("你好", url_contains="/web/chat/index")
    assert fill_res["filled"] is False
    assert fill_res["selector"] == ".chat-input"
    assert fill_res["body"] == "你好"
    assert fill_res["reason"] == "runtime_evaluate_no_value"
    assert "closed" not in fill_res

    consent_res = client.click_resume_consent(url_contains="/web/chat/index")
    assert consent_res["clicked"] is False
    assert consent_res["selector"] == ".op a.btn"
    assert consent_res["text"] == "同意"
    assert consent_res["reason"] == "runtime_evaluate_no_value"

    prompt_res = client.detect_resume_consent_prompt(url_contains="/web/chat/index")
    assert prompt_res["visible"] is False
    assert prompt_res["hasAgreeButton"] is False
    assert prompt_res["hasRejectButton"] is False
    assert prompt_res["reason"] == "runtime_evaluate_no_value"
    assert "closed" not in prompt_res


def test_capture_attachment_preview_link_from_mock_returns_preview_url() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_attachment_preview_link(url_contains="/web/chat/index")

    assert result["type"] == "attachment_preview"
    assert "preview4boss" in result["previewUrl"]


def test_capture_unread_inbox_from_mock_returns_unread_conversations() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_unread_inbox(url_contains="/web/chat/index")

    assert result["activeFilter"] == "未读"
    assert result["count"] == 3
    assert result["conversations"][0]["candidateName"] == "华嫣"
    assert result["conversations"][0]["unreadCount"] == "2"


def test_capture_unread_inbox_scrolled_from_mock_marks_scroll_capture() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_unread_inbox_scrolled(
        url_contains="/web/chat/index",
        max_items=100,
        max_scrolls=12,
    )

    assert result["count"] == 3
    assert result["scrollCapture"]["enabled"] is True
    assert result["scrollCapture"]["maxItems"] == 100
    assert result["scrollCapture"]["maxScrolls"] == 12


def test_capture_job_filter_options_from_mock_returns_jobs() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_job_filter_options(url_contains="/web/chat/index")

    assert result["selected"] == "全部职位"
    assert "文员 _ 珠海 5-6K" in result["options"]


def test_switch_job_filter_from_mock_returns_selected_job() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.switch_job_filter(job_text="销售 _ 广州 8-12K", url_contains="/web/chat/index")

    assert result["switched"] is True
    assert result["selected"] == "销售 _ 广州 8-12K"


def test_traverse_job_search_from_mock_returns_split_pane_details() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.traverse_job_search(max_count=1)

    assert result["started"] is True
    assert result["ready"] is True
    assert result["count"] == 1
    assert result["jobs"][0]["title"] == "AI应用技术总监"
    assert result["jobs"][0]["salary"] == "16-25K"
    assert result["jobs"][0]["aiWorkMatch"]["matched"] is True
    assert result["jobs"][0]["communication"]["wouldClick"] is True
    assert result["stopReason"] == "max_count"


def test_job_search_expressions_cover_navigation_layout_scroll_and_detail() -> None:
    navigation = build_job_search_navigation_probe_expression()
    expectation = build_job_search_expectation_expression("IT技术支持(深圳)")
    layout = build_job_search_layout_expression()
    scroll = build_scroll_job_search_list_expression()
    detail = build_capture_job_search_detail_expression("job-1", "AI应用技术总监\n16-25K")
    communicate = build_job_search_immediate_communication_expression()
    recovery = build_return_to_job_search_expression("https://www.zhipin.com/web/geek/jobs")

    assert "job_button_not_found" in navigation
    assert "IT技术支持(深圳)" in expectation
    assert "expectation_not_found" in expectation
    assert "document.readyState === 'complete'" in layout
    assert "detailSignature" in layout
    assert "scroller.scrollTop" in scroll
    assert '"job-1"' in detail
    assert "AI应用技术总监" in detail
    assert "立即沟通" in communicate
    assert "history.back()" in recovery
    assert "留在此页" in recovery


def test_match_job_description_requires_ai_and_automation_or_development() -> None:
    automation = match_job_description_for_ai_work("负责大模型 Agent 工作流自动化和流程编排")
    development = match_job_description_for_ai_work("负责 AI 应用的软件开发、Python 编码和工程化")
    unrelated_automation = match_job_description_for_ai_work("负责财务RPA自动化流程维护")
    ai_only = match_job_description_for_ai_work("关注人工智能行业发展趋势和产品规划")

    assert automation["matched"] is True
    assert development["matched"] is True
    assert unrelated_automation["matched"] is False
    assert ai_only["matched"] is False


def test_traverse_job_search_send_clicks_only_matching_mock_job() -> None:
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222", mock_dir=FIXTURES)

    result = client.traverse_job_search(max_count=2, send=True)

    assert result["matchedCount"] == 1
    assert result["communicationCount"] == 1
    assert result["jobs"][0]["communication"]["clicked"] is True
    assert result["jobs"][1]["communication"]["clicked"] is False


def test_immediate_communication_clicks_stay_on_page_before_continuing() -> None:
    class StayOnPageClient(ChromeDebugClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.clicks: list[tuple[float, float]] = []
            self.layout_reads = 0

        def _evaluate_json(self, websocket_url: str, expression: str, timeout: float = 5) -> dict:
            if "immediate_communication_button_not_found" in expression:
                return {"found": True, "button": {"x": 100, "y": 50}, "text": "立即沟通"}
            if "stay_on_page" in expression:
                return {"action": "stay_on_page", "stayButton": {"x": 80, "y": 40}, "text": "留在此页"}
            if "detailSignature" in expression:
                self.layout_reads += 1
                return {
                    "ready": self.layout_reads > 1,
                    "url": "https://www.zhipin.com/web/geek/jobs",
                }
            raise AssertionError("unexpected expression")

        def _dispatch_mouse_click(self, websocket_url: str, x: float, y: float) -> None:
            self.clicks.append((x, y))

    client = StayOnPageClient()

    result = client._click_job_search_immediate_communication(
        websocket_url="ws://mock",
        return_url="https://www.zhipin.com/web/geek/jobs",
        wait_timeout_seconds=1,
    )

    assert result["clicked"] is True
    assert result["stayOnPageClicked"] is True
    assert result["continuedOnJobPage"] is True
    assert client.clicks == [(100, 50), (80, 40)]


def test_switch_conversation_status_tab_from_mock_matches_new_greeting_count() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.switch_conversation_status_tab(label="\u65b0\u62db\u547c", url_contains="/web/chat/index")

    assert result["switched"] is True
    assert result["matchedText"] == "\u65b0\u62db\u547c(45)"


def test_click_request_resume_button_from_mock_returns_click_result() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.click_request_resume_button(url_contains="/web/chat/index")

    assert result["clicked"] is True
    assert result["text"] == "\u6c42\u7b80\u5386"


class RequestResumeFakeClient:
    def __init__(
        self,
        *,
        job_switched: bool = True,
        conversation_text: str = "\u5019\u9009\u4eba\u60f3\u6c9f\u901a",
        profile_text: str = "2022.05-2026.05 \u67d0\u516c\u53f8 \u5929\u732b\u8fd0\u8425",
        candidate_salary: str = "11-15K",
        online_resume_opened: bool = True,
        resume_text: str = "\u5019\u9009\u4eba\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c\uff0c\u8d1f\u8d23\u5e97\u94fa\u8fd0\u8425\u548c\u6d3b\u52a8\u7b56\u5212\u3002",
    ) -> None:
        self.job_switched = job_switched
        self.conversation_text = conversation_text
        self.profile_text = profile_text
        self.candidate_salary = candidate_salary
        self.online_resume_opened = online_resume_opened
        self.resume_text = resume_text
        self.filled_messages = []
        self.sent_messages = 0
        self.request_resume_clicks = 0
        self.online_resume_open_calls = 0
        self.common_phrase_clicks = 0

    def switch_conversation_status_tab(self, label: str, url_contains=None) -> dict:
        return {"switched": True, "label": label, "matchedText": "\u65b0\u62db\u547c(45)"}

    def switch_job_filter(self, job_text: str, url_contains=None) -> dict:
        return {"switched": self.job_switched, "jobText": job_text, "selected": job_text if self.job_switched else ""}

    def switch_message_filter(self, label: str, url_contains=None) -> dict:
        return {"switched": True, "label": label}

    def capture_unread_inbox_scrolled(
        self,
        url_contains=None,
        max_items: int = 200,
        max_scrolls: int = 20,
    ) -> dict:
        return {
            "activeFilter": "\u672a\u8bfb",
            "count": 1,
            "scrollCapture": {"enabled": True, "maxItems": max_items, "maxScrolls": max_scrolls},
            "conversations": [
                {
                    "dataId": "candidate-1",
                    "candidateName": "\u674e\u5973\u58eb",
                    "jobTitle": "\u6587\u5458 _ \u73e0\u6d77 5-6K",
                    "summary": "\u60a8\u597d",
                }
            ],
        }

    def open_conversation(
        self,
        data_id=None,
        candidate_name=None,
        url_contains=None,
        max_scrolls: int = 20,
    ) -> dict:
        return {"opened": True, "dataId": data_id, "candidateName": candidate_name}

    def wait_for_conversation_ready(
        self,
        expected_candidate_name=None,
        expected_job_title=None,
        url_contains=None,
    ) -> dict:
        return {
            "ready": True,
            "conversation": {
                "candidateName": expected_candidate_name,
                "jobTitle": expected_job_title,
                "salary": self.candidate_salary,
                "profileTimeline": {"rawText": self.profile_text},
                "candidateProfileText": self.profile_text,
                "sidebarText": self.profile_text,
                "messages": [{"direction": "inbound", "text": self.conversation_text}],
            },
        }

    def fill_chat_input(self, body: str, url_contains=None) -> dict:
        self.filled_messages.append(body)
        return {"filled": True, "body": body}

    def send_current_message(self, url_contains=None) -> dict:
        self.sent_messages += 1
        return {"sent": True}

    def click_request_resume_button(self, url_contains=None) -> dict:
        self.request_resume_clicks += 1
        return {"clicked": True, "text": "\u6c42\u7b80\u5386"}

    def open_online_resume(self, url_contains=None) -> dict:
        self.online_resume_open_calls += 1
        if not self.online_resume_opened:
            return {"opened": False, "reason": "not_found", "selector": "text:\u5728\u7ebf\u7b80\u5386"}
        return {"opened": True, "selector": "text:\u5728\u7ebf\u7b80\u5386"}

    def capture_candidate_resume(self, url_contains=None) -> dict:
        return {"detailOpen": True, "rawTextPreview": self.resume_text}

    def click_first_common_phrase(self, url_contains=None) -> dict:
        self.common_phrase_clicks += 1
        return {"clicked": True, "phraseText": "\u4f60\u597d\u554a\uff0c\u53ef\u4ee5\u804a\u4e00\u804a~"}

    def close_attachment_preview(self, url_contains=None) -> dict:
        return {"closed": True}


class KnowledgeReplyFakeClient:
    def __init__(
        self,
        *,
        job_switched: bool = True,
        latest_direction: str = "inbound",
        latest_text: str = "\u8fd9\u4e2a\u5c97\u4f4d\u8fd8\u5728\u62db\u5417\uff1f",
    ) -> None:
        self.job_switched = job_switched
        self.latest_direction = latest_direction
        self.latest_text = latest_text
        self.filled_messages = []

    def switch_job_filter(self, job_text: str, url_contains=None) -> dict:
        return {"switched": self.job_switched, "jobText": job_text, "selected": job_text if self.job_switched else ""}

    def switch_message_filter(self, label: str, url_contains=None) -> dict:
        return {"switched": True, "label": label}

    def capture_unread_inbox_scrolled(
        self,
        url_contains=None,
        max_items: int = 200,
        max_scrolls: int = 20,
    ) -> dict:
        return {
            "activeFilter": "\u672a\u8bfb",
            "count": 1,
            "scrollCapture": {"enabled": True, "maxItems": max_items, "maxScrolls": max_scrolls},
            "conversations": [
                {
                    "dataId": "candidate-1",
                    "candidateName": "\u674e\u5973\u58eb",
                    "jobTitle": "\u6587\u5458 _ \u73e0\u6d77 5-6K",
                    "summary": self.latest_text,
                }
            ],
        }

    def open_conversation(
        self,
        data_id=None,
        candidate_name=None,
        url_contains=None,
        max_scrolls: int = 20,
    ) -> dict:
        return {"opened": True, "dataId": data_id, "candidateName": candidate_name}

    def wait_for_conversation_ready(
        self,
        expected_candidate_name=None,
        expected_job_title=None,
        url_contains=None,
    ) -> dict:
        return {
            "ready": True,
            "conversation": {
                "candidateName": expected_candidate_name,
                "jobTitle": expected_job_title,
                "messages": [{"direction": self.latest_direction, "text": self.latest_text}],
            },
        }

    def fill_chat_input(self, body: str, url_contains=None) -> dict:
        self.filled_messages.append(body)
        return {"filled": True, "body": body}

    def send_current_message(self, url_contains=None) -> dict:
        return {"sent": True}


def _write_reply_faq(tmp_path: Path) -> Path:
    knowledge_file = tmp_path / "reply_faq.txt"
    knowledge_file.write_text(
        "Q: 这个岗位还在招吗？\n"
        "A: 您好，这个岗位目前还在招聘，可以继续沟通。\n",
        encoding="utf-8",
    )
    return knowledge_file


def test_reply_unread_with_knowledge_send_fills_and_sends(tmp_path: Path) -> None:
    client = KnowledgeReplyFakeClient()

    result = _reply_unread_with_knowledge(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        knowledge_file=_write_reply_faq(tmp_path),
        max_count=1,
        inbox_scrolls=5,
        operation_delay_seconds=0,
        send=True,
    )

    assert result["dryRun"] is False
    assert result["successCount"] == 1
    assert result["results"][0]["matchedFaq"] == "这个岗位还在招吗？"
    assert result["results"][0]["reply"] == "您好，这个岗位目前还在招聘，可以继续沟通。"
    assert result["results"][0]["send"]["sent"] is True
    assert client.filled_messages == ["您好，这个岗位目前还在招聘，可以继续沟通。"]


def test_reply_unread_with_knowledge_skips_unmatched_message(tmp_path: Path) -> None:
    client = KnowledgeReplyFakeClient(latest_text="\u6211\u6709\u4e09\u5e74\u7ecf\u9a8c")

    result = _reply_unread_with_knowledge(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        knowledge_file=_write_reply_faq(tmp_path),
        max_count=1,
        inbox_scrolls=5,
        operation_delay_seconds=0,
        send=True,
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["results"][0]["reason"] == "knowledge_not_matched"
    assert client.filled_messages == []


def test_reply_unread_with_knowledge_skips_latest_outbound(tmp_path: Path) -> None:
    client = KnowledgeReplyFakeClient(latest_direction="outbound")

    result = _reply_unread_with_knowledge(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        knowledge_file=_write_reply_faq(tmp_path),
        max_count=1,
        inbox_scrolls=5,
        operation_delay_seconds=0,
        send=True,
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["results"][0]["reason"] == "latest_message_not_inbound"


def test_reply_unread_with_knowledge_stops_when_job_filter_fails(tmp_path: Path) -> None:
    client = KnowledgeReplyFakeClient(job_switched=False)

    result = _reply_unread_with_knowledge(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u4e0d\u5b58\u5728\u804c\u4f4d",
        knowledge_file=_write_reply_faq(tmp_path),
        max_count=1,
        inbox_scrolls=5,
        operation_delay_seconds=0,
        send=True,
    )

    assert result["reason"] == "job_filter_not_switched"
    assert result["snapshotCount"] == 0
    assert result["processedCount"] == 0


def _freeze_resume_request_precheck_date(monkeypatch) -> None:
    class FixtureDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 5, 26)

    monkeypatch.setattr("boss_agent.cli.date", FixtureDate)


def test_request_resume_new_greetings_matching_online_resume_sends_first_common_phrase(monkeypatch) -> None:
    _freeze_resume_request_precheck_date(monkeypatch)
    client = RequestResumeFakeClient()

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        message="\u60a8\u597d\uff0c\u65b9\u4fbf\u53d1\u4e00\u4efd\u7b80\u5386\u5417\uff1f",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["dryRun"] is False
    assert result["successCount"] == 1
    assert result["failedCount"] == 0
    assert result["results"][0]["commonPhrase"]["clicked"] is True
    assert result["results"][0]["send"]["sent"] is True
    assert result["results"][0]["draftFill"] is None
    assert result["results"][0]["requestResume"] is None
    assert client.filled_messages == []
    assert client.common_phrase_clicks == 1
    assert client.sent_messages == 1
    assert client.request_resume_clicks == 0


def test_request_resume_new_greetings_salary_precheck_then_resume_ocr_then_common_phrase() -> None:
    client = RequestResumeFakeClient(
        candidate_salary="11-15K",
        profile_text="2023.01-\u81f3\u4eca \u67d0\u7535\u5546\u516c\u53f8 \u5929\u732b\u8fd0\u8425",
        resume_text="\u672c\u4eba\u67093\u5e74\u5929\u732b\u7535\u5546\u8fd0\u8425\u7ecf\u9a8c\uff0c\u8d1f\u8d23\u5e97\u94fa\u65e5\u5e38\u8fd0\u8425\u548c\u6d3b\u52a8\u7b56\u5212\u3002",
    )

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u5929\u732b\u8fd0\u8425\uff08\u670d\u9970\uff09 _ \u6df1\u5733 11-15K",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    item = result["results"][0]
    assert item["candidatePrecheck"]["skip"] is False
    assert item["candidatePrecheck"]["jobSalary"]["raw"] == "11-15K"
    assert item["candidatePrecheck"]["candidateSalary"]["raw"] == "11-15K"
    assert item["onlineResumeOpen"]["opened"] is True
    assert item["analysis"]["meetsCriteria"] is True
    assert item["commonPhrase"]["clicked"] is True
    assert item["send"]["sent"] is True
    assert client.common_phrase_clicks == 1
    assert client.sent_messages == 1


def test_request_resume_new_greetings_skips_existing_resume_request(monkeypatch) -> None:
    _freeze_resume_request_precheck_date(monkeypatch)
    client = RequestResumeFakeClient(conversation_text="\u5bf9\u65b9\u60f3\u53d1\u9001\u9644\u4ef6\u7b80\u5386\u7ed9\u60a8")

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["results"][0]["reason"] == "resume_already_requested_or_present"
    assert result["results"][0]["send"] is None


def test_request_resume_new_greetings_stops_when_job_filter_fails() -> None:
    client = RequestResumeFakeClient(job_switched=False)

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u4e0d\u5b58\u5728\u804c\u4f4d",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["reason"] == "job_filter_not_switched"
    assert result["snapshotCount"] == 0
    assert result["processedCount"] == 0


def test_request_resume_new_greetings_skips_when_online_resume_missing(monkeypatch) -> None:
    _freeze_resume_request_precheck_date(monkeypatch)
    client = RequestResumeFakeClient(online_resume_opened=False)

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["processedCount"] == 1
    assert result["results"][0]["onlineResumeOpen"]["opened"] is False
    assert result["results"][0]["draftFill"] is None
    assert result["results"][0]["reason"] == "online_resume_not_found"
    assert client.filled_messages == []
    assert client.sent_messages == 0
    assert client.request_resume_clicks == 0


def test_request_resume_new_greetings_skips_when_online_resume_not_match(monkeypatch) -> None:
    _freeze_resume_request_precheck_date(monkeypatch)
    client = RequestResumeFakeClient(resume_text="\u5019\u9009\u4eba\u67093\u5e74\u884c\u653f\u7ecf\u9a8c")

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["results"][0]["reason"] == "criteria_not_met"
    assert result["results"][0]["draftFill"] is None
    assert client.filled_messages == []


def test_request_resume_new_greetings_skips_candidate_precheck_before_online_resume() -> None:
    client = RequestResumeFakeClient(profile_text="2023.06-2024.04 \u67d0\u516c\u53f8 \u8fd0\u8425\n26\u5e74\u6bd5\u4e1a")

    result = _request_resume_new_greetings(
        client=client,
        url_contains="/web/chat/index",
        job_text="\u6587\u5458 _ \u73e0\u6d77 5-6K",
        message="\u60a8\u597d",
        max_count=1,
        inbox_scrolls=5,
        wait_after_unread=0,
        operation_delay_seconds=0,
        send=True,
        criteria="\u67093\u5e74\u5929\u732b\u7535\u5546\u7ecf\u9a8c",
    )

    assert result["successCount"] == 0
    assert result["skippedCount"] == 1
    assert result["results"][0]["reason"] == "candidate_precheck_skipped"
    assert result["results"][0]["candidatePrecheck"]["skip"] is True
    assert client.online_resume_open_calls == 0


def test_candidate_precheck_skips_fresh_graduate_marker() -> None:
    result = _analyze_candidate_precheck(
        {"profileTimeline": {"rawText": "2023-2025 \u6e56\u5317\u5e08\u8303\u5927\u5b66 \u672c\u79d1\n26\u5e74\u6bd5\u4e1a"}},
        job_text="\u5929\u732b\u8fd0\u8425",
    )

    assert result["skip"] is True
    assert "fresh_graduate" in result["reasons"]


def test_candidate_precheck_ignores_fresh_graduate_for_assistant_or_intern_job() -> None:
    result = _analyze_candidate_precheck(
        {"profileTimeline": {"rawText": "2023-2025 \u6e56\u5317\u5e08\u8303\u5927\u5b66 \u672c\u79d1\n26\u5e74\u5e94\u5c4a\u751f"}},
        job_text="\u8fd0\u8425\u52a9\u7406/\u4e13\u5458",
    )

    assert result["skip"] is False
    assert result["freshGraduateCheckExempt"] is True


def test_candidate_precheck_skips_candidate_salary_below_job_range() -> None:
    result = _analyze_candidate_precheck(
        {
            "salary": "6-10K",
            "profileTimeline": {
                "rawText": "2024.03-\u81f3\u4eca\n2020-2024\n\u67d0\u7535\u5b50\u5546\u52a1\u516c\u53f8 \u00b7 \u5929\u732b\u8fd0\u8425\n\u67d0\u5927\u5b66 \u00b7 \u672c\u79d1"
            },
        },
        job_text="\u5929\u732b\u8fd0\u8425\uff08\u670d\u9970\uff09 _ \u6df1\u5733 11-15K",
    )

    assert result["skip"] is True
    assert "candidate_salary_below_job_range" in result["reasons"]
    assert result["jobSalary"]["min"] == 11
    assert result["candidateSalary"]["max"] == 10


def test_candidate_precheck_allows_overlapping_candidate_salary() -> None:
    result = _analyze_candidate_precheck(
        {
            "salary": "10-14K",
            "profileTimeline": {
                "rawText": "2024.03-\u81f3\u4eca\n2020-2024\n\u67d0\u7535\u5b50\u5546\u52a1\u516c\u53f8 \u00b7 \u5929\u732b\u8fd0\u8425\n\u67d0\u5927\u5b66 \u00b7 \u672c\u79d1"
            },
        },
        job_text="\u5929\u732b\u8fd0\u8425\uff08\u670d\u9970\uff09 _ \u6df1\u5733 11-15K",
    )

    assert result["skip"] is False


def test_candidate_precheck_skips_gap_between_jobs() -> None:
    result = _analyze_candidate_precheck(
        {
            "profileTimeline": {
                "rawText": "2020.01-2021.01 A\u516c\u53f8 \u8fd0\u8425\n2022.03-2026.05 B\u516c\u53f8 \u5929\u732b\u8fd0\u8425"
            }
        }
    )

    assert result["skip"] is True
    assert result["evidence"][0]["type"] == "work_gap_between_jobs"
    assert result["evidence"][0]["gapMonths"] >= 6


def test_candidate_precheck_pairs_sidebar_dates_with_descriptions_and_excludes_education() -> None:
    result = _analyze_candidate_precheck(
        {
            "profileTimeline": {
                "rawText": (
                    "2024.07-2026.04\n"
                    "2023.06-2023.10\n"
                    "2019-2024\n"
                    "\u91d1\u5c0f\u535a\u79d1\u6280\u54a8\u8be2 \u00b7 \u6570\u5b66\u6559\u5e08\n"
                    "\u4e45\u5c71\u5de5\u7a0b \u00b7 \u8fd0\u8425\u52a9\u7406/\u4e13\u5458\n"
                    "\u8386\u7530\u5b66\u9662 \u00b7 \u5de5\u7a0b\u7ba1\u7406 \u00b7 \u672c\u79d1"
                )
            }
        },
        today=date(2026, 5, 29),
    )

    work_items = result["profileTimeline"]["workExperiences"]
    assert len(work_items) == 2
    assert not any("2019-2024" in item["raw"] for item in work_items)
    assert result["skip"] is True
    assert result["evidence"][0]["gapMonths"] == 8


def test_candidate_precheck_skips_recent_gap() -> None:
    result = _analyze_candidate_precheck(
        {"profileTimeline": {"rawText": "2020.01-2024.04 A\u516c\u53f8 \u5929\u732b\u8fd0\u8425"}},
        today=date(2026, 5, 29),
    )

    assert result["skip"] is True
    assert result["evidence"][0]["type"] == "recent_work_gap"


def test_candidate_precheck_allows_current_or_continuous_work() -> None:
    result = _analyze_candidate_precheck(
        {
            "profileTimeline": {
                "rawText": "2020.01-2022.01 A\u516c\u53f8 \u8fd0\u8425\n2022.02-\u81f3\u4eca B\u516c\u53f8 \u5929\u732b\u8fd0\u8425\n2020-2024 \u67d0\u5927\u5b66 \u672c\u79d1"
            }
        },
        today=date(2026, 5, 29),
    )

    assert result["skip"] is False


def test_capture_recommend_resume_cards_from_mock_returns_cards() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_recommend_resume_cards(url_contains="/web/chat/recommend")

    assert result["count"] > 0
    assert result["cards"][0]["name"]


def test_open_conversation_from_mock_returns_selected_conversation() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.open_conversation(data_id="5682470-0", url_contains="/web/chat/index")

    assert result["opened"] is True
    assert result["dataId"] == "5682470-0"
    assert result["candidateName"] == "兰先生"


def test_click_download_icon_mock_returns_downloaded_file() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.download_resume(
        url_contains="/web/chat/index",
        downloads_dir=Path(r"C:\Users\华为\Downloads"),
    )

    assert result["clicked"] is True
    assert result["downloaded"] is True
    assert result["file"].endswith(".docx")


def test_find_latest_downloaded_file_prefers_most_recent_matching_file(tmp_path: Path) -> None:
    older = tmp_path / "old.docx"
    newer = tmp_path / "new.docx"
    older.write_text("a", encoding="utf-8")
    newer.write_text("b", encoding="utf-8")

    result = ChromeDebugClient(endpoint="http://127.0.0.1:9222").find_latest_downloaded_file(
        downloads_dir=tmp_path,
        not_before=older.stat().st_mtime - 1,
    )

    assert result == newer


def test_build_download_click_probe_expression_targets_download_icon() -> None:
    expression = build_download_click_probe_expression()

    assert "#icon-attacthment-download" in expression
    assert "getBoundingClientRect" in expression


def test_build_capture_conversation_expression_supports_hr_page_parsing() -> None:
    expression = build_capture_conversation_expression()

    assert "/web/chat/index" in expression
    assert ".chat-conversation" in expression
    assert ".item-myself" in expression


def test_build_attachment_preview_probe_expression_supports_existing_overlay_or_preview_button() -> None:
    expression = build_attachment_preview_probe_expression()

    assert "点击预览附件简历" in expression
    assert "resume-common-dialog" in expression


def test_capture_recommend_candidates_from_mock_returns_candidate_cards() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    payload = client.capture_recommend_candidates(max_count=1, url_contains="/web/boss/recommend")

    assert payload["count"] == 1
    assert payload["candidates"][0]["candidateName"] == "周女士"
    assert payload["candidates"][0]["expectedCity"] == "深圳"


def test_capture_candidate_resume_from_mock_returns_summary_fields() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    resume = client.capture_candidate_resume(url_contains="/web/boss/recommend")

    assert resume["name"] == "周女士"
    assert resume["expectedTitle"] == "电商运营经理"
    assert "天猫" in resume["rawTextPreview"]


def test_clean_ocr_text_removes_spaces_between_chinese_chars() -> None:
    text = ChromeDebugClient._clean_ocr_text(
        "\u5de5 \u4f5c \u7ecf \u5386\n"
        "\u6df1 \u5733 \u6bdb \u53cb \u8bb0 \u5ba0 \u7269 \u7528 \u54c1 \u6709 \u9650 \u516c \u53f8"
    )

    assert "\u5de5\u4f5c\u7ecf\u5386" in text
    assert "\u6df1\u5733\u6bdb\u53cb\u8bb0\u5ba0\u7269\u7528\u54c1\u6709\u9650\u516c\u53f8" in text


def test_augment_resume_with_canvas_ocr_merges_ocr_text() -> None:
    class OcrClient(ChromeDebugClient):
        def _capture_recommend_canvas_ocr(self, websocket_url: str) -> dict:
            return {
                "status": "ok",
                "text": "\u5de5\u4f5c\u7ecf\u5386\n\u6df1\u5733\u6bdb\u53cb\u8bb0\u5ba0\u7269\u7528\u54c1\u6709\u9650\u516c\u53f8 \u8fd0\u8425\u7ecf\u7406/\u4e3b\u7ba1",
                "sections": {
                    "\u5de5\u4f5c\u7ecf\u5386": "\u5de5\u4f5c\u7ecf\u5386\n\u6df1\u5733\u6bdb\u53cb\u8bb0\u5ba0\u7269\u7528\u54c1\u6709\u9650\u516c\u53f8 \u8fd0\u8425\u7ecf\u7406/\u4e3b\u7ba1"
                },
            }

    client = OcrClient(endpoint="http://127.0.0.1:9222")
    resume = client._augment_resume_with_canvas_ocr(
        "ws://example",
        {"detailOpen": True, "rawTextPreview": "\u9ec4\u6e58\n\u4e2a\u4eba\u4f18\u52bf"},
    )

    assert resume["resumeSource"] == "detail+canvas_ocr"
    assert resume["ocrStatus"] == "ok"
    assert "\u4e2a\u4eba\u4f18\u52bf" in resume["rawTextPreview"]
    assert "\u6df1\u5733\u6bdb\u53cb\u8bb0\u5ba0\u7269\u7528\u54c1\u6709\u9650\u516c\u53f8" in resume["rawTextPreview"]


def test_score_recommendation_matches_job_knowledge() -> None:
    resume = json.loads((FIXTURES / "candidate_resume.json").read_text(encoding="utf-8"))

    score = score_recommendation(
        resume,
        job_title="电商运营经理",
        knowledge_dir=FIXTURES / "knowledge",
    )

    assert score["match_score"] >= 70
    assert score["decision"] == "greet"
    assert "电商运营经理" in score["greeting"]


def test_score_recommendation_skips_weak_match() -> None:
    resume = {
        "name": "李先生",
        "expectedTitle": "直播运营",
        "expectedCity": "广州",
        "yearsOfExperience": "1年",
        "education": "大专",
        "rawTextPreview": "主要做主播排班和直播间场控",
    }

    score = score_recommendation(
        resume,
        job_title="电商运营经理",
        knowledge_dir=FIXTURES / "knowledge",
    )

    assert score["match_score"] < 70
    assert score["decision"] in {"skip", "review"}


def test_capture_recommend_job_filter_options_from_mock_returns_jobs() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.capture_recommend_job_filter_options(url_contains="/web/chat/recommend")

    assert result["selected"]
    assert result["options"]


def test_switch_recommend_job_filter_from_mock_returns_selected_job() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.switch_recommend_job_filter(
        job_text="电商运营经理（美妆）",
        url_contains="/web/chat/recommend",
    )

    assert result["switched"] is True
    assert result["selected"] == "电商运营经理（美妆）"


def test_apply_recommend_filters_supports_salary_alias_and_case_insensitive_value() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps({"\u85aa\u8d44": "10-20k"}, ensure_ascii=False),
    )

    assert "\u85aa\u8d44\u5f85\u9047[\u5355\u9009]" in expression
    assert "normalizedValue" in expression
    assert ".toLowerCase()" in expression


def test_apply_recommend_filters_confirms_once_after_all_filters() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps(
            {"\u5b66\u5386": "\u672c\u79d1", "\u5e74\u9f84": "24-31", "\u85aa\u8d44": "10-20k"},
            ensure_ascii=False,
        ),
    )

    age_section = expression[
        expression.index("const applyAgeFilter = async")
        : expression.index("const captureFilterEcho = () =>")
    ]

    assert "clickElement(confirmButton)" not in age_section
    assert expression.count("clickElement(confirmButton)") == 1
    assert "unverifiedFilters" in expression
    assert "verification" in expression


def test_apply_recommend_filters_tracks_verified_tasks_and_clicked_filters() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps(
            {"学历": "本科", "薪资": "10-20k", "经验要求": "3-5年"},
            ensure_ascii=False,
        ),
    )

    assert "filterTasks" in expression
    assert "scanPanelCapabilities" in expression
    assert "similarPanelItems" in expression
    assert "clickedFilters: appliedFilters" in expression
    assert "appliedFilters: verifiedAppliedFilters" in expression
    assert "panelScanBefore" in expression
    assert "panelScanAfter" in expression


def test_apply_recommend_filters_expression_tracks_multiselect_partials() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps(
            {"学历": ["本科", "大专"], "薪资": "10-15K,15-20K"},
            ensure_ascii=False,
        ),
    )

    assert "matchingValuesBySelected" in expression
    assert "verifiedValues" in expression
    assert "missingValues" in expression
    assert "'partial'" in expression
    assert "alreadySelected" in expression


def test_apply_recommend_filters_delays_each_multiselect_option_click() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps({"学历": "本科,大专"}, ensure_ascii=False),
        operation_delay_seconds=1,
    )

    assert "const optionClickDelayMs = actionDelayMs || 1000" in expression
    assert "const waitAfterOptionClick = async" in expression
    assert "await waitAfterOptionClick();" in expression


def test_apply_recommend_filters_waits_before_opening_filter_panel() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps({"学历": "本科"}, ensure_ascii=False),
    )
    open_panel_section = expression[
        expression.index("const openFilterPanel = async")
        : expression.index("const splitFilterValues =")
    ]

    assert "await delay(1000);" in open_panel_section
    assert "clickElement(filterTrigger);" in open_panel_section


def test_apply_recommend_filters_default_delays_are_one_second() -> None:
    expression = build_apply_recommend_filters_expression(
        json.dumps(""),
        json.dumps(""),
        json.dumps({"学历": "本科,大专"}, ensure_ascii=False),
    )

    assert "|| 300" not in expression
    assert "|| 450" not in expression
    assert "|| 500" not in expression
    assert "|| 800" not in expression
    assert "|| 900" not in expression
    assert "|| 1200" not in expression
    assert expression.count("|| 1000") >= 5


def test_apply_recommend_filters_mock_returns_task_evidence() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.apply_recommend_filters(
        job_title="",
        city="",
        filters={"薪资": "10-20k", "经验": "3-5年"},
        url_contains="/web/chat/recommend",
    )

    assert result["filterVerificationPassed"] is True
    assert result["clickedFilters"] == ["薪资", "经验"]
    assert result["appliedFilters"] == ["薪资", "经验"]
    assert result["filterTasks"][0]["normalizedKey"] == "薪资待遇"
    assert result["filterTasks"][0]["status"] == "verified"
    assert result["filterTasks"][0]["evidence"] == ["mock"]


def test_apply_recommend_filters_mock_records_multiselect_values() -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = client.apply_recommend_filters(
        job_title="",
        city="",
        filters={"学历": ["本科", "大专"], "薪资": "10-15K,15-20K"},
        url_contains="/web/chat/recommend",
    )

    assert result["filterTasks"][0]["expectedValues"] == ["本科", "大专"]
    assert result["filterTasks"][0]["clickedValues"] == ["本科", "大专"]
    assert result["filterTasks"][1]["expectedValues"] == ["10-15K", "15-20K"]


def test_age_and_gender_are_confirmed_together(monkeypatch):
    from boss_agent.chrome_debug import ChromeDebugClient

    client = ChromeDebugClient("http://example.invalid")
    monkeypatch.setattr(client, "list_pages", lambda: [])
    monkeypatch.setattr(client, "_select_page", lambda pages, url_contains: {"webSocketDebuggerUrl": "ws://mock"})
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kwargs: {
        "needsConfirm": True, "verification": {"性别": {"verified": True}},
    })
    monkeypatch.setattr(client, "_apply_recommend_age_slider", lambda **kwargs: {"applied": True, "verified": True})
    monkeypatch.setattr(client, "_verify_recommend_result_filters", lambda *args: {"failedFilters": []})
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    filters = {"年龄": "25-35", "性别": "女"}
    for panel_closed in (False, True):
        monkeypatch.setattr(client, "_confirm_recommend_filter_panel",
                            lambda websocket, exact_only: {"clicked": exact_only, "panelClosed": panel_closed})
        result = client.apply_recommend_filters("", "", filters, max_filter_retries=0, confirmed_page_filters=True)
        assert result["filterVerificationPassed"] is panel_closed
        assert all(item["verified"] is panel_closed for item in result["verification"].values())


def _age_slider_state(left: int, right: int) -> dict:
    return {
        "frameUrl": "mock",
        "rail": {"x": 100, "y": 50, "w": 300, "left": 100, "right": 400},
        "dots": [
            {"x": 100 + (left - 16) * 10, "y": 50, "label": str(left), "value": left},
            {"x": 100 + (right - 16) * 10, "y": 50, "label": str(right), "value": right},
        ],
    }


def _age_slider_unlimited_state(left: int, right: int | None) -> dict:
    right_label = "\u4e0d\u9650" if right is None else str(right)
    right_x = 400 if right is None else 100 + (right - 16) * 10
    return {
        "frameUrl": "mock",
        "rail": {"x": 100, "y": 50, "w": 300, "left": 100, "right": 400},
        "dots": [
            {"x": 100 + (left - 16) * 10, "y": 50, "label": str(left), "value": left},
            {
                "x": right_x,
                "y": 50,
                "label": right_label,
                "value": right,
                "isUnlimited": right is None,
            },
        ],
    }


class PreparedAgeSliderClient(ChromeDebugClient):
    def _prepare_recommend_age_slider(self, websocket_url: str, reopen: bool = False) -> dict:
        assert websocket_url == "ws://mock"
        return {"panelOpen": True, "ageFound": True, "dotCount": 2}


def test_apply_recommend_age_slider_closed_loop_reaches_target() -> None:
    class AgeClient(PreparedAgeSliderClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.states = [
                _age_slider_state(27, 31),
                _age_slider_state(27, 31),
                _age_slider_state(27, 31),
                _age_slider_state(27, 31),
                _age_slider_state(26, 31),
                _age_slider_state(26, 31),
                _age_slider_state(25, 31),
                _age_slider_state(25, 31),
            ]

        def _recommend_filter_panel_state(self, websocket_url: str) -> dict:
            return {"panelOpen": True, "confirmButton": None}

        def _read_age_values(self, websocket_url: str) -> dict:
            if len(self.states) > 1:
                return self.states.pop(0)
            return self.states[0]

        def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
            return None

    result = AgeClient()._apply_recommend_age_slider("ws://mock", "25-31", confirm=False)

    assert result["verified"] is True
    assert result["actual"] == ["25", "31"]
    assert len(result["ageAttempts"]) >= 3
    assert result["ageAttempts"][-1]["hit"] is True


def test_apply_recommend_age_slider_reports_unverified_when_stuck() -> None:
    class StuckAgeClient(PreparedAgeSliderClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.drag_count = 0

        def _recommend_filter_panel_state(self, websocket_url: str) -> dict:
            return {"panelOpen": True, "confirmButton": None}

        def _read_age_values(self, websocket_url: str) -> dict:
            return _age_slider_state(27, 31)

        def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
            self.drag_count += 1

    client = StuckAgeClient()
    result = client._apply_recommend_age_slider("ws://mock", "25-31", confirm=False)

    assert result["verified"] is False
    assert result["actual"] == ["27", "31"]
    assert result["reason"].startswith("年龄左滑块目标25")
    assert client.drag_count == 8


def test_apply_recommend_age_slider_drags_right_handle_from_unlimited() -> None:
    class UnlimitedAgeClient(PreparedAgeSliderClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.states = [
                _age_slider_unlimited_state(25, None),
                _age_slider_unlimited_state(25, None),
                _age_slider_unlimited_state(25, None),
                _age_slider_unlimited_state(25, 35),
                _age_slider_unlimited_state(25, 35),
                _age_slider_unlimited_state(25, 31),
                _age_slider_unlimited_state(25, 31),
            ]

        def _recommend_filter_panel_state(self, websocket_url: str) -> dict:
            return {"panelOpen": True, "confirmButton": None}

        def _read_age_values(self, websocket_url: str) -> dict:
            if len(self.states) > 1:
                return self.states.pop(0)
            return self.states[0]

        def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
            return None

    result = UnlimitedAgeClient()._apply_recommend_age_slider("ws://mock", "25-31", confirm=False)

    assert result["verified"] is True
    assert result["actual"] == ["25", "31"]
    assert any(item["phase"] == "leave_unlimited" for item in result["ageAttempts"])


def test_drag_age_handle_treats_chinese_unlimited_as_draggable() -> None:
    class ChineseUnlimitedAgeClient(ChromeDebugClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.drag_count = 0

        def _read_age_values(self, websocket_url: str) -> dict:
            return _age_slider_unlimited_state(28, None)

        def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
            self.drag_count += 1

    client = ChineseUnlimitedAgeClient()
    result = client._drag_age_handle_until_value("ws://mock", 1, 31, max_attempts=1)

    assert result["reason"] == "age_unlimited_not_resolved"
    assert result["attempts"][0]["phase"] == "leave_unlimited"
    assert result["attempts"][0]["beforeLabel"] == "\u4e0d\u9650"
    assert client.drag_count == 1


def test_apply_recommend_age_slider_reports_when_unlimited_stays_unlimited() -> None:
    class StuckUnlimitedAgeClient(PreparedAgeSliderClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.drag_count = 0

        def _recommend_filter_panel_state(self, websocket_url: str) -> dict:
            return {"panelOpen": True, "confirmButton": None}

        def _read_age_values(self, websocket_url: str) -> dict:
            return _age_slider_unlimited_state(25, None)

        def _dispatch_mouse_drag_precise(self, websocket_url: str, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
            self.drag_count += 1

    client = StuckUnlimitedAgeClient()
    result = client._apply_recommend_age_slider("ws://mock", "25-31", confirm=False)

    assert result["verified"] is False
    assert result["actual"] == ["25", "\u4e0d\u9650"]
    assert "\u4ece\u4e0d\u9650\u5411\u5de6\u62d6\u52a8" in result["reason"]
    assert client.drag_count == 8


def test_click_recommend_card_greet_expression_targets_card_button() -> None:
    expression = build_click_recommend_card_greet_expression(
        escaped_candidate_id=json.dumps("abc", ensure_ascii=False),
        card_index=2,
    )

    assert "button.btn-greet" in expression
    assert "cardIndex = 2" in expression
    assert "card_greet_button_not_found" in expression
    assert "card_dom_click" in expression


def test_dismiss_recommend_popup_cards_expression_skips_similar_recommend_cards() -> None:
    expression = build_dismiss_recommend_popup_cards_expression()

    assert "li.card-item" in expression
    assert "div.title" in expression
    assert "div.geek-card" in expression
    assert ("\u4e3a\u4f60\u63a8\u8350" in expression) or ("\\u4e3a\\u4f60\\u63a8\\u8350" in expression)
    assert ("\u76f8\u4f3c" in expression) or ("\\u76f8\\u4f3c" in expression)
    assert "i.close.iboss-close" in expression
    assert "similar_recommend_close_click" in expression
    assert "closedCount" in expression
    assert "similar_recommend_close_button_not_found" in expression
    assert "scroll_past_similar_recommend_cards" not in expression
    assert "nextMainCard" not in expression
    assert "scrollDelta" not in expression
    assert "maxScrollDelta" not in expression
    assert "KeyboardEvent" not in expression


def test_recommend_candidate_expressions_exclude_similar_recommend_cards() -> None:
    capture_expression = build_capture_recommend_candidates_expression_v2(max_count=5)
    greet_expression = build_click_recommend_card_greet_expression(
        escaped_candidate_id=json.dumps("abc", ensure_ascii=False),
        card_index=2,
    )

    for expression in (capture_expression, greet_expression):
        assert "isSimilarRecommendItem" in expression
        assert "li.card-item" in expression
        assert "div.title" in expression
        assert "div.geek-card" in expression
        assert ("\u4e3a\u4f60\u63a8\u8350" in expression) or ("\\u4e3a\\u4f60\\u63a8\\u8350" in expression)
        assert ("\u76f8\u4f3c" in expression) or ("\\u76f8\\u4f3c" in expression)


def test_screen_recommend_detail_config_target_resumes_sets_max_checks(tmp_path: Path) -> None:
    config_path = tmp_path / "recommend_detail.json"
    config_path.write_text(
        json.dumps(
            {
                "criteria": "本科",
                "targetResumes": 7,
                "maxChecks": 99,
                "filters": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    args = argparse.Namespace(
        config=str(config_path),
        endpoint="http://127.0.0.1:9222",
        mock_dir=None,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filter=[],
        criteria=None,
        model=None,
        max_greetings=30,
        max_checks=200,
        target_resumes=None,
        post_filter_wait=5.0,
        operation_delay_seconds=None,
        max_filter_retries=None,
        report_path=str(Path.cwd() / "reports" / "recommend_detail_greeted.xlsx"),
        dry_run=False,
    )

    loaded = _load_screen_recommend_detail_config(args)

    assert loaded["max_checks"] == 7


def test_screen_recommend_detail_config_operation_delay_supports_cli_override(tmp_path: Path) -> None:
    config_path = tmp_path / "recommend_detail.json"
    config_path.write_text(
        json.dumps(
            {
                "criteria": "\u5929\u732b",
                "operationDelaySeconds": 2,
                "maxGreetings": 5,
                "filters": {},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    args = argparse.Namespace(
        config=str(config_path),
        endpoint="http://127.0.0.1:9222",
        mock_dir=None,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filter=[],
        criteria=None,
        model=None,
        max_greetings=None,
        max_checks=200,
        target_resumes=None,
        post_filter_wait=5.0,
        operation_delay_seconds=1.25,
        max_filter_retries=None,
        report_path=str(Path.cwd() / "reports" / "recommend_detail_greeted.xlsx"),
        dry_run=False,
    )

    loaded = _load_screen_recommend_detail_config(args)

    assert loaded["operation_delay_seconds"] == 1.25
    assert loaded["max_greetings"] == 5


def test_screen_recommend_detail_mock_greets_matches_and_reports_all(tmp_path: Path) -> None:
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )
    report_path = tmp_path / "recommend_detail.csv"

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="电商运营经理（美妆）",
        city="",
        filters={},
        criteria="本科",
        model=None,
        max_greetings=30,
        max_checks=10,
        post_filter_wait_seconds=0,
        report_path=report_path,
        dry_run=False,
    )

    assert result["checkedCount"] == 2
    assert result["matchedCount"] == 1
    assert result["greetedCount"] == 1
    assert result["report"]["rowCount"] == 2
    assert report_path.exists()
    report_text = report_path.read_text(encoding="utf-8-sig")
    assert "confidence_score" in report_text
    assert "confidence_level" in report_text
    assert "experience_evidence" in report_text
    assert "rejected_evidence" in report_text
    assert "confidenceLevel" in result["processed"][0]


def test_screen_recommend_detail_reports_low_confidence_without_greeting(tmp_path: Path) -> None:
    class LowConfidenceRecommendClient(ChromeDebugClient):
        def capture_candidate_resume(self, url_contains=None) -> dict:
            return {
                "detailOpen": True,
                "rawTextPreview": "候选人熟悉天猫店铺运营、活动策划和推广投放，但简历没有明确起止时间。",
            }

        def click_recommend_card_greet(self, candidate_id=None, card_index=None, url_contains="/web/chat/recommend") -> dict:
            raise AssertionError("low-confidence candidate must not be greeted")

        def click_recommend_detail_greet(self, url_contains="/web/chat/recommend") -> dict:
            raise AssertionError("low-confidence candidate must not be greeted")

    client = LowConfidenceRecommendClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )
    report_path = tmp_path / "recommend_detail.csv"

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={},
        criteria="有3年天猫电商运营经验",
        model=None,
        max_greetings=30,
        max_checks=1,
        post_filter_wait_seconds=0,
        report_path=report_path,
        dry_run=False,
    )

    assert result["checkedCount"] == 1
    assert result["matchedCount"] == 0
    assert result["greetedCount"] == 0
    assert result["processed"][0]["analysis"]["confidenceLevel"] in {"low", "medium"}
    assert result["processed"][0]["analysis"]["confidenceScore"] < 80
    assert "confidence_level" in report_path.read_text(encoding="utf-8-sig")


def test_screen_recommend_detail_closes_previous_detail_before_each_open(tmp_path: Path) -> None:
    class TrackingClient(ChromeDebugClient):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.events: list[str] = []

        def close_recommend_detail(self, url_contains="/web/chat/recommend") -> dict:
            self.events.append("close")
            return {"closed": True, "verifiedClosed": True}

        def open_recommend_candidate(self, candidate_id=None, card_index=None, url_contains="/web/chat/recommend") -> dict:
            self.events.append("open")
            return super().open_recommend_candidate(candidate_id, card_index, url_contains)

    client = TrackingClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={},
        criteria="本科",
        model=None,
        max_greetings=30,
        max_checks=2,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=False,
    )

    assert result["checkedCount"] == 2
    open_indexes = [index for index, event in enumerate(client.events) if event == "open"]
    assert len(open_indexes) == 2
    assert all(index > 0 and client.events[index - 1] == "close" for index in open_indexes)
    assert all(item["preCloseDetail"]["closed"] for item in result["processed"])


def test_screen_recommend_detail_applies_operation_delay_between_page_actions(tmp_path: Path, monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("boss_agent.cli.time.sleep", lambda seconds: sleeps.append(seconds))
    client = ChromeDebugClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={},
        criteria="本科",
        model=None,
        max_greetings=30,
        max_checks=1,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=False,
        operation_delay_seconds=2,
    )

    assert result["checkedCount"] == 1
    assert result["operationDelaySeconds"] == 2
    assert 2 in sleeps
    assert sleeps.count(2) >= 5


def test_screen_recommend_detail_does_not_analyze_stale_detail(tmp_path: Path) -> None:
    class StaleDetailClient(ChromeDebugClient):
        def close_recommend_detail(self, url_contains="/web/chat/recommend") -> dict:
            return {
                "closed": True,
                "verifiedClosed": False,
                "before": {"textPreview": "old resume detail"},
            }

        def capture_candidate_resume(self, url_contains=None) -> dict:
            return {
                "detailOpen": True,
                "rawTextPreview": "old resume detail still visible",
            }

    client = StaleDetailClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={},
        criteria="本科",
        model=None,
        max_greetings=30,
        max_checks=1,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=False,
    )

    assert result["checkedCount"] == 1
    assert result["processed"][0]["reason"] == "resume_detail_stale"
    assert result["processed"][0]["analysis"] == {}


def test_screen_recommend_detail_does_not_analyze_when_detail_resume_not_open(tmp_path: Path) -> None:
    class DetailClosedClient(ChromeDebugClient):
        def capture_candidate_resume(self, url_contains=None) -> dict:
            return {
                "detailOpen": False,
                "rawTextPreview": "card text should not be analyzed even if it mentions 本科 天猫 美妆 3年",
            }

    client = DetailClosedClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={},
        criteria="本科 天猫 美妆 3年",
        model=None,
        max_greetings=30,
        max_checks=1,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=False,
    )

    assert result["checkedCount"] == 1
    assert result["matchedCount"] == 0
    assert result["greetedCount"] == 0
    assert result["processed"][0]["reason"] == "resume_detail_not_open"
    assert result["processed"][0]["analysis"] == {}


def test_screen_recommend_detail_stops_when_filter_verification_fails(tmp_path: Path) -> None:
    class FilterFailedClient(ChromeDebugClient):
        def apply_recommend_filters(
            self,
            job_title="",
            city="",
            filters=None,
            url_contains="/web/chat/recommend",
            operation_delay_seconds=0,
            max_filter_retries=2,
        ) -> dict:
            return {
                "filters": filters or {},
                "appliedFilters": list((filters or {}).keys()),
                "missingFilters": ["\u5e74\u9f84"],
                "unverifiedFilters": ["\u5e74\u9f84"],
                "filterVerificationPassed": False,
            }

        def capture_recommend_candidates(self, max_count=20, url_contains="/web/chat/recommend") -> dict:
            raise AssertionError("candidate capture should not run after filter verification failure")

    client = FilterFailedClient(
        endpoint="http://127.0.0.1:9222",
        mock_dir=FIXTURES,
    )

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="",
        city="",
        filters={"\u5b66\u5386": "\u672c\u79d1", "\u5e74\u9f84": "24-31"},
        criteria="\u62db\u8058",
        model=None,
        max_greetings=30,
        max_checks=3,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=False,
    )

    assert result["reason"] == "filter_verification_failed"
    assert result["checkedCount"] == 0
    assert result["search"]["unverifiedFilters"] == ["\u5e74\u9f84"]


def test_screen_recommend_detail_reapplies_all_filters_after_job_retry(tmp_path: Path) -> None:
    class JobRetryClient(ChromeDebugClient):
        def __init__(self) -> None:
            super().__init__(endpoint="http://127.0.0.1:9222", mock_dir=FIXTURES)
            self.switch_attempts = 0
            self.applied_filter_sets: list[dict[str, str]] = []

        def switch_recommend_job_filter(
            self,
            job_text: str,
            url_contains: str | None = "/web/chat/recommend",
        ) -> dict:
            self.switch_attempts += 1
            return {
                "switched": self.switch_attempts >= 2,
                "jobText": job_text,
                "selected": "其他职位" if self.switch_attempts == 1 else job_text,
            }

        def apply_recommend_filters(
            self,
            job_title="",
            city="",
            filters=None,
            url_contains="/web/chat/recommend",
            operation_delay_seconds=0,
            max_filter_retries=2,
        ) -> dict:
            self.applied_filter_sets.append(dict(filters or {}))
            return {
                "filters": filters or {},
                "appliedFilters": list((filters or {}).keys()),
                "missingFilters": [],
                "unverifiedFilters": [],
                "filterVerificationPassed": True,
            }

    client = JobRetryClient()
    filters = {"年龄": "28-35", "薪资": "10-20k", "经验要求": "3-5年", "学历": "本科"}

    result = _screen_recommend_detail(
        client=client,
        url_contains="/web/chat/recommend",
        job_title="天猫运营",
        city="",
        filters=filters,
        criteria="关键词：天猫",
        model=None,
        max_greetings=1,
        max_checks=0,
        post_filter_wait_seconds=0,
        report_path=tmp_path / "recommend_detail.csv",
        dry_run=True,
        max_filter_retries=2,
    )

    assert result.get("reason") != "job_filter_verification_failed"
    assert client.switch_attempts == 2
    assert client.applied_filter_sets == [filters, filters]
    assert result["switchJob"]["attemptCount"] == 2
    assert result["search"]["jobFilterAttemptCount"] == 2


def test_apply_recommend_filters_retries_only_failed_filter() -> None:
    class PartialRetryClient(ChromeDebugClient):
        def __init__(self):
            super().__init__(endpoint="http://127.0.0.1:9222")
            self.age_attempts = 0
            self.expressions: list[str] = []

        def list_pages(self) -> list[dict]:
            return [{"webSocketDebuggerUrl": "ws://mock", "url": "https://www.zhipin.com/web/chat/recommend"}]

        def _evaluate_json(self, websocket_url: str, expression: str, timeout: float = 5.0) -> dict:
            self.expressions.append(expression)
            has_salary = "10-20k" in expression
            verification = {}
            filter_tasks = []
            if has_salary:
                verification["\u85aa\u8d44"] = {
                    "applied": True,
                    "verified": True,
                    "expected": "10-20k",
                    "actual": ["10-20k"],
                }
                filter_tasks.append({"rawKey": "\u85aa\u8d44", "status": "verified", "verified": True})
            return {
                "searched": False,
                "skippedSearch": False,
                "applied": {"jobTitle": {"applied": False}, "city": {"applied": False}},
                "specialFilters": {},
                "filterTasks": filter_tasks,
                "clickedFilters": ["\u85aa\u8d44"] if has_salary else [],
                "appliedFilters": ["\u85aa\u8d44"] if has_salary else [],
                "missingFilters": [],
                "verification": verification,
                "unverifiedFilters": [],
                "needsConfirm": False,
                "confirmed": False,
            }

        def _apply_recommend_age_slider(self, websocket_url: str, raw_value: str, confirm: bool = True, operation_delay_seconds: float = 0) -> dict:
            self.age_attempts += 1
            verified = self.age_attempts == 2
            return {
                "applied": True,
                "method": "cdp_slider",
                "actual": ["28", "35" if verified else "\u4e0d\u9650"],
                "verified": verified,
            }

        def _verify_recommend_result_filters(self, websocket_url: str, filters: dict[str, str]) -> dict:
            return {"failedFilters": []}

    client = PartialRetryClient()

    result = client.apply_recommend_filters(
        job_title="",
        city="",
        filters={"\u85aa\u8d44": "10-20k", "\u5e74\u9f84": "28-35"},
        url_contains="/web/chat/recommend",
        max_filter_retries=2,
    )

    assert result["filterVerificationPassed"] is True
    assert result["appliedFilters"] == ["\u85aa\u8d44", "\u5e74\u9f84"]
    assert result["retryHistory"] == [{"attempt": 2, "filters": {"\u5e74\u9f84": "28-35"}}]
    assert client.age_attempts == 2
    assert "10-20k" in client.expressions[0]
    assert "10-20k" not in client.expressions[1]


def test_apply_recommend_filters_retries_only_missing_multiselect_values() -> None:
    payload = {
        "verification": {
            "学历": {
                "verified": False,
                "verifiedValues": ["本科"],
                "missingValues": ["大专"],
            }
        },
        "unverifiedFilters": ["学历"],
        "missingFilters": ["学历"],
    }

    result = ChromeDebugClient._recommend_failed_retry_filters(
        {"学历": "本科,大专", "薪资": "10-20k"},
        payload,
    )

    assert result == {"学历": "大专"}


def test_apply_recommend_filters_keeps_failed_filter_after_max_retries() -> None:
    base = {
        "filters": {"\u85aa\u8d44": "10-20k", "\u5e74\u9f84": "28-35"},
        "appliedFilters": ["\u85aa\u8d44"],
        "clickedFilters": ["\u85aa\u8d44", "\u5e74\u9f84"],
        "missingFilters": ["\u5e74\u9f84"],
        "verification": {
            "\u85aa\u8d44": {"verified": True},
            "\u5e74\u9f84": {"verified": False},
        },
        "filterTasks": [
            {"rawKey": "\u85aa\u8d44", "status": "verified"},
            {"rawKey": "\u5e74\u9f84", "status": "unverified"},
        ],
        "specialFilters": {"\u85aa\u8d44": {"verified": True}, "\u5e74\u9f84": {"verified": False}},
    }
    retry = {
        "filters": {"\u5e74\u9f84": "28-35"},
        "appliedFilters": [],
        "clickedFilters": ["\u5e74\u9f84"],
        "missingFilters": ["\u5e74\u9f84"],
        "unverifiedFilters": ["\u5e74\u9f84"],
        "verification": {"\u5e74\u9f84": {"verified": False}},
        "filterTasks": [{"rawKey": "\u5e74\u9f84", "status": "unverified"}],
        "specialFilters": {"\u5e74\u9f84": {"verified": False}},
        "retryHistory": [],
        "retryCount": 1,
    }

    result = ChromeDebugClient._merge_recommend_filter_retry_payloads(
        base=base,
        retry=retry,
        raw_filters={"\u85aa\u8d44": "10-20k", "\u5e74\u9f84": "28-35"},
        retried_filters={"\u5e74\u9f84": "28-35"},
        attempt=2,
    )

    assert result["filterVerificationPassed"] is False
    assert result["unverifiedFilters"] == ["\u5e74\u9f84"]
    assert result["missingFilters"] == ["\u5e74\u9f84"]
    assert result["retryHistory"] == [{"attempt": 2, "filters": {"\u5e74\u9f84": "28-35"}}]


def test_merge_ocr_segment_texts_deduplicates_repeated_lines() -> None:
    merged = ChromeDebugClient._merge_ocr_segment_texts(
        [
            "\u5de5\u4f5c\u7ecf\u5386\nA\u516c\u53f8 \u5929\u732b\u8fd0\u8425\n\u8d1f\u8d23\u5e97\u94fa\u589e\u957f",
            "\u5de5\u4f5c\u7ecf\u5386\n\u8d1f\u8d23\u5e97\u94fa\u589e\u957f\nB\u516c\u53f8 \u7535\u5546\u8fd0\u8425",
        ]
    )

    assert merged.count("\u5de5\u4f5c\u7ecf\u5386") == 1
    assert merged.count("\u8d1f\u8d23\u5e97\u94fa\u589e\u957f") == 1
    assert "A\u516c\u53f8 \u5929\u732b\u8fd0\u8425" in merged
    assert "B\u516c\u53f8 \u7535\u5546\u8fd0\u8425" in merged


def test_capture_recommend_canvas_ocr_scrolled_keeps_successful_segments(monkeypatch) -> None:
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")

    def fake_find_tesseract() -> str:
        return "tesseract"

    def fake_evaluate_json(websocket_url, expression, timeout=10):
        return {
            "found": True,
            "scrollContainer": {"positions": [0, 500, 1000]},
            "segments": [
                {"dataUrl": "data:image/png;base64,aaa", "scrollTop": 0, "width": 10, "height": 10},
                {"dataUrl": "", "scrollTop": 500, "width": 10, "height": 10},
                {"dataUrl": "data:image/png;base64,bbb", "scrollTop": 1000, "width": 10, "height": 10},
            ],
        }

    def fake_segment(canvas, tesseract):
        if canvas.get("scrollTop") == 500:
            return {"status": "ocr_empty", "scrollTop": 500}
        return {
            "status": "ok",
            "scrollTop": canvas.get("scrollTop"),
            "text": f"\u5de5\u4f5c\u7ecf\u5386\n{canvas.get('scrollTop')}\u6bb5\u5929\u732b\u8fd0\u8425",
        }

    monkeypatch.setattr(client, "_find_tesseract", fake_find_tesseract)
    monkeypatch.setattr(client, "_evaluate_json", fake_evaluate_json)
    monkeypatch.setattr(client, "_ocr_canvas_data_url_segment", fake_segment)

    result = client._capture_recommend_canvas_ocr("ws://mock")

    assert result["status"] == "partial"
    assert result["resumeSource"] == "detail+canvas_ocr_scrolled"
    assert result["segmentCount"] == 3
    assert result["successfulSegmentCount"] == 2
    assert "0\u6bb5\u5929\u732b\u8fd0\u8425" in result["text"]
    assert "1000\u6bb5\u5929\u732b\u8fd0\u8425" in result["text"]


def test_normalize_boss_job_state_and_display_name() -> None:
    """验证 BOSS 岗位中文状态映射、展示名拼接及推荐页匹配逻辑。"""
    # 导入本次新增的 BOSS 岗位状态归一化与匹配函数
    from boss_agent.chrome_debug import (
        format_boss_job_display_name,
        match_recommend_job_to_management,
        normalize_boss_job_state,
    )

    # 校验常见中文状态与样式类名的英文枚举映射
    assert normalize_boss_job_state("开放中", "status-box status-opening") == "open"
    assert normalize_boss_job_state("待开放", "status-box status-wait-open") == "pending"
    assert normalize_boss_job_state("审核中", "") == "reviewing"
    assert normalize_boss_job_state("审核未通过", "") == "rejected"
    assert normalize_boss_job_state("已关闭", "") == "closed"
    assert normalize_boss_job_state("已失效", "status-box status-invalid") == "expired"
    # 校验多薪后缀清洗后的展示名拼接结果
    assert format_boss_job_display_name("客服专员", "深圳", "5-10K·13薪") == "客服专员 _ 深圳 5-10K"
    assert format_boss_job_display_name("商务经理", "深圳", "20-25K") == "商务经理 _ 深圳 20-25K"
    # 校验推荐牛人下拉文本与职位管理列表的精确匹配
    management_jobs = [
        {"title": "客服专员", "city": "深圳", "displayName": "客服专员 _ 深圳 5-10K", "state": "open"},
        {"title": "初级AI客服专员", "city": "深圳", "displayName": "初级AI客服专员 _ 深圳 6-10K", "state": "pending"},
    ]
    matched_open = match_recommend_job_to_management("客服专员 _ 深圳 5-10K", management_jobs)
    assert matched_open is not None and matched_open["state"] == "open"
    matched_pending = match_recommend_job_to_management("初级AI客服专员 _ 深圳 6-10K", management_jobs)
    assert matched_pending is not None and matched_pending["state"] == "pending"


def test_workbench_sync_filters_open_jobs_and_tracks_all_states(tmp_path) -> None:
    """验证工作台同步仅放行开放中岗位到业务列表，同时全量更新 state['jobs'] 的状态与标删。"""
    # 引入 sys 与 Path 动态加载工作台模块
    import sys
    from pathlib import Path

    # 计算仓库根目录与工作台目录路径
    repo_root = Path(__file__).resolve().parents[1]
    workbench_dir = repo_root / "recruitment-workbench"
    # 将工作台目录加入模块搜索路径
    if str(workbench_dir) not in sys.path:
        sys.path.insert(0, str(workbench_dir))
    # 导入工作台核心类
    from integration import Workbench

    # 构造带本地初始旧账号岗位的工作台实例
    wb = Workbench(tmp_path / "runtime", repo_root, "http://127.0.0.1:9445")
    wb.save_job({"name": "商务bd _ 杭州 12-17K", "request": "旧账号要求", "enabled": True, "interval": 30})
    wb.save_job({"name": "客服专员 _ 深圳 5-10K", "request": "保留本地要求", "enabled": False, "interval": 0})

    # 定义第一轮模拟 BOSS 客户端（含开放中、待开放、已失效，推荐页混入一个待开放岗位检验过滤）
    class StubClientRound1:
        def capture_job_management_list(self):
            return {
                "loaded": True,
                "activeTab": "全部",
                "jobs": [
                    {"title": "客服专员", "city": "深圳", "displayName": "客服专员 _ 深圳 5-10K", "state": "open"},
                    {"title": "电商人事AI助理", "city": "深圳", "displayName": "电商人事AI助理 _ 深圳 5-7K", "state": "open"},
                    {"title": "初级AI客服专员", "city": "深圳", "displayName": "初级AI客服专员 _ 深圳 6-10K", "state": "pending"},
                    {"title": "商务经理", "city": "深圳", "displayName": "商务经理 _ 深圳 20-25K", "state": "expired"},
                ],
                "total": 4,
            }

        def capture_recommend_job_filter_options(self, *, open_if_missing=False):
            return {
                "selected": "客服专员 _ 深圳 5-10K",
                "opened": True,
                "options": ["客服专员 _ 深圳 5-10K", "电商人事AI助理 _ 深圳 5-7K", "初级AI客服专员 _ 深圳 6-10K"],
                "jobRecords": [
                    {"text": "客服专员 _ 深圳 5-10K", "jobId": "job-open-1"},
                    {"text": "电商人事AI助理 _ 深圳 5-7K", "jobId": "job-open-2"},
                    {"text": "初级AI客服专员 _ 深圳 6-10K", "jobId": "job-pending-3"},
                ],
            }

    # 替换工作台客户端并执行第一轮同步
    wb.client = lambda: StubClientRound1()
    res1 = wb.operation("run-sync-1", "sync", {})

    # 校验业务可用列表与快照表只保留开放中岗位
    assert res1["job_names"] == ["客服专员 _ 深圳 5-10K", "电商人事AI助理 _ 深圳 5-7K"]
    assert wb.state["published_jobs"] == ["客服专员 _ 深圳 5-10K", "电商人事AI助理 _ 深圳 5-7K"]
    assert sorted(row["job_name"] for row in wb.snapshots.jobs()) == ["客服专员 _ 深圳 5-10K", "电商人事AI助理 _ 深圳 5-7K"]

    # 校验 state['jobs'] 保留旧岗位并标为 delete，同时全量记录新岗位及对应 state
    by_name = {job["name"]: job for job in wb.state["jobs"]}
    assert by_name["商务bd _ 杭州 12-17K"]["state"] == "delete"
    assert by_name["商务bd _ 杭州 12-17K"]["request"] == "旧账号要求"
    assert by_name["客服专员 _ 深圳 5-10K"]["state"] == "open"
    assert by_name["客服专员 _ 深圳 5-10K"]["request"] == "保留本地要求"
    assert by_name["电商人事AI助理 _ 深圳 5-7K"]["state"] == "open"
    assert by_name["初级AI客服专员 _ 深圳 6-10K"]["state"] == "pending"
    assert by_name["商务经理 _ 深圳 20-25K"]["state"] == "expired"

    # 定义第二轮模拟客户端：模拟所有开放岗位均已关闭（0 个开放岗位）
    class StubClientRound2:
        def capture_job_management_list(self):
            return {
                "loaded": True,
                "activeTab": "全部",
                "jobs": [
                    {"title": "客服专员", "city": "深圳", "displayName": "客服专员 _ 深圳 5-10K", "state": "closed"},
                    {"title": "电商人事AI助理", "city": "深圳", "displayName": "电商人事AI助理 _ 深圳 5-7K", "state": "rejected"},
                ],
                "total": 2,
            }

    # 执行第二轮同步并校验状态翻转与开放列表清空
    wb.client = lambda: StubClientRound2()
    res2 = wb.operation("run-sync-2", "sync", {})
    assert res2["job_names"] == []
    assert wb.state["published_jobs"] == []
    assert wb.snapshots.jobs() == []
    by_name_2 = {job["name"]: job for job in wb.state["jobs"]}
    assert by_name_2["客服专员 _ 深圳 5-10K"]["state"] == "closed"
    assert by_name_2["电商人事AI助理 _ 深圳 5-7K"]["state"] == "rejected"
    assert by_name_2["初级AI客服专员 _ 深圳 6-10K"]["state"] == "delete"


def test_capture_job_management_detail_extracts_jd_and_closes_tab() -> None:
    """验证从 BOSS 职位管理页定位目标岗位、点击编辑读取 JD 并关闭临时标签页。"""
    # 导入待测的 Chrome 调试客户端类
    from boss_agent.chrome_debug import ChromeDebugClient

    # 记录测试期间打开、点击与关闭的交互痕迹
    events: list[tuple] = []
    client = ChromeDebugClient("http://127.0.0.1:9445")
    client.list_pages = lambda: []
    client._open_zhipin_tab = lambda path: (events.append(("open", path)), "tab-jd-1")[1]
    client._close_debug_tab = lambda tab_id: events.append(("close", tab_id))
    client._find_zhipin_tab = lambda fragment, tab_id=None: {
        "id": tab_id or "tab-jd-1",
        "url": "https://www.zhipin.com/web/chat/job/list" if "list" in fragment else "https://www.zhipin.com/web/chat/job/edit",
        "webSocketDebuggerUrl": "ws://127.0.0.1:9445/devtools/page/tab-jd-1",
    }
    client._job_management_list_state = lambda ws: {
        "hasFilter": True,
        "loading": False,
        "empty": False,
        "activeTab": "开放中",
        "allTab": {"x": 100, "y": 50},
        "items": [
            {
                "title": "客服专员",
                "city": "深圳",
                "salary": "5-10K·13薪",
                "labels": ["深圳", "1年以内", "大专", "5-10K·13薪", "全职"],
                "statusText": "开放中",
                "statusClass": "status-box status-opening",
            }
        ],
    }
    client._locate_job_management_edit_button = lambda ws, idx: (
        events.append(("locate", idx)),
        {"found": True, "x": 1020, "y": 240},
    )[1]
    client._dispatch_mouse_click = lambda ws, x, y: events.append(("click", x, y))
    client._job_management_edit_state = lambda ws: {
        "isEditPage": True,
        "loading": False,
        "jobName": "客服专员",
        "description": "任职要求：\n1、大专及以上学历\n加分项：\n1、有美妆客服经验",
    }

    # 执行目标岗位 JD 抓取
    detail = client.capture_job_management_detail("客服专员 _ 深圳 5-10K", timeout=3.0)

    # 校验抓取结果与临时标签页完整关闭
    assert detail["loaded"] is True
    assert detail["jobName"] == "客服专员 _ 深圳 5-10K"
    assert detail["title"] == "客服专员"
    assert "大专及以上学历" in detail["description"]
    assert "基本要求：深圳 / 1年以内 / 大专 / 5-10K·13薪 / 全职" in detail["jdText"]
    assert ("open", "/web/chat/job/list") in events
    assert ("locate", 0) in events
    assert ("click", 1020, 240) in events
    assert ("close", "tab-jd-1") in events


def test_workbench_job_requirements_sync_cache_and_save(tmp_path) -> None:
    """验证岗位核心要求与加分项的 BOSS 抓取拆解、缓存命中、手动保存与强制刷新。"""
    # 动态引入工作台核心模块
    import sys
    from pathlib import Path

    repo_root = Path(__file__).resolve().parents[1]
    workbench_dir = repo_root / "recruitment-workbench"
    if str(workbench_dir) not in sys.path:
        sys.path.insert(0, str(workbench_dir))
    from integration import Workbench

    # 初始化临时工作台并同步一个可核验岗位记录
    wb = Workbench(tmp_path / "runtime", repo_root, "http://127.0.0.1:9445")
    records = wb.snapshots.sync_jobs([{"text": "客服专员 _ 深圳 5-10K", "jobId": "boss-cs-1"}], require_verified=True)
    job_id = records[0]["job_id"]

    # 记录 BOSS 抓取与大模型拆解的调用次数
    calls = {"capture": 0, "parse": 0}

    class StubClient:
        def capture_job_management_detail(self, job_name):
            calls["capture"] += 1
            return {
                "loaded": True,
                "jobName": job_name,
                "title": "客服专员",
                "labels": ["深圳", "1年以内", "大专"],
                "description": "大专及以上\n有美妆客服经验优先",
                "jdText": "职位名称：客服专员\n职位描述：\n大专及以上\n有美妆客服经验优先",
                "state": "open",
            }

    wb.client = lambda: StubClient()
    wb.parse_boss_jd = lambda jd_text: (
        calls.__setitem__("parse", calls["parse"] + 1),
        {
            "core_requirements": [{"text": "大专及以上学历", "weight": 8, "must_pass": True}],
            "bonus_items": [{"text": "有美妆客服经验", "weight": 6}],
        },
    )[1]

    # 首次同步应抓取 BOSS JD 并调用 AI 拆解且落盘缓存
    first = wb.sync_job_requirements({"job": "客服专员 _ 深圳 5-10K"})
    assert first["cached"] is False
    assert first["criteria"] == "大专及以上学历"
    assert first["preferences"] == "有美妆客服经验"
    assert calls == {"capture": 1, "parse": 1}
    assert "客服专员 _ 深圳 5-10K" in wb.overview()["job_requirements"]

    # 二次通过 job_id 同步应直接命中缓存，不再重复抓页和调模型
    second = wb.sync_job_requirements({"job_id": job_id})
    assert second["cached"] is True
    assert second["criteria"] == "大专及以上学历"
    assert calls == {"capture": 1, "parse": 1}

    # 在任一页面手动保存更新后，共享缓存应同步生效且保留原 JD 文本
    saved = wb.save_job_requirements({
        "job_id": job_id,
        "criteria": "大专及以上学历\n1年以上电商客服经验",
        "preferences": "有美妆客服经验\n熟悉千牛工具",
        "source": "manual",
    })
    assert saved["criteria"] == "大专及以上学历\n1年以上电商客服经验"
    assert saved["preferences"] == "有美妆客服经验\n熟悉千牛工具"
    assert "职位名称：客服专员" in saved["raw_jd"]

    # 显式强制刷新时应重新触发 BOSS 抓取与 AI 拆解
    forced = wb.sync_job_requirements({"job": "客服专员 _ 深圳 5-10K", "force": True})
    assert forced["cached"] is False
    assert calls == {"capture": 2, "parse": 2}


def test_click_recommend_card_greet_locate_only_checks_viewport_occlusion_and_no_dom_click() -> None:
    # 导入本地执行所需模块以离线运行定位表达式
    import shutil
    import subprocess
    if not shutil.which("node"):
        return
    # 生成 locate_only=True 的推荐卡片定位脚本
    expression = build_click_recommend_card_greet_expression(
        escaped_candidate_id=json.dumps("geek-1", ensure_ascii=False),
        card_index=1,
        locate_only=True,
    )
    # 断言定位表达式不会直接调用 DOM .click() 且包含遮挡检测
    assert ".click()" not in expression
    assert "elementFromPoint" in expression
    assert "card_cdp_locate" in expression
    # 在 Node 模拟 iframe 偏移、正常定位、被遮挡和视口外三种场景
    program = f"""
(async () => {{
  let domClicks = 0;
  let hitMode = 'self';
  let rectMode = 'in';
  const style = {{ getComputedStyle: () => ({{ display: 'block', visibility: 'visible' }}) }};
  const win = {{ innerWidth: 1200, innerHeight: 800, getComputedStyle: style.getComputedStyle }};
  const button = {{
    innerText: '打招呼',
    disabled: false,
    getAttribute: () => null,
    contains: (node) => node === button,
    click() {{ domClicks += 1; }},
    getBoundingClientRect: () => rectMode === 'in'
      ? {{ left: 200, top: 150, right: 280, bottom: 182, width: 80, height: 32 }}
      : {{ left: 200, top: 920, right: 280, bottom: 952, width: 80, height: 32 }},
  }};
  const overlay = {{ contains: () => false }};
  const card = {{
    innerText: '候选人完整简历预览信息超过二十个字符用于通过主卡片校验',
    getAttribute: (key) => key === 'data-geekid' ? 'geek-1' : null,
    matches: () => true,
    querySelector: () => null,
    querySelectorAll: () => [button],
    scrollIntoView() {{}},
    getBoundingClientRect: () => ({{ left: 20, top: 100, right: 500, bottom: 260, width: 480, height: 160 }}),
  }};
  const doc = {{
    defaultView: win,
    documentElement: {{ clientWidth: 1200, clientHeight: 800 }},
    querySelectorAll: () => [card],
    elementFromPoint: () => hitMode === 'self' ? button : overlay,
  }};
  card.ownerDocument = doc;
  button.ownerDocument = doc;
  const frame = {{
    contentDocument: doc,
    getBoundingClientRect: () => ({{ left: 100, top: 60 }}),
  }};
  globalThis.document = {{ querySelector: () => frame }};
  globalThis.window = win;

  const ok = JSON.parse(await {expression});
  hitMode = 'occluded';
  const occluded = JSON.parse(await {expression});
  hitMode = 'self';
  rectMode = 'out';
  const out = JSON.parse(await {expression});
  console.log(JSON.stringify({{ ok, occluded, out, domClicks }}));
}})();
"""
    # 运行离线 Node 验证脚本并断言定位结果
    completed = subprocess.run(["node"], input=program, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(completed.stdout)
    assert data["domClicks"] == 0
    assert data["ok"]["located"] is True
    assert data["ok"]["clicked"] is False
    assert data["ok"]["button"]["x"] == 340
    assert data["ok"]["button"]["y"] == 226
    assert data["occluded"]["located"] is False
    assert data["occluded"]["reason"] == "card_greet_button_occluded"
    assert data["out"]["located"] is False
    assert data["out"]["reason"] == "card_greet_button_out_of_viewport"


def test_close_recommend_detail_prefers_human_mouse_click_over_escape(monkeypatch) -> None:
    # 验证关闭简历详情优先通过 CDP 拟人鼠标点击关闭按钮，不直接按 Escape 或调 DOM .click()
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "ws://mock"}])
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    responses = iter([
        {"detailOpen": True},
        {"closed": False, "method": "locate", "button": {"x": 980.0, "y": 90.0, "width": 32.0, "height": 32.0}},
        {"detailOpen": False},
    ])
    monkeypatch.setattr(client, "_evaluate_json", lambda ws, expr, timeout=10: next(responses))
    clicked = []
    monkeypatch.setattr(
        client,
        "_dispatch_human_mouse_click",
        lambda ws, x, y, width=0.0, height=0.0: clicked.append((x, y, width, height)) or {"x": x, "y": y},
    )
    escape_called = []
    monkeypatch.setattr(client, "_dispatch_escape_key", lambda ws: escape_called.append(ws))

    result = client.close_recommend_detail("/web/chat/recommend")

    assert result["closed"] is True
    assert result["verifiedClosed"] is True
    assert result["method"] == "human_mouse_click"
    assert clicked == [(980.0, 90.0, 32.0, 32.0)]
    assert escape_called == []


def test_capture_recommend_canvas_ocr_uses_wheel_and_clip_screenshot_without_to_data_url(monkeypatch) -> None:
    # 验证 Canvas 简历分段读取全程使用只读视口检测 + CDP 截图 + 真实鼠标滚轮，不调用 toDataURL
    from boss_agent.chrome_debug import build_inspect_recommend_canvas_viewport_expression

    inspect_js = build_inspect_recommend_canvas_viewport_expression()
    assert "toDataURL" not in inspect_js
    assert ".scrollTop =" not in inspect_js

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)

    views = iter([
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 0,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 400,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
    ])
    monkeypatch.setattr(client, "_evaluate_json", lambda ws, expr, timeout=10: next(views))
    clips = []
    monkeypatch.setattr(
        client,
        "_capture_clip_screenshot",
        lambda ws, clip, scale=2.0: clips.append((clip, scale)) or f"data:image/png;base64,seg{len(clips)}",
    )
    wheels = []
    monkeypatch.setattr(
        client,
        "_dispatch_human_mouse_wheel",
        lambda ws, x, y, delta_y, width=0.0, height=0.0: wheels.append((x, y, delta_y)),
    )
    monkeypatch.setattr(
        client,
        "_ocr_canvas_data_url_segment",
        lambda seg, tesseract: {"status": "ok", "scrollTop": seg["scrollTop"], "text": f"工作经历\n第{seg['scrollTop']}段"},
    )

    monkeypatch.setattr("boss_agent.chrome_debug.random.random", lambda: 0.1)
    result = client._capture_recommend_canvas_ocr("ws://mock")

    assert result["status"] == "ok"
    assert result["segmentCount"] == 2
    assert len(clips) == 2
    # 命中 30% 概率时包含一次向下翻页滚动，以及触底后一次向上回滚至简历中部（35%-55%）
    assert len(wheels) == 2
    assert wheels[0][0] == 650.0 and wheels[0][1] == 350.0 and wheels[0][2] >= 160.0
    assert wheels[1][0] == 650.0 and wheels[1][1] == 350.0
    assert -260.0 <= wheels[1][2] <= -180.0
    assert result["scrollContainer"]["positions"] == [0, 400]

    # 未命中回滚概率时仅向下滚动一次，不执行触底回滚
    views_no_back = iter([
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 0,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
        {
            "found": True,
            "width": 800,
            "height": 1200,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": 400,
                "scrollHeight": 900,
                "clientHeight": 500,
                "wheelTarget": {"x": 650.0, "y": 350.0, "width": 700.0, "height": 500.0},
            },
        },
    ])
    wheels.clear()
    monkeypatch.setattr(client, "_evaluate_json", lambda ws, expr, timeout=10: next(views_no_back))
    monkeypatch.setattr("boss_agent.chrome_debug.random.random", lambda: 0.9)
    res_no_back = client._capture_recommend_canvas_ocr("ws://mock")
    assert res_no_back["status"] == "ok"
    assert len(wheels) == 1
    assert wheels[0][2] >= 160.0


def test_dispatch_human_mouse_wheel_emits_moves_and_split_wheel_ticks(monkeypatch) -> None:
    # 验证拟人滚轮方法先移动光标进入面板，再细粒度分格慢速派发 mouseWheel 且累计 deltaY 准确
    from unittest.mock import Mock

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    events = []
    fake_ws = Mock()
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", lambda *args, **kwargs: fake_ws)
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    monkeypatch.setattr(
        client,
        "_send_cdp_command",
        lambda ws, method, params: events.append((method, params)) or {"result": {}},
    )

    client._dispatch_human_mouse_wheel("ws://mock", 600.0, 400.0, 360.0, width=400.0, height=300.0)

    wheel_events = [params for method, params in events if method == "Input.dispatchMouseEvent" and params["type"] == "mouseWheel"]
    move_events = [params for method, params in events if method == "Input.dispatchMouseEvent" and params["type"] == "mouseMoved"]
    assert len(move_events) >= 6
    assert 5 <= len(wheel_events) <= 10
    assert abs(sum(item["deltaY"] for item in wheel_events) - 360.0) < 0.05
    fake_ws.close.assert_called_once()


def test_recommend_preview_human_delay_defaults_to_2_seconds(monkeypatch) -> None:
    from boss_agent.recommend_preview import _human_delay

    monkeypatch.delenv("BOSS_AGENT_CANDIDATE_DELAY_MIN", raising=False)
    monkeypatch.delenv("BOSS_AGENT_CANDIDATE_DELAY_MAX", raising=False)
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")

    samples = [_human_delay(client) for _ in range(20)]
    assert all(1.5 <= value <= 3.0 for value in samples)
    assert len(set(round(value, 4) for value in samples)) > 1


def test_collect_current_view_closes_detail_before_waiting_for_unqualified_candidate(monkeypatch) -> None:
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    events: list[str] = []

    class FakeClient:
        mock_dir = None

        def capture_recommend_candidates(self, max_count=60, url_contains="/web/chat/recommend"):
            return {"candidates": [{"candidateId": "geek-1", "candidateName": "张三", "summary": "3年 本科"}]}

        def close_recommend_detail(self, url_contains="/web/chat/recommend"):
            events.append("close")
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, url_contains="/web/chat/recommend", strict_identity=True):
            events.append("open")
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains="/web/chat/recommend", expected_candidate_id=None):
            events.append("capture")
            return {
                "detailOpen": True,
                "captureStatus": "ready",
                "detailCandidateId": expected_candidate_id,
                "candidateName": "张三",
                "education": "本科",
                "yearsOfExperience": "3年",
                "expectedTitle": "运营",
                "fullDomText": "张三 本科 3年工作经历 期望职位 运营 2021-2024 某公司 运营专员 负责店铺日常运营与活动策划 2017-2021 某大学 工商管理 本科",
            }

    sleep_durations: list[float] = []
    monkeypatch.setattr(
        "boss_agent.recommend_preview.time.sleep",
        lambda seconds: (events.append("sleep"), sleep_durations.append(seconds)),
    )
    monkeypatch.delenv("BOSS_AGENT_CANDIDATE_DELAY_MIN", raising=False)
    monkeypatch.delenv("BOSS_AGENT_CANDIDATE_DELAY_MAX", raising=False)
    monkeypatch.delenv("BOSS_AGENT_MIN_DETAIL_DWELL_MIN", raising=False)
    monkeypatch.delenv("BOSS_AGENT_MIN_DETAIL_DWELL_MAX", raising=False)

    batch = CaptureBatch()
    _collect_current_view(
        FakeClient(),
        batch,
        budget=1,
        url_contains="/web/chat/recommend",
        job_id="job-1",
        delay=0,
        on_candidate=lambda _batch, _candidate: events.append("evaluate_unqualified"),
    )

    assert events == ["close", "open", "capture", "evaluate_unqualified", "sleep", "close", "sleep"]
    assert 5.0 <= sleep_durations[0] <= 8.6
    assert 1.5 <= sleep_durations[1] <= 3.0

    # 关闭最低驻留后直接关窗并在列表页随机等待
    events.clear()
    sleep_durations.clear()
    monkeypatch.setenv("BOSS_AGENT_MIN_DETAIL_DWELL_MAX", "0")
    batch2 = CaptureBatch()
    _collect_current_view(
        FakeClient(),
        batch2,
        budget=1,
        url_contains="/web/chat/recommend",
        job_id="job-1",
        delay=0,
        on_candidate=lambda _batch, _candidate: events.append("evaluate_unqualified"),
    )
    assert events == ["close", "open", "capture", "evaluate_unqualified", "close", "sleep"]
    assert 1.5 <= sleep_durations[0] <= 3.0


def test_close_recommend_detail_expression_excludes_greet_button_overlap() -> None:
    from boss_agent.chrome_debug import build_close_recommend_detail_expression_v2

    expr = build_close_recommend_detail_expression_v2(locate_only=True)
    assert "isSafeCloseButton" in expr
    assert "overlapsGreet" in expr


def test_canvas_ready_and_detail_expressions_avoid_to_data_url_and_mojibake() -> None:
    # 验证 Canvas 就绪脚本不调用 toDataURL 且支持弹窗直出 Canvas，同时 DOM 兜底正则无乱码
    from boss_agent.chrome_debug import (
        build_capture_recommend_detail_resume_expression_v3,
        build_inspect_recommend_canvas_viewport_expression,
        build_recommend_resume_canvas_ready_expression,
    )

    ready_js = build_recommend_resume_canvas_ready_expression()
    assert "toDataURL" not in ready_js
    assert ".boss-popup__wrapper canvas" in ready_js

    inspect_js = build_inspect_recommend_canvas_viewport_expression()
    assert "toDataURL" not in inspect_js
    assert ".scrollTop =" not in inspect_js
    assert "overflowY" in inspect_js
    assert "collectScrollableAncestors" in inspect_js

    detail_js = build_capture_recommend_detail_resume_expression_v3()
    assert "期望职位|工作经历|教育经历" in detail_js
    assert "其他名企大厂经历牛人|推荐牛人" in detail_js


def test_capture_recommend_canvas_ocr_resets_top_and_retries_stalled_wheel(monkeypatch) -> None:
    # 验证首屏未在顶部时先向上滚轮复位，且滚轮未推进时改向画布中心重试避免漏掉底部学历
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)

    def make_view(scroll_top: int) -> dict:
        return {
            "found": True,
            "width": 800,
            "height": 1400,
            "clip": {"x": 300.0, "y": 100.0, "width": 700.0, "height": 500.0},
            "scrollContainer": {
                "scrollTop": scroll_top,
                "scrollHeight": 1000,
                "clientHeight": 500,
                "wheelTarget": {"x": 980.0, "y": 120.0, "width": 40.0, "height": 40.0},
            },
        }

    # 依次模拟：首次停在中部 200 -> 向上复位到 0 -> 首次向 wheelTarget 滚轮卡在 0 -> 向画布中心重试推进到 500 触底
    views = iter([make_view(200), make_view(0), make_view(0), make_view(500)])
    monkeypatch.setattr(client, "_evaluate_json", lambda ws, expr, timeout=10: next(views))
    monkeypatch.setattr(
        client,
        "_capture_clip_screenshot",
        lambda ws, clip, scale=2.0: "data:image/png;base64,seg",
    )
    wheels = []
    monkeypatch.setattr(
        client,
        "_dispatch_human_mouse_wheel",
        lambda ws, x, y, delta_y, width=0.0, height=0.0: wheels.append((x, y, delta_y)),
    )
    monkeypatch.setattr(
        client,
        "_ocr_canvas_data_url_segment",
        lambda seg, tesseract: {
            "status": "ok",
            "scrollTop": seg["scrollTop"],
            "text": "工作经历\n头部内容" if seg["scrollTop"] == 0 else "教育经历\n本科 计算机",
        },
    )

    result = client._capture_recommend_canvas_ocr("ws://mock")

    assert result["status"] == "ok"
    assert result["segmentCount"] == 2
    assert result["scrollContainer"]["positions"] == [0, 500]
    assert "教育经历" in result["text"]
    # 第 1 次向上复位 deltaY 为负，第 3 次重试落点改为画布中心 (650.0, 350.0)
    assert wheels[0][2] == -200.0
    assert wheels[2][0] == 650.0 and wheels[2][1] == 350.0 and wheels[2][2] >= 160.0


def test_screenable_chat_resume_text_ignores_stray_loading_line() -> None:
    # 验证外围 DOM 残留的独立“加载中”行不会误杀已抓取到的有效简历正文
    from boss_agent.cli import _screenable_chat_resume_text

    mixed = "收藏\n加载中...\n工作经历\n某电商公司 客服专员 2023.01 - 2025.06\n教育经历\n本科"
    cleaned = _screenable_chat_resume_text(mixed)
    assert "工作经历" in cleaned
    assert "加载中" not in cleaned
    assert _screenable_chat_resume_text("收藏\n正在加载...\n关闭") == ""


def test_chrome_debug_source_has_no_bom_mojibake_or_syntax_warnings() -> None:
    import ast
    import re
    import warnings

    # 读取 chrome_debug.py 原始字节以校验无 UTF-8 BOM
    source_path = Path(__file__).resolve().parents[1] / "src" / "boss_agent" / "chrome_debug.py"
    raw_bytes = source_path.read_bytes()
    assert not raw_bytes.startswith(b"\xef\xbb\xbf")

    # 校验源码 AST 解析不触发任何无效转义 SyntaxWarning
    source_text = raw_bytes.decode("utf-8")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        ast.parse(source_text, filename=str(source_path))
    syntax_warnings = [item for item in caught if issubclass(item.category, SyntaxWarning)]
    assert syntax_warnings == []

    # 校验源码不含典型 UTF-8/GBK 乱码与 Unicode 私有区异常字符
    mojibake_pattern = re.compile(
        r"[\ue000-\uf8ff]|鍚屾剰|鎷掔粷|鍏ㄩ儴|钖祫|缁忛獙|瀛﹀巻|鏈熸湜|娌熼€|鐐瑰嚮|绠€鍘|闄勪欢|涓嶉檺|鎵撴嫑|瀵规柟|鐮旂┒鐢|骞撮緞|鍏抽棴|澶т笓|缁惧じ|闈㈣|涓轰綘"
    )
    assert mojibake_pattern.search(source_text) is None


def test_chrome_debug_repaired_filters_ocr_and_js_syntax() -> None:
    import shutil
    import subprocess
    from boss_agent.chrome_debug import (
        build_attachment_preview_probe_expression,
        build_capture_candidate_resume_expression,
        build_capture_conversation_expression,
        build_capture_recommend_candidates_expression,
        build_capture_recommend_candidates_expression_v2,
        build_capture_recommend_detail_resume_expression,
        build_capture_recommend_resume_cards_expression,
        build_click_recommend_detail_greet_expression,
        build_close_recommend_detail_expression,
        build_recommend_detail_greet_state_expression,
    )

    # 验证筛选键英文别名能正确归一化为标准中文标签
    assert ChromeDebugClient._normalize_recommend_filter_key("salary") == "薪资待遇"
    assert ChromeDebugClient._normalize_recommend_filter_key("experience") == "经验要求"
    assert ChromeDebugClient._normalize_recommend_filter_key("education") == "学历要求"
    assert ChromeDebugClient._normalize_recommend_filter_key("degree") == "学历要求"

    # 验证 OCR 文本标点清洗可去除中文与全角标点间的多余空格
    assert ChromeDebugClient._clean_ocr_text("工作 经历 ，负责（ 电商 ）运营 。") == "工作经历，负责（电商）运营。"

    # 汇总所有修复过的内联 JS 表达式，确认关键字已还原且无语法错误
    expressions = [
        build_attachment_preview_probe_expression(),
        build_apply_recommend_filters_expression(json.dumps("运营"), json.dumps("深圳"), json.dumps({"学历": "本科"}, ensure_ascii=False)),
        build_capture_recommend_candidates_expression(10),
        build_capture_recommend_candidates_expression_v2(10),
        build_capture_recommend_resume_cards_expression(3),
        build_capture_candidate_resume_expression(),
        build_capture_recommend_detail_resume_expression(),
        build_recommend_detail_greet_state_expression(),
        build_click_recommend_detail_greet_expression(),
        build_close_recommend_detail_expression(),
        build_capture_conversation_expression(),
    ]
    assert "点击预览附件简历" in expressions[0]
    assert "沟通职位：" in expressions[-1]
    assert "期望：" in expressions[-1]

    # 若本地存在 node，则直接调用 node -e new Function 校验每段 JS 表达式语法
    node_bin = shutil.which("node")
    if node_bin:
        for index, expr in enumerate(expressions):
            proc = subprocess.run(
                [node_bin, "-e", "new Function(process.argv[1]);", expr],
                capture_output=True,
                text=True,
                check=False,
            )
            assert proc.returncode == 0, f"JS syntax error in expression[{index}]: {proc.stderr}"


def test_knowledge_base_tokenize_splits_whitespace_not_letter_s() -> None:
    from boss_agent.knowledge_base import tokenize

    tokens = tokenize("Boss直聘 sales skills 岗位")
    assert "sales" in tokens
    assert "skills" in tokens
    assert "sale" not in tokens


def _build_test_rgba_png(width: int, height: int, *, filter_type: int = 0) -> bytes:
    """构造像素值可精确校验的 RGBA 测试 PNG（R=x, G=y, B=42, A=255）。"""
    import struct
    import zlib

    bpp = 4
    plain_rows = [
        bytes(byte for x in range(width) for byte in (x & 0xFF, y & 0xFF, 42, 255))
        for y in range(height)
    ]
    encoded = bytearray()
    for y, row in enumerate(plain_rows):
        prev = plain_rows[y - 1] if y > 0 else bytes(width * bpp)
        encoded.append(filter_type)
        if filter_type == 0:
            encoded.extend(row)
        elif filter_type == 1:
            for i in range(len(row)):
                left = row[i - bpp] if i >= bpp else 0
                encoded.append((row[i] - left) & 0xFF)
        elif filter_type == 2:
            for i in range(len(row)):
                encoded.append((row[i] - prev[i]) & 0xFF)
        elif filter_type == 3:
            for i in range(len(row)):
                left = row[i - bpp] if i >= bpp else 0
                encoded.append((row[i] - ((left + prev[i]) >> 1)) & 0xFF)
        elif filter_type == 4:
            for i in range(len(row)):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                encoded.append((row[i] - pr) & 0xFF)

    def pack_chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(bytes(encoded))
    mid = max(1, len(compressed) // 2)
    return (
        b"\x89PNG\r\n\x1a\n"
        + pack_chunk(b"IHDR", ihdr)
        + pack_chunk(b"IDAT", compressed[:mid])
        + pack_chunk(b"IDAT", compressed[mid:])
        + pack_chunk(b"IEND", b"")
    )


def test_capture_screenshots_omit_cdp_clip_and_scale_and_crop_locally(monkeypatch) -> None:
    import base64
    from unittest.mock import Mock

    # 模拟 2x Retina 视口（CSS 50x40 -> 物理 100x80）
    full_png = _build_test_rgba_png(100, 80, filter_type=0)
    full_b64 = base64.b64encode(full_png).decode("ascii")

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9222")
    calls: list[tuple[str, dict]] = []
    fake_ws = Mock()
    monkeypatch.setattr(client, "_connect_cdp", lambda ws_url, timeout=60: fake_ws)
    monkeypatch.setattr(
        client,
        "_send_cdp_command",
        lambda ws, method, params: calls.append((method, params)) or {"result": {"data": full_b64}},
    )

    clip_url = client._capture_clip_screenshot(
        "ws://mock",
        {"x": 5, "y": 10, "width": 15, "height": 12, "viewportWidth": 50, "viewportHeight": 40},
    )
    page_url = client._capture_page_screenshot("ws://mock")

    assert len(calls) == 2
    for method, params in calls:
        assert method == "Page.captureScreenshot"
        assert "clip" not in params
        assert "scale" not in params
        assert params["format"] == "png"
        assert params["fromSurface"] is True

    # 校验本地裁剪尺寸按 2x 映射为 30x24，且起始像素精确对应物理坐标 (10, 20)
    cropped_bytes = base64.b64decode(clip_url.split(",", 1)[1])
    ihdr = ChromeDebugClient._parse_png_ihdr(cropped_bytes)
    assert ihdr is not None
    assert ihdr[0] == 30 and ihdr[1] == 24
    # 整页截屏不裁剪，保持原尺寸 100x80
    page_bytes = base64.b64decode(page_url.split(",", 1)[1])
    page_ihdr = ChromeDebugClient._parse_png_ihdr(page_bytes)
    assert page_ihdr is not None
    assert page_ihdr[0] == 100 and page_ihdr[1] == 80


def test_pure_python_png_crop_supports_all_filter_types() -> None:
    import zlib

    # 覆盖全部 5 种 PNG 扫描行滤波类型与多 IDAT 分块
    for filter_type in (0, 1, 2, 3, 4):
        png_bytes = _build_test_rgba_png(60, 40, filter_type=filter_type)
        cropped = ChromeDebugClient._crop_png_bytes_pure_python(png_bytes, 10, 8, 26, 20)
        ihdr = ChromeDebugClient._parse_png_ihdr(cropped)
        assert ihdr is not None
        assert ihdr[0] == 16 and ihdr[1] == 12
        # 输出统一使用 filter=0，直接校验首像素 (10, 8) 与末像素 (25, 19)
        pos = 8
        idats = []
        while pos + 12 <= len(cropped):
            n = int.from_bytes(cropped[pos : pos + 4], "big")
            tag = cropped[pos + 4 : pos + 8]
            payload = cropped[pos + 8 : pos + 8 + n]
            pos += 12 + n
            if tag == b"IDAT":
                idats.append(payload)
        raw = zlib.decompress(b"".join(idats))
        row_len = 16 * 4 + 1
        assert list(raw[1:5]) == [10, 8, 42, 255]
        last_row_start = 11 * row_len + 1
        assert list(raw[last_row_start + 15 * 4 : last_row_start + 16 * 4]) == [25, 19, 42, 255]


def test_ensure_chat_page_reuses_existing_zhipin_tab_via_navigate(monkeypatch) -> None:
    import boss_agent.chrome_debug as chrome_debug_module

    class DummyWs:
        def close(self) -> None:
            return None

    cdp_calls: list[tuple[str, dict]] = []
    urlopen_called = False

    def fake_urlopen(*args, **kwargs):
        nonlocal urlopen_called
        urlopen_called = True
        raise AssertionError("复用已有 zhipin 标签页时不应调用 /json/new")

    monkeypatch.setattr(chrome_debug_module, "urlopen", fake_urlopen)
    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)

    client = ChromeDebugClient(endpoint="http://127.0.0.1:9445")
    page_snapshots = [
        [{"type": "page", "url": "https://www.zhipin.com/web/chat/recommend", "webSocketDebuggerUrl": "ws://tab1"}],
        [{"type": "page", "url": "https://www.zhipin.com/web/chat/index", "webSocketDebuggerUrl": "ws://tab1"}],
    ]
    monkeypatch.setattr(client, "list_pages", lambda: page_snapshots.pop(0) if len(page_snapshots) > 1 else page_snapshots[0])
    monkeypatch.setattr(client, "_connect_cdp", lambda ws_url, timeout=5: DummyWs())
    monkeypatch.setattr(client, "_send_cdp_command", lambda ws, method, params: cdp_calls.append((method, params)) or {})
    monkeypatch.setattr(client, "_chat_job_filter_state", lambda ws_url: {"trigger": True, "selected": "全部职位"})

    assert client.ensure_chat_page(timeout=5) is True
    assert urlopen_called is False
    assert ("Page.navigate", {"url": "https://www.zhipin.com/web/chat/index"}) in cdp_calls


def test_ensure_chat_page_fails_fast_on_auth_redirect(monkeypatch) -> None:
    import pytest
    import boss_agent.chrome_debug as chrome_debug_module

    class DummyWs:
        def close(self) -> None:
            return None

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9445")
    page_snapshots = [
        [{"type": "page", "url": "https://www.zhipin.com/web/chat/recommend", "webSocketDebuggerUrl": "ws://tab1"}],
        [{"type": "page", "url": "https://www.zhipin.com/web/user/safe/verify-slider", "webSocketDebuggerUrl": "ws://tab1"}],
    ]
    monkeypatch.setattr(client, "list_pages", lambda: page_snapshots.pop(0) if len(page_snapshots) > 1 else page_snapshots[0])
    monkeypatch.setattr(client, "_connect_cdp", lambda ws_url, timeout=5: DummyWs())
    monkeypatch.setattr(client, "_send_cdp_command", lambda ws, method, params: {})

    with pytest.raises(ValueError, match="登录或安全验证页"):
        client.ensure_chat_page(timeout=15)


def test_select_page_retries_transient_chat_url_drift(monkeypatch) -> None:
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9445")
    monkeypatch.setattr(client, "_CHAT_PAGE_RETRY_SECONDS", 1.0)
    monkeypatch.setattr(client, "_CHAT_PAGE_RETRY_INTERVAL", 0.01)

    target_page = {"type": "page", "url": "https://www.zhipin.com/web/chat/index", "webSocketDebuggerUrl": "ws://chat"}
    monkeypatch.setattr(client, "list_pages", lambda: [target_page])

    initial_pages = [{"type": "page", "url": "https://www.zhipin.com/web/chat/recommend"}]
    assert client._select_page(initial_pages, "/web/chat/index") == target_page


def test_select_page_reports_current_paths_and_auth_redirect(monkeypatch) -> None:
    import pytest
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient(endpoint="http://127.0.0.1:9445")
    monkeypatch.setattr(client, "_CHAT_PAGE_RETRY_SECONDS", 0.0)

    recommend_pages = [{"type": "page", "url": "https://www.zhipin.com/web/chat/recommend"}]
    with pytest.raises(ValueError, match=r"未找到 BOSS 沟通页（当前页面：/web/chat/recommend）"):
        client._select_page(recommend_pages, "/web/chat/index")

    login_pages = [{"type": "page", "url": "https://www.zhipin.com/web/user/?ka=header-login"}]
    with pytest.raises(ValueError, match="登录或安全验证页"):
        client._select_page(login_pages, "/web/chat/index")


def test_chat_page_ignores_unrelated_login_and_keeps_target(monkeypatch):
    from unittest.mock import Mock
    import pytest

    client = ChromeDebugClient("http://127.0.0.1:9445")
    original = {"id": "a", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend",
                "webSocketDebuggerUrl": "ws://a"}
    login = {**original, "id": "b", "url": "https://www.zhipin.com/web/user/login", "webSocketDebuggerUrl": "ws://b"}
    chat = {**original, "url": "https://www.zhipin.com/web/chat/index"}
    other = {**login, "url": chat["url"]}
    snapshots = [[login, original], [login, original], [other, chat]]
    monkeypatch.setattr(client, "list_pages", Mock(side_effect=snapshots))
    monkeypatch.setattr(client, "_connect_cdp", Mock())
    monkeypatch.setattr(client, "_send_cdp_command", Mock())
    probe = Mock(return_value={"trigger": True})
    monkeypatch.setattr(client, "_chat_job_filter_state", probe)
    assert client.ensure_chat_page()
    probe.assert_called_once_with("ws://a")
    assert client._select_page([other, chat], "/web/chat/index") == chat
    with pytest.raises(ValueError, match="登录或安全验证页"):
        client._select_page([other, {**chat, "url": login["url"]}], "/web/chat/index")
    with pytest.raises(ValueError, match="已关闭"):
        client._select_page([other], "/web/chat/index")


def test_chat_page_binds_new_tab_from_creation_response(monkeypatch):
    from io import BytesIO
    from unittest.mock import Mock
    import boss_agent.chrome_debug as chrome_debug

    client = ChromeDebugClient("http://127.0.0.1:9445")
    tab = {"id": "new", "type": "page", "url": "https://www.zhipin.com/web/chat/index",
           "webSocketDebuggerUrl": "ws://new"}
    other = {**tab, "id": "old", "webSocketDebuggerUrl": "ws://old"}
    monkeypatch.setattr(chrome_debug, "urlopen", lambda *a, **kw: BytesIO(b'{"id":"new"}'))
    monkeypatch.setattr(client, "_connect_cdp", Mock())
    monkeypatch.setattr(client, "_send_cdp_command", Mock())
    monkeypatch.setattr(client, "list_pages", Mock(side_effect=[[], [other, tab]]))
    probe = Mock(return_value={"selected": "全部职位"})
    monkeypatch.setattr(client, "_chat_job_filter_state", probe)
    assert client.ensure_chat_page()
    probe.assert_called_once_with("ws://new")


def test_chat_workflows_stop_on_unread_filter_failure():
    from unittest.mock import Mock

    client = Mock()
    client.switch_conversation_status_tab.return_value = {"switched": True}
    client.switch_job_filter.return_value = {"switched": True, "selected": "岗位"}
    client.switch_message_filter.return_value = {"switched": False}
    greeting = _request_resume_new_greetings(client, "/web/chat/index", "岗位", "消息", 1, 0, 0, 0, False)
    reply = _reply_unread_with_knowledge(client, "/web/chat/index", "岗位", 1, 0, 0, True)
    assert greeting["reason"] == reply["reason"] == "unread_filter_not_switched"
    client.capture_unread_inbox_scrolled.assert_not_called()


def test_workbench_reports_job_filter_failure_without_retry(tmp_path, monkeypatch):
    from unittest.mock import Mock
    import pytest

    monkeypatch.syspath_prepend(str(FIXTURES.parents[1] / "recruitment-workbench"))
    from integration import Workbench

    desk = Workbench(tmp_path, FIXTURES.parents[1], "http://example.invalid")
    client = Mock()
    client.switch_conversation_status_tab.return_value = {"switched": True}
    client.switch_job_filter.return_value = {"switched": False, "reason": "option_ambiguous"}
    monkeypatch.setattr(desk, "client", lambda: client)
    monkeypatch.setattr(desk, "prepare_chat_page", lambda _: None)
    monkeypatch.setattr("boss_agent.cli._sleep_operation_delay", lambda _: None)
    try:
        with pytest.raises(ValueError, match="同名岗位"):
            desk.operation("test", "new-greeting-preview",
                           {"job": "岗位", "message": "消息", "count": 1, "criteria": ""})
        client.switch_job_filter.assert_called_once()
        client.capture_unread_inbox_scrolled.assert_not_called()
    finally:
        desk.executor.shutdown()


def test_chat_job_menu_waits_for_stable_unobstructed_trigger(monkeypatch):
    from unittest.mock import Mock
    import boss_agent.chrome_debug as chrome

    client = ChromeDebugClient("http://localhost")
    now = [0.0]
    monkeypatch.setattr(chrome.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(chrome.time, "sleep", lambda duration: now.__setitem__(0, now[0] + duration))
    monkeypatch.setattr(client, "_check_chat_tab", Mock())
    click = Mock()
    monkeypatch.setattr(client, "_dispatch_mouse_click", click)
    closed = dict(opened=False, selected="全部职位", options=[], trigger=None)
    moving = {**closed, "trigger": {"x": 30, "y": 40}}
    stable = {**closed, "trigger": {"x": 31, "y": 40}}
    opened = {**closed, "opened": True, "options": [{"text": "岗位"}]}
    probe = Mock(side_effect=[moving, stable, {**closed, "trigger_found": True}, stable, stable, opened])
    monkeypatch.setattr(client, "_chat_job_filter_state", probe)
    result = client._open_chat_job_menu("ws://test", "岗位")
    assert result["attempts"] == 1 and result["option_count"] == 1
    click.assert_called_once_with("ws://test", 31, 40)

    click.reset_mock()
    for reason, changes in [
        ("trigger_not_found", {}),
        ("trigger_obstructed", {"trigger_found": True}),
        ("trigger_unstable", {"trigger": {"x": 1, "y": 2}}),
        ("dropdown_loading_timeout", {"opened": True}),
        ("dropdown_loading_timeout", {"loading": True, "trigger": stable["trigger"]}),
        ("option_not_found", {"opened": True, "options": [{"text": "其他岗位"}]}),
    ]:
        def observe(ws):
            if reason == "trigger_unstable":
                return {**closed, "trigger": {"x": now[0], "y": 2}}
            return {**closed, **changes}

        monkeypatch.setattr(client, "_chat_job_filter_state", observe)
        result = client._open_chat_job_menu("ws://test", "岗位")
        assert result["reason"] == reason
        assert result["elapsed_ms"] == 6000
        assert result["attempts"] == 0
        click.assert_not_called()


def test_workbench_persists_only_job_filter_diagnostics(tmp_path, monkeypatch):
    from unittest.mock import Mock

    monkeypatch.syspath_prepend(str(FIXTURES.parents[1] / "recruitment-workbench"))
    from integration import Workbench

    desk = Workbench(tmp_path, FIXTURES.parents[1], "http://example.invalid")
    diagnostic = {"reason": "dropdown_open_failed", "attempts": 3, "elapsed_ms": 5400,
                  "trigger_found": True, "dropdown_opened": False, "option_count": 0, "selected": "全部职位"}
    client = Mock()
    client.switch_conversation_status_tab.return_value = {"switched": True}
    client.switch_job_filter.return_value = {**diagnostic, "switched": False, "options": ["其他岗位"],
                                             "candidate": "不应写入的候选人信息"}
    monkeypatch.setattr(desk, "client", lambda: client)
    monkeypatch.setattr(desk, "prepare_chat_page", lambda _: None)
    monkeypatch.setattr("boss_agent.cli._sleep_operation_delay", lambda _: None)
    run = {"id": "test", "action": "new-greeting-preview"}
    desk.state["runs"].append(run)
    try:
        desk.perform(run, {"job": "岗位", "message": "", "count": 1, "criteria": ""})
        saved = json.loads(desk.file.read_text(encoding="utf-8"))["runs"][-1]
        assert saved["status"] == "failed" and "3 次" in saved["error"]
        assert saved["job_filter_diagnostics"] == diagnostic
        client.switch_job_filter.assert_called_once()
        client.switch_message_filter.assert_not_called()
        client.capture_unread_inbox_scrolled.assert_not_called()
    finally:
        desk.executor.shutdown()


def test_sync_reuses_single_boss_tab_and_consolidates_only_workspace_tabs(monkeypatch):
    """验证岗位同步全流程复用唯一 BOSS 标签页跳转 job/list -> recommend，且只收敛互踢工作页。"""
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient("http://127.0.0.1:9445")
    closed: list[str] = []
    navigated: list[tuple[str, str]] = []

    rec_tab = {"id": "tab-rec", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend",
               "webSocketDebuggerUrl": "ws://rec"}
    extra_chat = {"id": "tab-chat", "type": "page", "url": "https://www.zhipin.com/web/chat/index",
                  "webSocketDebuggerUrl": "ws://chat"}
    job_edit = {"id": "tab-edit", "type": "page", "url": "https://www.zhipin.com/web/chat/job/edit?id=1",
                "webSocketDebuggerUrl": "ws://edit"}
    login_tab = {"id": "tab-login", "type": "page", "url": "https://www.zhipin.com/web/user/login",
                 "webSocketDebuggerUrl": "ws://login"}
    other_site = {"id": "tab-ext", "type": "page", "url": "https://example.com/docs",
                  "webSocketDebuggerUrl": "ws://ext"}
    live_tabs = [rec_tab, extra_chat, job_edit, login_tab, other_site]

    def fake_close(tab_id):
        closed.append(tab_id)
        live_tabs[:] = [item for item in live_tabs if item["id"] != tab_id]

    def fake_navigate(ws_url, target_url, *, bring_to_front=False):
        navigated.append((ws_url, target_url))
        for item in live_tabs:
            if item["webSocketDebuggerUrl"] == ws_url:
                item["url"] = target_url

    monkeypatch.setattr(client, "list_pages", lambda: [dict(item) for item in live_tabs])
    monkeypatch.setattr(client, "_close_debug_tab", fake_close)
    monkeypatch.setattr(client, "_navigate_tab", fake_navigate)
    monkeypatch.setattr(client, "_open_zhipin_tab", lambda path: (_ for _ in ()).throw(AssertionError("不应新开标签")))
    nav_state_calls = {"list": 0, "recommend": 0}

    def fake_job_list_state(ws):
        nav_state_calls["list"] += 1
        if nav_state_calls["list"] == 1:
            raise RuntimeError("Chrome Runtime.evaluate failed: Execution context was destroyed")
        return {
            "hasFilter": True,
            "loading": False,
            "empty": False,
            "activeTab": "全部",
            "items": [{"title": "电商运营", "city": "深圳", "salary": "10-15K", "statusText": "开放中", "statusClass": ""}],
        }

    def fake_recommend_state(ws):
        nav_state_calls["recommend"] += 1
        if nav_state_calls["recommend"] == 1:
            raise RuntimeError("Chrome Runtime.evaluate failed: Execution context was destroyed")
        return {
            "selected": "电商运营 _ 深圳 10-15K", "opened": True, "trigger": {"x": 10, "y": 10},
        }

    monkeypatch.setattr(client, "_job_management_list_state", fake_job_list_state)
    monkeypatch.setattr(client, "_recommend_job_filter_state", fake_recommend_state)
    monkeypatch.setattr(client, "_open_chat_job_menu", lambda ws, recommend=True: {
        "selected": "电商运营 _ 深圳 10-15K",
        "opened": True,
        "options": [{"text": "电商运营 _ 深圳 10-15K", "jobId": "job-1"}],
    })

    management = client.capture_job_management_list(timeout=3.0)
    assert management["loaded"] is True and management["total"] == 1
    # 仅关闭多余互踢工作页 tab-chat，不误关编辑页、登录页和非 BOSS 页面
    assert closed == ["tab-chat"]
    assert rec_tab["url"] == "https://www.zhipin.com/web/chat/job/list"

    recommend = client.capture_recommend_job_filter_options(open_if_missing=True, timeout=3.0)
    assert recommend["options"] == ["电商运营 _ 深圳 10-15K"]
    assert rec_tab["url"] == "https://www.zhipin.com/web/chat/recommend"
    assert navigated == [
        ("ws://rec", "https://www.zhipin.com/web/chat/job/list"),
        ("ws://rec", "https://www.zhipin.com/web/chat/recommend"),
    ]
    assert {item["id"] for item in live_tabs} == {"tab-rec", "tab-edit", "tab-login", "tab-ext"}


def test_capture_job_management_detail_reuses_existing_tab_and_restores_workspace(monkeypatch):
    """验证 JD 抓取复用已有推荐页标签不新开第二标签，并在读完后退出编辑页切回原工作页。"""
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient("http://127.0.0.1:9445")
    navigated: list[str] = []
    tab = {"id": "tab-rec", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend",
           "webSocketDebuggerUrl": "ws://rec"}

    def fake_navigate(ws_url, target_url, *, bring_to_front=False):
        navigated.append(target_url)
        tab["url"] = target_url

    monkeypatch.setattr(client, "list_pages", lambda: [dict(tab)])
    monkeypatch.setattr(client, "_navigate_tab", fake_navigate)
    monkeypatch.setattr(client, "_open_zhipin_tab", lambda path: (_ for _ in ()).throw(AssertionError("不应新开标签")))
    monkeypatch.setattr(client, "_close_debug_tab", lambda tab_id: (_ for _ in ()).throw(AssertionError("不应关闭复用标签")))
    monkeypatch.setattr(client, "_job_management_list_state", lambda ws: {
        "hasFilter": True,
        "loading": False,
        "empty": False,
        "activeTab": "全部",
        "items": [{"title": "天猫运营", "city": "深圳", "salary": "13-18K", "labels": ["深圳", "3-5年"],
                   "statusText": "开放中", "statusClass": ""}],
    })
    monkeypatch.setattr(client, "_locate_job_management_edit_button", lambda ws, idx: {"found": True, "x": 100, "y": 200})

    def fake_click(ws, x, y):
        tab["url"] = "https://www.zhipin.com/web/chat/job/edit?id=99"

    monkeypatch.setattr(client, "_dispatch_mouse_click", fake_click)
    monkeypatch.setattr(client, "_job_management_edit_state", lambda ws: {
        "isEditPage": True, "loading": False, "jobName": "天猫运营", "description": "负责天猫店铺运营",
    })

    detail = client.capture_job_management_detail("天猫运营 _ 深圳 13-18K", timeout=3.0)
    assert detail["loaded"] is True and "负责天猫店铺运营" in detail["description"]
    assert navigated == [
        "https://www.zhipin.com/web/chat/job/list",
        "https://www.zhipin.com/web/chat/recommend",
    ]
    assert tab["url"] == "https://www.zhipin.com/web/chat/recommend"


def test_capture_job_management_list_fails_fast_on_auth_redirect(monkeypatch):
    """验证职位管理采集遇到登录或验证跳转时立即抛出 session_expired。"""
    import pytest
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient("http://127.0.0.1:9445")
    tab = {"id": "tab-1", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend",
           "webSocketDebuggerUrl": "ws://tab-1"}

    def fake_navigate(ws_url, target_url, *, bring_to_front=False):
        tab["url"] = "https://www.zhipin.com/web/user/?ka=header-login"

    monkeypatch.setattr(client, "list_pages", lambda: [dict(tab)])
    monkeypatch.setattr(client, "_navigate_tab", fake_navigate)
    with pytest.raises(ValueError, match="session_expired"):
        client.capture_job_management_list(timeout=15.0)


def test_pin_recommend_page_and_ensure_chat_page_consolidate_duplicate_workspace_tabs(monkeypatch):
    """验证推荐页与沟通页入口自动收敛多余 BOSS 工作页，避免 unique_recommendation_tab_required 与双页互踢。"""
    import boss_agent.chrome_debug as chrome_debug_module

    monkeypatch.setattr(chrome_debug_module.time, "sleep", lambda _: None)
    client = ChromeDebugClient("http://127.0.0.1:9445")
    closed: list[str] = []
    live_tabs = [
        {"id": "rec-1", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend", "webSocketDebuggerUrl": "ws://rec-1"},
        {"id": "rec-2", "type": "page", "url": "https://www.zhipin.com/web/chat/recommend", "webSocketDebuggerUrl": "ws://rec-2"},
        {"id": "chat-1", "type": "page", "url": "https://www.zhipin.com/web/chat/index", "webSocketDebuggerUrl": "ws://chat-1"},
        {"id": "edit-1", "type": "page", "url": "https://www.zhipin.com/web/chat/job/edit?id=2", "webSocketDebuggerUrl": "ws://edit-1"},
    ]

    def fake_close(tab_id):
        closed.append(tab_id)
        live_tabs[:] = [item for item in live_tabs if item["id"] != tab_id]

    monkeypatch.setattr(client, "list_pages", lambda: [dict(item) for item in live_tabs])
    monkeypatch.setattr(client, "_close_debug_tab", fake_close)
    client.pin_recommend_page("/web/chat/recommend")
    assert client._recommend_page_id == "rec-1"
    assert set(closed) == {"rec-2", "chat-1"}
    assert {item["id"] for item in live_tabs} == {"rec-1", "edit-1"}

    # 切到沟通页时，如果同时存在 recommend 和 chat，保留 chat 并关闭多余 recommend
    closed.clear()
    live_tabs.append({"id": "chat-2", "type": "page", "url": "https://www.zhipin.com/web/chat/index",
                      "webSocketDebuggerUrl": "ws://chat-2"})
    monkeypatch.setattr(client, "_connect_cdp", lambda *a, **kw: type("Ws", (), {"close": lambda self: None})())
    monkeypatch.setattr(client, "_send_cdp_command", lambda *a, **kw: {})
    monkeypatch.setattr(client, "_chat_job_filter_state", lambda ws: {"trigger": True, "selected": "全部职位"})
    assert client.ensure_chat_page(timeout=3.0) is True
    assert closed == ["rec-1"]
    assert {item["id"] for item in live_tabs} == {"chat-2", "edit-1"}


def test_workbench_sync_retry_friendly_error_launch_reuse_and_browser_lock(tmp_path, monkeypatch):
    """验证工作台同步单次重试、错误码中文转译、launch 单标签复用以及 browser_lock 跨线程防抢页。"""
    from unittest.mock import Mock
    import pytest

    monkeypatch.syspath_prepend(str(FIXTURES.parents[1] / "recruitment-workbench"))
    from integration import Workbench

    desk = Workbench(tmp_path, FIXTURES.parents[1], "http://127.0.0.1:9445")
    try:
        # 1) 同步第 2 步偶发推荐页切走时自动切回推荐页重试 1 次并成功
        attempts = {"recommend": 0, "ensure": 0}

        class RetryClient:
            def capture_job_management_list(self):
                return {"loaded": True, "jobs": [{"title": "运营", "city": "深圳", "displayName": "运营 _ 深圳 10K", "state": "open"}]}

            def ensure_recommend_page(self, path):
                attempts["ensure"] += 1
                return True

            def capture_recommend_job_filter_options(self, *, open_if_missing=False):
                attempts["recommend"] += 1
                if attempts["recommend"] == 1:
                    raise ValueError("pinned_recommendation_tab_unavailable")
                return {
                    "selected": "运营 _ 深圳 10K",
                    "opened": True,
                    "options": ["运营 _ 深圳 10K"],
                    "jobRecords": [{"text": "运营 _ 深圳 10K", "jobId": "job-retry-1"}],
                }

        monkeypatch.setattr(desk, "client", lambda: RetryClient())
        sync_res = desk.operation("sync-retry", "sync", {})
        assert sync_res["job_names"] == ["运营 _ 深圳 10K"]
        assert attempts == {"recommend": 2, "ensure": 1}

        # 2) 重试仍失败时 perform 写入中文错误而非原始英文错误码
        class AlwaysFailClient(RetryClient):
            def capture_recommend_job_filter_options(self, *, open_if_missing=False):
                raise ValueError("pinned_recommendation_tab_unavailable")

        monkeypatch.setattr(desk, "client", lambda: AlwaysFailClient())
        fail_run = {"id": "sync-fail", "action": "sync"}
        desk.state["runs"].append(fail_run)
        desk.perform(fail_run, {})
        assert fail_run["status"] == "failed"
        assert "pinned_recommendation_tab_unavailable" not in fail_run["error"]
        assert "推荐牛人页面" in fail_run["error"]

        # 3) Chrome 已连接时 action=launch 复用单标签跳转而不重复 launch_browser
        launch_client = Mock()
        launch_client.ensure_recommend_page.return_value = True
        launch_client.ensure_chat_page.return_value = True
        monkeypatch.setattr(desk, "client", lambda: launch_client)
        monkeypatch.setattr(desk, "browser_status", lambda pages=None: {"connected": True})
        launch_browser = Mock()
        monkeypatch.setattr(desk, "launch_browser", launch_browser)
        desk.operation("launch-rec", "launch", {"page": "recommend"})
        desk.operation("launch-chat", "launch", {"page": "chat"})
        launch_browser.assert_not_called()
        launch_client.ensure_recommend_page.assert_called_once_with("/web/chat/recommend")
        launch_client.ensure_chat_page.assert_called_once()

        # 4) 后台任务持有 browser_lock 时：未缓存岗位抓 JD 快速拦截，已缓存岗位正常返回
        desk.state["job_requirements"]["已缓存岗位"] = {
            "core_requirements": [{"text": "本科", "weight": 5, "must_pass": True}],
            "bonus_items": [],
            "criteria": "本科",
            "preferences": "",
        }
        assert desk.browser_lock.acquire(blocking=False)
        try:
            cached = desk.sync_job_requirements({"job": "已缓存岗位"})
            assert cached["cached"] is True
            with pytest.raises(ValueError, match="当前有 BOSS 任务正在运行"):
                desk.sync_job_requirements({"job": "未缓存岗位"})
            launch_client.capture_job_management_detail.assert_not_called()
        finally:
            desk.browser_lock.release()
    finally:
        desk.executor.shutdown()

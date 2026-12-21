import json
from pathlib import Path
from dataclasses import replace
from functools import partial
from unittest.mock import Mock

import pytest

from boss_agent.chrome_debug import ChromeDebugClient
from boss_agent.cli import main
from boss_agent.recommend_contact import _state_lock, run_recruitment_contacts
from boss_agent.recommend_preview import run_recommend_preview
import boss_agent.recommend_contact as contact_module
from boss_agent.task_parser import parse_recruitment_task
from test_browser_recruitment_preview import detail, write_mock_data


def setup_preview(tmp_path):
    fixture = tmp_path / "fixtures"
    cards = [{"candidateId": key, "candidateName": key} for key in ("one", "two")]
    write_mock_data(fixture, cards, {
        key: detail(key, f"样本{key}\n学历：全日制本科") for key in ("one", "two")
    })
    client = ChromeDebugClient("http://127.0.0.1:9222", fixture)
    task = parse_recruitment_task("岗位：开发助理，全日制本科，联系2人")
    report = run_recommend_preview(client, task)
    assert report["contact_preview"] == ["one", "two"]
    return client, report


def test_default_contact_preview_never_touches_browser(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    monkeypatch.setattr(client, "pin_recommend_page", Mock(side_effect=AssertionError("browser touched")))
    result = run_recruitment_contacts(client, report, ["one"], state_path=tmp_path / "state.json")
    assert result["dry_run"] and result["actual_successful_contacts"] == 0
    assert not (tmp_path / "state.json").exists()


@pytest.mark.parametrize("checks,review,cap", [(20, 1, None), (20, 0, None), (30, 0, None), (20, 0, 3)])
def test_auto_greeting_follows_screening_budget(tmp_path, monkeypatch, checks, review, cap):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "recruitment-workbench"))
    from integration import Workbench
    from boss_agent.semantic_task_parser import parse_task_with_metadata

    workspace = Workbench(tmp_path / "data", tmp_path, "mock://test", mock_dir=tmp_path)
    job, = workspace.snapshots.sync_jobs([{"jobId": "sample", "text": "开发助理"}])
    raw = "全日制本科" + (f"，最多联系{cap}人" if cap else "")
    parsed = parse_task_with_metadata(raw, enabled=False)
    task = replace(parsed.task, job=job["job_name"])
    assert workspace.auto_greet_task(task, False) == task
    task = workspace.auto_greet_task(task, True)
    draft = workspace.snapshots.draft("owner", "tab", 1, job, raw, task, parsed.metadata)
    draft = workspace.snapshots.resize("owner", draft["plan_id"], draft["task_hash"], checks)
    task = workspace.snapshots.validate(draft)
    assert task.target_success_count == (cap or checks)
    cards = [{"candidateId": f"mock-{i}"} for i in range(checks)]
    write_mock_data(tmp_path, cards, {
        row["candidateId"]: detail(row["candidateId"], f"样本{i}\n学历：" + ("本科" if review and i == 3 else "全日制本科"))
        for i, row in enumerate(cards)
    })
    send = Mock(side_effect=lambda client, key, *args: ({"candidate_id": key, "greeted": True}, None))
    result = run_recommend_preview(ChromeDebugClient("mock://test", tmp_path), task, default_max_checks=20,
                                   greet_current=send)
    assert result["stop_reason"] == "check_limit_reached"
    assert result["summary"]["checked"] == checks
    assert result["summary"]["needs_review"] == review
    assert result["summary"]["actual_successful_contacts"] == send.call_count == (cap or checks - review)
    if review:
        assert "mock-3" not in [call.args[1] for call in send.call_args_list]


@pytest.mark.parametrize("ocr_status,expected_sent", [("ok", 19), ("partial", 0)])
def test_auto_greet_uses_same_education_result_as_report(tmp_path, monkeypatch, ocr_status, expected_sent):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "recruitment-workbench"))
    from integration import Workbench

    workspace = Workbench(tmp_path / "data", tmp_path, "mock://test", mock_dir=tmp_path)
    task = parse_recruitment_task("岗位：开发助理，全日制本科及计算机相关专业或双一流院校无专业限制")
    task = workspace.auto_greet_task(replace(task, decision_mode="strict_core"), True)
    records = {}
    for i in range(20):
        key = f"sample-{i}"
        mode = "非全日制" if i == 3 else ""
        dom = f"{key}\n教育经历\n示例大学\n2022 - 2026\n计算机科学与技术 • {mode}本科"
        records[key] = detail(key, dom, ocrStatus=ocr_status, ocrText=f"{key}\n22岁 | 本科 | 26年应届生")
    write_mock_data(tmp_path, [{"candidateId": key} for key in records], records)

    def model(payload):
        quote = payload["resume"]["dom"].split("教育经历\n")[1]
        school = {"source": "dom", "quote": quote, "fields": {
            "school": "示例大学", "education_level": "本科", "major": "计算机科学与技术"}}
        ref = {"source": "ocr", "quote": "███ | 本科 | 26年应届生"}
        decisions = [{"id": item["id"], "status": "UNKNOWN", "evidence": [ref]} for item in payload["requirements"]]
        return json.dumps({"education": [school], "work": [], "decisions": decisions})

    send = Mock(side_effect=lambda client, key, *args: ({"candidate_id": key, "greeted": True}, None))
    result = run_recommend_preview(ChromeDebugClient("mock://test", tmp_path), task, greet_current=send, resume_model=model)
    assert result["summary"]["checked"] == 20
    assert send.call_count == expected_sent
    assert "sample-3" not in [call.args[1] for call in send.call_args_list]
    rejected, = result["rejected_candidates"]
    assert rejected["candidate_evidence"]["education_records"][0]["full_time_check"]["status"] == "FAIL"
    rows = result["ranked_candidates"] or result["review_candidates"]
    assert rows[0]["candidate_evidence"]["education_records"][0]["full_time_check"]["inferred"]


@pytest.mark.parametrize("ids", [["unknown"], ["one", "one"], ["one", "two", "three"], []])
def test_invalid_shortlist_precedes_browser_access(tmp_path, monkeypatch, ids):
    client, report = setup_preview(tmp_path)
    monkeypatch.setattr(client, "pin_recommend_page", Mock(side_effect=AssertionError("browser touched")))
    with pytest.raises(ValueError):
        run_recruitment_contacts(client, report, ids, send=True, state_path=tmp_path / "state.json")


def test_mock_shortlist_cli_sends_once_and_resumes_without_duplicates(tmp_path, capsys):
    client, report = setup_preview(tmp_path)
    report_path = tmp_path / "preview.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    args = ["contact-recruitment", "--preview-report", str(report_path),
            "--candidate-id", "one", "--candidate-id", "two", "--mock-dir", str(client.mock_dir),
            "--state-file", str(tmp_path / "state.json"), "--send"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["actual_successful_contacts"] == 2
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["actual_successful_contacts"] == 0
    assert {row["reason"] for row in second["results"]} == {"already_recorded"}


def test_current_unknown_evidence_prevents_contact(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    records_path = client.mock_dir / "candidate_resumes.json"
    records = json.loads(records_path.read_text(encoding="utf-8"))
    records["one"]["fullDomText"] = "学历：本科"
    records_path.write_text(json.dumps(records), encoding="utf-8")
    click = Mock(side_effect=AssertionError("should not send"))
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")
    assert result["results"][0]["reason"] == "current_evidence_not_qualified"
    click.assert_not_called()


@pytest.mark.parametrize("target", [1, 2])
def test_incremental_send_happens_before_opening_next_resume(tmp_path, monkeypatch, target):
    client, report = setup_preview(tmp_path)
    task = replace(parse_recruitment_task("岗位：开发助理，全日制本科，联系2人"), target_success_count=target)
    events = []
    capture = client.capture_candidate_resume
    click = client.click_recommend_card_greet

    def capture_logged(*args, expected_candidate_id, **kwargs):
        events.append(("capture", expected_candidate_id))
        return capture(*args, expected_candidate_id=expected_candidate_id, **kwargs)

    def click_logged(*, candidate_id, **kwargs):
        events.append(("send", candidate_id))
        return click(candidate_id=candidate_id, **kwargs)

    monkeypatch.setattr(client, "capture_candidate_resume", capture_logged)
    monkeypatch.setattr(client, "click_recommend_card_greet", click_logged)
    result = run_recommend_preview(client, task, greet_current=partial(
        contact_module.greet_current_candidate, state_path=tmp_path / "state.json"))
    assert events == [("capture","one"),("send","one"),("capture","two"),("send","two")][:target*2]
    assert result["summary"]["actual_successful_contacts"] == target
    assert result["summary"]["checked"] == target
    assert result["stop_reason"] == "contact_target_reached"


def test_contact_checks_current_view_before_resetting_scroll(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    move = Mock(side_effect=AssertionError("already visible, do not reset list"))
    monkeypatch.setattr(client, "advance_recommend_viewport", move)
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")
    assert result["actual_successful_contacts"] == 1
    move.assert_not_called()


@pytest.mark.parametrize("card_returns", [True, False])
def test_contact_waits_for_the_requested_card_after_scrolling(tmp_path, monkeypatch, card_returns):
    client, report = setup_preview(tmp_path)
    stable = Mock(return_value={"stable": True})
    phases = iter([{"candidates":[]}, {"candidates":[]},
                   {"candidates":[{"candidateId":"one", "candidateName":"one"}] if card_returns else
                                 [{"candidateId":"two", "candidateName":"two"}]}])
    monkeypatch.setattr(client, "capture_recommend_candidates", lambda **kwargs: next(phases))
    monkeypatch.setattr(client, "advance_recommend_viewport",
                        Mock(side_effect=[{"advanced":True}, {"advanced":True}, {"advanced":False}]))
    monkeypatch.setattr(client, "wait_for_recommend_results_stable", stable)
    click = Mock(return_value={"clicked":True, "greeted":True, "candidateId":"one", "status":"已打招呼"})
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")
    assert stable.call_count == 2
    assert result["actual_successful_contacts"] == int(card_returns)
    assert result["results"][0]["reason"] == ("confirmed" if card_returns else "candidate_not_found")
    if card_returns:
        click.assert_called_once_with(candidate_id="one", url_contains="/web/chat/recommend", allow_live=True)
    else:
        click.assert_not_called()


def test_ai_preview_has_no_rule_fallback_when_contact_is_rechecked(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    report["ranked_candidates"][0]["candidate_evidence"] = {"resume_model_status": "completed"}
    click = Mock(side_effect=AssertionError("no model evidence, do not send"))
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    with pytest.raises(ValueError, match="ai_recheck_required"):
        run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json",
                                      resume_model=lambda payload: '{"education":[],"work":[],"decisions":[]}')
    assert result["results"][0]["reason"] == "current_evidence_not_qualified"
    click.assert_not_called()


@pytest.mark.parametrize("outcome", [
    TimeoutError("connection lost after dispatch"),
    {"clicked": True, "greeted": False},
    {"clicked": True, "greeted": True, "candidateId": "other", "status": "已打招呼"},
    {"clicked": True, "greeted": True, "candidateId": "one", "status": "未知"},
])
def test_unconfirmed_send_stops_batch_and_blocks_retries(tmp_path, monkeypatch, outcome):
    client, report = setup_preview(tmp_path)
    click = Mock(side_effect=outcome) if isinstance(outcome, Exception) else Mock(return_value=outcome)
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    state_path = tmp_path / "state.json"
    first = run_recruitment_contacts(client, report, ["one", "two"], send=True, state_path=state_path)
    assert first["actual_successful_contacts"] == 0 and first["stop_reason"] == "send_unconfirmed"
    click.assert_called_once_with(candidate_id="one", url_contains="/web/chat/recommend", allow_live=True)
    second = run_recruitment_contacts(client, report, ["one", "two"], send=True, state_path=state_path)
    assert second["stop_reason"] == "prior_send_unconfirmed"
    assert click.call_count == 1


def test_active_or_abandoned_pending_record_is_never_resent(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    state_path = tmp_path / "state.json"
    key = json.dumps([report["job"], "one"], ensure_ascii=False)
    state_path.write_text(json.dumps({"version": 1, "contacts": {key: {"status": "pending"}}}), encoding="utf-8")
    monkeypatch.setattr(client, "click_recommend_card_greet", Mock(side_effect=AssertionError("duplicate send")))
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=state_path)
    assert result["stop_reason"] == "prior_send_unconfirmed"


def test_os_lock_excludes_concurrent_runs_and_is_reusable(tmp_path):
    state_path = tmp_path / "state.json"
    with _state_lock(state_path):
        with pytest.raises(ValueError, match="contact_run_already_active"):
            with _state_lock(state_path):
                pytest.fail("second run entered the lock")
    with _state_lock(state_path):
        pass


def test_live_contact_rejects_simulated_report_before_browser(tmp_path, monkeypatch):
    _, report = setup_preview(tmp_path)
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "pin_recommend_page", Mock(side_effect=AssertionError("browser touched")))
    with pytest.raises(ValueError, match="live_contact_requires_browser_preview"):
        run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")


def test_post_send_state_write_failure_retains_pending_record(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    state_path = tmp_path / "state.json"
    original_write = contact_module._write_state
    writes = 0

    def fail_second_write(path, state):
        nonlocal writes
        writes += 1
        if writes == 2:
            raise OSError("simulated disk failure")
        original_write(path, state)

    click = Mock(wraps=client.click_recommend_card_greet)
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    monkeypatch.setattr(contact_module, "_write_state", fail_second_write)
    with pytest.raises(OSError, match="simulated disk failure"):
        run_recruitment_contacts(client, report, ["one"], send=True, state_path=state_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert next(iter(state["contacts"].values()))["status"] == "pending"
    result = run_recruitment_contacts(client, report, ["one"], send=True, state_path=state_path)
    assert result["stop_reason"] == "prior_send_unconfirmed"
    assert click.call_count == 1


def test_changed_job_stops_before_send(tmp_path, monkeypatch):
    client, report = setup_preview(tmp_path)
    monkeypatch.setattr(client, "verify_recommend_job_context", Mock(return_value=False))
    click = Mock(side_effect=AssertionError("wrong job"))
    monkeypatch.setattr(client, "click_recommend_card_greet", click)
    with pytest.raises(ValueError, match="job_context_changed"):
        run_recruitment_contacts(client, report, ["one"], send=True, state_path=tmp_path / "state.json")
    click.assert_not_called()


@pytest.mark.parametrize("status", ["已打招呼", "继续沟通"])
def test_live_sender_requires_same_id_and_confirmed_status(monkeypatch, status):
    # 构造不带 mock_dir 的真实连接客户端用于离线桩测试
    client = ChromeDebugClient("http://127.0.0.1:9222")
    # 桩替换标签页列表与风控检测
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr(client, "has_recommend_challenge", lambda _: False)
    # 跳过单测中的真实 sleep 等待
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    # 模拟初定位、停顿后二次复核（坐标微调），再确认状态变为已打招呼
    evaluate = Mock(side_effect=[
        {
            "candidateId": "one",
            "cardIndex": 0,
            "clicked": False,
            "located": True,
            "method": "card_cdp_locate",
            "button": {"x": 320.0, "y": 210.0, "left": 280.0, "top": 195.0, "width": 80.0, "height": 30.0},
        },
        {
            "candidateId": "one",
            "cardIndex": 0,
            "clicked": False,
            "located": True,
            "method": "card_cdp_locate",
            "button": {"x": 320.0, "y": 236.0, "left": 280.0, "top": 221.0, "width": 80.0, "height": 30.0},
        },
        {"candidateId": "one", "status": status},
    ])
    # 记录拟人 CDP 鼠标点击调用
    human_click = Mock(return_value={"x": 318.5, "y": 234.2})
    monkeypatch.setattr(client, "_evaluate_json", evaluate)
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", human_click)
    # 执行推荐卡片打招呼并核验结果
    result = client.click_recommend_card_greet("one", allow_live=True)
    assert result["greeted"] and result["candidateId"] == "one" and result["status"] == status
    assert result["method"] == "card_human_mouse_click"
    assert evaluate.call_count == 3
    # 校验调用拟人鼠标点击时传入的是停顿后二次复核的最新坐标
    human_click.assert_called_once_with("mock", 320.0, 236.0, width=80.0, height=30.0)


def test_live_sender_aborts_click_when_recheck_detects_occlusion(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr(client, "has_recommend_challenge", lambda _: False)
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    evaluate = Mock(side_effect=[
        {
            "candidateId": "one",
            "cardIndex": 0,
            "clicked": False,
            "located": True,
            "button": {"x": 320.0, "y": 210.0, "width": 80.0, "height": 30.0},
        },
        {"candidateId": "one", "clicked": False, "located": False, "reason": "card_greet_button_occluded"},
    ])
    human_click = Mock(side_effect=AssertionError("should not click after recheck fails"))
    monkeypatch.setattr(client, "_evaluate_json", evaluate)
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", human_click)
    result = client.click_recommend_card_greet("one", allow_live=True)
    assert result["clicked"] is False
    assert result["reason"] == "card_greet_button_occluded"
    human_click.assert_not_called()


def test_live_sender_tolerates_transient_verify_error_and_reports_diagnostics(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr(client, "has_recommend_challenge", lambda _: False)
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    located = {
        "candidateId": "one",
        "cardIndex": 0,
        "clicked": False,
        "located": True,
        "button": {"x": 320.0, "y": 210.0, "width": 80.0, "height": 30.0},
    }
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", Mock(return_value={"x": 320.0, "y": 210.0}))

    # 场景 1：首次回读遇瞬时读异常，后续回读成功仍应确认已发送
    evaluate_recover = Mock(side_effect=[
        located,
        located,
        TimeoutError("transient cdp timeout"),
        {"candidateId": "one", "status": "继续沟通"},
    ])
    monkeypatch.setattr(client, "_evaluate_json", evaluate_recover)
    recovered = client.click_recommend_card_greet("one", allow_live=True)
    assert recovered["greeted"] is True and recovered["status"] == "继续沟通"

    # 场景 2：持续未确认时返回最后一次回读诊断（含观察到的按钮和弹窗提示）
    ticks = iter([0.0, 1.0, 20.0])
    monkeypatch.setattr("boss_agent.chrome_debug.time.monotonic", lambda: next(ticks))
    evaluate_timeout = Mock(side_effect=[
        located,
        located,
        {"candidateId": "one", "status": "", "observed": ["打招呼"], "detailOpen": False, "pageNotice": "今日沟通次数已达上限"},
    ])
    monkeypatch.setattr(client, "_evaluate_json", evaluate_timeout)
    unconfirmed = client.click_recommend_card_greet("one", allow_live=True)
    assert unconfirmed["greeted"] is False and unconfirmed["reason"] == "send_unconfirmed"
    assert unconfirmed["diagnostics"]["observed"] == ["打招呼"]
    assert unconfirmed["diagnostics"]["pageNotice"] == "今日沟通次数已达上限"


def test_unconfirmed_prior_record_auto_reconciles_when_live_card_shows_contacted(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    state_path = tmp_path / "contact-state.json"
    key = json.dumps(["job-1", "geek-1"], ensure_ascii=False)
    state_path.write_text(json.dumps({"version": 1, "contacts": {key: {"status": "unconfirmed"}}}), encoding="utf-8")
    monkeypatch.setattr(
        client,
        "inspect_recommend_card_contact_status",
        Mock(return_value={"candidateId": "geek-1", "confirmed": True, "status": "继续沟通"}),
    )
    click = Mock(side_effect=AssertionError("reconciled candidate must not be clicked again"))
    monkeypatch.setattr(client, "click_recommend_card_greet", click)

    row, stop = contact_module.greet_current_candidate(
        client, "geek-1", "开发助理", "job-1", "/web/chat/recommend", state_path=state_path
    )
    assert stop is None
    assert row["greeted"] is False and row["reason"] == "already_recorded" and row["reconciled"] is True
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["contacts"][key]["status"] == "confirmed"
    click.assert_not_called()


def test_greet_verify_expression_normalizes_whitespace_and_detects_top_occlusion():
    import shutil
    import subprocess
    from boss_agent.chrome_debug import build_click_recommend_card_greet_expression

    if not shutil.which("node"):
        return
    locate_expr = build_click_recommend_card_greet_expression(json.dumps("geek-1"), locate_only=True)
    verify_expr = build_click_recommend_card_greet_expression(json.dumps("geek-1"), verify_only=True)
    program = f"""
(async () => {{
  const style = {{ getComputedStyle: () => ({{ display: 'block', visibility: 'visible' }}) }};
  const win = {{ innerWidth: 1200, innerHeight: 800, getComputedStyle: style.getComputedStyle }};
  const greetBtn = {{
    innerText: '打招呼',
    disabled: false,
    getAttribute: () => null,
    contains: (node) => node === greetBtn,
    getBoundingClientRect: () => ({{ left: 200, top: 150, right: 280, bottom: 182, width: 80, height: 32 }}),
  }};
  const anchorStatus = {{
    innerText: '  继续\\n沟通  ',
    getAttribute: () => null,
    getBoundingClientRect: () => ({{ left: 200, top: 150, right: 280, bottom: 182, width: 80, height: 32 }}),
  }};
  const noticeEl = {{
    innerText: '今日免费沟通次数已用完，请购买加油包',
    getBoundingClientRect: () => ({{ left: 400, top: 200, right: 700, bottom: 300, width: 300, height: 100 }}),
  }};
  let mode = 'greet';
  const card = {{
    isConnected: true,
    innerText: '候选人完整简历预览信息超过二十个字符用于通过主卡片校验',
    getAttribute: (key) => key === 'data-geekid' ? 'geek-1' : null,
    matches: () => true,
    querySelector: () => null,
    querySelectorAll: (sel) => {{
      if (mode === 'greet') return [greetBtn];
      return sel.includes('a') ? [anchorStatus] : [];
    }},
    scrollIntoView() {{}},
    getBoundingClientRect: () => ({{ left: 20, top: 100, right: 500, bottom: 260, width: 480, height: 160 }}),
  }};
  const doc = {{
    defaultView: win,
    documentElement: {{ clientWidth: 1200, clientHeight: 800 }},
    querySelectorAll: (sel) => sel.includes('boss-dialog') ? [noticeEl] : [card],
    elementFromPoint: () => greetBtn,
  }};
  for (const el of [card, greetBtn, anchorStatus, noticeEl]) el.ownerDocument = doc;
  const frame = {{
    contentDocument: doc,
    contains: (node) => node === frame,
    getBoundingClientRect: () => ({{ left: 100, top: 60 }}),
  }};
  const topModal = {{ contains: () => false }};
  globalThis.window = win;
  globalThis.document = {{
    documentElement: {{ clientWidth: 1200, clientHeight: 800 }},
    querySelector: () => frame,
    querySelectorAll: () => [],
    elementFromPoint: () => topModal,
  }};
  const topOccluded = JSON.parse(await {locate_expr});
  mode = 'contacted';
  const verified = JSON.parse({verify_expr});
  console.log(JSON.stringify({{ topOccluded, verified }}));
}})();
"""
    completed = subprocess.run(["node"], input=program, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(completed.stdout)
    assert data["topOccluded"]["located"] is False
    assert data["topOccluded"]["reason"] == "card_greet_button_occluded"
    assert data["verified"]["status"] == "继续沟通"
    assert "今日免费沟通次数已用完" in data["verified"]["pageNotice"]


@pytest.mark.parametrize("reason", ["card_greet_button_occluded", "card_greet_button_out_of_viewport", "already_contacted"])
def test_live_sender_skips_click_when_locate_rejected(monkeypatch, reason):
    # 构造真实连接客户端并桩替换前置检查
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr(client, "has_recommend_challenge", lambda _: False)
    # 定位阶段返回被遮挡、视口外或已联系时不得派发鼠标点击
    evaluate = Mock(return_value={"candidateId": "one", "clicked": False, "located": False, "reason": reason})
    human_click = Mock(side_effect=AssertionError("should not click when locate fails"))
    monkeypatch.setattr(client, "_evaluate_json", evaluate)
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", human_click)
    result = client.click_recommend_card_greet("one", allow_live=True)
    assert result["clicked"] is False
    assert result["reason"] == reason
    human_click.assert_not_called()


def test_dispatch_human_mouse_click_sends_curved_moves_and_press_release(monkeypatch):
    # 构造真实连接客户端并采集发出的 CDP 鼠标事件序列
    client = ChromeDebugClient("http://127.0.0.1:9222")
    dispatched = []
    fake_ws = Mock()
    # 替换 WebSocket 连接、CDP 发送与 sleep 以便纯本地断言事件形态
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", lambda *args, **kwargs: fake_ws)
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    monkeypatch.setattr(
        client,
        "_send_cdp_command",
        lambda ws, method, params: dispatched.append((method, params)) or {"result": {}},
    )
    # 模拟对中心 (400, 300)、宽 100 高 40 的按钮执行拟人点击
    point = client._dispatch_human_mouse_click("mock", 400.0, 300.0, width=100.0, height=40.0)
    # 校验落点落在按钮安全内缩区（±25%）内
    assert 375.0 <= point["x"] <= 425.0
    assert 290.0 <= point["y"] <= 310.0
    # 校验事件顺序为多步 mouseMoved 后接 mousePressed 与 mouseReleased
    types = [params["type"] for method, params in dispatched if method == "Input.dispatchMouseEvent"]
    assert len(types) >= 12
    assert all(kind == "mouseMoved" for kind in types[:-2])
    assert types[-2:] == ["mousePressed", "mouseReleased"]
    # 校验最后一步移动与按下、抬起坐标精确一致且已更新光标历史
    assert dispatched[-3][1]["x"] == dispatched[-2][1]["x"] == dispatched[-1][1]["x"] == point["x"]
    assert dispatched[-3][1]["y"] == dispatched[-2][1]["y"] == dispatched[-1][1]["y"] == point["y"]
    assert client._cursor_position == (point["x"], point["y"])
    fake_ws.close.assert_called_once()


def test_weighted_mode_qualified_candidate_passes_contact_gate(tmp_path):
    report = {
        "job": "后端工程师",
        "task": {
            "job": "后端工程师",
            "hard_filters": [
                {"field": "education_level", "operator": "gte", "value": "bachelor", "source": "本科"},
                {"field": "major", "operator": "equals", "value": "计算机科学与技术", "source": "计算机"},
            ],
            "soft_preferences": [
                {"field": "resume_keywords", "operator": "has_any", "value": ["Python"], "source": "Python"},
            ],
            "max_checks": 10,
            "target_success_count": 2,
            "action": "greet",
            "decision_mode": "weighted",
            "min_core_percent": 50,
            "min_bonus_count": 1,
        },
        "ranked_candidates": [
            {
                "candidate_id": "w1",
                "capture_status": "complete",
                "decision_mode": "weighted",
                "hard_filter_status": "UNKNOWN",
                "eligibility_status": "PASS",
            }
        ],
        "contact_preview": ["w1"],
    }
    client = ChromeDebugClient("http://127.0.0.1:9222", mock_dir=tmp_path)
    result = run_recruitment_contacts(
        client,
        report,
        ["w1"],
        send=False,
        state_path=tmp_path / "contacts.json",
    )
    assert result["dry_run"] is True
    assert result["candidate_ids"] == ["w1"]

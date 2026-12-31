"""Demo isolation and authenticated snapshot restoration contracts."""

import sys

import pytest

from test_workbench_reviews import expect_http, http, load_server


def test_demo_blocks_platform_actions_and_forces_local_parser(http, monkeypatch):
    call, desk, _, _ = http
    desk.demo = True
    monkeypatch.setenv("BOSS_TASK_AI_ENABLED", "1")
    desk.operation("safe-sync", "sync", {})
    workspace = call("/api/workspace")
    assert workspace["mode"] == "mock" and workspace["configured_parser"] == "rule"
    assert len(workspace["job_records"]) == 2
    assert call("/api/browser")["mode"] == "demo"
    expect_http(400, lambda: call("/api/runs", {"action":"launch","page":"recommend"}))
    expect_http(400, lambda: call("/api/runs", {"action":"model-test"}))
    expect_http(400, lambda: call("/api/scheduler", {"enabled":True}))
    request = {"job_id":workspace["job_records"][0]["job_id"],"request":workspace["example_request"],
               "tab":"c"*32,"generation":1}
    parsed = call("/api/plan",request)
    assert parsed["parsing_metadata"]["mode"] == "rule"
    assert not parsed["plan"]["blockers"] and parsed["task"]["max_checks"] == 30


def test_preview_semantic_judge_requires_live_configuration(http, monkeypatch):
    from boss_agent import resume_agent
    from boss_agent.task_schema import Criterion
    _, desk, _, _ = http
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "fixture")
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "fixture")
    assert desk.preview_semantic_judge() is None
    monkeypatch.setattr(desk, "mock_dir", None)
    monkeypatch.setattr(desk, "demo", False)
    monkeypatch.setattr(resume_agent, "_request_json_completion", lambda **kw: kw["model"])
    assert desk.preview_semantic_judge()(Criterion("job_related_requirement", "verify", "销售经验", "销售经验"),
                                         {"dom": "销售助理"}) == "fixture"
    monkeypatch.delenv("BOSS_AGENT_LLM_API_KEY")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert desk.preview_semantic_judge() is None


def test_restore_snapshot_is_read_only_and_rejects_other_sessions(http):
    call, desk, _, _ = http
    desk.operation("safe-sync","sync",{})
    job = call("/api/workspace")["job_records"][0]["job_id"]
    raw = "本科及以上"
    request = {"job_id":job,"request":raw,"tab":"d"*32,"generation":1}
    draft = call("/api/plan",request)
    url = "/api/plans/" + draft["snapshot"]["plan_id"]
    assert call(url)["snapshot"]["status"] == "draft"
    expect_http(403,lambda:call(url,token=None))
    expect_http(409,lambda:call(url,token="e"*32))
    confirmed = call(url+"/confirm",{"task_hash":draft["snapshot"]["task_hash"]})
    restored = call(url)
    assert restored["snapshot"] == confirmed["snapshot"]
    assert restored["job_id"] == job and restored["source_text"] == raw
    call("/api/plans/invalidate",{"tab":"d"*32,"generation":2})
    expect_http(409,lambda:call(url))


def test_cancelled_queued_run_is_not_executed_by_worker(tmp_path, monkeypatch):
    import threading

    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "data", tmp_path, "http://example.invalid", tmp_path)
    first_started = threading.Event()
    release_first = threading.Event()
    executed_actions = []

    def fake_operation(run_id, action, payload, progress=None):
        executed_actions.append((run_id, action))
        if action == "sync":
            first_started.set()
            assert release_first.wait(timeout=5)
        return {"ok": True}

    monkeypatch.setattr(desk, "operation", fake_operation)
    try:
        # 先提交一个阻塞任务占住唯一 Worker，再入队第二个写操作任务并在排队态取消
        first = desk.enqueue("sync", {})
        assert first_started.wait(timeout=5)
        queued = desk.enqueue("send", {"text": "不应发送的回复", "confirmed": True})
        assert queued["status"] == "queued"

        cancelled = desk.cancel(queued["id"])
        assert cancelled["status"] == "interrupted"

        release_first.set()
        drain = threading.Event()
        desk.executor.submit(drain.set)
        assert drain.wait(timeout=5)

        assert executed_actions == [(first["id"], "sync")]
        with desk.lock:
            saved = next(item for item in desk.state["runs"] if item["id"] == queued["id"])
        assert saved["status"] == "interrupted"
        assert "started" not in saved
    finally:
        release_first.set()
        desk.executor.shutdown(wait=True)


def test_server_enforces_session_auth_on_reads_and_writes(tmp_path, monkeypatch):
    import json
    from threading import Thread
    from urllib.request import ProxyHandler, Request, build_opener

    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "data", tmp_path, "http://example.invalid", tmp_path)
    server = module.ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    server.workbench = desk
    thread = Thread(target=server.serve_forever)
    thread.start()
    opener = build_opener(ProxyHandler({}))
    base = f"http://127.0.0.1:{server.server_port}"

    def request(path, body=None, cookie=None, header=True):
        headers = {"Content-Type": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        if header:
            headers["X-Workbench"] = "local-ui"
        data = None if body is None else json.dumps(body).encode("utf-8")
        with opener.open(Request(base + path, data, headers), timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        # 未建立会话时 /api/workspace 仅返回启动探活最小字段，不暴露业务数据
        probe = request("/api/workspace")
        assert probe["session_required"] is True
        assert "configured_parser" in probe and "demo" in probe
        assert "runs" not in probe and "job_requirements" not in probe

        # 未建立会话时拒绝敏感读取与所有写/解析请求
        expect_http(403, lambda: request("/api/reports"))
        expect_http(403, lambda: request("/api/jobs", {"name": "测试岗", "request": "本科"}))
        expect_http(403, lambda: request("/api/plan", {"job": "测试岗", "request": "本科"}))
        expect_http(400, lambda: request("/api/plan", {"job": "测试岗", "request": "本科"}, header=False))

        # 访问首页获取本地会话 Cookie 后可正常读取完整工作台与报告接口
        with opener.open(base + "/", timeout=5) as home:
            cookie = home.headers["Set-Cookie"].split(";", 1)[0]
        full = request("/api/workspace", cookie=cookie)
        assert "runs" in full and "job_requirements" in full
        assert request("/api/reports", cookie=cookie) == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        desk.executor.shutdown(wait=True)


def test_absorb_unresolved_promotes_natural_language_core_and_bonus_with_anchors(monkeypatch):
    from boss_agent.semantic_task_parser import parse_task_with_metadata
    from boss_agent.task_snapshot import anchors_complete

    module = load_server(monkeypatch)
    core_lines = ["本科及以上", "熟悉千川投放与大促爆品复盘"]
    bonus_lines = ["操盘过千万级单品增长"]
    raw = "\n".join([*core_lines, *(f"优先考虑：{line}" for line in bonus_lines)])

    parsed = parse_task_with_metadata(raw, enabled=False)
    task = module.Workbench.absorb_unresolved(
        parsed.task,
        bonus_lines=bonus_lines,
        core_lines=core_lines,
        metadata=parsed.metadata,
        raw_text=raw,
    )

    assert not task.reference_conditions
    assert any(
        cond.field == "job_related_requirement" and cond.operator == "verify" and "千川投放" in cond.value
        for cond in task.hard_filters
    )
    assert any(
        cond.field == "job_related_preference" and cond.operator == "verify" and "千万级单品" in cond.value
        for cond in task.soft_preferences
    )
    assert anchors_complete(task, parsed.metadata)


def test_preview_stops_before_capture_and_saves_diagnostics(tmp_path, monkeypatch):
    from unittest.mock import Mock
    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "state", tmp_path, "mock://test", tmp_path)
    client = desk.client()
    monkeypatch.setattr(desk, "client", lambda: client)
    client.switch_recommend_job_filter = Mock(return_value={
        "switched": False, "reason": "dropdown_open_failed", "attempts": 3, "options": ["无关选项"]})
    client.capture_recommend_candidates = Mock(side_effect=AssertionError("岗位校验失败后仍在采集"))
    run = {"id": "failed-job", "action": "preview"}
    desk.state["runs"].append(run)
    desk.perform(run, {"request": "岗位：运营，本科"})
    assert run["status"] == "failed" and run["status_label"] == "岗位切换失败"
    assert "未展开" in run["error"] and run["result"]["summary"]["checked"] == 0
    assert run["result"]["reason"] == "job_selection_unverified"
    diagnostic = run["result"]["job_filter_diagnostics"]
    assert diagnostic["attempts"] == 3 and "options" not in diagnostic
    client.capture_recommend_candidates.assert_not_called()
    # 修正旧版已误报成功的历史记录。
    run["status"] = "completed"
    run.pop("status_label")
    desk.persist()
    restored = module.Workbench(desk.directory, tmp_path, "mock://test", tmp_path)
    assert restored.overview()["runs"][0]["status"] == "failed"


def test_preview_outcomes_are_explicit(tmp_path, monkeypatch):
    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "state", tmp_path, "mock://test", tmp_path)
    for reason, status in [
        ("check_limit_reached", "completed"), ("end_of_list", "completed"),
        ("contact_target_reached", "completed"), ("page_challenge_detected", "interrupted"),
        ("session_expired", "interrupted"), ("page_filters_unverified", "failed"),
        ("existing_page_filters_require_reset", "failed"), ("new_unknown_stop", "failed"), (None, "failed"),
    ]:
        monkeypatch.setattr(desk, "operation", lambda *args, **kwargs: {"reason": reason, "summary": {"qualified": 0}})
        run = {"id": "test", "action": "preview"}
        desk.perform(run, {})
        assert run["status"] == status, reason
        if status != "completed":
            assert run["error"] and run["status_label"]
    monkeypatch.setattr(desk, "operation", lambda *args, **kwargs: {})
    desk.perform(run, {})
    assert run["status"] == "failed" and run["status_label"] == "执行异常"


def test_preview_login_expired_while_waiting_for_menu(tmp_path, monkeypatch):
    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "state", tmp_path, "mock://test", tmp_path)
    client = desk.client()
    monkeypatch.setattr(desk, "client", lambda: client)
    monkeypatch.setattr(client, "wait_for_recommend_job_filter_ready", lambda _: False)
    monkeypatch.setattr(client, "has_recommend_session", lambda _: False)
    run = {"id": "login", "action": "preview"}
    desk.perform(run, {"request": "岗位：运营，本科"})
    assert run["status"] == "interrupted" and run["status_label"] == "等待处理"
    assert run["result"]["reason"] == "session_expired" and run["result"]["summary"]["checked"] == 0


def test_sweep_stalled_marks_cancelled_and_stops_abandoned_worker(tmp_path, monkeypatch):
    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "state", tmp_path, "mock://test", tmp_path)
    run = {"id": "stalled-1", "action": "preview", "status": "running", "heartbeat": 100.0}
    desk.state["runs"].append(run)
    assert desk.sweep_stalled(now=100.0 + desk.RUN_STALL_SECONDS + 5) is True
    assert run["status"] == "interrupted"
    assert run.get("_cancelled") is True and run.get("_abandoned") is True
    integration_mod = sys.modules[module.Workbench.__module__]
    with pytest.raises(integration_mod.RunCancelled):
        desk.report_progress(run, phase="ranking", checked=20)
    assert "没有进展" in run["error"]


def test_workspace_summarizes_preview_runs_and_serves_full_detail(tmp_path, monkeypatch):
    import json
    from threading import Thread
    from urllib.request import ProxyHandler, Request, build_opener

    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "data", tmp_path, "http://example.invalid", tmp_path)
    full_result = {
        "summary": {"checked": 2, "qualified": 1, "actual_successful_contacts": 1},
        "shortlist": ["cand-1"],
        "inline_greetings": [{"candidate_id": "cand-1", "greeted": True, "reason": "confirmed"}],
        "ranked_candidates": [{"candidate_id": "cand-1", "score": 100}],
        "review_candidates": [{"candidate_id": "cand-2"}],
        "rejected_candidates": [],
        "capture_failed_candidates": [],
    }
    desk.state["runs"].append({
        "id": "abcdef123456",
        "action": "preview",
        "status": "completed",
        "result": full_result,
    })
    desk.state["runs"].append({
        "id": "owned9999999",
        "action": "preview",
        "status": "completed",
        "_snapshot_execution": {"owner": "other-owner"},
        "result": full_result,
    })
    server = module.ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    server.workbench = desk
    thread = Thread(target=server.serve_forever)
    thread.start()
    opener = build_opener(ProxyHandler({}))
    base = f"http://127.0.0.1:{server.server_port}"

    def get_json(path, cookie=None):
        headers = {"Cookie": cookie} if cookie else {}
        with opener.open(Request(base + path, headers=headers), timeout=5) as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        expect_http(403, lambda: get_json("/api/runs/abcdef123456"))
        with opener.open(base + "/", timeout=5) as home:
            cookie = home.headers["Set-Cookie"].split(";", 1)[0]
        summary_runs = get_json("/api/workspace", cookie=cookie)["runs"]
        run_summary = next(item for item in summary_runs if item["id"] == "abcdef123456")
        assert run_summary["result_truncated"] is True
        assert run_summary["result"]["summary"] == full_result["summary"]
        assert run_summary["result"]["shortlist"] == ["cand-1"]
        assert run_summary["result"]["inline_greetings"] == full_result["inline_greetings"]
        for heavy_key in ("ranked_candidates", "review_candidates", "rejected_candidates", "capture_failed_candidates"):
            assert heavy_key not in run_summary["result"]

        detail = get_json("/api/runs/abcdef123456", cookie=cookie)
        assert "result_truncated" not in detail
        assert detail["result"]["ranked_candidates"] == full_result["ranked_candidates"]
        expect_http(404, lambda: get_json("/api/runs/nonexistent1", cookie=cookie))
        expect_http(404, lambda: get_json("/api/runs/owned9999999", cookie=cookie))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        desk.executor.shutdown(wait=True)


def test_report_progress_sets_and_clears_stage_and_current(tmp_path, monkeypatch):
    module = load_server(monkeypatch)
    desk = module.Workbench(tmp_path / "state", tmp_path, "mock://test", tmp_path)
    run = {"id": "prog-1", "action": "preview", "status": "running"}
    desk.state["runs"].append(run)
    desk.report_progress(run, phase="collect", stage="reading", current=2, checked=1, budget=20)
    assert run["progress"]["stage"] == "reading"
    assert run["progress"]["current"] == 2
    assert run["progress"]["budget"] == 20
    desk.report_progress(run, phase="ranking", stage="evaluating", current=None, checked=2, budget=20)
    assert run["progress"]["stage"] == "evaluating"
    assert "current" not in run["progress"]
    assert run["progress"]["budget"] == 20

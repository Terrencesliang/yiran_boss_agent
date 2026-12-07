"""Demo isolation and authenticated snapshot restoration contracts."""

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

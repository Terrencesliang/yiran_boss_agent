from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from boss_agent import brand_resolver
from boss_agent.category_catalog import list_category_names, load_category_catalog
from boss_agent.recommend_preview import load_preview_task
from boss_agent.semantic_task_parser import parse_task_with_metadata
from boss_agent.task_schema import Criterion
from boss_agent.task_snapshot import anchors_complete, digest
from test_workbench_reviews import load_server


@pytest.fixture
def server(tmp_path, monkeypatch):
    module = load_server(monkeypatch)
    monkeypatch.setattr("integration.Thread", Mock())
    monkeypatch.setattr(brand_resolver, "CACHE_PATH", tmp_path / "unused.json")
    desk = module.Workbench(tmp_path / "data", tmp_path, "http://example.invalid", tmp_path, demo=True)
    desk.brand_cache_path = tmp_path / "brands.json"
    yield SimpleNamespace(workbench=desk, server_port=8765, Handler=module.Handler)
    desk.executor.shutdown()
    assert not brand_resolver.CACHE_PATH.exists()


@pytest.fixture
def call(server):
    # 直接进入真实路由，保留本地会话、请求头和请求体校验。
    def request(path, payload=None, *, status=200, headers=None):
        handler = server.Handler.__new__(server.Handler)
        handler.server = server
        handler.path = path
        body = json.dumps(payload).encode() if payload is not None else b""
        handler.rfile = BytesIO(body)
        handler.headers = {
            "Host": "localhost:8765", "Origin": "http://localhost:8765",
            "Cookie": "workbench_owner=" + "a" * 32, "X-Workbench": "local-ui",
            "Content-Length": str(len(body)), **(headers or {}),
        }
        handler.reply = Mock()
        if payload is None:
            handler.do_GET()
        else:
            handler.do_POST()
        handler.reply.assert_called_once()
        result, *codes = handler.reply.call_args.args
        assert (codes or [200]) == [status], result
        return result

    return request


def test_category_catalog_in_overview_and_get(server, call):
    catalog = load_category_catalog()
    assert server.workbench.overview()["category_catalog"] == catalog
    assert call("/api/categories") == catalog
    assert call("/api/workspace")["category_catalog"] == catalog
    assert "category_catalog" not in call("/api/workspace", headers={"Cookie": ""})


@pytest.mark.parametrize("selection", [None, {}, {"categories": []}, {"categories": ["  "]}])
def test_empty_selection_is_a_noop(server, selection):
    parsed = parse_task_with_metadata("本科", enabled=False)
    assert server.workbench.apply_product_categories(parsed.task, selection, metadata=parsed.metadata) is parsed.task
    assert anchors_complete(parsed.task, parsed.metadata)


@pytest.mark.parametrize(("options", "group", "category", "prefix"), [
    ({}, "hard_filters", "hard", "筛选类目："),
    ({"level": "soft"}, "soft_preferences", "preference", "偏好类目："),
])
def test_apply_categories_normalizes_and_anchors(server, options, group, category, prefix):
    parsed = parse_task_with_metadata("本科", enabled=False)
    selection = {"categories": ["美妆", "护肤", "服饰", "宠 物"], "weight": 8, **options}
    raw = "本科\n" + prefix + "美妆、护肤、服饰、宠 物"
    task = server.workbench.apply_product_categories(parsed.task, selection, metadata=parsed.metadata, raw_text=raw)
    assert getattr(task, group)[-1] == Criterion(
        "product_category", "has_any", ["美妆个护", "服饰鞋包", "宠物"], raw[3:], weight=8,
    )
    entry = parsed.metadata["criteria_sources"][-1]
    assert entry["category"] == category
    assert entry["sources"] == [{"source_text": raw[3:], "start": 3, "end": len(raw)}]
    assert anchors_complete(task, parsed.metadata)
    repeated = server.workbench.apply_product_categories(task, selection, metadata=parsed.metadata, raw_text=raw)
    assert repeated == task
    assert anchors_complete(repeated, parsed.metadata)


def test_repair_only_missing_category_anchor(server):
    raw = "本科，品类：护肤"
    parsed = parse_task_with_metadata(raw, enabled=False)
    degree, category = parsed.metadata["criteria_sources"]
    category.update(sources=[], needs_clarification=True)
    task = server.workbench.apply_product_categories(
        parsed.task, {"categories": ["美妆"], "weight": 6, "must_pass": True},
        metadata=parsed.metadata, raw_text=raw,
    )
    assert len(task.hard_filters) == 2
    assert task.hard_filters[1].weight == 6 and task.hard_filters[1].must_pass
    assert category["sources"] == [{"source_text": raw[3:], "start": 3, "end": len(raw)}]
    assert not category["needs_clarification"] and anchors_complete(task, parsed.metadata)
    degree["sources"] = []
    server.workbench.apply_product_categories(task, {"categories": ["美妆"]}, metadata=parsed.metadata, raw_text=raw)
    assert not anchors_complete(task, parsed.metadata)


def test_or_group_does_not_replace_independent_category(server):
    raw = "本科或美妆类目"
    parsed = parse_task_with_metadata(raw, enabled=False)
    task = server.workbench.apply_product_categories(
        parsed.task, {"categories": ["护肤"]}, metadata=parsed.metadata, raw_text=raw,
    )
    group, selected = task.hard_filters
    assert group.operator == "OR" and selected.value == ["美妆个护"]
    assert anchors_complete(task, parsed.metadata)


def test_brand_crud_and_sort_order(server, call):
    desk = server.workbench
    path = "/api/brand-categories"
    assert call(path) == {"version": "v1", "brands": [], "categories": list_category_names()}
    saved = call(path, {"brand": " Zeta ", "category": "护肤", "sub_category": "面膜", "note": "人工核对"})
    entry = saved["entry"]
    assert entry == {"brand": "Zeta", "category": "美妆个护", "sub_category": "面膜",
                     "source": "manual", "confidence": "high", "note": "人工核对"}
    assert saved["brands"] == [entry]
    first = desk.save_brand_category({"brand": "alpha", "category": "食品"})["entry"]
    assert call(path)["brands"] == [first, entry]
    updated = call(path, {"brand": "zeta", "category": "服装"})
    assert updated["brands"] == [first, updated["entry"]]
    assert brand_resolver.lookup_brand("Zeta", desk.brand_cache_path)["category"] == "服饰鞋包"
    assert call(path + "/delete", {"brand": " ZETA "}) == {"deleted": True, "brands": [first]}
    assert desk.remove_brand_category({"brand": "zeta"}) == {"deleted": False, "brands": [first]}
    assert desk.list_brand_categories()["brands"] == [first]


def test_brand_routes_validate_session_csrf_and_fields(server, call):
    path = "/api/brand-categories"
    payload = {"brand": "测试", "category": "母婴"}
    assert call(path, status=403, headers={"Cookie": ""})["error"]
    for url in (path, path + "/delete"):
        assert call(url, payload, status=403, headers={"Cookie": ""})["error"]
        assert call(url, payload, status=403, headers={"Origin": "https://example.invalid"})["error"]
        assert call(url, payload, status=400, headers={"X-Workbench": ""})["error"]
        assert call(url, {**payload, "brand": " "}, status=400)["error"]
    assert call(path, {"brand": "测试"}, status=400)["error"]
    assert not server.workbench.brand_cache_path.exists()


@pytest.mark.parametrize(("text", "level", "expected_raw"), [
    ("", "hard", "筛选类目：美妆、服饰"),
    ("  ", "soft", "偏好类目：美妆、服饰"),
    ("本科", "hard", "本科\n筛选类目：美妆、服饰"),
    ("本科", "soft", "本科\n偏好类目：美妆、服饰"),
    ("本科，品类：服装、护肤", "hard", "本科，品类：服装、护肤"),
    ("本科，偏好品类：服饰、护肤", "soft", "本科，偏好品类：服饰、护肤"),
])
def test_matrix_plan_preserves_selection_and_confirms_snapshot(server, call, text, level, expected_raw):
    desk = server.workbench
    job, = desk.snapshots.sync_jobs([{"text": "运营", "jobId": "ops"}])
    desk.save_job_policy({"job_id": job["job_id"], "decision_mode": "matrix"})
    selection = {"categories": ["美妆", "服饰"], "level": level, "must_pass": level == "hard", "weight": 8}
    unrelated = {"text": "英语", "weight": 2}
    result = call("/api/plan", {
        "job_id": job["job_id"], "tab": "b" * 32, "generation": 1, "request": text,
        "product_categories": selection, "core_weights": [{"text": "本科", "weight": 4}, unrelated],
        "bonus_weights": [unrelated],
    })
    assert not result["plan"]["blockers"]
    task = load_preview_task(result["task"])
    assert task.decision_mode == "matrix"
    assert anchors_complete(task, result["parsing_metadata"])
    if text.strip():
        assert task.hard_filters[0].field == "education_level" and task.hard_filters[0].weight == 4
    rule, = [item for item in task.hard_filters + task.soft_preferences if item.field == "product_category"]
    assert rule in (task.hard_filters if level == "hard" else task.soft_preferences)
    assert set(rule.value) == {"美妆个护", "服饰鞋包"}
    assert (rule.weight, rule.must_pass) == (8, level == "hard")

    snapshot = result["snapshot"]
    path = "/api/plans/" + snapshot["plan_id"]
    assert snapshot["task_hash"] == digest(result["task"])
    confirmed = call(path + "/confirm", {"task_hash": snapshot["task_hash"]})
    assert confirmed["snapshot"]["status"] == "confirmed"
    restored = call(path)
    assert restored["task"] == result["task"] and restored["source_text"] == expected_raw
    for entry in restored["parsing_metadata"]["criteria_sources"]:
        for span in entry["sources"]:
            assert expected_raw[span["start"]:span["end"]] == span["source_text"]


def test_plan_without_request_and_malformed_selection(server, call):
    server.workbench.state["published_jobs"] = ["运营"]
    payload = {"job": "运营", "product_categories": {"categories": ["护肤"]}}
    assert call("/api/plan", payload)["task"]["hard_filters"][0]["value"] == ["美妆个护"]
    assert call("/api/plan", {"job": "运营"}, status=400)["error"] == "request_required"
    for invalid in ({"categories": "护肤"}, {"weight": 11}, {"must_pass": "false"}, {"level": "unknown"}):
        call("/api/plan", {**payload, "product_categories": {"categories": ["美妆"], **invalid}}, status=400)


def test_plan_preserves_distinct_categories_and_owner(server, call):
    job, = server.workbench.snapshots.sync_jobs([{"text": "运营", "jobId": "ops"}])
    payload = {
        "job_id": job["job_id"], "tab": "c" * 32, "generation": 1,
        "request": "有美妆类目经验", "product_categories": {"categories": ["食品"], "level": "soft"},
    }
    result = call("/api/plan", payload)
    assert result["task"]["hard_filters"][0]["value"] == ["美妆个护"]
    assert result["task"]["soft_preferences"][0]["value"] == ["食品饮料"]
    assert not result["plan"]["blockers"]
    assert call("/api/plan", payload)["snapshot"] == result["snapshot"]
    path = "/api/plans/" + result["snapshot"]["plan_id"]
    assert call(path, headers={"Cookie": "workbench_owner=" + "d" * 32}, status=409)["error"]
    assert call(path)["source_text"] == "有美妆类目经验\n偏好类目：食品"

import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from boss_agent.chrome_debug import (
    ChromeDebugClient,
    build_advance_recommend_viewport_expression,
    build_capture_recommend_candidates_expression_v2,
)
from boss_agent.recommend_preview import run_recommend_preview
from boss_agent.task_parser import parse_recruitment_task
from test_browser_recruitment_preview import detail, write_mock_data


def test_virtual_lists_deduplicate_reordered_cards_and_stop_on_stagnation(tmp_path, monkeypatch):
    def viewport(*ids):
        return {"candidates": [{"candidateId": key, "cardIndex": index} for index, key in enumerate(ids)]}

    views = [viewport("a", "b"), viewport("b", "a", "c"), viewport("c", "b"), viewport("a", "c"), viewport("d")]
    write_mock_data(tmp_path, views[0]["candidates"], {
        key: detail(key, f"学历：本科\n模拟样本 {key}") for key in "abcd"
    })
    (tmp_path / "recommend_viewports.json").write_text(json.dumps(views), encoding="utf-8")
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    opened = Mock(wraps=client.open_recommend_candidate)
    monkeypatch.setattr(client, "open_recommend_candidate", opened)
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科，联系10人"))
    assert [call.args[0] for call in opened.call_args_list] == ["a", "b", "c"]
    assert result["summary"]["duplicate_cards_skipped"] == 6
    assert result["scrolls"] == 3 and result["stop_reason"] == "no_new_candidates"
    assert result["contact_preview"] == ["a", "b", "c"]
    assert result["summary"]["actual_successful_contacts"] == 0


def test_zero_scroll_limit_never_advances(tmp_path, monkeypatch):
    write_mock_data(tmp_path, [{"candidateId": "a"}], {"a": detail("a", "学历：本科")})
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    monkeypatch.setattr(client, "advance_recommend_viewport", Mock(side_effect=AssertionError("scroll")))
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"), max_scrolls=0)
    assert result["stop_reason"] == "scroll_limit_reached" and result["scrolls"] == 0


def test_challenge_prevents_job_switch_and_scroll(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    monkeypatch.setattr(client, "has_recommend_challenge", lambda _: True)
    monkeypatch.setattr(client, "switch_recommend_job_filter", Mock(side_effect=AssertionError("job switch")))
    monkeypatch.setattr(client, "advance_recommend_viewport", Mock(side_effect=AssertionError("scroll")))
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"))
    assert result["stop_reason"] == "page_challenge_detected"
    assert result["summary"]["checked"] == 0


def test_skips_viewed_cards_and_keeps_scrolling_past_eight_viewports_until_unread(tmp_path, monkeypatch):
    # 构造前 10 屏全为 BOSS 已读卡片、第 11 屏才出现 2 份未读简历的场景
    views = [
        {"candidates": [{"candidateId": f"v{index}", "cardIndex": 0, "viewed": True}]}
        for index in range(10)
    ]
    views.append({
        "candidates": [
            {"candidateId": "v9", "cardIndex": 0, "viewed": True},
            {"candidateId": "u1", "cardIndex": 1, "viewed": False},
            {"candidateId": "u2", "cardIndex": 2, "viewed": False},
        ]
    })
    write_mock_data(tmp_path, views[0]["candidates"], {
        "u1": detail("u1", "学历：本科\n未读候选人 u1"),
        "u2": detail("u2", "学历：本科\n未读候选人 u2"),
    })
    (tmp_path / "recommend_viewports.json").write_text(json.dumps(views), encoding="utf-8")
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    opened = Mock(wraps=client.open_recommend_candidate)
    monkeypatch.setattr(client, "open_recommend_candidate", opened)
    heartbeats = []
    result = run_recommend_preview(
        client,
        parse_recruitment_task("岗位：设计师，本科，最多检查2份简历"),
        progress=lambda **update: heartbeats.append(update),
    )
    assert [call.args[0] for call in opened.call_args_list] == ["u1", "u2"]
    assert result["scrolls"] == 10
    assert result["stop_reason"] == "check_limit_reached"
    assert result["summary"]["checked"] == 2
    assert result["summary"]["viewed_cards_skipped"] == 10
    assert result["visited_candidate_ids"] == ["u1", "u2"]
    assert sum(1 for item in heartbeats if item.get("phase") == "collect" and item.get("checked") == 0) >= 10


def test_all_viewed_cards_scroll_until_end_of_list(tmp_path, monkeypatch):
    views = [
        {"candidates": [{"candidateId": f"v{index}", "cardIndex": 0, "viewed": True}]}
        for index in range(3)
    ]
    write_mock_data(tmp_path, views[0]["candidates"], {})
    (tmp_path / "recommend_viewports.json").write_text(json.dumps(views), encoding="utf-8")
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    opened = Mock(side_effect=AssertionError("viewed card must not be opened"))
    monkeypatch.setattr(client, "open_recommend_candidate", opened)
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科，最多检查5份简历"))
    assert result["scrolls"] == 2
    assert result["stop_reason"] == "end_of_list"
    assert result["summary"]["checked"] == 0
    assert result["summary"]["viewed_cards_skipped"] == 3


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("minimize", [True, False])
def test_capture_recommend_expression_extracts_boss_viewed_state(minimize):
    expression = build_capture_recommend_candidates_expression_v2(max_count=10, minimize=minimize)
    script = f"""
const style = {{getComputedStyle: () => ({{display:'block', visibility:'visible'}}),
  innerHeight:800, innerWidth:1200}};
globalThis.window = style;
globalThis.location = {{href:'https://www.zhipin.com/web/chat/recommend'}};
const makeCard = (id, {{domViewed=false, vueViewed=false}} = {{}}) => ({{
  innerText:'候选人\\n计算机科学与技术本科，具有项目实践经历',
  classList:{{contains: cls => cls === 'has-viewed' && domViewed}},
  getAttribute:key => key === 'data-geekid' ? id : null,
  getBoundingClientRect:() => ({{width:100,height:100,top:0,bottom:100,left:0,right:100}}),
  matches:sel => sel === 'li.card-item',
  querySelector:sel => {{
    if (sel === '.has-viewed') return domViewed ? {{}} : null;
    if (sel === '.candidate-card-wrap') return vueViewed ? {{__vue__:{{geekInfo:{{viewed:true}}}}}} : null;
    if (sel.includes('.name')) return {{innerText:'候选人'}};
    return null;
  }},
  querySelectorAll:() => []
}});
globalThis.document = {{defaultView:style, documentElement:{{}}, querySelector:() => null,
  querySelectorAll:() => [
    makeCard('dom-viewed', {{domViewed:true}}),
    makeCard('vue-viewed', {{vueViewed:true}}),
    makeCard('unread')
  ]}};
console.log({expression});
"""
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    by_id = {item["candidateId"]: item for item in json.loads(result.stdout)["candidates"]}
    assert by_id["dom-viewed"].get("viewed") is True
    assert by_id["vue-viewed"].get("viewed") is True
    assert not by_id["unread"].get("viewed")


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("to_top,initial_top,expected_top", [(False, 100, 659), (True, 1200, 0)])
def test_advance_recommend_viewport_skips_body_and_scrolls_scrolling_element(to_top, initial_top, expected_top):
    expression = build_advance_recommend_viewport_expression(to_top=to_top)
    script = f"""
const html = {{
  tagName: 'HTML',
  scrollTop: {initial_top},
  clientHeight: 699,
  scrollHeight: 5449,
  contains: () => true
}};
// 模拟 Chrome 标准模式下 body 即使 overflowY=scroll，scrollTop 也恒为 0 且赋值无效
const body = {{
  tagName: 'BODY',
  innerText: '',
  clientHeight: 699,
  scrollHeight: 5449,
  parentElement: html,
  get scrollTop() {{ return 0; }},
  set scrollTop(_v) {{}}
}};
const wrap = {{
  tagName: 'DIV',
  clientHeight: 5449,
  scrollHeight: 5449,
  parentElement: body
}};
const card = {{
  parentElement: wrap,
  getClientRects: () => [{{width: 100, height: 100}}]
}};
globalThis.document = {{
  body,
  documentElement: html,
  scrollingElement: html,
  defaultView: {{
    getComputedStyle: el => ({{overflowY: el === body ? 'scroll' : 'visible'}})
  }},
  querySelector: () => null,
  querySelectorAll: () => [card]
}};
const out = JSON.parse({expression});
console.log(JSON.stringify({{out, htmlScrollTop: html.scrollTop}}));
"""
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    payload = json.loads(result.stdout)
    assert payload["out"] == {"advanced": True, "reason": ""}
    assert payload["htmlScrollTop"] == expected_top


def test_ranking_phase_emits_per_candidate_heartbeats(tmp_path):
    cards = [{"candidateId": "c1", "cardIndex": 0}, {"candidateId": "c2", "cardIndex": 1}]
    write_mock_data(tmp_path, cards, {
        "c1": detail("c1", "学历：本科\n工作经历：负责天猫运营"),
        "c2": detail("c2", "学历：本科\n工作经历：负责淘宝运营"),
    })
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    heartbeats = []
    resume_model = Mock(return_value=json.dumps({"education": [], "work": [], "decisions": []}))
    run_recommend_preview(
        client,
        parse_recruitment_task("岗位：运营，本科，最多检查2份简历"),
        resume_model=resume_model,
        progress=lambda **update: heartbeats.append(update),
    )
    ranking_candidates = [item.get("candidate") for item in heartbeats if item.get("phase") == "ranking" and item.get("candidate")]
    # 模型识别与排序评估两个循环均需按候选人刷新心跳
    assert ranking_candidates == ["c1", "c2", "c1", "c2"]


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
def test_advance_recommend_viewport_supports_overlay_and_short_list():
    overlay_expr = build_advance_recommend_viewport_expression(to_top=False)
    short_down_expr = build_advance_recommend_viewport_expression(to_top=False)
    short_top_expr = build_advance_recommend_viewport_expression(to_top=True)
    script = f"""
const html = {{ tagName: 'HTML', scrollTop: 0, clientHeight: 700, scrollHeight: 700, contains: () => true }};
const body = {{ tagName: 'BODY', innerText: '', parentElement: html, scrollTop: 0, clientHeight: 700, scrollHeight: 700 }};
const overlayWrap = {{ tagName: 'DIV', scrollTop: 0, clientHeight: 600, scrollHeight: 2400, parentElement: body }};
const cardInOverlay = {{ parentElement: overlayWrap, getClientRects: () => [{{width: 100, height: 100}}] }};
globalThis.document = {{
  body,
  documentElement: html,
  scrollingElement: html,
  defaultView: {{ getComputedStyle: el => ({{overflowY: el === overlayWrap ? 'overlay' : 'visible'}}) }},
  querySelector: () => null,
  querySelectorAll: () => [cardInOverlay]
}};
const overlayOut = JSON.parse({overlay_expr});
const overlayScrollTop = overlayWrap.scrollTop;

const shortWrap = {{ tagName: 'DIV', scrollTop: 0, clientHeight: 600, scrollHeight: 500, parentElement: body }};
const cardInShort = {{ parentElement: shortWrap, getClientRects: () => [{{width: 100, height: 100}}] }};
globalThis.document.defaultView = {{ getComputedStyle: el => ({{overflowY: el === shortWrap ? 'auto' : 'visible'}}) }};
globalThis.document.querySelectorAll = () => [cardInShort];
const shortDownOut = JSON.parse({short_down_expr});
const shortTopOut = JSON.parse({short_top_expr});

console.log(JSON.stringify({{overlayOut, overlayScrollTop, shortDownOut, shortTopOut}}));
"""
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    payload = json.loads(result.stdout)
    assert payload["overlayOut"] == {"advanced": True, "reason": ""}
    assert payload["overlayScrollTop"] == 480
    assert payload["shortDownOut"] == {"advanced": False, "reason": "end_of_list"}
    assert payload["shortTopOut"] == {"advanced": True, "reason": ""}


def test_preview_runs_llm_concurrently_during_collection_and_preserves_heartbeats(tmp_path):
    import threading
    import time

    cards = [{"candidateId": "c1", "cardIndex": 0}, {"candidateId": "c2", "cardIndex": 1}]
    write_mock_data(tmp_path, cards, {
        "c1": detail("c1", "学历：本科\n工作经历：负责天猫运营"),
        "c2": detail("c2", "学历：本科\n工作经历：负责淘宝运营"),
    })
    client = ChromeDebugClient("http://localhost:9222", tmp_path)

    first_llm_started = threading.Event()
    saw_overlap_on_second_open = False
    original_open = client.open_recommend_candidate

    def tracked_open(candidate_id, *args, **kwargs):
        nonlocal saw_overlap_on_second_open
        if candidate_id == "c2":
            saw_overlap_on_second_open = first_llm_started.wait(timeout=1.0)
        return original_open(candidate_id, *args, **kwargs)

    client.open_recommend_candidate = tracked_open

    def slow_model(payload):
        if "天猫运营" in str(payload.get("resume")):
            first_llm_started.set()
            time.sleep(0.05)
        return json.dumps({"education": [], "work": [], "decisions": []})

    heartbeats = []
    result = run_recommend_preview(
        client,
        parse_recruitment_task("岗位：运营，本科，最多检查2份简历"),
        resume_model=slow_model,
        progress=lambda **update: heartbeats.append(update),
    )

    assert saw_overlap_on_second_open is True
    assert result["summary"]["checked"] == 2
    ranking_candidates = [item.get("candidate") for item in heartbeats if item.get("phase") == "ranking" and item.get("candidate")]
    assert ranking_candidates == ["c1", "c2", "c1", "c2"]

    # 验证取消异常能中断并正确收尾后台线程池
    class RunCancelled(Exception):
        pass

    cancel_client = ChromeDebugClient("http://localhost:9222", tmp_path)
    def cancel_on_second(phase=None, checked=0, candidate=None, **kw):
        if phase == "collect" and candidate == "c2":
            raise RunCancelled("stopped")

    with pytest.raises(RunCancelled):
        run_recommend_preview(
            cancel_client,
            parse_recruitment_task("岗位：运营，本科，最多检查2份简历"),
            resume_model=lambda payload: json.dumps({"education": [], "work": [], "decisions": []}),
            progress=cancel_on_second,
        )


def test_collect_current_view_enforces_min_dwell_and_skips_redundant_close(monkeypatch):
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    events: list[str] = []
    sleeps: list[float] = []

    class TwoCardClient:
        mock_dir = None

        def capture_recommend_candidates(self, **kw):
            return {"candidates": [
                {"candidateId": "geek-1", "candidateName": "甲"},
                {"candidateId": "geek-2", "candidateName": "乙"},
            ]}

        def close_recommend_detail(self, url_contains):
            events.append("close")
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, **kw):
            events.append(f"open:{candidate_id}")
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains, *, expected_candidate_id=None, on_heartbeat=None):
            events.append(f"capture:{expected_candidate_id}")
            ocr = "甲 教育经历 示例大学 本科" if expected_candidate_id == "geek-1" else "乙 教育经历 另一大学 硕士"
            return {
                "detailOpen": True,
                "captureStatus": "ready",
                "detailCandidateId": expected_candidate_id,
                "fullDomText": "收藏\n转发\n打招呼",
                "ocrText": ocr,
            }

    monkeypatch.setenv("BOSS_AGENT_MIN_DETAIL_DWELL_MIN", "6.0")
    monkeypatch.setenv("BOSS_AGENT_MIN_DETAIL_DWELL_MAX", "6.0")
    monkeypatch.setenv("BOSS_AGENT_CANDIDATE_DELAY_MIN", "2.0")
    monkeypatch.setenv("BOSS_AGENT_CANDIDATE_DELAY_MAX", "2.0")
    monkeypatch.setattr("boss_agent.recommend_preview.time.monotonic", lambda: 100.0)
    monkeypatch.setattr(
        "boss_agent.recommend_preview.time.sleep",
        lambda seconds: (events.append(f"sleep:{seconds:.1f}"), sleeps.append(seconds)),
    )

    batch = CaptureBatch()
    _collect_current_view(
        TwoCardClient(),
        batch,
        budget=2,
        url_contains="/web/chat/recommend",
        job_id="job-1",
        delay=0,
    )

    # 第 2 人开头跳过重复 close，仅在开批前与每人结束各调用一次 close；且每人在关窗前补足 6s 最低驻留
    assert events == [
        "close",
        "open:geek-1",
        "capture:geek-1",
        "sleep:6.0",
        "close",
        "sleep:2.0",
        "open:geek-2",
        "capture:geek-2",
        "sleep:6.0",
        "close",
        "sleep:2.0",
    ]
    assert len(batch.observed) == 2
    assert sleeps == [6.0, 2.0, 6.0, 2.0]


def test_preview_reports_stage_and_current_index(tmp_path):
    cards = [{"candidateId": "c1", "cardIndex": 0}, {"candidateId": "c2", "cardIndex": 1}]
    write_mock_data(tmp_path, cards, {
        "c1": detail("c1", "学历：本科\n工作经历：负责天猫运营"),
        "c2": detail("c2", "学历：本科\n工作经历：负责淘宝运营"),
    })
    client = ChromeDebugClient("http://localhost:9222", tmp_path)
    updates = []
    run_recommend_preview(
        client,
        parse_recruitment_task("岗位：运营，本科，最多检查2份简历"),
        progress=lambda **update: updates.append(update),
    )
    collect_stages = [(u.get("candidate"), u.get("stage"), u.get("current"), u.get("checked"))
                      for u in updates if u.get("phase") == "collect"]
    assert ("c1", "opening", 1, 0) in collect_stages
    assert ("c1", "reading", 1, 0) in collect_stages
    assert ("c1", "waiting", None, 1) in collect_stages
    assert ("c2", "opening", 2, 1) in collect_stages
    assert ("c2", "reading", 2, 1) in collect_stages
    assert ("c2", "waiting", None, 2) in collect_stages
    ranking_updates = [u for u in updates if u.get("phase") == "ranking"]
    assert ranking_updates
    assert all(u.get("stage") == "evaluating" and u.get("current") is None for u in ranking_updates)

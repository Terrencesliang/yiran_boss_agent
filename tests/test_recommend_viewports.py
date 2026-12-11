import json
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from boss_agent.chrome_debug import ChromeDebugClient, build_capture_recommend_candidates_expression_v2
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

import json
import shutil
import subprocess
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from boss_agent.candidate_adapter import adapt_recommend_candidate
from boss_agent.chrome_debug import (
    ChromeDebugClient,
    build_capture_recommend_candidates_expression_v2,
    build_clear_recommend_major_filter_expression,
    build_recommend_filter_check_expression,
    build_recommend_filter_tags_expression,
    build_verified_recommend_detail_expression,
)
from boss_agent.cli import main
from boss_agent.job_profile import load_job_profile
from boss_agent.recommend_preview import run_recommend_preview
from boss_agent.task_parser import parse_recruitment_task
from test_generic_recruitment import CASES, semantic_judge


def detail(key, text, **extra):
    return {"detailCandidateId": key, "detailOpen": True, "captureStatus": "ready",
            "fullDomText": text, "canvasExpected": False, **extra}


def write_mock_data(folder, cards, records):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "recommend_candidates.json").write_text(
        json.dumps({"candidates": cards, "url": "mock://recommend"}), encoding="utf-8",
    )
    (folder / "candidate_resumes.json").write_text(json.dumps(records), encoding="utf-8")


def write_batch_fixture(folder):
    cards, records = [], {}
    for i in range(1, 31):
        key = f"mock-{i:02}"
        cards.append({"candidateId": key, "cardIndex": i, "candidateName": f"模拟人{i:02}"})
        text = f"模拟样本 {i:02}\n"
        if i <= 12:
            text += "学历：全日制本科\n" + ("工具：Figma" if i % 3 == 0 else "工具：Excel")
        elif i <= 21:
            text += "学历：全日制大专\n工具：Figma"
        elif i <= 25:
            text += "学历：本科\n工具：Figma"
        else:
            text += "学历：全日制本科\n工具：Figma"
        records[key] = detail(key, text)
    records["mock-26"]["canvasExpected"] = True
    records["mock-27"]["detailCandidateId"] = "mock-26"
    records["mock-28"]["captureStatus"] = "detail_loading"
    del records["mock-29"]
    records["mock-30"]["fullDomText"] = records["mock-26"]["fullDomText"]
    # Keep all four capture failures without tripping the separate three-failure circuit breaker.
    cards.insert(23, cards.pop(26))
    cards.insert(24, cards.pop(27))
    cards.insert(1, dict(cards[0], cardIndex=99))
    write_mock_data(folder, cards, records)


def dom_semantic_judge(rule, sources):
    outcome = json.loads(semantic_judge(rule, {"resume": sources["dom"]}))
    for evidence in outcome["evidence"]:
        evidence["source"] = "dom"
    return json.dumps(outcome)


def adapt(record):
    return adapt_recommend_candidate(
        {"candidateId": "geek-1", "candidateName": "样本姓名", "age": 30, "cardIndex": 1},
        {"opened": True, "candidateId": "geek-1"}, record, job_id="job-native-1",
    )


def test_adapter_preserves_full_text_sections_and_masks_private_fields():
    text = ("简介填充" * 1600 + "\n姓名：样本姓名\n电话：13812345678\n"
            "教育经历\n学历：本科\n工作经历\n工作经验：3年\n项目经历\n交付产品")
    row = adapt(detail("geek-1", text, rawTextPreview="old truncated preview",
                       ocrText="学习形式：全日制\n专业：产品设计", ocrStatus="ok"))
    assert row.candidate_id == "geek-1" and row.job_id == "job-native-1"
    assert row.card_data == {"candidate_id": "geek-1", "candidate_name": "样本姓名"}
    assert row.capture_status == "complete"
    assert "学历：本科" in row.education[0]["text"]
    assert row.education[0]["start"] > 6000
    assert "工作经验：3年" in row.work_experiences[0]["text"]
    assert "交付产品" in row.project_experiences[0]["text"]
    assert row.evidence_sources["ocr"].startswith("学习形式")
    assert "old truncated preview" not in row.resume_text
    assert "13812345678" not in row.resume_text and "样本姓名" not in row.resume_text


@pytest.mark.parametrize(("record", "message"), [
    (detail("other-id", "学历：本科"), "detail_identity_mismatch"),
    ({**detail("geek-1", "学历：本科"), "captureStatus": "detail_loading"}, "detail_not_ready"),
    (detail("geek-1", ""), "resume_evidence_missing"),
])
def test_adapter_blocks_invalid_detail(record, message):
    with pytest.raises(ValueError, match=message):
        adapt(record)


def test_adapter_rejects_index_only_and_unverified_open():
    with pytest.raises(ValueError, match="candidate_id_required"):
        adapt_recommend_candidate({"cardIndex": 1}, {}, {})
    with pytest.raises(ValueError, match="card_open_failed"):
        adapt_recommend_candidate({"candidateId": "x"}, {"opened": True, "candidateId": "y"}, {})


@pytest.mark.parametrize(("record", "warning"), [
    (detail("geek-1", "", ocrText="项目经历：完整可用的离线练习", ocrStatus="ok"), "dom_text_missing"),
    (detail("geek-1", "学历：本科", ocrStatus="canvas_not_found"), "ocr_missing_or_low_quality"),
    (detail("geek-1", "学历：本科", ocrText="???", ocrStatus="ok"), "ocr_missing_or_low_quality"),
    (detail("geek-1", "", rawTextPreview="学历：本科"), "dom_preview_only"),
    (detail("geek-1", "学历：本科", domTruncated=True), "dom_text_truncated"),
    (detail("geek-1", "学历：本科", ocrText="教育经历：完整项目资料", ocrStatus="ok", ocrTruncated=True),
     "ocr_capture_truncated"),
])
def test_incomplete_sources_are_explicit(record, warning):
    row = adapt(record)
    assert row.capture_status == "partial"
    assert warning in row.capture_warnings


@pytest.mark.parametrize(("job", "query", "resume", "_field", "_pref"), CASES)
def test_five_jobs_use_the_same_browser_adapter(tmp_path, job, query, resume, _field, _pref):
    cards, records = [], {}
    for index, (other_job, _, other_resume, _, _) in enumerate(CASES):
        key = f"geek-{index}"
        cards.append({"candidateId": key, "cardIndex": index})
        records[key] = detail(key, other_resume)
    write_mock_data(tmp_path, cards, records)
    task = parse_recruitment_task(f"岗位：{job}，{query}")
    result = run_recommend_preview(ChromeDebugClient("http://127.0.0.1:9222", tmp_path), task, judge=dom_semantic_judge)
    index = next(i for i, case in enumerate(CASES) if case[0] == job)
    assert [(row["candidate_id"], row["score"]) for row in result["ranked_candidates"]] == [(f"geek-{index}", 100)]
    assert result["summary"]["checked"] == 5
    assert result["summary"]["actual_successful_contacts"] == 0


def test_conflicting_source_evidence_and_profile_addition(tmp_path):
    cards = [{"candidateId": "geek-1"}, {"candidateId": "geek-2"}]
    records = {
        "geek-1": detail("geek-1", "学历：本科\n工具：Figma、Sketch", ocrText="学历：大专\n工作经验：3年", ocrStatus="ok"),
        "geek-2": detail("geek-2", "学历：本科\n工具：Figma\n记录：另一个样本"),
    }
    write_mock_data(tmp_path, cards, records)
    task = parse_recruitment_task("岗位：设计师，本科，工具：Figma")
    profile = load_job_profile({"name": "设计师", "requirements": [
        {"field": "tools", "operator": "equals", "value": "Sketch", "source": "明确选用的岗位配置"}
    ]})
    result = run_recommend_preview(ChromeDebugClient("http://127.0.0.1:9222", tmp_path), task, profile=profile)
    assert result["page_filters"] == {"学历": "本科"}
    assert not result["ranked_candidates"]
    first, second = result["review_candidates"]
    assert first["hard_filters"][1]["status"] == "UNKNOWN"
    assert {item["source"] for item in first["hard_filters"][1]["evidence"]} == {"dom", "ocr"}
    assert second["hard_filters"][0]["status"] == "UNKNOWN"
    assert second["hard_filters"][2]["status"] == "PASS"


def test_30_candidate_cli_end_to_end(tmp_path, capsys, monkeypatch):
    write_batch_fixture(tmp_path)
    for method in ("greet_candidate", "click_recommend_card_greet", "click_recommend_detail_greet", "list_pages"):
        monkeypatch.setattr(ChromeDebugClient, method, Mock(side_effect=AssertionError("unexpected live operation")))
    report = tmp_path / "report.json"
    request = "岗位：UI 设计师，全日制本科，工具：Figma优先，联系10人"
    # This ranking scenario explicitly scores preferences without making them mandatory.
    task = parse_recruitment_task(request).to_dict()
    task["decision_mode"] = "strict_core"
    task_file = tmp_path / "strict-core.json"
    task_file.write_text(json.dumps(task), encoding="utf-8")
    args = ["action", "screen-recommend-detail", "--task-file", str(task_file), "--mock-dir", str(tmp_path),
            "--report-path", str(report), "--max-checks", "30"]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == json.loads(report.read_text(encoding="utf-8"))
    assert result["data_source"] == "simulated_browser"
    assert result["task"]["decision_mode"] == "strict_core"
    assert result["summary"] == {
        "checked": 30, "qualified": 12, "unqualified": 9, "needs_review": 5, "target_contact_count": 10,
        "capture_failed": 4, "recommended_contacts": 10, "actual_successful_contacts": 0,
        "duplicate_cards_skipped": 1,
    }
    assert result["contact_preview"] == [f"mock-{index:02}" for index in (3, 6, 9, 12, 1, 2, 4, 5, 7, 8)]
    assert [row["rank"] for row in result["ranked_candidates"]] == list(range(1, 13))
    assert [row["score"] for row in result["ranked_candidates"]] == [100] * 4 + [0] * 8
    assert result["review_candidates"][-1]["review_reason"] == "capture_incomplete"
    assert result["capture_failed_candidates"][-1]["reason"] == "repeated_detail_content_identity_unverified"
    assert "contact" not in {step["id"] for step in result["plan"]["steps"]}


def test_plan_file_and_explicit_profile_round_trip(tmp_path, capsys):
    request = "岗位：设计师，本科，工具：Figma优先"
    assert main(["plan-recruitment", "--request", request]) == 0
    plan_output = capsys.readouterr().out
    task_file = tmp_path / "task.json"
    task_file.write_text(plan_output, encoding="utf-8")
    profile = tmp_path / "profile.json"
    profile.write_text(json.dumps({"name": "设计师", "description": "设计", "templates": {"初筛": {}}}), encoding="utf-8")
    write_mock_data(tmp_path, [{"candidateId": "one"}], {
        "one": detail("one", "教育经历\n" + "说明" * 3100 + "\n学历：本科\n工具：Figma")
    })
    assert main(["action", "screen-recommend-detail", "--task-file", str(task_file), "--job-profile", str(profile),
                 "--template", "初筛", "--mock-dir", str(tmp_path), "--report-path", str(tmp_path / "out.json")]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["original_request"] == request and len(result["profile_version"]) == 64
    assert result["ranked_candidates"][0]["score"] == 100
    assert result["ranked_candidates"][0]["hard_filters"][0]["evidence"][0]["start"] > 6000


@pytest.mark.parametrize("query", ["本科", "岗位：设计师，本科，未知限制"])
def test_blockers_precede_browser_operations(query, tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    pin = Mock(side_effect=AssertionError("browser touched"))
    monkeypatch.setattr(client, "pin_recommend_page", pin)
    with pytest.raises(ValueError):
        run_recommend_preview(client, parse_recruitment_task(query))
    pin.assert_not_called()


def test_live_preview_requires_explicit_opt_in(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "pin_recommend_page", Mock(side_effect=AssertionError("browser touched")))
    with pytest.raises(ValueError, match="live_preview_requires_explicit_authorization"):
        run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"))


def test_strict_open_does_not_use_coordinate_fallback(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    # 跳过真实等待，加速离线单测
    monkeypatch.setattr("boss_agent.chrome_debug.time.sleep", lambda _: None)
    # 模拟定位成功但弹窗未能打开的场景
    def simulate(_, expression, **kwargs):
        if "const strict" in expression:
            assert "const strict = true" in expression
            assert "matches.length === 1" in expression
            assert "actualId !==" in expression
            assert ".click()" not in expression.replace("toggle.click();", "", 1)
            return {
                "located": True,
                "candidateId": "id",
                "point": {"x": 120, "y": 180, "width": 80, "height": 40},
            }
        return {"detailOpen": False}
    monkeypatch.setattr(client, "_evaluate_json", simulate)
    # 校验改为走拟人点击且不会退回旧的 _dispatch_mouse_click 兜底
    human_click = Mock(return_value={"x": 120.0, "y": 180.0})
    monkeypatch.setattr(client, "_dispatch_human_mouse_click", human_click)
    monkeypatch.setattr(client, "_dispatch_mouse_click", Mock(side_effect=AssertionError("coordinate fallback")))
    assert client.open_recommend_candidate("id", strict_identity=True)["opened"] is False
    human_click.assert_called_once_with("mock", 120.0, 180.0, width=80.0, height=40.0)


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
def test_verified_dom_expression_reads_full_visible_owned_detail():
    expression = build_verified_recommend_detail_expression()
    script = """
const style = {getComputedStyle: () => ({visibility: 'visible'})};
const ownerDocument = {defaultView: style};
const owner = {getClientRects: () => [1], ownerDocument, getAttribute: name => name === 'data-geekid' ? 'stable' : null};
const el = {getClientRects: () => [1], ownerDocument, innerText: 'x'.repeat(6500) + '\\n学历：本科',
  closest: () => owner, contains: () => false, querySelectorAll: () => []};
globalThis.document = {querySelector: () => null, querySelectorAll: selector => selector.includes('iframe') ? [] : [el]};
""" + f"console.log({expression});"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert data["detailCandidateId"] == "stable"
    assert data["captureStatus"] == "ready"
    assert data["fullDomText"].endswith("学历：本科") and len(data["fullDomText"]) > 6500


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("minimize", [False, True])
@pytest.mark.parametrize("nested_identity", [False, True])
def test_candidate_capture_handles_minimized_cards_without_preview_text(minimize, nested_identity):
    expression = build_capture_recommend_candidates_expression_v2(5, minimize=minimize)
    script = """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
globalThis.location = {href:'https://www.zhipin.com/web/chat/recommend'};
const makeCard = (id, isGuide=false) => ({
  innerText:'候选人\\n计算机科学与技术本科，具有项目实践经历',
  getAttribute:key => !nestedIdentity && key === 'data-geekid' ? id : null,
  getBoundingClientRect:() => ({width:100,height:100,top:0,bottom:100,left:0,right:100}),
  matches:() => true,
  querySelector:selector => selector === '.anonymous-geek-guide-card' && isGuide ? {} :
    selector.includes('.name') ? {innerText:'候选人'} : null,
  querySelectorAll:selector => nestedIdentity && selector === '[data-geekid], [data-geek-id]'
    ? [{getAttribute:key => key === 'data-geekid' ? id : null}] : []
});
globalThis.document = {defaultView:style, documentElement:{}, querySelector:() => null,
  querySelectorAll:() => [makeCard('stable-a'),makeCard(null,true),makeCard('stable-b')]};
"""
    script = f"const nestedIdentity = {json.dumps(nested_identity)};\n" + script + f"console.log({expression});"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert [item["candidateId"] for item in data["candidates"]] == ["stable-a", "stable-b"]
    if minimize:
        assert all(set(item) == {"candidateId", "candidateName"} for item in data["candidates"])

@pytest.mark.parametrize("failure", ["reset", "apply", "city", "final", "city_check", None])
def test_reset_apply_and_verify_before_capture(tmp_path, monkeypatch, failure):
    write_mock_data(tmp_path, [{"candidateId": "a", "candidateName": "示例"}],
                    {"a": detail("a", "学历：本科\n工作经验：3年")})
    client = ChromeDebugClient("http://localhost", tmp_path)
    task = replace(parse_recruitment_task("岗位：设计师，本科"), boss_page_filters={
        "活跃度": "今日活跃", "仅推荐期望城市为本城市的牛人": "是"})
    calls = []

    def city(url, enabled, *, verify_only=False):
        assert enabled
        stage = "city_check" if verify_only else "city"
        calls.append(stage)
        return stage != failure

    monkeypatch.setattr(client, "sync_recommend_city", city)

    def check(url, expected, *, reset=False):
        stage = "reset" if reset else "final"
        calls.append(stage)
        if reset:
            assert expected == {}
        else:
            assert expected["活跃度"] == "今日活跃"
        return {"verified": stage != failure}

    def apply(**kwargs):
        calls.append("apply")
        assert "仅推荐期望城市为本城市的牛人" not in kwargs["filters"]
        assert kwargs["filters"]["活跃度"] == "今日活跃"
        return {"filterVerificationPassed": failure != "apply"}

    capture = Mock(wraps=client.capture_recommend_candidates)
    monkeypatch.setattr(client, "wait_for_recommend_results_stable", lambda *_: {"stable": True})
    monkeypatch.setattr(client, "check_recommend_filters", check)
    monkeypatch.setattr(client, "apply_recommend_filters", apply)
    monkeypatch.setattr(client, "capture_recommend_candidates", capture)
    result = run_recommend_preview(client, task, default_max_checks=1)
    stages = ["reset", "apply", "city", "final", "city_check"]
    assert calls == (stages[:stages.index(failure)+1] if failure else stages)
    assert capture.called is (failure is None)
    assert result["summary"]["checked"] == (0 if failure else 1)


@pytest.mark.parametrize("selected,closed,verified", [
    ({"学历要求": ["本科"]}, True, True),
    ({"学历要求": ["本科"], "专业": ["计算机类"]}, True, False),
    ({}, True, False), (None, True, False), ({"学历要求": ["本科"]}, False, False),
])
def test_filter_readback_requires_exact_match(monkeypatch, selected, closed, verified):
    client = ChromeDebugClient("http://localhost")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    monkeypatch.setattr(client, "_evaluate_json", lambda *a, **k: {"selected": selected, "closed": closed})
    assert client.check_recommend_filters("/recommend", {"学历": "本科"})["verified"] is verified


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("label,accepted", [
    ("筛选", True), ("筛选·4", True), ("筛选 · 12", True), ("筛选设置", False),
])
def test_recommend_filter_toggle_with_active_count(label, accepted):
    script = r"""
let opened=false, clicks=0;
const visible={getClientRects:()=>[1],closest:()=>null};
const toggle={...visible,querySelector:()=>({innerText:label}),
  classList:{contains:()=>opened},click:()=>{opened=!opened;clicks++}};
const groups=['年龄','活跃度[单选]','院校','专业','学历要求','经验要求','薪资待遇','求职状态'].map(name=>({
  ...visible,innerText:name,querySelectorAll:()=>[{...visible,innerText:({
    '活跃度[单选]':'本月活跃','院校':'双一流院校','学历要求':'本科'
  })[name]||'不限'}]
}));
const panel={...visible,parentElement:{__vue__:{checkedFilters:{age:[22,28]}}},
  querySelector:s=>s==='.filter-item'?groups[0]:null,querySelectorAll:()=>groups};
globalThis.document={defaultView:{getComputedStyle:()=>({visibility:'visible'})},
  querySelector:()=>null,querySelectorAll:s=>s.endsWith('.filter-label-wrap')?[toggle]:opened?[panel]:[]};
globalThis.setTimeout=callback=>callback();
"""
    expression = build_recommend_filter_check_expression(False)
    script += f"const label={json.dumps(label)};({expression}).then(result=>console.log(JSON.stringify([result,clicks])));"
    result, clicks = json.loads(subprocess.run(["node"], input=script, encoding="utf-8",
                                              capture_output=True, check=True).stdout)
    assert result["closed"] is accepted
    assert clicks == (2 if accepted else 0)
    if accepted:
        assert result["selected"] == {"年龄": ["22-28"], "活跃度": ["本月活跃"],
                                      "院校": ["双一流院校"], "学历要求": ["本科"]}


def test_detected_prior_page_filters_stop_collection(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    monkeypatch.setattr(client, "has_recommend_filter_tags", lambda *_: True)
    monkeypatch.setattr(client, "capture_recommend_candidates", Mock(side_effect=AssertionError("unrequested filters")))
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"))
    assert result["stop_reason"] == "existing_page_filters_require_reset"
    assert result["summary"]["checked"] == 0


def test_major_only_page_filter_is_not_blocking_but_other_tags_still_are():
    """只剩「专业」标签时交给清理逻辑处理；有其它筛选标签时仍要求用户先重置。"""
    expression = build_recommend_filter_tags_expression()
    script = """
const frame = { contentDocument: null };
const makeTag = (label) => ({innerText: label, getClientRects: () => [1]});
const tags = TAGS;
const doc = {
  defaultView: null,
  querySelector: () => frame,
  querySelectorAll: () => tags.map(makeTag)
};
globalThis.document = doc;
""" + f"console.log({expression});"
    for labels, expected in (
        (["专业: 计算机类", "只看第一学历"], None),
        (["专业: 计算机类"], {"major": True, "blocking": False, "active": False}),
        (["学历要求: 本科"], {"major": False, "blocking": True, "active": True}),
        ([], {"major": False, "blocking": False, "active": False}),
    ):
        script_case = "const TAGS = " + json.dumps(labels, ensure_ascii=False) + ";\n" + script
        result = subprocess.run(["node"], input=script_case, encoding="utf-8", capture_output=True, check=True)
        data = json.loads(result.stdout)
        if expected is None:
            assert data["blocking"] is True and data["active"] is True
        else:
            assert data["major"] is expected["major"]
            assert data["blocking"] is expected["blocking"]
            assert data["active"] is expected["active"]


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
def test_clear_major_filter_expression_removes_leftover_majors():
    """清空表达式：删到只剩 1 项 -> 点「不限」-> 返回 cleared=True，并保留 selectedBefore。"""
    expression = build_clear_recommend_major_filter_expression()
    script = """
globalThis.__resetTried = 0;
const gcs = () => ({display: 'block', visibility: 'visible'});
const rect = {left: 0, top: 0, width: 60, height: 24, right: 60, bottom: 24};
let majorSelected = ['计算机类', '电子信息类'];
let dialogOpen = false;
let resetTried = 0;

const evtTarget = (extra) => Object.assign({
  getClientRects: () => [1],
  getBoundingClientRect: () => rect,
  getAttribute: () => null,
  className: '',
  dispatchEvent: () => {},
  click: () => {}
}, extra);

const closeBtn = (name) => evtTarget({click: () => { majorSelected = majorSelected.filter((x) => x !== name); }});
const dialog = evtTarget({
  innerText: '选择专业',
  className: 'filter-subject-dialog',
  querySelectorAll: (sel) => {
    if (sel === '.major-select-item') {
      return majorSelected.map((name) => evtTarget({
        innerText: name,
        querySelector: (s) => s === '.iboss-close' ? closeBtn(name) : null
      }));
    }
    if (sel === '.major-footer-btns button') {
      return [evtTarget({innerText: '确定', disabled: false, click: () => { dialogOpen = false; }})];
    }
    return [];
  }
});
const resetOption = evtTarget({
  innerText: '不限',
  closest: () => resetOption,
  click: () => { globalThis.__resetTried += 1; majorSelected = []; }
});
const selectedNodes = () => majorSelected.map((name) => evtTarget({
  innerText: name,
  className: 'active',
  closest: () => evtTarget({innerText: name})
}));
const majorGroup = evtTarget({
  innerText: '专业',
  className: 'filter-item',
  querySelector: (sel) => {
    if (sel.includes('.name') || sel.includes('.filter-name') || sel.includes('.label')) {
      return evtTarget({innerText: '专业'});
    }
    if (sel.includes('.operate-btn.major')) {
      return evtTarget({innerText: '选择专业', click: () => { dialogOpen = true; }});
    }
    return null;
  },
  querySelectorAll: (sel) => {
    if (sel.includes('.selected')) return selectedNodes();
    if (sel.includes('.option, .default, .operate-btn')) return [resetOption];
    return [];
  }
});
const panel = evtTarget({querySelector: () => null, querySelectorAll: () => []});
const doc = {
  querySelector: (sel) => sel.includes('iframe') ? null : sel.includes('.filter-panel') ? panel : null,
  querySelectorAll: (sel) => {
    if (sel.includes('.filter-subject-dialog')) return dialogOpen ? [dialog] : [];
    if (sel.includes('filter-item')) return [majorGroup];
    return [];
  },
  defaultView: {
    getComputedStyle: gcs,
    MouseEvent: class { constructor(type, init) { this.type = type; Object.assign(this, init); } }
  }
};
globalThis.window = doc.defaultView;
globalThis.document = doc;
""" + f"Promise.resolve({expression}).then((res) => console.log(JSON.stringify({{result: JSON.parse(res), resetTried: globalThis.__resetTried}})));"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    payload = json.loads(result.stdout)
    data = payload["result"]
    assert payload["resetTried"] == 1
    assert data["cleared"] is True
    assert data["selectedBefore"] == ["计算机类", "电子信息类"]
    assert data["remaining"] == []


def test_page_without_declared_major_filter_clears_leftover_major_before_collecting(tmp_path, monkeypatch):
    """工作台没选专业 -> 即使页面残留计算机类，也应先清理再采集，而不是直接停。"""
    cards = [{"candidateId": "geek-1", "candidateName": "候选人"}]
    records = {"geek-1": detail("geek-1", "学历：本科\n工作经验：3年")}
    write_mock_data(tmp_path, cards, records)
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    calls = []
    monkeypatch.setattr(client, "has_recommend_filter_tags", lambda *_: False)
    def check(url_contains, expected, *, reset=False):
        calls.append((reset, expected))
        return {"verified": True, "before": {"专业": ["计算机类"]}}
    monkeypatch.setattr(client, "check_recommend_filters", check)
    task = parse_recruitment_task("岗位：设计师，本科")
    result = run_recommend_preview(client, task, default_max_checks=1)
    assert calls == [(True, {}), (False, result["page_filters"])]
    assert result["page_filter_checks"] == {"reset": True, "final": True, "city": True}
    assert result["stop_reason"] != "existing_page_filters_require_reset"
    assert result["cleared_page_filters"] == [{"key": "专业", "cleared": True, "selectedBefore": ["计算机类"], "remaining": []}]


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
def test_candidate_capture_filters_quick_top_and_unknown_cards_without_identity():
    expression = build_capture_recommend_candidates_expression_v2(10, minimize=True)
    script = """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
globalThis.location = {href:'https://www.zhipin.com/web/chat/recommend'};
const makeCard = (id, cls='') => ({
  innerText:'候选人\\n本科，电商运营经验丰富，熟悉天猫平台推广与店铺增长',
  classList:{contains:name => name === cls},
  getAttribute:key => key === 'data-geekid' ? id : null,
  getBoundingClientRect:() => ({width:100,height:100,top:0,bottom:100,left:0,right:100}),
  matches:() => true,
  closest:() => null,
  querySelector:selector => selector === '.' + cls ? {} :
    selector.includes('.name') ? {innerText:'候选人'} : null,
  querySelectorAll:() => []
});
globalThis.document = {defaultView:style, documentElement:{}, querySelector:() => null,
  querySelectorAll:() => [
    makeCard('real-1'),
    makeCard(null, 'quick-top-item'),
    makeCard(null, 'anonymous-geek-guide-card'),
    makeCard(null, 'future-ad-card'),
    makeCard('real-2')
  ]};
""" + f"console.log({expression});"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert [item["candidateId"] for item in data["candidates"]] == ["real-1", "real-2"]
    assert data["skippedWithoutIdentity"] == 1
    assert data["identityUnavailable"] is False


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
def test_candidate_capture_flags_identity_unavailable_when_all_cards_lack_geekid():
    expression = build_capture_recommend_candidates_expression_v2(10, minimize=True)
    script = """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
globalThis.location = {href:'https://www.zhipin.com/web/chat/recommend'};
const makeCard = () => ({
  innerText:'候选人\\n本科，电商运营经验丰富，熟悉天猫平台推广与店铺增长',
  classList:{contains:() => false},
  getAttribute:() => null,
  getBoundingClientRect:() => ({width:100,height:100,top:0,bottom:100,left:0,right:100}),
  matches:() => true,
  closest:() => null,
  querySelector:selector => selector.includes('.name') ? {innerText:'候选人'} : null,
  querySelectorAll:() => []
});
globalThis.document = {defaultView:style, documentElement:{}, querySelector:() => null,
  querySelectorAll:() => [makeCard(), makeCard()]};
""" + f"console.log({expression});"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert data["candidates"] == []
    assert data["skippedWithoutIdentity"] == 2
    assert data["identityUnavailable"] is True


def test_identity_unavailable_stops_preview_without_silent_skip(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    monkeypatch.setattr(client, "capture_recommend_candidates", lambda **_: {
        "candidates": [], "count": 0, "skippedWithoutIdentity": 3, "identityUnavailable": True,
    })
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"))
    assert result["stop_reason"] == "recommend_card_identity_unavailable"
    assert result["summary"]["checked"] == 0


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("interrupted", [False, True])
def test_locate_recommend_candidate_waits_for_smooth_scroll_to_settle(interrupted):
    from boss_agent.chrome_debug import build_locate_recommend_candidate_expression
    expression = build_locate_recommend_candidate_expression(json.dumps("geek-slow"), strict_identity=True)
    script = "const interrupted = " + json.dumps(interrupted) + ";\n" + """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
let top = 1200;
const card = {
  isConnected: true,
  innerText: '候选人\\n本科，电商运营经验丰富，熟悉天猫平台推广与店铺增长',
  classList: {contains: () => false},
  getAttribute: key => key === 'data-geekid' ? 'geek-slow' : null,
  getBoundingClientRect: () => ({width:600, height:160, top, bottom:top + 160, left:40, right:640}),
  matches: sel => sel === 'li.card-item',
  closest: () => null,
  contains: () => true,
  querySelector: () => null,
  querySelectorAll: () => [],
  scrollIntoView: ({behavior}) => {
    if (interrupted) {
      if (behavior === 'instant') top = 320;
      return;
    }
    setTimeout(() => { top = 700; }, 120);
    setTimeout(() => { top = 320; }, 380);
  }
};
globalThis.document = {
  defaultView: style,
  documentElement: {clientHeight: 800, clientWidth: 1200},
  querySelector: () => null,
  querySelectorAll: sel => sel.includes('li.card-item') ? [card] : [],
  elementFromPoint: () => card
};
""" + f"Promise.resolve({expression}).then(res => console.log(res));"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert data["located"] is True
    assert data["candidateId"] == "geek-slow"
    assert data["point"]["y"] == 400



@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("overlay", ["none", "filter", "other", "replaced"])
def test_locate_candidate_with_nested_card_nodes_picks_outer_li(overlay):
    """新版推荐页同一候选人同时命中 li.card-item 与 .candidate-card-wrap 两个节点时，
    严格定位必须只保留外层 li，而不是因为「匹配到 2 个」返回 not_found。"""
    from boss_agent.chrome_debug import build_locate_recommend_candidate_expression
    expression = build_locate_recommend_candidate_expression(json.dumps("620513716314ac7c0HR72t-6E1RT"), 0, strict_identity=True)
    script = """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
const make = (tag) => {
  const node = {
    isConnected: true,
    innerText: '候选人\\n本科，电商运营经验丰富，熟悉天猫平台推广与店铺增长',
    classList: {contains: () => false},
    getAttribute: key => key === 'data-geekid' ? '620513716314ac7c0HR72t-6E1RT' : null,
    getBoundingClientRect: () => ({width:600, height:160, top:40, bottom:200, left:40, right:640}),
    matches: sel => tag === 'li' ? sel.includes('li.card-item') : sel.includes('.candidate-card-wrap'),
    closest: () => null,
    contains: (other) => other === node || (tag === 'li' && other === wrap),
    querySelector: () => null,
    querySelectorAll: () => [],
    scrollIntoView: () => {}
  };
  return node;
};
const wrap = make('wrap');
const li = make('li');
let expanded = true;
const toggle = {
  ...make('toggle'),
  querySelector: () => ({innerText:'筛选·4'}),
  classList: {contains: () => expanded},
  click: () => {
    expanded = false;
    if (overlay === 'replaced') li.isConnected = false;
  }
};
const panel = {
  closest: sel => sel === '.recommend-filter' ? {querySelector: () => toggle} : null,
  contains: el => el === blocker
};
const blocker = {closest: sel => overlay !== 'other' && sel === '.filter-panel' ? panel : null};
li.contains = (other) => other === li || other === wrap;
// querySelectorAll 按 DOM 顺序返回：外层 li 在前、内层 wrap 在后
globalThis.document = {
  defaultView: style,
  documentElement: {clientHeight: 800, clientWidth: 1200},
  querySelector: () => null,
  querySelectorAll: sel => sel.includes('li.card-item') ? [li, wrap] : [],
  elementFromPoint: () => expanded && overlay !== 'none' ? blocker : li
};
""" + f"Promise.resolve({expression}).then(res => console.log(res));"
    script = f"const overlay = {json.dumps(overlay)};\n" + script
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    if overlay in ("other", "replaced"):
        assert data["located"] is False
        assert data["reason"] == ("card_occluded" if overlay == "other" else "candidate_card_changed")
        return
    assert data["located"] is True, data
    assert data["candidateId"] == "620513716314ac7c0HR72t-6E1RT"


@pytest.mark.skipif(not shutil.which("node"), reason="需要 Node 执行模拟 DOM")
@pytest.mark.parametrize("identity_key", ["encryptGeekId", "geekId"])
def test_candidate_capture_reads_vue_geek_identity_when_card_has_no_data_attribute(identity_key):
    """BOSS 新版推荐页：卡片不再带 data-geekid，身份只在 .candidate-card-wrap.__vue__.geekInfo。"""
    expression = build_capture_recommend_candidates_expression_v2(5, minimize=False)
    script = """
const style = {getComputedStyle: () => ({display:'block', visibility:'visible'}),
  innerHeight:800, innerWidth:1200};
globalThis.window = style;
globalThis.location = {href:'https://www.zhipin.com/web/chat/recommend'};
const identityKey = IDENTITY_KEY;
const makeCard = (id, i) => {
  const wrap = {
    innerText: '候选人' + i + '\\n本科\\n电商运营经验丰富，熟悉天猫平台推广与店铺增长 ' + i,
    classList: {contains: () => false},
    getAttribute: () => null,
    getBoundingClientRect: () => ({width:100,height:100,top:0,bottom:100,left:0,right:100}),
    matches: sel => sel.includes('.candidate-card-wrap'),
    closest: sel => sel.includes('candidate-card-wrap') ? wrap : null,
    querySelector: sel => sel.includes('.name') ? {innerText:'候选人' + i} : null,
    querySelectorAll: () => [],
    __vue__: {geekInfo: {[identityKey]: id}}
  };
  return wrap;
};
globalThis.document = {defaultView:style, documentElement:{}, querySelector:() => null,
  querySelectorAll:sel => sel.includes('.candidate-card-wrap')
    ? [makeCard('enc-aaa', 0), makeCard('enc-bbb', 1)]
    : []};
""".replace("IDENTITY_KEY", json.dumps(identity_key))
    script += f"console.log({expression});"
    result = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    data = json.loads(result.stdout)
    assert [item["candidateId"] for item in data["candidates"]] == ["enc-aaa", "enc-bbb"]
    assert data["identityUnavailable"] is False


def test_capture_failed_preserves_open_detail_reason(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    monkeypatch.setattr(client, "capture_recommend_candidates", lambda **_: {
        "candidates": [{"candidateId": "geek-occluded", "candidateName": "测试"}],
        "count": 1,
    })
    monkeypatch.setattr(client, "open_recommend_candidate", lambda *_, **__: {
        "opened": False, "located": False, "reason": "card_occluded",
    })
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"), default_max_checks=1)
    assert result["capture_failed_candidates"][0]["reason"] == "card_open_failed_or_identity_mismatch"
    assert result["capture_failed_candidates"][0]["detail_reason"] == "card_occluded"


def test_missing_detail_reopens_only_same_card_once(tmp_path, monkeypatch):
    write_mock_data(tmp_path, [{"candidateId":"a", "candidateName":"示例"}],
                    {"a": detail("a", "学历：本科\n工作经验：3年")})
    client = ChromeDebugClient("http://localhost", tmp_path)
    original = client.open_recommend_candidate
    calls = []

    def open_card(candidate_id, **kwargs):
        calls.append((candidate_id, kwargs["strict_identity"]))
        result = original(candidate_id, **kwargs)
        if len(calls) == 1:
            result["bindingReason"] = "detail_not_open"
        return result

    monkeypatch.setattr(client, "open_recommend_candidate", open_card)
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"), default_max_checks=1)
    assert calls == [("a", True), ("a", True)]
    assert result["summary"]["checked"] == 1
    assert result["summary"]["capture_failed"] == 0


def test_consecutive_capture_failures_trip_circuit_breaker(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    cards = [{"candidateId": f"geek-{i}", "candidateName": f"候选人{i}"} for i in range(1, 7)]
    monkeypatch.setattr(client, "capture_recommend_candidates", lambda **_: {"candidates": cards, "count": len(cards)})
    monkeypatch.setattr(client, "open_recommend_candidate", lambda *_, **__: {
        "opened": False, "located": False, "reason": "detail_open_timeout",
    })
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"), default_max_checks=6)
    assert result["stop_reason"] == "consecutive_capture_failures"
    assert result["summary"]["checked"] == 3
    assert result["summary"]["capture_failed"] == 3


def test_consecutive_capture_failures_detect_mid_page_challenge(tmp_path, monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222", tmp_path)
    cards = [{"candidateId": f"geek-{i}", "candidateName": f"候选人{i}"} for i in range(1, 6)]
    monkeypatch.setattr(client, "capture_recommend_candidates", lambda **_: {"candidates": cards, "count": len(cards)})
    attempts = {"count": 0}
    def fail_open(*_, **__):
        attempts["count"] += 1
        return {"opened": False, "located": False, "reason": "detail_open_timeout"}
    monkeypatch.setattr(client, "open_recommend_candidate", fail_open)
    # 模拟进入单屏后第 3 次打开失败时页面弹出风控验证
    monkeypatch.setattr(client, "has_recommend_challenge", lambda *_: attempts["count"] >= 3)
    result = run_recommend_preview(client, parse_recruitment_task("岗位：设计师，本科"), default_max_checks=5)
    assert result["stop_reason"] == "page_challenge_detected"
    assert result["summary"]["checked"] == 3

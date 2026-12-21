from unittest.mock import Mock
import json
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from boss_agent.chrome_debug import (
    ChromeDebugClient,
    build_bind_recommend_detail_expression,
    build_close_recommend_detail_expression_v2,
    build_locate_recommend_candidate_expression,
    build_verified_recommend_detail_expression,
)


def test_ocr_is_discarded_when_verified_document_changes(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    before = {"detailCandidateId": "real-1", "captureStatus": "ready",
              "fullDomText": "简历内容", "resumeFrameSrc": "/frame/one", "canvasExpected": True}
    read = Mock(side_effect=[before, before, {**before, "resumeFrameSrc": "/frame/two"}])
    monkeypatch.setattr(client, "_evaluate_json", read)
    monkeypatch.setattr(client, "_wait_recommend_resume_canvas_ready", lambda *args, **kw: {"ready": True})
    monkeypatch.setattr(client, "_augment_resume_with_canvas_ocr", lambda _, resume: {**resume, "ocrText": "原文"})
    result = client.capture_candidate_resume(expected_candidate_id="real-1")
    assert result == {"captureStatus": "detail_changed_during_ocr"}
    assert read.call_count == 3


def test_ocr_succeeds_when_only_dynamic_dom_text_changes(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    before = {"detailCandidateId": "real-1", "captureStatus": "ready",
              "fullDomText": "经历概览\n某大学 本科", "resumeFrameSrc": "/frame/one", "canvasExpected": True}
    after = {**before, "fullDomText": "经历概览\n某大学 本科\n我的沟通进度\n牛人近期回复率低"}
    read = Mock(side_effect=[before, before, after])
    heartbeats = []
    monkeypatch.setattr(client, "_evaluate_json", read)
    monkeypatch.setattr(client, "_wait_recommend_resume_canvas_ready", lambda *args, **kw: {"ready": True})
    monkeypatch.setattr(
        client,
        "_augment_resume_with_canvas_ocr",
        lambda _, resume, on_heartbeat=None: (on_heartbeat and on_heartbeat(), {**resume, "ocrText": "OCR完整简历"})[1],
    )
    result = client.capture_candidate_resume(
        expected_candidate_id="real-1",
        on_heartbeat=lambda: heartbeats.append("beat"),
    )
    assert result["captureStatus"] == "ready"
    assert result["ocrText"] == "OCR完整简历"
    assert "我的沟通进度" in result["fullDomText"]
    assert len(heartbeats) >= 3


def test_capture_recommend_canvas_ocr_concurrent_preserves_order_and_heartbeats(monkeypatch):
    import time

    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kw: {
        "found": True,
        "scrollContainer": {"positions": [0, 500, 1000]},
        "segments": [
            {"dataUrl": "data:image/png;base64,s0", "scrollTop": 0, "width": 10, "height": 10},
            {"dataUrl": "data:image/png;base64,s1", "scrollTop": 500, "width": 10, "height": 10},
            {"dataUrl": "data:image/png;base64,s2", "scrollTop": 1000, "width": 10, "height": 10},
        ],
    })

    # 故意让第一屏最慢完成，验证并发执行且最终文本按原屏幕顺序拼接
    delays = {0: 0.08, 500: 0.03, 1000: 0.01}

    def fake_segment(canvas, tesseract):
        top = canvas["scrollTop"]
        time.sleep(delays[top])
        return {"status": "ok", "scrollTop": top, "text": f"段落{top}"}

    heartbeats = []
    monkeypatch.setattr(client, "_ocr_canvas_data_url_segment", fake_segment)
    result = client._capture_recommend_canvas_ocr("ws://mock", on_heartbeat=lambda: heartbeats.append("beat"))
    assert result["status"] == "ok"
    assert [seg["scrollTop"] for seg in result["segments"]] == [0, 500, 1000]
    assert result["text"].index("段落0") < result["text"].index("段落500") < result["text"].index("段落1000")
    assert len(heartbeats) >= 4


def test_collect_propagates_run_cancelled_from_ocr_heartbeat():
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    class RunCancelled(Exception):
        pass

    class StubClient:
        mock_dir = None

        def capture_recommend_candidates(self, **kw):
            return {"candidates": [{"candidateId": "geek-1", "candidateName": "张三"}]}

        def close_recommend_detail(self, url_contains):
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, **kw):
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains, *, expected_candidate_id=None, on_heartbeat=None):
            if on_heartbeat is not None:
                on_heartbeat()
            return {"captureStatus": "ready"}

    def cancel_on_progress(batch, candidate_id):
        raise RunCancelled("stopped")

    batch = CaptureBatch()
    with pytest.raises(RunCancelled):
        _collect_current_view(StubClient(), batch, budget=1, url_contains="/web/chat/recommend",
                              job_id=None, delay=0, on_progress=cancel_on_progress)


def test_canvas_resumes_with_same_dom_shell_but_distinct_ocr_are_not_marked_repeated():
    from boss_agent.recommend_preview import CaptureBatch, _collect_current_view

    class TwoCanvasClient:
        mock_dir = None

        def capture_recommend_candidates(self, **kw):
            return {"candidates": [
                {"candidateId": "geek-1", "candidateName": "候选人甲"},
                {"candidateId": "geek-2", "candidateName": "候选人乙"},
            ]}

        def close_recommend_detail(self, url_contains):
            return {"closed": True, "verifiedClosed": True, "after": {"detailOpen": False}}

        def open_recommend_candidate(self, candidate_id, **kw):
            return {"opened": True, "candidateId": candidate_id}

        def capture_candidate_resume(self, url_contains, *, expected_candidate_id=None, on_heartbeat=None):
            ocr = (
                "甲某 本科 计算机科学与技术 2021-2025 示例大学"
                if expected_candidate_id == "geek-1"
                else "乙某 本科 软件工程 2020-2024 另一大学"
            )
            return {
                "detailOpen": True,
                "captureStatus": "ready",
                "detailCandidateId": expected_candidate_id,
                "fullDomText": "收藏\n转发\n举报\n不合适\n打招呼",
                "ocrText": ocr,
            }

    batch = CaptureBatch()
    _collect_current_view(TwoCanvasClient(), batch, budget=2, url_contains="/web/chat/recommend", job_id=None, delay=0)
    assert len(batch.observed) == 2
    assert batch.failed == []


def test_canvas_ocr_runs_with_vision_model_without_tesseract_and_circuits_on_429(monkeypatch):
    from urllib.error import HTTPError

    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setenv("BOSS_AGENT_LLM_MODEL", "deepseek-flash")
    monkeypatch.setenv("BOSS_AGENT_LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("BOSS_AGENT_LLM_API_KEY", "test-key")
    monkeypatch.setattr(client, "_find_tesseract", lambda: "")
    monkeypatch.setattr(client, "_evaluate_json", lambda *args, **kw: {
        "found": True,
        "scrollContainer": {"positions": [0]},
        "segments": [{"dataUrl": "data:image/png;base64,abc", "scrollTop": 0, "width": 10, "height": 10}],
    })
    monkeypatch.setattr(client, "_model_transcribe_image", lambda *args, **kw: "教育经历 某某大学 本科")
    ok_res = client._capture_recommend_canvas_ocr("ws://mock")
    assert ok_res["status"] == "ok"
    assert "某某大学" in ok_res["text"]

    # 验证 429 限流立即熔断，不再发起第二次 HTTP 请求
    calls = []

    def fake_urlopen(request, timeout=45):
        calls.append(request.full_url)
        raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    client2 = ChromeDebugClient("http://127.0.0.1:9222")
    client2._vision_budget = 8
    monkeypatch.setattr("boss_agent.chrome_debug.urlopen", fake_urlopen)
    assert client2._model_transcribe_image("data:image/png;base64,a") == ""
    assert client2._model_transcribe_image("data:image/png;base64,b") == ""
    assert len(calls) == 1
    assert client2._vision_circuit_open is True


@pytest.mark.skipif(not shutil.which("node"), reason="Node executes the browser identity transaction")
def test_card_open_binds_unlabelled_detail_and_rejects_changed_identity(monkeypatch):
    # 生成定位与事务绑定表达式，验证点击由外部 CDP 拟人鼠标驱动、不触发 DOM .click()
    locate = build_locate_recommend_candidate_expression(json.dumps("stable-a"), strict_identity=True)
    bind = build_bind_recommend_detail_expression(json.dumps("stable-a"), "binding-test")
    assert ".click()" not in locate
    script = """
let activeRoots = [], cardId = 'stable-a', domClicks = 0;
const listeners = {};
const rect = () => ({width:200,height:100,top:20,bottom:120,left:20,right:220});
const style = {innerHeight:800,innerWidth:1200,
  getComputedStyle:()=>({display:'block',visibility:'visible'})};
const doc = {defaultView:style,documentElement:{clientWidth:1200,clientHeight:800},body:{},
  querySelector:()=>null,
  querySelectorAll:selector=>selector === 'li.card-item' || selector.includes('li.card-item') ? [card]
    : selector.includes('.resume-common-dialog') ? activeRoots : [],
  elementFromPoint:()=>card,
  addEventListener:(type,handler)=>{listeners[type]=handler;},
  removeEventListener:(type,handler)=>{if(listeners[type]===handler) delete listeners[type];}};
const root = {ownerDocument:doc,isConnected:true,innerText:'教育经历\\n学历：全日制本科',
  getClientRects:()=>[1],contains:other=>other===root,closest:()=>null,matches:()=>false,
  getAttribute:()=>null,querySelectorAll:()=>[]};
const clickable = {getBoundingClientRect:rect,click:()=>{domClicks++;}};
const card = {isConnected:true,ownerDocument:doc,
  innerText:'stable-a candidate card longer than twenty characters',
  getBoundingClientRect:rect,getAttribute:key=>key==='data-geekid'?cardId:null,
  contains:node=>node===card||node===clickable,
  querySelector:selector=>selector.includes('.card-inner')?clickable:null,
  querySelectorAll:()=>[],matches:()=>true,closest:()=>null,scrollIntoView:()=>{}};
globalThis.document=doc;globalThis.window=style;
globalThis.MutationObserver=class {observe(){} disconnect(){}};
globalThis.setTimeout=callback=>callback();
"""
    read = build_verified_recommend_detail_expression("binding-test")
    wrong_token = build_verified_recommend_detail_expression("other-token")
    script += f"""
(async()=>{{
  const located=JSON.parse(await {locate});
  activeRoots=[root];
  const bound=JSON.parse({bind});
  const read=()=>JSON.parse({read});
  const ready=read();
  const duplicateOpen=JSON.parse(await {locate});
  cardId='changed';const changedCard=read();cardId='stable-a';
  const wrongToken=JSON.parse({wrong_token});
  listeners.click({{target:{{closest:()=>card}}}});
  const invalidated=read();
  doc[Symbol.for('boss-agent.recommend-detail')].invalidated=false;
  activeRoots=[{{...root}}];const replacedRoot=read();activeRoots=[root];
  root.isConnected=false;const disconnected=read();
  console.log(JSON.stringify({{located,bound,ready,duplicateOpen,changedCard,wrongToken,invalidated,replacedRoot,disconnected,domClicks}}));
}})().catch(error=>{{console.error(error);process.exitCode=1;}});
"""
    completed = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    result = json.loads(completed.stdout)
    assert result["domClicks"] == 0
    assert result["located"]["located"] is True
    assert result["located"]["candidateId"] == result["ready"]["detailCandidateId"] == "stable-a"
    assert result["bound"]["bound"] is True
    assert result["ready"]["captureStatus"] == "ready"
    assert result["ready"]["identitySource"] == "verified_card_open"
    assert result["duplicateOpen"]["reason"] == "prior_detail_not_closed"
    for key in ("changedCard", "wrongToken", "invalidated", "replacedRoot", "disconnected"):
        assert result[key]["captureStatus"] == "detail_identity_unverified"


@pytest.mark.skipif(not shutil.which("node"), reason="Node executes the scoped close control")
def test_close_button_uses_outer_resume_root_and_frame_coordinates():
    locate = build_close_recommend_detail_expression_v2(locate_only=True)
    close = build_close_recommend_detail_expression_v2()
    script = """
let clicks=0;
const style={getComputedStyle:()=>({display:'block',visibility:'visible'})};
const rect=()=>({width:40,height:40,left:900,top:10});
const doc={defaultView:style,documentElement:{},querySelectorAll:()=>[inner,root]};
const button={className:'close-btn',innerText:'',ownerDocument:doc,getBoundingClientRect:rect,
  click:()=>{clicks++;}};
const root={className:'lib-standard-resume',innerText:'工作经历'+ '经历'.repeat(30),
  ownerDocument:doc,getBoundingClientRect:rect,closest:()=>root,
  querySelectorAll:selector=>selector==='.close-btn'?[button]:[]};
const inner={...root,closest:selector=>selector.includes('.lib-standard-resume')?root:inner,
  querySelectorAll:()=>[]};
globalThis.document={querySelector:()=>({contentDocument:doc,getBoundingClientRect:()=>({left:100,top:90})})};
""" + f"const located=JSON.parse({locate}); const closed=JSON.parse({close});console.log(JSON.stringify({{located,closed,clicks}}));"
    completed = subprocess.run(["node"], input=script, encoding="utf-8", capture_output=True, check=True)
    result = json.loads(completed.stdout)
    assert result["located"]["method"] == "locate" and not result["located"]["closed"]
    assert result["located"]["button"]["x"] == 1020
    assert result["located"]["button"]["y"] == 120
    assert result["closed"]["closed"] and result["clicks"] == 1


def test_focus_emulation_is_scoped_to_a_releasable_debug_session(monkeypatch):
    client = ChromeDebugClient("http://127.0.0.1:9222")
    monkeypatch.setattr(client, "list_pages", lambda: [{"webSocketDebuggerUrl": "mock"}])
    socket = Mock()
    monkeypatch.setattr("boss_agent.chrome_debug.create_connection", Mock(return_value=socket))
    send = Mock(return_value={"result": {}})
    monkeypatch.setattr(client, "_send_cdp_command", send)
    client.activate_recommend_page("/recommend")
    assert [call.args[1] for call in send.call_args_list] == ["Page.bringToFront", "Emulation.setFocusEmulationEnabled"]
    socket.close.assert_not_called()
    client.release_recommend_page()
    client.release_recommend_page()
    socket.close.assert_called_once()
